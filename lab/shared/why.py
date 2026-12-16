"""The Why tab: answer any question about how a claim came to be, and measure why it was judged as it was.

audit          execution questions over the closed PROV-VOC record, each with the SPARQL that answers it, including
               the why-not question: what was left out of the claim, by which check, and why
shapley        Shapley values of the cited evidence on the verifier's support probability, from replays of the
               verify step on subsets of that evidence (provvoc.attribution: exact up to 8 inputs, permutation
               sampling above; removal = the evidence is withheld, baseline = no evidence)
counterfactual repeated replays of the verify step with one piece of evidence withheld, against replays with all of
               it, with a Fisher exact test per withheld piece and Benjamini-Hochberg over the pieces of one job

Measurements are written in PROV-VOC terms (Explanation, Attribution, Counterfactual, CausalEstimate) to why.ttl, a
record of its own beside the run's sealed record, so explaining a run later leaves the run's digest and chain intact.
"""

import asyncio
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from urllib.parse import quote

from rdflib import RDF, RDFS, XSD, Graph, Literal, URIRef

from common import runlog
from provvoc import attribution
from provvoc.config import PAI, PROV, RUN
from .judge import judge
from .report import VERIFIER_SYSTEM, cited_text

VERDICTS = {
    "type": "object",
    "properties": {"verdicts": {"type": "array", "items": {"type": "object", "properties": {
        "claim_id": {"type": "string"},
        "verdict": {"type": "string", "enum": ["supported", "partially_supported", "unsupported", "contradicted"]},
        "confidence": {"type": "number"}, "reason": {"type": "string"}},
        "required": ["claim_id", "verdict", "confidence", "reason"]}}},
    "required": ["verdicts"],
}
_who = {}

logger = logging.getLogger(__name__)
# permutations when a claim cites more than attribution.EXACT pieces of evidence
PERMUTATIONS = int(os.environ.get("LAB_SHAPLEY_PERMUTATIONS", "16"))
PREFIXES = """PREFIX provvoc: <https://w3id.org/prov-voc#>
PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX col: <https://w3id.org/prov-voc-collab#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX dcterms: <http://purl.org/dc/terms/>
"""
_running = set()


@lru_cache(maxsize=4)
def _closed(run_id, mtime):
    return Graph().parse(str(runlog.RUNS / run_id / "merged-closed.nt"), format="nt")


def closed(run_id):
    path = runlog.RUNS / run_id / "merged-closed.nt"
    if not path.exists():
        return None
    return _closed(run_id, path.stat().st_mtime)


def _base(run_id):
    """Where the run's sentences live: the ADK workflow's record (adk-<run>), or the earlier LangGraph orchestrator's."""
    try:
        meta = json.loads((runlog.RUNS / run_id / "meta.json").read_text())
    except (OSError, ValueError):
        meta = {}
    if meta.get("orchestrator") == "google-adk":
        return f"{RUN}google-adk/{quote(f'adk-{run_id}', safe='')}/"
    return f"{RUN}langgraph/{quote(run_id, safe='')}/"


def final_claim(g, run_id, claim_id):
    base = _base(run_id)
    found = []
    for draft in range(1, 10):
        iri = URIRef(f"{base}entity/claim-d{draft}-{claim_id}")
        if (iri, None, None) in g:
            found.append(iri)
    return found[-1] if found else None


def _label(g, node):
    if node is None:
        return None
    if isinstance(node, Literal):
        return str(node)
    lab = g.value(node, RDFS.label)
    return str(lab) if lab is not None else str(node).rsplit("/", 1)[-1]


