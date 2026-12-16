"""Bronze and silver as Delta Lake tables, read back through DuckDB, as in the PROV-DIST store.

Bronze holds every record the stream delivered, raw, partitioned by source. Silver holds the PROV-VOC facts the
conformer derived from them, one fact per row with the record it came from and its event time, partitioned by run
bucket and hour so a run's facts are read from the few files that hold them.
"""

import logging
import os
import zlib

import duckdb
import pyarrow as pa
from deltalake import DeltaTable, write_deltalake

logger = logging.getLogger(__name__)

LAKE = os.environ.get("PROVDIST_LAKE", "/data/lake")
BUCKETS = 8

BRONZE = pa.schema([
    ("stream_id", pa.string()), ("run", pa.string()), ("part", pa.string()), ("source", pa.string()),
    ("payload", pa.string()), ("emitted", pa.float64()), ("ingested", pa.float64()), ("arrival", pa.int64()),
])
SILVER = pa.schema([
    ("run", pa.string()), ("part", pa.string()), ("s", pa.string()), ("p", pa.string()), ("o", pa.string()),
    ("op", pa.string()), ("event_time", pa.float64()), ("record", pa.string()), ("committed", pa.float64()),
    ("watermark", pa.float64()), ("runbucket", pa.string()), ("hour", pa.string()),
])


def bucket_of(run):
    return str(zlib.crc32(run.encode("utf-8")) % BUCKETS)


class Layer:
    """One Delta table."""

    def __init__(self, name, schema, partition_by):
        self.uri = os.path.join(LAKE, name)
        self.schema, self.partition_by = schema, partition_by

    def exists(self):
        return os.path.isdir(os.path.join(self.uri, "_delta_log"))

    def append(self, rows):
        if not rows:
            return None
        write_deltalake(self.uri, pa.Table.from_pylist(rows, schema=self.schema), mode="append",
                        partition_by=self.partition_by)
        return DeltaTable(self.uri).version()

    def files(self, keys=None):
        if not self.exists():
            return []
        adds = DeltaTable(self.uri).get_add_actions(flatten=True)
        if not hasattr(adds, "to_pylist"):
            adds = pa.table(adds)
        out = []
        for a in adds.to_pylist():
            if all(str(a.get(f"partition.{k}", a.get(k))) == str(v) for k, v in (keys or {}).items()):
                out.append(os.path.join(self.uri, a["path"]))
        return out

    def query(self, sql, params=(), keys=None):
        """Run sql over the table as t. Delta keeps partition values in its log, not in the data files, so the table
        is read as Delta's own Arrow dataset; keys select partitions before DuckDB scans anything."""
        if not self.exists():
            return []
        import pyarrow.dataset as pads
        ds = DeltaTable(self.uri).to_pyarrow_dataset()
        if keys:
            expr = None
            for k, v in keys.items():
                e = pads.field(k) == str(v)
                expr = e if expr is None else expr & e
            ds = ds.filter(expr)
        con = duckdb.connect()
        try:
            con.register("t", ds)
            rel = con.execute(sql, list(params))
            cols = [d[0] for d in rel.description]
            return [dict(zip(cols, r)) for r in rel.fetchall()]
        finally:
            con.close()

    def size(self):
        if not self.exists():
            return {"rows": 0, "files": 0, "bytes": 0, "version": None}
        dt = DeltaTable(self.uri)
        adds = dt.get_add_actions(flatten=True)
        if not hasattr(adds, "to_pylist"):
            adds = pa.table(adds)
        adds = adds.to_pylist()
        return {"rows": sum(a["num_records"] for a in adds), "files": len(adds),
                "bytes": sum(a["size_bytes"] for a in adds), "version": dt.version()}

    def compact(self):
        """Merge the small files a commit per batch leaves, then drop the replaced files."""
        if not self.exists():
            return None
        dt = DeltaTable(self.uri)
        metrics = dt.optimize.compact()
        dt.vacuum(retention_hours=0, enforce_retention_duration=False, dry_run=False)
        logger.info("compacted %s: %s", self.uri, {k: metrics.get(k) for k in ("numFilesAdded", "numFilesRemoved")})
        return metrics


def bronze():
    return Layer("bronze", BRONZE, ["source"])


def silver():
    return Layer("silver", SILVER, ["runbucket", "hour"])
