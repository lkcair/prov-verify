"""Live check of the Why endpoints. Usage: python3 lab/check_why.py RUN_ID AUDIT_CLAIM SHAPLEY_CLAIM CF_CLAIM"""

import json
import sys
import time
import urllib.request

API = "http://127.0.0.1:4026"


def call(path, body=None):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None,
                                 method="POST" if body is not None else "GET",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def wait(run_id, job_id):
    while True:
        job = next(j for j in call(f"/runs/{run_id}/why")["jobs"] if j["job_id"] == job_id)
        if job["status"] != "running":
            return job
        time.sleep(8)


if __name__ == "__main__":
    run_id, a, s, c = sys.argv[1:5]
    audit = call(f"/runs/{run_id}/claims/{a}/audit")
    print("AUDIT", a, audit.get("text"), "|", audit.get("trust"))
    for q in audit.get("questions", []):
        print(f"  {q['question']} ({q['count']})")
        for r in q["rows"][:5]:
            print("     ", {k: (v[:90] if isinstance(v, str) else v) for k, v in r.items()})
    t = time.time()
    job = wait(run_id, call(f"/runs/{run_id}/why", {"claim_id": s, "method": "shapley", "by": "check@lab"})["job_id"])
    print(f"\nSHAPLEY {s} {job['status']} {time.time() - t:.0f} s", job.get("error", ""))
    print(json.dumps(job.get("result"), indent=1)[:2500])
    t = time.time()
    job = wait(run_id, call(f"/runs/{run_id}/why", {"claim_id": c, "method": "counterfactual", "repeats": 3,
                                                    "by": "check@lab"})["job_id"])
    print(f"\nCOUNTERFACTUAL {c} {job['status']} {time.time() - t:.0f} s", job.get("error", ""))
    print(json.dumps(job.get("result"), indent=1)[:2000])
