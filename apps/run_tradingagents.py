import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["LAB_BRIDGE_TOKEN"] = (HERE / "bridge2" / "token").read_text().strip()
os.environ["LAB_BRIDGE_URL"] = "http://127.0.0.1:4126"
os.environ["provvoc_RUNS"] = str(HERE / "runs")
sys.path.insert(0, str(HERE / "labkit"))

from common import runlog
from chat_model import CURRENT, ChatClaudeCLI
from recorder import Native
from langchain_core.callbacks import BaseCallbackHandler
import tradingagents.graph.trading_graph as tg
from tradingagents.default_config import DEFAULT_CONFIG

ticker, date = sys.argv[1], sys.argv[2]
analysts = sys.argv[3].split(",") if len(sys.argv) > 3 else ["market", "fundamentals", "news"]
run_id = "ta-" + time.strftime("%Y%m%dT%H%M%S") + "-" + ticker.lower()
events = runlog.Events(runlog.run_dir(run_id, "langgraph") / "events.jsonl")
MODEL = {"deep": os.environ.get("TA_DEEP", "sonnet"), "quick": os.environ.get("TA_QUICK", "sonnet")}


class Outputs(BaseCallbackHandler):
    def __init__(self, events):
        self.events = events

    def on_llm_end(self, response, *, run_id, **kw):
        message = response.generations[0][0].message
        self.events("model_output", run_id=run_id, text=message.content if isinstance(message.content, str) else json.dumps(message.content),
                    tool_calls=[{"id": c["id"], "name": c["name"], "args": c["args"]} for c in message.tool_calls or []],
                    cost_usd=(message.response_metadata or {}).get("cost_usd"))


class Tier:
    def __init__(self, tier):
        self.tier = tier

    def get_llm(self):
        return ChatClaudeCLI(model_name=MODEL[self.tier])


tg.create_tier_client = lambda config, tier, **extra: Tier(tier)
config = dict(DEFAULT_CONFIG)
config.update(results_dir=str(HERE / "runs" / run_id / "results"), data_cache_dir=str(HERE / "cache"),
              max_debate_rounds=1, max_risk_discuss_rounds=1, checkpoint_enabled=False)
CURRENT.set((run_id, "pverify", "tradingagents"))
from importlib.metadata import version
VERSIONS = ("langgraph", "langchain", "langchain-core", "opentelemetry-sdk", "opentelemetry-instrumentation-genai-langchain",
            "tradingagents")
events("run", run_id=run_id, framework="langgraph", provider="claude-cli", requester="pverify",
       versions={p: version(p) for p in VERSIONS}, system="TradingAgents v0.7.1", ticker=ticker, date=date,
       analysts=analysts, models=MODEL)
router = runlog.Router("langgraph")
provider = runlog.install("tradingagents", router)
from opentelemetry import trace
from opentelemetry.instrumentation.genai.langchain import LangChainInstrumentor
LangChainInstrumentor().instrument(tracer_provider=provider)
graph = tg.TradingAgentsGraph(selected_analysts=tuple(analysts), config=config)
args = graph.propagator.get_graph_args
graph.propagator.get_graph_args = lambda callbacks=None: args(callbacks=[Native(events), Outputs(events)])
start = time.time()
with trace.get_tracer("pverify").start_as_current_span("run") as span:
    router.register(format(span.get_span_context().trace_id, "032x"), run_id)
    state, signal = graph.propagate(ticker, date, asset_type="crypto" if ticker.endswith("-USD") else "stock")
keep = {k: v for k, v in state.items() if k != "messages"}
(HERE / "runs" / run_id / "state.json").write_text(json.dumps(keep, default=str, indent=1))
events("run_end", signal=signal, seconds=round(time.time() - start))
print(run_id, signal, round(time.time() - start), "s")
