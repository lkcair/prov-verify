import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from rdflib import RDF, RDFS, Graph

sys.path.insert(0, str(Path(__file__).resolve().parent))
from closure import Terminology, fast_close
from inference import LINEAGE, PAI, PROV, final_claims, published, reach

ROOT = Path(__file__).resolve().parent.parent
WRITER = {"digit", "wrong", "unit", "period", "source"}
LEVELS = ("recorded", "declared", "matched", "rules")


def errors():
    valid = {(r["run"], r["id"]): r.get("valid", True) for r in json.loads((ROOT / "data" / "levels-local.json").read_text())
             if r["set"] == "judge-u"}
    out = defaultdict(list)
    for run, cases in json.loads((ROOT / "data" / "judge-u" / "key.json").read_text()).items():
        for k in cases:
            if k["kind"] != "control" and valid[(run, k["id"])]:
                out[(run, k["claim"])].append("writer" if k["kind"] in WRITER else (k.get("by") or "research_team"))
    return out


def changed_items():
    valid = {(r["run"], r["id"]): r.get("valid", True) for r in json.loads((ROOT / "data" / "levels-local.json").read_text())
             if r["set"] == "judge-u"}
    cases = json.loads((ROOT / "data" / "judge-u" / "cases.json").read_text())
    out = defaultdict(list)
    for run, keys in json.loads((ROOT / "data" / "judge-u" / "key.json").read_text()).items():
        changed = {c["id"]: list(c["changed"]) for c in cases[run]}
        for k in keys:
            if k["kind"] != "control" and k["kind"] not in WRITER and valid[(run, k["id"])]:
                out[run].append((k["claim"], changed[k["id"]], k.get("by") or "research_team"))
    return out


def marks(g):
    out = {}
    for p in {p for p in g.predicates() if str(p).endswith("knownBy")}:
        for node, mark in g.subject_objects(p):
            for source in g.subjects(PROV.qualifiedDerivation, node):
                out[(source, g.value(node, PROV.entity))] = str(mark)
    return out


def without(g, known, dropped):
    h = Graph()
    for t in g:
        if not (t[1] == PROV.wasDerivedFrom and known.get((t[0], t[2])) in dropped):
            h.add(t)
    return h


def agreement(g, known, tally):
    for (item, other), mark in known.items():
        name, target = str(item).rsplit("/", 1)[-1], str(other).rsplit("/", 1)[-1]
        if mark != "inferred" or not name.startswith("evidence-"):
            continue
        value, content = g.value(item, PROV.value), g.value(other, PROV.value)
        if value is None or content is None:
            continue
        tally["joined_records|n"] += 1
        if target.startswith("evidence-"):
            tally["joined_records|agree"] += str(value) == str(content)
        else:
            tally["joined_records|agree"] += str(value)[:40] in str(content)


def main(dest):
    term, injected, items = Terminology(), errors(), changed_items()
    tally, docs = Counter(), {level: defaultdict(set) for level in LEVELS}
    for d, _ in published():
        g = Graph().parse(d / "merged.ttl")
        known = marks(g)
        agreement(g, known, tally)
        graphs = {"recorded": without(g, known, {"declared", "inferred"}), "declared": without(g, known, {"inferred"}),
                  "matched": g}
        closed = fast_close(g, term)
        outputs = {e for e, a in g.subject_objects(PROV.wasGeneratedBy) if (a, RDF.type, PAI.ToolCall) in g}
        sentences = {"C" + str(c).rsplit("-C", 1)[1]: c for c in final_claims(g)}
        for claim, changed, agent in items.get(d.name, []):
            cited = [e for e in g.objects(sentences[claim], PROV.wasDerivedFrom)
                     if str(e).rsplit("/", 1)[-1].replace("evidence-", "") in changed]
            assert cited, "a changed item is not cited by its sentence"
            for group in ("item", f"item_{agent}"):
                tally[f"{group}|n"] += 1
                for level in ("recorded", "declared", "matched"):
                    tally[f"{group}|{level}"] += all(bool(reach(graphs[level], e, LINEAGE) & outputs) for e in cited)
        for c in final_claims(g):
            reached = {level: reach(h, c, LINEAGE) for level, h in graphs.items()}
            reached["rules"] = reached["matched"] | set(closed.objects(c, PAI.dependsOn))
            if reached["matched"] & outputs and not reached["declared"] & outputs:
                cited = [str(o).rsplit("/", 1)[-1].replace("evidence-", "") for o in g.objects(c, PROV.wasDerivedFrom)]
                tally["joined|desk" if any(x[:1] in ("F", "S") for x in cited) else "joined|findings"] += 1
            name = "C" + str(c).rsplit("-C", 1)[1]
            agents = injected.get((d.name, name), [])
            groups = ["sentences"] + ["writer" if a == "writer" else "before" for a in agents] + [a for a in agents if a != "writer"]
            for group in groups:
                tally[f"{group}|n"] += 1
                for level in LEVELS:
                    found = reached[level] & outputs
                    tally[f"{group}|{level}"] += bool(found)
                    tally[f"{group}|{level}_outputs"] += len(found)
                tally[f"{group}|rules_add"] += len(reached["rules"] & outputs) > len(reached["matched"] & outputs)
            for level in LEVELS:
                graph = closed if level == "rules" else graphs[level]
                for node in reached[level]:
                    for doc in graph.objects(node, RDFS.seeAlso):
                        docs[level][str(doc)].add(f"{d.name}|{name}")
    shared = [doc for doc, s in docs["rules"].items() if len({k.split("|")[0] for k in s}) > 1]
    filing = next(doc for doc in shared if "aapl-20260627" in doc)
    out = {"reach": dict(tally), "shared_documents": len(shared),
           "pairs": {level: sum(len(docs[level][doc]) for doc in shared) for level in LEVELS},
           "filing": {level: len(docs[level][filing]) for level in LEVELS}}
    Path(dest).write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "reach"}))
    print({k: v for k, v in tally.items() if k.startswith(("sentences", "before"))})


if __name__ == "__main__":
    main(sys.argv[1])
