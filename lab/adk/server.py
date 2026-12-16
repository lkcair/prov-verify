"""Report Lab API on Google ADK: start a report, follow it, approve it, and read its provenance and measurements."""

import asyncio
import json
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from google.adk.memory import InMemoryMemoryService
from google.adk.plugins.reflect_retry_tool_plugin import ReflectAndRetryToolPlugin
from google.adk.runners import Runner
from google.adk.sessions import DatabaseSessionService
from google.genai import types
from pydantic import BaseModel, Field

from common import providers, runlog
from shared import observe, provenance, sealing, sparql, timeline, why
from shared.report import final_report
from . import plugin, workflow

logger = logging.getLogger(__name__)
PROV_URL = os.environ.get("LAB_PROV_URL", "http://labterminal-lab-prov:8003")
STATE = Path(os.environ.get("LAB_STATE", "/data/state"))
APP = "lab_lab"
TICKER = re.compile(r"^[A-Z0-9^][A-Z0-9.\-=^]{0,14}$")  # also indices (^GSPC), futures (GC=F), FX (EURUSD=X), 7203.T
APPROVAL = "adk_request_input"
_tasks, _app = {}, {}


def meta_path(run_id):
    return runlog.RUNS / run_id / "meta.json"


def read_meta(run_id):
    try:
        return json.loads(meta_path(run_id).read_text())
    except (OSError, ValueError):
        raise HTTPException(404, "no such run")


def write_meta(rid, **fields):
    p = meta_path(rid)
    meta = json.loads(p.read_text()) if p.exists() else {}
    meta.update(fields, updated=datetime.now(timezone.utc).isoformat())
    p.write_text(json.dumps(meta, default=str))
    return meta


def runner(provider):
    if provider not in _app["runners"]:
        wf, agents = workflow.build(provider)
        _app["runners"][provider] = Runner(
            app_name=APP, node=wf, session_service=_app["sessions"], memory_service=_app["memory"],
            plugins=[plugin.Native(provider, agents, wf), ReflectAndRetryToolPlugin(max_retries=2)])
    return _app["runners"][provider]


async def drive(run_id, message):
    meta = read_meta(run_id)
    r = runner(meta["provider"])
    interrupt = None
    try:
        write_meta(run_id, status="running")
        async for event in r.run_async(user_id=meta["requester"], session_id=run_id, new_message=message):
            for part in (event.content.parts if event.content else None) or []:
                if part.function_call and part.function_call.name == APPROVAL:
                    interrupt = part.function_call
        session = await _app["sessions"].get_session(app_name=APP, user_id=meta["requester"], session_id=run_id)
        state = session.state
        if interrupt is not None and not state.get("decided"):
            write_meta(run_id, status="awaiting_approval", interrupt_id=interrupt.id, pending=final_report(state))
            return
        status = "published" if state.get("published") else "rejected"
        write_meta(run_id, status="recording", outcome=status, report=state.get("report") or final_report(state),
                   published=state.get("published"))
        try:
            summary = await seal(run_id)
        except (Exception, SystemExit) as exc:
            # the decision stands even when the record cannot be built; the converters raise SystemExit
            logger.error("run %s: provenance failed: %s", run_id, exc, exc_info=True)
            write_meta(run_id, status=status, provenance_error=f"{type(exc).__name__}: {str(exc)[:400]}")
            return
        write_meta(run_id, status=status, provenance=summary)
    except (Exception, SystemExit) as exc:
        logger.error("run %s failed: %s", run_id, exc, exc_info=True)
        write_meta(run_id, status="failed", error=f"{type(exc).__name__}: {str(exc)[:400]}")
        # what the run did before it failed is provenance too: seal it so its record is built
        try:
            write_meta(run_id, provenance=await seal(run_id))
        except Exception as seal_exc:
            logger.error("run %s: no record after the failure: %s", run_id, seal_exc, exc_info=True)


async def seal(run_id):
    """End of a run: the provenance service seals it (a control record on the stream) and returns its record, built
    from silver. If that service is down, the batch converters build the same record from the run's files."""
    try:
        async with httpx.AsyncClient(timeout=900) as c:
            r = await c.post(f"{PROV_URL}/runs/{run_id}/seal")
            r.raise_for_status()
            return r.json()
    except Exception as exc:
        logger.error("run %s: provenance service unavailable (%s); batch record from the files", run_id, exc)
        summary = await asyncio.to_thread(provenance.record_run, run_id)
        summary["source"] = f"batch (provenance service unavailable: {type(exc).__name__})"
        return summary


