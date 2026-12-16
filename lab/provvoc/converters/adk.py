import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone

from rdflib import RDF, Namespace

from .. import collab
from ..config import PAI, PROV
from ..record import Record
from ..spans import latest, read, same, seconds
from . import otel_genai as og

PPLAN = Namespace("http://purl.org/net/p-plan#")
CONFIRM = "adk_request_confirmation"
REQUEST_INPUT = "adk_request_input"
DEFAULT_ROUTE = "__DEFAULT__"
MEMORY = "memory"
QUOTED = re.compile(r"\[(?P<agent>[^\]]+)\] `(?P<tool>[^`]+)` tool returned result:")


def said_in(content):
    return "".join(p.get("text", "") for p in (content or {}).get("parts") or [] if not p.get("thought")).strip()


def text_of(msgs):
    texts = [p.get("content", "") for m in msgs for p in m.get("parts", []) if p.get("type") == "text"]
    return texts[-1].strip() if texts else ""


def plain(value):
    return value if isinstance(value, str) or value is None else json.dumps(value)


def when(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def convert(run_dir):
    ev = [json.loads(line) for line in open(run_dir / "events.jsonl")]
    head = ev[0]
    v = head["versions"]
    agents = next((e for e in ev if e["kind"] == "agents"), None)
    if agents is None:
        raise SystemExit(f"{run_dir}: no agents event")
    defs = agents["definitions"]
    spans = read(run_dir / "spans.jsonl")
    by_id = {s["id"]: s for s in spans}
    children = defaultdict(list)
    for s in spans:
        children[s["parent"]].append(s)

    rec = Record(f"google-adk {v['google-adk']} with litellm {v['litellm']}", head["run_id"], True)
    rec.link(rec.run, PAI.partOf, rec.node("session", PAI.Session, head["run_id"], head["run_id"]))
    user = rec.node("agent", PROV.Person, "user", "user")
    approver = rec.node("agent", PROV.Person, "approver", "approver")
    rec.link(rec.run, PROV.wasAssociatedWith, user)
    collab.requester(rec, head.get("requester"))

    # a Workflow declares its graph: the plan (P-Plan) the run follows, beside the steps it ran
    flow = next((e["graph"] for e in ev if e["kind"] == "workflow"), None)
    planned, kinds, before, after = {}, {}, defaultdict(list), defaultdict(list)
    if flow:
        runner = rec.agent(flow["name"])
        rec.link(runner, PROV.actedOnBehalfOf, user)
        plan = rec.node("plan", PPLAN.Plan, flow["name"], flow["name"])
        kinds = {n: d["kind"] for n, d in flow["nodes"].items() if n != "__START__"}
        for name in kinds:
            planned[name] = rec.node("planned", PPLAN.Step, name, name)
            rec.link(planned[name], PPLAN.isStepOfPlan, plan)
        for e in flow["edges"]:
            if e["from"] in planned:
                rec.link(planned[e["to"]], PPLAN.isPreceededBy, planned[e["from"]])
                before[e["to"]].append(e)
                after[e["from"]].append(e)
    node_of_event, node_steps, last_failed = {}, defaultdict(list), {}

    def calls(kind):
        out = defaultdict(list)
        for e in ev:
            if e["kind"] == kind:
                out[e["call_id"]].append(e)
        return out

    tool_start, tool_end, tool_error = calls("tool_start"), calls("tool_end"), calls("tool_error")
    # cost per completion: LiteLLM's logger, or the usage the Claude CLI bridge reports to the model class
    costs = [e for e in ev if e["kind"] in ("litellm", "model_usage")]
    # a person's answers reach the plugin as user messages, not as runner events
    native = [
        (
            e
            if e["kind"] == "event"
            else {
                "session_id": e["session_id"],
                "event": {
                    "content": e["content"],
                    "timestamp": seconds(e["time"]),
                    "id": f"user-{e['time']}",
                    "author": "user",
                },
            }
        )
        for e in ev
        if e["kind"] in ("event", "user_message")
    ]

    steps, agent_of, invocations = {}, {}, Counter()
    model_steps, tool_steps, answers, prompts = [], defaultdict(list), [], []
    failed, agent_tool_results, held, quoted, memory_reads = {}, [], {}, [], []
    done = []
    consumed, span_of_call = set(), {}

    def agent_for(span):
        while span:
            if span["id"] in agent_of:
                return agent_of[span["id"]]
            span = by_id.get(span["parent"])

    def inside(span, top):
        while span:
            if span["id"] == top:
                return True
            span = by_id.get(span["parent"])

    for s in spans:
        op, a, sid = og.op(s), s["attrs"], s["id"]
        parent = steps.get(s["parent"])
        under_call_llm = by_id.get(s["parent"], {}).get("name") == "call_llm"
        # telemetry schema 1 opens each runner call with an invocation span, schema 2 with invoke_workflow
        if s["name"] == "invocation" or op == "invoke_workflow":
            label = flow["name"] if flow and op == "invoke_workflow" else "invocation"
            step = steps[sid] = rec.step(sid, PAI.Step, parent, label, s["start"], s["end"], s["status"])
            if flow and op == "invoke_workflow":
                rec.link(step, PROV.wasAssociatedWith, runner)
                q = rec.iri("association", sid)
                rec.g.add((step, PROV.qualifiedAssociation, q))
                rec.g.add((q, RDF.type, PROV.Association))
                rec.link(q, PROV.agent, runner)
                rec.link(q, PROV.hadPlan, plan)

        elif s["name"].startswith("a2a."):
            # the A2A SDK traces its own request handling around the ADK runner
            steps[sid] = rec.step(
                sid, PAI.Step, parent, s["name"].rsplit(".", 1)[-1], s["start"], s["end"], s["status"], s["error"]
            )

        elif op == "invoke_node":
            name = s["name"].split(" ", 1)[-1]
            step = steps[sid] = rec.step(sid, PAI.Step, parent, name, s["start"], s["end"], s["status"], s["error"])
            if flow:
                rec.link(step, PROV.wasAssociatedWith, runner)
                rec.link(step, PPLAN.correspondsToStep, planned.get(name))
                node_steps[name].append((s, step))
                for event_id in a.get("gcp.vertex.agent.associated_event_ids") or []:
                    node_of_event[event_id] = (name, s, step)

        elif op == "generate_content" and (sid in consumed or under_call_llm):
            continue

        elif op == "invoke_agent":
            name = a["gen_ai.agent.name"]
            retried = last_failed.pop(name, None) if flow else None
            if retried is None:
                invocations[name] += 1
            step = rec.step(sid, PAI.AgentInvocation, parent, name, s["start"], s["end"], s["status"], s["error"])
            rec.set(step, PAI.iteration, invocations[name])
            agent_of[sid] = rec.agent(name)
            rec.link(step, PROV.wasAssociatedWith, agent_of[sid])
            if flow and name in planned:
                rec.link(step, PPLAN.correspondsToStep, planned[name])
                rec.link(agent_of[sid], PROV.actedOnBehalfOf, runner)
                node_steps[name].append((s, step))
                attempt = 1
                if retried is not None:
                    attempt = retried[1] + 1
                    rec.link(step, PAI.retryOf, retried[0])
                    rec.set(step, PAI.attempt, attempt)
                if s["status"] == "failed":
                    last_failed[name] = (step, attempt)
            spec = defs.get(name, {})
            agent_tools = [t["agent"] for t in spec.get("tools", []) if t.get("agent")]
            if agent_tools or spec.get("sub_agents"):
                rec.g.add((step, RDF.type, PAI.Routing))
                for c in agent_tools + spec.get("sub_agents", []):
                    rec.link(step, PAI.candidate, rec.agent(c))
                rec.link(agent_of[sid], PROV.actedOnBehalfOf, user)
            steps[sid] = step

        elif s["name"] == "call_llm" or op == "generate_content":
            # without a call_llm span, the generate_content span is the model call itself
            gen = (
                s
                if op == "generate_content"
                else next((c for c in children[sid] if og.op(c) == "generate_content"), None)
            )
            if gen is not None:
                consumed.add(gen["id"])
            ga = gen["attrs"] if gen else a
            step = rec.step(
                sid, PAI.ModelCall, parent, s["name"].split(" ")[0], s["start"], s["end"], s["status"], s["error"]
            )
            agent = agent_for(s)
            rec.link(step, PROV.wasAssociatedWith, agent)
            og.model_call(rec, step, ga)
            # ADK keeps the sampling settings only in its own request attribute
            config = json.loads(a.get("gcp.vertex.agent.llm_request") or "{}").get("config") or {}
            rec.set(step, PAI.temperature, config.get("temperature"))
            rec.set(step, PAI.topP, config.get("top_p"))
            rec.set(step, PAI.seed, config.get("seed"))
            if not ga.get("gen_ai.request.max_tokens"):
                rec.set(step, PAI.maxTokens, config.get("max_output_tokens"))
            inp, out = og.messages(ga.get("gen_ai.input.messages")), og.messages(ga.get("gen_ai.output.messages"))
            called = og.tool_call_ids(out, "tool_call")
            said = text_of(out)
            # LiteLLM reports cost per completion; join by the tool calls it returned, else by its answer
            match = next((c for c in costs if called and c["tool_call_ids"] == called), None) or next(
                (c for c in costs if not called and not c["tool_call_ids"] and said and c["text"].endswith(said)), None
            )
            if match:
                costs.remove(match)
                cost = match["usage"].get("cost")
                rec.set(step, PAI.cost, None if cost is None else float(cost))
                collab.authorize(rec, step, match)
            model_steps.append((step, inp, out))
            prompts.append((step, s, inp, ga.get("gen_ai.system_instructions") or ""))
            # other agents' tool results reach this call as quoted text, without their call ids
            for m in inp:
                for p in m.get("parts", []):
                    q = QUOTED.match(p.get("content", "")) if p.get("type") == "text" else None
                    if q:
                        quoted.append((step, q["agent"], q["tool"], seconds(s["start"])))
            if said and not called:
                answers.append((s, rec.iri("entity", f"{sid}-output"), said, rec.local(agent)))
            steps[sid] = step
            if gen is not None and gen is not s:
                steps[gen["id"]] = step

        elif op == "execute_tool":
            name, cid = a.get("gen_ai.tool.name"), a.get("gen_ai.tool.call.id")
            if name == "(merged tools)":
                continue
            agent = agent_for(s)
            if cid in (None, "<not specified>") and s["status"] == "failed":
                args = same(a.get("gcp.vertex.agent.tool_call_args"))
                found = [
                    c
                    for c, starts in tool_start.items()
                    if tool_error.get(c) and starts and starts[0]["tool"] == name and same(starts[0]["args"]) == args
                ]
                if len(found) != 1:
                    raise SystemExit(f"failed tool span {name} matches {len(found)} native errors")
                cid = found[0]
            if not tool_start.get(cid):
                # parallel calls and plugin retries leave the call id off the span; the plugin saw the id, so
                # recover it from the earliest unconsumed native call with the same tool and arguments
                args = same(a.get("gcp.vertex.agent.tool_call_args"))
                cid = next(
                    (
                        c
                        for c, starts in sorted(tool_start.items(), key=lambda kv: kv[1][0]["time"] if kv[1] else "")
                        if starts and starts[0]["tool"] == name and same(starts[0].get("args")) == args
                    ),
                    cid,
                )
            if not tool_start.get(cid):
                raise SystemExit(f"tool span {name} {cid} has no matching native event")
            start = tool_start[cid].pop(0)
            end = tool_end[cid].pop(0) if tool_end.get(cid) else {}
            err = tool_error[cid].pop(0) if tool_error.get(cid) else None
            if name == "transfer_to_agent":
                step = rec.step(sid, PAI.Handoff, parent, "transfer_to_agent", s["start"], s["end"], "completed")
                dst = rec.agent(start["args"]["agent_name"])
                rec.link(step, PROV.wasAssociatedWith, agent)
                rec.link(step, PAI.fromAgent, agent)
                rec.link(step, PAI.toAgent, dst)
                rec.link(dst, PROV.actedOnBehalfOf, agent)
                rec.link(parent, PAI.selected, dst)
                steps[sid] = step
                continue
            result = end.get("result")
            waiting = isinstance(result, dict) and "requires confirmation" in str(result.get("error", ""))
            status = "failed" if err else "interrupted" if waiting else "completed"
            step = rec.step(sid, PAI.ToolCall, parent, name, s["start"], s["end"], status, err and err["error"])
            rec.link(step, PROV.wasAssociatedWith, agent)
            args = json.dumps(start["args"], ensure_ascii=False)
            og.tool_call(rec, step, {"gen_ai.tool.name": name}, args, None if waiting else plain(result))
            res = None if waiting else rec.iri("entity", f"{sid}-result")
            tool_steps[cid].append(step)
            if waiting:
                held[cid] = {"step": step, "arguments": rec.iri("entity", f"{sid}-arguments")}
            elif cid in held:
                rec.used(step, held[cid]["arguments"])
                held[cid]["ran"] = step
            tool = next((t for t in defs.get(rec.local(agent), {}).get("tools", []) if t["name"] == name), {})
            if tool.get("agent"):
                selected = rec.agent(tool["agent"])
                rec.link(parent, PAI.selected, selected)
                rec.link(selected, PROV.actedOnBehalfOf, agent)
                agent_tool_results.append((s, res, plain(result)))
            # a retry repeats the same call: same agent, tool, and arguments
            key = (rec.local(agent), name, same(start["args"]))
            attempt = 1
            if key in failed:
                previous, attempt = failed.pop(key)
                attempt += 1
                rec.link(step, PAI.retryOf, previous)
                rec.set(step, PAI.attempt, attempt)
            if err:
                failed[key] = (step, attempt)
            steps[sid] = step
            span_of_call[cid] = s
            if res is not None:
                done.append((rec.local(agent), name, seconds(s["end"]), res))
            if name == "load_memory" and isinstance(result, dict):
                memory_reads.append((step, agent, result, s))

        else:
            raise SystemExit(f"span {s['name']} has no mapping")

    def source_of(agent, text, before, slack=0):
        # a written value comes from the latest answer of its writer with the same text
        return latest([(seconds(x[0]["end"]), x[1]) for x in answers if x[3] == agent and x[2] == text], before, slack)

    def judged(by, before):
        # a check judges the latest answer before it that another agent gave
        return latest([(seconds(x[0]["end"]), x[1]) for x in answers if x[3] != by], before)

    def one(responses, text=None):
        # a memory read or an effect belongs to the tool response of its event that carries its text
        found = [r for r in responses if r["name"] != CONFIRM]
        if len(found) > 1 and text:
            found = [r for r in found if text in plain((r["response"] or {}).get("result"))]
        if len(found) != 1:
            raise SystemExit(f"an event declares a fact beside {len(found)} tool responses")
        return found[0]

    def tool_step(cid):
        return tool_steps[cid][-1] if tool_steps.get(cid) else None

    for step, agent, tool, start in quoted:
        found = [res for a, t, end, res in done if a == agent and t == tool and end <= start]
        if found:
            rec.used(step, found[-1])

    # ADK's memory service makes no span or event; load_memory returns each memory with its author and time,
    # which name the event that the memory holds
    for step, reader, result, span in memory_reads:
        for m in result.get("memories") or []:
            value = said_in(m.get("content"))
            source = next(
                (
                    x["event"]
                    for x in native
                    if x["event"].get("author") == m.get("author") and said_in(x["event"].get("content")) == value
                ),
                None,
            )
            if source is None:
                raise SystemExit(f"memory by {m.get('author')} has no event")
            key = source["id"]
            if (MEMORY, key) not in rec.versions:
                at = when(source["timestamp"])
                owner = next(
                    (
                        sid
                        for sid, a in agent_of.items()
                        if rec.local(a) == m["author"]
                        and seconds(by_id[sid]["start"]) <= source["timestamp"] <= seconds(by_id[sid]["end"]) + 1
                    ),
                    None,
                )
                write = rec.step(
                    f"{key}-memory-write", PAI.MemoryAccess, steps.get(owner), "memory write", at, at, "completed"
                )
                rec.link(write, PROV.wasAssociatedWith, rec.agent(m["author"]))
                record = rec.memory_write(MEMORY, key, value, write)
                rec.set(record, PAI.scope, "user")
                origin = source_of(m["author"], value, source["timestamp"], slack=1)
                if origin is not None:
                    rec.derived(record, origin, "inferred")
            reading = rec.step(
                f"{span['id']}-memory-read",
                PAI.MemoryAccess,
                step,
                "memory read",
                span["start"],
                span["end"],
                "completed",
            )
            rec.link(reading, PROV.wasAssociatedWith, reader)
            rec.derived(rec.iri("entity", f"{span['id']}-result"), rec.memory_read(MEMORY, key, reading), "inferred")

    approvals = []
    for row in native:
        e = row["event"]
        delta = (e.get("actions") or {}).get("state_delta") or {}
        at = when(e["timestamp"])
        responses = [
            p["function_response"] for p in (e.get("content") or {}).get("parts") or [] if "function_response" in p
        ]
        for r in responses:
            if r["name"] == REQUEST_INPUT:
                ask = next(
                    (
                        p["function_call"]
                        for x in native
                        for p in (x["event"].get("content") or {}).get("parts") or []
                        if "function_call" in p and p["function_call"].get("id") == r["id"]
                    ),
                    None,
                )
                if ask is None:
                    raise SystemExit(f"input {r['id']} has no request")
                payload = (ask.get("args") or {}).get("payload") or {}
                shown = payload.get("text") or next(
                    (v for v in (payload.get("args") or {}).values() if isinstance(v, str)), None
                )
                draft = next((x[1] for x in reversed(answers) if x[2] == (shown or "").strip()), None)
                if draft is None:
                    # the shown text is no recorded answer: an application that declares its own approval
                    # (with what it showed) records it, and a check without what it evaluated is not one
                    continue
                check = rec.step(f"{e['id']}-approval", PAI.Check, None, "approval", at, at, "completed")
                rec.link(check, PROV.wasAssociatedWith, approver)
                rec.link(check, PAI.checked, draft)
                answer = r.get("response") or {}
                approved = answer.get("confirmed") is True or answer.get("decision") == "approve"
                rec.set(check, PAI.outcome, "approve" if approved else "reject")
                approvals.append((e["timestamp"], (check, draft)))
            elif r["name"] == CONFIRM:
                ask = next(
                    (
                        p["function_call"]
                        for x in native
                        for p in (x["event"].get("content") or {}).get("parts") or []
                        if "function_call" in p and p["function_call"].get("id") == r["id"]
                    ),
                    None,
                )
                if ask is None:
                    raise SystemExit(f"confirmation {r['id']} has no request")
                cid = ask["args"]["originalFunctionCall"]["id"]
                if cid not in held:
                    raise SystemExit(f"confirmed call {cid} was never held")
                check = rec.step(f"{e['id']}-approval", PAI.Check, None, "approval", at, at, "completed")
                rec.link(check, PROV.wasAssociatedWith, approver)
                rec.link(check, PAI.checked, held[cid]["arguments"])
                rec.set(check, PAI.outcome, "approve" if r["response"].get("confirmed") else "reject")
                rec.link(held[cid].get("ran"), PROV.wasInformedBy, check)
        for name, data in delta.items():
            if name == "check":
                check = rec.step(f"{e['id']}-check", PAI.Check, None, "check", at, at, "completed")
                rec.link(check, PROV.wasAssociatedWith, rec.agent(data["by"]))
                rec.link(check, PAI.checked, judged(data["by"], e["timestamp"]))
                rec.set(check, PAI.iteration, data.get("iteration"))
                rec.set(check, PAI.outcome, data["outcome"])
                rec.set(check, PAI.reason, data.get("reason"))
            elif name == "effect" and e.get("author") == data["by"]:
                effect = rec.entity(f"{e['id']}-effect", PAI.Effect, "effect", data["target"])
                rec.set(effect, PAI.target, data["target"])
                rec.link(effect, PROV.wasAttributedTo, rec.agent(data["by"]))
                if e["id"] in node_of_event:
                    _, span, step = node_of_event[e["id"]]
                    rec.generated(effect, step)
                    check, draft = latest(approvals, seconds(span["start"])) or (None, None)
                    rec.used(step, draft)
                    rec.link(step, PROV.wasInformedBy, check)
                else:
                    rec.generated(effect, tool_step(one(responses, data["target"])["id"]))

    if flow:

        def answer_of(agent, before):
            return latest([(seconds(x[0]["end"]), x[1]) for x in answers if x[3] == agent], before)

        for row in native:
            e = row["event"]
            route = (e.get("actions") or {}).get("route")
            if route is None or e["id"] not in node_of_event:
                continue
            name, span, step = node_of_event[e["id"]]
            routes = set(route) if isinstance(route, list) else {route}
            edges = [x for x in after[name] if x["route"] is not None]
            matched = [x for x in edges if routes & (set(x["route"]) if isinstance(x["route"], list) else {x["route"]})]
            matched = matched or [x for x in edges if x["route"] == DEFAULT_ROUTE]
            if not any(kinds.get(x["to"]) == "agent" for x in matched):
                continue
            rec.g.add((step, RDF.type, PAI.Routing))
            rec.set(step, PAI.reason, ", ".join(str(r) for r in route) if isinstance(route, list) else str(route))
            for x in edges:
                if kinds.get(x["to"]) == "agent":
                    rec.link(step, PAI.candidate, rec.agent(x["to"]))
            for x in matched:
                if kinds.get(x["to"]) == "agent":
                    rec.link(step, PAI.selected, rec.agent(x["to"]))
            for x in before[name]:
                if kinds.get(x["from"]) == "agent":
                    rec.used(step, answer_of(x["from"], seconds(span["start"])))

        for step, span, inp, instructions in prompts:
            start = seconds(span["start"])
            for m in inp:
                for p in m.get("parts", []):
                    try:
                        joined = json.loads(p.get("content", "")) if p.get("type") == "text" else None
                    except ValueError:
                        joined = None
                    if isinstance(joined, dict):
                        for agent, value in joined.items():
                            if kinds.get(agent) == "agent" and isinstance(value, str):
                                rec.used(
                                    step,
                                    latest(
                                        [
                                            (seconds(x[0]["end"]), x[1])
                                            for x in answers
                                            if x[3] == agent and x[2] == value.strip()
                                        ],
                                        start,
                                    ),
                                )
            for _, out, said, agent in answers:
                if kinds.get(agent) == "agent" and len(said) > 20 and said in str(instructions):
                    rec.used(
                        step,
                        latest(
                            [(seconds(x[0]["end"]), x[1]) for x in answers if x[3] == agent and x[2] == said], start
                        ),
                    )

        for name, runs in node_steps.items():
            if kinds.get(name) != "join":
                continue
            for span, step in runs:
                for into in after[name]:
                    if kinds.get(into["to"]) != "agent":
                        continue
                    for x in before[name]:
                        if kinds.get(x["from"]) != "agent":
                            continue
                        h = rec.step(
                            f"{span['id']}-handoff-{x['from']}",
                            PAI.Handoff,
                            steps.get(span["parent"]),
                            name,
                            span["start"],
                            span["end"],
                            "completed",
                        )
                        rec.link(h, PROV.wasAssociatedWith, runner)
                        rec.link(h, PAI.fromAgent, rec.agent(x["from"]))
                        rec.link(h, PAI.toAgent, rec.agent(into["to"]))
                        rec.used(h, answer_of(x["from"], seconds(span["start"])))

    leftover = [e["tool"] for calls_ in tool_start.values() for e in calls_]
    if leftover:
        raise SystemExit(f"{len(leftover)} native tool calls had no matching span: {leftover}")
    og.link_tool_calls(rec, model_steps, {cid: s[-1] for cid, s in tool_steps.items()})

    # an agent used as a tool returns its final answer as the tool result
    for span, res, output in agent_tool_results:
        for s, out, said, _ in answers:
            if inside(s, span["id"]) and said == (output or "").strip():
                rec.derived(res, out, "inferred")
    return rec