AUDIT = [
    ("How was this claim judged, by whom, and in which draft?",
     """SELECT ?check ?by ?outcome ?reason ?draft WHERE {
  <CLAIM> prov:wasRevisionOf* ?c .
  ?check a provvoc:Check ; provvoc:checked ?c ; provvoc:outcome ?outcome ; prov:wasAssociatedWith ?by .
  OPTIONAL { ?check provvoc:reason ?reason } OPTIONAL { ?check provvoc:iteration ?draft }
} ORDER BY ?draft"""),
    ("Which evidence does the claim cite, from which source and date?",
     """SELECT ?evidence ?statement ?source ?issued ?url ?knownBy WHERE {
  <CLAIM> prov:qualifiedDerivation ?q . ?q prov:entity ?evidence ; provvoc:knownBy ?knownBy .
  OPTIONAL { ?evidence prov:value ?statement } OPTIONAL { ?evidence dcterms:source ?source }
  OPTIONAL { ?evidence dcterms:issued ?issued } OPTIONAL { ?evidence rdfs:seeAlso ?url }
}"""),
    ("Which tool calls and model calls produced what the claim depends on?",
     """SELECT DISTINCT ?producer ?kind ?tool ?agent WHERE {
  <CLAIM> provvoc:dependsOn ?source . ?source prov:wasGeneratedBy ?producer . ?producer a ?kind .
  FILTER(?kind IN (provvoc:ToolCall, provvoc:ModelCall, provvoc:AgentInvocation))
  OPTIONAL { ?producer provvoc:usedTool ?tool } OPTIONAL { ?producer prov:wasAssociatedWith ?agent }
}"""),
    ("Who is accountable for the claim, back to the person who asked?",
     "SELECT DISTINCT ?agent WHERE { <CLAIM> provvoc:accountableAgent ?agent }"),
    ("What used the claim (its impact)?",
     "SELECT DISTINCT ?entity ?kind WHERE { ?entity provvoc:dependsOn <CLAIM> . OPTIONAL { ?entity a ?kind . FILTER(?kind IN (provvoc:Effect, prov:Entity)) } }"),
    ("Which model wrote it, under which authorization and account?",
     """SELECT DISTINCT ?call ?model ?rule ?decision ?account WHERE {
  <CLAIM> prov:wasGeneratedBy ?node . ?call a provvoc:ModelCall ; provvoc:partOf ?node ; provvoc:usedModel ?model .
  OPTIONAL { ?auth col:authorized ?call ; col:decisionSource ?rule ; provvoc:outcome ?decision }
  OPTIONAL { ?call col:account ?account }
}"""),
    ("Which earlier drafts of the claim did it revise?",
     "SELECT ?earlier ?text WHERE { <CLAIM> prov:wasRevisionOf+ ?earlier . OPTIONAL { ?earlier prov:value ?text } }"),
    ("Why not: which earlier drafts of the claim or which evidence did a check leave out, and why?",
     """SELECT DISTINCT ?left ?check ?by ?outcome ?reason WHERE {
  { <CLAIM> prov:wasRevisionOf+ ?left } UNION { ?left a prov:Entity . FILTER(CONTAINS(STR(?left), "/entity/evidence-")) }
  ?check a provvoc:Check ; provvoc:checked ?left ; provvoc:outcome ?outcome ; prov:wasAssociatedWith ?by .
  FILTER(?outcome IN ("fail", "reject", "block", "edit"))
  FILTER NOT EXISTS { <CLAIM> provvoc:dependsOn ?left }
  OPTIONAL { ?check provvoc:reason ?reason }
}"""),
]


def audit(run_id, claim_id):
    g = closed(run_id)
    if g is None:
        return {"error": "the record is not ready"}
    claim = final_claim(g, run_id, claim_id)
    if claim is None:
        return {"error": f"no claim {claim_id} in this run"}
    out = {"claim": str(claim), "text": str(g.value(claim, PROV.value) or ""),
           "trust": str(g.value(claim, PAI.trustLevel) or ""), "questions": []}
    for question, body in AUDIT:
        sparql = PREFIXES + body.replace("<CLAIM>", f"<{claim}>")
        try:
            rows = list(g.query(sparql))
        except Exception as exc:
            logger.error("audit query failed: %s", exc, exc_info=True)
            rows = []
        names = [str(v) for v in rows[0].labels] if rows else []
        table = [{k: _label(g, r[k]) for k in names} for r in rows][:60]
        out["questions"].append({"question": question, "sparql": sparql, "rows": table, "count": len(rows)})
    return out


