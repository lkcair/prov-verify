import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def kind(reason):
    r = reason.lower()
    if any(w in r for w in ("no page", "not fetched", "never fetched", "no fetched page", "page was fetched", "headline only")):
        return "page not fetched"
    return "origin lacks the content"


def main(dest):
    tally, rows = Counter(), []
    for d in ("judge-u",):
        key = json.loads((ROOT / "data" / d / "key.json").read_text())
        for run, cases in key.items():
            text = {v["claim_id"]: v for v in json.loads((ROOT / "data" / d / f"{run}.text.reply.json").read_text())["structured"]["verdicts"]}
            prov = {v["claim_id"]: v for v in json.loads((ROOT / "data" / d / f"{run}.provenance.reply.json").read_text())["structured"]["verdicts"]}
            for k in cases:
                v = prov.get(k["id"], {})
                if k["kind"] == "control" and v.get("verdict") in ("unsupported", "contradicted"):
                    c = kind(v.get("reason", ""))
                    tally[c] += 1
                    rows.append({"run": run, "claim": k["claim"], "kind": c, "text_flagged": text.get(k["id"], {}).get("verdict") in ("unsupported", "contradicted"), "reason": v.get("reason")})
    Path(dest).write_text(json.dumps({"tally": dict(tally), "rows": rows}, indent=1))
    print(dict(tally))


if __name__ == "__main__":
    main(sys.argv[1])
