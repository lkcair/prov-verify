"""Send every recorded Google ADK run that bronze does not hold through the stream, sealed (run inside labterminal-lab).

Usage: python -m provdist.backfill
"""

import json
import urllib.request

from common import runlog

PROV = "http://labterminal-lab-prov:8003"


def held():
    with urllib.request.urlopen(f"{PROV}/layers", timeout=60) as r:
        return json.loads(r.read())


if __name__ == "__main__":
    runs = sorted(p.name for p in runlog.RUNS.iterdir()
                  if (p / "adk" / "events.jsonl").exists() and (p / "adk" / "spans.jsonl").exists()
                  and json.loads((p / "meta.json").read_text()).get("orchestrator") == "google-adk"
                  and json.loads((p / "meta.json").read_text()).get("status") not in ("running", "queued", "recording"))
    for run in runs:
        req = urllib.request.Request(f"{PROV}/replay/{run}", method="POST")
        with urllib.request.urlopen(req, timeout=120) as r:
            print(r.read().decode())
    print(json.dumps(held()["runs"]))
