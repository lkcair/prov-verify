"""Silver rules for the Google ADK part: the PROV-VOC ADK converter (provvoc/converters/adk.py), record by record.

Each span is one rule. A span arrives when it ends, after its children and before its parent, so a rule that needs
an ancestor (the step it is part of, the agent it ran under) waits for it; a rule that depends on the order of
spans (an agent's invocation count, which completion a cost belongs to, which attempt retried which) is evaluated
again while its trace is open and is final once every ancestor has arrived.
"""

import json
from collections import defaultdict
from urllib.parse import quote

from rdflib import RDF, Namespace, URIRef

from provvoc import collab
from provvoc.config import PAI, PROV
from provvoc.converters import otel_genai as og
from provvoc.converters.adk import CONFIRM, MEMORY, QUOTED, plain, said_in, text_of, when
from provvoc.spans import latest, same, seconds

SKIP = object()
PPLAN = Namespace("http://purl.org/net/p-plan#")


def iri(base, kind, local):
    return URIRef(f"{base}{kind}/{quote(str(local), safe='')}")


class Derived:
    """Facts about the arrived spans that depend on all of them, recomputed when the part changes."""

    def __init__(self, part):
        self.part, self.version = part, -1
        self.parsed = {}

    def refresh(self):
        p = self.part
        if self.version == p.version:
            return self
        self.version = p.version
        spans = p.ordered_spans()
        defs = next((e for e in p.events if e.get("kind") == "agents"), None)
        self.defs = defs["definitions"] if defs else None
        # the Workflow's declared graph: its plan, and which agents are planned steps
        self.flow = next((e["graph"] for e in p.events if e.get("kind") == "workflow"), None)
        self.kinds = {n: x["kind"] for n, x in (self.flow or {}).get("nodes", {}).items() if n != "__START__"}
        # an agent's invocation count; under a Workflow, the node's rerun after a failure is its retry
        self.iteration, self.node_retry, counts, last_failed = {}, {}, defaultdict(int), {}
        for s in spans:
            if og.op(s) != "invoke_agent" or not s["attrs"].get("gen_ai.agent.name"):
                continue
            name = s["attrs"]["gen_ai.agent.name"]
            retried = last_failed.pop(name, None) if self.flow else None
            if retried is None:
                counts[name] += 1
            self.iteration[s["id"]] = counts[name]
            attempt = 1
            if self.flow and name in self.kinds:
                if retried is not None:
                    attempt = retried[1] + 1
                    self.node_retry[s["id"]] = (iri(p.base, "step", retried[0]), attempt)
                if s["status"] == "failed":
                    last_failed[name] = (s["id"], attempt)
        self.agent_of = {s["id"]: s["attrs"]["gen_ai.agent.name"] for s in spans
                         if og.op(s) == "invoke_agent" and s["attrs"].get("gen_ai.agent.name")}

        # which step each span stands for: its own, its call_llm's (a generate_content inside one), or none
        self.mapped = {}
        for s in spans:
            op = og.op(s)
            parent = p.spans.get(s["parent"])
            if op == "generate_content" and s["parent"] is not None:
                if parent is None:
                    self.mapped[s["id"]] = None if not p.chain_closed(s) else SKIP
                    continue
                if parent["name"] == "call_llm":
                    self.mapped[s["id"]] = iri(p.base, "step", parent["id"])
                    continue
            if op == "execute_tool" and s["attrs"].get("gen_ai.tool.name") == "(merged tools)":
                self.mapped[s["id"]] = SKIP
                continue
            self.mapped[s["id"]] = iri(p.base, "step", s["id"])

        # native tool events, given to tool spans in the order the converter reads them
        starts, ends, errors = defaultdict(list), defaultdict(list), defaultdict(list)
        for e in p.events:
            k = e.get("kind")
            if k in ("tool_start", "tool_end", "tool_error"):
                {"tool_start": starts, "tool_end": ends, "tool_error": errors}[k][e["call_id"]].append(e)
        self.tool = {}
        for s in spans:
            a = s["attrs"]
            if og.op(s) != "execute_tool" or a.get("gen_ai.tool.name") == "(merged tools)":
                continue
            name, cid = a.get("gen_ai.tool.name"), a.get("gen_ai.tool.call.id")
            if not starts.get(cid):
                try:
                    span_args = json.loads(a.get("gcp.vertex.agent.tool_call_args") or "null")
                except ValueError:
                    span_args = None
                cid = next((c for c, es in sorted(starts.items(), key=lambda kv: kv[1][0]["time"] if kv[1] else "")
                            if es and es[0]["tool"] == name and es[0].get("args") == span_args), cid)
            if not starts.get(cid):
                self.tool[s["id"]] = None
                continue
            self.tool[s["id"]] = (cid, starts[cid].pop(0), ends[cid].pop(0) if ends.get(cid) else {},
                                  errors[cid].pop(0) if errors.get(cid) else None)

        # costs, given to completions by the tool calls they returned, else by their answer
        costs = [e for e in p.events if e.get("kind") in ("litellm", "model_usage")]
        self.cost, self.io, self.answers = {}, {}, []
        for s in spans:
            if not self._is_model(s):
                continue
            gen = s if og.op(s) == "generate_content" else self._gen_child(s)
            ga = gen["attrs"] if gen else s["attrs"]
            key = (s["id"], gen["id"] if gen else None)
            if key not in self.parsed:
                self.parsed[key] = (og.messages(ga.get("gen_ai.input.messages")),
                                    og.messages(ga.get("gen_ai.output.messages")))
            inp, out = self.parsed[key]
            self.io[s["id"]] = (inp, out, gen)
            called, said = og.tool_call_ids(out, "tool_call"), text_of(out)
            match = next((c for c in costs if called and c["tool_call_ids"] == called), None) or \
                next((c for c in costs if not called and not c["tool_call_ids"] and said and c["text"].endswith(said)),
                     None)
            if match:
                costs.remove(match)
            self.cost[s["id"]] = match
            if said and not called:
                self.answers.append((s, iri(p.base, "entity", f"{s['id']}-output"), said, self.agent(s)[0]))

        # retries: a failed tool call followed by the same call from the same agent
        failed, self.retry, self.done, self.tool_steps = {}, {}, [], defaultdict(list)
        for s in spans:
            t = self.tool.get(s["id"])
            if not t or s["attrs"].get("gen_ai.tool.name") == "transfer_to_agent":
                continue
            cid, start, end, err = t
            name = s["attrs"].get("gen_ai.tool.name")
            agent = self.agent(s)[0]
            result = end.get("result")
            waiting = isinstance(result, dict) and "requires confirmation" in str(result.get("error", ""))
            step = iri(p.base, "step", s["id"])
            self.tool_steps[cid].append(step)
            key, attempt = (agent, name, same(start["args"])), 1
            if key in failed:
                previous, attempt = failed.pop(key)
                attempt += 1
                self.retry[s["id"]] = (previous, attempt)
            if err:
                failed[key] = (step, attempt)
            if not waiting:
                self.done.append((agent, name, seconds(s["end"]), iri(p.base, "entity", f"{s['id']}-result")))
        return self

    def _is_model(self, s):
        if s["name"] == "call_llm":
            return True
        return og.op(s) == "generate_content" and self.mapped.get(s["id"]) == iri(self.part.base, "step", s["id"])

    def _gen_child(self, s):
        return next((self.part.spans[c] for c in self.part.children[s["id"]]
                     if og.op(self.part.spans[c]) == "generate_content"), None)

    def agent(self, s):
        """(agent name, resolved): the nearest invoke_agent span above s, once the chain up to it has arrived."""
        p = self.part
        while s:
            if s["id"] in self.agent_of:
                return self.agent_of[s["id"]], True
            if s["parent"] is None:
                return None, True
            if s["parent"] not in p.spans:
                return None, False
            s = p.spans[s["parent"]]
        return None, True

    def parent_step(self, s, sealed):
        """(step or None for the run, resolved)."""
        if s["parent"] is None:
            return None, True
        if s["parent"] not in self.part.spans:
            return None, sealed
        m = self.mapped.get(s["parent"])
        return (None if m in (None, SKIP) else m), True


