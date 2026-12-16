"""The lab report as a Google ADK 2.x Workflow, the orchestrator of every framework the lab uses.

intake (code finds every instrument the symbol can name) -> instrument (LlmAgent resolver chooses among them; code
checks the choice) -> research (the research director, an LlmAgent, decides whom to ask and when the evidence is
enough: the market analyst and the research team on ADK as agent tools, the filings desk on LangGraph over A2A as a
tool; it asks in parallel and follows up) -> handoff (sources about another entity are set aside) -> writer (LlmAgent)
-> verify (number check in code, then the verifier LlmAgent, which also names cited sources about another entity;
routes to revise, back to the director with the points it could not settle, or approve) -> approval (asks a person)
-> publish (a redo goes back to the instrument resolver with the person's note).

The workflow keeps every step that must happen (the checks, the verifier, the person's approval, the caps); the
director decides the open part, the research, and code enforces its limits in its tool callbacks.

Every fact a later reader needs is written as a session-state change on the event of the node that produced it, which
is how ADK records state; the PROV-VOC converter reads them from the event stream.
"""

import asyncio
import json
import logging
import os
import re
from pathlib import Path

from google.adk.agents import LlmAgent
from google.adk.tools.agent_tool import AgentTool
from google.adk.events import Event
from google.adk.events.request_input import RequestInput
from google.adk.workflow import START, Workflow, node
import httpx
from google.genai import types
from pydantic import BaseModel, Field

from common import a2a_client, runlog
from shared import contracts
from provdist.state import expand, graph_names
from shared import data
from shared.report import (ANALYSTS, PREFIX, SECTIONS, VERIFIER_GRAPH, VERIFIER_SYSTEM, WRITER_SYSTEM, figure_check,
                           final_report, parse_findings, table, verify_text)
from . import models, plugin, search_tools
from .research import research_team

logger = logging.getLogger(__name__)
DESK_URL = os.environ.get("LAB_DESK_URL", "http://labterminal-lab-desk:8002")
PROV_URL = os.environ.get("LAB_PROV_URL", "http://labterminal-lab-prov:8003")
STATE = Path(os.environ.get("LAB_STATE", "/data/state"))
MAX_DRAFTS = 3
MAX_RESEARCH = 3        # research team calls the director may make in a run, gap rounds included
MAX_DIRECTOR_CALLS = 6  # tool calls of one research pass; then the director must answer
MAX_REDOS = 3
MAX_GRAPH_READS = int(os.environ.get("LAB_MAX_GRAPH_READS", "60"))   # nodes one verification may read


class Instrument(BaseModel):
    symbol: str = Field(description="the symbol of the chosen candidate, exactly as listed")
    name: str
    asset_class: str = Field(description="equity, etf, fund, cryptocurrency, index, future, currency, bond, or other")
    sec_filer: bool = Field(description="true only if the SEC registrant listed is this same entity")
    reason: str = Field(description="why this instrument, and what else the symbol could mean")
    alternatives: list[str] = Field(default_factory=list, description="symbols of the other plausible candidates")
    search_for: str = Field("", description="when no candidate is what the person means, one symbol (for example "
                                            "ETD) or one name to look up; empty otherwise")


class Figure(BaseModel):
    text: str = Field(description="the number exactly as the sentence writes it, such as $109.42B, 16.4%, or 39.4x")
    evidence: str = Field("", description="the one evidence id the number is copied from; empty when you computed it")
    inputs: list[str] = Field(default_factory=list, description="for a number you computed: the evidence ids of its inputs")


class Claim(BaseModel):
    id: str
    section: str = Field(description="one of: " + ", ".join(SECTIONS))
    text: str
    evidence: list[str]
    type: str = Field(description="fact, derived, assessment, or outlook")
    figures: list[Figure] = Field(default_factory=list, description="every number of the sentence and its source")


class Draft(BaseModel):
    headline: str = Field(description="the report title, one sentence of at most 16 words")
    claims: list[Claim]


class Verdict(BaseModel):
    claim_id: str
    verdict: str = Field(description="supported, partially_supported, unsupported, or contradicted")
    confidence: float
    reason: str
    needs_research: bool = False
    research_query: str = ""
    off_subject_evidence: list[str] = Field(default_factory=list,
                                            description="ids of cited evidence about another entity than the report's")
    grounding: str = Field("", description="stated, computed, inferred, or speculative")
    relied_on: list[str] = Field(default_factory=list,
                                 description="ids of the provenance graph nodes the verdict rests on, as the tools gave them")


class Verdicts(BaseModel):
    verdicts: list[Verdict]


