"""Rebuild gold from silver through the service (run inside labterminal-lab): every site and Neo4j cleared, then
every run's dependency edges from its current silver facts, then the integrity counts.

Usage: python -m provdist.rebuild_gold
"""

import json
import urllib.request

if __name__ == "__main__":
    req = urllib.request.Request("http://labterminal-lab-prov:8003/gold/rebuild", method="POST")
    out = json.loads(urllib.request.urlopen(req, timeout=3000).read())
    print(sum(v.get("inserted", 0) for v in out["runs"].values()), "edges from", len(out["runs"]), "runs; failed:",
          [k for k, v in out["runs"].items() if "error" in v])
    print(json.dumps(out["integrity"]))
