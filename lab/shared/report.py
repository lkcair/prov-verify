"""Report logic shared by every framework: the analysts, the sections, the writer and verifier instructions, the number
check, how evidence is shown to the models, research findings, and the final report with numbered sources."""

import ast
import os
import itertools
import json
import re
from datetime import datetime, timezone
from decimal import ROUND_HALF_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

ANALYSTS = {
    "market_analyst": "Prices, one-year change, 52-week range, volatility, market cap, and P/E from daily market data "
                      "(Google ADK agent).",
    "filings_desk": "Revenue, earnings, margins, cash flow, balance sheet, recent filings, and the Altman Z'' solvency "
                    "score from the company's SEC XBRL filings (LangGraph team, reached over A2A).",
    "research_team": "Web, SEC full-text, and news search for the latest results, guidance, risks, and events, always "
                     "with sources (Google ADK team).",
}
PREFIX = {"market_analyst": "M", "research_team": "R"}


NUM = re.compile(r"(-?\$?\d[\d,]*\.?\d*)\s*(%|percent|trillion|T\b|billion|bn|B\b|million|M\b|x\b)?", re.I)


def numbers(text):
    out = []
    for raw, unit in NUM.findall(text or ""):
        s = raw.replace("$", "").replace(",", "")
        try:
            v = float(s)
        except ValueError:
            continue
        u = (unit or "").lower()
        if u in ("trillion", "t"):
            v *= 1e12
        elif u in ("billion", "bn", "b"):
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


# parts of a sentence that hold digits but are not figures: dates, form names, quarters, fiscal years, "52-week"
# whole month names or their abbreviations only: "Dec[a-z]*" once ate "declined 22" out of "declined 22.6%"
MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|"
         r"Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?")
NOT_FIGURES = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b(?:10-K|10-Q|8-K|20-F|6-K|40-F|S-1|S-3|DEF 14A)\b|\b[QH][1-4]\b|"
                         r"\bCY\d{4}(?:Q[1-4])?\b|\bFY\d{2,4}\b|\b\d{1,3}-(?:day|week|month|year|quarter)s?\b|"
                         rf"\b{MONTH}\s+\d{{1,2}}(?:,\s*\d{{4}})?\b|\b\d{{1,2}}\s+{MONTH}(?:\s+\d{{4}})?\b|"
                         # product and model codes (H200, GB300) and 8-K item numbers (items 1.01, 2.03 and 7.01)
                         r"\b[A-Z]+\d[\w-]*\b|\bitems?\s+\d+\.\d{2}(?:\s*(?:,|and|&)\s*\d+\.\d{2})*", re.I)
FIGURE = re.compile(r"\$?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*(%|percent|trillion|T\b|billion|bn|B\b|million|M\b|x\b)?",
                    re.I)
SCALE = {"trillion": 1e12, "t": 1e12, "billion": 1e9, "bn": 1e9, "b": 1e9, "million": 1e6, "m": 1e6}


def parse_figure(text):
    """(value as written, decimals written, scale) of the first number in text, or None: "$109.42B" -> 109.42, 2, 1e9."""
    m = FIGURE.search(text or "")
    if not m:
        return None
    whole, frac, unit = m.group(1).replace(",", ""), m.group(2) or "", (m.group(3) or "").lower()
    return Decimal(f"{whole}.{frac}" if frac else whole), len(frac), SCALE.get(unit, 1)


def _same(raw, written, decimals, scale):
    """raw (the number at its source) rounded to the precision the sentence writes it equals the written number."""
    try:
        v = abs(Decimal(repr(float(raw))) / Decimal(repr(scale)))
    except (TypeError, ValueError, InvalidOperation):
        return False
    return v.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP) == written


def _same_tie(raw, written, decimals, scale):
    """As _same, also accepting the lower rounding of a value that lies exactly halfway."""
    if _same(raw, written, decimals, scale):
        return True
    try:
        v = abs(Decimal(repr(float(raw))) / Decimal(repr(scale)))
    except (TypeError, ValueError, InvalidOperation):
        return False
    return v.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_DOWN) == written


STOP = set("the and for with from that this was were are its their of in on at to by as a an up down rose fell grew year quarter fiscal calendar".split())
UNIT_WORDS = {"trillion", "billion", "million", "thousand", "percent", "points", "shares"}
PERIOD = re.compile(r"\b(q[1-4]|first|second|third|fourth|january|february|march|april|may|june|july|august|september|october|"
                    r"november|december|20\d\d)\b", re.I)


NEAR = int(os.environ.get("FIGURE_NEAR", "6"))   # passages read on each side: a table keeps a number lines away from its label


