import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

from rdflib import RDF, Graph, Namespace, URIRef

sys.path.insert(0, str(Path(__file__).resolve().parent))
from closure import Terminology, fast_close

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "data" / "runs"
PROV = Namespace("http://www.w3.org/ns/prov#")
PAI = Namespace("https://w3id.org/prov-voc#")
LINEAGE = (PROV.wasDerivedFrom, PROV.wasGeneratedBy, PROV.used, PROV.wasInformedBy, PROV.wasStartedBy)


def published():
    for d in sorted(RUNS.glob("lab-2026*")):
        meta_file = d / "meta.json"
        if not meta_file.exists() or not (d / "merged.ttl").exists():
            continue
        meta = json.loads(meta_file.read_text())
        if meta.get("status") == "published" and not meta.get("copy_of"):
            yield d, meta


def reach(g, start, preds):
    seen, todo = set(), [start]
    while todo:
        x = todo.pop()
        for p in preds:
            for o in g.objects(x, p):
                if isinstance(o, URIRef) and o not in seen:
                    seen.add(o)
                    todo.append(o)
    return seen


def walk(adj, start):
    seen, todo = set(), [start]
    while todo:
        x = todo.pop()
        for o in adj.get(x, ()):
            if o not in seen:
                seen.add(o)
                todo.append(o)
    return seen


def final_claims(g):
    drafts = defaultdict(list)
    for s in g.subjects(RDF.type, PROV.Entity):
        name = str(s).rsplit("/", 1)[-1]
        if name.startswith("claim-d") and "-C" in name:
            drafts[int(name[7:name.index("-C")])].append(s)
    return drafts[max(drafts)] if drafts else []


def run(d, term):
    g = Graph().parse(d / "merged.ttl")
    tool_outputs = {e for e, a in g.subject_objects(PROV.wasGeneratedBy) if (a, RDF.type, PAI.ToolCall) in g}
    adj = defaultdict(set)
    for s, p, o in g:
        if p != RDF.type and isinstance(o, URIRef) and isinstance(s, URIRef):
            adj[s].add(o)
    t0 = time.perf_counter()
    closed = fast_close(g, term)
    seconds = time.perf_counter() - t0
    rows = []
    for c in final_claims(g):
        cited = set(g.objects(c, PROV.wasDerivedFrom))
        asserted = reach(g, c, LINEAGE)
        depends = set(closed.objects(c, PAI.dependsOn))
        untyped = walk(adj, c)
        accountable = set(closed.objects(c, PAI.accountableAgent))
        acts = {x for x in asserted if (x, RDF.type, PROV.Activity) in closed}
        naive = {a for x in acts | {g.value(c, PROV.wasGeneratedBy)} for a in g.objects(x, PROV.wasAssociatedWith)}
        naive |= {b for a in list(naive) for b in reach(g, a, (PROV.actedOnBehalfOf,))}
        rows.append({
            "claim": str(c).rsplit("/", 1)[-1],
            "cited": len(cited),
            "cited_tool": len(cited & tool_outputs),
            "asserted_tool": len(asserted & tool_outputs),
            "depends_tool": len(depends & tool_outputs),
            "untyped_tool": len(untyped & tool_outputs),
            "untyped_nodes": len(untyped),
            "asserted_nodes": len(asserted),
            "depends": len(depends),
            "accountable": len(accountable),
            "naive_accountable": len(naive),
            "same_accountable": accountable == naive,
            "depends_only": len((depends - asserted) & tool_outputs),
        })
    inferred = {p: sum(1 for _ in closed.triples((None, p, None))) for p in (PAI.dependsOn, PAI.accountableAgent)}
    return {"run": d.name, "facts": len(g), "closed": len(closed), "seconds": round(seconds, 3),
            "tool_outputs": len(tool_outputs), "depends_on": inferred[PAI.dependsOn],
            "accountable_agent": inferred[PAI.accountableAgent], "claims": rows}


def main(dest):
    term = Terminology()
    out = []
    for d, meta in published():
        r = run(d, term)
        r["ticker"] = meta.get("ticker")
        out.append(r)
        cl = r["claims"]
        print(d.name, r["facts"], r["closed"], r["seconds"], len(cl),
              statistics.median([x["cited_tool"] for x in cl]) if cl else None,
              statistics.median([x["asserted_tool"] for x in cl]) if cl else None,
              statistics.median([x["depends_tool"] for x in cl]) if cl else None,
              statistics.median([x["untyped_tool"] for x in cl]) if cl else None, flush=True)
    Path(dest).write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
