"""Silver rules for a LangGraph part: the PROV-VOC LangGraph converter (provvoc/converters/langgraph.py) and the facts the
desk declares (provvoc/converters/lab.py), keyed by the event that states them.

LangGraph's native events arrive in order and its spans arrive when they end, so a node's end, a model call's chat
span, and a tool call's span come after the event that opens them. The plan below is the converter's own pass over
the records that have arrived, writing each event's facts under that event's key; the engine keeps every key's
latest facts and writes the difference to silver.
"""

from collections import Counter, defaultdict

from rdflib import RDF, RDFS, Graph, URIRef

from provvoc import collab
from provvoc.config import PAI, PROV
from provvoc.converters import otel_genai as og
from provvoc.converters.langgraph import BY_AGENT, CLASSES, PLUMBING, UNNAMED, text_of
from provvoc.converters.lab import DCT
from provvoc.record import Record
from provvoc.spans import latest, same, seconds


class KeyGraph(Graph):
    """Writes go to the plan's graph and to the current key; reads see the whole plan."""

    def __init__(self, plan):
        super().__init__()
        self.plan, self.key = plan, None

    def add(self, t):
        self.plan.graph.add(t)
        self.plan.out[self.key].add(t)
        return self

    def triples(self, pattern, context=None):
        return self.plan.graph.triples(pattern)

    def remove(self, t):
        return self