def context_numbers(page, text, said):
    """The numbers of a page that stand in a passage whose neighborhood (the passage and the ones before and after it)
    shares the metric words of the sentence, and its period when the clause around the figure names one."""
    i = text.find(said)
    clause = re.split(r"[;,]|\band\b|\bwhile\b", text[max(0, i - 120):i])[-1] if i >= 0 else ""
    clause += " " + text[i:i + len(said) + 40] if i >= 0 else ""
    def metric(part):
        return {w.lower()[:5] for w in re.findall(r"[A-Za-z]{4,}", part)
                if w.lower() not in STOP and w.lower() not in UNIT_WORDS and not PERIOD.fullmatch(w)}
    words = metric(clause) | metric(text[:i] if i >= 0 else text)
    periods = {p.lower() for p in PERIOD.findall(clause)}
    parts = [p for p in re.split(r"(?<=[.!?])\s+|\n+", page or "") if p.strip()]
    out = []
    for k, passage in enumerate(parts):
        near = " ".join(parts[max(0, k - NEAR):k + NEAR + 1]).lower()
        if words and not any(w in near for w in words):
            continue
        if periods and not any(re.search(rf"(?<![a-z0-9]){p}(?![0-9])", near) or re.search(rf"(?<![0-9]){p}(?![0-9])", near)
                               for p in periods):
            continue
        out += [v for v, _ in numbers(passage)]
    return out


def raw_values(e):
    out = []
    for k in ("value", "prior_value", "yoy_pct"):
        v = e.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append(float(v))
        elif isinstance(v, list):
            out += [float(x) for x in v if isinstance(x, (int, float))]
    return out


def sentence_numbers(text):
    """The numbers of a sentence that need a figure: years and small counts (one to four) do not."""
    out = []
    for m in FIGURE.finditer(NOT_FIGURES.sub(" ", text or "")):
        v = parse_figure(m.group(0))
        if v is None:
            continue
        n, decimals, scale = v
        pct = (m.group(3) or "").lower() in ("%", "percent")
        if not pct and scale == 1 and decimals == 0 and (1900 < n < 2100 or n in (1, 2, 3, 4)):
            continue
        out.append((m.group(0).strip(), n * Decimal(repr(scale))))
    return out


def _recompute(values, written, decimals, scale):
    """One operation on two of the declared inputs (or the sum of all of them) that gives the written number."""
    found = [(v, _fmt(v)) for v in values]
    tries = [(sum(v for v, _ in found), " plus ".join(f for _, f in found))] if len(found) > 2 else []
    for (a, fa), (b, fb) in itertools.permutations(found, 2):
        tries += [(a - b, f"{fa} minus {fb}"), (a + b, f"{fa} plus {fb}")]
        if b:
            tries += [(a / b, f"{fa} / {fb}"), (a / b * 100, f"{fa} / {fb} as a percent"),
                      ((a / b - 1) * 100, f"change from {fb} to {fa} in percent")]
    return next((how for value, how in tries if _same(value, written, decimals, scale)), None)


