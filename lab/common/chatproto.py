"""Chat turns with tool calls over a text-in, JSON-out model such as `claude -p`.

The conversation is rendered as a transcript, and the reply is constrained by a JSON schema in which
`tool_calls` can only name the tools the agent has. Several calls in one reply run in parallel in both
frameworks, as with any function-calling model.
"""

import json
import uuid


def render(turns):
    # turns: [{"role": user|assistant|tool|system, "text": str, "tool_calls": [{id,name,arguments}],
    #          "tool_call_id": str, "name": str}]
    out = []
    for t in turns:
        role = t["role"]
        if role == "system":
            continue
        if role == "user":
            out.append(f"[user]\n{t.get('text', '')}")
        elif role == "assistant":
            if t.get("text"):
                out.append(f"[assistant]\n{t['text']}")
            for c in t.get("tool_calls") or []:
                out.append(f"[assistant called tool] id={c['id']} {c['name']}({json.dumps(c.get('arguments') or {})})")
        elif role == "tool":
            out.append(f"[tool result] id={t.get('tool_call_id')} {t.get('name', '')}\n{t.get('text', '')}")
    return "\n\n".join(out)


def tools_text(tools):
    lines = []
    for spec in tools:
        lines.append(f"- {spec['name']}: {spec.get('description', '').strip()}\n  parameters: "
                     f"{json.dumps(spec.get('parameters') or {'type': 'object', 'properties': {}})}")
    return "\n".join(lines)


def schema(tools, answer=None):
    """The reply schema of an agent with tools. An agent with an output schema answers in `answer`, which follows it
    (its $defs move to the root, where its $refs point)."""
    names = [t["name"] for t in tools]
    out = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "Your answer when you call no tool; empty otherwise."},
            "tool_calls": {"type": "array", "items": {
                "type": "object",
                "properties": {"name": {"type": "string", "enum": names},
                               "arguments": {"type": "object"}},
                "required": ["name", "arguments"]}},
        },
        "required": ["text", "tool_calls"],
    }
    if answer:
        answer = dict(answer)
        if "$defs" in answer:
            out["$defs"] = answer.pop("$defs")
        out["properties"]["text"]["description"] = "Empty: your answer goes in answer."
        out["properties"]["answer"] = {**answer, "description": "Your answer when you call no tool; omit it otherwise."}
    return out


def prompt(turns, tools, response_schema=None):
    convo = render(turns)
    if tools:
        return (f"<conversation>\n{convo}\n</conversation>\n\nTools the application can run for you:\n"
                f"{tools_text(tools)}\n\n"
                "Write the next assistant turn as JSON. You cannot run these tools yourself: to use them, list "
                "the calls in the tool_calls field and leave text empty, and the application runs them and "
                "returns the results. You may list several calls at once; they run in parallel. Use only "
                "arguments the parameters allow. When you have what you need, answer in the "
                f"{'answer' if response_schema else 'text'} field with tool_calls empty.")
    if response_schema:
        return f"<conversation>\n{convo}\n</conversation>\n\nWrite the next assistant turn as JSON matching the schema."
    return f"<conversation>\n{convo}\n</conversation>\n\nWrite the next assistant turn."


PROTOCOL = ("Your only tool is the one that returns your structured answer. The tools named in the user message "
            "are run by the application, not by you: never try to call them directly. To use them, list them in "
            "the tool_calls field of your structured answer.")


def system_of(turns, tools=None):
    text = "\n\n".join(t["text"] for t in turns if t["role"] == "system" and t.get("text"))
    return f"{text}\n\n{PROTOCOL}".strip() if tools else text


def parse(reply, tools):
    # reply: the bridge response; returns (text, [{id, name, arguments}])
    data = reply.get("structured")
    if tools and isinstance(data, dict):
        known = {t["name"] for t in tools}
        calls = [{"id": f"call_{uuid.uuid4().hex[:12]}", "name": c["name"], "arguments": c.get("arguments") or {}}
                 for c in data.get("tool_calls") or [] if c.get("name") in known]
        if not calls and isinstance(data.get("answer"), (dict, list)):
            return json.dumps(data["answer"]), []
        return (data.get("text") or "").strip(), calls
    if isinstance(data, (dict, list)):
        return json.dumps(data), []
    return reply.get("text", ""), []
