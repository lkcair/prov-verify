"""Silver rules for the workflow's own facts on the ADK part: the A2A turns to plugins, the facts each node writes as a
session-state change (provvoc/converters/lab_adk.py), and the web research inside each web_search call
(shared/provenance.web_trace). They are methods of AdkRules.
"""

import ast
import re

from rdflib import RDF, RDFS, Literal, URIRef

from provvoc import collab
from provvoc.config import COL, PAI, PROV
from provvoc.converters.lab_adk import a2a_sender
from provvoc.converters import a2a as a2a_conv, lab_facts
from provvoc.converters.lab_adk import DCT, DEC, OUTCOME, when

# entities the batch converter adds after it collects the values that can hold evidence
LATER = re.compile(r"^(evidence-|claim-d)|-effect$|-page-\d+$|-search-\d+$")


def _a2a_inputs(self):
    """(rows, starts, complete) for a2a.add: the A2A messages and the plugin task starts that answer them."""
    rows = [e for e in self.p.events if e.get("kind") == "a2a"]
    plugin = self.st.langgraph.events
    if not rows or not plugin:
        return rows, [], False
    sent = {r["body"]["params"]["message"]["messageId"] for r in rows
            if r["direction"] == "request" and (r.get("body") or {}).get("method") == "SendMessage"}
    starts = [{"message_id": e["message_id"], "trace_id": e["trace_id"], "time": e["time"]}
              for e in plugin if e.get("kind") == "task_start" and e.get("message_id") in sent]
    requests = {r["body"]["id"]: r for r in rows if r["direction"] == "request" and r.get("body")}
    answered = [requests[r["body"]["id"]]["body"]["params"]["message"]["messageId"] for r in rows
                if r["direction"] == "response" and r.get("body") and "id" in r["body"]
                and requests.get(r["body"]["id"], {}).get("body", {}).get("method") == "SendMessage"]
    have = {s["message_id"] for s in starts}
    return rows, starts, bool(answered) and all(m in have for m in answered)


def a2a(self, b, sealed):
    rows, starts, complete = _a2a_inputs(self)
    if not complete:
        return sealed
    a2a_conv.add(b, rows, starts, a2a_sender(self.p.events))
    return True


def _artifacts(self):
    rows, starts, complete = _a2a_inputs(self)
    if not complete:
        return None
    out = []
    for r in rows:
        if r["direction"] != "response" or not r.get("body") or "id" not in r["body"]:
            continue
        task = ((r["body"].get("result") or {}).get("task")) or {}
        for art in task.get("artifacts") or []:
            out.append((URIRef(f"{self.p.base}entity/a2a-{art['artifactId']}"), a2a_conv.text(art["parts"])))
    return out


def _step_of_event(self):
    found = {}
    for s in self.p.spans.values():
        ids = s["attrs"].get("gcp.vertex.agent.associated_event_ids")
        if ids:
            for eid in ast.literal_eval(ids) if isinstance(ids, str) else ids:
                found[eid] = URIRef(f"{self.p.base}step/{s['id']}")
    return found


