"""The lab report on a Google ADK Workflow: the PROV-VOC ADK converter plus the facts the workflow records.

The workflow writes each fact as a session-state change on the event of the node that produced it. ADK names that
event on the node's invoke_node span (gcp.vertex.agent.associated_event_ids), so each fact is placed in its exact
step. Facts, in PROV, PROV-VOC, and PROV-VOC-Collab terms: routing among analysts, evidence (derived from the tool
result, research answer, or A2A artifact that holds it, and from the inputs of computed figures), the handoff to the
writer, sentences and their revisions, one check per sentence and method, the draft check, the person's approval, and
the published report as the effect. The A2A messages to plugins (other frameworks) are recorded from the wire.
"""

import ast
import json
from datetime import datetime, timezone

from rdflib import RDF, RDFS, Literal, Namespace, URIRef

from .. import collab
from ..config import COL, PAI, PROV
from . import a2a, adk, lab_facts

DCT = Namespace("http://purl.org/dc/terms/")
OUTCOME = {"supported": "pass", "partially_supported": "pass", "unsupported": "fail", "contradicted": "fail"}
DEC = URIRef("http://www.w3.org/2001/XMLSchema#decimal")


def a2a_sender(events):
    """The agent that sends A2A messages to plugins: the research director, or the coordinator in runs before it."""
    defs = next((e.get("definitions") or {} for e in events if e.get("kind") == "agents"), {})
    return "research_director" if "research_director" in defs else "coordinator"


