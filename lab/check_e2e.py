"""End-to-end check of the Report Lab API on 127.0.0.1:4026.

Usage: python3 lab/check_e2e.py TICKER ["focus"] [approve|reject|redo] [desk_retry] ["redo note"]
"""

import json
import sys
import time
import urllib.request

API = "http://127.0.0.1:4026"


def call(path, body=None):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None,
                                 method="POST" if body is not None else "GET",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def wait(run_id, until):
    seen = 0
    while True:
        r = call(f"/runs/{run_id}")
        for item in r["timeline"][seen:]:
            print(f"  {item['time'][11:19]} [{item['framework']}] {item['what']}")
        seen = len(r["timeline"])
        if r["status"] in until:
            return r
        time.sleep(10)


def main():
    ticker = sys.argv[1] if len(sys.argv) > 1 else "AAPL"
    focus = sys.argv[2] if len(sys.argv) > 2 else ""
    decision = sys.argv[3] if len(sys.argv) > 3 else "approve"
    t0 = time.time()
    fault = sys.argv[4] if len(sys.argv) > 4 else ""
    run_id = call("/runs", {"ticker": ticker, "focus": focus, "requester": "check@lab", "fault": fault})["run_id"]
    print("run", run_id)
    r = wait(run_id, {"awaiting_approval", "failed"})
    if r["status"] == "failed":
        print("FAILED", r.get("error"))
        return
    report = r["pending"]
    claims = {c["id"]: c for c in report["claims"]}
    print(f"\n== draft after {time.time() - t0:.0f} s: {report['headline']}  ({report['verified']}/{report['total']} verified)")
    for s in report.get("sections", []):
        print(f"\n  ## {s['heading']}")
        for cid in s["claims"]:
            c = claims[cid]
            print(f"  [{c['verdict']} {c.get('confidence')}, numbers {c.get('number_check')}] {c['text']} {c.get('cites')}")
    print(f"\n  sources: {len(report.get('sources', []))}")
    for src in report.get("sources", [])[:60]:
        print(f"   [{src['n']}] {src.get('title')} {src.get('display') or ''} | {src.get('source')} | "
              f"{src.get('concept') or ''} {src.get('accession') or ''} | inputs {src.get('inputs')}")
    if decision == "redo":
        call(f"/runs/{run_id}/approval", {"decision": "redo", "by": "check@lab",
                                          "note": sys.argv[5] if len(sys.argv) > 5 else
                                          "Shorten the Bottom line to two sentences and lead with free cash flow."})
        r = wait(run_id, {"awaiting_approval", "failed"})
        if r["status"] == "failed":
            print("FAILED after redo", r.get("error"))
            return
        print(f"\n== redone draft: {r['pending']['headline']}  ({r['pending']['verified']}/{r['pending']['total']} verified)")
        bottom = next((s for s in r["pending"]["sections"] if s["heading"] == "Bottom line"), {"claims": []})
        redone = {c["id"]: c for c in r["pending"]["claims"]}
        for cid in bottom["claims"]:
            print("  ", redone[cid]["text"])
        decision = "approve"
    call(f"/runs/{run_id}/approval", {"decision": decision, "by": "check@lab", "note": "e2e check"})
    r = wait(run_id, {"published", "rejected", "failed"})
    print("\nstatus", r["status"], r.get("error", ""), f"total {time.time() - t0:.0f} s")
    p = r.get("provenance")
    if p:
        # the batch summary (convert_s, facts) or the PROV-DIST record summary, whichever built the record
        print(json.dumps({k: v for k, v in p.items() if k != "parts" and not isinstance(v, (dict, list))}, indent=1))
        for part, v in (p.get("parts") or {}).items():
            print(part, "spans", v["spans"]["answered"], "| record", v["record"]["answered"],
                  "| conforms", v["record"]["conforms"], v["record"]["messages"][:3])
        print("merged", p["merged"]["triples"], "triples", p["merged"]["answered"], "conforms", p["merged"]["conforms"],
              p["merged"]["messages"][:3])
        print("merged spans", p["merged_spans"]["answered"])


if __name__ == "__main__":
    main()
