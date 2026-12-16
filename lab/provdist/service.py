"""The capture plane of PROV-DIST for the Report Lab: stream -> bronze -> silver -> gold, and the API that reads them.

The consumer reads the provenance stream through a Redis consumer group. Each batch is one bronze commit (the raw
records), then each touched run's conformer turns its new records into PROV-VOC facts, one silver commit for all of
them, then gold applies the dependency edges among the facts; the batch is acknowledged after that, so a crash
replays it and the stream id dedupes it in bronze. A run is sealed by a control record its orchestrator sends when the
run is over; the seal finishes its silver and materializes its PROV-VOC record.

On start, every run that is not sealed is rebuilt from bronze (the log is the source of truth) and only what silver
lacks is written, so a restart loses nothing and duplicates nothing.
"""

import json
import logging
import os
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager

import redis
from fastapi import FastAPI, HTTPException
from rdflib import RDF, RDFS, Literal, URIRef

from common import runlog, stream
from provvoc.config import PAI, PROV
from provdist import lake, record
from provdist.conformer import Conformer
from provdist.gold import DEP, Gold
from provdist.state import compact, expand, graph_names

logger = logging.getLogger("provdist")

GROUP, CONSUMER = "provdist", os.environ.get("HOSTNAME", "consumer")
BATCH = 500
COMPACT_EVERY_S = 600
SPOOL_EVERY_S = 30