async def prov_get(path, params=None):
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.get(f"{PROV_URL}{path}", params=params)
    except Exception as exc:
        raise HTTPException(503, f"provenance service unavailable: {type(exc).__name__}")
    if r.status_code >= 400:
        raise HTTPException(r.status_code, r.text[:300])
    return r.json()


@asynccontextmanager
async def lifespan(_):
    STATE.mkdir(parents=True, exist_ok=True)
    runlog.install("lab-lab-adk", runlog.Router("adk"))
    _app.update(sessions=DatabaseSessionService(db_url=f"sqlite+aiosqlite:///{STATE / 'adk-sessions.db'}"),
                memory=InMemoryMemoryService(), runners={})
    for m in runlog.RUNS.glob("*/meta.json"):
        meta = json.loads(m.read_text())
        if meta.get("status") in ("running", "recording", "queued"):
            write_meta(meta["run_id"], status="failed", error="interrupted by a service restart")
    yield


api = FastAPI(title="Report Lab (Google ADK)", lifespan=lifespan)


class RunIn(BaseModel):
    ticker: str
    focus: str = Field("", max_length=300)
    provider: str = providers.DEFAULT
    requester: str = Field("anonymous", max_length=120)
    # test only, never forwarded by the web proxy: make the filings desk fail once so its retry is recorded
    fault: str = Field("", pattern="^(|desk_retry|desk_timeout|desk_wrong_asset|desk_missing_field|desk_duplicate|desk_period)$")


class ApprovalIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject|redo)$")
    by: str = Field(max_length=120)
    note: str = Field("", max_length=500)


class WhyIn(BaseModel):
    claim_id: str = Field(pattern=r"^C\d{1,2}$")
    method: str = Field(pattern="^(shapley|counterfactual)$")
    repeats: int = Field(4, ge=2, le=8)
    remove: list[str] = Field(default_factory=list, max_length=8)
    by: str = Field("anonymous", max_length=120)


@api.get("/healthz")
def health():
    return {"status": "ok", "orchestrator": "google-adk workflow", "providers": providers.available()}


@api.get("/providers")
def list_providers():
    return {"default": providers.DEFAULT, "available": providers.available(), "roles": providers.ROLES}


@api.post("/runs")
async def start(body: RunIn):
    ticker = body.ticker.strip().upper()
    if not TICKER.match(ticker):
        raise HTTPException(400, "invalid ticker")
    if not providers.available().get(body.provider):
        raise HTTPException(400, f"provider {body.provider} is not configured")
    active = [m for m in (json.loads(p.read_text()) for p in runlog.RUNS.glob("*/meta.json"))
              if m.get("status") in ("running", "recording")]
    if len(active) >= int(os.environ.get("LAB_MAX_ACTIVE", "2")):
        raise HTTPException(429, "the lab is busy; try again in a few minutes")
    run_id = f"lab-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    runlog.run_dir(run_id, "adk")
    write_meta(run_id, run_id=run_id, ticker=ticker, focus=body.focus, provider=body.provider, requester=body.requester,
               status="queued", orchestrator="google-adk", created=datetime.now(timezone.utc).isoformat(),
               fault=body.fault or None)
    await _app["sessions"].create_session(app_name=APP, user_id=body.requester, session_id=run_id)
    request = {"run_id": run_id, "ticker": ticker, "provider": body.provider, "requester": body.requester,
               "focus": body.focus, "fault": body.fault}
    message = types.Content(role="user", parts=[types.Part(text=json.dumps(request))])
    _tasks[run_id] = asyncio.create_task(drive(run_id, message))
    return {"run_id": run_id}


@api.get("/runs")
def runs(requester: str = "", limit: int = 30):
    out = []
    for p in sorted(runlog.RUNS.glob("lab-*/meta.json"), reverse=True):
        m = json.loads(p.read_text())
        if requester and m.get("requester") != requester:
            continue
        rep = m.get("report") or m.get("pending") or {}
        out.append({k: m.get(k) for k in ("run_id", "ticker", "focus", "provider", "status", "created", "requester")}
                   | {"verified": rep.get("verified"), "total": rep.get("total")})
        if len(out) >= limit:
            break
    return {"runs": out}


