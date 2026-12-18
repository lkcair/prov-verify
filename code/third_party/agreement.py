import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
from judge import FLAGGED

SETS = ("tradingagents", "tradingagents-declared", "adk", "adk-declared", "trail-injected")


def verdicts(folder):
    out = {}
    for path in folder.glob("lab-*.reply.json"):
        run, arm = path.name[4:].split(".")[0], path.name.split(".")[-3]
        for v in (json.loads(path.read_text()).get("structured") or {}).get("verdicts", []):
            out[(run, v["claim_id"], arm)] = v["verdict"] in FLAGGED
    return out


def main():
    out = {}
    for name in SETS:
        first, second = verdicts(ROOT / "data" / f"third-{name}"), verdicts(ROOT / "data" / f"third-{name}-repeat")
        flags = json.loads((ROOT / "data" / f"third-{name}-flags.json").read_text())
        keys = [k for k in first if k in second]
        cell = {"decisions": len(keys), "same": sum(first[k] == second[k] for k in keys)}
        errors = [f for f in flags if f["row"] != "control" and (f["run"], f["id"], "text") in second]
        cell["errors"] = len(errors)
        cell["pv_again"] = sum(f["checks"] or second[(f["run"], f["id"], "provenance")] for f in errors)
        cell["text_again"] = sum(second[(f["run"], f["id"], "text")] for f in errors)
        cell["text_first"] = sum(f["llm_text"] for f in errors)
        out[name] = cell
        print(name, cell)
    (ROOT / "data" / "third-repeat.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
