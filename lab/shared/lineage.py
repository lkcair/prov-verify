"""The provenance graph the Lab draws, built from the run's merged PROV-VOC record.

Nodes are what a reader needs to follow the run: people and agents, agent runs, tool calls (including each web
search and page read), routing, handoffs over A2A, the approval, evidence and computed figures, the report's
sentences, the published report, and the source documents (filings, price series, web pages). Plumbing that only
carries data between them (tool arguments and results, raw messages, graph state) is folded away: an edge passes
through it, so lineage stays exact. Model calls fold into the activity that contains them, and their model, tokens,
cost, authorization, and account are kept in that activity's details. Per-sentence checks are kept on the sentence.
Edges point from a node to what it came from, using only asserted PROV relations.
"""

import logging
from collections import defaultdict
from urllib.parse import urlparse

from rdflib import OWL, RDF, RDFS, Graph, Literal, Namespace

from provvoc.config import COL, PAI, PROV

logger = logging.getLogger(__name__)
DCT = Namespace("http://purl.org/dc/terms/")
STEP_NAMES = {
    # the Google ADK workflow
    "intake": "Request received", "routing": "Routing among analysts", "analysts": "Analysts in parallel",
    "handoff": "Handoff to the writer", "write": "Writer drafts the report", "verify": "Verification",
    "research_more": "More research", "approval": "Human approval", "publish": "Publish",
    "lab_report": "Report workflow (Google ADK)", "research_director": "Research director (ADK agent)",
    "instrument": "Instrument resolved",
    # the LangGraph filings desk
    "graph invocation": "Filings desk run (LangGraph)", "filings": "Filings analysis", "solvency": "Solvency analysis",
    "note": "Filings note to memory",
    "brief": "Desk reply read from memory",
    # the earlier LangGraph orchestrator
    "coordinator": "Coordinator routes the request", "market": "Market analysis", "research": "Research",
    "writer": "Writer drafts the report",
}


def step_name(label):
    for prefix in ("invoke_node ", "invoke_workflow "):
        if label.startswith(prefix):
            return STEP_NAMES.get(label[len(prefix):])
    return STEP_NAMES.get(label)


def _local(iri):
    return str(iri).rsplit("/", 1)[-1]


def _framework(iri):
    s = str(iri)
    return "adk" if "/google-adk/" in s else "langgraph" if "/langgraph/" in s else "other"


def _lit(g, s, p):
    v = g.value(s, p)
    return str(v) if v is not None else None


