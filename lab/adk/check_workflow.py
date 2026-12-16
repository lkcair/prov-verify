"""Run the ADK report workflow once without the API, approving at the gate. Usage: python -m adk.check_workflow TICKER"""

import asyncio
import json
import sys
import time
import uuid

from google.adk.memory import InMemoryMemoryService
from google.adk.plugins.reflect_retry_tool_plugin import ReflectAndRetryToolPlugin
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from common import runlog
from . import plugin, workflow


async def main(ticker):
    runlog.install("lab-lab-adk-check", runlog.Router("adk"))
    run_id = f"lab-check-{uuid.uuid4().hex[:6]}"
    runlog.run_dir(run_id, "adk")
    (runlog.RUNS / run_id / "meta.json").write_text(json.dumps({"run_id": run_id, "requester": "check@lab"}))
    wf, agents = workflow.build("claude-cli")
    sessions = InMemorySessionService()
    runner = Runner(app_name="lab_lab", node=wf, session_service=sessions, memory_service=InMemoryMemoryService(),
                    plugins=[plugin.Native("claude-cli", agents), ReflectAndRetryToolPlugin(max_retries=2)])
    await sessions.create_session(app_name="lab_lab", user_id="check@lab", session_id=run_id)
    t0 = time.time()
    request = {"run_id": run_id, "ticker": ticker, "provider": "claude-cli", "requester": "check@lab"}
    ask = None
    async for e in runner.run_async(user_id="check@lab", session_id=run_id,
                                    new_message=types.Content(role="user", parts=[types.Part(text=json.dumps(request))])):
        path = e.node_info.path if getattr(e, "node_info", None) else ""
        delta = list((e.actions.state_delta or {}).keys()) if e.actions else []
        if delta or (e.actions and e.actions.route):
            print(f"{time.time() - t0:6.1f}s {path} state={delta} route={e.actions.route}")
        for p in (e.content.parts if e.content else []) or []:
            if p.function_call and p.function_call.name == "adk_request_input":
                ask = p.function_call
    print("interrupt", ask.id if ask else None)
    if ask:
        async for e in runner.run_async(user_id="check@lab", session_id=run_id, new_message=types.Content(
                role="user", parts=[types.Part(function_response=types.FunctionResponse(
                    id=ask.id, name="adk_request_input", response={"decision": "approve", "by": "check@lab"}))])):
            delta = list((e.actions.state_delta or {}).keys()) if e.actions else []
            if delta:
                print(f"{time.time() - t0:6.1f}s after approval state={delta}")
    s = (await sessions.get_session(app_name="lab_lab", user_id="check@lab", session_id=run_id)).state
    print("selected", s.get("selected"), "| evidence", len(s.get("evidence", [])), "| drafts", s.get("drafts"),
          "| published", s.get("published"))
    rep = s.get("report") or {}
    print("report:", rep.get("headline"), rep.get("verified"), "/", rep.get("total"), "sources", len(rep.get("sources", [])))
    print("run dir", runlog.RUNS / run_id, f"{time.time() - t0:.0f}s")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "AAPL"))