def figure_check(claim, evidence, pages=None):
    """Code checks each figure of a claim against the one source the writer bound it to, value by value: the raw
    value the API returned, the page text WebFetch returned, or the item's statement; a figure computed from inputs
    is recomputed from those inputs only. Equality is at the precision the sentence writes ($109.42B, 16.4%, 39.4x).
    A number in the sentence with no figure fails."""
    ev, cites, pages = {e["id"]: e for e in evidence}, set(claim.get("evidence") or []), pages or {}
    text = " ".join((claim.get("text") or "").split())
    figures, recomputed = [], []
    for k, f in enumerate(claim.get("figures") or [], start=1):
        said = " ".join((f.get("text") or "").split())
        row = {"figure": k, "text": said, "evidence": f.get("evidence") or "", "inputs": f.get("inputs") or []}
        parsed = parse_figure(said)
        ids = [row["evidence"]] if row["evidence"] else row["inputs"]
        if parsed is None or said not in text:
            row.update(outcome="fail", method="binding", reason=f"{said!r} is not a number of the sentence")
        elif not ids:
            row.update(outcome="fail", method="binding", reason=f"{said} names no evidence")
        elif [i for i in ids if i not in ev]:
            row.update(outcome="fail", method="binding", reason=f"{said}: no evidence {', '.join(i for i in ids if i not in ev)}")
        elif [i for i in ids if i not in cites]:
            row.update(outcome="fail", method="binding",
                       reason=f"{said} comes from {', '.join(i for i in ids if i not in cites)}, which the claim does not cite")
        elif row["evidence"]:
            e = ev[row["evidence"]]
            page = pages.get(e.get("url")) if e.get("kind") in ("web", "news") else None
            # an item from a tool or code proves a figure with its value, its declared inputs, or the statement code
            # wrote from them; a page or a finding proves it only in a passage that shares the metric and period words
            by_key = {x.get("key"): x for x in evidence if x.get("key")}
            keys = e.get("derived_from") or []
            if isinstance(keys, str):
                try:
                    keys = ast.literal_eval(keys)
                except (ValueError, SyntaxError):
                    keys = []
            inputs = [v for k_ in keys if k_ in by_key for v in raw_values(by_key[k_])]
            tries = [("value match", "the value the source or its inputs returned", raw_values(e) + inputs),
                     ("page match", "the page text WebFetch returned", context_numbers(page, text, said) if page else []),
                     ("statement match", "the statement of the evidence",
                      [v for v, _ in numbers(e.get("statement"))] if raw_values(e) else context_numbers(e.get("statement"), text, said))]
            # a figure can be a range ("44% to 45%"): each of its numbers must be in the source
            hits, missing = [], []
            for m in FIGURE.finditer(said):
                p = parse_figure(m.group(0))
                hit = next(((meth, where, v) for meth, where, vs in tries for v in vs if _same_tie(v, *p)), None)
                if hit is None and (m.group(3) or "").lower() in ("%", "percent"):
                    # a share the source keeps as a fraction (0.124) written as a percent (12.4%)
                    hit = next((("value match", "the value the source returned, as a percent", v)
                                for v in raw_values(e) if _same(v * 100, *p)), None)
                if hit:
                    hits.append((m.group(0).strip(), hit))
                else:
                    missing.append(m.group(0).strip())
            if not missing:
                # the weakest source any of its numbers matched names the method
                order = ["value match", "page match", "statement match"]
                method = max((h[0] for _, h in hits), key=order.index)
                if method == "statement match" and page:
                    # the observed-source rule: a figure of a finding whose page was fetched must stand on that page
                    row.update(outcome="fail", method="observed source", reason=f"{said} matches only the statement of "
                               f"{row['evidence']}; the page fetched for it does not give it with the metric and period of the sentence")
                else:
                    row.update(outcome="pass", method=method, reason="; ".join(
                        f"{t} = {_fmt(h[2])}, {h[1]}" for t, h in hits) + f" ({row['evidence']})")
            else:
                row.update(outcome="fail", method="value match", reason=f"{', '.join(missing)} is not in {row['evidence']}")
        else:
            values = []
            for i in row["inputs"]:
                # a structured item is its raw values (a 52-week range is two); a finding is the numbers its
                # statement gives (one finding can hold both operands, as "$54,770 million on $109,417 million")
                values += raw_values(ev[i]) or [v for v, _ in numbers(NOT_FIGURES.sub(" ", ev[i].get("statement") or ""))][:8]
            how = _recompute(values, *parsed)
            if how:
                recomputed.append(f"{said} = {how}")
                row.update(outcome="pass", method="recomputation", reason=f"{said} = {how} ({', '.join(row['inputs'])})")
            else:
                row.update(outcome="fail", method="recomputation",
                           reason=f"no single operation on {', '.join(row['inputs'])} gives {said}")
        figures.append(row)
    bound = {p[0] * Decimal(repr(p[2])) for f in figures for m in FIGURE.finditer(f["text"])
             if (p := parse_figure(m.group(0)))}
    for k, (said, n) in enumerate([s for s in sentence_numbers(text) if s[1] not in bound], start=1):
        figures.append({"figure": f"u{k}", "text": said, "evidence": "", "inputs": [], "outcome": "fail",
                        "method": "binding", "reason": f"{said} is in the sentence but the writer bound it to no source"})
    failed = [f for f in figures if f["outcome"] == "fail"]
    if failed:
        reason = "; ".join(f["reason"] for f in failed[:4])
    elif figures:
        counts = {}
        for f in figures:
            counts[f["method"]] = counts.get(f["method"], 0) + 1
        reason = "every figure matches its source (" + ", ".join(f"{n} {m}" for m, n in counts.items()) + ")"
    else:
        reason = "no figures"
    return {"claim_id": claim["id"], "outcome": "fail" if failed else "pass", "reason": reason,
            "recomputed": recomputed, "figures": figures}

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
    "with 'to' (9 to 11%) and separate clauses with commas, colons, or periods. "
    "List every number of a sentence in figures, written exactly as in the sentence (\"$109.42B\", \"16.4%\", "
    "\"39.4x\"), with the one evidence id it is copied from, or, for a number you computed, the evidence ids of its "
    "inputs and no evidence. Dates, years, quarters, and form names are not figures. Code checks every figure "
    "against its source at the precision you write it, so round only as the source allows. "
    "Name every return by its measure (price change, NAV total return, index return), its start and end dates, and "
    "whether distributions are included when the evidence says so; never compare or combine two returns of different "
    "measures or dates as if they were the same. For a fund or ETF, the section Cash flow and balance sheet holds net "
    "assets, NAV per share, expenses, and holder flows (it is shown as Fund assets and flows); a change in net assets "
    "between two dates mixes market moves and holder flows, so never present it as inflows or outflows. When a "
    "sentence states a cause or a motive (investors rotate, returns depend on), say whether a cited source states it "
    "(according to) or it is your reading (which suggests), and type it assessment or outlook.")

