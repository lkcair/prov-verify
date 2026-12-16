import hashlib
import json

from rdflib import RDF, XSD, Literal, Namespace, URIRef

from .config import PAI, PROV, ROOT
from .spans import read, seconds

DPV = Namespace("https://w3id.org/dpv#")
AIACT = Namespace("https://w3id.org/dpv/legal/eu/aiact#")
DEPLOYMENT = ROOT / "data" / "deployment.json"
INSTRUCTIONS = ("gen_ai.system_instructions", "gen_ai.agent.description")
TOOLS = ("gen_ai.tool.definitions", "gen_ai.agent.tools")
SETTINGS = (PAI.temperature, PAI.topP, PAI.maxTokens, PAI.seed)
DEFINITIONS = ("agents", "pipeline", "workflow", "graph", "flow", "models")


def sha256(text):
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def declare(rec, d):
    run = rec.run
    deployer = rec.node("agent", PROV.Organization, "deployer", d["deployer"])
    rec.g.add((deployer, RDF.type, AIACT.AIDeployer))
    provider = rec.node("agent", PROV.Organization, "provider", d["provider"])
    rec.g.add((provider, RDF.type, AIACT.AIProvider))
    rec.link(run, PROV.wasAssociatedWith, deployer)
    rec.link(run, PROV.wasAssociatedWith, provider)
    for agent in list(rec.g.subjects(RDF.type, PAI.Agent)):
        rec.link(agent, PROV.actedOnBehalfOf, deployer)
    for name in d.get("overseers", []):
        person = rec.iri("agent", name)
        if (person, RDF.type, PROV.Person) in rec.g:
            rec.g.add((person, RDF.type, AIACT.HumanOverseer))
    for check in list(rec.g.subjects(RDF.type, PAI.Check)):
        if any((p, RDF.type, PROV.Person) in rec.g for p in rec.g.objects(check, PROV.wasAssociatedWith)):
            stop = str(rec.g.value(check, PAI.outcome)) == "cancel"
            rec.link(
                check,
                DPV.hasHumanInvolvement,
                DPV.HumanInvolvementForIntervention if stop else DPV.HumanInvolvementForVerification,
            )
    for name in d.get("data_subjects", []):
        person = rec.iri("agent", name)
        if (person, RDF.type, PROV.Person) in rec.g:
            rec.g.add((person, RDF.type, DPV.DataSubject))
            rec.link(run, DPV.hasDataSubject, person)
    purpose = rec.node("purpose", DPV[d["purpose"]["class"]], "", d["purpose"]["label"])
    rec.link(run, DPV.hasPurpose, purpose)
    data = rec.node("personal-data", DPV.PersonalData, "", d["personal_data"])
    rec.link(run, DPV.hasPersonalData, data)
    kept = rec.node("retention", DPV.StorageDuration)
    rec.g.add((kept, RDF.type, DPV.TemporalDuration))
    rec.g.add((kept, RDF.value, Literal(d["retention"], datatype=XSD.duration)))
    rec.link(run, DPV.hasStorageCondition, kept)


def span_settings(run_dir):
    spans = read(run_dir / "spans.jsonl")
    by_id = {s["id"]: s for s in spans}

    def agent_name(s):
        while s is not None:
            name = s["attrs"].get("gen_ai.agent.name")
            if name:
                return str(name)
            s = by_id.get(s["parent"])

    found = []
    for s in spans:
        a = s["attrs"]
        instructions = [str(a[k]) for k in INSTRUCTIONS if a.get(k)]
        instructions += [
            str(a[k.replace(".role", ".content")])
            for k in a
            if k.startswith("llm.input_messages.")
            and k.endswith(".message.role")
            and a[k] == "system"
            and a.get(k.replace(".role", ".content"))
        ]
        tools = [str(a[k]) for k in TOOLS if a.get(k)]
        tools += [str(v) for k, v in a.items() if k.startswith("llm.tools.") and k.endswith(".tool.json_schema")]
        if instructions or tools:
            found.append((s["id"], agent_name(s), s["start"], s["end"], instructions, tools))
    return found


def declared(run_dir):
    path = run_dir / "events.jsonl"
    if not path.exists():
        return []
    sources = []
    for line in path.read_text().splitlines():
        e = json.loads(line) if line.strip() else {}
        if e.get("kind") in DEFINITIONS:
            sources.append({k: v for k, v in e.items() if k not in ("time", "kind")})
        elif e.get("kind") == "run" and isinstance(e.get("agents"), dict):
            sources.append(e["agents"])
        elif e.get("kind") == "a2a" and str(e.get("path", "")).endswith("agent-card.json") and e.get("body"):
            sources.append(e["body"])
    return sources


def definitions_of(name, value, found):
    if isinstance(value, dict):
        if value.get("name") == name:
            found.add(canonical(value))
        for k, v in value.items():
            if k == name or str(k).split("#")[0] == name:
                found.add(canonical(v))
            definitions_of(name, v, found)
    elif isinstance(value, list):
        for v in value:
            definitions_of(name, v, found)


def system_parts(value):
    try:
        messages = json.loads(value)
    except (TypeError, ValueError):
        return []
    return (
        [canonical(m) for m in messages if isinstance(m, dict) and m.get("role") == "system"]
        if isinstance(messages, list)
        else []
    )