class Service:
    def __init__(self):
        self.r = redis.Redis.from_url(stream.URL, decode_responses=True)
        self.bronze, self.silver = lake.bronze(), lake.silver()
        self.gold = Gold()
        self.conformers, self.sealed, self.records = {}, set(), {}
        self.seen = set()
        self.arrival = 0
        self.lock = threading.RLock()
        self.facts_lock = threading.RLock()  # the conformers' facts; see process()
        self.recent = defaultdict(list)      # run -> latest silver changes, for the live view
        self.batches = 0
        self.last_compact = self.last_spool = time.time()
        self.lag_s = None
        self.gold_dirty = set()

    # start -----------------------------------------------------------------------------------------------
    def start(self):
        try:
            self.r.xgroup_create(stream.STREAM, GROUP, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise
        self.recover()
        threading.Thread(target=self.loop, daemon=True, name="provdist-consumer").start()

    def recover(self):
        if not self.bronze.exists():
            return
        rows = self.bronze.query("SELECT max(arrival) AS a FROM t")
        self.arrival = (rows[0]["a"] or 0) if rows else 0
        # entries read but not acknowledged before a restart come again; bronze already holds some of them
        self.seen = {r["stream_id"] for r in self.bronze.query("SELECT stream_id FROM t")}
        sealed = self.bronze.query("SELECT DISTINCT run FROM t WHERE source = 'control'", keys={"source": "control"})
        self.sealed = {r["run"] for r in sealed}
        runs = [r["run"] for r in self.bronze.query("SELECT DISTINCT run FROM t")]
        for run in runs:
            if run in self.sealed:
                saved = runlog.RUNS / run / "provdist-record.json"
                summary = json.loads(saved.read_text()) if saved.exists() else {}
                if summary.get("source") == "silver" and (runlog.RUNS / run / "merged.ttl").exists():
                    self.records[run] = {"status": "ready", "summary": summary}
                else:
                    self.records[run] = {"status": "materializing"}
                    threading.Thread(target=self.materialize, args=(run,), daemon=True).start()
                continue
            recs = self.bronze.query("SELECT stream_id, part, source, payload FROM t WHERE run = ? ORDER BY arrival",
                                     (run,))
            c = self.conformers[run] = Conformer(run)
            for x in recs:
                self.seen.add(x["stream_id"])
                c.add(x["part"], x["source"], x["payload"])
            c.evaluate()
            have = {(f["part"], f["s"], f["p"], f["o"]) for f in self.current(run)}
            want = {(name, t[0].n3(), t[1].n3(), t[2].n3()) for name, e in c.engines.items() for t in e.facts}
            rows = [self._silver_row(run, part, (s, p, o), "assert", c) for part, s, p, o in want - have] + \
                   [self._silver_row(run, part, (s, p, o), "retract", c) for part, s, p, o in have - want]
            self.silver.append(rows)
            logger.info("recovered %s from bronze: %d records, %d silver rows written", run, len(recs), len(rows))

    # the consumer ----------------------------------------------------------------------------------------
    def loop(self):
        pending = True
        while True:
            try:
                # first the entries this consumer read but did not acknowledge before a restart
                got = self.r.xreadgroup(GROUP, CONSUMER, {stream.STREAM: "0" if pending else ">"}, count=BATCH,
                                        block=None if pending else 1000)
                entries = got[0][1] if got else []
                if pending and not entries:
                    pending = False
                    continue
                if entries:
                    self.process(entries)
                now = time.time()
                if now - self.last_spool > SPOOL_EVERY_S:
                    self.drain_spools()
                    for run in list(self.gold_dirty):
                        self.resync(run)
                    self.last_spool = now
                if now - self.last_compact > COMPACT_EVERY_S:
                    self.compact()
                    self.last_compact = now
            except Exception as exc:
                logger.error("consumer batch failed: %s", exc, exc_info=True)
                time.sleep(2)

    def process(self, entries):
        t0 = time.perf_counter()
        bronze_rows, touched, seals, ids = [], set(), [], []
        # per run, the stream ids of this batch's records: each silver fact names the batch it was computed from
        batch_ids = defaultdict(list)
        now = time.time()
        with self.lock:
            # the conformers' facts change only here, under facts_lock: a reader of a run's facts (the verifier)
            # takes facts_lock alone, so it never waits on the silver commit or on gold
            with self.facts_lock:
                for sid, f in entries:
                    ids.append(sid)
                    if sid in self.seen:
                        continue
                    self.seen.add(sid)
                    run, part, source, payload = f.get("run"), f.get("part"), f.get("source"), f.get("payload", "")
                    if not run:
                        continue
                    self.arrival += 1
                    emitted = float(f.get("emitted") or now)
                    bronze_rows.append({"stream_id": sid, "run": run, "part": part, "source": source,
                                        "payload": payload, "emitted": emitted, "ingested": now,
                                        "arrival": self.arrival})
                    self.lag_s = now - emitted
                    if source == "control":
                        if json.loads(payload).get("kind") == "seal":
                            seals.append(run)
                        continue
                    if run in self.sealed:
                        # a record after the seal: kept in bronze; the run's record is materialized again below
                        seals.append(run)
                    c = self.conformer(run)
                    c.add(part, source, payload)
                    touched.add(run)
                    batch_ids[run].append(sid)
                t_conf = time.perf_counter()
                self.bronze.append(bronze_rows)
                t_bronze = time.perf_counter()
                silver_rows, gold_changes = [], defaultdict(list)
                for run in touched | set(seals):
                    c = self.conformers.get(run)
                    if c is None:
                        continue
                    out = c.seal() if run in seals else c.evaluate()
                    for part, op, t in out:
                        silver_rows.append(self._silver_row(run, part, t, op, c, batch_ids.get(run)))
                        if str(t[1]) in DEP and isinstance(t[2], URIRef):
                            gold_changes[run].append((op, str(t[0]), str(t[1]), str(t[2])))
                    self.recent[run] = (self.recent[run] + [(op, part, t[0].n3(), t[1].n3(), t[2].n3())
                                                             for part, op, t in out])[-400:]
            t_eval = time.perf_counter()
            self.silver.append(silver_rows)
            t_silver = time.perf_counter()
            for run, changes in gold_changes.items():
                try:
                    self.gold.apply(run, changes)
                except Exception as exc:
                    # bronze and silver hold the batch; gold is repaired from silver in the background
                    logger.error("gold for %s failed, resync scheduled: %s", run, exc, exc_info=True)
                    self.gold_dirty.add(run)
            t_gold = time.perf_counter()
            self.batches += 1
        self.r.xack(stream.STREAM, GROUP, *ids)
        for run in set(seals):
            self.sealed.add(run)
            self.records[run] = {"status": "materializing"}
            threading.Thread(target=self.materialize, args=(run,), daemon=True).start()
        logger.info("batch %d: %d records, %d silver rows, %d runs, %.0f ms (add %.0f, bronze %.0f, conform %.0f, "
                    "silver %.0f, gold %.0f)", self.batches, len(bronze_rows), len(silver_rows), len(touched),
                    (time.perf_counter() - t0) * 1000, (t_conf - t0) * 1000, (t_bronze - t_conf) * 1000,
                    (t_eval - t_bronze) * 1000, (t_silver - t_eval) * 1000, (t_gold - t_silver) * 1000)

    def conformer(self, run):
        """The run's conformer; a sealed run's was released after its record, so it is rebuilt from bronze."""
        c = self.conformers.get(run)
        if c is not None:
            return c
        c = Conformer(run)
        if run in self.sealed and self.bronze.exists():
            for x in self.bronze.query("SELECT part, source, payload FROM t WHERE run = ? AND source <> 'control' "
                                       "ORDER BY arrival", (run,)):
                c.add(x["part"], x["source"], x["payload"])
            c.evaluate(sealed=True)
            c.sealed = True
        # registered once whole, so a reader never sees a half-rebuilt run
        with self.facts_lock:
            self.conformers[run] = c
        return c

    def _silver_row(self, run, part, t, op, c, sids=None):
        # rdflib terms are str subclasses: anything with n3() is a term; plain strings are already in N3
        s, p, o = (x.n3() if hasattr(x, "n3") else x for x in t)
        now = time.time()
        et = c.high or now
        # the stream ids of the records in the batch that produced the fact (first..last, and how many)
        rec = f"{sids[0]}..{sids[-1]} ({len(sids)})" if sids else None
        return {"run": run, "part": part, "s": s, "p": p, "o": o, "op": op, "event_time": et,
                "record": rec, "committed": now, "watermark": c.watermark, "runbucket": lake.bucket_of(run),
                "hour": str(int(et // 3600))}

    MATERIALIZE = threading.Semaphore(1)  # the OWL 2 RL closure is the costly part; one run at a time

    def materialize(self, run):
        with self.MATERIALIZE:
            self._materialize(run)

    def _materialize(self, run):
        try:
            summary = record.materialize(run, self.current(run), self.bronze)
            summary["layers"] = self.run_layers(run)
            self.records[run] = {"status": "ready", "summary": summary}
            (runlog.RUNS / run / "provdist-record.json").write_text(json.dumps(summary, default=str))
            with self.lock:
                self.conformers.pop(run, None)
        except Exception as exc:
            logger.error("record of %s failed: %s", run, exc, exc_info=True)
            self.records[run] = {"status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}

    def resync(self, run):
        """Gold for one run again from its current silver facts."""
        try:
            facts = [tuple(str(x) for x in t) for t in record.facts_graph(self.current(run))]
            with self.lock:
                out = self.gold.resync(run, facts)
            self.gold_dirty.discard(run)
            logger.info("gold resync of %s: %s", run, out)
            return out
        except Exception as exc:
            logger.error("gold resync of %s failed: %s", run, exc, exc_info=True)
            return {"error": str(exc)[:200]}

    def drain_spools(self):
        for path in runlog.RUNS.glob("*/*/spool.jsonl"):
            run, part = path.parent.parent.name, path.parent.name
            done = path.with_name(f"spool.drained.{int(time.time())}.jsonl")
            path.rename(done)
            n = 0
            for line in open(done):
                if line.strip():
                    x = json.loads(line)
                    self.r.xadd(stream.STREAM, {"run": run, "part": part, "source": x["source"], "payload": x["payload"],
                                                "emitted": str(x.get("emitted", time.time()))})
                    n += 1
            logger.info("drained %d spooled records of %s/%s", n, run, part)

    def compact(self):
        for layer in (self.bronze, self.silver):
            try:
                layer.compact()
            except Exception as exc:
                logger.error("compaction of %s failed: %s", layer.uri, exc, exc_info=True)

    # reads -----------------------------------------------------------------------------------------------
    def current(self, run):
        """The run's facts in silver now: every fact asserted more often than retracted."""
        return self.silver.query(
            "SELECT part, s, p, o FROM t WHERE run = ? GROUP BY part, s, p, o "
            "HAVING sum(CASE WHEN op = 'assert' THEN 1 ELSE -1 END) > 0", (run,), keys={"runbucket": lake.bucket_of(run)})

    def read_facts(self, run, fn):
        """fn over the run's facts in silver now: the open conformer's engine graphs, read in place under facts_lock
        (indexed lookups, no copy; a batch's gold step can take a minute and readers do not wait for it), or silver
        for a released run."""
        with self.facts_lock:
            c = self.conformers.get(run)
            if c is not None:
                return fn([e.facts for e in c.engines.values()])
        return fn([record.facts_graph(self.current(run))])

    def node(self, run, iri, limit=60):
        """One node of a run's graph for a reader such as the verifier: its types, label, value, and edges, with each
        derivation's knownBy inline. Ids are compact (run:entity/claim-d1-C3, prov:used)."""
        names = graph_names(run)
        n = URIRef(expand(iri, names))

        def show(o):
            if isinstance(o, Literal):
                text = str(o)
                return text if len(text) <= 1500 else text[:1500] + f"... ({len(text)} characters)"
            return compact(o, names)

        def read(graphs):
            def triples(pattern):
                return [t for g in graphs for t in g.triples(pattern)]

            def value(s, p):
                return next((o for _, _, o in triples((s, p, None))), None)
            mine, into = triples((n, None, None)), triples((None, None, n))
            if not mine and not into:
                return {"node": compact(n, names), "found": False}
            out, derived = [], []
            for _, p, o in mine:
                if p in (RDF.type, RDFS.label, PROV.value):
                    continue
                if p == PROV.qualifiedDerivation:
                    derived.append({"from": show(value(o, PROV.entity)), "knownBy": show(value(o, PAI.knownBy))})
                    continue
                out.append([compact(p, names), show(o)])
            back = [[compact(s, names), compact(p, names)] for s, p, _ in into if p != PROV.entity]
            label, val = value(n, RDFS.label), value(n, PROV.value)
            return {"node": compact(n, names), "found": True,
                    "types": sorted({compact(o, names) for _, p, o in mine if p == RDF.type}),
                    "label": show(label) if label is not None else None, "value": show(val) if val is not None else None,
                    "derived_from": derived, "out": out[:limit], "in": back[:limit],
                    "truncated": len(out) > limit or len(back) > limit}
        return self.read_facts(run, read)

    def labelled_ancestors(self, run, iri):
        """Everything a node depends on, from gold's closure, with each ancestor's label from silver."""
        names = graph_names(run)
        found = sorted(self.gold.ancestors(run, expand(iri, names)))

        def read(graphs):
            return [{"node": compact(URIRef(a), names),
                     "label": str(next((o for g in graphs for o in g.objects(URIRef(a), RDFS.label)), ""))}
                    for a in found]
        return self.read_facts(run, read)

    def silver_audit(self, run, u, v):
        """The silver arm: a recursive query over the conformed layer itself, in DuckDB."""
        preds = ", ".join(f"'<{p}>'" for p in DEP)
        sql = (f"WITH RECURSIVE e AS (SELECT s, o FROM t WHERE run = ? AND p IN ({preds}) GROUP BY s, o "
               "HAVING sum(CASE WHEN op = 'assert' THEN 1 ELSE -1 END) > 0), "
               "up(x) AS (SELECT ? UNION SELECT e.o FROM e JOIN up ON e.s = up.x) "
               "SELECT count(*) AS n FROM up WHERE x = ?")
        best, n = None, 0
        for _ in range(3):
            t0 = time.perf_counter()
            rows = self.silver.query(sql, (run, f"<{u}>", f"<{v}>"), keys={"runbucket": lake.bucket_of(run)})
            dt = time.perf_counter() - t0
            n = rows[0]["n"] if rows else 0
            best = dt if best is None else min(best, dt)
        return {"answer": n > 0, "ms": round(best * 1000, 3)}

    def run_layers(self, run):
        c = self.conformers.get(run)
        b = self.bronze.query("SELECT part, source, count(*) AS n FROM t WHERE run = ? GROUP BY part, source", (run,))
        s = self.silver.query("SELECT part, op, count(*) AS n FROM t WHERE run = ? GROUP BY part, op", (run,),
                              keys={"runbucket": lake.bucket_of(run)})
        site = self.gold.sites[self.gold.site_of(run)]
        with site.reader().cursor() as cur:
            cur.execute("SELECT count(*) FROM adjacency WHERE run = %s", (run,))
            edges = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM vertex WHERE run = %s", (run,))
            vertices = cur.fetchone()[0]
        return {"bronze": b, "silver": s, "gold": {"site": site.n, "vertices": vertices, "edges": edges},
                "conformer": c.stats() if c else None, "sealed": run in self.sealed,
                "record": (self.records.get(run) or {}).get("status")}


svc = Service()


@asynccontextmanager
async def lifespan(_):
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s %(message)s")
    svc.start()
    yield


api = FastAPI(title="Report Lab provenance (PROV-DIST)", lifespan=lifespan)


@api.get("/healthz")
def healthz():
    return {"ok": True, "batches": svc.batches, "lag_s": svc.lag_s}


@api.get("/layers")
def layers():
    info = svc.r.xinfo_groups(stream.STREAM)
    return {"stream": {"name": stream.STREAM, "length": svc.r.xlen(stream.STREAM),
                       "groups": [{k: g[k] for k in ("name", "pending", "lag") if k in g} for g in info],
                       "lag_s": svc.lag_s},
            "bronze": svc.bronze.size(), "silver": svc.silver.size(), "gold": svc.gold.stats(),
            "runs": {"open": len([r for r in svc.conformers if r not in svc.sealed]), "sealed": len(svc.sealed)},
            "batches": svc.batches}


@api.get("/runs/{run}/layers")
def run_layers(run: str):
    return svc.run_layers(run)


@api.get("/runs/{run}/changes")
def run_changes(run: str, limit: int = 100):
    rows = svc.recent.get(run, [])[-limit:]
    return [{"op": op, "part": part, "s": s, "p": p, "o": o} for op, part, s, p, o in rows]


@api.post("/runs/{run}/seal")
def seal(run: str, wait_s: int = 600):
    """The orchestrator's end of a run: a control record through the stream, then wait for the record."""
    if run not in svc.sealed:
        stream.emit(run, "adk", "control", json.dumps({"kind": "seal", "time": time.time()}))
    t0 = time.time()
    while time.time() - t0 < wait_s:
        rec = svc.records.get(run) or {}
        if rec.get("status") in ("ready", "failed"):
            if rec["status"] == "failed":
                raise HTTPException(500, rec.get("error"))
            return rec["summary"]
        time.sleep(1)
    raise HTTPException(504, "the record is not ready yet")


@api.get("/runs/{run}/record")
def run_record(run: str):
    rec = svc.records.get(run)
    if not rec:
        raise HTTPException(404, "not sealed")
    return rec


@api.get("/runs/{run}/audit")
def audit(run: str, u: str, v: str):
    return svc.gold.audit(run, u, v, silver=svc.silver_audit)


@api.get("/runs/{run}/ancestors")
def ancestors(run: str, iri: str):
    return {"iri": iri, "ancestors": svc.gold.ancestors(run, iri)}


@api.get("/runs/{run}/node")
def node(run: str, iri: str):
    """One node of the run's graph as silver holds it now, for a reader in the middle of the run."""
    try:
        return svc.node(run, iri)
    except Exception as exc:
        logger.error("node %s of %s failed: %s", iri, run, exc, exc_info=True)
        raise HTTPException(500, str(exc))


@api.get("/runs/{run}/node/ancestors")
def node_ancestors(run: str, iri: str):
    """Everything a node depends on, from gold's closure, labelled from silver; ids compact as in /node."""
    try:
        return {"node": iri, "ancestors": svc.labelled_ancestors(run, iri)}
    except Exception as exc:
        logger.error("ancestors of %s in %s failed: %s", iri, run, exc, exc_info=True)
        raise HTTPException(500, str(exc))


@api.get("/impact")
def impact(iri: str):
    return svc.gold.impact(iri)


@api.post("/gold/rebuild")
def gold_rebuild():
    """Gold from nothing: clear every site and Neo4j, then every run's edges from its current silver facts."""
    with svc.lock:
        svc.gold.clear()
        runs = [r["run"] for r in svc.bronze.query("SELECT DISTINCT run FROM t ORDER BY run")]
        out = {r: svc.resync(r) for r in runs}
    return {"runs": out, "integrity": svc.gold.integrity()}


@api.get("/gold/integrity")
def gold_integrity():
    return svc.gold.integrity()


@api.post("/gold/resync")
def gold_resync(run: str = ""):
    """Repair gold from silver: one run, or every run bronze holds."""
    runs = [run] if run else [r["run"] for r in svc.bronze.query("SELECT DISTINCT run FROM t")]
    return {r: svc.resync(r) for r in runs}


@api.post("/replay/{run}")
def replay(run: str):
    """Send a recorded run's files through the stream, in the order they were written, then seal it (backfill)."""
    from provdist.check_equivalence import records
    d = runlog.RUNS / run
    if not (d / "adk" / "events.jsonl").exists():
        raise HTTPException(404, "no such run")
    n = 0
    for when, part, source, _, line in records(d):
        svc.r.xadd(stream.STREAM, {"run": run, "part": part, "source": source, "payload": line, "emitted": str(when)})
        n += 1
    stream.emit(run, "adk", "control", json.dumps({"kind": "seal", "time": time.time(), "replay": True}))
    return {"run": run, "records": n}
