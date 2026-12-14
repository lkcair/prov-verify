import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import cases as C
import infer_links as links
import systems

DEBATES = ("investment_debate_state", "risk_debate_state")


def present(parsed, values):
    return any(links.same(v, parsed) for v in values) or (
        parsed[2] > 1 and any(links.same(v * s / parsed[2], parsed) for v in values for s in (1e3, 1e6, 1e9)))


def main():
    tally, empty = Counter(), []
    for run_dir in sorted((ROOT / "data" / "third" / "runs").glob("ta-20261208T*")):
        if (run_dir / "declared").exists():
            continue
        run = systems.LOAD["tradingagents"](run_dir)
        state = json.loads((run_dir / "state.json").read_text())
        tally["runs"] += 1
        if any(len(r["text"].strip()) < 200 for r in run["reports"].values()):
            empty.append(run_dir.name)
        tools = [v for rows in run["origins"].values() for t in rows for v in links.values_of(t)]
        reports = [v for r in run["reports"].values() for v in links.values_of(r["text"])]
        debate = [v for k in DEBATES for v in links.values_of(json.dumps(state.get(k) or {}))]
        for text in run["outputs"].values():
            for unit in C.units(text):
                for said, parsed in C.quantities(unit):
                    tally["numbers"] += 1
                    if present(parsed, reports):
                        tally["in_report"] += 1
                    elif present(parsed, tools):
                        tally["in_tool_only"] += 1
                    elif present(parsed, debate):
                        tally["debate_only"] += 1
                    else:
                        tally["nowhere"] += 1
    out = {**tally, "empty_report_runs": len(empty), "empty": empty}
    (ROOT / "data" / "third-later.json").write_text(json.dumps(out, indent=1))
    print(out)


if __name__ == "__main__":
    main()
