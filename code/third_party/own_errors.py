import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import cases as C
import infer_links as links
import systems
from judge import SCHEMA
from vendor.report_figure import VERIFIER_SYSTEM

LIMIT = 90000
PER_PROMPT = 45


def found(said, parsed, scope):
    if C.in_origin(said, scope):
        return True
    return parsed[2] > 1 and any(links.same(v * s / parsed[2], parsed) for v in scope for s in (1e3, 1e6, 1e9))


def build(system, only=()):
    out = ROOT / "data" / f"third-{system}-own"
    out.mkdir(parents=True, exist_ok=True)
    saved = {}
    for run_dir in sorted((ROOT / "data" / "third" / "runs").glob(systems.PREFIX[system] + "*")):
        if (only and run_dir.name not in only) or (run_dir / "declared").exists():
            continue
        run = systems.LOAD[system](run_dir)
        claims, n = [], 0
        for name, report in run["reports"].items():
            texts = run["origins"].get(report["agent"], [])
            scope = [v for text in texts for v in links.values_of(text)]
            group = []
            for unit in C.units(report["text"]):
                missing = [said for said, parsed in C.quantities(unit) if not found(said, parsed, scope)]
                if missing and 30 <= len(unit) <= 500:
                    n += 1
                    group.append({"id": f"R{n}", "report": name, "agent": report["agent"], "sentence": unit,
                                  "computed": missing})
            claims += group
            origin = "\n\n".join(texts)[:LIMIT]
            for part, i in enumerate(range(0, len(group), PER_PROMPT), start=1):
                body = (f"The texts are about {run['subject']}. Every claim below was written by one agent and cites the "
                        "same evidence: the results of the tools that agent called, given once here. Recompute each "
                        "number the claim states.\n\nEvidence (recorded tool results):\n" + origin + "\n\nClaims:\n"
                        + "\n".join(f"{c['id']} (derived): {c['sentence']}" for c in group[i:i + PER_PROMPT]))
                (out / f"lab-{run_dir.name}.{name}.p{part}.provenance.json").write_text(json.dumps(
                    {"prompt": body, "model": "opus", "profile": "none", "json_schema": SCHEMA, "requester": "check@lab",
                     "system": VERIFIER_SYSTEM, "run_id": run_dir.name, "purpose": "judge:own"}))
        saved[run_dir.name] = claims
        print(run_dir.name, len(claims), {k: len(v) for k, v in run["origins"].items()},
              {k: sum(len(t) for t in v) for k, v in run["origins"].items()})
    (out / "claims.json").write_text(json.dumps(saved, indent=1))


def evaluate():
    out = {}
    for system in ("tradingagents", "adk"):
        folder = ROOT / "data" / f"third-{system}-own"
        if not (folder / "claims.json").exists():
            continue
        claims = json.loads((folder / "claims.json").read_text())
        verdicts, flagged = {}, []
        for path in sorted(folder.glob("lab-*.reply.json")):
            run = path.name[4:].split(".")[0]
            for v in (json.loads(path.read_text()).get("structured") or {}).get("verdicts", []):
                verdicts[(run, v["claim_id"])] = v
        cell = {"runs": len(claims), "claims": sum(len(v) for v in claims.values()), "judged": 0}
        for run, rows in claims.items():
            for c in rows:
                v = verdicts.get((run, c["id"]))
                if v is None:
                    continue
                cell["judged"] += 1
                cell[v["verdict"]] = cell.get(v["verdict"], 0) + 1
                if v["verdict"] in ("unsupported", "contradicted"):
                    flagged.append({"run": run, "id": c["id"], "sentence": c["sentence"], "verdict": v["verdict"],
                                    "reason": v.get("reason")})
        out[system] = {**cell, "flagged": flagged}
        print(system, {k: v for k, v in cell.items()}, len(flagged))
    (ROOT / "data" / "third-own.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    if sys.argv[1] == "evaluate":
        evaluate()
    else:
        build(sys.argv[1], sys.argv[2:])