@api.get("/runs/{run_id}")
def run(run_id: str):
    meta = read_meta(run_id)
    return {**meta, "timeline": timeline.build(run_id), "flow": timeline.flow(run_id, meta.get("status"))}


@api.post("/runs/{run_id}/approval")
async def approve(run_id: str, body: ApprovalIn):
    meta = read_meta(run_id)
    if meta.get("status") != "awaiting_approval":
        raise HTTPException(409, f"run is {meta.get('status')}")
    write_meta(run_id, status="running", approval=body.model_dump())
    message = types.Content(role="user", parts=[types.Part(function_response=types.FunctionResponse(
        id=meta["interrupt_id"], name=APPROVAL, response=body.model_dump()))])
    _tasks[run_id] = asyncio.create_task(drive(run_id, message))
    return {"ok": True}


@api.get("/runs/{run_id}/provenance")
def run_provenance(run_id: str):
    meta = read_meta(run_id)
    if not meta.get("provenance"):
        raise HTTPException(409, "the record is not ready")
    return meta["provenance"]


@api.get("/layers")
async def layers():
    return await prov_get("/layers")


@api.get("/impact")
async def impact(iri: str):
    return await prov_get("/impact", {"iri": iri})


def source_run(run_id: str) -> str:
    """A run shared with another user by copying (meta.copy_of) reads the layers and the chain of its original."""
    return read_meta(run_id).get("copy_of") or run_id


@api.get("/runs/{run_id}/layers")
async def run_layers(run_id: str):
    return await prov_get(f"/runs/{source_run(run_id)}/layers")


@api.get("/runs/{run_id}/changes")
async def run_changes(run_id: str, limit: int = 100):
    return await prov_get(f"/runs/{source_run(run_id)}/changes", {"limit": min(max(limit, 1), 400)})


@api.get("/runs/{run_id}/audit")
async def run_audit(run_id: str, u: str, v: str):
    return await prov_get(f"/runs/{source_run(run_id)}/audit", {"u": u, "v": v})


@api.get("/runs/{run_id}/ancestors")
async def run_ancestors(run_id: str, iri: str):
    return await prov_get(f"/runs/{source_run(run_id)}/ancestors", {"iri": iri})


@api.get("/runs/{run_id}/lineage")
def run_lineage(run_id: str):
    read_meta(run_id)
    path = runlog.RUNS / run_id / "lineage.json"
    if not path.exists():
        raise HTTPException(409, "the record is not ready")
    return json.loads(path.read_text())


@api.get("/runs/{run_id}/observe")
async def run_observe(run_id: str):
    """Problems, inferred relations with the facts that imply them, the chain, the plan, and every question."""
    meta = read_meta(run_id)
    if not meta.get("provenance"):
        raise HTTPException(409, "the record is not ready")
    try:
        return await asyncio.to_thread(observe.observe, run_id)
    except Exception as exc:
        logger.error("observe %s failed: %s", run_id, exc, exc_info=True)
        raise HTTPException(500, f"observability failed: {type(exc).__name__}")


def _text_of(body, where):
    """The text parts of a JSON-RPC message (request) or of the task's artifacts (answer), parsed as JSON when they are."""
    parts = []
    if where == "request":
        parts = (((body or {}).get("params") or {}).get("message") or {}).get("parts") or []
    else:
        for a in (((body or {}).get("result") or {}).get("task") or (body or {}).get("result") or {}).get("artifacts") or []:
            parts += a.get("parts") or []
    text = " ".join(p.get("text", "") for p in parts if isinstance(p, dict))
    try:
        return json.loads(text) if text else None
    except ValueError:
        return text


ITEM_FIELDS = ("id", "kind", "metric", "subject", "period", "period_end", "unit", "value", "filed")


