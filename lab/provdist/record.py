"""The PROV-VOC record of a run, materialized from silver once the run is sealed.

Silver holds the facts; this view checks them against the shapes, closes them under OWL 2 RL, asks the competency
questions, and writes the files the Lab reads (merged.ttl, lineage.json, the answers), as the batch record did. The
spans-only record, which says what OpenTelemetry alone would answer, is converted from the spans in bronze.
"""

import json
import logging
import tempfile
import time
from pathlib import Path

from rdflib import Graph, Literal

from common import runlog
from provvoc.config import PAI
from provvoc.converters import otel_genai
from shared import lineage, provenance, sealing

logger = logging.getLogger(__name__)


def facts_graph(rows):
    """Silver keeps each fact as rdflib writes its terms (Turtle, long strings in triple quotes), and the Turtle parser
    reads every escape back exactly; rdflib's from_n3 read an escaped quote inside a literal as a backslash and a quote,
    which changed the literal and its digest."""
    g = Graph()
    g.bind("provvoc", PAI)
    if rows:
        g.parse(data="".join(f'{r["s"]} {r["p"]} {r["o"]} .\n' for r in rows), format="turtle")
    return g


def spans_graph(lake_bronze, run_id, part):
    rows = lake_bronze.query("SELECT payload FROM t WHERE run = ? AND part = ? AND source = 'span' ORDER BY arrival",
                             (run_id, part), keys={"source": "span"})
    if not rows:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp) / run_id
        d.mkdir()
        (d / "spans.jsonl").write_text("\n".join(r["payload"] for r in rows) + "\n")
        return otel_genai.convert(d)


def materialize(run_id, silver_rows, lake_bronze):
    """silver_rows: the run's current facts [{part, s, p, o}]. Writes the record files; returns the summary."""
    t0 = time.perf_counter()
    d = runlog.RUNS / run_id
    by_part = {}
    for r in silver_rows:
        by_part.setdefault(r["part"], []).append(r)
    graphs = {p: facts_graph(rows) for p, rows in by_part.items()}
    summary = {"run_id": run_id, "orchestrator": "google-adk", "source": "silver", "parts": {},
               "silver_facts": {p: len(g) for p, g in graphs.items()}}
    main_run = f"https://w3id.org/prov-voc/run/google-adk/adk-{run_id}/run"
    runs = {"adk": main_run, "langgraph": f"https://w3id.org/prov-voc/run/langgraph/desk-{run_id}/run"}
    # each part record is finished and sealed into the chain before anything reads it
    sealed = sealing.seal_parts(run_id, [(part, graphs[part], runs[part]) for part in ("adk", "langgraph")
                                         if part in graphs])
    summary["chain"] = sealed
    spans_merged = Graph()
    for part in ("adk", "langgraph"):
        if part not in graphs:
            continue
        sg = spans_graph(lake_bronze, run_id, part)
        (d / part).mkdir(parents=True, exist_ok=True)
        (d / part / "record.ttl").write_text(graphs[part].serialize(format="turtle"))
        if sg is not None:
            (d / part / "spans.ttl").write_text(sg.turtle())
            spans_merged += sg.g
            _, s_sum, _ = provenance._summary(f"{part} spans", sg.g, str(sg.run))
        else:
            s_sum = {"answered": []}
        _, r_sum, _ = provenance._summary(f"{part} record", graphs[part], runs[part])
        summary["parts"][part] = {"spans": s_sum, "record": r_sum,
                                  "native_only": [c for c in r_sum["answered"] if c not in s_sum["answered"]]}
    merged = Graph()
    merged.bind("provvoc", PAI)
    for g in graphs.values():
        merged += g
    sealing.previous_node(merged, sealed)
    (d / "merged.ttl").write_text(merged.serialize(format="turtle"))
    try:
        (d / "lineage.json").write_text(json.dumps(lineage.build(merged), default=str))
    except Exception as exc:
        logger.error("lineage graph of %s failed: %s", run_id, exc, exc_info=True)
    m_res, m_sum, m_answers = provenance._summary("merged record", merged, main_run)
    sm_sum, sm_answers = {"answered": []}, []
    if len(spans_merged):
        _, sm_sum, sm_answers = provenance._summary("merged spans", spans_merged, main_run)
    summary["merged"], summary["merged_spans"] = m_sum, sm_sum
    summary["native_only"] = [c for c in m_sum["answered"] if c not in sm_sum["answered"]]
    summary["facts"] = provenance._facts(merged)
    summary["total_s"] = round(time.perf_counter() - t0, 2)
    (d / "questions-merged.json").write_text(json.dumps(m_answers, default=str))
    (d / "questions-spans.json").write_text(json.dumps(sm_answers, default=str))
    closed = m_res["closed"]
    for t in [t for t in closed if isinstance(t[0], Literal)]:
        closed.remove(t)
    closed.serialize(destination=str(d / "merged-closed.nt"), format="nt")
    logger.info("record of %s from silver: %d facts, %d of %d answered, %.1f s", run_id, len(merged),
                len(m_sum["answered"]), len(m_answers), summary["total_s"])
    return summary
