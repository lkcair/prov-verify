"""Report logic shared by every framework: the analysts, the sections, the writer and verifier instructions, the number
check, how evidence is shown to the models, research findings, and the final report with numbered sources."""

import json
import re
from datetime import datetime, timezone

ANALYSTS = {
    "market_analyst": "Prices, one-year change, 52-week range, volatility, market cap, and P/E from daily market data "
                      "(Google ADK agent).",
    "filings_desk": "Revenue, earnings, margins, cash flow, balance sheet, recent filings, and the Altman Z'' solvency "
                    "score from the company's SEC XBRL filings (LangGraph team, reached over A2A).",
    "research_team": "Web, SEC full-text, and news search for the latest results, guidance, risks, and events, always "
                     "with sources (Google ADK team).",
}
PREFIX = {"market_analyst": "M", "research_team": "R"}


NUM = re.compile(r"(-?\$?\d[\d,]*\.?\d*)\s*(%|percent|billion|bn|B\b|million|M\b|x\b)?", re.I)


def numbers(text):
    out = []
    for raw, unit in NUM.findall(text or ""):
        s = raw.replace("$", "").replace(",", "")
        try:
            v = float(s)
        except ValueError:
            continue
        u = (unit or "").lower()
        if u in ("billion", "bn", "b"):
            v *= 1e9
        elif u in ("million", "m"):
            v *= 1e6
        out.append((v, u in ("%", "percent")))
    return out


def _fmt(x):
    for div, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if abs(x) >= div:
            return f"{x / div:.5g}{unit}"
    return f"{x:.6g}"


def numeric_check(claim, evidence):
    # every number in a claim must appear, within rounding, in the evidence it cites
    cited = [e for e in evidence if e["id"] in claim.get("evidence", [])]
    pool = []
    for e in cited:
        pool += [v for v, _ in numbers(e.get("statement", ""))]
        for k in ("value", "prior_value", "yoy_pct"):
            v = e.get(k)
            if isinstance(v, (int, float)):
                pool.append(float(v))
            elif isinstance(v, list):
                pool += [float(x) for x in v if isinstance(x, (int, float))]
    # a derived claim may state what the model computed from cited numbers: accept a value that one operation on
    # two cited numbers gives (difference, sum, ratio, ratio as a percent, change in percent)
    computed = []
    if claim.get("type") == "derived":
        base = list(dict.fromkeys(p for p in pool if p))[:60]
        said = [v for v, _ in numbers(claim.get("text"))]

        def in_text(x):
            return any(abs(x - v) <= max(abs(x) * 0.002, 0.0051) or (abs(x) >= 1e6 and abs(x / 1e9 - v) <= 0.0051)
                       for v in said)
        for i, a in enumerate(base):
            for j, b in enumerate(base):
                if i == j:
                    continue
                fa, fb = _fmt(a), _fmt(b)
                # operands the sentence itself names come first, so a coincidental pair never explains the number
                rank = in_text(a) + in_text(b)
                computed += [(rank, a - b, f"{fa} minus {fb}"), (rank, a + b, f"{fa} plus {fb}"),
                             (rank, a / b, f"{fa} / {fb}"), (rank, a / b * 100, f"{fa} / {fb} as a percent"),
                             (rank, (a / b - 1) * 100, f"change from {fb} to {fa} in percent")]
        computed = [(c, h) for _, c, h in sorted(computed, key=lambda t: -t[0])]
    missing, recomputed = [], []
    for v, pct in numbers(claim.get("text")):
        if not pct and abs(v) < 100 and float(v).is_integer() and 1900 < v < 2100:
            continue
        if not pct and abs(v) in (1, 2, 3, 4) and float(v).is_integer():
            continue
        ok = any(abs(v - p) <= max(abs(p) * 0.015, 0.051 if pct else 0.0051 * max(1, abs(p))) for p in pool) or \
            any(abs(v - p / 1e9) <= 0.051 or abs(v - p / 1e6) <= 0.51 for p in pool if abs(p) >= 1e6)
        if not ok:
            how = next((h for c, h in computed if abs(v - c) <= max(abs(c) * 0.015, 0.051 if pct else 0.0051)), None) or \
                next((h for c, h in computed if abs(c) >= 1e6 and (abs(v - c / 1e9) <= 0.051 or abs(v - c / 1e6) <= 0.51)),
                     None)
            if how:
                recomputed.append(f"{_fmt(v)} = {how}")
            else:
                missing.append(v)
    if missing:
        reason = f"numbers not found in cited evidence: {', '.join(f'{m:g}' for m in missing[:4])}"
    elif recomputed:
        reason = "recomputed from cited evidence: " + "; ".join(recomputed[:4])
    else:
        reason = "every number appears in the cited evidence"
    return {"claim_id": claim["id"], "outcome": "pass" if not missing else "fail", "reason": reason,
            "recomputed": recomputed}

