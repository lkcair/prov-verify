import json
import sys
from collections import Counter
from pathlib import Path

from rdflib import Graph

sys.path.insert(0, str(Path(__file__).resolve().parent))
from closure import Terminology, fast_close
from inference import published

PREFIX = """PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX provvoc: <https://w3id.org/prov-voc#>
PREFIX collab: <https://w3id.org/prov-voc-collab#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
"""

Q1 = """SELECT ?sentence ?agent WHERE {
 ?check a provvoc:Check ;
  rdfs:label ?label ;
  provvoc:outcome "pass" ;
  provvoc:checked ?sentence ;
  prov:used ?evidence .
 FILTER(STRSTARTS(?label,
  "statement match"))
 ?approval collab:approved ?sentence .
 ?evidence prov:wasAttributedTo ?agent }"""

Q2 = """SELECT DISTINCT ?sentence WHERE {
 ?sentence provvoc:dependsOn ?item .
 ?item rdfs:seeAlso ?filing .
 FILTER(CONTAINS(STR(?filing),
  "aapl-20260627")) }"""

Q2_DIRECT = """SELECT DISTINCT ?sentence WHERE {
 ?sentence prov:wasDerivedFrom ?item .
 ?item rdfs:seeAlso ?filing .
 FILTER(CONTAINS(STR(?filing),
  "aapl-20260627")) }"""

Q3_CHECKS = """SELECT ?label ?outcome ?by WHERE {
 ?check a provvoc:Check ;
  provvoc:checked <%s> ;
  rdfs:label ?label ;
  provvoc:outcome ?outcome ;
  prov:wasAssociatedWith ?by }"""

Q3_ACC = """SELECT DISTINCT ?agent WHERE {
 <%s> provvoc:accountableAgent ?agent }"""

EXAMPLE_RUN = "lab-20261109T191104-6ffa6e"
EXAMPLE_SENTENCE = "claim-d1-C1"


def short(uri):
    return str(uri).rstrip("/").rsplit("/", 1)[-1]


def final_names(d):
    from inference import final_claims
    g = Graph().parse(d / "merged.ttl")
    return g, {str(c) for c in final_claims(g)}


def main(dest):
    term = Terminology()
    a1_numbers, a1_agents, a1_runs = 0, Counter(), set()
    a2_direct, a2_inferred, a2_runs = set(), set(), set()
    a3 = {}
    for d, meta in published():
        g, final = final_names(d)
        for row in g.query(PREFIX + Q1):
            if str(row.sentence) in final:
                a1_numbers += 1
                a1_agents[short(row.agent)] += 1
                a1_runs.add(d.name)
        direct = {str(r.sentence) for r in g.query(PREFIX + Q2_DIRECT)} & final
        closed = fast_close(g, term)
        inferred = ({str(r.sentence) for r in closed.query(PREFIX + Q2)} & final) | direct
        a2_direct |= {(d.name, s) for s in direct}
        a2_inferred |= {(d.name, s) for s in inferred}
        if inferred:
            a2_runs.add(d.name)
        if d.name == EXAMPLE_RUN:
            sentence = next(s for s in final if s.endswith(EXAMPLE_SENTENCE))
            checks = sorted({(str(r.label), str(r.outcome), short(r.by))
                             for r in closed.query(PREFIX + Q3_CHECKS % sentence)})
            acc = sorted({short(r.agent) for r in closed.query(PREFIX + Q3_ACC % sentence)})
            a3 = {"run": d.name, "sentence": short(sentence), "checks": checks, "accountable": acc,
                  "ticker": meta.get("ticker")}
    out = {"queries": {"a1": Q1, "a2": Q2, "a3_checks": Q3_CHECKS % "<sentence>", "a3_acc": Q3_ACC % "<sentence>"},
           "a1": {"numbers": a1_numbers, "runs": len(a1_runs), "agents": dict(a1_agents.most_common())},
           "a2": {"direct": len(a2_direct), "inferred": len(a2_inferred), "runs": len(a2_runs)},
           "a3": a3}
    Path(dest).write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "queries"}, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
