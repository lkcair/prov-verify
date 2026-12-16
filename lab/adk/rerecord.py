"""Rebuild the PROV-VOC record of a finished run and print how the frameworks joined.

Usage: python -m adk.rerecord RUN_ID
"""

import collections
import json
import sys

from common import runlog
from shared import provenance

if __name__ == "__main__":
    run_id = sys.argv[1]
    s = provenance.record_run(run_id)
    meta_p = runlog.RUNS / run_id / "meta.json"
    meta = json.loads(meta_p.read_text())
    meta["provenance"] = s
    meta.pop("provenance_error", None)
    meta_p.write_text(json.dumps(meta, default=str))
    print(json.dumps({k: s[k] for k in ("native_only", "facts", "total_s")}))
    for part, v in s["parts"].items():
        print(part, "spans", v["spans"]["answered"], "record", v["record"]["answered"], "conforms", v["record"]["conforms"],
              v["record"]["messages"][:3])
    print("merged", s["merged"]["answered"], "conforms", s["merged"]["conforms"], s["merged"]["messages"][:3])
    lin = json.loads((runlog.RUNS / run_id / "lineage.json").read_text())
    print("lineage", len(lin["nodes"]), "nodes", len(lin["edges"]), "edges",
          collections.Counter(n["framework"] for n in lin["nodes"]))
