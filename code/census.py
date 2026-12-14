import collections
import json
import sys
from pathlib import Path

RUNS = Path(__file__).resolve().parent.parent / "data" / "runs"


def deltas(path):
    if not path.exists():
        return
    for line in path.open():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        delta = ((d.get("event") or {}).get("actions") or {}).get("state_delta") or {}
        for k, v in delta.items():
            if k.startswith("lab_"):
                yield d.get("time"), k, v


def run(d):
    meta = json.loads((d / "meta.json").read_text())
    out = {"run": d.name, "ticker": meta.get("ticker"), "status": meta.get("status"), "fault": meta.get("fault") or "",
           "requester": meta.get("requester"), "drafts": [], "identity": [], "contract": [], "approval": [],
           "instrument": None, "routing": [], "evidence": 0}
    drafts = collections.OrderedDict()
    for t, k, v in deltas(d / "adk" / "events.jsonl"):
        if k == "lab_claim_checks":
            for c in v:
                g = drafts.setdefault(c.get("draft"), {"figures": [], "verdicts": []})
                if c.get("by") == "application":
                    g["figures"].append({"claim": c["claim"], "outcome": c["outcome"], "method": c.get("method"),
                                         "reason": c.get("reason"), "text": c.get("text")})
                else:
                    g["verdicts"].append({"claim": c["claim"], "outcome": c["outcome"], "used": len(c.get("used") or []),
                                          "grounding": c.get("grounding")})
        elif k == "lab_identity":
            out["identity"] += v
        elif k == "lab_contract":
            out["contract"] += v
        elif k == "lab_approval":
            out["approval"].append(v)
        elif k == "lab_instrument":
            out["instrument"] = {"subject": v.get("subject"), "reason": v.get("reason")}
        elif k == "lab_routing":
            out["routing"].append(v)
        elif k == "lab_evidence":
            out["evidence"] += sum(len(x.get("items") or []) for x in v)
    graph = d / "langgraph" / "events.jsonl"
    if not out["approval"] and graph.exists():
        for line in graph.read_text().splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("kind") == "approval":
                out["approval"].append({k: e.get(k) for k in ("by", "checked", "outcome", "reason", "person")})
    out["drafts"] = [{"draft": k, **g} for k, g in drafts.items()]
    report = meta.get("report") or {}
    out["published_claims"] = [{"id": c["id"], "type": c.get("type"), "verdict": c.get("verdict"),
                                 "grounding": c.get("grounding"), "figures": len(c.get("figure_checks") or []),
                                 "number_check": c.get("number_check")} for c in report.get("claims") or []]
    return out


def main(dest):
    rows = [run(d) for d in sorted(RUNS.glob("lab-*")) if (d / "meta.json").exists()]
    Path(dest).write_text(json.dumps(rows, indent=1, default=str))


if __name__ == "__main__":
    main(sys.argv[1])