SECTIONS = ["Bottom line", "Results", "Profitability", "Cash flow and balance sheet", "Solvency",
            "Market and valuation", "News, risks, and events", "What to watch"]


WRITER_SYSTEM = (
    "You write a complete equity research report as a sequence of verifiable sentences. Each sentence is one claim "
    "that cites the evidence ids that establish it: copy numbers exactly as the evidence states them, always name the "
    "period, and never state a number the evidence lacks. Prefer SEC filings and market data for numbers; use research "
    "findings for events, guidance, and context, attributing third-party reports as reports. Organize the report in "
    "these sections, in order, skipping a section only when no evidence supports it: " + ", ".join(SECTIONS) + ". "
    "Bottom line: 2 or 3 assessments that follow from facts cited in the sections below. Results: revenue, earnings, "
    "and growth. Profitability: margins. Cash flow and balance sheet: cash flow, cash, debt, equity. Solvency: the "
    "Altman score and what drives it. Market and valuation: price, change, range, volatility, market cap, P/E. News, "
    "risks, and events: recent filings and sourced findings. What to watch: dated, evidence-backed items to follow. "
    "Periods named calendar Qn come from SEC frames and are calendar quarters; say so when a company's fiscal year "
    "differs. Write 16 to 24 claims, each at most 35 words, ids C1, C2, and so on in reading order. Give each claim a type, "
    "from closest to the evidence to furthest: fact (the cited evidence states it), derived (a number you computed "
    "from cited numbers with one operation, such as a growth rate, ratio, share, or difference the evidence does not "
    "state; cite every input), assessment (a judgment that follows from the facts it cites), outlook (a forward "
    "looking or comparative call that goes beyond the evidence, such as what is likely next, what could pressure "
    "margins, or how the company compares with its own history; hedge it and cite the facts it rests on). Include at "
    "least 3 derived, 3 assessment, and 2 outlook claims. Never use en or em dashes: write ranges "
    "with 'to' (9 to 11%) and separate clauses with commas, colons, or periods.")


VERIFIER_SYSTEM = (
    "You verify claims in an equity note. Judge each claim only against the evidence it cites. "
    "Claims have a type. fact: supported when the cited evidence states it. derived: supported when the number "
    "follows from the cited inputs by the stated operation; recompute it. assessment: supported when it follows from "
    "the cited facts. outlook: supported when its premises are in the cited evidence and the call is a reasonable, "
    "hedged reading of them; it cannot be confirmed yet, so judge the reasoning. "
    "partially_supported: the gist holds but a detail is off or unstated. unsupported: the cited evidence does not "
    "establish it. contradicted: the cited evidence says otherwise. Set needs_research when a search for primary "
    "sources could settle an unsupported claim, with a short research_query. Reasons at most 25 words; confidence "
    "from 0 to 1. Also give grounding, your own reading of how far the claim is from its evidence, whatever its "
    "stated type: stated (the evidence says it), computed (arithmetic on the evidence), inferred (reasoning from the "
    "evidence), or speculative (mostly beyond the evidence).")


def cited_text(claim, cited):
    return f"{claim['id']} ({claim.get('type')}): {claim['text']}\nCited evidence:\n" + "\n".join(
        f"  {i}: {cited[i]['statement']} (source: {cited[i].get('source')}, {cited[i].get('as_of')}, "
        f"{cited[i].get('url')})" if i in cited else f"  {i}: no such evidence" for i in claim.get("evidence", []))


def table(evidence):
    return "\n".join(f"{e['id']} | {e.get('statement', '')} | source: {e.get('source')} | as of {e.get('as_of')}"
                     + (f" | computed from {', '.join(e['inputs'])}" if e.get("inputs") else "")
                     for e in evidence)

