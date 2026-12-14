import asyncio
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["LAB_BRIDGE_TOKEN"] = (HERE / "bridge2" / "token").read_text().strip()
os.environ["LAB_BRIDGE_URL"] = "http://127.0.0.1:4126"
os.environ["provvoc_RUNS"] = str(HERE / "runs")
os.environ["MODEL_NAME"] = "sonnet"
sys.path.insert(0, str(HERE / "labkit"))
sys.path.insert(0, str(HERE / "adk-samples" / "contrib" / "python" / "financial-advisor"))

from google.adk.runners import InMemoryRunner
from google.genai import types

from common import runlog
from adkkit import plugin, search_tools
from adkkit.models import ClaudeCLI
from app.agent import financial_coordinator
from app.sub_agents.data_analyst import data_analyst_agent

ticker = sys.argv[1]
run_id = "adk-" + time.strftime("%Y%m%dT%H%M%S") + "-" + ticker.lower()
agents = plugin.all_agents([financial_coordinator])
for agent in agents:
    agent.model = ClaudeCLI(model="sonnet", run_of=plugin.CURRENT.get, on_reply=plugin.on_reply)
data_analyst_agent.tools = [search_tools.google_search]
TURNS = ["Hello.", f"The ticker is {ticker}.", "My risk attitude is moderate and my investment period is medium-term.",
         "Use your default assumptions and continue with the next step."]
KEYS = ("market_data_analysis_output", "proposed_trading_strategies_output", "execution_plan_output",
        "final_risk_assessment_output")


async def main():
    runlog.install("adk-financial-advisor", runlog.Router("adk", session_to_run=lambda session: run_id))
    runner = InMemoryRunner(agent=financial_coordinator, app_name="financial_advisor",
                            plugins=[plugin.Native("claude-cli", agents)])
    await runner.session_service.create_session(app_name="financial_advisor", user_id="pverify", session_id=run_id,
                                                state={"lab_run": run_id})
    start, said = time.time(), []
    for turn in range(10):
        text = TURNS[min(turn, len(TURNS) - 1)]
        async for event in runner.run_async(user_id="pverify", session_id=run_id,
                                            new_message=types.Content(role="user", parts=[types.Part(text=text)])):
            if event.is_final_response() and event.content and event.content.parts:
                said.append("".join(p.text or "" for p in event.content.parts))
        session = await runner.session_service.get_session(app_name="financial_advisor", user_id="pverify",
                                                           session_id=run_id)
        done = [k for k in session.state if k.endswith("_output")]
        print("turn", turn, "outputs", sorted(done), flush=True)
        if len(done) >= 5:
            break
    out = HERE / "runs" / run_id
    (out / "state.json").write_text(json.dumps(dict(session.state), default=str, indent=1))
    (out / "replies.json").write_text(json.dumps(said, indent=1))
    print(run_id, round(time.time() - start), "s")


asyncio.run(main())
