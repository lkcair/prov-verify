"""Silver rule for the facts that link a plugin's record to the orchestrator's (shared/provenance.join), over the two
parts' current facts: the same agents and people, the plugin's run as part of the A2A turn that asked for it, and the
evidence the orchestrator received as derived from the plugin's own record of it.
"""

from rdflib import OWL, RDF, Literal, URIRef

from provvoc.config import PAI, PROV
from provvoc.spans import seconds


def local(node):
    from urllib.parse import unquote
    return unquote(str(node).rsplit("/", 1)[-1])


def iri(base, kind, name):
    from urllib.parse import quote
    return URIRef(f"{base}{kind}/{quote(str(name), safe='')}")


def _time(g, s, p):
    v = g.value(s, p)
    return seconds(str(v)) if v is not None else None


def turns(state):
    """The A2A turns the orchestrator's record holds: one per message a plugin answered."""
    from provdist.rules_lab import _a2a_inputs

    class Self:
        p, st = state.adk, state
    rows, starts, complete = _a2a_inputs(Self)
    if not complete:
        return []
    out = []
    for r in rows:
        if r["direction"] == "response" and r.get("body") and ((r["body"].get("result") or {}).get("task")):
            out.append(iri(state.adk.base, "step", f"a2a-task-{r['body']['result']['task']['id']}"))
    return out


def join(b, sealed, state, main, plugin):
    if state.langgraph.head is None or state.adk.head is None:
        return sealed
    mb, pb = state.adk.base, state.langgraph.base
    main_agents = {local(a): a for a in main.subjects(RDF.type, PAI.Agent)}
    for a in plugin.subjects(RDF.type, PAI.Agent):
        if local(a) in main_agents:
            b.g.add((main_agents[local(a)], OWL.sameAs, a))
    main_people = {local(p): p for p in main.subjects(RDF.type, PROV.Person)}
    for p in plugin.subjects(RDF.type, PROV.Person):
        if local(p).startswith("requester-") and local(p) in main_people:
            b.g.add((main_people[local(p)], OWL.sameAs, p))
    b.g.add((iri(pb, "agent", "user"), PROV.actedOnBehalfOf, iri(mb, "agent", "user")))
    plugin_run = URIRef(pb + "run")
    roots = list(plugin.subjects(PAI.partOf, plugin_run))
    for turn in turns(state):
        handoff = main.value(turn, PROV.wasInformedBy)
        start = _time(main, handoff, PROV.startedAtTime) if handoff is not None else _time(main, turn, PROV.startedAtTime)
        end = _time(main, turn, PROV.endedAtTime)
        for r in roots:
            t = _time(plugin, r, PROV.startedAtTime)
            if t is not None and start is not None and start - 1 <= t <= (end or t) + 1:
                b.g.add((r, PAI.partOf, turn))
    for ent in plugin.subjects(RDF.type, PROV.Entity):
        loc = local(ent)
        if loc.startswith("evidence-"):
            mine = iri(mb, "entity", loc)
            if (mine, None, None) in main:
                q = URIRef(f"{mine}/derivation/plugin")
                b.g.add((mine, PROV.wasDerivedFrom, ent))
                b.g.add((mine, PROV.qualifiedDerivation, q))
                b.g.add((q, RDF.type, PROV.Derivation))
                b.g.add((q, PROV.entity, ent))
                b.g.add((q, PAI.knownBy, Literal("inferred")))
    return sealed
