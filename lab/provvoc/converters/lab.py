"""The lab report on LangGraph: the PROV-VOC LangGraph converter plus the facts this application declares.

Declared through LangChain custom events, each written in PROV, PROV-VOC, and PROV-VOC-Collab terms:
evidence items (entities derived from the tool result or A2A artifact that holds them), claims (derived
from the evidence they cite, revisions of the same claim in the previous draft), one check per claim and
method, the A2A messages to the ADK research team, and the bridge's authorization of every model call.
"""

import json
from collections import defaultdict

from rdflib import RDF, RDFS, Literal, Namespace, URIRef

from .. import collab
from ..config import COL, PAI, PROV
from ..spans import seconds
from . import a2a, langgraph

DCT = Namespace("http://purl.org/dc/terms/")
VERDICT_OUTCOME = {"supported": "pass", "partially_supported": "pass", "unsupported": "fail", "contradicted": "fail"}


def convert(run_dir, adk_events=None):
    rec = langgraph.convert(run_dir)
    rec.g.bind("dcterms", DCT)
    rec.g.bind("col", COL)
    ev = [json.loads(line) for line in open(run_dir / "events.jsonl")]
    head = ev[0]
    collab.requester(rec, head.get("requester"))
    starts = {e["run_id"]: e for e in ev if e["kind"] == "chain_start"}

    def step_of(rid):
        return rec.iri("step", rid)

    def latest_node(name, t):
        found = [e for e in ev if e["kind"] == "chain_start" and e.get("name") == name and e.get("langgraph_node") == name
                 and seconds(e["time"]) <= seconds(t)]
        return step_of(found[-1]["run_id"]) if found else None

    for e in ev:
        if e["kind"] == "model_end" and e.get("authorization"):
            collab.authorize(rec, step_of(e["run_id"]), e)

    # the A2A messages to the ADK research team, joined with the task starts the ADK side logged
    rows = [e for e in ev if e["kind"] == "a2a"]
    turns, artifacts = {}, []
    if rows and adk_events:
        task_starts = [{"message_id": (e.get("a2a") or {}).get("message_id"), "trace_id": e["trace_id"], "time": e["time"]}
                       for e in adk_events if e["kind"] == "task_start" and (e.get("a2a") or {}).get("message_id")]
        sent = {r["body"]["params"]["message"]["messageId"] for r in rows
                if r["direction"] == "request" and (r.get("body") or {}).get("method") == "SendMessage"}
        task_starts = [s for s in task_starts if s["message_id"] in sent]
        turns, artifacts, _ = a2a.add(rec, rows, task_starts, "coordinator")

    results = defaultdict(list)
    for s, _, o in rec.g.triples((None, PROV.value, None)):
        if (s, PROV.wasGeneratedBy, None) in rec.g:
            results[str(o)].append(s)
    art_values = [(art, value) for _, art, value, _ in artifacts]

    evidence = {}
    for e in ev:
        if e["kind"] != "evidence":
            continue
        by = rec.agent(e["by"])
        for item in e["items"]:
            ent = rec.entity(f"evidence-{item['id']}", PROV.Entity, item.get("title") or item["id"], item.get("statement"))
            rec.link(ent, PROV.wasAttributedTo, by)
            for key in ("url", "api_url"):
                if item.get(key):
                    rec.g.add((ent, RDFS.seeAlso, URIRef(item[key])))
            rec.set(ent, DCT.source, item.get("source"))
            rec.set(ent, DCT.issued, item.get("as_of"))
            rec.set(ent, DCT.type, item.get("kind"))
            rec.set(ent, DCT.identifier, item.get("accession"))
            rec.set(ent, DCT.subject, item.get("concept"))
            rec.set(ent, DCT.temporal, item.get("period"))
            rec.set(ent, DCT.date, item.get("fetched_at"))
            statement = item.get("statement") or ""
            holder = next((s for value, subjects in results.items() if statement and statement in value
                           for s in subjects if (s, RDF.type, PAI.Message) not in rec.g), None)
            if holder is None:
                holder = next((art for art, value in art_values if statement and statement[:80] in value), None)
                rec.derived(ent, holder, "inferred")
            else:
                rec.derived(ent, holder, "declared")
            evidence[item["id"]] = ent
        # a computed item is derived from the items it names, as the tool that computed it declares
        for item in e["items"]:
            for j in item.get("inputs", []):
                rec.derived(evidence[item["id"]], evidence.get(j), "declared")

    claims, final = {}, []
    for e in ev:
        if e["kind"] != "claims":
            continue
        node = latest_node("writer", e["time"])
        final = []
        for c in e["claims"]:
            ent = rec.entity(f"claim-d{e['draft']}-{c['id']}", PROV.Entity, c["text"][:90], c["text"])
            rec.generated(ent, node)
            rec.link(ent, PROV.wasAttributedTo, rec.agent(e["by"]))
            rec.set(ent, DCT.type, c.get("type"))
            for i in c.get("evidence", []):
                rec.derived(ent, evidence.get(i), "declared")
            prior = claims.get((e["draft"] - 1, c["id"]))
            rec.link(ent, PROV.wasRevisionOf, prior)
            claims[(e["draft"], c["id"])] = ent
            final.append(ent)

    for e in ev:
        if e["kind"] != "claim_check":
            continue
        claim = claims.get((e["draft"], e["claim"]))
        node = latest_node("verify", e["time"])
        check = rec.step(f"{e['run_id']}-{e['by']}-{e['claim']}-d{e['draft']}", PAI.Check, node,
                         f"{e['method']} of {e['claim']}", e["time"], e["time"], "completed")
        rec.link(check, PROV.wasAssociatedWith, rec.agent(e["by"]))
        rec.link(check, PAI.checked, claim)
        # PROV-VOC outcomes are pass or fail; the verifier's graded verdict stays in the reason and the claim's trust level
        rec.set(check, PAI.outcome, VERDICT_OUTCOME.get(e["outcome"], e["outcome"]))
        rec.set(check, PAI.reason, e.get("reason") if e["by"] != "verifier" else f"{e['outcome']}: {e.get('reason', '')}")
        rec.set(check, PAI.iteration, e["draft"])
        if e["by"] == "verifier" and claim is not None:
            rec.set(claim, PAI.trustLevel, e["outcome"])
            if e.get("confidence") is not None:
                rec.g.add((claim, PAI.score, Literal(str(round(float(e["confidence"]), 3)),
                                                     datatype=URIRef("http://www.w3.org/2001/XMLSchema#decimal"))))

    for e in ev:
        if e["kind"] == "approval":
            check = rec.iri("step", f"{e['run_id']}-approval-{e['time']}")
            rec.g.add((check, RDF.type, COL.Approval))
            person = collab.requester(rec, None) if not e.get("person") else \
                rec.node("agent", PROV.Person, f"requester-{e['person']}", e["person"])
            rec.link(check, PROV.wasAssociatedWith, person)
            for ent in final:
                rec.link(check, COL.approved, ent)
        if e["kind"] == "effect":
            for s in rec.g.subjects(RDF.type, PAI.Effect):
                for ent in final:
                    rec.derived(s, ent, "declared")
    return rec, turns, artifacts
