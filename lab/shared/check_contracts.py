"""Cases for the desk message contract, on the desk answer of a recorded run.

    python -m shared.check_contracts [run]   (default: the MSFT check run of 08/11/2026)

The recorded answer must pass every check. Each altered copy must fail exactly the check named for it, and only the
items it altered may be set aside.
"""

import copy
import json
import sys

from common import runlog
from shared import contracts

RUN = "lab-20261108T055303-468b3e"


def recorded(run):
    items = []
    for line in (runlog.RUNS / run / "langgraph" / "events.jsonl").read_text().splitlines():
        e = json.loads(line)
        items += (e.get("data") or e).get("items") or []
    meta = json.loads((runlog.RUNS / run / "meta.json").read_text())
    subject = (meta.get("report") or meta.get("pending") or {}).get("subject") or {}
    req = contracts.request(run, subject.get("sec_ticker") or meta["ticker"], "lab-check", "", "")
    req["as_of"] = meta["created"][:10]
    # finding of the first test (16/11): the shares outstanding fact lacked period_end; data.py now writes it
    for i in items:
        if i.get("key") == "shares_outstanding" and not i.get("period_end"):
            i["period_end"] = i["period"]
    return req, subject, items


def answer(req, items, **echo):
    return json.dumps({"schema": contracts.ANSWER, "request": {"request_id": req["request_id"], "run": req["run"],
                                                               "ticker": req["ticker"], **echo},
                       "evidence": items, "notes": {}})


def failed(checks):
    return sorted(c["name"] for c in checks if c["outcome"] == "fail")


def main(run=RUN):
    req, subject, items = recorded(run)
    cases = []

    def case(name, text, expect, altered=(), answered=None, outputs=None):
        kept, checks, summary = contracts.check_answer(req, text, subject, set() if answered is None else answered,
                                                       outputs)
        got = failed(checks)
        aside = set(summary.get("set_aside") or [])
        ok = got == sorted(expect) and aside <= set(altered)
        cases.append({"case": name, "expected": expect, "failed": got, "set_aside": sorted(aside), "ok": ok,
                      "reasons": [c["reason"][:160] for c in checks if c["outcome"] == "fail"]})

    case("recorded answer", answer(req, items), [])
    case("not JSON", "the desk is busy", ["message"])
    case("answer to another request", answer(req, items, request_id="0000"), ["match"])
    case("second answer to the same request", answer(req, items), ["duplicate"], answered={req["request_id"]})
    a = copy.deepcopy(items)
    facts = [i for i in a if contracts.kind_of(i) == "fact"][:3]
    other = "MICROSOFT CORP" if "APPLE" in str(subject.get("sec_name") or subject.get("name")).upper() else "APPLE INC."
    for i in facts:
        i["subject"] = other
    case("items about another company", answer(req, a), ["asset"], [i["id"] for i in facts])
    a = copy.deepcopy(items)
    facts = [i for i in a if contracts.kind_of(i) == "fact"][:2]
    for i in facts:
        i.pop("period_end")
    case("items missing a required field", answer(req, a), ["contract"], [i["id"] for i in facts])
    a = copy.deepcopy(items)
    facts = [i for i in a if contracts.kind_of(i) == "fact"][:2]
    for i in facts:
        i["unit"] = "EUR"
    case("money in another currency", answer(req, a), ["unit"], [i["id"] for i in facts])
    a = copy.deepcopy(items)
    facts = [i for i in a if contracts.kind_of(i) == "fact"][:2]
    for i in facts:
        y = int(i["period_end"][:4]) - 3
        i["period_end"] = f"{y}{i['period_end'][4:]}"
    case("items three years out of the window", answer(req, a), ["period"], [i["id"] for i in facts])
    a = copy.deepcopy(items)
    yoy = next(i for i in a if str(i.get("metric")).endswith("_yoy") and len(i.get("derived_from") or []) == 2)
    by_key = {i["key"]: i for i in a}
    older = by_key[yoy["derived_from"][1]]
    older["period"] = older["period"].replace("Q3", "Q2") if "Q3" in older["period"] else older["period"] + "Q2"
    case("a year-on-year change whose earlier input is another quarter", answer(req, a), ["inputs"], [yoy["id"]])

    tools = {}
    for i in copy.deepcopy(items):
        tools.setdefault(i.get("key"), []).append(i)
    case("recorded answer checked against the desk's tool outputs", answer(req, items), [], outputs=tools)
    a = copy.deepcopy(items)
    facts = [i for i in a if contracts.kind_of(i) == "fact" and isinstance(i.get("value"), (int, float))][:2]
    for i in facts:
        i["value"] = i["value"] * 1.07
    case("values changed between the desk's tools and its answer", answer(req, a), ["handoff"],
         [i["id"] for i in facts], outputs=tools)

    print(json.dumps({"run": run, "items": len(items), "passed": sum(c["ok"] for c in cases), "cases": cases},
                     indent=1))
    return all(c["ok"] for c in cases)


if __name__ == "__main__":
    sys.exit(0 if main(*sys.argv[1:]) else 1)
