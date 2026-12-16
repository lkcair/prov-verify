"""Follow one recorded span or event of a run through every layer, with identifiers and times.

    python -m provdist.trace <run> <span or event id> [--json]

Bronze: the raw record (stream id, when the producer wrote it, when the consumer took it, arrival order). Silver: every
fact whose subject or object carries the id, with its operation (assert or retract), event time, commit time, and the
watermark at commit. Gold: the dependency edges among those items on the run's site. Record: the facts in the sealed
record (merged.ttl), the relations the OWL 2 RL closure adds (merged-closed.nt), and the seal of each part (chain).
Read only: nothing is written.
"""

import json
import re
import sys
from datetime import datetime, timezone

from common import runlog
from provdist import lake
from provdist.gold import Gold

PAI = "https://w3id.org/prov-voc#"
INFERRED = (f"<{PAI}dependsOn>", f"<{PAI}accountableAgent>", f"<{PAI}derivedFrom>", f"<{PAI}informedBy>")


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds") if t else None


def short(x, n=110):
    x = str(x)
    x = re.sub(r"https://w3id\.org/prov-voc/run/[^/]+/[^/]+/", "run:", x)
    return x if len(x) <= n else x[: n - 3] + "..."


def trace(run, ident):
    out = {"run": run, "id": ident}
    b, s = lake.bronze(), lake.silver()
    like = f"%{ident}%"
    rows = b.query("SELECT stream_id, part, source, emitted, ingested, arrival, payload FROM t WHERE run = ? AND "
                   "payload LIKE ? ORDER BY arrival", (run, like))
    out["bronze"] = [{"stream_id": r["stream_id"], "part": r["part"], "source": r["source"], "emitted": iso(r["emitted"]),
                      "ingested": iso(r["ingested"]), "arrival": r["arrival"],
                      "name": (json.loads(r["payload"]).get("name") or json.loads(r["payload"]).get("kind"))
                      if r["payload"].startswith("{") else None} for r in rows[:6]]
    out["bronze_count"] = len(rows)
    facts = s.query("SELECT part, s, p, o, op, event_time, committed, watermark, record FROM t WHERE run = ? AND "
                    "(s LIKE ? OR o LIKE ?) ORDER BY committed", (run, like, like), keys={"runbucket": lake.bucket_of(run)})
    out["silver_count"] = {"assert": sum(f["op"] == "assert" for f in facts), "retract": sum(f["op"] == "retract" for f in facts)}
    commits = sorted({f["committed"] for f in facts})
    out["silver_commits"] = [iso(c) for c in commits[:5]]
    out["silver"] = [{"op": f["op"], "s": short(f["s"]), "p": short(f["p"], 60), "o": short(f["o"]),
                      "event_time": iso(f["event_time"]), "committed": iso(f["committed"]),
                      "watermark": iso(f["watermark"]), "from_records": f.get("record")} for f in facts[:12]]
    iris = sorted({x.strip("<>") for f in facts for x in (f["s"], f["o"]) if ident in x and x.startswith("<")})
    out["iris"] = [short(i) for i in iris]
    gold = Gold()
    n = gold.site_of(run)
    site = gold.sites[n]
    cur = site.reader().cursor()
    cur.execute("SELECT id, iri FROM vertex WHERE iri = ANY(%s)", (iris,))
    ids = dict(cur.fetchall())
    edges = []
    if ids:
        cur.execute("SELECT a.iri, b.iri FROM adjacency e JOIN vertex a ON a.id = e.u JOIN vertex b ON b.id = e.v "
                    "WHERE e.u = ANY(%s) OR e.v = ANY(%s)", (list(ids), list(ids)))
        edges = cur.fetchall()
        cur.execute("SELECT count(*) FROM closure WHERE u = ANY(%s)", (list(ids),))
        reach = cur.fetchone()[0]
    else:
        reach = 0
    out["gold"] = {"site": n, "vertices": len(ids), "edges": [[short(u), short(v)] for u, v in edges[:10]],
                   "edge_count": len(edges), "ancestors_in_closure": reach}
    d = runlog.RUNS / run
    merged = (d / "merged.ttl").read_text() if (d / "merged.ttl").exists() else ""
    out["record_lines"] = sum(ident in line for line in merged.splitlines())
    closed = []
    if (d / "merged-closed.nt").exists():
        with open(d / "merged-closed.nt") as fh:
            for line in fh:
                if ident in line and any(p in line for p in INFERRED):
                    closed.append(line)
    out["inferred"] = {"count": len(closed), "examples": [short(x.strip(), 220) for x in closed[:5]]}
    chain = runlog.RUNS / "chain.jsonl"
    out["seal"] = [json.loads(x) for x in chain.read_text().splitlines() if f'"{run}"' in x] if chain.exists() else []
    if rows and facts:
        e0 = rows[0]["emitted"]
        out["latency_s"] = {"to_bronze": round(rows[0]["ingested"] - e0, 3), "to_silver": round(commits[0] - e0, 3)}
        if out["seal"]:
            sealed = datetime.fromisoformat(out["seal"][0]["sealed"]).timestamp()
            out["latency_s"]["to_seal"] = round(sealed - e0, 1)
    return out


if __name__ == "__main__":
    result = trace(sys.argv[1], sys.argv[2])
    print(json.dumps(result, indent=1, default=str))
