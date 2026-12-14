import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

from rdflib import RDF, Graph, URIRef

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
from closure import Terminology, fast_close
from inference import LINEAGE, PROV, walk

PARTS = {"tradingagents": ("ta-20261208T", "langgraph"), "adk": ("adk-20261208T", "adk")}


def measure(path, term):
    g = Graph().parse(path)
    lineage, edges = defaultdict(set), 0
    for p in LINEAGE:
        for s, o in g.subject_objects(p):
            if isinstance(s, URIRef) and isinstance(o, URIRef):
                lineage[s].add(o)
                edges += 1
    entities = [s for s in g.subjects(RDF.type, PROV.Entity) if isinstance(s, URIRef)]
    t0 = time.perf_counter()
    for e in entities:
        walk(lineage, e)
    traverse = (time.perf_counter() - t0) / max(len(entities), 1)
    closure = {n: walk(lineage, n) for n in list(lineage)}
    t0 = time.perf_counter()
    for e in entities:
        closure.get(e)
    lookup = (time.perf_counter() - t0) / max(len(entities), 1)
    facts = len(g)
    t0 = time.perf_counter()
    closed = fast_close(g, term)
    seconds = time.perf_counter() - t0
    return {"facts": facts, "closed": len(closed), "close_s": seconds, "edges": edges,
            "rows": sum(len(v) for v in closure.values()), "traverse_us": traverse * 1e6, "lookup_us": lookup * 1e6}


def main():
    term, out = Terminology(), {}
    for system, (prefix, part) in PARTS.items():
        rows = []
        for d in sorted((ROOT / "data" / "third" / "runs").glob(prefix + "*")):
            record = d / part / "record.ttl"
            if record.exists() and (d / "state.json").exists() and not (d / "declared").exists():
                rows.append(measure(record, term))
        out[system] = {"records": len(rows), **{k: round(statistics.median(r[k] for r in rows), 3) for k in rows[0]}}
        print(system, out[system])
    (ROOT / "data" / "third-cost.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
