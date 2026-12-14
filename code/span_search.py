import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from vendor import report_figure as fig


def outputs_text(run):
    out = []
    for f in sorted((ROOT / "data" / "runs" / run).glob("*/events.jsonl")):
        for line in f.read_text().splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("kind") == "tool_end":
                out.append(ev.get("output") if isinstance(ev.get("output"), str) else json.dumps(ev.get("output")))
    return "\n".join(out)


def main(dest, name="judge-u"):
    cases = json.loads((ROOT / "data" / name / "cases.json").read_text())
    flags = {}
    for run, cs in cases.items():
        values = [v for v, _ in fig.numbers(outputs_text(run))]
        for c in cs:
            missing = False
            for f in c["claim"].get("figures") or []:
                p = fig.parse_figure(f["text"])
                if p is not None and not any(fig._same_tie(v, *p) for v in values):
                    missing = True
            flags[f"{run}|{c['id']}"] = missing
    Path(dest).write_text(json.dumps(flags, indent=1))
    print(sum(flags.values()), "of", len(flags), "flagged")


if __name__ == "__main__":
    main(sys.argv[1])