def lab(self, b, sealed, row):
    e = row["event"]
    delta = (e.get("actions") or {}).get("state_delta") or {}
    eid = e.get("id")
    step = _step_of_event(self).get(eid)
    if step is None and not sealed:
        return False
    art_values = _artifacts(self)
    if art_values is None:
        if self.st.langgraph.events and any(x.get("kind") == "a2a" for x in self.p.events) and not sealed:
            return False
        art_values = []
    at = when(e["timestamp"])
    user = b.iri("agent", "user")

    # what the earlier facts of the run established: evidence ids, claims per draft, the latest draft
    earlier = self.seen_lab[:self.seen_lab.index(row)]
    evidence, claims, final = {}, {}, []
    for x in earlier:
        d = ((x["event"].get("actions") or {}).get("state_delta")) or {}
        for group in d.get("lab_evidence") or []:
            for item in group["items"]:
                evidence[item["id"]] = b.iri("entity", f"evidence-{item['id']}")
        if "lab_claims" in d:
            f = d["lab_claims"]
            final = []
            for c in f["claims"]:
                claims[(f["draft"], c["id"])] = b.iri("entity", f"claim-d{f['draft']}-{c['id']}")
                final.append(claims[(f["draft"], c["id"])])

    holders = []
    for s, _, o in b.g.triples((None, PROV.value, None)):
        if (s, PROV.wasGeneratedBy, None) in b.g and not LATER.search(b.local(s)):
            holders.append((str(o), s))
    holders.sort(key=lambda h: ((h[1], RDF.type, PAI.Message) in b.g, str(h[1])))
    fuzzy = False

    if "lab_routing" in delta:
        f = delta["lab_routing"]
        r = b.step(f"{eid}-routing", PAI.Routing, step, "routing among analysts", at, at, "completed")
        by = b.agent(f["by"])
        b.link(r, PROV.wasAssociatedWith, by)
        for c in f["candidates"]:
            b.link(r, PAI.candidate, b.agent(c))
        for c in f["selected"]:
            b.link(r, PAI.selected, b.agent(c))
            b.link(b.agent(c), PROV.actedOnBehalfOf, by)
        b.link(by, PROV.actedOnBehalfOf, user)
        b.set(r, PAI.reason, f.get("reason"))

    for group in delta.get("lab_evidence") or []:
        agent = b.agent(group["by"])
        for item in group["items"]:
            ent = b.entity(f"evidence-{item['id']}", PROV.Entity, item.get("title") or item["id"], item.get("statement"))
            b.link(ent, PROV.wasAttributedTo, agent)
            for key in ("url", "api_url"):
                if item.get(key):
                    b.g.add((ent, RDFS.seeAlso, URIRef(item[key])))
            b.set(ent, DCT.source, item.get("source"))
            b.set(ent, DCT.issued, item.get("as_of"))
            b.set(ent, DCT.type, item.get("kind"))
            b.set(ent, DCT.identifier, item.get("accession"))
            b.set(ent, DCT.subject, item.get("concept"))
            b.set(ent, DCT.temporal, item.get("period"))
            b.set(ent, DCT.date, item.get("fetched_at"))
            b.generated(ent, step)
            statement = item.get("statement") or ""
            holder = next((s for value, s in holders if statement and statement in value
                           and (s, RDF.type, PAI.Message) not in b.g), None)
            if holder is not None:
                b.derived(ent, holder, "declared")
            else:
                holder = next((art for art, value in art_values if statement and statement[:80] in value), None) \
                    or next((s for value, s in holders if statement and statement[:80] in value), None)
                b.derived(ent, holder, "inferred")
                # a closer holder can still arrive, so this item stays open until the seal
                fuzzy = True
            evidence[item["id"]] = ent
        for item in group["items"]:
            for j in item.get("inputs", []):
                b.derived(evidence[item["id"]], evidence.get(j), "declared")

    if "lab_instrument" in delta:
        lab_facts.instrument(b, delta["lab_instrument"], step, eid, at)
    for f_id in delta.get("lab_identity") or []:
        lab_facts.identity(b, f_id, step, eid, at)
    for f_c in delta.get("lab_contract") or []:
        lab_facts.contract(b, f_c, step, eid, at)

    if "lab_handoff" in delta:
        f = delta["lab_handoff"]
        h = b.step(f"{eid}-handoff", PAI.Handoff, step, "handoff to the writer", at, at, "completed")
        b.link(h, PROV.wasAssociatedWith, b.agent(f["from"]))
        b.link(h, PAI.fromAgent, b.agent(f["from"]))
        b.link(h, PAI.toAgent, b.agent(f["to"]))
        b.link(b.agent(f["to"]), PROV.actedOnBehalfOf, b.agent(f["from"]))

    if "lab_claims" in delta:
        f = delta["lab_claims"]
        final = []
        for c in f["claims"]:
            ent = b.entity(f"claim-d{f['draft']}-{c['id']}", PROV.Entity, c["text"][:90], c["text"])
            b.generated(ent, step)
            b.link(ent, PROV.wasAttributedTo, b.agent(f["by"]))
            b.set(ent, DCT.type, c.get("type"))
            for i in c.get("evidence", []):
                b.derived(ent, evidence.get(i), "declared")
            b.link(ent, PROV.wasRevisionOf, claims.get((f["draft"] - 1, c["id"])))
            claims[(f["draft"], c["id"])] = ent
            final.append(ent)

    for c in delta.get("lab_claim_checks") or []:
        claim = claims.get((c["draft"], c["claim"]))
        # code checks a claim figure by figure; earlier runs checked it once
        fig = f"-f{c['figure']}" if c.get("figure") is not None else ""
        check = b.step(f"{eid}-{c['by']}-{c['claim']}-d{c['draft']}{fig}", PAI.Check, step,
                       f"{c['method']} of {c['text']} in {c['claim']}" if fig else f"{c['method']} of {c['claim']}",
                       at, at, "completed")
        b.link(check, PROV.wasAssociatedWith, b.agent(c["by"]))
        b.link(check, PAI.checked, claim)
        # what the check compared against: the evidence a figure is bound to, the graph nodes the verifier read
        for i in c.get("sources") or []:
            b.used(check, evidence.get(i))
        for iri in c.get("used") or []:
            b.used(check, URIRef(iri))
        b.set(check, PAI.outcome, OUTCOME.get(c["outcome"], c["outcome"]))
        b.set(check, PAI.reason, c.get("reason") if c["by"] != "verifier" else f"{c['outcome']}: {c.get('reason', '')}")
        b.set(check, PAI.iteration, c["draft"])
        b.set(check, DCT.type, c.get("grounding"))
        if c["by"] == "verifier" and claim is not None:
            b.set(claim, PAI.trustLevel, c["outcome"])
            if c.get("confidence") is not None:
                b.g.add((claim, PAI.score, Literal(str(round(float(c["confidence"]), 3)), datatype=DEC)))

    if "lab_check" in delta:
        f = delta["lab_check"]
        check = b.step(f"{eid}-draft-check", PAI.Check, step, f"verification of draft {f['iteration']}", at, at,
                       "completed")
        b.link(check, PROV.wasAssociatedWith, b.agent(f["by"]))
        for ent in final:
            b.link(check, PAI.checked, ent)
        b.set(check, PAI.outcome, f["outcome"])
        b.set(check, PAI.reason, f.get("reason"))
        b.set(check, PAI.iteration, f["iteration"])

    if "lab_approval" in delta:
        f = delta["lab_approval"]
        check = b.step(f"{eid}-approval", PAI.Check, step, "approval", at, at, "completed")
        b.g.add((check, RDF.type, COL.Approval))
        person = b.node("agent", PROV.Person, f"requester-{f.get('person')}", f.get("person")) if f.get("person") \
            else user
        b.link(check, PROV.wasAssociatedWith, person)
        for ent in final:
            b.link(check, PAI.checked, ent)
            if f["outcome"] == "approve":
                b.link(check, COL.approved, ent)
        b.set(check, PAI.outcome, f["outcome"])
        b.set(check, PAI.reason, f.get("reason"))

    if "lab_effect" in delta:
        f = delta["lab_effect"]
        effect = b.entity(f"{eid}-effect", PAI.Effect, "published report", f["target"])
        b.set(effect, PAI.target, f["target"])
        b.generated(effect, step)
        b.link(effect, PROV.wasAttributedTo, b.agent(f["by"]))
        for ent in final:
            b.derived(effect, ent, "declared")
    return not fuzzy or sealed