class AdkRules:
    def __init__(self, state, engine):
        self.st, self.p, self.e = state, state.adk, engine
        self.d = Derived(self.p)
        self.seen_lab = []

    # records ---------------------------------------------------------------------------------------------
    def on_event(self, e):
        k = e.get("kind")
        if k == "run":
            self.e.add_rule(("adk", "head"), self.head, self.p.base)
        elif k == "workflow":
            self.e.add_rule(("adk", "plan"), self.plan, self.p.base)
            # node and agent steps arrived before the plan name their planned step once it is known
            for other in self.p.span_order:
                if og.op(self.p.spans[other]) in ("invoke_node", "invoke_workflow", "invoke_agent"):
                    self.e.touch(("adk", "span", other))
        elif k == "event":
            delta = ((e.get("event") or {}).get("actions") or {}).get("state_delta") or {}
            eid = (e.get("event") or {}).get("id")
            if any(n in ("check", "effect") for n in delta):
                self.e.add_rule(("adk", "native", eid), lambda b, sealed, e=e: self.native(b, sealed, e), self.p.base)
            if any(n.startswith("lab_") for n in delta):
                self.seen_lab.append(e)
                self.e.add_rule(("adk", "lab", eid), lambda b, sealed, e=e: self.lab(b, sealed, e), self.p.base)
        elif k == "search_trace":
            n = len([x for x in self.p.events if x.get("kind") == "search_trace"])
            self.e.add_rule(("adk", "search", n), lambda b, sealed, e=e: self.search(b, sealed, e), self.p.base)
        elif k == "a2a":
            self.e.add_rule(("adk", "a2a"), self.a2a, self.p.base)
    def on_span(self, s):
        sid = s["id"]
        self.e.add_rule(("adk", "span", sid), lambda b, sealed, sid=sid: self.span(b, sealed, sid), self.p.base)
        # an invocation that started earlier but ended later changes the count of the ones after it
        if og.op(s) == "invoke_agent":
            for other in self.p.span_order:
                o = self.p.spans[other]
                if og.op(o) == "invoke_agent" and o["attrs"].get("gen_ai.agent.name") == s["attrs"].get("gen_ai.agent.name"):
                    self.e.touch(("adk", "span", other))
        if og.op(s) in og.MODEL_OPS or s["name"] == "call_llm":
            self.e.add_rule(("adk", "links", sid), lambda b, sealed, sid=sid: self.links(b, sealed, sid), self.p.base)
        if s["attrs"].get("gen_ai.tool.name") == "load_memory":
            self.e.add_rule(("adk", "memory", sid), lambda b, sealed, sid=sid: self.memory(b, sealed, sid), self.p.base)
        self.e.add_rule(("adk", "agenttool", sid), lambda b, sealed, sid=sid: self.agent_tool(b, sealed, sid),
                        self.p.base)

    # rules -------------------------------------------------------------------------------------------------
    def head(self, b, sealed):
        h = self.p.head
        v = h["versions"]
        b.g.add((b.run, RDF.type, PAI.Run))
        b.set(b.run, PAI.source, f"google-adk {v['google-adk']} with litellm {v['litellm']}")
        b.set(b.run, PAI.contentCaptured, True)
        b.link(b.run, PAI.partOf, b.node("session", PAI.Session, h["run_id"], h["run_id"]))
        user = b.node("agent", PROV.Person, "user", "user")
        b.node("agent", PROV.Person, "approver", "approver")
        b.link(b.run, PROV.wasAssociatedWith, user)
        collab.requester(b, h.get("requester"))
        return True

    def plan(self, b, sealed):
        flow = self.d.refresh().flow
        runner = b.agent(flow["name"])
        b.link(runner, PROV.actedOnBehalfOf, b.iri("agent", "user"))
        plan = b.node("plan", PPLAN.Plan, flow["name"], flow["name"])
        planned = {}
        for name in self.d.kinds:
            planned[name] = b.node("planned", PPLAN.Step, name, name)
            b.link(planned[name], PPLAN.isStepOfPlan, plan)
        for e in flow["edges"]:
            if e["from"] in planned:
                b.link(planned[e["to"]], PPLAN.isPreceededBy, planned[e["from"]])
        return True

    def span(self, b, sealed, sid):
        p, d = self.p, self.d.refresh()
        s = p.spans[sid]
        op, a = og.op(s), s["attrs"]
        m = d.mapped.get(sid)
        if m is SKIP or (m is not None and m != iri(p.base, "step", sid)):
            return True
        if m is None:
            return sealed
        parent, p_ok = d.parent_step(s, sealed)
        if not p_ok:
            return False

        flow = d.flow
        if s["name"] == "invocation" or op == "invoke_workflow":
            label = flow["name"] if flow and op == "invoke_workflow" else "invocation"
            step = b.step(sid, PAI.Step, parent, label, s["start"], s["end"], s["status"])
            if flow and op == "invoke_workflow":
                runner = b.agent(flow["name"])
                b.link(step, PROV.wasAssociatedWith, runner)
                q = b.iri("association", sid)
                b.g.add((step, PROV.qualifiedAssociation, q))
                b.g.add((q, RDF.type, PROV.Association))
                b.link(q, PROV.agent, runner)
                b.link(q, PROV.hadPlan, b.iri("plan", flow["name"]))
            return True
        if s["name"].startswith("a2a."):
            b.step(sid, PAI.Step, parent, s["name"].rsplit(".", 1)[-1], s["start"], s["end"], s["status"], s["error"])
            return True
        if op == "invoke_node":
            name = s["name"].split(" ", 1)[-1]
            step = b.step(sid, PAI.Step, parent, name, s["start"], s["end"], s["status"], s["error"])
            if flow:
                b.link(step, PROV.wasAssociatedWith, b.agent(flow["name"]))
                if name in d.kinds:
                    b.link(step, PPLAN.correspondsToStep, b.iri("planned", name))
            return True

        if op == "invoke_agent":
            if d.defs is None and not sealed:
                return False
            name = a["gen_ai.agent.name"]
            step = b.step(sid, PAI.AgentInvocation, parent, name, s["start"], s["end"], s["status"], s["error"])
            b.set(step, PAI.iteration, d.iteration[sid])
            if sid in d.node_retry:
                b.link(step, PAI.retryOf, d.node_retry[sid][0])
                b.set(step, PAI.attempt, d.node_retry[sid][1])
            agent = b.agent(name)
            b.link(step, PROV.wasAssociatedWith, agent)
            if flow and name in d.kinds:
                b.link(step, PPLAN.correspondsToStep, b.iri("planned", name))
                b.link(agent, PROV.actedOnBehalfOf, b.agent(flow["name"]))
            spec = (d.defs or {}).get(name, {})
            agent_tools = [t["agent"] for t in spec.get("tools", []) if t.get("agent")]
            if agent_tools or spec.get("sub_agents"):
                b.g.add((step, RDF.type, PAI.Routing))
                for c in agent_tools + spec.get("sub_agents", []):
                    b.link(step, PAI.candidate, b.agent(c))
                b.link(agent, PROV.actedOnBehalfOf, b.iri("agent", "user"))
            return True

        if s["name"] == "call_llm" or op == "generate_content":
            agent, a_ok = d.agent(s)
            inp, out, gen = d.io.get(sid, ([], [], None))
            ga = gen["attrs"] if gen else a
            step = b.step(sid, PAI.ModelCall, parent, s["name"].split(" ")[0], s["start"], s["end"], s["status"],
                          s["error"])
            b.link(step, PROV.wasAssociatedWith, b.agent(agent))
            og.model_call(b, step, ga)
            config = json.loads(a.get("gcp.vertex.agent.llm_request") or "{}").get("config") or {}
            b.set(step, PAI.temperature, config.get("temperature"))
            b.set(step, PAI.topP, config.get("top_p"))
            b.set(step, PAI.seed, config.get("seed"))
            if not ga.get("gen_ai.request.max_tokens"):
                b.set(step, PAI.maxTokens, config.get("max_output_tokens"))
            match = d.cost.get(sid)
            if match:
                cost = match["usage"].get("cost")
                b.set(step, PAI.cost, None if cost is None else float(cost))
                collab.authorize(b, step, match)
            # other agents' tool results reach this call as quoted text, without their call ids
            for msg in inp:
                for part in msg.get("parts", []):
                    q = QUOTED.match(part.get("content", "")) if part.get("type") == "text" else None
                    if q:
                        found = [res for ag, t, end, res in d.done
                                 if ag == q["agent"] and t == q["tool"] and end <= seconds(s["start"])]
                        if found:
                            b.used(step, found[-1])
            return a_ok or sealed

        if op == "execute_tool":
            name = a.get("gen_ai.tool.name")
            t = d.tool.get(sid)
            if t is None:
                return sealed
            cid, start, end, err = t
            agent, a_ok = d.agent(s)
            if name == "transfer_to_agent":
                step = b.step(sid, PAI.Handoff, parent, "transfer_to_agent", s["start"], s["end"], "completed")
                dst = b.agent(start["args"]["agent_name"])
                src = b.agent(agent)
                b.link(step, PROV.wasAssociatedWith, src)
                b.link(step, PAI.fromAgent, src)
                b.link(step, PAI.toAgent, dst)
                b.link(dst, PROV.actedOnBehalfOf, src)
                b.link(parent, PAI.selected, dst)
                return a_ok or sealed
            result = end.get("result")
            waiting = isinstance(result, dict) and "requires confirmation" in str(result.get("error", ""))
            status = "failed" if err else "interrupted" if waiting else "completed"
            step = b.step(sid, PAI.ToolCall, parent, name, s["start"], s["end"], status, err and err["error"])
            b.link(step, PROV.wasAssociatedWith, b.agent(agent))
            og.tool_call(b, step, {"gen_ai.tool.name": name}, json.dumps(start["args"], ensure_ascii=False),
                         None if waiting else plain(result))
            tool = next((x for x in (d.defs or {}).get(agent or "", {}).get("tools", []) if x["name"] == name), {})
            if tool.get("agent"):
                selected = b.agent(tool["agent"])
                b.link(parent, PAI.selected, selected)
                b.link(selected, PROV.actedOnBehalfOf, b.agent(agent))
            if sid in d.retry:
                previous, attempt = d.retry[sid]
                b.link(step, PAI.retryOf, previous)
                b.set(step, PAI.attempt, attempt)
            return (a_ok and d.defs is not None) or sealed
        return True

    def links(self, b, sealed, sid):
        """og.link_tool_calls for one completion: the tool calls it asked for and the results it read."""
        p, d = self.p, self.d.refresh()
        if sid not in d.io or d.mapped.get(sid) != iri(p.base, "step", sid):
            return sealed
        inp, out, _ = d.io[sid]
        step = iri(p.base, "step", sid)
        complete = True
        for cid in og.tool_call_ids(out, "tool_call"):
            if not d.tool_steps.get(cid):
                complete = False
            for tool in d.tool_steps.get(cid, []):
                b.used(tool, iri(p.base, "entity", f"{sid}-output"))
        for cid in og.tool_call_ids(inp, "tool_call_response"):
            for tool in d.tool_steps.get(cid, []):
                result = iri(p.base, "entity", f"{b.local(tool)}-result")
                if (result, None, None) in b.g:
                    b.used(step, result)
        return complete or sealed

    def agent_tool(self, b, sealed, sid):
        """An agent used as a tool returns its final answer as the tool result."""
        p, d = self.p, self.d.refresh()
        s = p.spans[sid]
        t = d.tool.get(sid)
        if og.op(s) != "execute_tool" or not t:
            return True
        agent, a_ok = d.agent(s)
        name = s["attrs"].get("gen_ai.tool.name")
        tool = next((x for x in (d.defs or {}).get(agent or "", {}).get("tools", []) if x["name"] == name), {})
        if not tool.get("agent"):
            return (a_ok and d.defs is not None) or sealed
        output = plain(t[2].get("result"))
        res = iri(p.base, "entity", f"{sid}-result")
        for span, out, said, _ in d.answers:
            x = span
            while x and x["id"] != sid:
                x = p.spans.get(x["parent"])
            if x and said == (output or "").strip():
                b.derived(res, out, "inferred")
        return a_ok or sealed

    def memory(self, b, sealed, sid):
        """ADK's memory service makes no span or event; load_memory returns each memory with its author and time."""
        p, d = self.p, self.d.refresh()
        s = p.spans[sid]
        t = d.tool.get(sid)
        if not t:
            return sealed
        result = t[2].get("result")
        if not isinstance(result, dict):
            return True
        reader, a_ok = d.agent(s)
        native = [e if e["kind"] == "event" else
                  {"event": {"content": e["content"], "timestamp": seconds(e["time"]), "id": f"user-{e['time']}",
                             "author": "user"}}
                  for e in p.events if e.get("kind") in ("event", "user_message")]
        step = iri(p.base, "step", sid)
        for m in result.get("memories") or []:
            value = said_in(m.get("content"))
            source = next((x["event"] for x in native if x["event"].get("author") == m.get("author")
                           and said_in(x["event"].get("content")) == value), None)
            if source is None:
                return sealed
            key = source["id"]
            at = when(source["timestamp"])
            owner = next((x for x, ag in d.agent_of.items() if ag == m["author"]
                          and seconds(p.spans[x]["start"]) <= source["timestamp"] <= seconds(p.spans[x]["end"]) + 1),
                         None)
            write = b.step(f"{key}-memory-write", PAI.MemoryAccess, iri(p.base, "step", owner) if owner else None,
                           "memory write", at, at, "completed")
            b.link(write, PROV.wasAssociatedWith, b.agent(m["author"]))
            record = b.memory_write(MEMORY, key, value, write)
            b.set(record, PAI.scope, "user")
            origin = latest([(seconds(x[0]["end"]), x[1]) for x in d.answers if x[3] == m["author"] and x[2] == value],
                            source["timestamp"], 1)
            if origin is not None:
                b.derived(record, origin, "inferred")
            reading = b.step(f"{sid}-memory-read", PAI.MemoryAccess, step, "memory read", s["start"], s["end"],
                             "completed")
            b.link(reading, PROV.wasAssociatedWith, b.agent(reader))
            b.derived(iri(p.base, "entity", f"{sid}-result"), b.memory_read(MEMORY, key, reading), "inferred")
        return a_ok or sealed

    def native(self, b, sealed, row):
        """The generic ADK facts a session-state change declares: a check, or an effect."""
        d = self.d.refresh()
        e = row["event"]
        delta = (e.get("actions") or {}).get("state_delta") or {}
        at = when(e["timestamp"])
        responses = [x["function_response"] for x in (e.get("content") or {}).get("parts") or []
                     if "function_response" in x]
        complete = True
        for name, data in delta.items():
            if name == "check":
                check = b.step(f"{e['id']}-check", PAI.Check, None, "check", at, at, "completed")
                b.link(check, PROV.wasAssociatedWith, b.agent(data["by"]))
                judged = latest([(seconds(x[0]["end"]), x[1]) for x in d.answers if x[3] != data["by"]], e["timestamp"])
                b.link(check, PAI.checked, judged)
                b.set(check, PAI.iteration, data.get("iteration"))
                b.set(check, PAI.outcome, data["outcome"])
                b.set(check, PAI.reason, data.get("reason"))
            elif name == "effect" and e.get("author") == data["by"]:
                found = [r for r in responses if r["name"] != CONFIRM]
                if len(found) > 1:
                    found = [r for r in found if data["target"] in plain((r["response"] or {}).get("result"))]
                effect = b.entity(f"{e['id']}-effect", PAI.Effect, "effect", data["target"])
                b.set(effect, PAI.target, data["target"])
                steps = d.tool_steps.get(found[0]["id"]) if len(found) == 1 else None
                if not steps:
                    complete = False
                b.generated(effect, steps[-1] if steps else None)
                b.link(effect, PROV.wasAttributedTo, b.agent(data["by"]))
        return complete or sealed

    # the workflow's facts and the web research live in rules_lab.py
    from provdist.rules_lab import a2a, lab, search  # noqa: E402
