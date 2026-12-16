"""The message contract between the ADK workflow and the LangGraph filings desk, and the checks code runs when an
answer arrives, before anything in it reaches the writer.

Request (ADK to desk, schema lab.desk.request/1): request_id, run, ticker, as_of (the request date), max_age_days,
requester, focus, fault. Answer (desk to ADK, schema lab.desk.answer/1): the request it answers (request_id, run,
ticker), the evidence items, the desk's notes.

Checks, each recorded as one pai:Check by the application:
  message      the answer is JSON in the answer schema
  match        the answer names the request it answers: same request id, run, and ticker
  duplicate    an answer to a request already answered is ignored (the first answer is kept)
  contract     each item has its required fields with their types
  asset        each item is about the instrument asked for
  unit         money is in the instrument's currency; every unit is one the desk may send
  period       each dated item lies in the window asked for (as_of minus max_age_days to as_of)
  inputs       a computed item's inputs share one unit and comparable periods
An item that fails contract, asset, unit, period, or inputs is set aside and never reaches the writer; the check names
it. A failed message, match, or duplicate check sets the whole answer aside. Checks state what the record can show: an
item the desk never sent cannot be checked, and a timeout is recorded as no answer, not as a wrong one.
"""

import json
import re
import uuid
from datetime import date, timedelta

from shared import data

REQUEST = "lab.desk.request/1"
ANSWER = "lab.desk.answer/1"
# the latest value of a series may be up to 550 days old (data.py drops older series); its year-ago comparison is one
# year older again. The first fault runs (16/11) set aside 8 genuine year-ago items under a 550-day window.
MAX_AGE_DAYS = 550 + 366
REQUIRED = {
    # a fact read from XBRL
    "fact": {"id": str, "key": str, "kind": str, "metric": str, "value": (int, float), "unit": str, "period": str,
             "period_end": str, "subject": str, "statement": str, "source": str},
    # an entry of the filing index (no value; its period can be a meeting date after the filing)
    "filing": {"id": str, "key": str, "kind": str, "form": str, "filed": str, "subject": str, "statement": str,
               "source": str},
    "computed": {"id": str, "key": str, "kind": str, "metric": str, "value": (int, float), "unit": str, "period": str,
                 "statement": str, "source": str},
}
UNITS = {"USD", "USD/shares", "shares", "pure", "%", "score"}
CURRENCY = re.compile(r"^([A-Z]{3})(/|$)")
QUARTER = re.compile(r"^CY(\d{4})(Q[1-4])?(I)?$")


def kind_of(item):
    if item.get("kind") == "filing":
        return "filing" if item.get("metric") == "filing" else "fact"
    return "computed"


def _date(item):
    """The date an item is about: a fact's period end, a filing's filing date, a computed item's as-of date."""
    k = kind_of(item)
    v = str(item.get("period_end") if k == "fact" else item.get("filed") if k == "filing" else item.get("as_of") or "")
    return date.fromisoformat(v[:10]) if re.match(r"^\d{4}-\d{2}-\d{2}", v) else None


def _q(p):
    m = QUARTER.match(str(p or ""))
    return (int(m.group(1)), m.group(2) or "Y", bool(m.group(3))) if m else None


def inputs_problem(item, ins):
    """Why a computed item's inputs do not fit its operation, or None."""
    metric, units = str(item.get("metric") or ""), {str(i.get("unit")) for i in ins}
    ps = [_q(i.get("period")) for i in ins]
    show = ", ".join(f"{i.get('period')} {i.get('unit')}" for i in ins)
    if metric.endswith("_yoy"):
        if len(ins) != 2 or len(units) != 1 or None in ps or {p[1:] for p in ps}.__len__() != 1 \
                or abs(ps[0][0] - ps[1][0]) != 1:
            return f"a change from a year earlier needs the same period one year apart in one unit; got {show}"
    elif metric.endswith("_margin"):
        if len({i.get("period") for i in ins}) != 1:
            return f"a margin divides two values of one period; got {show}"
    elif metric.endswith("_ttm"):
        if len(ins) != 4 or len(units) != 1 or None in ps or len({(p[0], p[1]) for p in ps}) != 4:
            return f"a trailing twelve-month sum needs four different quarters in one unit; got {show}"
    elif metric.startswith("altman"):
        sheet = {i.get("period") for i in ins if str(i.get("period") or "").endswith("I")}
        if len(sheet) > 1:
            return f"the Altman score reads one balance sheet date; got {', '.join(sorted(sheet))}"
    elif len(units) > 1:
        return f"inputs in more than one unit: {show}"
    return None


def request(run_id, ticker, requester, fault, focus):
    return {"schema": REQUEST, "request_id": uuid.uuid4().hex[:12], "run": run_id, "ticker": ticker,
            "as_of": date.today().isoformat(), "max_age_days": MAX_AGE_DAYS, "requester": requester,
            "fault": fault or "", "focus": focus[:300]}


def _check(name, outcome, reason, items=()):
    return {"name": name, "outcome": outcome, "reason": reason, "items": list(items)}


HANDOFF_FIELDS = ("value", "prior_value", "yoy_pct", "unit", "period", "subject")


