"""Capture of ADK's native events for PROV-VOC: the event stream (workflow node outputs, state changes, routes), agent,
model, and tool callbacks, the usage and authorization the Claude CLI bridge reports for each model call, the searches
inside web_search, and the A2A messages sent to plugins. The session is the lab run."""

import contextvars
import json
import logging
from importlib.metadata import version

from google.adk.agents import LlmAgent
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.agent_tool import AgentTool

from common import runlog

logger = logging.getLogger(__name__)
# (run id, requester, agent) of the call in progress
CURRENT = contextvars.ContextVar("current", default=("", "lab", ""))
VERSIONS = ("google-adk", "google-genai", "opentelemetry-sdk")
_events = {}


def events_for(run_id):
    if run_id not in _events:
        _events[run_id] = runlog.Events(runlog.run_dir(run_id, "adk") / "events.jsonl")
    return _events[run_id]


def requester_of(run_id):
    try:
        return json.loads((runlog.RUNS / run_id / "meta.json").read_text()).get("requester", "lab")
    except (OSError, ValueError):
        return "lab"


def dump(obj):
    return obj.model_dump(mode="json", exclude_none=True) if obj is not None else None


def definitions(agents):
    def tool(t):
        return {"name": t.name, "agent": t.agent.name if isinstance(t, AgentTool) else None,
                "require_confirmation": getattr(t, "_require_confirmation", False) is True}
    out = {}
    for a in agents:
        tools = [tool(t) for t in getattr(a, "tools", []) if hasattr(t, "name")] + \
                [{"name": t.__name__, "agent": None, "require_confirmation": False}
                 for t in getattr(a, "tools", []) if callable(t) and not hasattr(t, "name")]
        out[a.name] = {"tools": tools, "sub_agents": [s.name for s in getattr(a, "sub_agents", [])]}
    return out


def graph(workflow):
    """The Workflow as declared: its nodes, their kind and retry policy, and its routed edges (the plan of each run)."""
    def kind(n):
        name = type(n).__name__
        return "agent" if isinstance(n, LlmAgent) else "join" if name == "JoinNode" else \
            "function" if name == "FunctionNode" else name
    nodes = {}
    for e in workflow.graph.edges:
        for n in (e.from_node, e.to_node):
            retry = getattr(n, "retry_config", None)
            nodes[n.name] = {"kind": kind(n), "retry_max_attempts": retry.max_attempts if retry else None}
    return {"name": workflow.name, "nodes": nodes,
            "edges": [{"from": e.from_node.name, "to": e.to_node.name, "route": e.route} for e in workflow.graph.edges]}


def run_of(inv):
    """The lab run an invocation belongs to. An agent used as a tool (AgentTool) runs in a session of its own that
    copies the parent's state, so the run id travels in the state; the session id is the run id everywhere else."""
    return (inv.session.state or {}).get("lab_run") or inv.session.id


class Native(BasePlugin):
    def __init__(self, provider, agents, workflow=None):
        super().__init__(name="native")
        self.provider, self.agents, self.workflow = provider, agents, workflow

    def ids(self, ctx):
        inv = getattr(ctx, "_invocation_context", ctx)
        return {"invocation_id": inv.invocation_id, "session_id": inv.session.id, "branch": inv.branch}

    def ev(self, ctx):
        inv = getattr(ctx, "_invocation_context", ctx)
        return events_for(run_of(inv))

    def bind(self, ctx, agent):
        inv = getattr(ctx, "_invocation_context", ctx)
        run_id = run_of(inv)
        CURRENT.set((run_id, requester_of(run_id), agent))

    async def on_user_message_callback(self, *, invocation_context, user_message):
        run_id = run_of(invocation_context)
        ev = events_for(run_id)
        marker = runlog.run_dir(run_id, "adk") / ".started"
        if not marker.exists():
            marker.touch()
            ev("run", run_id=f"adk-{run_id}", framework="adk", provider=self.provider, requester=requester_of(run_id),
               versions={**{p: version(p) for p in VERSIONS}, "litellm": "none"})
            ev("agents", definitions=definitions(self.agents))
            if self.workflow is not None:
                ev("workflow", graph=graph(self.workflow))
        ev("user_message", content=dump(user_message), **self.ids(invocation_context))

    async def on_event_callback(self, *, invocation_context, event):
        events_for(run_of(invocation_context))("event", event=dump(event), **self.ids(invocation_context))

    async def before_agent_callback(self, *, agent, callback_context):
        self.bind(callback_context, agent.name)
        self.ev(callback_context)("agent_start", agent=agent.name, **self.ids(callback_context))

    async def after_agent_callback(self, *, agent, callback_context):
        self.ev(callback_context)("agent_end", agent=agent.name, **self.ids(callback_context))

    async def before_model_callback(self, *, callback_context, llm_request):
        self.bind(callback_context, callback_context.agent_name)

    async def after_model_callback(self, *, callback_context, llm_response):
        self.ev(callback_context)("model_end", agent=callback_context.agent_name,
                                  usage=dump(llm_response.usage_metadata), model=llm_response.model_version,
                                  **self.ids(callback_context))

    async def before_tool_callback(self, *, tool, tool_args, tool_context):
        self.bind(tool_context, tool_context.agent_name)
        from . import search_tools
        ev = self.ev(tool_context)
        search_tools.SEARCH_LOG.set(lambda reply, cid=tool_context.function_call_id: ev(
            "search_trace", call_id=cid, model=reply.get("model"), cost=reply.get("cost_usd"), usage=reply.get("usage"),
            authorization=reply.get("authorization"),
            tool_uses=[{k: u.get(k) for k in ("name", "input", "is_error", "result")} for u in reply.get("tool_uses", [])]))
        search_tools.CURRENT.set(CURRENT.get())
        ev("tool_start", tool=tool.name, args=tool_args, call_id=tool_context.function_call_id,
           agent=tool_context.agent_name, **self.ids(tool_context))

    async def after_tool_callback(self, *, tool, tool_args, tool_context, result):
        result = dump(result) if hasattr(result, "model_dump") else result
        self.ev(tool_context)("tool_end", tool=tool.name, call_id=tool_context.function_call_id, result=result,
                              **self.ids(tool_context))

    async def on_tool_error_callback(self, *, tool, tool_args, tool_context, error):
        self.ev(tool_context)("tool_error", tool=tool.name, call_id=tool_context.function_call_id,
                              error=type(error).__name__, message=str(error), **self.ids(tool_context))


def on_reply(reply, authz, said, calls):
    """Usage, cost, and authorization of one model call answered through the bridge."""
    run_id, requester, agent = CURRENT.get()
    if not run_id:
        return
    reply = reply or {}
    events_for(run_id)("model_usage", agent=agent, model=reply.get("model"),
                       usage={**(reply.get("usage") or {}), "cost": reply.get("cost_usd")}, text=said,
                       tool_call_ids=[c["id"] for c in calls], authorization=authz, account=reply.get("account"),
                       requester=requester, duration_ms=reply.get("duration_ms"))


def all_agents(roots):
    seen, out = set(), []

    def walk(a):
        if not isinstance(a, LlmAgent) or a.name in seen:
            return
        seen.add(a.name)
        out.append(a)
        for s in a.sub_agents:
            walk(s)
        for t in getattr(a, "tools", []):
            if isinstance(t, AgentTool):
                walk(t.agent)
    for r in roots:
        walk(r)
    return out
