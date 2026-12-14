import json
import sys
from pathlib import Path

RUNS = Path(__file__).resolve().parent.parent / "data" / "runs"


def spans(run):
    out = []
    for line in (RUNS / run / "adk" / "spans.jsonl").open():
        d = json.loads(line)
        if "ask_filings_desk" in d.get("name", ""):
            out.append({"name": d["name"], "status": (d.get("status") or {}).get("status_code")})
    return out


def run(name):
    meta = json.loads((RUNS / name / "meta.json").read_text())
    contract = []
    for line in (RUNS / name / "adk" / "events.jsonl").open():
        d = json.loads(line)
        delta = ((d.get("event") or {}).get("actions") or {}).get("state_delta") or {}
        contract += delta.get("lab_contract") or []
    failed = sorted({c["name"] for r in contract for c in r["checks"] if c["outcome"] == "fail"})
    aside = sorted({i for r in contract for c in r["checks"] if c["outcome"] == "fail" for i in c.get("items") or []})
    by_check = {}
    for r in contract:
        for c in r["checks"]:
            if c["outcome"] == "fail":
                by_check.setdefault(c["name"], set()).update(c.get("items") or [])
    return {"run": name, "fault": meta.get("fault"), "requests": len(contract), "failed": failed,
            "set_aside": len(aside), "by_check": {k: sorted(v) for k, v in by_check.items()}, "spans": spans(name)}


def main(dest):
    names = sorted(d.name for d in RUNS.glob("lab-2026111*") if (d / "meta.json").exists()
                   and (json.loads((d / "meta.json").read_text()).get("fault") or "").startswith("desk_"))
    rows = [run(n) for n in names]
    Path(dest).write_text(json.dumps(rows, indent=1))
    for r in rows:
        print(r["run"], r["fault"], r["requests"], r["failed"], r["set_aside"], [s["status"] for s in r["spans"]])


if __name__ == "__main__":
    main(sys.argv[1])
