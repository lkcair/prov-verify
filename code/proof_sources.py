import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from figures import _load, load, runs
from vendor import report_figure as fig

ROOT = Path(__file__).resolve().parent.parent


def main(dest):
    proof = {r["run"] for r in json.loads((ROOT / "data" / "figures.json").read_text())["proof_runs"]}
    c = Counter()
    for run, _ in runs():
        if run not in proof:
            continue
        claims, evidence, pages, _ = load(run)
        raw_pages = _load(run)[2]
        for claim in claims[max(claims)]:
            for x in fig.figure_check(claim, list(evidence.values()), pages, strict=True)["figures"]:
                e = evidence.get(x.get("evidence") or "") or {}
                source = "finding" if e and not fig.raw_values(e) else "structured"
                c[source] += 1
                if source == "structured":
                    c["structured_proven"] += x["outcome"] == "pass"
                elif x["outcome"] == "fail":
                    c["finding_unproven"] += 1
                elif x["method"] == "page match":
                    c["finding_page"] += 1
                else:
                    c["finding_statement"] += 1
                if source == "finding" and not (x["outcome"] == "pass" and x["method"] == "page match"):
                    url = e.get("url")
                    page = pages.get(url) or ""
                    first = fig.parse_figure(fig.FIGURE.search(x["text"]).group(0)) if fig.FIGURE.search(x["text"]) else None
                    if url not in raw_pages:
                        c["why_not_fetched"] += 1
                    elif first and any(fig._same_tie(v, *first) for v, _ in fig.numbers(page)):
                        c["why_other_context"] += 1
                    else:
                        c["why_not_on_page"] += 1
    Path(dest).write_text(json.dumps(dict(c), indent=1))
    print(dict(c))


if __name__ == "__main__":
    main(sys.argv[1])
