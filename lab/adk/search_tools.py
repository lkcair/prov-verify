"""Search tools of the ADK research team. Every result carries the URL and date it came from."""

import asyncio
import contextvars
import json
import logging
import os
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from email.utils import parsedate_to_datetime

import httpx

from common import bridge, runlog
from shared import pages

logger = logging.getLogger(__name__)

SEC_UA = os.environ.get("SEC_USER_AGENT", "PROV-Verify research (your-email@example.org)")
# (run id, requester, agent) of the model or tool call in progress, set by the plugin
CURRENT = contextvars.ContextVar("current", default=("", "lab", ""))
SEARCH_LOG = contextvars.ContextVar("search_log", default=None)
# the A2A message and task being served, set by the executor
A2A = contextvars.ContextVar("a2a", default=None)

FINDINGS = {
    "type": "object",
    "properties": {"findings": {"type": "array", "items": {
        "type": "object",
        "properties": {"statement": {"type": "string"}, "url": {"type": "string"},
                       "published": {"type": "string"}, "publisher": {"type": "string"}},
        "required": ["statement", "url"]}}},
    "required": ["findings"],
}
_tickers = {}
_searches = {}
PAGES = {}          # run id -> {url: the text WebFetch returned for it}
MAX_WEB_SEARCHES = int(os.environ.get("LAB_MAX_WEB_SEARCHES", "4"))


async def web_search(query: str) -> dict:
    """Search the web for facts that confirm or contradict a claim about a company. Returns findings, each one
    fact with its source URL and publication date, preferring primary sources (company releases, SEC filings,
    regulators) and then major financial outlets."""
    run_id, requester, agent = CURRENT.get()
    _searches[run_id] = _searches.get(run_id, 0) + 1
    if _searches[run_id] > MAX_WEB_SEARCHES:
        return {"findings": [], "note": f"The web search budget of this run ({MAX_WEB_SEARCHES} searches) is used up; "
                                        "answer with the findings already gathered."}
    logger.info("web_search run=%s query=%s", run_id, query[:120])
    reply = await bridge.acomplete(
        f"Research for a financial claim-verification report: {query}\n\nReturn at most 6 findings. Each finding "
        "is one checkable fact (numbers with units and the period they cover), with the URL of the page that "
        "states it and its publication date. Prefer primary sources: company investor relations, SEC filings, "
        "regulators; then major financial outlets. Never include a fact you did not see on the page.",
        system="You are a meticulous financial research assistant. You only report facts you read on a page.",
        model="sonnet", schema=FINDINGS, profile="search", requester=requester, run_id=run_id,
        purpose=f"tool:web_search:{agent}")
    log = SEARCH_LOG.get()
    if log is not None:
        log(reply)
    for u in reply.get("tool_uses", []):
        # what WebFetch returned for each page, so code can check a finding's numbers against the page
        if u.get("name") == "WebFetch" and isinstance(u.get("input"), dict) and u.get("result") and not u.get("is_error"):
            url = u["input"].get("url")
            # the reading the search tool returned, then the full text of the page fetched by code at the same moment
            full = await asyncio.to_thread(pages.full_text, url) if url else ""
            PAGES.setdefault(run_id, {})[url] = u["result"] + ("\n\n" + full if full else "")
            if full:
                try:
                    d = runlog.run_dir(run_id, "adk") / "pages"
                    d.mkdir(parents=True, exist_ok=True)
                    (d / (pages.digest(url) + ".txt")).write_text(full)
                    with open(d / "index.jsonl", "a") as f:
                        f.write(json.dumps({"url": url, "sha256": pages.digest(full), "chars": len(full)}) + "\n")
                except Exception as exc:
                    logger.warning("run %s: full page of %s not stored (%s)", run_id, str(url)[:100], exc)
            logger.info("run %s: page %s, %d characters of full text", run_id, str(url)[:100], len(full))
    found = (reply.get("structured") or {}).get("findings") or []
    return {"findings": found[:6], "searched": [u["input"].get("query") for u in reply.get("tool_uses", [])
                                                if u.get("name") == "WebSearch" and isinstance(u.get("input"), dict)],
            "fetched": [u["input"].get("url") for u in reply.get("tool_uses", [])
                        if u.get("name") == "WebFetch" and isinstance(u.get("input"), dict)]}


async def _cik(ticker):
    if not _tickers:
        async with httpx.AsyncClient(timeout=30, headers={"User-Agent": SEC_UA}) as c:
            r = await c.get("https://www.sec.gov/files/company_tickers.json")
            r.raise_for_status()
            for row in r.json().values():
                _tickers[row["ticker"].upper()] = str(row["cik_str"]).zfill(10)
    return _tickers.get(ticker.upper().replace(".", "-"))


async def edgar_full_text_search(query: str, ticker: str, forms: str = "10-K,10-Q,8-K") -> dict:
    """Search the text of a company's SEC filings from the last 400 days for a phrase. Returns the filings that
    contain it, each with its form, filing date, period, and URL."""
    cik = await _cik(ticker)
    if not cik:
        return {"error": f"no SEC registrant for ticker {ticker}"}
    params = {"q": f'"{query}"' if " " in query and '"' not in query else query, "forms": forms, "ciks": cik,
              "dateRange": "custom", "startdt": str(date.today() - timedelta(days=400)), "enddt": str(date.today())}
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": SEC_UA}) as c:
        r = await c.get("https://efts.sec.gov/LATEST/search-index", params=params)
        r.raise_for_status()
        hits = r.json().get("hits", {}).get("hits", [])
    out = []
    for h in hits[:8]:
        adsh, _, filename = h["_id"].partition(":")
        src = h["_source"]
        out.append({"form": src.get("form"), "filed": src.get("file_date"), "period": src.get("period_ending"),
                    "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{adsh.replace('-', '')}/{filename}"})
    return {"query": query, "ticker": ticker.upper(), "filings": out}


async def company_news(ticker: str) -> dict:
    """Latest news headlines about a company from Yahoo Finance, each with its link and publication time.
    Headlines are third-party reporting, not verified facts."""
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "Mozilla/5.0"}) as c:
        r = await c.get("https://feeds.finance.yahoo.com/rss/2.0/headline",
                        params={"s": ticker.upper(), "region": "US", "lang": "en-US"})
        r.raise_for_status()
    items = []
    for item in ET.fromstring(r.text).iter("item"):
        when = item.findtext("pubDate")
        try:
            when = parsedate_to_datetime(when).isoformat() if when else None
        except (TypeError, ValueError):
            pass
        items.append({"title": (item.findtext("title") or "").strip(), "url": item.findtext("link"),
                      "published": when, "summary": (item.findtext("description") or "").strip()[:300]})
    return {"ticker": ticker.upper(), "source": "Yahoo Finance RSS", "news": items[:10]}
