"""Data the analysts' tools read, with the exact origin of every value.

Each evidence item carries a short human title, a formatted value, and its lineage: the source, the exact place
the value was read (XBRL concept, frame, form, accession, filing date, the filing's primary document, the API URL),
and when it was fetched. Computed items (margins, trailing sums, free cash flow, Altman Z'', market cap, P/E) are
returned together with the items they were computed from and name them in `derived_from`, so the record can follow
any number back to the filing or price series it came from. Numbers are computed here, never by a model.
"""

import json
import logging
import math
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)
SEC_UA = os.environ.get("SEC_USER_AGENT", "PROV-Verify research (your-email@example.org)")
CACHE = Path(os.environ.get("LAB_STATE", "/data/state")) / "cache"
QUARTER = re.compile(r"^CY(\d{4})Q(\d)$")
INSTANT = re.compile(r"^CY(\d{4})Q(\d)I$")
YEAR = re.compile(r"^CY(\d{4})$")
XBRL_SOURCE = "SEC EDGAR, XBRL company facts"
STALE_DAYS = 550

# metric: (label, concepts, kind of period)
CONCEPTS = {
    "revenue": ("Revenue", ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                            "RevenueFromContractWithCustomerIncludingAssessedTax", "RevenuesNetOfInterestExpense"],
                "quarter"),
    "cost_of_revenue": ("Cost of revenue", ["CostOfGoodsAndServicesSold", "CostOfRevenue"], "quarter"),
    "gross_profit": ("Gross profit", ["GrossProfit"], "quarter"),
    "rd": ("Research and development", ["ResearchAndDevelopmentExpense"], "quarter"),
    "operating_income": ("Operating income", ["OperatingIncomeLoss"], "quarter"),
    "net_income": ("Net income", ["NetIncomeLoss", "ProfitLoss"], "quarter"),
    "eps_diluted": ("Diluted EPS", ["EarningsPerShareDiluted"], "quarter"),
    "operating_cash_flow": ("Operating cash flow", ["NetCashProvidedByUsedInOperatingActivities"], "year"),
    "capex": ("Capital expenditure", ["PaymentsToAcquirePropertyPlantAndEquipment"], "year"),
    "dividends": ("Dividends paid", ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"], "year"),
    "cash": ("Cash and equivalents", ["CashAndCashEquivalentsAtCarryingValue"], "instant"),
    "assets": ("Total assets", ["Assets"], "instant"),
    "liabilities": ("Total liabilities", ["Liabilities"], "instant"),
    "current_assets": ("Current assets", ["AssetsCurrent"], "instant"),
    "current_liabilities": ("Current liabilities", ["LiabilitiesCurrent"], "instant"),
    "retained_earnings": ("Retained earnings", ["RetainedEarningsAccumulatedDeficit"], "instant"),
    "equity": ("Stockholders' equity", ["StockholdersEquity",
                                         "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
               "instant"),
    "long_term_debt": ("Long-term debt", ["LongTermDebtNoncurrent", "LongTermDebt"], "instant"),
}


def _quarter_end(i):
    # i = year * 4 + quarter - 1, calendar quarters
    y, q = divmod(i, 4)
    return date(y, 12, 31) if q == 3 else date(y, q * 3 + 4, 1) - timedelta(days=1)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _get(url, ttl=86400, name=None):
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / (name or re.sub(r"[^A-Za-z0-9]+", "_", url)[-120:])
    if path.exists() and time.time() - path.stat().st_mtime < ttl:
        fetched = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
        return json.loads(path.read_text()), fetched
    for attempt in range(3):
        r = httpx.get(url, headers={"User-Agent": SEC_UA}, timeout=40, follow_redirects=True)
        if r.status_code == 429 and attempt < 2:
            time.sleep(2 * (attempt + 1))
            continue
        r.raise_for_status()
        path.write_text(r.text)
        logger.info("fetched %s (%d bytes)", url, len(r.text))
        return r.json(), now()


def cik(ticker):
    rows, _ = _get("https://www.sec.gov/files/company_tickers.json", name="company_tickers.json")
    t = ticker.upper().replace(".", "-")
    for row in rows.values():
        if row["ticker"].upper() == t:
            return str(row["cik_str"]).zfill(10), row["title"]
    raise ValueError(f"{ticker} is not an SEC registrant")


GENERIC = {"inc", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "the", "class", "holdings", "group",
           "sa", "nv", "ag", "se", "lp", "llc", "trust", "fund", "etf", "usd", "and"}


def _tokens(name):
    return [w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if w not in GENERIC]


def same_entity(a, b):
    """Whether two names denote the same entity: the same first distinctive word, or one name's words inside the
    other's (Apple Inc. and APPLE INC; Grayscale Ethereum Mini Trust ETF and Ethan Allen Interiors are not)."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    return ta[0] == tb[0] or set(ta) <= set(tb) or set(tb) <= set(ta)


def candidates(ticker):
    """Every instrument the symbol can name, found by code: Yahoo's search and exact quote, the crypto pair, and the
    SEC registrant with that ticker. The instrument resolver chooses among these and only these."""
    import yfinance as yf
    t = ticker.upper()
    found, seen = [], set()

    def add(symbol, name, kind, exchange, via, currency=None):
        if symbol and symbol not in seen and name:
            seen.add(symbol)
            found.append({"symbol": symbol, "name": name, "asset_class": (kind or "").lower(), "exchange": exchange,
                          "currency": currency, "found_by": via,
                          "url": f"https://finance.yahoo.com/quote/{symbol}"})
    for sym in (t, f"{t}-USD") if "-" not in t and "=" not in t and "^" not in t else (t,):
        try:
            info = yf.Ticker(sym).get_info() or {}
            add(sym, info.get("longName") or info.get("shortName"), info.get("quoteType"), info.get("exchange"),
                "Yahoo Finance quote", info.get("currency"))
        except Exception as exc:
            logger.info("no Yahoo quote for %s: %s", sym, exc)
    try:
        for q in yf.Search(t, max_results=8).quotes:
            add(q.get("symbol"), q.get("longname") or q.get("shortname"), q.get("quoteType"),
                q.get("exchDisp") or q.get("exchange"), "Yahoo Finance search")
    except Exception as exc:
        logger.info("Yahoo search for %s failed: %s", t, exc)
    sec = None
    try:
        cik_, title = cik(t)
        sec = {"cik": cik_, "name": title, "url": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik_}"}
    except ValueError:
        pass
    for c in found:
        c["same_entity_as_sec"] = bool(sec) and c["symbol"] == t and same_entity(c["name"], sec["name"])
    logger.info("candidates for %s: %d instruments, SEC %s", t, len(found), sec and sec["name"])
    return {"ticker": t, "instruments": found[:10], "sec": sec, "fetched_at": now()}


def search_candidates(query, found):
    """Add to found the instruments Yahoo's search returns for free text, such as a person's note that names what the
    symbol should have meant ("Ethan Allen the furniture company")."""
    import yfinance as yf
    have = {c["symbol"] for c in found["instruments"]}
    try:
        quotes = yf.Search(query, max_results=6).quotes
    except Exception as exc:
        logger.info("Yahoo search for the note failed: %s", exc)
        return found
    for q in quotes:
        name = q.get("longname") or q.get("shortname")
        if q.get("symbol") and name and q["symbol"] not in have:
            have.add(q["symbol"])
            found["instruments"].append({"symbol": q["symbol"], "name": name, "asset_class": (q.get("quoteType") or "").lower(),
                                         "exchange": q.get("exchDisp") or q.get("exchange"), "currency": None,
                                         "found_by": "Yahoo Finance search for the person's note",
                                         "url": f"https://finance.yahoo.com/quote/{q['symbol']}", "same_entity_as_sec": False})
    return found


def _documents(cik_):
    sub, _ = _get(f"https://data.sec.gov/submissions/CIK{cik_}.json", ttl=21600)
    recent = sub.get("filings", {}).get("recent", {})
    return {a: d for a, d in zip(recent.get("accessionNumber", []), recent.get("primaryDocument", []))}, recent


def document_url(cik_, accn, docs):
    base = f"https://www.sec.gov/Archives/edgar/data/{int(cik_)}/{accn.replace('-', '')}/"
    return base + docs[accn] if accn in docs else base


def money(value, unit):
    if unit == "USD/shares":
        return f"${value:,.2f}"
    if unit == "shares":
        return f"{value / 1e9:,.3f}B shares" if abs(value) >= 1e9 else f"{value / 1e6:,.1f}M shares"
    if unit == "%":
        return f"{value:.1f}%"
    if unit in ("ratio", "score", "x"):
        return f"{value:.2f}" + ("x" if unit == "x" else "")
    if abs(value) >= 1e9:
        return f"${value / 1e9:,.2f}B"
    if abs(value) >= 1e6:
        return f"${value / 1e6:,.1f}M"
    return f"${value:,.2f}"


def period_name(frame):
    m = QUARTER.match(frame) or INSTANT.match(frame)
    if m:
        # SEC frames are calendar periods, which differ from a company's fiscal quarters
        return f"calendar Q{m.group(2)} {m.group(1)}" + (" (end)" if frame.endswith("I") else "")
    m = YEAR.match(frame)
    return f"fiscal year ending in {m.group(1)}" if m else frame


def _series(facts, key):
    gaap = facts.get("facts", {}).get("us-gaap", {})
    best = None
    for concept in CONCEPTS[key][1]:
        if concept not in gaap:
            continue
        units = gaap[concept]["units"]
        unit = "USD/shares" if "USD/shares" in units else "USD" if "USD" in units else next(iter(units))
        rows = sorted([r for r in units[unit] if r.get("frame")], key=lambda r: r["end"])
        if rows and (best is None or rows[-1]["end"] > best[2][-1]["end"]):
            best = (concept, unit, rows)
    # a concept the company stopped reporting is history, never the current value
    if best and date.fromisoformat(best[2][-1]["end"]) < date.today() - timedelta(days=STALE_DAYS):
        logger.info("dropping stale series %s %s (last period %s)", key, best[0], best[2][-1]["end"])
        return None
    return best


def _fact_item(key, row, concept, unit, cik_, title, docs, api, fetched, label=None):
    label = label or CONCEPTS[key][0]
    return {
        "key": f"{key}@{row['frame']}", "kind": "filing", "metric": key, "label": label,
        "title": f"{label}, {period_name(row['frame'])}", "value": row["val"], "unit": unit,
        "display": money(row["val"], unit), "period": row["frame"], "period_end": row["end"],
        "form": row["form"], "filed": row["filed"], "accession": row["accn"], "concept": f"us-gaap:{concept}",
        "source": XBRL_SOURCE, "url": document_url(cik_, row["accn"], docs), "api_url": api, "fetched_at": fetched,
        "as_of": row["filed"],
        "statement": f"{title} {label.lower()} for {period_name(row['frame'])} (period ending {row['end']}) was "
                     f"{money(row['val'], unit)}, as reported in its {row['form']} filed {row['filed']}.",
    }


def _computed(key, label, value, unit, period, derived, statement, as_of):
    return {"key": f"{key}@{period}", "kind": "computed", "metric": key, "label": label,
            "title": f"{label}, {period_name(period) if period.startswith('CY') else period}", "value": value,
            "unit": unit, "display": money(value, unit), "period": period, "derived_from": derived,
            "source": "computed by lab from the items it names", "as_of": as_of, "fetched_at": now(),
            "statement": statement}


def _load(ticker):
    cik_, title = cik(ticker)
    return _load_cik(cik_, title)


def _load_cik(cik_, title):
    api = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik_}.json"
    facts, fetched = _get(api)
    docs, recent = _documents(cik_)
    return cik_, title, facts, fetched, api, docs, recent


def xbrl_evidence(ticker):
    """Latest values from the company's own XBRL filings with the year-ago values, plus margins, trailing
    twelve-month sums, and free cash flow computed from them."""
    cik_, title, facts, fetched, api, docs, _ = _load(ticker)
    items, latest_q = [], {}
    for key, (label, _, kind) in CONCEPTS.items():
        found = _series(facts, key)
        if not found:
            continue
        concept, unit, rows = found
        pattern = {"quarter": QUARTER, "instant": INSTANT, "year": YEAR}[kind]
        periodic = [r for r in rows if pattern.match(r["frame"])]
        if not periodic:
            continue
        last = periodic[-1]
        y = pattern.match(last["frame"]).group(1)
        prior = next((r for r in periodic if r["frame"] == last["frame"].replace(y, str(int(y) - 1), 1)), None)
        item = _fact_item(key, last, concept, unit, cik_, title, docs, api, fetched)
        items.append(item)
        if prior:
            p = _fact_item(key, prior, concept, unit, cik_, title, docs, api, fetched)
            items.append(p)
            if prior["val"]:
                growth = (last["val"] - prior["val"]) / abs(prior["val"]) * 100
                items.append(_computed(f"{key}_yoy", f"{label} change from a year earlier", round(growth, 2), "%",
                                       last["frame"], [item["key"], p["key"]],
                                       f"{label} changed {growth:+.1f}% from {period_name(prior['frame'])} "
                                       f"({money(prior['val'], unit)}) to {period_name(last['frame'])} "
                                       f"({money(last['val'], unit)}).", last["filed"]))
        if kind == "quarter":
            latest_q[key] = (item, periodic)
    # margins of the latest quarter
    rev = latest_q.get("revenue")
    for key, name in (("gross_profit", "Gross margin"), ("operating_income", "Operating margin"),
                      ("net_income", "Net margin")):
        part = latest_q.get(key)
        if rev and part and part[0]["period"] == rev[0]["period"] and rev[0]["value"]:
            m = part[0]["value"] / rev[0]["value"] * 100
            items.append(_computed(key.replace("_income", "") + "_margin", name, round(m, 2), "%", rev[0]["period"],
                                   [part[0]["key"], rev[0]["key"]],
                                   f"{name} for {period_name(rev[0]['period'])} was {m:.1f}% "
                                   f"({part[0]['display']} of {rev[0]['display']} revenue).", rev[0]["as_of"]))
    # trailing twelve months: only from four consecutive quarters. A fiscal fourth quarter reported only inside the
    # annual 10-K has no quarterly frame; then the latest fiscal year from the 10-K stands in, labeled as such.
    for key in ("revenue", "net_income", "eps_diluted", "operating_income"):
        if key not in latest_q:
            continue
        concept, _, all_rows = _series(facts, key)
        unit = latest_q[key][0]["unit"]
        qidx = lambda f: int(QUARTER.match(f).group(1)) * 4 + int(QUARTER.match(f).group(2)) - 1
        by_index = {qidx(r["frame"]): r for r in latest_q[key][1]}
        last_i = qidx(latest_q[key][0]["period"])
        window = list(range(last_i - 3, last_i + 1))
        derived_q = []
        for i in window:
            if i in by_index:
                continue
            # a fiscal fourth quarter: the 10-K's annual value minus the three quarters of that fiscal year
            q_end = _quarter_end(i)
            year = next((a for a in all_rows if YEAR.match(a["frame"]) and a["form"].startswith("10-K") and a.get("start")
                         and abs((date.fromisoformat(a["end"]) - q_end).days) <= 45), None)
            if not year:
                continue
            three = [r for j, r in by_index.items() if r.get("start", "") >= year["start"] and r["end"] <= year["end"]]
            if len(three) != 3:
                continue
            a = _fact_item(key, year, concept, unit, cik_, title, docs, api, fetched)
            parts = [_fact_item(key, r, concept, unit, cik_, title, docs, api, fetched) for r in three]
            frame = f"CY{i // 4}Q{i % 4 + 1}"
            value = year["val"] - sum(r["val"] for r in three)
            label = CONCEPTS[key][0]
            note = " (approximate for per-share values, since share counts change within the year)" \
                if unit == "USD/shares" else ""
            d = _computed(key, f"{label} (derived)", round(value, 4), unit, frame, [a["key"]] + [p["key"] for p in parts],
                          f"{label} for {period_name(frame)} is {money(value, unit)}: the fiscal-year value in the "
                          f"{year['form']} filed {year['filed']} ({a['display']}) minus the three quarters reported "
                          f"in 10-Qs{note}.", year["filed"])
            d["key"] = f"{key}@{frame}"
            items.extend([a] + parts + [d])
            by_index[i] = {"frame": frame, "val": value, "end": year["end"], "filed": year["filed"], "_item": d}
            derived_q.append(i)
        quarters = [by_index[i] for i in window if i in by_index]
        consecutive = len(quarters) == 4
        if not consecutive:
            annual = [r for r in _series(facts, key)[2] if YEAR.match(r["frame"]) and r["form"].startswith("10-K")
                      and date.fromisoformat(r["end"]) >= date.today() - timedelta(days=STALE_DAYS)]
            if annual:
                a = _fact_item(key, annual[-1], concept, unit, cik_, title, docs, api, fetched)
                a["title"] = f"{CONCEPTS[key][0]}, latest fiscal year ({period_name(annual[-1]['frame'])})"
                a["key"] = f"{key}_fy"
                a["metric"] = f"{key}_fy"
                a["statement"] += " This is the latest full fiscal year, used because the last four quarters " \
                                  "are not all reported as quarters."
                items.append(a)
            continue
        if consecutive:
            q_items = [q["_item"] if "_item" in q else _fact_item(key, q, concept, unit, cik_, title, docs, api, fetched)
                       for q in quarters]
            for qi in q_items[:-1]:
                items.append(qi)
            total = sum(q["val"] for q in quarters)
            label = CONCEPTS[key][0]
            items.append(_computed(f"{key}_ttm", f"{label}, trailing twelve months", total, unit,
                                   f"4 quarters to {quarters[-1]['end']}", [qi["key"] for qi in q_items],
                                   f"{label} over the four quarters to {quarters[-1]['end']} "
                                   f"({', '.join(period_name(q['frame']) for q in quarters)}) was "
                                   f"{money(total, unit)}.", quarters[-1]["filed"]))
    # free cash flow of the latest year with both inputs
    ocf, capex = _series(facts, "operating_cash_flow"), _series(facts, "capex")
    if ocf and capex:
        years_o = {r["frame"]: r for r in ocf[2] if YEAR.match(r["frame"])}
        years_c = {r["frame"]: r for r in capex[2] if YEAR.match(r["frame"])}
        common = sorted(set(years_o) & set(years_c))
        if common:
            fy = common[-1]
            o = _fact_item("operating_cash_flow", years_o[fy], ocf[0], "USD", cik_, title, docs, api, fetched)
            c = _fact_item("capex", years_c[fy], capex[0], "USD", cik_, title, docs, api, fetched)
            fcf = o["value"] - c["value"]
            items += [o, c, _computed("free_cash_flow", "Free cash flow", fcf, "USD", fy, [o["key"], c["key"]],
                                      f"Free cash flow for {period_name(fy)} was {money(fcf, 'USD')} (operating cash "
                                      f"flow {o['display']} minus capital expenditure {c['display']}).", o["as_of"])]
    shares = facts.get("facts", {}).get("dei", {}).get("EntityCommonStockSharesOutstanding", {}).get(
        "units", {}).get("shares", [])
    if shares:
        s = sorted(shares, key=lambda r: r["end"])[-1]
        items.append({"key": "shares_outstanding", "kind": "filing", "metric": "shares_outstanding",
                      "label": "Shares outstanding", "title": f"Shares outstanding on {s['end']}", "value": s["val"],
                      "unit": "shares", "display": money(s["val"], "shares"), "period": s["end"], "period_end": s["end"],
                      "form": s["form"],
                      "filed": s["filed"], "accession": s["accn"], "concept": "dei:EntityCommonStockSharesOutstanding",
                      "source": XBRL_SOURCE, "url": document_url(cik_, s["accn"], docs), "api_url": api,
                      "fetched_at": fetched, "as_of": s["filed"],
                      "statement": f"{title} had {money(s['val'], 'shares')} outstanding on {s['end']}, per the cover "
                                   f"of its {s['form']} filed {s['filed']}."})
    unique = {}
    for it in items:
        unique.setdefault(it["key"], it)
    for e in unique.values():
        e.setdefault("subject", title)
    return {"ticker": ticker.upper(), "company": title, "cik": cik_, "evidence": list(unique.values())}


def recent_filings(ticker, limit=8):
    cik_, title, _, fetched, _, docs, recent = _load(ticker)
    out = []
    for i, form in enumerate(recent.get("form", [])):
        if form not in ("10-K", "10-Q", "8-K", "10-K/A", "10-Q/A", "DEF 14A"):
            continue
        accn = recent["accessionNumber"][i]
        items = recent.get("items", [""] * (i + 1))[i]
        out.append({"key": f"filing@{accn}", "kind": "filing", "metric": "filing", "label": f"{form} filing",
                    "title": f"{form} filed {recent['filingDate'][i]}" + (f" (items {items})" if items else ""),
                    "form": form, "filed": recent["filingDate"][i], "accession": accn,
                    "period": recent.get("reportDate", [None] * (i + 1))[i], "source": "SEC EDGAR, filing index",
                    "url": document_url(cik_, accn, docs), "api_url": f"https://data.sec.gov/submissions/CIK{cik_}.json",
                    "fetched_at": fetched, "as_of": recent["filingDate"][i], "items": items, "subject": title,
                    "statement": f"{title} filed a {form} on {recent['filingDate'][i]}"
                                 + (f" covering items {items}" if items else "") + "."})
        if len(out) >= limit:
            break
    return {"ticker": ticker.upper(), "company": title, "filings": out}


def altman(ticker):
    """Altman Z'' (1995, non-manufacturers) from the latest XBRL balance sheet and four quarters of operating income,
    returned with every input it used."""
    x = xbrl_evidence(ticker)["evidence"]
    latest = {}
    for e in x:
        if e["kind"] == "filing" and e["metric"] in CONCEPTS and e["metric"] not in latest:
            latest[e["metric"]] = e
    ebit = next((e for e in x if e["metric"] in ("operating_income_ttm", "operating_income_fy")), None)
    need = ["current_assets", "current_liabilities", "assets", "retained_earnings", "equity", "liabilities"]
    missing = [k for k in need if k not in latest] + ([] if ebit else ["operating_income_ttm"])
    if missing:
        return {"ticker": ticker.upper(), "error": f"missing XBRL inputs: {missing}", "evidence": []}
    ta = latest["assets"]["value"]
    parts = {"working capital / assets": (latest["current_assets"]["value"] - latest["current_liabilities"]["value"]) / ta,
             "retained earnings / assets": latest["retained_earnings"]["value"] / ta,
             "operating income (12 months) / assets": ebit["value"] / ta,
             "equity / liabilities": latest["equity"]["value"] / latest["liabilities"]["value"]}
    weights = [6.56, 3.26, 6.72, 1.05]
    z = sum(w * v for w, v in zip(weights, parts.values()))
    zone = "safe" if z > 2.6 else "grey" if z >= 1.1 else "distress"
    inputs = [latest[k] for k in need] + [ebit] + [e for e in x if e["key"] in ebit.get("derived_from", [])]
    period = latest["assets"]["period"]
    z_item = _computed("altman_z2", "Altman Z'' score", round(z, 3), "score", period, [i["key"] for i in inputs[:7]],
                       f"Altman Z'' from the {period_name(period)} balance sheet and twelve months of operating income "
                       f"is {z:.2f}, in the {zone} zone (above 2.6 safe, 1.1 to 2.6 grey, below 1.1 distress). "
                       f"Components: " + ", ".join(f"{k} {v:.3f}" for k, v in parts.items()) + ".",
                       latest["assets"]["filed"])
    z_item["zone"] = zone
    z_item["subject"] = inputs[0].get("subject")
    z_item["source"] = "computed by lab (Altman 1995, Z'' for non-manufacturers) from the items it names"
    return {"ticker": ticker.upper(), "evidence": inputs + [z_item]}


def market(ticker, sec_ticker=None, subject=None):
    """Last close, one-year return, 52-week range, 30-day volatility, and, only when the instrument is the SEC
    registrant sec_ticker names, market cap and trailing P/E from its filings. Each item names its subject."""
    import yfinance as yf
    t = ticker.upper()
    fetched = now()
    hist = yf.Ticker(t).history(period="1y", auto_adjust=False)
    if hist is None or hist.empty:
        return {"ticker": t, "error": "no price history", "evidence": []}
    closes = hist["Close"].dropna()
    first_day, last_day = closes.index[0].date().isoformat(), closes.index[-1].date().isoformat()
    last, first = float(closes.iloc[-1]), float(closes.iloc[0])
    rets = closes.pct_change().dropna()
    url = f"https://finance.yahoo.com/quote/{t}/history"
    src = f"Yahoo Finance daily prices via yfinance {yf.__version__} ({len(closes)} trading days, {first_day} to {last_day})"

    def item(key, label, value, unit, period, statement, derived=None, display=None):
        return {"key": f"{key}@{period}", "kind": "market", "metric": key, "label": label, "title": f"{label}, {period}",
                "value": value, "unit": unit, "display": display or money(value, unit), "period": period,
                "source": src, "url": url, "fetched_at": fetched, "as_of": last_day, "statement": statement,
                "subject": subject or t,
                **({"derived_from": derived} if derived else {})}
    close = item("last_close", "Close", round(last, 2), "USD/shares", last_day, f"{t} closed at ${last:,.2f} on {last_day}.")
    start = item("first_close", "Close", round(first, 2), "USD/shares", first_day,
                 f"{t} closed at ${first:,.2f} on {first_day}.")
    ev = [close, start,
          item("return_1y", "One-year price change", round((last / first - 1) * 100, 2), "%", last_day,
               f"{t} moved {(last / first - 1) * 100:+.1f}% from ${first:,.2f} on {first_day} to ${last:,.2f} on "
               f"{last_day}.", [close["key"], start["key"]]),
          item("range_52w", "52-week range", [round(float(hist['Low'].min()), 2), round(float(hist['High'].max()), 2)],
               "USD", last_day, f"{t}'s 52-week range to {last_day} was ${float(hist['Low'].min()):,.2f} to "
                                f"${float(hist['High'].max()):,.2f}.",
               display=f"${float(hist['Low'].min()):,.2f} to ${float(hist['High'].max()):,.2f}")]
    if len(rets) >= 30:
        vol = float(rets.iloc[-30:].std() * math.sqrt(252) * 100)
        ev.append(item("volatility_30d", "30-day volatility (annualized)", round(vol, 1), "%", last_day,
                       f"{t}'s annualized volatility over the 30 trading days to {last_day} was {vol:.1f}%."))
    x = []
    if sec_ticker:
        try:
            x = xbrl_evidence(sec_ticker)["evidence"]
        except Exception as exc:
            logger.warning("no XBRL for valuation of %s: %s", sec_ticker, exc)
    shares = next((e for e in x if e["metric"] == "shares_outstanding"), None)
    eps = next((e for e in x if e["metric"] in ("eps_diluted_ttm", "eps_diluted_fy")), None)
    if shares:
        cap = shares["value"] * last
        ev += [shares, item("market_cap", "Market capitalization", cap, "USD", last_day,
                            f"Market capitalization on {last_day} was {money(cap, 'USD')} ({shares['display']} at "
                            f"${last:,.2f}).", [shares["key"], close["key"]])]
    if eps and eps["value"] > 0:
        pe = last / eps["value"]
        basis = "trailing twelve-month" if eps["metric"].endswith("_ttm") else "latest fiscal-year"
        ev += [e for e in x if e["key"] in eps.get("derived_from", [])] + [eps, item(
            "pe", f"Price to earnings ({basis} EPS)", round(pe, 2), "x", last_day,
            f"Price to {basis} diluted EPS on {last_day} was {pe:.1f}x (${last:,.2f} / {eps['display']}).",
            [close["key"], eps["key"]])]
    return {"ticker": t, "evidence": ev}