async def _graph(path, node):
    """One read of the run's provenance graph as silver holds it now; the ids it returns are what a verdict may rest on."""
    run_id = plugin.CURRENT.get()[0]
    reads = _reads.setdefault(run_id, {"n": 0, "seen": set()})
    reads["n"] += 1
    if reads["n"] > MAX_GRAPH_READS:
        return {"note": f"The graph read budget of this verification ({MAX_GRAPH_READS} reads) is used up; "
                        "give your verdicts now."}
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(f"{PROV_URL}/runs/{run_id}/{path}", params={"iri": node})
            r.raise_for_status()
            out = r.json()
    except Exception as exc:
        logger.error("graph read %s %s of %s failed: %s %s", path, node, run_id, type(exc).__name__, exc, exc_info=True)
        return {"error": f"the provenance graph is unavailable ({type(exc).__name__})"}
    if out.get("found") is not False:
        reads["seen"].add(out.get("node") or node)
    for edge in out.get("out", []) + out.get("in", []):
        reads["seen"].update(x for x in edge if ":" in x)
    reads["seen"].update(d["from"] for d in out.get("derived_from", []) if d.get("from"))
    reads["seen"].update(a["node"] for a in out.get("ancestors", []))
    return out


async def graph_node(nodes: list[str]) -> dict:
    """Nodes of this run's PROV-VOC provenance graph, up to 12 per call: each one's types, label, value, what it was
    derived from and how that is known (declared by an agent, or inferred from what was observed), and its other
    outgoing and incoming edges. Ids are compact, such as run:entity/claim-d1-C3 or run:entity/evidence-F3."""
    asked = list(dict.fromkeys(nodes))[:12]
    found = await asyncio.gather(*(_graph("node", n) for n in asked))
    return {"nodes": found}


async def graph_ancestors(node: str) -> dict:
    """Everything a node of this run's provenance graph depends on, through any chain of derivation, use,
    generation, or communication, each with its label."""
    return await _graph("node/ancestors", node)


async def graph_ready(run_id, node, wait_s=30.0):
    """Wait until silver holds node (the draft the verifier reads); False when it does not within wait_s."""
    deadline = asyncio.get_running_loop().time() + wait_s
    async with httpx.AsyncClient(timeout=10) as c:
        while True:
            try:
                r = await c.get(f"{PROV_URL}/runs/{run_id}/node", params={"iri": node})
                if r.status_code == 200 and r.json().get("found"):
                    return True
            except Exception as exc:
                logger.warning("graph of %s not reachable yet: %s", run_id, exc)
            if asyncio.get_running_loop().time() > deadline:
                return False
            await asyncio.sleep(1)


def get_market_data(ticker: str) -> dict:
    """Daily market data for a ticker: last close, one-year change, 52-week range, 30-day volatility, market cap,
    and P/E, each with its exact origin."""
    s = _subjects.get(plugin.CURRENT.get()[0])
    # the run's resolved instrument decides what is fetched, whatever symbol the model passed
    out = data.market(s["symbol"], s.get("sec_ticker"), s["name"]) if s and s.get("symbol") else data.market(ticker)
    plugin_collect("market_analyst", out)
    return out


_collected = {}
_runs = {}          # run id -> the run request, for the tools the director calls
_desk = {}          # run id -> (evidence, notes, A2A task id) of the filings desk's answer
_subjects = {}      # run id -> the instrument the run is about
_reads = {}
_budget = {}        # run id -> how often the director asked each agent tool, and its calls in the current pass
_market_text = {}   # run id -> the market analyst's answer, given again when the director asks twice         # run id -> graph reads of the verification in progress and the node ids they returned
RESOLVER_SYSTEM = ("You identify the financial instrument a report request is about. You get the symbol the person "
    "typed, every instrument code found for it (exact quotes, search results, the crypto pair), the SEC "
    "registrant with that ticker if any, and possibly a note from the person. Choose exactly one of the "
    "listed candidates, copying its symbol. Follow the person's note when there is one (for example "
    "'the cryptocurrency' means the -USD crypto pair). Without a note, prefer the exact listed security "
    "for the symbol, and otherwise what a person typing it most plausibly means: a token, derivative, or "
    "leveraged product that only mirrors another asset (a name with '(Derivatives)', 2X, Bull, Bear) is "
    "never preferred over the asset itself (SP500 means the index ^GSPC). If no candidate is what the person means, set search_for to the symbol or name to "
    "look up and choose the closest candidate for now; code will look it up and ask you again. "
    "Set sec_filer only when the SEC registrant is this same entity. Give the reason, "
    "naming what else the symbol could mean, and list those symbols as alternatives.")