def configurations(rec, run_dir):
    g = rec.g
    agents = {}
    for call in g.subjects(RDF.type, PAI.ModelCall):
        for agent in g.objects(call, PROV.wasAssociatedWith):
            if (agent, RDF.type, PAI.Agent) not in g:
                continue
            c = agents.setdefault(
                agent, {"models": set(), "settings": set(), "instructions": set(), "tools": set(), "declared": set()}
            )
            c["models"].update(rec.local(m) for m in g.objects(call, PAI.usedModel))
            c["settings"].add(
                canonical([str(g.value(call, p)) if g.value(call, p) is not None else None for p in SETTINGS])
            )
            for message in g.objects(call, PROV.used):
                c["instructions"].update(system_parts(g.value(message, PROV.value)))
    calls = {rec.local(c): c for c in g.subjects(RDF.type, PAI.ModelCall)}
    times = [
        (seconds(g.value(c, PROV.startedAtTime)), seconds(g.value(c, PROV.endedAtTime)), c)
        for c in calls.values()
        if g.value(c, PROV.startedAtTime) and g.value(c, PROV.endedAtTime)
    ]
    names = {rec.local(a): a for a in agents}
    if (run_dir / "spans.jsonl").exists():
        for span, name, start, end, instructions, tools in span_settings(run_dir):
            call = calls.get(span)
            if call is None and name not in names and start and end:
                s, e = seconds(start), seconds(end)
                best = max(((min(e, ce) - max(s, cs), c) for cs, ce, c in times), default=(0, None), key=lambda x: x[0])
                call = best[1] if best[0] > 0 else None
            agent = g.value(call, PROV.wasAssociatedWith) if call is not None else names.get(name)
            if agent in agents:
                agents[agent]["instructions"].update(instructions)
                agents[agent]["tools"].update(tools)
    sources = declared(run_dir)
    for agent, c in agents.items():
        for source in sources:
            definitions_of(rec.local(agent), source, c["declared"])
    for agent, c in agents.items():
        rec.set(
            agent, PAI.digest, sha256(canonical({"name": rec.local(agent), **{k: sorted(v) for k, v in c.items()}}))
        )


def content(rec):
    for s, value in list(rec.g.subject_objects(PROV.value)):
        if (s, PAI.digest, None) not in rec.g:
            rec.set(s, PAI.digest, sha256(str(value)))


ECHAR = {"\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r", '"': '\\"', "\\": "\\\\"}


def escaped(text):
    out = []
    for ch in text:
        c = ord(ch)
        if ch in ECHAR:
            out.append(ECHAR[ch])
        elif (
            c <= 0x7
            or c == 0xB
            or 0xE <= c <= 0x1F
            or c == 0x7F
            or c == 0
            or 0xD800 <= c <= 0xDFFF
            or c in (0xFFFE, 0xFFFF)
        ):
            out.append(f"\\u{c:04X}")
        else:
            out.append(ch)
    return "".join(out)


def term(t):
    if isinstance(t, URIRef):
        return f"<{t}>"
    if isinstance(t, Literal):
        if t.language:
            return f'"{escaped(str(t))}"@{t.language}'
        if t.datatype is None or t.datatype == XSD.string:
            return f'"{escaped(str(t))}"'
        return f'"{escaped(str(t))}"^^<{t.datatype}>'
    raise ValueError(f"a record has no blank nodes: {t!r}")


def statements(g, run):
    base = str(run)[: -len("run")]
    return [(s, p, o) for s, p, o in g if str(s).startswith(base) and not (s == run and p == PAI.digest)]


def record_digest(g, run):
    return sha256("".join(sorted(f"{term(s)} {term(p)} {term(o)} .\n" for s, p, o in statements(g, run))))


def seal(rec):
    rec.g.remove((rec.run, PAI.digest, None))
    outside = [s for s in set(rec.g.subjects()) if not str(s).startswith(rec.base)]
    if outside:
        raise ValueError(f"statements outside the run would escape its digest: {outside[:3]}")
    rec.set(rec.run, PAI.digest, record_digest(rec.g, rec.run))


def verify(g):
    return {run: str(g.value(run, PAI.digest)) == record_digest(g, run) for run in g.subjects(RDF.type, PAI.Run)}


def finish(rec, run_dir, deployment=None):
    d = deployment if deployment is not None else (json.loads(DEPLOYMENT.read_text()) if DEPLOYMENT.exists() else None)
    if d:
        declare(rec, d)
    configurations(rec, run_dir)
    content(rec)
    seal(rec)
    return rec


def chain(graphs):
    previous = None
    for g in graphs:
        run = next(g.subjects(RDF.type, PAI.Run))
        g.remove((run, PAI.previousDigest, None))
        if previous:
            g.add((run, PAI.previousDigest, Literal(previous)))
        g.set((run, PAI.digest, Literal(record_digest(g, run))))
        previous = str(g.value(run, PAI.digest))
    return graphs


def verify_chain(graphs):
    out, previous = [], None
    for g in graphs:
        run = next(g.subjects(RDF.type, PAI.Run))
        linked = g.value(run, PAI.previousDigest)
        out.append((run, verify(g)[run], (str(linked) if linked is not None else None) == previous))
        previous = str(g.value(run, PAI.digest))
    return out
