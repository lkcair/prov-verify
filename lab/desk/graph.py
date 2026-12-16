"""The filings desk on LangGraph: a filings analyst and a solvency analyst in parallel, then a filings note in memory.

Called by the ADK orchestrator over A2A. Capture follows PROV-VOC: the official OpenTelemetry GenAI instrumentor for
LangChain writes the spans, and LangChain callbacks plus custom events write the native events.
"""

import json
import logging
import operator
from typing import Annotated, TypedDict

from langchain.agents import create_agent
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.callbacks.manager import adispatch_custom_event
from langchain_core.messages import ToolMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.store.base import BaseStore
from langgraph.types import RetryPolicy

from shared import data
from . import models
from .models import CURRENT

logger = logging.getLogger(__name__)
PREFIX = {"filings_analyst": "F", "solvency_analyst": "S"}


class Native(BaseCallbackHandler):
    """LangChain callbacks as native events, the fields the PROV-VOC LangGraph converter reads."""

    def __init__(self, events):
        self.events = events

    def meta(self, metadata):
        keep = ("langgraph_node", "langgraph_step", "langgraph_triggers", "langgraph_checkpoint_ns", "thread_id")
        return {k: v for k, v in (metadata or {}).items() if k in keep}

    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, metadata=None, name=None, **kw):
        self.events("chain_start", run_id=run_id, parent_run_id=parent_run_id, name=name or kw.get("run_name"),
                    reads=sorted(inputs) if isinstance(inputs, dict) else None, **self.meta(metadata))

    def on_chain_end(self, outputs, *, run_id, **kw):
        self.events("chain_end", run_id=run_id, writes=sorted(outputs) if isinstance(outputs, dict) else None)

    def on_chain_error(self, error, *, run_id, **kw):
        self.events("chain_error", run_id=run_id, error=type(error).__name__)

    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, metadata=None, **kw):
        self.events("model_start", run_id=run_id, parent_run_id=parent_run_id, **self.meta(metadata))

    def on_llm_end(self, response, *, run_id, **kw):
        out = response.llm_output or {}
        self.events("model_end", run_id=run_id, usage=out.get("token_usage") or {}, model=out.get("model_name"),
                    authorization=out.get("authorization"), account=out.get("account"),
                    requester=out.get("requester"), duration_ms=out.get("duration_ms"))

    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, metadata=None, **kw):
        self.events("tool_start", run_id=run_id, parent_run_id=parent_run_id, name=(serialized or {}).get("name"),
                    input=input_str, **self.meta(metadata))

    def on_tool_end(self, output, *, run_id, **kw):
        self.events("tool_end", run_id=run_id, output=str(getattr(output, "content", output)))

    def on_tool_error(self, error, *, run_id, **kw):
        self.events("tool_error", run_id=run_id, error=type(error).__name__)

    def on_custom_event(self, name, data_, *, run_id, metadata=None, **kw):
        self.events(name, run_id=run_id, **data_, **self.meta(metadata))


def _merge(a, b):
    return {**(a or {}), **(b or {})}


class State(TypedDict, total=False):
    run_id: str
    ticker: str
    requester: str
    fault: str
    evidence: Annotated[list, operator.add]
    notes: Annotated[dict, _merge]


@tool
def get_financial_facts(ticker: str) -> str:
    """Latest financial facts from the company's SEC XBRL filings with year-ago values, margins, trailing
    twelve-month sums, and free cash flow, each with its exact origin."""
    return json.dumps(data.xbrl_evidence(ticker))


@tool
def get_recent_filings(ticker: str) -> str:
    """The company's most recent 10-K, 10-Q, 8-K and proxy filings with dates, items, and links."""
    return json.dumps(data.recent_filings(ticker))


@tool
def compute_altman_z(ticker: str) -> str:
    """Altman Z'' bankruptcy-risk score from the latest SEC balance sheet, with every input it used."""
    return json.dumps(data.altman(ticker))


