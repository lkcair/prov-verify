import json
import sys
from collections import defaultdict
from decimal import InvalidOperation
from itertools import combinations
from pathlib import Path

from rdflib import RDF, RDFS, Graph, Literal, URIRef

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from inference import LINEAGE, PAI, PROV, reach
from vendor import report_figure as fig

SCALES = (1.0, 1e3, 1e6, 1e9)
KNOWN = URIRef(str(PAI) + "knownBy")


def figures(text):
    out = []
    for m in fig.FIGURE.finditer(fig.NOT_FIGURES.sub(" ", text or "")):
        parsed = fig.parse_figure(m.group(0))
        if parsed:
            out.append((m.group(0).strip(), parsed))
    return out


def values_of(text):
    out = [v for v, _ in fig.numbers(text)]
    for line in (text or "").splitlines():
        for cell in line.replace("|", ",").replace("\t", ",").split(","):
            try:
                out.append(float(cell.strip().lstrip("$").rstrip("%")))
            except ValueError:
                continue
    return out


def same(value, parsed):
    try:
        return fig._same_tie(value, *parsed)
    except (InvalidOperation, ValueError, OverflowError, ZeroDivisionError):
        return False


def match(parsed, values):
    if any(same(v, parsed) for v in values):
        return "value"
    if parsed[2] == 1 and any(same(v / s, parsed) for v in values for s in SCALES[1:]):
        return "scaled"
    return None


def computed(parsed, values):
    pool = sorted({v for v in values if v}, key=abs, reverse=True)[:120]
    for a, b in combinations(pool, 2):
        for x, y in ((a, b), (b, a)):
            if y and (same(100 * x / y, parsed) or same(100 * (x - y) / abs(y), parsed) or same(x / y, parsed)):
                return True
    return False


def writers(events):
    node, out = {}, {}
    for e in events:
        if e["kind"] == "chain_start" and e.get("langgraph_node"):
            node[e["run_id"]] = e["langgraph_node"]
        if e["kind"] == "chain_end" and e["run_id"] in node:
            for key in e.get("writes") or []:
                out[key] = node[e["run_id"]]
    return out


def tool_results(events):
    start, out = {}, defaultdict(list)
    for e in events:
        if e["kind"] == "tool_start":
            start[e["run_id"]] = (e.get("langgraph_checkpoint_ns") or e.get("langgraph_node") or "").split(":")[0]
        if e["kind"] == "tool_end" and e["run_id"] in start:
            out[start[e["run_id"]]].append((e["run_id"], e.get("output") or ""))
    return out


def latest(g):
    out = {}
    for e in g.subjects(RDF.type, PROV.Entity):
        name = str(e).rsplit("/", 1)[-1]
        if name.startswith("state-"):
            key, version = name[6:].rsplit("-", 1)
            if int(version) >= out.get(key, (0, None))[0]:
                out[key] = (int(version), e)
    return {k: e for k, (_, e) in out.items()}


def link(g, source, target):
    node = URIRef(f"{source}-from-{str(target).rsplit('/', 1)[-1]}")
    g.add((source, PROV.wasDerivedFrom, target))
    g.add((source, PROV.qualifiedDerivation, node))
    g.add((node, PROV.entity, target))
    g.add((node, KNOWN, Literal("inferred")))