# --- replays of the verify step

PROB = {"type": "object", "properties": {"probability": {"type": "number"}, "reason": {"type": "string"}},
        "required": ["probability", "reason"]}


def _inputs(run_id, claim_id):
    meta = json.loads((runlog.RUNS / run_id / "meta.json").read_text())
    report = meta.get("report") or meta.get("pending") or {}
    claim = next((c for c in report.get("claims", []) if c["id"] == claim_id), None)
    if claim is None:
        raise ValueError(f"no claim {claim_id}")
    # the report's sources hold every evidence item a sentence cites, from every analyst (market data, the filings
    # desk, research); a run that reached no plugin has no desk events at all
    evidence = {s["id"]: s for s in report.get("sources") or [] if s.get("id")}
    desk = runlog.RUNS / run_id / "langgraph" / "events.jsonl"
    if desk.exists():
        for line in open(desk):
            e = json.loads(line)
            if e["kind"] == "evidence":
                for item in e["items"]:
                    evidence.setdefault(item["id"], item)
    return meta, claim, evidence


async def _probability(provider, claim, cited, subset, run_id=""):
    c = {**claim, "evidence": list(subset)}
    out = await judge(provider, "verifier",
                      VERIFIER_SYSTEM + " Here, answer with the probability from 0 to 1 that the claim is supported by "
                      "the cited evidence alone; with no evidence cited, judge it as unsupported.",
                      cited_text(c, cited) if subset else f"{claim['id']}: {claim['text']}\nCited evidence: none",
                      PROB, requester=_who.get(run_id, "lab"), run_id=run_id, purpose="why:shapley")
    p = float(out.get("probability", 0))
    return min(max(p, 0.0), 1.0)


async def _verdict(provider, claim, cited, subset, run_id=""):
    c = {**claim, "evidence": list(subset)}
    out = await judge(provider, "verifier", VERIFIER_SYSTEM, cited_text(c, cited), VERDICTS,
                      requester=_who.get(run_id, "lab"), run_id=run_id, purpose="why:counterfactual")
    v = next(iter(out.get("verdicts") or []), {})
    return v.get("verdict", "unsupported")


def _job_path(run_id, job_id):
    d = runlog.RUNS / run_id / "why"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{job_id}.json"


def _save(run_id, job):
    _job_path(run_id, job["job_id"]).write_text(json.dumps(job, default=str))


async def _run_shapley(run_id, job, meta, claim, evidence):
    players = [i for i in claim.get("evidence", []) if i in evidence]
    n = len(players)
    wanted = attribution.subsets(n, PERMUTATIONS)
    sem = asyncio.Semaphore(3)
    value = {}

    async def one(s):
        async with sem:
            value[s] = await _probability(meta["provider"], claim, evidence, sorted(players[i] for i in s), run_id)
            job["done"] = len(value)
            _save(run_id, job)
    job.update(total=len(wanted), done=0)
    await asyncio.gather(*(one(s) for s in wanted))
    phi, _, method = attribution.shapley(n, lambda s: value[s], PERMUTATIONS)
    full, empty = value[frozenset(range(n))], value[frozenset()]
    job["result"] = {
        "players": [{"id": i, "statement": evidence[i].get("statement"), "source": evidence[i].get("source"),
                     "url": evidence[i].get("url"), "shapley": round(phi[k], 4),
                     "alone": round(value[frozenset([k])], 3) if frozenset([k]) in value else None}
                    for k, i in enumerate(players)],
        "full": round(full, 3), "empty": round(empty, 3), "sum": round(sum(phi), 4),
        "efficiency_gap": round(sum(phi) - (full - empty), 6),
        "method": f"{method}, 1 replay per subset",
        "value_function": "verifier's probability that the claim is supported given only the evidence subset",
        "replays": len(wanted)}
    return job


