import json
import re
from collections import defaultdict
from pathlib import Path

import infer_links as links

TRADINGAGENTS = {"reports": ("market_report", "fundamentals_report", "news_report"),
                 "outputs": ("investment_plan", "trader_investment_plan", "final_trade_decision")}
ADK = {"reports": ("market_data_analysis_output",),
       "outputs": ("proposed_trading_strategies_output", "execution_plan_output", "final_risk_assessment_output")}


def tradingagents(run_dir):
    run_dir = Path(run_dir)
    events = [json.loads(line) for line in open(run_dir / "langgraph" / "events.jsonl")]
    state = json.loads((run_dir / "state.json").read_text())
    wrote, results = links.writers(events), links.tool_results(events)
    origins = {agent: [text for _, text in rows] for agent, rows in results.items()}
    return {"subject": state.get("company_of_interest"),
            "reports": {k: {"agent": wrote.get(k), "text": state.get(k) or ""} for k in TRADINGAGENTS["reports"]},
            "outputs": {k: state.get(k) or "" for k in TRADINGAGENTS["outputs"]}, "origins": origins,
            "failed": sum(e["kind"] == "tool_error" for e in events)}


def adk(run_dir):
    run_dir = Path(run_dir)
    events = [json.loads(line) for line in open(run_dir / "adk" / "events.jsonl")]
    state = json.loads((run_dir / "state.json").read_text())
    origins, agent_of = defaultdict(list), {}
    for e in events:
        if e["kind"] == "tool_start":
            agent_of[e["call_id"]] = e["agent"]
        if e["kind"] == "tool_end" and e["tool"] == "google_search":
            for f in (e.get("result") or {}).get("findings") or []:
                origins[agent_of.get(e["call_id"])].append(f"{f.get('statement')} ({f.get('url')})")
    return {"subject": run_dir.name.rsplit("-", 1)[-1].upper(),
            "reports": {k: {"agent": "data_analyst_agent", "text": state.get(k) or ""} for k in ADK["reports"]},
            "outputs": {k: state.get(k) or "" for k in ADK["outputs"]}, "origins": dict(origins),
            "failed": sum(e["kind"] == "tool_error" for e in events)}


TAG = re.compile(r"\s*\[(?:tool|report|computed)\]")


def clean(text):
    return TAG.sub("", text or "")


def load(system, run_dir):
    run = {"tradingagents": tradingagents, "adk": adk}[system](run_dir)
    run["declared"] = (Path(run_dir) / "declared").exists()
    run["raw"] = dict(run["outputs"])
    run["outputs"] = {k: clean(v) for k, v in run["outputs"].items()}
    run["reports"] = {k: {**r, "text": clean(r["text"])} for k, r in run["reports"].items()}
    return run


LOAD = {"tradingagents": lambda d: load("tradingagents", d), "adk": lambda d: load("adk", d)}
PREFIX = {"tradingagents": "ta-20261208T", "adk": "adk-20261208T"}
