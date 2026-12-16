"""Evidence for gold, infer, check, and seal on one recorded run, with a success and a detected failure for each.

    python -m shared.check_layers <run> [claim id, default C3]   (in the labterminal-lab container)

Gold: the schema of a site, the run's vertices and edges, and the path in gold from a sentence of the report to the
document or tool result it rests on. Infer: the axioms that state dependence and accountability, and the relations of
that sentence as the record wrote them and after the OWL 2 RL closure. Check: the SHACL report of the record, then of
three altered copies (a check with no outcome, a dependence asserted instead of inferred, a model call with no model),
each of which must fail. Seal: the chain check of the run, then a copy with one recorded value changed, whose value
digest and record digest must no longer verify. Nothing on disk is changed: the altered records are copies in memory.
"""

import json
import re
import sys
from collections import deque

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import PROV, RDF

from common import runlog
from provvoc import deployment, graph
from provvoc.config import ONTOLOGY
from provdist import gold as goldmod
from shared import sealing

PAI = "https://w3id.org/prov-voc#"
P = lambda x: URIRef(PAI + x)


def short(x):
    return re.sub(r"https://w3id\.org/prov-voc/run/[^/]+/[^/]+/", "run:", str(x))


def gold_part(run, claim_iri):
    g = goldmod.Gold()
    n = g.site_of(run)
    cur = g.sites[n].reader().cursor()
    cur.execute("SELECT count(*) FROM vertex WHERE run = %s", (run,))
    vertices = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM adjacency WHERE run = %s", (run,))
    edges = cur.fetchone()[0]
    cur.execute("SELECT id FROM vertex WHERE iri = %s", (claim_iri,))
    row = cur.fetchone()
    path = []
    if row:
        # breadth first along the stored dependency edges until a document (a vertex shared across runs) or a tool result
        start = row[0]
        prev, seen, q, goal = {start: None}, {start}, deque([start]), None
        while q and goal is None:
            u = q.popleft()
            cur.execute("SELECT e.v, x.iri, x.shared FROM adjacency e JOIN vertex x ON x.id = e.v WHERE e.u = %s", (u,))
            for v, iri, shared in cur.fetchall():
                if v in seen:
                    continue
                seen.add(v)
                prev[v] = u
                if shared or iri.endswith("-result"):
                    goal = v
                    break
                q.append(v)
        node = goal
        while node is not None:
            cur.execute("SELECT iri FROM vertex WHERE id = %s", (node,))
            path.append(short(cur.fetchone()[0]))
            node = prev[node]
        path.reverse()
        cur.execute("SELECT count(*) FROM closure WHERE u = %s", (start,))
        ancestors = cur.fetchone()[0]
    else:
        ancestors = 0
    return {"site": n, "schema": goldmod.SCHEMA.strip() if hasattr(goldmod, "SCHEMA") else None,
            "run_vertices": vertices, "run_edges": edges, "claim": short(claim_iri),
            "claim_ancestors_in_closure": ancestors, "path_to_origin": path}


def infer_part(d, claim_iri):
    written = Graph().parse(str(d / "merged.ttl"), format="turtle")
    claim = URIRef(claim_iri)
    before = {p: len(list(written.objects(claim, P(p)))) for p in ("dependsOn", "accountableAgent", "derivedFrom")}
    after = {p: 0 for p in before}
    examples = []
    tgt = f"<{claim_iri}> "
    with open(d / "merged-closed.nt") as fh:
        for line in fh:
            if line.startswith(tgt):
                for p in after:
                    if f"<{PAI}{p}>" in line:
                        after[p] += 1
                        if p == "dependsOn" and len(examples) < 5:
                            examples.append(short(line.split()[2]))
    onto = ONTOLOGY.read_text()
    axioms = {}
    for prop in ("dependsOn", "accountableAgent", "derivedFrom", "informedBy"):
        m = re.search(rf"provvoc:{prop} a owl:ObjectProperty.*?\.\n", onto, re.S)
        if m:
            axioms[prop] = " ".join(m.group(0).split())
    written_total = {p: sum(1 for _ in written.triples((None, P(p), None))) for p in before}
    return {"axioms": axioms, "claim_written": before, "claim_after_closure": after,
            "claim_depends_on_examples": examples, "record_written": written_total}


def shacl(g):
    ok, messages = graph.check(g)
    return {"conforms": ok, "violations": len(messages), "messages": sorted(set(messages))[:6]}


def check_part(d):
    rec = Graph().parse(str(d / "merged.ttl"), format="turtle")
    out = {"as_recorded": shacl(rec), "altered": []}
    # 1. a check that lost its outcome
    chk = next(iter(rec.subjects(RDF.type, P("Check"))), None)
    if chk is not None:
        bad = Graph() + rec
        bad.remove((chk, P("outcome"), None))
        out["altered"].append({"change": f"removed the outcome of {short(chk)}", **shacl(bad)})
    # 2. a dependence asserted by a converter instead of inferred by the reasoner
    ent = next(iter(rec.subjects(PROV.wasGeneratedBy, None)), None)
    other = next(iter(o for o in rec.objects(None, PROV.used) if o != ent), None)
    if ent is not None and other is not None:
        bad = Graph() + rec
        bad.add((ent, P("dependsOn"), other))
        out["altered"].append({"change": f"asserted {short(ent)} dependsOn {short(other)}", **shacl(bad)})
    # 3. a model call with no model
    call = next(iter(rec.subjects(RDF.type, P("ModelCall"))), None)
    if call is not None:
        bad = Graph() + rec
        bad.remove((call, P("usedModel"), None))
        out["altered"].append({"change": f"removed the model of {short(call)}", **shacl(bad)})
    return out


def seal_part(run, d):
    chain = sealing.verify(run)
    out = {"chain": [{k: c[k] for k in ("part", "position", "length", "digest", "previous", "intact", "linked", "sealed")}
                     for c in chain]}
    e = next((c for c in chain if c["part"] == "adk"), None)
    if e is None:
        return out
    rec = Graph().parse(str(d / "adk" / "record.ttl"), format="turtle")
    run_iri = URIRef(e["iri"])
    # change one recorded value, as an edit after sealing would
    s, v = next((s, v) for s, v in rec.subject_objects(PROV.value) if (s, P("digest"), None) in rec)
    value_digest = str(rec.value(s, P("digest")))
    rec.set((s, PROV.value, Literal(str(v) + " (edited)")))
    out["tamper"] = {
        "changed": short(s),
        "value_digest_recorded": value_digest,
        "value_digest_recomputed": deployment.sha256(str(v) + " (edited)"),
        "value_digest_holds": value_digest == deployment.sha256(str(v) + " (edited)"),
        "record_digest_in_chain": e["digest"],
        "record_digest_recomputed": deployment.record_digest(rec, run_iri),
        "record_digest_holds": e["digest"] == deployment.record_digest(rec, run_iri),
    }
    return out


def main(run, claim="C3"):
    d = runlog.RUNS / run
    meta = json.loads((d / "meta.json").read_text())
    drafts = (meta.get("report") or {}).get("drafts") or 1
    claim_iri = f"https://w3id.org/prov-voc/run/google-adk/adk-{run}/entity/claim-d{drafts}-{claim}"
    out = {"run": run, "claim": claim, "gold": gold_part(run, claim_iri), "infer": infer_part(d, claim_iri),
           "check": check_part(d), "seal": seal_part(run, d)}
    print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main(*sys.argv[1:])
