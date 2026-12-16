"""A2A server of the LangGraph filings desk, one endpoint per model backend: /claude-cli, /openrouter, /gemini.

The A2A context is the lab run, so the desk writes its spans and native events to runs/<run>/langgraph/. Each
request logs a task_start with the A2A message id and the trace it runs in, which the PROV-VOC join uses to place
the desk's steps inside the orchestrator's A2A turn.
"""

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path

import uvicorn
from a2a.helpers.proto_helpers import new_task_from_user_message, new_text_part
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes.agent_card_routes import create_agent_card_routes
from a2a.server.routes.jsonrpc_routes import create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types.a2a_pb2 import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from opentelemetry import trace
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from common import providers, runlog
from shared import contracts
from . import graph

logger = logging.getLogger(__name__)
HOST = os.environ.get("LAB_DESK_HOST", "labterminal-lab-desk")
PORT = int(os.environ.get("LAB_DESK_PORT", "8002"))
STATE = Path(os.environ.get("LAB_STATE", "/data/state"))
VERSIONS = ("langgraph", "langchain", "langchain-core", "opentelemetry-sdk",
            "opentelemetry-instrumentation-genai-langchain", "a2a-sdk")
DESCRIPTION = ("lab filings desk on LangGraph: a filings analyst (SEC XBRL facts, recent filings) and a solvency "
               "analyst (Altman Z'') in parallel, returning evidence with its exact lineage.")
_state = {}


def card(provider):
    url = f"http://{HOST}:{PORT}/{provider}/a2a"
    return AgentCard(name="filings_desk", description=DESCRIPTION, version="1",
                     supported_interfaces=[AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0")],
                     capabilities=AgentCapabilities(streaming=False), default_input_modes=["text/plain"],
                     default_output_modes=["application/json"],
                     skills=[AgentSkill(id="filings_desk", name="filings desk", description=DESCRIPTION,
                                        tags=["finance", "sec", "langgraph"])])


# faults a test run can ask for (POST /runs, API only), each applied to the desk's real answer
FAULTS = {"desk_wrong_asset": "researched another company and answered the request for this one",
          "desk_missing_field": "removed period_end from three facts",
          "desk_period": "moved the period end of three facts three years back",
          "desk_timeout": f"answered after {int(os.environ.get('LAB_DESK_FAULT_DELAY', '90'))} s"}
TIMEOUT_DELAY_S = int(os.environ.get("LAB_DESK_FAULT_DELAY", "90"))


class Desk(AgentExecutor):
    def __init__(self, provider):
        self.provider = provider

    async def execute(self, context, event_queue):
        if not context.current_task:
            await event_queue.enqueue_event(new_task_from_user_message(context.message))
        task = TaskUpdater(event_queue, context.task_id, context.context_id)
        await task.start_work()
        run_id = context.context_id
        events = runlog.Events(runlog.run_dir(run_id, "langgraph") / "events.jsonl")
        try:
            request = json.loads(context.get_user_input())
        except ValueError:
            request = {"ticker": context.get_user_input().strip().split()[-1]}
        if not (runlog.RUNS / run_id / "langgraph" / ".started").exists():
            (runlog.RUNS / run_id / "langgraph" / ".started").touch()
            events("run", run_id=f"desk-{run_id}", framework="langgraph", provider=self.provider,
                   requester=request.get("requester"), versions={p: version(p) for p in VERSIONS})
        span = trace.get_current_span().get_span_context()
        events("task_start", agent="filings_desk", task_id=context.task_id, context_id=run_id,
               message_id=context.message.message_id, trace_id=format(span.trace_id, "032x"))
        app = graph.build(self.provider, store=_state["store"])
        config = {"configurable": {"thread_id": run_id}, "callbacks": [graph.Native(events)],
                  "metadata": {"thread_id": run_id}, "recursion_limit": 30}
        logger.info("desk run %s ticker %s", run_id, request.get("ticker"))
        fault = request.get("fault", "")
        ticker = request["ticker"].upper()
        if fault == "desk_wrong_asset":
            # test: the desk researches another company and still answers the request it was sent
            ticker = "MSFT" if ticker != "MSFT" else "AAPL"
        if fault in FAULTS:
            logger.warning("run %s: injected fault %s (test)", run_id, fault)
            events("fault_injected", by="filings_desk", fault=fault, detail=FAULTS[fault])
        out = await app.ainvoke({"run_id": run_id, "ticker": ticker,
                                 "requester": request.get("requester", "lab"), "fault": fault,
                                 "evidence": [], "notes": {}}, config)
        evidence = out.get("evidence", [])
        facts = [e for e in evidence if e.get("kind") == "filing" and e.get("metric") != "filing"][:3]
        if fault == "desk_missing_field":
            for e in facts:
                e.pop("period_end", None)
        elif fault == "desk_period":
            for e in facts:
                e["period_end"] = f"{int(str(e['period_end'])[:4]) - 3}{str(e['period_end'])[4:]}"
        elif fault == "desk_timeout":
            await asyncio.sleep(TIMEOUT_DELAY_S)
        # the answer names the request it answers (contract lab.desk.answer/1, shared/contracts.py)
        answer = json.dumps({"schema": contracts.ANSWER,
                             "request": {k: request.get(k) for k in ("request_id", "run", "ticker")},
                             "evidence": evidence, "notes": out.get("notes", {})}, default=str)
        await task.add_artifact([new_text_part(answer)], name="desk_evidence")
        await task.complete()

    async def cancel(self, context, event_queue):
        pass


def build():
    router = runlog.Router("langgraph")
    provider = runlog.install("lab-lab-desk", router)
    from opentelemetry.instrumentation.genai.langchain import LangChainInstrumentor
    LangChainInstrumentor().instrument(tracer_provider=provider)
    mounts = []
    for name, ok in providers.available().items():
        if not ok:
            continue
        handler = DefaultRequestHandler(agent_executor=Desk(name), task_store=InMemoryTaskStore(), agent_card=card(name))
        mounts.append(Mount(f"/{name}", routes=create_agent_card_routes(card(name)) + create_jsonrpc_routes(handler, "/a2a")))
        logger.info("filings desk ready on /%s", name)

    @asynccontextmanager
    async def lifespan(_):
        from langgraph.store.sqlite.aio import AsyncSqliteStore
        STATE.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteStore.from_conn_string(str(STATE / "desk-store.db")) as store:
            await store.setup()
            _state["store"] = store
            yield

    async def health(_):
        return JSONResponse({"status": "ok", "providers": providers.available()})

    return Starlette(routes=[Route("/healthz", health)] + mounts, lifespan=lifespan)


def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)-8s %(name)s %(message)s")
    uvicorn.run(build(), host="0.0.0.0", port=PORT, log_level="info")


if __name__ == "__main__":
    main()