async def _run_counterfactual(run_id, job, meta, claim, evidence, body):
    cited = [i for i in claim.get("evidence", []) if i in evidence]
    remove = [i for i in body.get("remove") or [] if i in cited]
    if not remove:
        remove = [i for i in cited if evidence[i].get("by") == "research_team"][:1] or cited[:1]
    n = body.get("repeats", 4)
    sem = asyncio.Semaphore(3)
    arms = {"with": [], **{r: [] for r in remove}}

    async def one(arm, subset):
        async with sem:
            arms[arm].append(await _verdict(meta["provider"], claim, evidence, subset, run_id))
            job["done"] = sum(len(v) for v in arms.values())
            _save(run_id, job)
    job.update(total=n * (1 + len(remove)), done=0)
    await asyncio.gather(*([one("with", cited) for _ in range(n)] +
                           [one(r, [i for i in cited if i != r]) for r in remove for _ in range(n)]))
    sup = {a: sum(v in ("supported", "partially_supported") for v in arms[a]) for a in arms}
    rows = []
    for r in remove:
        rows.append({"id": r, "statement": evidence[r].get("statement"), "source": evidence[r].get("source"),
                     "supported_without": sup[r], "effect": round(sup["with"] / n - sup[r] / n, 3),
                     "p_value": round(attribution.fisher(sup["with"], n - sup["with"], sup[r], n - sup[r]), 4)})
    for row, adj in zip(rows, attribution.benjamini_hochberg([x["p_value"] for x in rows])):
        row["p_adjusted"] = round(adj, 4)
    job["result"] = {
        "removed": rows, "repeats": n, "verdicts": arms, "supported_with": sup["with"],
        # one piece withheld per arm, as the record states it; the first row is the headline
        "effect": rows[0]["effect"], "p_value": rows[0]["p_value"], "supported_without": rows[0]["supported_without"],
        "kept": [i for i in cited if i not in remove],
        "method": "Fisher exact test, two-sided; Benjamini-Hochberg over the pieces withheld in this job",
        "value_function": "the share of replays that judge the claim supported"}
    return job


def verifier_call(g, claim):
    """The model call that judged the claim last: the replayed call of a counterfactual. A person's approval also
    checks the claim, so the latest check made by an agent with model calls is the one replayed."""
    if g is None or claim is None:
        return None
    checks = sorted((c for c in g.subjects(PAI.checked, claim) if (c, RDF.type, PAI.Check) in g),
                    key=lambda c: str(g.value(c, PROV.startedAtTime) or ""), reverse=True)
    for check in checks:
        when = str(g.value(check, PROV.startedAtTime) or "")
        for by in g.objects(check, PROV.wasAssociatedWith):
            calls = [m for m in g.subjects(PROV.wasAssociatedWith, by) if (m, RDF.type, PAI.ModelCall) in g
                     and str(g.value(m, PROV.endedAtTime) or "") <= when]
            if calls:
                return max(calls, key=lambda m: str(g.value(m, PROV.endedAtTime) or ""))
    return None


