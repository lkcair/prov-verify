"""Seal the part records of runs recorded before sealing existed, oldest first, so the chain starts at the first run.

Each part's record.ttl is finished and sealed in place, and its digest statements (and the earlier record it follows)
are appended to merged.ttl and merged-closed.nt; the closure is unchanged by literals, so it is not recomputed.
Runs already in the chain are left as they are.   python -m shared.reseal
"""

import json
import logging

from rdflib import Graph, URIRef

from common import runlog
from provvoc.config import PAI
from . import sealing

logger = logging.getLogger(__name__)


def main():
    logging.basicConfig(level="INFO")
    done = {(e["run"], e["part"]) for e in sealing.entries()}
    runs = sorted(p.name for p in runlog.RUNS.iterdir() if (p / "meta.json").exists() and (p / "merged.ttl").exists())
    runs.sort(key=lambda r: json.loads((runlog.RUNS / r / "meta.json").read_text()).get("created", r))
    for run_id in runs:
        d = runlog.RUNS / run_id
        parts = []
        for part in ("adk", "langgraph"):
            path = d / part / "record.ttl"
            if not path.exists() or (run_id, part) in done:
                continue
            g = Graph().parse(str(path), format="turtle")
            run = next((r for r in g.subjects(None, None) if str(r).endswith("/run") and (r, PAI.source, None) in g),
                       None)
            if run is not None:
                parts.append((part, g, str(run)))
        if not parts:
            continue
        sealed = sealing.seal_parts(run_id, parts)
        extra = Graph()
        for (part, g, iri), row in zip(parts, sealed):
            (d / part / "record.ttl").write_text(g.serialize(format="turtle"))
            run = URIRef(iri)
            for p in (PAI.digest, PAI.previousDigest):
                for o in g.objects(run, p):
                    extra.add((run, p, o))
        sealing.previous_node(extra, sealed)
        with open(d / "merged.ttl", "a") as f:
            f.write("\n" + extra.serialize(format="nt"))
        if (d / "merged-closed.nt").exists():
            with open(d / "merged-closed.nt", "a") as f:
                f.write(extra.serialize(format="nt"))
        logger.info("sealed %s: %s", run_id, [(r["part"], r["digest"][:19]) for r in sealed])


if __name__ == "__main__":
    main()