def agent_tools(run_dir, dest):
    run_dir = Path(run_dir)
    g = Graph().parse(run_dir / "adk" / "record.ttl")
    agents = {str(g.value(a, RDFS.label)) for a in g.subjects(RDF.type, PAI.Agent)}
    results = []
    for e, call in g.subject_objects(PROV.wasGeneratedBy):
        if (call, RDF.type, PAI.ToolCall) in g:
            by = {str(g.value(a, RDFS.label)) for a in g.objects(call, PROV.wasAssociatedWith)}
            results.append({"entity": e, "tool": str(g.value(call, RDFS.label)), "by": by, "text": str(g.value(e, PROV.value) or ""),
                            "ended": str(g.value(call, PROV.endedAtTime))})
    outputs = sorted((r for r in results if r["tool"] in agents), key=lambda r: r["ended"])
    origins = [r for r in results if r["tool"] not in agents]
    final = {}
    for r in outputs:
        final[r["tool"]] = r
    outputs = sorted(final.values(), key=lambda r: r["ended"])
    targets = {r["entity"] for r in origins}
    before = [bool(reach(g, r["entity"], LINEAGE) & targets) for r in outputs]
    report, earlier = {}, []
    for r in outputs:
        own = [o for o in origins if r["tool"] in o["by"]]
        rows = []
        for said, parsed in figures(r["text"]):
            how = None
            if own:
                every = [v for o in own for v in values_of(o["text"])]
                how = match(parsed, every) or ("computed" if computed(parsed, every) else None)
                for o in own:
                    if how in ("value", "scaled") and match(parsed, values_of(o["text"])):
                        link(g, r["entity"], o["entity"])
            else:
                for prior in earlier:
                    if match(parsed, [float(p[0]) * p[2] for _, p in figures(prior["text"])]):
                        how = "read"
                        link(g, r["entity"], prior["entity"])
            rows.append(how)
        report[r["tool"]] = {"numbers": len(rows), "own_tool_results": len(own),
                             **{k: rows.count(k) for k in ("value", "scaled", "computed", "read")}, "unbound": rows.count(None)}
        earlier.append(r)
    after = [bool(reach(g, r["entity"], LINEAGE) & targets) for r in outputs]
    out = {"outputs": len(outputs), "origins": len(origins), "reach_recorded": sum(before), "reach_inferred": sum(after),
           "per_output": report}
    (run_dir / "adk" / "record-inferred.ttl").write_text(g.serialize(format="turtle"))
    Path(dest).write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


def main(run_dir, first, later, dest):
    run_dir = Path(run_dir)
    part = next(p for p in ("langgraph", "adk") if (run_dir / p / "record.ttl").exists())
    g = Graph().parse(run_dir / part / "record.ttl")
    events = [json.loads(line) for line in open(run_dir / part / "events.jsonl")]
    state = json.loads((run_dir / "state.json").read_text())
    wrote, results, entity = writers(events), tool_results(events), latest(g)
    by_id = {str(e).rsplit("/", 1)[-1][:-7]: e for e in g.subjects(RDF.type, PROV.Entity) if str(e).endswith("-result")}
    outputs = {e for e, a in g.subject_objects(PROV.wasGeneratedBy) if (a, RDF.type, PAI.ToolCall) in g}
    before = {k: bool(reach(g, entity[k], LINEAGE) & outputs) for k in first + later if k in entity}
    report = {}
    for key in first:
        own = results.get(wrote.get(key), [])
        values = {rid: values_of(text) for rid, text in own}
        every = [v for vs in values.values() for v in vs]
        rows = []
        for said, parsed in figures(state.get(key)):
            how = match(parsed, every) or ("computed" if computed(parsed, every) else None)
            rows.append(how)
            for rid, vs in values.items():
                if how in ("value", "scaled") and match(parsed, vs) and rid in by_id:
                    link = URIRef(f"{entity[key]}-from-{rid}")
                    g.add((entity[key], PROV.wasDerivedFrom, by_id[rid]))
                    g.add((entity[key], PROV.qualifiedDerivation, link))
                    g.add((link, PROV.entity, by_id[rid]))
                    g.add((link, KNOWN, Literal("inferred")))
        report[key] = {"agent": wrote.get(key), "numbers": len(rows), "value": rows.count("value"),
                       "scaled": rows.count("scaled"), "computed": rows.count("computed"), "unbound": rows.count(None)}
    read = " ".join(str(state.get(k) or "") for k in first)
    said_before = [float(p[0]) * p[2] for _, p in figures(read)]
    for key in later:
        rows = [bool(match(parsed, said_before)) for _, parsed in figures(state.get(key))]
        report[key] = {"agent": wrote.get(key), "numbers": len(rows), "in_reports_read": sum(rows)}
    after = {k: bool(reach(g, entity[k], LINEAGE) & outputs) for k in before}
    out = {"outputs": len(before), "reach_recorded": sum(before.values()), "reach_inferred": sum(after.values()),
           "per_output": report}
    (run_dir / part / "record-inferred.ttl").write_text(g.serialize(format="turtle"))
    Path(dest).write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    if len(sys.argv) == 3:
        agent_tools(sys.argv[1], sys.argv[2])
    else:
        main(sys.argv[1], sys.argv[2].split(","), sys.argv[3].split(","), sys.argv[4])
