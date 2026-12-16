"""Any read-only SPARQL query over one run's closed record (with its explanations), for the Questions section.

The query runs in a child process that is killed after TIMEOUT_S, so a heavy query cannot hold the service; SERVICE
(a query that reaches another endpoint) is refused, and at most ROWS rows come back.
"""

import logging
import multiprocessing as mp
import re

from rdflib import Graph

from common import runlog

logger = logging.getLogger(__name__)
TIMEOUT_S = 20
ROWS = 200
PREFIXES = """PREFIX provvoc: <https://w3id.org/prov-voc#>
PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX col: <https://w3id.org/prov-voc-collab#>
PREFIX pplan: <http://purl.org/net/p-plan#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX dcterms: <http://purl.org/dc/terms/>
"""


def _work(run_id, query, out):
    try:
        d = runlog.RUNS / run_id
        g = Graph().parse(str(d / "merged-closed.nt"), format="nt")
        if (d / "why.ttl").exists():
            g.parse(str(d / "why.ttl"), format="turtle")
        res = g.query(query)
        if res.type == "ASK":
            out.put({"ask": bool(res.askAnswer)})
            return
        names = [str(v) for v in res.vars or []]
        rows = []
        for r in res:
            rows.append({k: (str(r[k]) if r[k] is not None else None) for k in names})
            if len(rows) > ROWS:
                break
        out.put({"vars": names, "rows": rows[:ROWS], "truncated": len(rows) > ROWS})
    except Exception as exc:
        out.put({"error": f"{type(exc).__name__}: {str(exc)[:300]}"})


def run(run_id, query):
    logger.info("sparql on %s: %d characters", run_id, len(query))
    if re.search(r"\bSERVICE\b", query, re.I):
        return {"error": "SERVICE is not allowed: the query reads this run's record only"}
    if not re.search(r"^\s*(PREFIX\s+[\w-]*:\s*<[^>]*>\s*)*(SELECT|ASK)\b", PREFIXES + query, re.I):
        return {"error": "only SELECT and ASK queries"}
    if not (runlog.RUNS / run_id / "merged-closed.nt").exists():
        return {"error": "the record is not ready"}
    ctx = mp.get_context("fork")
    out = ctx.Queue()
    proc = ctx.Process(target=_work, args=(run_id, PREFIXES + query, out), daemon=True)
    proc.start()
    proc.join(TIMEOUT_S)
    if proc.is_alive():
        proc.kill()
        proc.join()
        logger.warning("sparql on %s stopped after %d s", run_id, TIMEOUT_S)
        return {"error": f"the query took longer than {TIMEOUT_S} s and was stopped"}
    try:
        return out.get(timeout=2)
    except Exception:
        return {"error": "the query returned nothing"}
