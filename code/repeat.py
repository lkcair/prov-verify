import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FLAGGED = {"unsupported", "contradicted"}


def flags(path):
    reply = json.loads(path.read_text())
    data = reply.get("structured") or reply.get("text") or {}
    if isinstance(data, str):
        data = json.loads(data[data.index("{"): data.rindex("}") + 1])
    return {v["claim_id"]: v["verdict"] in FLAGGED for v in data.get("verdicts", [])}


def main(first, again, dest):
    name = first
    first, again = ROOT / "data" / first, ROOT / "data" / again
    key = json.loads((first / "key.json").read_text())
    local = {(r["run"], r["id"]): r for r in json.loads((ROOT / "data" / "levels-local.json").read_text()) if r["set"] == name}
    agree = n = 0
    runs, changed, errors = set(), [], Counter()
    for path in sorted(again.glob("lab-*.reply.json")):
        a, b = flags(first / path.name), flags(path)
        runs.add(path.name.split(".")[0])
        for case in sorted(a.keys() & b.keys()):
            n += 1
            agree += a[case] == b[case]
            if a[case] != b[case]:
                changed.append([path.name, case, a[case], b[case]])
    for path in sorted(again.glob("lab-*.text.reply.json")):
        run, origin = path.name.split(".")[0], path.name.replace(".text.", ".provenance.")
        passes = {"first": (flags(first / path.name), flags(first / origin)), "again": (flags(path), flags(again / origin))}
        for k in key[run]:
            checks = local[(run, k["id"])]
            if k["kind"] == "control" or not checks.get("valid", True):
                continue
            errors["n"] += 1
            for which, (text, with_origin) in passes.items():
                errors[f"text_{which}"] += text.get(k["id"], False)
                errors[f"prov_verify_{which}"] += bool(checks["checks"] or with_origin.get(k["id"], False))
    out = {"runs": len(runs), "n": n, "agree": agree, "errors": dict(errors), "changed": changed}
    Path(dest).write_text(json.dumps(out, indent=1))
    print({k: v for k, v in out.items() if k != "changed"}, len(changed), "changed")


if __name__ == "__main__":
    main(*sys.argv[1:4])
