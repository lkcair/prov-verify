import json

from ..config import PAI, PROV
from ..record import Record
from ..spans import read

MODEL_OPS = {"chat", "generate_content", "text_completion"}
MEMORY_OPS = {"search_memory", "create_memory", "update_memory", "upsert_memory", "delete_memory"}


def op(span):
    return span["attrs"].get("gen_ai.operation.name")


def messages(value):
    try:
        return json.loads(value) if isinstance(value, str) else (value or [])
    except ValueError:
        return []


def tool_call_ids(msgs, kind):
    return [p.get("id") for m in msgs for p in m.get("parts", []) if p.get("type") == kind and p.get("id")]


def model_call(rec, step, attrs):
    a = attrs
    rec.link(
        step,
        PAI.usedModel,
        rec.model(
            a.get("gen_ai.response.model") or a.get("gen_ai.request.model"),
            a.get("gen_ai.provider.name") or a.get("gen_ai.system"),
        ),
    )
    rec.set(step, PAI.temperature, a.get("gen_ai.request.temperature"))
    rec.set(step, PAI.topP, a.get("gen_ai.request.top_p"))
    rec.set(step, PAI.maxTokens, a.get("gen_ai.request.max_tokens"))
    rec.set(step, PAI.seed, a.get("gen_ai.request.seed"))
    rec.set(step, PAI.inputTokens, a.get("gen_ai.usage.input_tokens"))
    rec.set(step, PAI.outputTokens, a.get("gen_ai.usage.output_tokens"))
    reasons = a.get("gen_ai.response.finish_reasons")
    rec.set(step, PAI.finishReason, ",".join(reasons) if isinstance(reasons, list) else reasons)
    sid = rec.local(step)
    inp, out = messages(a.get("gen_ai.input.messages")), messages(a.get("gen_ai.output.messages"))
    if inp:
        rec.used(step, rec.entity(f"{sid}-input", PAI.Message, "model input", json.dumps(inp)))
    if out:
        rec.generated(rec.entity(f"{sid}-output", PAI.Message, "model output", json.dumps(out)), step)
    return inp, out


def tool_call(rec, step, attrs, arguments=None, result=None):
    a = attrs
    name = a.get("gen_ai.tool.name")
    tool = rec.tool(name)
    rec.link(step, PAI.usedTool, tool)
    sid = rec.local(step)
    args = a.get("gen_ai.tool.call.arguments", arguments)
    if args is not None:
        rec.used(step, rec.entity(f"{sid}-arguments", PROV.Entity, f"{name} arguments", args))
    res = a.get("gen_ai.tool.call.result", result)
    if res is not None:
        rec.generated(rec.entity(f"{sid}-result", PROV.Entity, f"{name} result", res), step)
    return tool


def link_tool_calls(rec, model_steps, tool_steps):
    def steps(cid):
        found = tool_steps.get(cid, [])
        return found if isinstance(found, list) else [found]

    for step, inp, out in model_steps:
        sid = rec.local(step)
        for cid in tool_call_ids(out, "tool_call"):
            for tool in steps(cid):
                rec.used(tool, rec.iri("entity", f"{sid}-output"))
        for cid in tool_call_ids(inp, "tool_call_response"):
            for tool in steps(cid):
                result = rec.iri("entity", f"{rec.local(tool)}-result")
                if (result, None, None) in rec.g:
                    rec.used(step, result)


def session(rec, spans):
    for s in spans:
        cid = s["attrs"].get("gen_ai.conversation.id") or s["attrs"].get("session.id")
        if cid:
            n = rec.node("session", PAI.Session, cid, cid)
            rec.link(rec.run, PAI.partOf, n)
            return n


CLASSES = {
    "invoke_agent": PAI.AgentInvocation,
    "execute_tool": PAI.ToolCall,
    **{o: PAI.MemoryAccess for o in MEMORY_OPS},
}


