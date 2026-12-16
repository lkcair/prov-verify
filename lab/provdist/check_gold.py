"""Gold answers the same as a traversal of silver: sampled audits on every run in gold, every form timed.

For each run, sampled (u, v) pairs from its dependency edges (published sentences against the documents behind them,
and random pairs, half of them unreachable) are asked of every gold form and of silver; all must agree.

Usage: python -m provdist.check_gold [RUN_ID ...]   (inside labterminal-lab-prov; exits 1 on a disagreement)
"""

import json
import random
import statistics
import sys
from collections import defaultdict

from provdist.service import svc


def pairs(site, run, n=12, seed=5):
    rng = random.Random(seed)
    with site.reader().cursor() as cur:
        cur.execute("SELECT u.iri, v.iri FROM closure c JOIN vertex u ON u.id = c.u JOIN vertex v ON v.id = c.v "
                    "WHERE u.run = %s AND u.iri LIKE '%%/entity/claim-%%' AND v.shared ORDER BY u.iri, v.iri", (run,))
        far = cur.fetchall()
        cur.execute("SELECT iri FROM vertex WHERE run = %s OR shared ORDER BY id", (run,))
        allv = [r[0] for r in cur.fetchall()]
    out = rng.sample(far, min(len(far), n // 2))
    while len(out) < n and len(allv) > 1:
        out.append(tuple(rng.sample(allv, 2)))
    return out


def main(runs):
    # importing the service builds its gold and lake handles without starting the consumer
    bad, times = 0, defaultdict(list)
    for run in runs:
        site = svc.gold.sites[svc.gold.site_of(run)]
        yes = 0
        for u, v in pairs(site, run):
            a = svc.gold.audit(run, u, v, silver=svc.silver_audit)
            if not a["agree"]:
                bad += 1
                print(json.dumps({"run": run, "u": u, "v": v, "arms": a["arms"]}))
            yes += bool(a["answer"])
            for name, arm in a["arms"].items():
                if "ms" in arm:
                    times[name].append(arm["ms"])
        print(json.dumps({"run": run, "site": site.n, "audits": 12, "reachable": yes}))
    integrity = svc.gold.integrity()
    broken = sum(v["orphan_edges"] + v["edges_missing_from_closure"] for v in integrity.values())
    print(json.dumps({"median_ms": {k: round(statistics.median(v), 3) for k, v in times.items()},
                      "max_ms": {k: round(max(v), 3) for k, v in times.items()}, "disagreements": bad,
                      "integrity": integrity}))
    sys.exit(1 if bad or broken else 0)


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        from provdist import lake
        args = [r["run"] for r in lake.bronze().query("SELECT DISTINCT run FROM t ORDER BY run")]
    main(args)