def instrument_prompt(ticker, found, earlier=None, note=None):
    return (f"Symbol typed: {ticker}.\nCandidates: {json.dumps(found.get('instruments') or [])}\n"
            f"SEC registrant with this ticker: {json.dumps(found.get('sec'))}\n"
            + (f"Earlier choice: {json.dumps(earlier)}\n" if earlier else "")
            + (f"Note from the person reviewing the report: {note}\n" if note else ""))


def widen(found, query):
    """Code looks up what the resolver asked for: a symbol-like first word as a symbol, and the whole text as a search."""
    have = {c["symbol"] for c in found["instruments"]}
    first = query.split()[0].upper() if query.split() else ""
    if re.fullmatch(r"[A-Z0-9^][A-Z0-9.\-=^]{0,14}", first):
        for c in data.candidates(first)["instruments"]:
            if c["symbol"] not in have:
                have.add(c["symbol"])
                c["same_entity_as_sec"] = False
                c["found_by"] = f"{c['found_by']} for {first!r}, asked by the resolver"
                found["instruments"].append(c)
    return data.search_candidates(query, found)


def settle_instrument(out, found, ticker):
    """The resolver's choice, checked by code: the symbol must be a candidate code found, and the SEC registrant's
    filings apply only when it is the same entity as the chosen instrument. Returns (subject, what code corrected)."""
    cands, sec, checks = found.get("instruments") or [], found.get("sec"), []
    out = out or {}
    pick = next((c for c in cands if c["symbol"] == out.get("symbol")), None)
    if cands and pick is None:
        pick = cands[0]
        checks.append(f"the resolver chose {out.get('symbol')!r}, which code did not find; used {pick['symbol']}")
    if pick and pick["symbol"] != ticker.upper():
        # another symbol than the one typed: its own SEC registrant, if it has one
        try:
            c, title = data.cik(pick["symbol"])
            sec = {"cik": c, "name": title, "url": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={c}"}
        except ValueError:
            sec = None
        ticker = pick["symbol"]
    sec_ok = bool(sec) and (pick is None or (pick["symbol"] == ticker.upper() and data.same_entity(pick["name"], sec["name"])))
    if out.get("sec_filer") and not sec_ok:
        checks.append(f"the SEC registrant {sec['name'] if sec else 'none'} is not {pick['name'] if pick else 'it'}; "
                      "its filings are not used")
    subject = {"symbol": pick["symbol"] if pick else "", "name": pick["name"] if pick else (sec or {}).get("name", ticker),
               "asset_class": (pick or {}).get("asset_class") or out.get("asset_class") or ("equity" if sec else "other"),
               "exchange": (pick or {}).get("exchange"), "currency": (pick or {}).get("currency"),
               "sec_ticker": ticker.upper() if sec_ok else None, "sec_name": sec["name"] if sec_ok else None,
               "sec_url": sec["url"] if sec_ok else None,
               "alternatives": [c for c in out.get("alternatives") or [] if any(x["symbol"] == c for x in cands)][:5]}
    return subject, checks


def plugin_collect(analyst, payload):
    run_id = plugin.CURRENT.get()[0]
    _collected.setdefault((run_id, analyst), []).append(payload)


def evidence_of(run_id, analyst, prefix):
    items, n = [], 0
    for payload in _collected.pop((run_id, analyst), []):
        found = []
        for e in payload.get("evidence") or payload.get("filings") or []:
            n += 1
            found.append({**e, "id": f"{prefix}{n}", "by": analyst, "tool": "get_market_data"})
        ids = {e.get("key"): e["id"] for e in found if e.get("key")}
        for e in found:
            if e.get("derived_from"):
                e["inputs"] = [ids[k] for k in e["derived_from"] if k in ids]
        items += found
    return items


def desk_outputs(run_id):
    """The items that the desk's tool calls returned in this run, by key, read from the desk's recorded events."""
    out = {}
    path = runlog.run_dir(run_id, "langgraph") / "events.jsonl"
    try:
        lines = path.read_text().splitlines()
    except OSError as exc:
        logger.warning("run %s: no desk events to check the hand-off against (%s)", run_id, exc)
        return out
    for line in lines:
        try:
            ev = json.loads(line)
            if ev.get("kind") != "tool_end":
                continue
            o = ev.get("output")
            o = json.loads(o) if isinstance(o, str) else o
        except ValueError:
            continue
        for item in contracts.tool_items(o):
            out.setdefault(item["key"], []).append(item)
    logger.info("run %s: %d keys in the desk's tool outputs for the hand-off check", run_id, len(out))
    return out


# the desk's answers per run: checks recorded with the research step's state, request ids already answered
_contract, _answered = {}, {}
DESK_FAULT_TIMEOUT_S = 30


async def ask_filings_desk(focus: str = "") -> dict:
    """The filings desk, a LangGraph team reached over A2A: revenue, earnings, margins, cash flow, the balance sheet,
    recent SEC filings, and the Altman Z'' solvency score, from the company's SEC XBRL filings. Works only for an SEC
    registrant, once per run."""
    run_id = plugin.CURRENT.get()[0]
    run, subject = _runs.get(run_id) or {}, _subjects.get(run_id) or {}
    if not subject.get("sec_ticker"):
        return {"not_applicable": "the instrument has no SEC registrant, so the filings desk has nothing to read"}
    if run_id in _desk:
        return {"already_answered": True, "evidence": len(_desk[run_id][0])}
    fault = run.get("fault") or ""
    req = contracts.request(run_id, subject["sec_ticker"], run.get("requester"), fault, focus)
    timeout = DESK_FAULT_TIMEOUT_S if fault == "desk_timeout" else 900
    record = {"by": "application", "request_id": req["request_id"], "ticker": req["ticker"], "checks": [],
              "set_aside": []}
    _contract.setdefault(run_id, []).append(record)
    try:
        out = await a2a_client.send(f"{DESK_URL}/{run['provider']}", "filings_desk", run_id, json.dumps(req),
                                    plugin.events_for(run_id), timeout=timeout)
    except Exception as exc:
        # no answer is not a wrong answer: the check says only that none arrived in time
        record["checks"].append({"name": "answer", "outcome": "fail", "items": [],
                                 "reason": f"no answer to request {req['request_id']} within {timeout} s "
                                           f"({type(exc).__name__})"})
        _desk[run_id] = ([], {}, None)
        return {"error": f"the filings desk did not answer within {timeout} s; report the gap"}
    answered = _answered.setdefault(run_id, set())
    outputs = desk_outputs(run_id)
    kept, checks, summary = contracts.check_answer(req, out.get("answer"), subject, answered, outputs)
    if fault == "desk_duplicate":
        # test: the same answer delivered a second time
        _, again, _ = contracts.check_answer(req, out.get("answer"), subject, answered)
        checks += [c for c in again if c["name"] == "duplicate"]
    try:
        payload = json.loads(out["answer"]) if out.get("answer") else {}
    except ValueError:
        payload = {}
    aside = set(summary.get("set_aside") or [])
    record.update(checks=checks, items=summary.get("items", 0), task=out.get("task_id"),
                  set_aside=[{"id": e.get("id"), "statement": e.get("statement")}
                             for e in payload.get("evidence") or [] if e.get("id") in aside])
    _desk[run_id] = (kept, payload.get("notes", {}) if isinstance(payload, dict) else {}, out.get("task_id"))
    failed = [f"{c['name']}: {c['reason']}" for c in checks if c["outcome"] == "fail"]
    return {"evidence": len(kept), "statements": [e.get("statement") for e in kept[:12]],
            **({"set_aside": failed} if failed else {})}


DIRECTOR_SYSTEM = ("You direct the research for a financial report. Your colleagues: " + "; ".join(
    f"{k} ({v})" for k, v in ANALYSTS.items()) + ". Ask the ones the report needs, all at once in one reply so they "
    "work in parallel: the market analyst for prices and valuation, the research team for the latest results, "
    "drivers, risks, and events, and the filings desk for the SEC filings and the solvency score of an SEC "
    "registrant. Read what they return; when something a full report needs is still missing, ask a colleague again "
    "with a precise question. When the verifier sends back points it could not settle, ask the colleague who can "
    "settle each one. Some data does not exist for some instruments (a cryptocurrency has no SEC filings or "
    "earnings); when a colleague cannot find something, ask once more at most, then report the gap. Finish with JSON only: {\"asked\": [names], \"left_out\": {name: reason}, \"enough\": why "
    "the evidence now covers the report}.")


def build(provider):
    def m(role):
        return models.model(provider, role, run_of=plugin.CURRENT.get, on_reply=plugin.on_reply)

    config = types.GenerateContentConfig(temperature=0.2, max_output_tokens=8000)
    resolver = LlmAgent(
        name="instrument_resolver", model=m("coordinator"), output_schema=Instrument, generate_content_config=config,
        instruction=RESOLVER_SYSTEM)
    market_analyst = LlmAgent(
        name="market_analyst", model=m("analyst"), tools=[get_market_data], generate_content_config=config,
        instruction="You are a market analyst. Call get_market_data for the ticker, then give three sentences on the "
                    "price trend, volatility, and valuation (market cap and P/E). Use only numbers the tool returned.")
    writer = LlmAgent(name="writer", model=m("writer"), output_schema=Draft, generate_content_config=config,
                      instruction=WRITER_SYSTEM)
    verifier = LlmAgent(name="verifier", model=m("verifier"), output_schema=Verdicts, generate_content_config=config,
                        tools=[graph_node, graph_ancestors], instruction=VERIFIER_SYSTEM + VERIFIER_GRAPH)
    research_lead = research_team(provider, m)

    def limits(tool, args, tool_context):
        # code keeps the director within the run's budget: one market read, MAX_RESEARCH research rounds in a run
        run_id = plugin.CURRENT.get()[0]
        used = _budget.setdefault(run_id, {})
        name = tool.name
        used["pass"] = used.get("pass", 0) + 1
        if used["pass"] > MAX_DIRECTOR_CALLS:
            return {"result": "The research budget of this pass is used up. Answer now with your JSON, naming in "
                              "'enough' what the evidence covers and what no colleague could find."}
        if name == "market_analyst" and used.get(name):
            return {"result": "The market analyst already answered in this run and its data does not change within "
                              "a run. Its answer: " + (_market_text.get(run_id) or "see your earlier tool result")}
        # the first pass may use all but one research round; the last is kept for the points the verifier sends back
        cap = MAX_RESEARCH if used.get("gaps") else MAX_RESEARCH - 1
        if name == "research_lead" and used.get(name, 0) >= cap:
            return {"result": "The research budget of this pass is used up. Answer now, naming what is still missing."}
        used[name] = used.get(name, 0) + 1
        return None

    def collect(tool, args, tool_context, tool_response):
        # what an agent tool answered becomes evidence: the research team's findings, parsed with their sources
        if tool.name == "market_analyst":
            text = tool_response.get("result") if isinstance(tool_response, dict) else tool_response
            _market_text[plugin.CURRENT.get()[0]] = str(text)[:2000]
        if tool.name == "research_lead":
            run_id = plugin.CURRENT.get()[0]
            text = tool_response.get("result") if isinstance(tool_response, dict) else str(tool_response)
            _collected.setdefault((run_id, "research_team_text"), []).append(text if isinstance(text, str)
                                                                            else json.dumps(text, default=str))
        return None

    director = LlmAgent(
        name="research_director", model=m("coordinator"), generate_content_config=config,
        tools=[AgentTool(market_analyst), AgentTool(research_lead), ask_filings_desk],
        before_tool_callback=limits, after_tool_callback=collect, instruction=DIRECTOR_SYSTEM)

    @node(rerun_on_resume=True)
    async def intake(ctx, node_input):
        text = node_input if isinstance(node_input, str) else getattr(node_input, "parts", [None])[0].text \
            if hasattr(node_input, "parts") else json.dumps(node_input)
        request = json.loads(text)
        found = await asyncio.to_thread(data.candidates, request["ticker"])
        return Event(output=request, state={"run": request, "evidence": [], "notes": {}, "drafts": 0,
                                            "research_rounds": 0, "candidates": found, "lab_run": ctx.session.id})

    @node(rerun_on_resume=True)
    async def instrument(ctx, node_input):
        """Which instrument the run is about: the resolver chooses among what code found, code checks the choice."""
        run, found = ctx.state["run"], ctx.state.get("candidates")
        if not found:
            # a run started before candidates were collected at intake
            found = await asyncio.to_thread(data.candidates, run["ticker"])
        note = ctx.state.get("redo_note") if ctx.state.get("redo_pending") else None
        if note:
            # the note may name an instrument the symbol alone did not find
            found = await asyncio.to_thread(data.search_candidates, note, json.loads(json.dumps(found)))
        cands = found.get("instruments") or []
        out = None
        if cands:
            out = await ctx.run_node(resolver, instrument_prompt(run["ticker"], found, ctx.state.get("subject"), note))
            out = out if isinstance(out, dict) else json.loads(str(out))
            if out.get("search_for"):
                # the resolver named something code did not find: look it up, then ask once more over what exists
                found = await asyncio.to_thread(widen, json.loads(json.dumps(found)), out["search_for"])
                cands = found.get("instruments") or []
                out = await ctx.run_node(resolver, instrument_prompt(run["ticker"], found, ctx.state.get("subject"), note))
                out = out if isinstance(out, dict) else json.loads(str(out))
        subject, checks = settle_instrument(out, found, run["ticker"])
        _subjects[ctx.session.id] = subject
        reason = (out or {}).get("reason", "no market listing found") + ("" if not checks else " Code check: " + "; ".join(checks) + ".")
        state = {"subject": subject, "candidates": found, "lab_instrument": {"by": "instrument_resolver", "candidates": cands[:16],
                                                        "subject": subject, "reason": reason[:800]}}
        previous = ctx.state.get("subject")
        if previous and previous.get("symbol") != subject["symbol"]:
            # another instrument: what was gathered describes the old one
            state.update(evidence=[], notes={}, research_rounds=0, collected_for=None)
        text = (f"Request: report on {subject['name']} ({subject['asset_class']}, symbol {subject['symbol'] or 'none'}"
                f"{', exchange ' + subject['exchange'] if subject.get('exchange') else ''}). SEC registrant: "
                f"{subject['sec_name'] or 'none, so no SEC filings apply'}. The symbol typed was {run['ticker']}; it can "
                f"also mean {', '.join(subject['alternatives']) or 'nothing else found'}.")
        return Event(output=text, state=state)

    @node(rerun_on_resume=True)
    async def research(ctx, node_input):
        """The director gathers the evidence: first everything a full report needs, later the points the verifier
        could not settle. A redo about the same instrument rewrites from what was gathered."""
        run_id, run, subject = ctx.session.id, ctx.state["run"], ctx.state.get("subject") or {}
        gaps = ctx.state.get("research_queries") or [] if ctx.state.get("gaps_pending") else []
        if not gaps and ctx.state.get("evidence") and ctx.state.get("collected_for") == subject.get("symbol"):
            return Event(output={"evidence": len(ctx.state["evidence"]), "reused": True}, state={})
        _runs[run_id] = run
        _budget.setdefault(run_id, {}).update({"pass": 0, "gaps": bool(gaps)})
        about = (f"Instrument: {subject.get('name')} ({subject.get('asset_class')}, symbol {subject.get('symbol')}). "
                 f"The symbol {run['ticker']} can also mean {', '.join(subject.get('alternatives') or []) or 'other things'}; "
                 "every finding must be about this instrument, with its subject in 'about'. SEC registrant: "
                 f"{subject.get('sec_name') or 'none, so the filings desk does not apply'}.")
        if gaps:
            ask = (about + " The verifier could not settle these points of the draft; get primary-source evidence that "
                   "confirms or contradicts each:\n- " + "\n- ".join(gaps))
        else:
            ask = (about + " Gather sourced evidence for a full research report: prices and valuation, the latest "
                   "results or fundamentals that apply to this kind of instrument, drivers, material risks and legal or "
                   "regulatory matters, and notable events of the last three months.")
        answer = await ctx.run_node(director, ask)
        text = answer if isinstance(answer, str) else json.dumps(answer, default=str)
        try:
            plan = json.loads(text[text.index("{"): text.rindex("}") + 1])
        except ValueError:
            plan = {}
        evidence, notes, declared = list(ctx.state.get("evidence", [])), dict(ctx.state.get("notes", {})), []
        market = evidence_of(run_id, "market_analyst", PREFIX["market_analyst"])
        if market:
            declared.append({"by": "market_analyst", "items": market})
        start = sum(1 for e in evidence if e["id"].startswith("R"))
        research = []
        for found in _collected.pop((run_id, "research_team_text"), []):
            items = parse_findings(found, "R", start + len(research))
            research += items
        if research:
            declared.append({"by": "research_team", "items": research})
        asked = []
        if run_id in _desk:
            items, desk_notes, task = _desk.pop(run_id)
            notes.update(desk_notes)
            for by in ("filings_analyst", "solvency_analyst"):
                declared.append({"by": by, "items": [e for e in items if e.get("by") == by], "via": "filings_desk",
                                 "a2a_task": task})
            evidence += items
            asked.append("filings_desk")
        evidence += market + research
        asked += [a for a, items in (("market_analyst", market), ("research_team", research)) if items]
        left = {k: str(v)[:300] for k, v in (plan.get("left_out") or {}).items() if k in ANALYSTS}
        reason = "; ".join([str(plan.get("enough") or "")[:400]] + [f"{k} left out: {v}" for k, v in left.items()])
        contract = _contract.pop(run_id, [])
        state = {"evidence": evidence, "notes": notes, "lab_evidence": declared, "collected_for": subject.get("symbol"),
                 "gaps_pending": False, "selected": sorted(set(ctx.state.get("selected") or []) | set(asked)),
                 "research_rounds": _budget.get(run_id, {}).get("research_lead", 0),
                 "lab_routing": {"by": "research_director", "candidates": list(ANALYSTS), "selected": asked,
                                 "reason": reason or "the director's choice"}}
        if contract:
            state["lab_contract"] = contract
        return Event(output={"evidence": len(evidence), "asked": asked}, state=state)

    @node
    def handoff(ctx, node_input):
        """Before writing: a source whose data describes another entity than the instrument is set aside."""
        subject = ctx.state.get("subject") or {}
        names = [n for n in (subject.get("name"), subject.get("sec_name")) if n]
        kept, excluded = [], []
        for e in ctx.state.get("evidence", []):
            about = e.get("subject")
            if about and names and e.get("kind") in ("market", "filing", "computed") \
                    and not any(data.same_entity(about, n) for n in names):
                excluded.append({"id": e["id"], "about": about})
            else:
                kept.append(e)
        state = {"lab_handoff": {"from": "research_director", "to": "writer"}, "evidence": kept}
        if excluded:
            state["lab_identity"] = [{"by": "application", "subject": subject.get("name"), "excluded": excluded}]
        return Event(output="handoff", state=state)

    @node(rerun_on_resume=True)
    async def write(ctx, node_input):
        run, verdicts = ctx.state["run"], ctx.state.get("verdicts")
        feedback = ""
        if verdicts:
            bad = [v for v in verdicts if v["verdict"] in ("unsupported", "contradicted")]
            bad += [{"claim_id": n["claim_id"], "verdict": "number check failed", "reason": n["reason"]}
                    for n in ctx.state.get("numeric", []) if n["outcome"] == "fail"]
            feedback = ("\n\nThe verifier rejected these claims of your last draft. Fix each one so its cited evidence "
                        "states it, or drop it:\n" + "\n".join(f"- {b['claim_id']}: {b['verdict']}: {b['reason']}"
                                                                for b in bad) +
                        f"\nLast draft: {json.dumps(ctx.state.get('draft'))}")
        if ctx.state.get("off_subject") and verdicts:
            feedback += ("\nThese sources were removed because they are about another entity than "
                         f"{(ctx.state.get('subject') or {}).get('name')}: {', '.join(ctx.state['off_subject'])}. "
                         "Do not cite them; drop or rewrite the sentences that relied on them.")
        redo = ctx.state.get("redo_note")
        if redo is not None and ctx.state.get("redo_pending"):
            feedback = ("\n\nThe person reviewing the report sent it back. Rewrite it following their note, keeping every "
                        f"sentence supported by its cited evidence.\nTheir note: {redo or '(none given)'}"
                        f"\nLast draft: {json.dumps(ctx.state.get('draft'))}")
        prompt = (f"Ticker {run['ticker']}.\n\nEvidence (id | statement | source | date):\n{table(ctx.state['evidence'])}"
                  f"\n\nAnalyst notes: {json.dumps(ctx.state.get('notes', {}))}{feedback}")
        draft = await ctx.run_node(writer, prompt)
        draft = draft if isinstance(draft, dict) else json.loads(str(draft))
        drafts = ctx.state.get("drafts", 0) + 1
        return Event(output={"draft": drafts}, state={
            "draft": draft, "drafts": drafts, "redo_pending": False,
            "lab_claims": {"by": "writer", "draft": drafts, "claims": draft.get("claims", []),
                           "headline": draft.get("headline")}})

    @node(rerun_on_resume=True)
    async def verify(ctx, node_input):
        claims = ctx.state["draft"].get("claims", [])
        evidence = ctx.state["evidence"]
        drafts = ctx.state["drafts"]
        run_id = ctx.session.id
        # code first, figure by figure; then the verifier, which reads the run's graph and gets code's result
        numeric = [figure_check(c, evidence, search_tools.PAGES.get(run_id)) for c in claims]
        cited = {e["id"]: e for e in evidence}
        subject = ctx.state.get("subject") or {}
        about = (f"The report is about {subject.get('name')} ({subject.get('asset_class')}, symbol {subject.get('symbol')}). "
                 "A claim whose cited evidence is about another entity is contradicted; list those evidence ids in "
                 "off_subject_evidence.\n\n")
        ready = bool(claims) and await graph_ready(run_id, f"run:entity/claim-d{drafts}-{claims[0]['id']}")
        if not ready:
            logger.warning("run %s: the graph does not hold draft %d yet; the verifier reads what it has", run_id, drafts)
            about += "The provenance graph does not hold this draft yet: earlier nodes and the evidence are there.\n\n"
        _reads[run_id] = {"n": 0, "seen": set()}
        out = await ctx.run_node(verifier, about + "\n\n".join(verify_text(c, cited, n, drafts)
                                                               for c, n in zip(claims, numeric)))
        reads = _reads.pop(run_id, {"n": 0, "seen": set()})
        logger.info("run %s draft %d: the verifier read the graph %d times", run_id, drafts, reads["n"])
        verdicts = (out if isinstance(out, dict) else json.loads(str(out))).get("verdicts", [])
        names = graph_names(run_id)
        # sources the verifier found to be about another entity leave the evidence, and the draft is revised without them
        off = sorted({i for v in verdicts for i in v.get("off_subject_evidence") or [] if i in cited})
        identity = []
        if off:
            evidence = [e for e in evidence if e["id"] not in off]
            identity = [{"by": "verifier", "subject": subject.get("name"),
                         "excluded": [{"id": i, "about": cited[i].get("subject") or cited[i].get("source")} for i in off]}]
        checks = [{"by": "application", "claim": n["claim_id"], "draft": drafts, "figure": f["figure"], "text": f["text"],
                   "outcome": f["outcome"], "reason": f["reason"], "method": f["method"],
                   "sources": [f["evidence"]] if f["evidence"] else f["inputs"]}
                  for n in numeric for f in n["figures"]]
        # a verdict rests on graph nodes only when a graph read in this verification returned them
        checks += [{"by": "verifier", "claim": v["claim_id"], "draft": drafts, "outcome": v["verdict"],
                    "reason": v.get("reason", ""), "confidence": v.get("confidence"), "method": "model judgment",
                    "grounding": v.get("grounding") or None,
                    "used": [expand(i, names) for i in dict.fromkeys(v.get("relied_on") or [])
                             if i in reads["seen"] and i.startswith(("run:", "desk:"))]}
                   for v in verdicts]
        failed = [v for v in verdicts if v["verdict"] in ("unsupported", "contradicted")] + \
                 [n for n in numeric if n["outcome"] == "fail"]
        queries = [v["research_query"] for v in verdicts if v.get("needs_research") and v.get("research_query")][:4]
        if (not failed and not off) or drafts - ctx.state.get("drafts_base", 0) >= MAX_DRAFTS:
            route = "approve"
        elif queries and ctx.state.get("research_rounds", 0) < MAX_RESEARCH:
            route = "research_more"
        else:
            route = "revise"
        verdict = {"by": "verifier", "checked": "draft", "iteration": drafts, "outcome": "pass" if not failed else "fail",
                   "reason": f"{len(failed)} of {len(claims)} claims failed verification"}
        state = {"verdicts": verdicts, "numeric": numeric, "research_queries": queries, "lab_claim_checks": checks,
                 "lab_check": verdict, "gaps_pending": route == "research_more"}
        if off:
            state.update(evidence=evidence, lab_identity=identity, off_subject=off)
        return Event(output={"route": route}, route=route, state=state)

    @node
    def approval(ctx, node_input):
        report = final_report(ctx.state)
        yield RequestInput(message="Approve the report for publishing?",
                           payload={"report": report, "redos_left": MAX_REDOS - ctx.state.get("redos", 0)},
                           interrupt_id=f"approval-{ctx.state['drafts']}")

    @node
    def publish(ctx, node_input):
        decision = node_input if isinstance(node_input, dict) else {"decision": "reject"}
        report = final_report(ctx.state)
        choice = decision.get("decision", "reject")
        if choice == "redo" and ctx.state.get("redos", 0) >= MAX_REDOS:
            choice = "reject"
        # PROV-VOC check outcomes: a redo is the person editing the outcome, recorded as "edit"
        fact = {"by": "person", "person": decision.get("by"), "outcome": "edit" if choice == "redo" else choice,
                "reason": decision.get("note", "")}
        if choice == "redo":
            return Event(output={"redo": ctx.state.get("redos", 0) + 1}, route="redo", state={
                "lab_approval": fact, "redo_note": decision.get("note", ""), "redo_pending": True,
                "redos": ctx.state.get("redos", 0) + 1, "drafts_base": ctx.state["drafts"]})
        if choice != "approve":
            return Event(output={"published": None}, state={"lab_approval": fact, "report": report, "decided": True})
        d = STATE / "published"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{ctx.session.id}.json").write_text(json.dumps(report, default=str))
        target = f"lab://lab/reports/{ctx.session.id}"
        return Event(output={"published": target}, state={
            "lab_approval": fact, "report": report, "published": target, "decided": True,
            "lab_effect": {"by": "writer", "target": target}})

    wf = Workflow(name="lab_report", edges=[
        (START, intake, instrument, research, handoff, write, verify),
        (verify, {"revise": write, "research_more": research, "approve": approval}),
        (approval, publish),
        (publish, {"redo": instrument}),
    ])
    agents = plugin.all_agents([resolver, director, writer, verifier])
    return wf, agents
