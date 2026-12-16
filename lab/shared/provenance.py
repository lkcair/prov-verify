"""The PROV-VOC record of a lab run: convert the ADK orchestrator and every plugin, join them across A2A, check,
close, and ask the competency questions.

Parts: runs/<run>/adk (the Google ADK workflow, its research team, and its A2A client) and one directory per plugin
reached over A2A (runs/<run>/langgraph for the filings desk). Each part is converted twice, by the format converter
of its spans alone and by its framework converter, as in PROV-VOC.
"""

import json
import logging
import time

from rdflib import OWL, RDF, RDFS, Graph, Literal, URIRef

from common import runlog
from provvoc import collab, pipeline
from provvoc.config import PAI, PROV
from provvoc.converters import otel_genai, lab, lab_adk
from provvoc.spans import seconds
from . import lineage, sealing

logger = logging.getLogger(__name__)


def _rows(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def _time(g, s, p):
    v = g.value(s, p)
    return seconds(str(v)) if v is not None else None


def web_trace(rec, adk_dir, events):
    """The searches and page reads the Claude CLI made inside each web_search tool call, as PROV-VOC steps."""
    call_span = {}
    for line in open(adk_dir / "spans.jsonl"):
        s = json.loads(line)
        cid = (s.get("attributes") or {}).get("gen_ai.tool.call.id")
        if cid and s.get("name", "").startswith("execute_tool"):
            call_span[cid] = s["context"]["span_id"]
    searcher = rec.node("agent", PROV.SoftwareAgent, "claude-cli-web", "Claude CLI web research (bridge search profile)")
    for e in events:
        if e["kind"] != "search_trace" or e.get("call_id") not in call_span:
            continue
        sid = call_span[e["call_id"]]
        tool_step, result = rec.iri("step", sid), rec.iri("entity", f"{sid}-result")
        call = rec.step(f"{sid}-search-model", PAI.ModelCall, tool_step, "web research model call", e["time"], e["time"],
                        "completed")
        rec.link(call, PROV.wasAssociatedWith, searcher)
        rec.link(call, PAI.usedModel, rec.model(e.get("model"), "anthropic"))
        usage = e.get("usage") or {}
        rec.set(call, PAI.inputTokens, usage.get("input_tokens"))
        rec.set(call, PAI.outputTokens, usage.get("output_tokens"))
        rec.set(call, PAI.cost, e.get("cost"))
        if e.get("authorization"):
            collab.authorize(rec, call, {"authorization": e["authorization"], "account": "claude-cli host login",
                                         "time": e["time"]})
        for n, use in enumerate(e.get("tool_uses") or [], start=1):
            arg = use.get("input") or {}
            what = arg.get("query") or arg.get("url") or ""
            step = rec.step(f"{sid}-web-{n}", PAI.ToolCall, call, f"{use.get('name')}: {what[:120]}", e["time"], e["time"],
                            "failed" if use.get("is_error") else "completed")
            rec.link(step, PAI.usedTool, rec.tool(use.get("name") or "web"))
            rec.link(step, PROV.wasAssociatedWith, searcher)
            if use.get("name") == "WebFetch" and arg.get("url"):
                # the page as WebFetch returned it (runs before that was kept hold the URL)
                page = rec.entity(f"{sid}-page-{n}", PROV.Entity, arg["url"], use.get("result") or arg["url"])
                rec.g.add((page, RDFS.seeAlso, URIRef(arg["url"])))
                rec.generated(page, step)
                rec.derived(result, page, "inferred")
            elif what:
                found = rec.entity(f"{sid}-search-{n}", PROV.Entity, f"search results for \"{what[:80]}\"", what)
                rec.generated(found, step)
                rec.derived(result, found, "inferred")


def join(main, plugin, turns):
    """Facts that link a plugin's record (reached over A2A) to the orchestrator's record."""
    j = Graph()
    main_agents = {main.local(a): a for a in main.g.subjects(RDF.type, PAI.Agent)}
    for a in plugin.g.subjects(RDF.type, PAI.Agent):
        if plugin.local(a) in main_agents:
            j.add((main_agents[plugin.local(a)], OWL.sameAs, a))
    main_people = {main.local(p): p for p in main.g.subjects(RDF.type, PROV.Person)}
    for p in plugin.g.subjects(RDF.type, PROV.Person):
        if plugin.local(p).startswith("requester-") and plugin.local(p) in main_people:
            j.add((main_people[plugin.local(p)], OWL.sameAs, p))
    # the plugin's user is whoever sent the A2A message: the orchestrator, on behalf of the requester
    j.add((plugin.iri("agent", "user"), PROV.actedOnBehalfOf, main.iri("agent", "user")))
    roots = [s for s in plugin.g.subjects(PAI.partOf, plugin.run)]
    for turn, _ in turns.values():
        handoff = main.g.value(turn, PROV.wasInformedBy)
        start = _time(main.g, handoff, PROV.startedAtTime) if handoff is not None else _time(main.g, turn, PROV.startedAtTime)
        end = _time(main.g, turn, PROV.endedAtTime)
        for r in roots:
            t = _time(plugin.g, r, PROV.startedAtTime)
            if t is not None and start is not None and start - 1 <= t <= (end or t) + 1:
                j.add((r, PAI.partOf, turn))
    # what the orchestrator received over A2A is what the plugin recorded, item by item
    for ent in plugin.g.subjects(RDF.type, PROV.Entity):
        loc = plugin.local(ent)
        if loc.startswith("evidence-"):
            mine = main.iri("entity", loc)
            if (mine, None, None) in main.g:
                q = URIRef(f"{mine}/derivation/plugin")
                j.add((mine, PROV.wasDerivedFrom, ent))
                j.add((mine, PROV.qualifiedDerivation, q))
                j.add((q, RDF.type, PROV.Derivation))
                j.add((q, PROV.entity, ent))
                j.add((q, PAI.knownBy, Literal("inferred")))
    return j


def _summary(name, g, run_iri):
    res = pipeline.check_and_close(g)
    answers = pipeline.ask(res["closed"], run_iri)
    return res, {"name": name, "triples": len(g), "closed": len(res["closed"]), "conforms": res["conforms"],
                 "messages": res["messages"], "close_s": res["close_s"],
                 "answered": [a["id"] for a in answers if a["answered"]]}, answers


def _facts(g):
    q = lambda cls: len(set(g.subjects(RDF.type, cls)))
    cost = sum(float(o) for o in g.objects(None, PAI.cost))
    tin = sum(int(o) for o in g.objects(None, PAI.inputTokens))
    tout = sum(int(o) for o in g.objects(None, PAI.outputTokens))
    return {"model_calls": q(PAI.ModelCall), "tool_calls": q(PAI.ToolCall), "agents": q(PAI.Agent),
            "agent_invocations": q(PAI.AgentInvocation), "checks": q(PAI.Check), "routings": q(PAI.Routing),
            "handoffs": q(PAI.Handoff), "memory_records": q(PAI.MemoryRecord), "effects": q(PAI.Effect),
            "cost_usd": round(cost, 4), "input_tokens": tin, "output_tokens": tout}


def record_run(run_id):
    d = runlog.RUNS / run_id
    t0 = time.perf_counter()
    desk_dir = d / "langgraph"
    desk_events = _rows(desk_dir / "events.jsonl") if (desk_dir / "events.jsonl").exists() else None
    adk_events = _rows(d / "adk" / "events.jsonl")
    main, turns, _ = lab_adk.convert(d / "adk", desk_events)
    web_trace(main, d / "adk", adk_events)
    main_spans = otel_genai.convert(d / "adk")
    (d / "adk" / "record.ttl").write_text(main.turtle())
    (d / "adk" / "spans.ttl").write_text(main_spans.turtle())
    parts = {"adk": (main, main_spans)}
    plugins = []
    if desk_events and (desk_dir / "spans.jsonl").exists():
        desk, _, _ = lab.convert(desk_dir, None)
        desk_spans = otel_genai.convert(desk_dir)
        (desk_dir / "record.ttl").write_text(desk.turtle())
        (desk_dir / "spans.ttl").write_text(desk_spans.turtle())
        parts["langgraph"] = (desk, desk_spans)
        plugins.append(desk)
    sealed = sealing.seal_parts(run_id, [(name, rec.g, str(rec.run)) for name, (rec, _) in parts.items()])
    (d / "adk" / "record.ttl").write_text(main.turtle())
    if "langgraph" in parts:
        (desk_dir / "record.ttl").write_text(parts["langgraph"][0].turtle())
    convert_s = round(time.perf_counter() - t0, 2)

    summary = {"run_id": run_id, "orchestrator": "google-adk", "convert_s": convert_s, "parts": {}, "chain": sealed}
    for name, (rec, spans) in parts.items():
        _, s_sum, _ = _summary(f"{name} spans", spans.g, str(spans.run))
        _, r_sum, _ = _summary(f"{name} record", rec.g, str(rec.run))
        summary["parts"][name] = {"spans": s_sum, "record": r_sum,
                                  "native_only": [c for c in r_sum["answered"] if c not in s_sum["answered"]]}

    merged, spans_merged = Graph(), Graph()
    merged.bind("provvoc", PAI)
    for rec, spans in parts.values():
        merged += rec.g
        spans_merged += spans.g
    for plugin in plugins:
        merged += join(main, plugin, turns)
    sealing.previous_node(merged, sealed)
    (d / "merged.ttl").write_text(merged.serialize(format="turtle"))
    try:
        (d / "lineage.json").write_text(json.dumps(lineage.build(merged), default=str))
    except Exception as exc:
        logger.error("lineage graph of %s failed: %s", run_id, exc, exc_info=True)
    m_res, m_sum, m_answers = _summary("merged record", merged, str(main.run))
    _, sm_sum, sm_answers = _summary("merged spans", spans_merged, str(main_spans.run))
    summary["merged"], summary["merged_spans"] = m_sum, sm_sum
    summary["native_only"] = [c for c in m_sum["answered"] if c not in sm_sum["answered"]]
    summary["facts"] = _facts(merged)
    summary["total_s"] = round(time.perf_counter() - t0, 2)
    (d / "questions-merged.json").write_text(json.dumps(m_answers, default=str))
    (d / "questions-spans.json").write_text(json.dumps(sm_answers, default=str))
    closed = m_res["closed"]
    for t in [t for t in closed if isinstance(t[0], Literal)]:
        closed.remove(t)
    closed.serialize(destination=str(d / "merged-closed.nt"), format="nt")
    logger.info("record of %s: %d triples, %d of %d answered (spans %d), %.1f s", run_id, m_sum["triples"],
                len(m_sum["answered"]), len(m_answers), len(sm_sum["answered"]), summary["total_s"])
    return summary


def questions_for(run_id, which="merged"):
    path = runlog.RUNS / run_id / f"questions-{'spans' if which == 'spans' else 'merged'}.json"
    try:
        return {"which": which, "questions": json.loads(path.read_text())}
    except OSError:
        return {"which": which, "questions": []}
