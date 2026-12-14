import json
import sys
import time
from pathlib import Path

from pyshacl import validate
from rdflib import RDF, Graph, Namespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from closure import ONTOLOGY, terminology_graph
from inference import published

PAI = Namespace("https://w3id.org/prov-voc#")
PROV = Namespace("http://www.w3.org/ns/prov#")
SH = Namespace("http://www.w3.org/ns/shacl#")


def broken(g):
    out = {}
    check = next(g.subjects(RDF.type, PAI.Check), None)
    if check is not None:
        h = Graph() + g
        h.remove((check, PAI.outcome, None))
        out["check without outcome"] = h
    call = next(g.subjects(RDF.type, PAI.ModelCall), None)
    if call is not None:
        h = Graph() + g
        h.remove((call, PAI.usedModel, None))
        out["model call without model"] = h
    e, src = next(((s, o) for s, o in g.subject_objects(PROV.wasDerivedFrom)), (None, None))
    if e is not None:
        h = Graph() + g
        h.add((e, PAI.dependsOn, src))
        out["asserted dependence"] = h
    return out


def run_shapes(data, shapes, ont):
    t0 = time.perf_counter()
    ok, report, _ = validate(data, shacl_graph=shapes, ont_graph=ont, inference="none", advanced=True)
    messages = sorted({str(report.value(r, SH.resultMessage)) for r in report.subjects(RDF.type, SH.ValidationResult)})
    return ok, messages, time.perf_counter() - t0


def main(dest):
    shapes = Graph().parse(ONTOLOGY / "prov-voc-shapes.ttl")
    ont = terminology_graph()
    rows = []
    for d, meta in published():
        g = Graph().parse(d / "merged.ttl")
        ok, messages, seconds = run_shapes(g, shapes, ont)
        row = {"run": d.name, "conforms": ok, "messages": messages[:5], "seconds": round(seconds, 2), "broken": {}}
        for name, h in broken(g).items():
            bok, bmsg, _ = run_shapes(h, shapes, ont)
            row["broken"][name] = {"rejected": not bok, "messages": bmsg[:3]}
        rows.append(row)
        print(d.name, ok, row["seconds"], {k: v["rejected"] for k, v in row["broken"].items()}, flush=True)
    Path(dest).write_text(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