def search(self, b, sealed, e):
    """The searches and page reads the Claude CLI made inside one web_search tool call."""
    call_span = {s["attrs"].get("gen_ai.tool.call.id"): s["id"] for s in self.p.spans.values()
                 if s["attrs"].get("gen_ai.tool.call.id") and s["name"].startswith("execute_tool")}
    if e.get("call_id") not in call_span:
        return sealed
    searcher = b.node("agent", PROV.SoftwareAgent, "claude-cli-web", "Claude CLI web research (bridge search profile)")
    sid = call_span[e["call_id"]]
    tool_step, result = b.iri("step", sid), b.iri("entity", f"{sid}-result")
    call = b.step(f"{sid}-search-model", PAI.ModelCall, tool_step, "web research model call", e["time"], e["time"],
                  "completed")
    b.link(call, PROV.wasAssociatedWith, searcher)
    b.link(call, PAI.usedModel, b.model(e.get("model"), "anthropic"))
    usage = e.get("usage") or {}
    b.set(call, PAI.inputTokens, usage.get("input_tokens"))
    b.set(call, PAI.outputTokens, usage.get("output_tokens"))
    b.set(call, PAI.cost, e.get("cost"))
    if e.get("authorization"):
        collab.authorize(b, call, {"authorization": e["authorization"], "account": "claude-cli host login",
                                   "time": e["time"]})
    for n, use in enumerate(e.get("tool_uses") or [], start=1):
        arg = use.get("input") or {}
        what = arg.get("query") or arg.get("url") or ""
        step = b.step(f"{sid}-web-{n}", PAI.ToolCall, call, f"{use.get('name')}: {what[:120]}", e["time"], e["time"],
                      "failed" if use.get("is_error") else "completed")
        b.link(step, PAI.usedTool, b.tool(use.get("name") or "web"))
        b.link(step, PROV.wasAssociatedWith, searcher)
        if use.get("name") == "WebFetch" and arg.get("url"):
            # the page as WebFetch returned it (runs before that was kept hold the URL)
            page = b.entity(f"{sid}-page-{n}", PROV.Entity, arg["url"], use.get("result") or arg["url"])
            b.g.add((page, RDFS.seeAlso, URIRef(arg["url"])))
            b.generated(page, step)
            b.derived(result, page, "inferred")
        elif what:
            found = b.entity(f"{sid}-search-{n}", PROV.Entity, f"search results for \"{what[:80]}\"", what)
            b.generated(found, step)
            b.derived(result, found, "inferred")
    return True
