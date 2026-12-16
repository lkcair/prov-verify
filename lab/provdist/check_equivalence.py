"""Silver after the seal equals the batch record: replay recorded runs through the conformer and compare.

Each run's records are replayed in the order the stream would have delivered them (a native event when it was
logged, a span when it ended), in batches as the consumer reads them, and evaluated after every batch. After the
seal, each part's facts are compared with what the batch converters build from the same files.

Usage: python -m provdist.check_equivalence [RUN_ID ...] [--batch N]   (exits 1 on any difference)
"""

import json
import sys
import time

from common import runlog
from provvoc.converters import lab, lab_adk
from provvoc.spans import seconds
from provdist import record
from provdist.conformer import Conformer
from shared import provenance


def records(d):
    out = []
    for part in ("adk", "langgraph"):
        for source, name, when in (("event", "events.jsonl", "time"), ("span", "spans.jsonl", "end_time")):
            path = d / part / name
            if not path.exists():
                continue
            for n, line in enumerate(open(path)):
                if line.strip():
                    rec = json.loads(line)
                    out.append((seconds(rec[when]), part, source, n, line.strip()))
    # spans with one end time keep their file order; an event logged at the same instant as a span goes first
    out.sort(key=lambda r: (r[0], r[2] == "span", r[1], r[3]))
    return out


def batch_record(d):
    desk = d / "langgraph"
    desk_events = provenance._rows(desk / "events.jsonl") if (desk / "events.jsonl").exists() else None
    main, turns, _ = lab_adk.convert(d / "adk", desk_events)
    provenance.web_trace(main, d / "adk", provenance._rows(d / "adk" / "events.jsonl"))
    out = {"adk": main.g}
    if desk_events and (desk / "spans.jsonl").exists():
        plugin, _, _ = lab.convert(desk, None)
        out["langgraph"] = plugin.g
        out["join"] = provenance.join(main, plugin, turns)
    return out


def short(t):
    return " ".join(str(x).rsplit("/", 2)[-1][:60] for x in t)


def check(run_id, batch=20):
    d = runlog.RUNS / run_id
    recs = records(d)
    c = Conformer(run_id)
    retracts, live = 0, 0
    t0 = time.perf_counter()
    for i in range(0, len(recs), batch):
        for _, part, source, _, line in recs[i:i + batch]:
            c.add(part, source, line)
        out = c.evaluate()
        live += sum(1 for _, op, _ in out if op == "assert")
        retracts += sum(1 for _, op, _ in out if op == "retract")
    sealed_out = c.seal()
    stream_s = time.perf_counter() - t0
    t1 = time.perf_counter()
    expected = batch_record(d)
    batch_s = time.perf_counter() - t1
    ok, report = True, {"run": run_id, "records": len(recs), "stream_s": round(stream_s, 2),
                        "batch_s": round(batch_s, 2), "asserted_before_seal": live,
                        "asserted_at_seal": sum(1 for _, op, _ in sealed_out if op == "assert"),
                        "retracted": retracts, "evaluations": c.stats()["evaluations"], "parts": {}}
    for name, g in expected.items():
        # the facts as silver stores and reads them back, so a lossy serialization shows as a difference
        stored = [{"s": t[0].n3(), "p": t[1].n3(), "o": t[2].n3()} for t in c.engines[name].facts]
        got = set(record.facts_graph(stored))
        want = set(g)
        missing, extra = want - got, got - want
        report["parts"][name] = {"batch": len(want), "silver": len(got), "missing": len(missing), "extra": len(extra),
                                 "missing_sample": [short(t) for t in list(missing)[:5]],
                                 "extra_sample": [short(t) for t in list(extra)[:5]]}
        ok = ok and not missing and not extra
    report["equal"] = ok
    return report


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    batch = int(sys.argv[sys.argv.index("--batch") + 1]) if "--batch" in sys.argv else 20
    if "--batch" in sys.argv:
        args = [a for a in args if a != str(batch)]
    runs = args or sorted(p.name for p in runlog.RUNS.iterdir()
                          if (p / "adk" / "events.jsonl").exists() and (p / "adk" / "spans.jsonl").exists()
                          and json.loads((p / "meta.json").read_text()).get("orchestrator") == "google-adk")
    failed = 0
    for r in runs:
        try:
            rep = check(r, batch)
        except Exception as exc:
            print(json.dumps({"run": r, "error": f"{type(exc).__name__}: {exc}"}))
            failed += 1
            continue
        failed += not rep["equal"]
        print(json.dumps(rep))
    print(f"{len(runs) - failed} of {len(runs)} runs: silver after the seal equals the batch record")
    sys.exit(1 if failed else 0)