def when(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def convert(run_dir, plugin_events=None):
    rec = adk.convert(run_dir)
    rec.g.bind("dcterms", DCT)
    rec.g.bind("col", COL)
    ev = [json.loads(line) for line in open(run_dir / "events.jsonl")]

    # event id -> the workflow node step whose invoke_node span names it
    step_of_event = {}
    for line in open(run_dir / "spans.jsonl"):
        s = json.loads(line)
        ids = (s.get("attributes") or {}).get("gcp.vertex.agent.associated_event_ids")
        if ids:
            for eid in ast.literal_eval(ids) if isinstance(ids, str) else ids:
                step_of_event[eid] = rec.iri("step", s["context"]["span_id"])

    rows = [e for e in ev if e["kind"] == "a2a"]
    turns, artifacts = {}, []
    if rows and plugin_events:
        sent = {r["body"]["params"]["message"]["messageId"] for r in rows
                if r["direction"] == "request" and (r.get("body") or {}).get("method") == "SendMessage"}
        starts = [{"message_id": e["message_id"], "trace_id": e["trace_id"], "time": e["time"]}
                  for e in plugin_events if e["kind"] == "task_start" and e.get("message_id") in sent]
        turns, artifacts, _ = a2a.add(rec, rows, starts, a2a_sender(ev))

    holders = []
    for s, _, o in rec.g.triples((None, PROV.value, None)):
        if (s, PROV.wasGeneratedBy, None) in rec.g:
            holders.append((str(o), s))
    # a fixed order, so the same records always give the same holder: tool results before model messages
    holders.sort(key=lambda h: ((h[1], RDF.type, PAI.Message) in rec.g, str(h[1])))
    art_values = [(art, value) for _, art, value, _ in artifacts]
    user = rec.iri("agent", "user")

    evidence, claims, final, last_draft = {}, {}, [], 0
    for row in ev:
        if row["kind"] != "event":
            continue
        e = row["event"]
        delta = (e.get("actions") or {}).get("state_delta") or {}
        if not any(k.startswith("lab_") for k in delta):
            continue
        step = step_of_event.get(e.get("id"))
        at = when(e["timestamp"])
        eid = e.get("id")

        if "lab_routing" in delta:
            f = delta["lab_routing"]
            r = rec.step(f"{eid}-routing", PAI.Routing, step, "routing among analysts", at, at, "completed")
            by = rec.agent(f["by"])
            rec.link(r, PROV.wasAssociatedWith, by)
            for c in f["candidates"]:
                rec.link(r, PAI.candidate, rec.agent(c))
            for c in f["selected"]:
                rec.link(r, PAI.selected, rec.agent(c))
                rec.link(rec.agent(c), PROV.actedOnBehalfOf, by)
            rec.link(by, PROV.actedOnBehalfOf, user)
            rec.set(r, PAI.reason, f.get("reason"))

        for group in delta.get("lab_evidence") or []:
            agent = rec.agent(group["by"])
            for item in group["items"]:
                ent = rec.entity(f"evidence-{item['id']}", PROV.Entity, item.get("title") or item["id"], item.get("statement"))
                rec.link(ent, PROV.wasAttributedTo, agent)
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
                rec.generated(ent, step)
                statement = item.get("statement") or ""
                holder = next((s for value, s in holders if statement and statement in value
                               and (s, RDF.type, PAI.Message) not in rec.g), None)
                if holder is not None:
                    rec.derived(ent, holder, "declared")
                else:
                    holder = next((art for art, value in art_values if statement and statement[:80] in value), None) \
                        or next((s for value, s in holders if statement and statement[:80] in value), None)
                    rec.derived(ent, holder, "inferred")
                evidence[item["id"]] = ent
            for item in group["items"]:
                for j in item.get("inputs", []):
                    rec.derived(evidence[item["id"]], evidence.get(j), "declared")

        if "lab_instrument" in delta:
            lab_facts.instrument(rec, delta["lab_instrument"], step, eid, at)
        for f_id in delta.get("lab_identity") or []:
            lab_facts.identity(rec, f_id, step, eid, at)
        for f_c in delta.get("lab_contract") or []:
            lab_facts.contract(rec, f_c, step, eid, at)

        if "lab_handoff" in delta:
            f = delta["lab_handoff"]
            h = rec.step(f"{eid}-handoff", PAI.Handoff, step, "handoff to the writer", at, at, "completed")
            rec.link(h, PROV.wasAssociatedWith, rec.agent(f["from"]))
            rec.link(h, PAI.fromAgent, rec.agent(f["from"]))
            rec.link(h, PAI.toAgent, rec.agent(f["to"]))
            rec.link(rec.agent(f["to"]), PROV.actedOnBehalfOf, rec.agent(f["from"]))

        if "lab_claims" in delta:
            f = delta["lab_claims"]
            last_draft = f["draft"]
            final = []
            for c in f["claims"]:
                ent = rec.entity(f"claim-d{f['draft']}-{c['id']}", PROV.Entity, c["text"][:90], c["text"])
                rec.generated(ent, step)
                rec.link(ent, PROV.wasAttributedTo, rec.agent(f["by"]))
                rec.set(ent, DCT.type, c.get("type"))
                for i in c.get("evidence", []):
                    rec.derived(ent, evidence.get(i), "declared")
                rec.link(ent, PROV.wasRevisionOf, claims.get((f["draft"] - 1, c["id"])))
                claims[(f["draft"], c["id"])] = ent
                final.append(ent)

        for c in delta.get("lab_claim_checks") or []:
            claim = claims.get((c["draft"], c["claim"]))
            # code checks a claim figure by figure; earlier runs checked it once
            fig = f"-f{c['figure']}" if c.get("figure") is not None else ""
            check = rec.step(f"{eid}-{c['by']}-{c['claim']}-d{c['draft']}{fig}", PAI.Check, step,
                             f"{c['method']} of {c['text']} in {c['claim']}" if fig else f"{c['method']} of {c['claim']}",
                             at, at, "completed")
            rec.link(check, PROV.wasAssociatedWith, rec.agent(c["by"]))
            rec.link(check, PAI.checked, claim)
            # what the check compared against: the evidence a figure is bound to, the graph nodes the verifier read
            for i in c.get("sources") or []:
                rec.used(check, evidence.get(i))
            for iri in c.get("used") or []:
                rec.used(check, URIRef(iri))
            rec.set(check, PAI.outcome, OUTCOME.get(c["outcome"], c["outcome"]))
            rec.set(check, PAI.reason, c.get("reason") if c["by"] != "verifier" else f"{c['outcome']}: {c.get('reason', '')}")
            rec.set(check, PAI.iteration, c["draft"])
            # the verifier's reading of how far the claim sits from its evidence: stated, computed, inferred, speculative
            rec.set(check, DCT.type, c.get("grounding"))
            if c["by"] == "verifier" and claim is not None:
                rec.set(claim, PAI.trustLevel, c["outcome"])
                if c.get("confidence") is not None:
                    rec.g.add((claim, PAI.score, Literal(str(round(float(c["confidence"]), 3)), datatype=DEC)))

        if "lab_check" in delta:
            f = delta["lab_check"]
            check = rec.step(f"{eid}-draft-check", PAI.Check, step, f"verification of draft {f['iteration']}", at, at,
                             "completed")
            rec.link(check, PROV.wasAssociatedWith, rec.agent(f["by"]))
            for ent in final:
                rec.link(check, PAI.checked, ent)
            rec.set(check, PAI.outcome, f["outcome"])
            rec.set(check, PAI.reason, f.get("reason"))
            rec.set(check, PAI.iteration, f["iteration"])

        if "lab_approval" in delta:
            f = delta["lab_approval"]
            check = rec.step(f"{eid}-approval", PAI.Check, step, "approval", at, at, "completed")
            rec.g.add((check, RDF.type, COL.Approval))
            person = rec.node("agent", PROV.Person, f"requester-{f.get('person')}", f.get("person")) if f.get("person") \
                else user
            rec.link(check, PROV.wasAssociatedWith, person)
            for ent in final:
                rec.link(check, PAI.checked, ent)
                if f["outcome"] == "approve":
                    rec.link(check, COL.approved, ent)
            rec.set(check, PAI.outcome, f["outcome"])
            rec.set(check, PAI.reason, f.get("reason"))

        if "lab_effect" in delta:
            f = delta["lab_effect"]
            effect = rec.entity(f"{eid}-effect", PAI.Effect, "published report", f["target"])
            rec.set(effect, PAI.target, f["target"])
            rec.generated(effect, step)
            rec.link(effect, PROV.wasAttributedTo, rec.agent(f["by"]))
            for ent in final:
                rec.derived(effect, ent, "declared")
    return rec, turns, artifacts