def convert(run_dir):
    spans = read(run_dir / "spans.jsonl")
    captured = any(s["attrs"].get("gen_ai.input.messages") for s in spans)
    rec = Record("otel-genai spans", run_dir.name, captured)
    session(rec, spans)
    by_id = {s["id"]: s for s in spans}
    steps, model_steps, tool_steps = {}, [], {}

    def agent_of(s):
        while s:
            if op(s) == "invoke_agent" and s["attrs"].get("gen_ai.agent.name"):
                return rec.agent(s["attrs"]["gen_ai.agent.name"])
            s = by_id.get(s["parent"])

    for s in spans:
        o = op(s)
        cls = PAI.ModelCall if o in MODEL_OPS else CLASSES.get(o, PAI.Step)
        if cls == PAI.ToolCall and not s["attrs"].get("gen_ai.tool.name"):
            cls = PAI.Step
        steps[s["id"]] = rec.step(s["id"], cls, None, s["name"], s["start"], s["end"], s["status"], s["error"])
    for s in spans:
        step = steps[s["id"]]
        if s["parent"] in steps:
            rec.g.remove((step, PAI.partOf, None))
            rec.link(step, PAI.partOf, steps[s["parent"]])
        rec.link(step, PROV.wasAssociatedWith, agent_of(s))
        o = op(s)
        if o in MODEL_OPS:
            inp, out = model_call(rec, step, s["attrs"])
            model_steps.append((step, inp, out))
        elif o == "execute_tool" and s["attrs"].get("gen_ai.tool.name"):
            tool_call(rec, step, s["attrs"])
            if s["attrs"].get("gen_ai.tool.call.id"):
                tool_steps[s["attrs"]["gen_ai.tool.call.id"]] = step
    for s in spans:
        newer_terms(rec, s, steps[s["id"]], agent_of(s))
    link_tool_calls(rec, model_steps, tool_steps)
    return rec


WRITES = {"create_memory", "update_memory", "upsert_memory"}


def record_ids(attrs):
    ids = [attrs["gen_ai.memory.record.id"]] if attrs.get("gen_ai.memory.record.id") else []
    for r in messages(attrs.get("gen_ai.memory.records")):
        if isinstance(r, dict) and r.get("id"):
            ids.append(r["id"])
    return list(dict.fromkeys(ids))


def newer_terms(rec, s, step, agent):
    """Terms the GenAI conventions added in development (2025-2026) that no evaluated instrumentor emitted yet:
    agent transfers through tool calls, memory records of memory operations, and evaluation results."""
    a, o = s["attrs"], op(s)
    target = a.get("gen_ai.transfer.target.name")
    if o == "execute_tool" and target:
        hand = rec.step(f"{s['id']}-transfer", PAI.Handoff, step, "transfer", s["start"], s["end"], s["status"])
        if agent is not None:
            rec.link(hand, PAI.fromAgent, agent)
            rec.link(rec.agent(target), PROV.actedOnBehalfOf, agent)
        rec.link(hand, PAI.toAgent, rec.agent(target))
    if o in MEMORY_OPS:
        store = a.get("gen_ai.memory.store.id") or "memory"
        values = {r.get("id"): r.get("content") for r in messages(a.get("gen_ai.memory.records")) if isinstance(r, dict)}
        for rid in record_ids(a):
            if o in WRITES:
                rec.memory_write(store, rid, values.get(rid), step)
            else:
                rec.memory_read(store, rid, step)
    for i, e in enumerate(s.get("events") or []):
        if e.get("name") != "gen_ai.evaluation.result":
            continue
        ea = e.get("attributes") or {}
        outcome = OUTCOMES.get(str(ea.get("gen_ai.evaluation.score.label", "")).lower())
        judged = [x for x in rec.g.subjects(PROV.wasGeneratedBy, step)]
        if outcome is None or not judged:
            continue  # a label the record cannot read as pass or fail, or no output of the span to judge
        name = ea.get("gen_ai.evaluation.name") or "evaluation"
        when = e.get("timestamp") or s["end"]
        check = rec.step(f"{s['id']}-evaluation-{i}", PAI.Check, step, name, when, when, "completed")
        rec.link(check, PROV.wasAssociatedWith, rec.agent("evaluator"))
        rec.link(check, PAI.checked, sorted(judged)[-1])
        rec.set(check, PAI.outcome, outcome)
        rec.set(check, PAI.reason, ea.get("gen_ai.evaluation.explanation") or name)


# evaluation labels of the conventions' examples, read as a check outcome
OUTCOMES = {"pass": "pass", "correct": "pass", "relevant": "pass", "true": "pass",
            "fail": "fail", "incorrect": "fail", "not_relevant": "fail", "false": "fail"}
