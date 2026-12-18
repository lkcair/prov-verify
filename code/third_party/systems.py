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


def trail(run_dir):
    """A TRAIL trace in the shape of the runs above: the managed agent that calls the search tools is the analyst, its
    final answers are its reports, its tool results are their origins, and the manager's model outputs after the first
    report are the outputs of the later agent."""
    import trail as T
    stem = Path(run_dir).name
    base = T.ROOT / "data" / "third" / "trail" / "benchmarking" / "data"
    path = next(base / name / f"{stem}.json" for name, _ in T.SETS if (base / name / f"{stem}.json").exists())
    spans = []
    for r in T.load(path)["spans"]:
        T.walk(r, spans)
    by = {s["span_id"]: s for s in spans}
    kind = lambda s: (s.get("span_attributes") or {}).get("openinference.span.kind")

    def owner(s):
        while s:
            if kind(s) == "AGENT":
                return s
            s = by.get(s.get("parent_span_id"))

    manager = next((s for s in spans if kind(s) == "AGENT" and s["span_name"].startswith("CodeAgent")), None)
    attrs = (manager or {}).get("span_attributes") or {}
    analyst = attrs.get("smolagents.managed_agents.0.name") or "search_agent"
    subs = sorted((s for s in spans if kind(s) == "AGENT" and s is not manager), key=T.ended)
    reports = {f"report_{n}": {"agent": analyst, "text": str((s.get("span_attributes") or {}).get("output.value") or "")}
               for n, s in enumerate(subs, start=1)}
    origins = defaultdict(list)
    for s in spans:
        if kind(s) == "TOOL" and T.text_of(s):
            o = owner(s)
            origins[analyst if o is not None and o is not manager else "manager"].append(T.text_of(s))
    first = T.ended(subs[0]) if subs else None
    later = sorted((s for s in spans if kind(s) == "LLM" and owner(s) is manager and first and T.started(s) >= first),
                   key=T.started)
    task = str(attrs.get("input.value") or "")
    question = task.split("Here is the task:", 1)[-1].split('", "stream"', 1)[0].replace("\\n", " ").strip()[:300]
    return {"subject": f"the task: {question}", "reports": reports,
            "outputs": {f"step_{n}": T.text_of(s) for n, s in enumerate(later, start=1)}, "origins": dict(origins),
            "failed": sum(s.get("status_code") == "Error" for s in spans)}


TAG = re.compile(r"\s*\[(?:tool|report|computed)\]")


def clean(text):
    return TAG.sub("", text or "")


def load(system, run_dir):
    run = {"tradingagents": tradingagents, "adk": adk, "trail-injected": trail}[system](run_dir)
    run["declared"] = (Path(run_dir) / "declared").exists()
    run["raw"] = dict(run["outputs"])
    run["outputs"] = {k: clean(v) for k, v in run["outputs"].items()}
    run["reports"] = {k: {**r, "text": clean(r["text"])} for k, r in run["reports"].items()}
    return run


LOAD = {"tradingagents": lambda d: load("tradingagents", d), "adk": lambda d: load("adk", d),
        "trail-injected": lambda d: load("trail-injected", d)}
PREFIX = {"tradingagents": "ta-20261208T", "adk": "adk-20261208T", "trail-injected": ""}
# where the runs of each system live; the TRAIL traces are the folders of their PROV records
HOME = Path(__file__).resolve().parent.parent.parent / "data"
RUNS = {"tradingagents": HOME / "third" / "runs", "adk": HOME / "third" / "runs", "trail-injected": HOME / "third-trail-runs"}
MARKER = {"tradingagents": "state.json", "adk": "state.json", "trail-injected": "record.ttl"}