class Plan:
    def __init__(self, part):
        self.part, self.version = part, -1
        self.parsed = {}
        self.sealed = False

    def seal(self):
        self.sealed, self.version = True, -1

    def refresh(self):
        if self.version != self.part.version:
            self.version = self.part.version
            self._build()
        return self

    def _messages(self, span):
        if span["id"] not in self.parsed:
            a = span["attrs"]
            self.parsed[span["id"]] = (og.messages(a.get("gen_ai.input.messages")),
                                       og.messages(a.get("gen_ai.output.messages")))
        return self.parsed[span["id"]]

    def _build(self):
        p = self.part
        self.graph, self.out, self.final = Graph(), defaultdict(set), {}
        kg = KeyGraph(self)
        rec = Record.__new__(Record)
        rec.g, rec.base, rec.versions = kg, p.base, {}
        rec.run = URIRef(p.base + "run")

        def key(k, done=True):
            kg.key = k
            self.out.setdefault(k, set())
            self.final[k] = done

        ev, head = p.events, p.head
        if head is None:
            return
        spans = p.ordered_spans()
        v = head["versions"]
        key(("lg", "head"))
        rec.g.add((rec.run, RDF.type, PAI.Run))
        rec.set(rec.run, PAI.source, f"langgraph {v['langgraph']} with opentelemetry-instrumentation-genai-langchain "
                                     f"{v['opentelemetry-instrumentation-genai-langchain']}")
        rec.set(rec.run, PAI.contentCaptured, True)
        og.session(rec, spans)
        user = rec.node("agent", PROV.Person, "user", "user")
        approver = rec.node("agent", PROV.Person, "approver", "approver")
        rec.link(rec.run, PROV.wasAssociatedWith, user)
        collab.requester(rec, head.get("requester"))

        starts = {e["run_id"]: e for e in ev if e["kind"] in ("chain_start", "model_start", "tool_start")}
        ends = {e["run_id"]: e for e in ev if e["kind"] in ("chain_end", "model_end", "tool_end")}
        errors = {e["run_id"]: e for e in ev if e["kind"] in ("chain_error", "tool_error")}
        steps, agent_of, runs_of_node, turns = {}, {}, Counter(), Counter()
        state, state_entity = Counter(), {}
        model_steps, tool_steps, node_output, answers = [], {}, {}, []
        node_class = {e["run_id"]: CLASSES[e["kind"]] for e in ev if e["kind"] in CLASSES}
        node_agent = {e["run_id"]: e["by"] for e in ev if e["kind"] in BY_AGENT and e.get("by")}

        def inside(run_id, node_run):
            while run_id in starts:
                if run_id == node_run:
                    return True
                run_id = starts[run_id].get("parent_run_id")
            return False

        def kept(run_id):
            while run_id in starts and run_id not in steps:
                run_id = starts[run_id].get("parent_run_id")
            return steps.get(run_id)

        def finish(step, run_id):
            e = errors.get(run_id)
            if e:
                rec.set(step, PAI.status, "interrupted" if e["error"] == "GraphInterrupt" else "failed")
                if e["error"] != "GraphInterrupt":
                    rec.set(step, PAI.errorType, e["error"])
            elif run_id in ends or self.sealed:
                rec.set(step, PAI.status, "completed")

        def agent_for(run_id):
            while run_id in starts:
                if run_id in agent_of:
                    return agent_of[run_id]
                run_id = starts[run_id].get("parent_run_id")

        span_by_id = {s["id"]: s for s in spans}

        def span_agent(s):
            s = span_by_id.get(s["parent"])
            while s:
                if og.op(s) == "invoke_agent":
                    return s["attrs"].get("gen_ai.agent.name")
                s = span_by_id.get(s["parent"])

        chats = [s for s in spans if og.op(s) in og.MODEL_OPS]
        tool_spans = defaultdict(list)
        for s in spans:
            if og.op(s) == "execute_tool":
                tool_spans[s["attrs"].get("gen_ai.tool.name")].append(s)
        tool_spans = {k: iter(vs) for k, vs in tool_spans.items()}
        failed_node = {}

        for i, e in enumerate(ev):
            rid, kind = e.get("run_id"), e["kind"]
            if kind == "chain_start" and e.get("name") not in PLUMBING and not UNNAMED.match(e.get("name") or ""):
                key(("lg", "chain", rid), rid in ends or rid in errors)
                name, node = e["name"], e.get("langgraph_node")
                parent = kept(e.get("parent_run_id"))
                end = (ends.get(rid) or errors.get(rid) or {}).get("time")
                attempt = 1
                if node is None:
                    step = rec.step(rid, PAI.Step, None, "graph invocation", e["time"], end)
                    for k in e.get("reads") or []:
                        state[k] += 1
                        ent = rec.entity(f"state-{k}-{state[k]}", PROV.Entity, f"{k} v{state[k]}")
                        rec.link(ent, PROV.wasAttributedTo, user)
                        state_entity[k] = ent
                elif name == node:
                    runs_of_node[node] += 1
                    step = rec.step(rid, node_class.get(rid, PAI.Step), parent, node, e["time"], end)
                    rec.set(step, PAI.sequence, e.get("langgraph_step"))
                    rec.set(step, PAI.iteration, runs_of_node[node])
                    if rid in node_agent:
                        agent_of[rid] = rec.agent(node_agent[rid])
                        rec.link(step, PROV.wasAssociatedWith, agent_of[rid])
                    prior = failed_node.get((node, e.get("langgraph_step")))
                    if prior is not None:
                        attempt = prior[1] + 1
                        rec.link(step, PAI.retryOf, prior[0])
                        rec.set(step, PAI.attempt, attempt)
                    for k in e.get("reads") or []:
                        rec.used(step, state_entity.get(k))
                else:
                    step = rec.step(rid, PAI.AgentInvocation, parent, name, e["time"], end)
                    turns[name] += 1
                    rec.set(step, PAI.iteration, turns[name])
                    agent_of[rid] = rec.agent(name)
                    rec.link(step, PROV.wasAssociatedWith, agent_of[rid])
                steps[rid] = step
                finish(step, rid)
                if node and name == node and rid in errors and errors[rid]["error"] != "GraphInterrupt":
                    failed_node[(node, e.get("langgraph_step"))] = (step, attempt)

            elif kind == "chain_end" and rid in steps and starts[rid].get("name") == starts[rid].get("langgraph_node"):
                key(("lg", "end", rid))
                for k in e.get("writes") or []:
                    state[k] += 1
                    ent = rec.entity(f"state-{k}-{state[k]}", PROV.Entity, f"{k} v{state[k]}")
                    rec.generated(ent, steps[rid])
                    if rid in node_output:
                        rec.derived(ent, node_output[rid], "inferred")
                    state_entity[k] = ent

            elif kind == "model_start":
                agent = agent_for(e.get("parent_run_id"))
                span = next((c for c in chats if span_agent(c) and rec.agent(span_agent(c)) == agent), None) or \
                    next((c for c in chats if not span_agent(c)), None) or (chats[0] if chats else None)
                key(("lg", "model", rid), span is not None and span_agent(span) is not None and rid in ends)
                if span is None:
                    continue
                chats.remove(span)
                parent = kept(e.get("parent_run_id"))
                end = (ends.get(rid) or {}).get("time")
                step = rec.step(rid, PAI.ModelCall, parent, span["name"], e["time"], end, span["status"], span["error"])
                rec.link(step, PROV.wasAssociatedWith, agent)
                inp, out = self._messages(span)
                og.model_call(rec, step, span["attrs"])
                cost = ((ends.get(rid) or {}).get("usage") or {}).get("cost")
                rec.set(step, PAI.cost, None if cost is None else float(cost))
                model_steps.append((step, inp, out))
                if out:
                    msg = rec.iri("entity", f"{rid}-output")
                    node_run = e.get("parent_run_id")
                    while node_run in starts:
                        if node_run in steps and starts[node_run].get("name") == starts[node_run].get("langgraph_node"):
                            node_output[node_run] = msg
                        node_run = starts[node_run].get("parent_run_id")
                    answers.append((seconds(end) if end else None, agent, text_of(out), msg))

            elif kind == "tool_start":
                span = next(tool_spans[e["name"]], None) if e["name"] in tool_spans else None
                key(("lg", "tool", rid), span is not None and (rid in ends or rid in errors))
                if span is None:
                    continue
                parent = kept(e.get("parent_run_id"))
                end = (ends.get(rid) or errors.get(rid) or {}).get("time")
                step = rec.step(rid, PAI.ToolCall, parent, e["name"], e["time"], end, span["status"], span["error"])
                rec.link(step, PROV.wasAssociatedWith, agent_for(e.get("parent_run_id")))
                og.tool_call(rec, step, span["attrs"], e.get("input"), (ends.get(rid) or {}).get("output"))
                cid = span["attrs"].get("gen_ai.tool.call.id")
                if cid:
                    tool_steps[cid] = step
                steps[rid] = step

            elif kind == "routing" and rid in steps:
                key(("lg", "ev", i))
                step = steps[rid]
                by = rec.agent(e["by"])
                for name in e["candidates"]:
                    rec.link(step, PAI.candidate, rec.agent(name))
                for name in e["selected"]:
                    rec.link(step, PAI.selected, rec.agent(name))
                    rec.link(rec.agent(name), PROV.actedOnBehalfOf, by)
                rec.link(by, PROV.actedOnBehalfOf, user)
                rec.set(step, PAI.reason, e["reason"])

            elif kind == "handoff" and rid in steps:
                key(("lg", "ev", i))
                step = steps[rid]
                rec.link(step, PAI.fromAgent, rec.agent(e["from"]))
                rec.link(step, PAI.toAgent, rec.agent(e["to"]))
                rec.link(rec.agent(e["to"]), PROV.actedOnBehalfOf, rec.agent(e["from"]))

            elif kind in ("memory_write", "memory_read") and rid in steps:
                key(("lg", "ev", i))
                access = rec.step(f"{rid}-{kind}-{e['time']}", PAI.MemoryAccess, steps[rid], kind.replace("_", " "),
                                  e["time"], e["time"], "completed")
                rec.link(access, PROV.wasAssociatedWith, rec.agent(e["by"]))
                if kind == "memory_write":
                    record = rec.memory_write(e["memory"], e["key"], e.get("value"), access)
                    source = latest([(t, msg) for t, who, text, msg in answers
                                     if who == rec.agent(e["by"]) and text == (e.get("value") or "").strip()],
                                    seconds(e["time"]))
                    rec.derived(record, source, "inferred")
                else:
                    rec.memory_read(e["memory"], e["key"], access)

            elif kind in ("check", "approval") and rid in steps:
                key(("lg", "ev", i))
                check = rec.step(f"{rid}-{kind}-{e['time']}", PAI.Check, steps[rid], kind, e["time"], e["time"],
                                 "completed")
                rec.link(check, PROV.wasAssociatedWith, approver if kind == "approval" else rec.agent(e["by"]))
                rec.link(check, PAI.checked, state_entity.get(e["checked"]))
                rec.set(check, PAI.outcome, e["outcome"])
                rec.set(check, PAI.reason, e.get("reason"))
                rec.set(check, PAI.iteration, e.get("iteration"))

            elif kind == "effect" and rid in steps:
                key(("lg", "ev", i))
                effect = rec.entity(f"{rid}-effect-{e['time']}", PAI.Effect, "effect", e["target"])
                rec.set(effect, PAI.target, e["target"])
                sent = [s for r, s in steps.items() if starts[r]["kind"] == "tool_start" and inside(r, rid)]
                rec.generated(effect, sent[-1] if sent else steps[rid])
                rec.link(effect, PROV.wasAttributedTo, rec.agent(e["by"]))

        key(("lg", "links"), False)
        og.link_tool_calls(rec, model_steps, tool_steps)
        key(("lg", "retries"), False)
        failed = {}
        for rid, step in steps.items():
            e = starts[rid]
            if e["kind"] != "tool_start":
                continue
            k, attempt = (agent_for(e.get("parent_run_id")), e["name"], same(e.get("input"))), 1
            if k in failed:
                prior, attempt = failed.pop(k)
                attempt += 1
                rec.link(step, PAI.retryOf, prior)
                rec.set(step, PAI.attempt, attempt)
            if rid in errors:
                failed[k] = (step, attempt)

        # the desk's own facts: the bridge's authorization of each model call, and its evidence
        for e in ev:
            if e["kind"] == "model_end" and e.get("authorization"):
                key(("lg", "authz", e["run_id"]))
                collab.authorize(rec, rec.iri("step", e["run_id"]), e)
        results = defaultdict(list)
        for s, _, o in self.graph.triples((None, PROV.value, None)):
            if (s, PROV.wasGeneratedBy, None) in self.graph:
                results[str(o)].append(s)
        evidence = {}
        for i, e in enumerate(ev):
            if e["kind"] != "evidence":
                continue
            key(("lg", "evidence", i), False)
            by = rec.agent(e["by"])
            for item in e["items"]:
                ent = rec.entity(f"evidence-{item['id']}", PROV.Entity, item.get("title") or item["id"],
                                 item.get("statement"))
                rec.link(ent, PROV.wasAttributedTo, by)
                for k in ("url", "api_url"):
                    if item.get(k):
                        rec.g.add((ent, RDFS.seeAlso, URIRef(item[k])))
                rec.set(ent, DCT.source, item.get("source"))
                rec.set(ent, DCT.issued, item.get("as_of"))
                rec.set(ent, DCT.type, item.get("kind"))
                rec.set(ent, DCT.identifier, item.get("accession"))
                rec.set(ent, DCT.subject, item.get("concept"))
                rec.set(ent, DCT.temporal, item.get("period"))
                rec.set(ent, DCT.date, item.get("fetched_at"))
                statement = item.get("statement") or ""
                holder = next((s for value, subjects in results.items() if statement and statement in value
                               for s in subjects if (s, RDF.type, PAI.Message) not in self.graph), None)
                rec.derived(ent, holder, "declared" if holder is not None else "inferred")
                evidence[item["id"]] = ent
            for item in e["items"]:
                for j in item.get("inputs", []):
                    rec.derived(evidence[item["id"]], evidence.get(j), "declared")


class LangGraphRules:
    def __init__(self, state, engine):
        self.st, self.p, self.e = state, state.langgraph, engine
        self.plan = Plan(self.p)

    def refresh_keys(self):
        plan = self.plan.refresh()
        for k in plan.out:
            if k not in self.e.rules:
                self.e.add_rule(k, lambda b, sealed, k=k: self._emit(b, sealed, k), self.p.base)
            else:
                self.e.touch(k)

    def _emit(self, b, sealed, k):
        plan = self.plan.refresh()
        for t in plan.out.get(k, ()):
            Graph.add(b.g, t)
        return plan.final.get(k, True) or sealed