FUND_CLASSES = {"etf", "fund", "mutualfund", "mutual fund"}


def section_heading(heading, subject):
    """The heading a reader sees: a fund has no company cash flow statement, so its section is named for what it holds."""
    if heading == "Cash flow and balance sheet" and str((subject or {}).get("asset_class") or "").lower() in FUND_CLASSES:
        return "Fund assets and flows"
    return heading


VERIFIER_SYSTEM = (
    "You verify claims in an equity note. Judge each claim only against the evidence it cites. "
    "A sentence with several statements is supported only when every statement is; when one part (a cause, a "
    "comparison, a date) is not established, it is at most partially_supported. A return compared with another must "
    "use the same measure and dates, or say how they differ. "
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

VERIFIER_GRAPH = (
    " The run's PROV-VOC provenance graph is open to you through graph_node (nodes: their types, value, and edges; "
    "many per call) and graph_ancestors (everything a node depends on). Each claim and each evidence item is given "
    "with its node id. Before your verdicts, read with graph_node the cited evidence of every claim that cites a "
    "research finding (ids starting with R) and of every claim whose figure check failed; ask for them together. "
    "From there follow the graph where doubt is left: the tool call or model call that generated an item, the API "
    "or page behind it (a page node's value is the text WebFetch returned), when it was fetched, what a computed "
    "item was computed from, and what an earlier draft of the claim said. A derivation knownBy \"declared\" is what "
    "an agent said it used; settle a fact only on what a tool, an API, or a fetched page returned. Code has already "
    "checked every figure of each claim against its source, and its result is given with the claim: judge meaning, "
    "period, and subject, and do not repeat its arithmetic. List in relied_on the node ids your verdict rests on.")


def cited_text(claim, cited):
    return f"{claim['id']} ({claim.get('type')}): {claim['text']}\nCited evidence:\n" + "\n".join(
        f"  {i}: {cited[i]['statement']} (source: {cited[i].get('source')}, {cited[i].get('as_of')}, "
        f"{cited[i].get('url')})" if i in cited else f"  {i}: no such evidence" for i in claim.get("evidence", []))


def verify_text(claim, cited, check, draft):
    """What the graph-reading verifier gets for one claim: the cited text, the node ids to start from, and code's
    result for each figure."""
    figures = "\n".join(f"  figure {f['text']}: {f['outcome']}, {f['method']}: {f['reason']}"
                        for f in check.get("figures") or []) or "  (no figures)"
    nodes = ", ".join(f"{i} = run:entity/evidence-{i}" for i in claim.get("evidence", []) if i in cited)
    return (f"{cited_text(claim, cited)}\nNode ids: claim = run:entity/claim-d{draft}-{claim['id']}"
            f"{', ' + nodes if nodes else ''}\nCode's figure check:\n{figures}")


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
                                f"(Google ADK research team)", "by": "research_team", "found_by": by,
                      "subject": f.get("about")})
    return items

SOURCE_FIELDS = ("id", "title", "display", "statement", "source", "url", "api_url", "as_of", "fetched_at", "kind",
                 "concept", "form", "accession", "filed", "period", "by", "tool", "publisher", "found_by", "subject")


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
                       "figure_checks": n.get("figures") or [],
                       "cites": [num[i] for i in c.get("evidence", []) if i in num]})
    sections = [{"heading": section_heading(h, state.get("subject")), "claims": [c["id"] for c in claims if c.get("section") == h]}
                for h in SECTIONS]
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
            "claims": claims, "sources": sources, "verified": len(kept), "total": len(claims), "by_type": by_type, "subject": state.get("subject"),
            "drafts": state.get("drafts"), "research_rounds": state.get("research_rounds", 0),
            "generated_at": datetime.now(timezone.utc).isoformat(), "provider": state.get("provider") or (state.get("run") or {}).get("provider")}
