"""A live run through the layers: provenance must reach bronze, silver, and gold while the run works, and the record at
the seal must come from silver. Optionally restarts the provenance service mid-run (recovery from bronze).

Usage (host): python3 lab/provdist/check_live.py TICKER [--restart] [--fault desk_retry]
"""

import json
import subprocess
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


def layers(run_id):
    try:
        l = call(f"/runs/{run_id}/layers")
    except Exception as exc:
        return {"error": str(exc)[:80]}
    b = sum(r["n"] for r in l.get("bronze") or [])
    s = sum(r["n"] for r in l.get("silver") or [] if r["op"] == "assert")
    x = sum(r["n"] for r in l.get("silver") or [] if r["op"] == "retract")
    return {"bronze": b, "silver_asserted": s, "silver_retracted": x, "gold_edges": (l.get("gold") or {}).get("edges"),
            "watermark": (l.get("conformer") or {}).get("watermark"), "record": l.get("record")}


def main():
    ticker = sys.argv[1]
    restart = "--restart" in sys.argv
    fault = sys.argv[sys.argv.index("--fault") + 1] if "--fault" in sys.argv else ""
    t0 = time.time()
    run_id = call("/runs", {"ticker": ticker, "requester": "check@lab", "fault": fault})["run_id"]
    print("run", run_id, flush=True)
    restarted = False
    while True:
        meta = call(f"/runs/{run_id}")
        l = layers(run_id)
        print(f"{time.time() - t0:5.0f}s {meta['status']:18s} {json.dumps(l)}", flush=True)
        if restart and not restarted and time.time() - t0 > 60:
            subprocess.run(["docker", "restart", "labterminal-lab-prov"], check=True, capture_output=True)
            print("      provenance service restarted", flush=True)
            restarted = True
        if meta["status"] == "awaiting_approval":
            call(f"/runs/{run_id}/approval", {"decision": "approve", "by": "check@lab", "note": "live check"})
        if meta["status"] in ("published", "rejected", "failed"):
            break
        time.sleep(15)
    p = meta.get("provenance") or {}
    print(json.dumps({"status": meta["status"], "source": p.get("source"), "answered": (p.get("merged") or {}).get("answered"),
                      "conforms": (p.get("merged") or {}).get("conforms"), "facts": (p.get("merged") or {}).get("triples"),
                      "layers": p.get("layers", {}).get("gold"), "error": meta.get("error"),
                      "provenance_error": meta.get("provenance_error"), "total_s": round(time.time() - t0)}))


if __name__ == "__main__":
    main()