def build(merged: Graph):
    g = merged
    types = defaultdict(set)
    for s, o in g.subject_objects(RDF.type):
        types[s].add(o)

    # one node per agent across frameworks: owl:sameAs aliases collapse to one id
    alias = {}
    for a, b in g.subject_objects(OWL.sameAs):
        root = alias.get(a, a)
        alias[b] = root
        alias.setdefault(a, root)

    # an item one framework received over A2A and the plugin's own record of it are drawn as one node
    by_local = defaultdict(list)
    for n in types:
        loc = _local(n)
        if loc.startswith("evidence-") and "/derivation/" not in str(n):
            by_local[loc].append(n)
    for loc, copies in by_local.items():
        if len(copies) > 1:
            keep = next((c for c in copies if "/google-adk/" in str(c)), copies[0])
            for c in copies:
                if c != keep:
                    alias[c] = keep

    def canon(n):
        return alias.get(n, n)

    def label(n):
        return _lit(g, n, RDFS.label) or _local(n)

    nodes, details = {}, {}

    def add(n, kind, typ, lab, extra=None):
        n = canon(n)
        if n in nodes:
            return n
        frameworks = {_framework(n)} | {_framework(a) for a, r in alias.items() if r == n}
        fw = "both" if {"adk", "langgraph"} <= frameworks else next(iter(frameworks - {"other"}), "other")
        nodes[n] = {"id": str(n), "kind": kind, "type": typ, "label": lab, "framework": fw,
                    "time": _lit(g, n, PROV.startedAtTime) or _lit(g, n, DCT.date)}
        details[n] = extra or {}
        return n

    # agents
    for n in list(types):
        t = types[n]
        if PROV.Person in t:
            who = label(n)
            add(n, "agent", "Person", "the requester" if who.startswith("requester-") or who == "user" else who)
        elif PAI.Agent in t or PROV.SoftwareAgent in t:
            add(n, "agent", "Software" if PROV.SoftwareAgent in t and PAI.Agent not in t else "AI agent", label(n))

    # activities
    claim_checks = defaultdict(list)
    for n in list(types):
        t = types[n]
        lab = label(n)
        if COL.Authorization in t:
            continue
        if PAI.Check in t and " of C" in lab:
            claim_checks[g.value(n, PAI.checked)].append(n)
            continue
        if PAI.Check in t:
            add(n, "activity", "Approval" if COL.Approval in t else "Check", "Human approval" if COL.Approval in t else lab)
        elif PAI.Handoff in t:
            add(n, "activity", "Handoff", lab if "message to" not in lab else f"A2A {lab}")
        elif PAI.Routing in t and PAI.AgentInvocation not in t and not step_name(lab):
            add(n, "activity", "Routing", lab)
        elif PAI.AgentInvocation in t:
            add(n, "activity", "Agent run", f"{lab} run")
        elif PAI.ToolCall in t:
            add(n, "activity", "Tool call", lab)
        elif PAI.MemoryAccess in t:
            add(n, "activity", "Memory access", lab)
        elif PAI.Step in t and step_name(lab):
            add(n, "activity", "Step", step_name(lab))

    # entities (a qualified derivation shares its last path segment with its source, so it is skipped by type)
    for n in list(types):
        t = types[n]
        loc = _local(n)
        if PROV.Derivation in t or "/derivation/" in str(n):
            continue
        if PAI.Effect in t:
            add(n, "entity", "Published report", "Published report")
        elif loc.startswith("evidence-"):
            kind = _lit(g, n, DCT.type) or "evidence"
            typ = {"filing": "SEC filing fact", "market": "Market data", "computed": "Computed figure",
                   "web": "Web finding", "news": "News headline"}.get(kind, "Evidence")
            add(n, "entity", typ, label(n))
        elif loc.startswith("claim-d"):
            # only the final wording of each sentence is drawn; earlier drafts go into its details
            if (None, PROV.wasRevisionOf, n) in g:
                continue
            earlier, cur = [], n
            while (cur, PROV.wasRevisionOf, None) in g:
                cur = g.value(cur, PROV.wasRevisionOf)
                earlier.append({"draft": _local(cur).split("-")[1][1:], "text": _lit(g, cur, PROV.value),
                                "checks": [f"{label(c)}: {_lit(g, c, PAI.outcome)}, {_lit(g, c, PAI.reason)}"
                                           for c in g.subjects(PAI.checked, cur)]})
            add(n, "entity", "Sentence", label(n), {"earlier_drafts": earlier} if earlier else None)
        elif PAI.MemoryRecord in t:
            add(n, "entity", "Memory note", label(n))
        elif PAI.Message in t and loc.startswith("a2a-"):
            add(n, "entity", "A2A message", label(n))
        elif "-page-" in loc:
            add(n, "entity", "Web page read", label(n))

    # source documents: where evidence and pages point to
    sources = {}
    for n in list(nodes):
        if nodes[n]["kind"] != "entity":
            continue
        for url in g.objects(n, RDFS.seeAlso):
            u = str(url)
            if u not in sources:
                p = urlparse(u)
                host = p.netloc.replace("www.", "")
                lab = {"data.sec.gov": "SEC XBRL API", "finance.yahoo.com": "Yahoo Finance price history"}.get(host)
                if not lab and host == "sec.gov":
                    parts = [x for x in p.path.split("/") if x]
                    doc = parts[-1] if not p.path.endswith("/") else f"accession {parts[-1]}"
                    lab = f"SEC filing {doc[:48]}"
                sources[u] = {"id": u, "kind": "entity", "type": "Source document", "label": lab or f"{host}{p.path[:40]}",
                              "framework": "other", "time": None}
    for u, node in sources.items():
        nodes[u] = node
        details[u] = {"url": u}

    kept = set(nodes)

    # containers: a folded activity belongs to its nearest kept ancestor
    parent = {s: o for s, o in g.subject_objects(PAI.partOf)}

    def owner(n, depth=0):
        n = canon(n)
        if n in kept:
            return n
        if depth > 12 or n not in parent:
            return None
        return owner(parent[n], depth + 1)

    # came-from relations, asserted only
    came = defaultdict(list)
    for s, o in g.subject_objects(PROV.wasGeneratedBy):
        came[s].append((o, "was generated by"))
    for s, o in g.subject_objects(PROV.used):
        came[s].append((o, "used"))
    for s, o in g.subject_objects(PROV.wasDerivedFrom):
        came[s].append((o, "was derived from"))
    for s, o in g.subject_objects(PROV.wasInformedBy):
        came[s].append((o, "was informed by"))
    for s, o in g.subject_objects(PAI.checked):
        came[s].append((o, "checked"))

    edges, seen = [], set()

    def link(a, b, rel):
        a, b = canon(a), canon(b)
        if a == b or a not in kept or b not in kept:
            return
        key = (str(a), str(b))
        if key not in seen:
            seen.add(key)
            edges.append({"src": str(a), "dst": str(b), "relation": rel})

    def follow(start):
        # walk came-from links through folded nodes until kept nodes are reached
        stack, visited = [(start, None)], set()
        while stack:
            n, rel = stack.pop()
            for o, r in came.get(n, []):
                target = owner(o) if (o, RDF.type, PROV.Activity) in g or PAI.ModelCall in types[o] else canon(o)
                if target is not None and target in kept and target != canon(start):
                    link(start, target, rel or r)
                elif o not in visited and len(visited) < 400:
                    visited.add(o)
                    stack.append((o, rel or r))

    for n in list(kept):
        if n in sources:
            continue
        # folded children of a kept activity lend it their links
        follow(n)
        for child, par in parent.items():
            if canon(par) == n and canon(child) not in kept:
                for o, r in came.get(child, []):
                    t = owner(o) if PAI.ModelCall in types[o] or (o, RDF.type, PROV.Activity) in g else canon(o)
                    if t is not None and t in kept and t != n:
                        link(n, t, r)
                    elif t is None or t not in kept:
                        for o2, r2 in came.get(o, []):
                            link(n, owner(o2) or canon(o2), r)
        for url in g.objects(n, RDFS.seeAlso):
            link(n, URIRef_str(url), "is recorded at")
        for agent in g.objects(n, PROV.wasAssociatedWith):
            link(n, agent, "was associated with")
        for agent in g.objects(n, PROV.wasAttributedTo):
            link(n, agent, "was attributed to")
        for agent in g.objects(n, PROV.actedOnBehalfOf):
            link(n, agent, "acted on behalf of")
        par = parent.get(n)
        if par is not None and owner(par) not in (None, n) and nodes[n]["kind"] == "activity":
            link(n, owner(par), "is part of")

    # details: every literal of a node, plus what folded into it
    for n, node in nodes.items():
        if n in sources:
            continue
        d = details[n]
        if not isinstance(d, dict):
            d = details[n] = {}
        for p, o in g.predicate_objects(n):
            if isinstance(o, Literal):
                d[_local(p).split("#")[-1]] = str(o)
            elif p == RDFS.seeAlso:
                d.setdefault("links", []).append(str(o))
        calls = [c for c, par in parent.items() if owner(par) == n and PAI.ModelCall in types[c]]
        if calls:
            d["model_calls"] = len(calls)
            d["models"] = sorted({label(m) for c in calls for m in g.objects(c, PAI.usedModel)})
            d["input_tokens"] = sum(int(o) for c in calls for o in g.objects(c, PAI.inputTokens))
            d["output_tokens"] = sum(int(o) for c in calls for o in g.objects(c, PAI.outputTokens))
            cost = [float(o) for c in calls for o in g.objects(c, PAI.cost)]
            if cost:
                d["cost_usd"] = round(sum(cost), 4)
            rules = {str(r) for c in calls for a in g.subjects(COL.authorized, c) for r in g.objects(a, COL.decisionSource)}
            if rules:
                d["authorization"] = sorted(rules)
            accounts = {label(x) for c in calls for x in g.objects(c, COL.account)}
            if accounts:
                d["account"] = sorted(accounts)
        if n in claim_checks:
            d["checks"] = [{"by": label(g.value(c, PROV.wasAssociatedWith)), "method": label(c).split(" of ")[0],
                            "outcome": _lit(g, c, PAI.outcome), "reason": _lit(g, c, PAI.reason),
                            "draft": _lit(g, c, PAI.iteration)} for c in claim_checks[n]]
        node["detail"] = d
    for u in sources:
        nodes[u]["detail"] = details[u]
    logger.info("lineage graph: %d nodes, %d edges", len(nodes), len(edges))
    return {"nodes": list(nodes.values()), "edges": edges}


def URIRef_str(u):
    return str(u)
