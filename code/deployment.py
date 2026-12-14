import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(dest):
    census = [r for r in json.loads((ROOT / "data" / "census.json").read_text()) if r["run"].startswith("lab-2026")
              and not json.loads((ROOT / "data" / "runs" / r["run"] / "meta.json").read_text()).get("copy_of")]
    out = Counter()
    out["runs"] = len(census)
    for r in census:
        drafts = r["drafts"]
        out["drafts"] += len(drafts)
        out["runs_revised"] += len(drafts) > 1
        for d in drafts:
            bad_fig = [f for f in d["figures"] if f["outcome"] == "fail"]
            bad_ver = [v for v in d["verdicts"] if v["outcome"] in ("unsupported", "contradicted")]
            out["figure_checks"] += len(d["figures"])
            out["figure_fail"] += len(bad_fig)
            for f in bad_fig:
                out["figure_fail_" + str(f.get("method")).replace(" ", "_")] += 1
            out["verdicts"] += len(d["verdicts"])
            out["verdict_fail"] += len(bad_ver)
            out["verdict_partly"] += sum(v["outcome"] == "partially_supported" for v in d["verdicts"])
            out["drafts_sent_back"] += bool(bad_fig or bad_ver) and d is not drafts[-1]
            out["verdicts_on_graph"] += sum((v.get("used") or 0) > 0 for v in d["verdicts"])
        bad = [bool([f for f in d["figures"] if f["outcome"] == "fail"]
                    or [v for v in d["verdicts"] if v["outcome"] in ("unsupported", "contradicted")]) for d in drafts]
        if any(bad[:-1]):
            out["runs_sent_back"] += 1
            out["runs_final_clean"] += not bad[-1]
        out["identity_set_aside"] += sum(len(i.get("excluded") or []) for i in r["identity"])
        for a in r["approval"]:
            out["approval_" + str(a.get("outcome"))] += 1
        for ro in r["routing"]:
            left = set(ro.get("candidates") or []) - set(ro.get("selected") or [])
            out["routings"] += 1
            out["routing_left_out"] += bool(left)
        if r["status"] == "published":
            out["published"] += 1
            for c in r["published_claims"]:
                out["sentences"] += 1
                out["type_" + c["type"]] += 1
                g = c.get("grounding")
                if g:
                    out["rated"] += 1
                    out["ground_" + g] += 1
                    out["fact_rated_inferred"] += c["type"] == "fact" and g in ("inferred", "speculative")
                out["published_" + c["verdict"]] += 1
    Path(dest).write_text(json.dumps(dict(out), indent=1))
    print(json.dumps(dict(out), indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