def _record(run_id, job):
    # the measurement in PROV-VOC terms, appended to the run's why.ttl
    path = runlog.RUNS / run_id / "why.ttl"
    g = Graph()
    if path.exists():
        g.parse(str(path), format="turtle")
    g.bind("provvoc", PAI)
    g.bind("prov", PROV)
    base = _base(run_id)
    wb = f"{RUN}lab-why/{quote(run_id, safe='')}/{job['job_id']}/"
    act = URIRef(wb + "explanation")
    who = URIRef(f"{base}agent/requester-{quote(job['by'], safe='')}")
    claim = URIRef(job["claim_iri"]) if job.get("claim_iri") else URIRef(f"{base}entity/claim-d1-{job['claim_id']}")
    r = job["result"]
    dec = lambda x: Literal(f"{float(x):.6f}", datatype=XSD.decimal)
    g.add((act, RDF.type, PAI.Explanation))
    g.add((act, PROV.wasInfluencedBy, who))
    g.add((act, PROV.used, claim))
    g.add((act, PROV.startedAtTime, Literal(job["created"], datatype=XSD.dateTime)))
    g.add((act, PROV.endedAtTime, Literal(job["finished"], datatype=XSD.dateTime)))
    g.add((act, PAI.method, Literal(f"replays of the verify step by {job.get('model') or 'the run provider'}")))
    if job["method"] == "shapley":
        for p in r["players"]:
            a = URIRef(wb + f"attribution/{p['id']}")
            g.add((a, RDF.type, PAI.Attribution))
            g.add((a, PROV.wasGeneratedBy, act))
            g.add((a, PAI.attributedOutput, claim))
            g.add((a, PAI.attributedInput, URIRef(f"{base}entity/evidence-{p['id']}")))
            g.add((a, PAI.score, dec(p["shapley"])))
            g.add((a, PAI.method, Literal(r["method"])))
            g.add((a, PAI.valueFunction, Literal(r["value_function"])))
    else:
        call = URIRef(job["replay_of"]) if job.get("replay_of") else None
        for item in r["removed"]:
            cf = URIRef(wb + f"counterfactual/{item['id']}")
            ev = URIRef(f"{base}entity/evidence-{item['id']}")
            g.add((cf, RDF.type, PAI.Counterfactual))
            g.add((cf, PROV.wasInformedBy, act))
            g.add((cf, PAI.removed, ev))
            if call is not None:
                g.add((cf, PAI.replayOf, call))
            est = URIRef(wb + f"estimate/{item['id']}")
            g.add((est, RDF.type, PAI.CausalEstimate))
            g.add((est, PROV.wasGeneratedBy, cf))
            g.add((est, PAI.attributedOutput, claim))
            g.add((est, PAI.attributedInput, ev))
            g.add((est, PAI.effect, dec(item["effect"])))
            g.add((est, PAI.repeats, Literal(r["repeats"], datatype=XSD.integer)))
            g.add((est, PAI.pValue, dec(item["p_value"])))
            g.add((est, PAI.method, Literal("Fisher exact test, two-sided")))
            g.add((est, PAI.valueFunction, Literal(r["value_function"])))
    path.write_text(g.serialize(format="turtle"))


async def _run(run_id, job, body):
    try:
        meta, claim, evidence = _inputs(run_id, body["claim_id"])
        _who[run_id] = body.get("by", "anonymous")
        g = closed(run_id)
        iri = final_claim(g, run_id, body["claim_id"]) if g is not None else None
        job["claim_iri"] = str(iri) if iri else None
        call = verifier_call(g, iri)
        job["replay_of"] = str(call) if call is not None else None
        job["model"] = str(g.value(call, PAI.usedModel)).rsplit("/", 1)[-1] if call is not None and \
            g.value(call, PAI.usedModel) is not None else None
        if body["method"] == "shapley":
            await _run_shapley(run_id, job, meta, claim, evidence)
        else:
            await _run_counterfactual(run_id, job, meta, claim, evidence, body)
        job.update(status="done", finished=datetime.now(timezone.utc).isoformat())
        _record(run_id, job)
    except Exception as exc:
        logger.error("why job %s failed: %s", job["job_id"], exc, exc_info=True)
        job.update(status="failed", error=f"{type(exc).__name__}: {str(exc)[:300]}",
                   finished=datetime.now(timezone.utc).isoformat())
    finally:
        _running.discard(run_id)
        _save(run_id, job)


async def start(run_id, body):
    if run_id in _running:
        return {"error": "a measurement is already running for this run"}
    job = {"job_id": f"{body['method']}-{uuid.uuid4().hex[:6]}", "method": body["method"], "claim_id": body["claim_id"],
           "by": body.get("by", "anonymous"), "status": "running", "created": datetime.now(timezone.utc).isoformat()}
    _running.add(run_id)
    _save(run_id, job)
    asyncio.create_task(_run(run_id, job, body))
    return job


def results(run_id):
    d = runlog.RUNS / run_id / "why"
    jobs = [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))] if d.exists() else []
    return {"jobs": sorted(jobs, key=lambda j: j["created"], reverse=True)}