TOOLS = {"filings_analyst": [get_financial_facts, get_recent_filings], "solvency_analyst": [compute_altman_z]}
PROMPTS = {
    "filings_analyst": "You are a filings analyst. Call get_financial_facts and get_recent_filings for the ticker "
                       "(both at once), then give four sentences on growth, margins, cash flow and balance sheet, and "
                       "any notable recent filing. Use only numbers the tools returned.",
    "solvency_analyst": "You are a credit analyst. Call compute_altman_z for the ticker, then give two sentences on "
                        "the score, its zone, and which component drives it. If the tool reports missing inputs, say "
                        "the score does not apply to this company and why. Use only numbers the tool returned.",
}


def evidence_from(messages, prefix, by):
    items, n = [], 0
    for m in messages:
        if not isinstance(m, ToolMessage):
            continue
        try:
            payload = json.loads(m.content)
        except (TypeError, ValueError):
            continue
        found = []
        for e in payload.get("evidence") or payload.get("filings") or []:
            n += 1
            found.append({**e, "id": f"{prefix}{n}", "by": by, "tool": m.name, "tool_call_id": m.tool_call_id})
        ids = {e.get("key"): e["id"] for e in found if e.get("key")}
        for e in found:
            if e.get("derived_from"):
                e["inputs"] = [ids[k] for k in e["derived_from"] if k in ids]
        items += found
    return items


FAULTED = set()


class InjectedFault(ConnectionError):
    """A failure the test harness asked for, so a run exercises and records a retry."""


def build(provider, store=None, checkpointer=None):
    def analyst(name):
        async def node(state: State):
            CURRENT.set((state["run_id"], state.get("requester", "lab"), name))
            agent = create_agent(models.chat(provider, "analyst"), TOOLS[name], name=name, system_prompt=PROMPTS[name])
            out = await agent.ainvoke({"messages": [("user", f"Ticker: {state['ticker']}.")]})
            if state.get("fault") == "desk_retry" and name == "filings_analyst" and state["run_id"] not in FAULTED:
                FAULTED.add(state["run_id"])
                logger.warning("run %s: injected fault in %s (test)", state["run_id"], name)
                await adispatch_custom_event("fault_injected", {"by": name, "fault": "desk_retry"})
                raise InjectedFault(f"injected fault for a retry test: {name} failed once on purpose after its agent ran")
            items = evidence_from(out["messages"], PREFIX[name], name)
            await adispatch_custom_event("evidence", {"by": name, "items": items})
            return {"evidence": items, "notes": {name: out["messages"][-1].text}}
        return node

    async def note(state: State, *, store: BaseStore):
        text = (state.get("notes") or {}).get("filings_analyst", "")
        await store.aput(("notes", state["ticker"]), "filings", {"text": text})
        await adispatch_custom_event("memory_write", {"by": "filings_analyst", "memory": "notes",
                                                      "key": f"{state['ticker']}/filings", "value": text})
        return {}

    async def brief(state: State, *, store: BaseStore):
        # the desk answers over A2A from its stored note, so what the orchestrator receives is what memory holds
        item = await store.aget(("notes", state["ticker"]), "filings")
        text = (item.value if item else {}).get("text", "")
        await adispatch_custom_event("memory_read", {"by": "filings_desk", "memory": "notes",
                                                     "key": f"{state['ticker']}/filings"})
        return {"notes": {"filings_note": text}}

    g = StateGraph(State)
    net = RetryPolicy(max_attempts=3, initial_interval=2.0)
    g.add_node("filings", analyst("filings_analyst"), retry_policy=net)
    g.add_node("solvency", analyst("solvency_analyst"), retry_policy=net)
    g.add_node("note", note)
    g.add_node("brief", brief)
    g.add_edge(START, "filings")
    g.add_edge(START, "solvency")
    g.add_edge(["filings", "solvency"], "note")
    g.add_edge("note", "brief")
    g.add_edge("brief", END)
    return g.compile(checkpointer=checkpointer, store=store)