def parse_findings(answer, prefix, start):
    try:
        m = re.search(r"\{.*\}", answer, re.S)
        found = json.loads(m.group(0)).get("findings", []) if m else []
    except ValueError:
        found = []
    items = []
    names = {"web_searcher": "web page", "filings_searcher": "SEC filing text search", "news_searcher": "news headline"}
    for i, f in enumerate(found, start=start + 1):
        by = f.get("found_by", "research_team")
        kind = {"filings_searcher": "filing", "news_searcher": "news"}.get(by, "web")
        host = re.sub(r"^www\.", "", re.sub(r"^https?://([^/]+).*$", r"\1", f.get("url") or ""))
        items.append({"id": f"{prefix}{i}", "kind": kind, "statement": f.get("statement", ""), "url": f.get("url"),
                      "title": (f.get("statement", "")[:70] + ("..." if len(f.get("statement", "")) > 70 else "")),
                      "as_of": f.get("published"), "publisher": host,
                      "source": f"{names.get(by, 'finding')} from {host or 'unknown site'}, found by {by} "
                                f"(Google ADK research team)", "by": "research_team", "found_by": by})
    return items

SOURCE_FIELDS = ("id", "title", "display", "statement", "source", "url", "api_url", "as_of", "fetched_at", "kind",
                 "concept", "form", "accession", "filed", "period", "by", "tool", "publisher", "found_by")


DASH_RANGE = re.compile(r"(\d[\d.,%$BMx]*)\s*[\u2013\u2014]\s*(\$?\d)")


def no_dashes(text):
    # house style: no en or em dashes in any text the lab produces; source quotes keep their own wording elsewhere
    text = DASH_RANGE.sub(r"\1 to \2", text or "")
    return text.replace(" \u2014 ", ", ").replace("\u2014", ", ").replace(" \u2013 ", ", ").replace("\u2013", "-")


def final_report(state):
    verdict = {v["claim_id"]: v for v in state.get("verdicts", [])}
    numeric = {n["claim_id"]: n for n in state.get("numeric", [])}
    ev = {e["id"]: e for e in state.get("evidence", [])}
    drafted = state["draft"].get("claims", [])
    # sources numbered in reading order, then the inputs of computed sources, down to filings and prices
    order = []
    for c in drafted:
        for i in c.get("evidence", []):
            if i in ev and i not in order:
                order.append(i)
    cited = set(order)
    k = 0
    while k < len(order):
        for j in ev[order[k]].get("inputs", []):
            if j in ev and j not in order:
                order.append(j)
        k += 1
    num = {i: n + 1 for n, i in enumerate(order)}
    sources = [{**{f: ev[i].get(f) for f in SOURCE_FIELDS}, "n": num[i], "cited": i in cited,
                "inputs": [num[j] for j in ev[i].get("inputs", []) if j in num]} for i in order]
    claims = []
    for c in drafted:
        v, n = verdict.get(c["id"], {}), numeric.get(c["id"], {})
        status = v.get("verdict", "unverified")
        if n.get("outcome") == "fail" and status in ("supported", "partially_supported"):
            status = "partially_supported"
        c = {**c, "text": no_dashes(c.get("text"))}
        claims.append({**c, "verdict": status, "confidence": v.get("confidence"), "reason": v.get("reason"),
                       "grounding": v.get("grounding"), "recomputed": n.get("recomputed") or [],
                       "number_check": n.get("outcome"), "number_reason": n.get("reason"),
                       "cites": [num[i] for i in c.get("evidence", []) if i in num]})
    sections = [{"heading": h, "claims": [c["id"] for c in claims if c.get("section") == h]} for h in SECTIONS]
    sections = [s for s in sections if s["claims"]]
    kept = [c for c in claims if c["verdict"] in ("supported", "partially_supported")]
    by_type = {}
    for c in claims:
        t = by_type.setdefault(c.get("type") or "fact", {"total": 0, "verified": 0, "grounding": {}})
        t["total"] += 1
        t["verified"] += c in kept
        g = c.get("grounding") or "unrated"
        t["grounding"][g] = t["grounding"].get(g, 0) + 1
    return {"ticker": state.get("ticker") or (state.get("run") or {}).get("ticker"),
            "headline": no_dashes(state["draft"].get("headline")), "sections": sections,
            "claims": claims, "sources": sources, "verified": len(kept), "total": len(claims), "by_type": by_type,
            "drafts": state.get("drafts"), "research_rounds": state.get("research_rounds", 0),
            "generated_at": datetime.now(timezone.utc).isoformat(), "provider": state.get("provider") or (state.get("run") or {}).get("provider")}
