import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

from rdflib import RDF, Graph, URIRef

sys.path.insert(0, str(Path(__file__).resolve().parent))
from inference import LINEAGE, PAI, PROV, final_claims, published, reach, walk


def run(d):
    g = Graph().parse(d / "merged.ttl")
    tool_outputs = {e for e, a in g.subject_objects(PROV.wasGeneratedBy) if (a, RDF.type, PAI.ToolCall) in g}
    lineage = defaultdict(set)
    edges = 0
    for p in LINEAGE:
        for s, o in g.subject_objects(p):
            if isinstance(s, URIRef) and isinstance(o, URIRef):
                lineage[s].add(o)
                edges += 1
    adj = defaultdict(set)
    for s, p, o in g:
        if p != RDF.type and isinstance(o, URIRef) and isinstance(s, URIRef):
            adj[s].add(o)
    claims = final_claims(g)
    t0 = time.perf_counter()
    for c in claims:
        walk(lineage, c) & tool_outputs
    traverse = (time.perf_counter() - t0) / max(len(claims), 1)
    t0 = time.perf_counter()
    for c in claims:
        walk(adj, c)
    untyped = (time.perf_counter() - t0) / max(len(claims), 1)
    t0 = time.perf_counter()
    closure = {n: walk(lineage, n) for n in list(lineage)}
    build = time.perf_counter() - t0
    rows = sum(len(v) for v in closure.values())
    t0 = time.perf_counter()
    for c in claims:
        closure.get(c, set()) & tool_outputs
    lookup = (time.perf_counter() - t0) / max(len(claims), 1)
    same = sum(closure.get(c, set()) == reach(g, c, LINEAGE) == walk(lineage, c) for c in claims)
    return {"run": d.name, "claims": len(claims), "edges": edges, "closure_rows": rows,
            "build_s": build, "traverse_s": traverse, "untyped_s": untyped, "lookup_s": lookup, "same": same}


def main(dest):
    out = [run(d) for d, _ in published()]
    Path(dest).write_text(json.dumps(out, indent=1))
    med = lambda k: statistics.median(r[k] for r in out)
    print(len(out), "records", "edges", med("edges"), "rows", med("closure_rows"),
          "ratio", statistics.median(r["closure_rows"] / r["edges"] for r in out),
          "build ms", 1000 * med("build_s"), "traverse ms", 1000 * med("traverse_s"),
          "untyped ms", 1000 * med("untyped_s"), "lookup us", 1e6 * med("lookup_s"),
          "same", sum(r["same"] for r in out), "/", sum(r["claims"] for r in out))


if __name__ == "__main__":
    main(sys.argv[1])