@api.get("/runs/{run_id}/messages")
def run_messages(run_id: str):
    """Each A2A request of the run beside the answer it got, and the checks code ran on the answer."""
    read_meta(run_id)
    rows = [json.loads(x) for x in (runlog.RUNS / run_id / "adk" / "events.jsonl").read_text().splitlines()
            if '"a2a"' in x or "lab_contract" in x] if (runlog.RUNS / run_id / "adk" / "events.jsonl").exists() else []
    out, checks = [], {}
    for r in rows:
        delta = ((r.get("event") or {}).get("actions") or {}).get("state_delta") or {}
        for c in delta.get("lab_contract") or []:
            checks[c.get("request_id")] = c
        if r.get("kind") != "a2a" or not str(r.get("path") or "").endswith("/a2a"):
            continue
        if r.get("direction") == "request":
            req = _text_of(r.get("body"), "request")
            out.append({"agent": r.get("agent"), "sent": r.get("time"), "request": req, "answer": None, "status": None})
        elif r.get("direction") == "response" and out and out[-1]["answer"] is None and r.get("body"):
            body = r.get("body") or {}
            ans = _text_of(body, "answer")
            out[-1].update(received=r.get("time"), status=r.get("status"),
                           error=(body.get("error") or {}).get("message") if isinstance(body.get("error"), dict) else None)
            if isinstance(ans, dict):
                ev = ans.get("evidence") or []
                out[-1]["answer"] = {"schema": ans.get("schema"), "request": ans.get("request"), "items": len(ev),
                                     "sample": [{k: e.get(k) for k in ITEM_FIELDS} for e in ev[:10]]}
            else:
                out[-1]["answer"] = {"text": str(ans)[:500]} if ans else None
    for m in out:
        rid = (m["request"] or {}).get("request_id") if isinstance(m["request"], dict) else None
        m["checks"] = (checks.get(rid) or {}).get("checks") or []
        m["set_aside"] = (checks.get(rid) or {}).get("set_aside") or []
    seen = {(m["request"] or {}).get("request_id") for m in out if isinstance(m["request"], dict)}
    # a request that got no answer (a timeout) has its checks but may have no response row
    for rid, c in checks.items():
        if rid not in seen:
            out.append({"agent": "filings_desk", "request": {"request_id": rid, "ticker": c.get("ticker")}, "answer": None,
                        "checks": c.get("checks") or [], "set_aside": c.get("set_aside") or []})
    return {"messages": out}


class SparqlIn(BaseModel):
    query: str


@api.post("/runs/{run_id}/sparql")
async def run_sparql(run_id: str, body: SparqlIn):
    read_meta(run_id)
    if len(body.query) > 4000:
        raise HTTPException(400, "the query is longer than 4,000 characters")
    return await asyncio.to_thread(sparql.run, run_id, body.query)


@api.get("/runs/{run_id}/chain")
def run_chain(run_id: str):
    return {"chain": sealing.verify(source_run(run_id))}


@api.get("/runs/{run_id}/questions")
def run_questions(run_id: str, which: str = "merged"):
    return provenance.questions_for(run_id, which)


@api.get("/runs/{run_id}/files/{name}")
def run_file(run_id: str, name: str):
    allowed = {"merged.ttl", "langgraph-record.ttl", "langgraph-spans.ttl", "adk-record.ttl", "adk-spans.ttl", "why.ttl"}
    if name not in allowed:
        raise HTTPException(404, "no such file")
    part, _, kind = name.partition("-")
    path = runlog.RUNS / run_id / (name if name in ("merged.ttl", "why.ttl") else f"{part}/{kind}")
    if not path.exists():
        raise HTTPException(404, "not ready")
    return FileResponse(path, media_type="text/turtle", filename=f"{run_id}-{name}")


@api.get("/runs/{run_id}/claims/{claim_id}/audit")
def claim_audit(run_id: str, claim_id: str):
    return why.audit(run_id, claim_id)


@api.post("/runs/{run_id}/why")
async def run_why(run_id: str, body: WhyIn):
    meta = read_meta(run_id)
    if meta.get("status") not in ("published", "rejected", "awaiting_approval"):
        raise HTTPException(409, "the run has no verified draft yet")
    return await why.start(run_id, body.model_dump())


@api.get("/runs/{run_id}/why")
def list_why(run_id: str):
    return why.results(run_id)


def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)-8s %(name)s %(message)s")
    uvicorn.run(api, host="0.0.0.0", port=8000, log_level="info")


if __name__ == "__main__":
    main()
