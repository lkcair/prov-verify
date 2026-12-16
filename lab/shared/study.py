"""The lab case study: every recorded run converted again with the current PROV-VOC, sealed into one chain, and
measured as the Observability tab reads it, plus the tamper tests of the dissertation's Q6 on that chain.

    provvoc_RUNS=<copy of the runs> python -m shared.study out.json [RUN_ID ...]

With run ids, only those runs are recorded (appended to the chain); the tamper tests always cover the whole chain.

Work on a copy of the runs: the batch record rewrites each run's record files and the chain.
"""

import json
import logging
import sys
import time
from collections import Counter

from rdflib import Graph, Literal, URIRef

from common import runlog
from provvoc import deployment
from provvoc.config import PAI
from . import observe, provenance, sealing

logger = logging.getLogger(__name__)


def runs():
    out = []
    for d in runlog.RUNS.iterdir():
        if (d / "meta.json").exists() and (d / "adk" / "events.jsonl").exists() and (d / "adk" / "spans.jsonl").exists():
            meta = json.loads((d / "meta.json").read_text())
            if meta.get("copy_of"):
                continue  # a run shared with another user by copying is the same run, not a new one
            out.append((meta.get("created", d.name), d.name, meta))
    return [(r, m) for _, r, m in sorted(out)]


def tamper(order):
    """Change, reseal, and remove each record of the chain in turn, on copies, and see what breaks."""
    graphs = []
    for run_id, part, iri in order:
        g = Graph().parse(str(runlog.RUNS / run_id / part / "record.ttl"), format="turtle")
        graphs.append((g, URIRef(iri)))

    def ok(g, run):
        return str(g.value(run, PAI.digest)) == deployment.record_digest(g, run)

    def link(prev, nxt):
        return str(nxt[0].value(nxt[1], PAI.previousDigest)) == str(prev[0].value(prev[1], PAI.digest))

    base = [ok(g, r) for g, r in graphs], [link(graphs[i - 1], graphs[i]) for i in range(1, len(graphs))]
    changed = resealed = removed = 0
    for i, (g, run) in enumerate(graphs):
        value = next((t for t in g if isinstance(t[2], Literal) and t[1] != PAI.digest and t[1] != PAI.previousDigest
                      and str(t[0]).startswith(str(run)[: -len("run")])), None)
        if value is None:
            continue
        copy = Graph()
        copy += g
        copy.remove(value)
        copy.add((value[0], value[1], Literal(str(value[2]) + " (changed)")))
        changed += not ok(copy, run)
        copy.set((run, PAI.digest, Literal(deployment.record_digest(copy, run))))
        if i + 1 < len(graphs):
            resealed += ok(copy, run) and not link((copy, run), graphs[i + 1])
            removed += not (i > 0 and link(graphs[i - 1], graphs[i + 1]))
    inner = max(len(graphs) - 1, 0)
    return {"records": len(graphs), "verified": sum(base[0]), "links": sum(base[1]), "changed_broken": changed,
            "resealed_broken": resealed, "removed_broken": removed, "inner": inner}


def main(out_path, *only):
    logging.basicConfig(level="WARNING")
    rows = []
    for run_id, meta in runs():
        if only and run_id not in only:
            continue
        t0 = time.perf_counter()
        try:
            s = provenance.record_run(run_id)
        except (Exception, SystemExit) as exc:
            logger.error("%s: %s", run_id, exc, exc_info=True)
            rows.append({"run": run_id, "ticker": meta.get("ticker"), "status": meta.get("status"),
                         "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            continue
        meta["provenance"] = s
        (runlog.RUNS / run_id / "meta.json").write_text(json.dumps(meta, default=str))
        o = observe.observe(run_id)
        qs = o.get("questions") or []
        report = meta.get("report") or meta.get("pending") or {}
        rows.append({
            "run": run_id, "ticker": meta.get("ticker"), "status": meta.get("status"), "fault": meta.get("fault"),
            "requester": meta.get("requester"),
            # the research directed by an LLM agent (the research node), or the earlier fixed routing
            "director": any(x["step"] == "research" for x in ((o.get("plan") or {}).get("steps") or [])),
            "sentences": len(report.get("claims") or []), "verified": report.get("verified"),
            "drafts": report.get("drafts"), "sources": len(report.get("sources") or []),
            "facts": s["facts"], "triples": s["merged"]["triples"], "closed": s["merged"]["closed"],
            "conforms": s["merged"]["conforms"], "messages": s["merged"]["messages"],
            "convert_s": s["convert_s"], "close_s": s["merged"]["close_s"], "total_s": round(time.perf_counter() - t0, 1),
            "answered": [q["id"] for q in qs if q["answered"]], "spans_answered": s["merged_spans"]["answered"],
            "written_answered": [q["id"] for q in qs if q["written_answered"]],
            "counts": {q["id"]: [q["written_count"], q["count"]] for q in qs},
            "relations": {r["relation"]: [r["written"], r["inferred"]] for r in (o.get("inferred") or {}).get("relations", [])},
            "rests_on": (o.get("inferred") or {}).get("sources_by_tool"),
            "accountable": len((o.get("inferred") or {}).get("accountable") or []),
            "problems": Counter(p["kind"] for p in o["problems"]),
            "plan": o.get("plan"), "chain": [{k: c[k] for k in ("part", "intact", "linked")} for c in o["chain"]]})
        print(run_id, meta.get("ticker"), meta.get("status"), len(rows[-1]["answered"]), "answered",
              rows[-1]["total_s"], "s", flush=True)
    order = [(e["run"], e["part"], e["iri"]) for e in sealing.entries()]
    result = {"runs": rows, "tamper": tamper(order)}
    with open(out_path, "w") as f:
        json.dump(result, f, indent=1, default=str)
    print("tamper", result["tamper"])


if __name__ == "__main__":
    main(sys.argv[1], *sys.argv[2:])
