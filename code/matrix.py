import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from params import MINICHECK_THRESHOLD

SET = "judge-u"
NUMBER = {"digit", "wrong", "unit", "period"}
RELAYED = {"h_digit", "h_wrong", "h_unit", "h_period"}
SENTENCE = ["writer_number", "writer_binding"]
EVIDENCE = ["market_value", "filings_value", "solvency_value", "entity", "inputs", "summary", "direction"]
ROWS = SENTENCE + EVIDENCE + ["notrace", "control"]


def row_of(case):
    kind, by = case["kind"], case.get("by")
    if kind == "control":
        return "control"
    if kind in NUMBER:
        return "writer_number"
    if kind == "source":
        return "writer_binding"
    if kind in RELAYED:
        return {"market_analyst": "market_value", "solvency_analyst": "solvency_value"}.get(by, "filings_value")
    return kind


def main(dest):
    records = json.loads((DATA / "levels-records.json").read_text())
    local = {(r["run"], r["id"]): r for r in json.loads((DATA / "levels-local.json").read_text()) if r["set"] == SET}
    judged = json.loads((DATA / f"{SET}.json").read_text())["cases"]
    search = json.loads((DATA / "span-search.json").read_text())
    extra = {k: json.loads((DATA / f"{k}.json").read_text()) for k in ("nli", "hhem", "minicheck-ft5")}
    cells = {k: Counter() for k in ROWS + ["sentence", "evidence", "all"]}
    for run, cases in json.loads((DATA / SET / "key.json").read_text()).items():
        for c in cases:
            loc = local[(run, c["id"])]
            if not loc.get("valid", True):
                continue
            key = f"{run}|{c['id']}"
            j, rec = judged[key], records.get(f"{run}|{c['claim']}", {})
            flags = {"spans": rec.get("spans_error", False), "span_search": search[key],
                     "closure": rec.get("closure_no_tool", False), "lineage": rec.get("lineage_no_tool", False),
                     "presence": loc["presence"], "nli": extra["nli"][key] < 0.5, "hhem": extra["hhem"][key] < 0.5,
                     "minicheck": extra["minicheck-ft5"][key] < MINICHECK_THRESHOLD, "llm_text": j["text"], "checks": loc["checks"],
                     "llm_origin": j["provenance"], "prov_verify": bool(loc["checks"] or j["provenance"])}
            row = row_of(c)
            rows = [row]
            if row in SENTENCE:
                rows += ["sentence", "all"]
            elif row in EVIDENCE:
                rows += ["evidence", "all"] + (["notrace"] if c.get("traceless") else [])
            for r in rows:
                cells[r]["n"] += 1
                for col, hit in flags.items():
                    cells[r][col] += bool(hit)
                for col in ("llm_text", "minicheck"):
                    cells[r][f"only_pv_{col}"] += bool(flags["prov_verify"] and not flags[col])
                    cells[r][f"only_{col}_pv"] += bool(flags[col] and not flags["prov_verify"])
    out = {row: dict(v) for row, v in cells.items()}
    Path(dest).write_text(json.dumps(out, indent=1))
    for row, v in out.items():
        print(f"{row:15}", v)


if __name__ == "__main__":
    main(sys.argv[1])