def tool_items(obj):
    """The structured items (a key and a value) inside a tool output."""
    if isinstance(obj, dict):
        if obj.get("key") and "value" in obj:
            yield obj
        for v in obj.values():
            yield from tool_items(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from tool_items(v)


def handoff_problem(item, outputs):
    """Why an item of the answer differs from every output its tools returned under its key, or None."""
    recorded = outputs.get(item.get("key")) or []
    if not recorded:
        return None
    def same(a, b):
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(b)))
        return a == b
    if any(all(same(item.get(k), o.get(k)) for k in HANDOFF_FIELDS if k in item and k in o) for o in recorded):
        return None
    o = recorded[0]
    diff = [k for k in HANDOFF_FIELDS if k in item and k in o and not same(item.get(k), o.get(k))]
    return "; ".join(f"{k} {item.get(k)!r}, the tool returned {o.get(k)!r}" for k in diff[:2])


def check_answer(req, answer_text, subject, answered, outputs=None):
    """req: the request sent; answer_text: the desk's answer; subject: the run's instrument; answered: request ids
    already answered in this run; outputs: the items the desk's tools returned, by key, as the run recorded them.
    Returns (items kept, checks, answer summary)."""
    checks = []
    try:
        ans = json.loads(answer_text) if answer_text else None
    except ValueError:
        ans = None
    if not isinstance(ans, dict) or ans.get("schema") != ANSWER or not isinstance(ans.get("evidence"), list):
        got = ans.get("schema") if isinstance(ans, dict) else "no JSON"
        checks.append(_check("message", "fail", f"the answer is not in schema {ANSWER} (got {got})"))
        return [], checks, {"items": 0}
    checks.append(_check("message", "pass", f"JSON in schema {ANSWER}"))
    echo = ans.get("request") or {}
    wrong = [k for k in ("request_id", "run", "ticker") if str(echo.get(k) or "").upper() != str(req[k]).upper()]
    if wrong:
        checks.append(_check("match", "fail", "the answer names another request: " + ", ".join(
            f"{k} {echo.get(k)!r} for {req[k]!r}" for k in wrong)))
        return [], checks, {"items": len(ans["evidence"])}
    checks.append(_check("match", "pass", f"answers request {req['request_id']} for {req['ticker']}"))
    if req["request_id"] in answered:
        checks.append(_check("duplicate", "fail", f"a second answer to request {req['request_id']}; the first is kept"))
        return [], checks, {"items": len(ans["evidence"])}
    answered.add(req["request_id"])

    items = ans["evidence"]
    names = [n for n in (subject.get("sec_name"), subject.get("name")) if n]
    currency = (subject.get("currency") or "USD").upper()
    as_of = date.fromisoformat(req["as_of"])
    oldest = as_of - timedelta(days=req["max_age_days"])
    by_key = {i.get("key"): i for i in items if isinstance(i, dict)}
    bad = {}
    for it in items:
        iid = it.get("id") or it.get("key") or "?"
        need = REQUIRED[kind_of(it)]
        missing = [k for k in need if it.get(k) in (None, "")]
        typed = [k for k, t in need.items() if it.get(k) not in (None, "") and not isinstance(it.get(k), t)]
        if missing or typed:
            bad.setdefault("contract", []).append((iid, "missing " + ", ".join(missing) if missing else
                                                  "wrong type of " + ", ".join(typed)))
            continue
        about = it.get("subject")
        if about and names and not any(data.same_entity(about, n) for n in names):
            bad.setdefault("asset", []).append((iid, f"about {about}, not {names[0]}"))
            continue
        unit = str(it.get("unit") or "")
        cur = CURRENCY.match(unit)
        if kind_of(it) != "filing" and ((cur and cur.group(1) != currency) or (not cur and unit not in UNITS)):
            bad.setdefault("unit", []).append((iid, f"unit {unit!r} for an instrument in {currency}"))
            continue
        when = _date(it)
        if when and not (oldest <= when <= as_of):
            bad.setdefault("period", []).append((iid, f"dated {when}, outside {oldest} to {as_of}"))
            continue
        ins = [by_key.get(k) for k in it.get("derived_from") or []]
        ins = [i for i in ins if i]
        why = inputs_problem(it, ins) if ins else None
        if why:
            bad.setdefault("inputs", []).append((iid, why))
            continue
        why = handoff_problem(it, outputs or {})
        if why:
            bad.setdefault("handoff", []).append((iid, why))
    for name, what in (("contract", "required fields and types"), ("asset", "the instrument asked for"),
                       ("unit", f"units in {currency}"), ("period", f"dated {oldest} to {as_of}"),
                       ("inputs", "inputs that fit each operation"),
                       ("handoff", "the values that the desk's tools returned")):
        if bad.get(name):
            checks.append(_check(name, "fail", "; ".join(f"{i}: {r}" for i, r in bad[name][:6]) +
                                 (f"; and {len(bad[name]) - 6} more" if len(bad[name]) > 6 else ""),
                                 [i for i, _ in bad[name]]))
        else:
            checks.append(_check(name, "pass", f"every item: {what}"))
    aside = {i for v in bad.values() for i, _ in v}
    kept = [it for it in items if (it.get("id") or it.get("key")) not in aside]
    return kept, checks, {"items": len(items), "kept": len(kept), "set_aside": sorted(aside)}
