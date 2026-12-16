"""Convert, check, close, and merge the records of one lab run, then ask the competency questions.

A run has one part per framework: runs/<run id>/langgraph and runs/<run id>/adk. Each part is converted
twice, by the format converter of its spans alone and by its framework converter, as in PROV-VOC.
"""

import json
import logging
import sys
import time
from pathlib import Path

from rdflib import Graph

from . import graph
from .config import QUERIES, RUNS
from .converters import adk, otel_genai

logger = logging.getLogger(__name__)
CONVERTERS = {"adk": adk.convert}


def register(part, convert):
    CONVERTERS[part] = convert


def convert_part(run_dir, part):
    d = Path(run_dir) / part
    t0 = time.perf_counter()
    full = CONVERTERS[part](d)
    t1 = time.perf_counter()
    spans = otel_genai.convert(d)
    for name, rec in (("record", full), ("spans", spans)):
        (d / f"{name}.ttl").write_text(rec.turtle())
    return {"record": full, "spans": spans, "convert_s": round(t1 - t0, 3)}


def check_and_close(rec_graph):
    ok, messages = graph.check(rec_graph)
    t0 = time.perf_counter()
    closed = graph.close(graph.with_ontology(rec_graph))
    return {"conforms": ok, "messages": messages[:20], "closed": closed,
            "close_s": round(time.perf_counter() - t0, 3)}


def questions():
    text = QUERIES.read_text()
    prefixes = "PREFIX provvoc: <https://w3id.org/prov-voc#>\nPREFIX prov: <http://www.w3.org/ns/prov#>\n" \
               "PREFIX col: <https://w3id.org/prov-voc-collab#>\nPREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
    out = []
    for block in text.split("\n\n"):
        lines = block.strip().splitlines()
        if not lines or not lines[0].startswith("# CQ"):
            continue
        title = lines[0][2:].strip()
        needs = next((l.split(":", 1)[1].split() for l in lines if l.startswith("# needs:")), [])
        query = "\n".join(l for l in lines if not l.startswith("#"))
        out.append({"id": title.split()[0], "title": title, "needs": needs, "sparql": prefixes + query})
    return out


def ask(closed, run_iri=None, limit=50):
    answers = []
    for q in questions():
        t0 = time.perf_counter()
        rows = list(closed.query(q["sparql"]))
        vars_ = [str(v) for v in rows[0].labels] if rows else []
        table = [{k: (str(r[k]) if r[k] is not None else None) for k in vars_} for r in rows]
        if run_iri:
            table = [r for r in table if r.get("run") in (None, run_iri)]
        answered = bool(table) and all(any(r.get(n.lstrip("?")) for r in table) for n in q["needs"])
        answers.append({**{k: q[k] for k in ("id", "title", "needs", "sparql")}, "answered": answered,
                        "rows": table[:limit], "count": len(table), "query_s": round(time.perf_counter() - t0, 3)})
    return answers


def main(run_id, part="adk"):
    logging.basicConfig(level="INFO")
    out = convert_part(RUNS / run_id, part)
    for name in ("spans", "record"):
        rec = out[name]
        res = check_and_close(rec.g)
        ans = ask(res["closed"], str(rec.run))
        print(name, "triples", len(rec.g), "closed", len(res["closed"]), "conforms", res["conforms"],
              "close_s", res["close_s"], "answered", sum(a["answered"] for a in ans), "of", len(ans))
        for m in res["messages"][:8]:
            print("   shape:", m)
        print("   ", " ".join(f"{a['id']}{'+' if a['answered'] else '-'}" for a in ans))


if __name__ == "__main__":
    main(*sys.argv[1:])
