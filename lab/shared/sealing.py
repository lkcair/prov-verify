"""Seal the part records of a lab run as the dissertation's PROV-VOC does, and chain them after every record sealed
before them.

Each part (the ADK side and every plugin reached over A2A) is finished with provvoc.deployment.finish: the EU AI Act
and DPV roles of the deployment (data/deployment.json), a digest of each agent's configuration, a digest of every
recorded value, and the record's own digest over its canonical N-Triples. The record then states the digest of the
record sealed just before it (previousDigest), and is sealed again, so a change to a record breaks its digest, a
reseal breaks the link from the next record, and a removal breaks the link of the record after it (Hasan et al.,
FAST 2009; Crosby and Wallach, USENIX Security 2009).

The chain is runs/chain.jsonl, append-only: one line per sealed part record, in sealing order. Sealing a run again
(a rebuild from silver) keeps its place and its previous digest; verify() then shows whether the rebuilt record is
the one the chain holds.
"""

import fcntl
import json
import logging
from datetime import datetime, timezone

from rdflib import RDF, Graph, Literal, URIRef

from provvoc import deployment
from provvoc.config import PAI, RUNS
from provvoc.record import Record

logger = logging.getLogger(__name__)
CHAIN = RUNS / "chain.jsonl"
LOCK = RUNS / ".chain.lock"
DEPLOYMENT = deployment.ROOT / "data" / "deployment.json"


def wrap(g, run_iri):
    """A Record over an existing graph, so the deployment functions can finish it."""
    rec = Record.__new__(Record)
    rec.g, rec.run, rec.versions = g, URIRef(run_iri), {}
    rec.base = str(run_iri)[: -len("run")]
    return rec


def entries():
    if not CHAIN.exists():
        return []
    return [json.loads(line) for line in CHAIN.read_text().splitlines() if line.strip()]


def seal_parts(run_id, parts):
    """parts: [(part name, Graph, run IRI)], in the order they enter the chain. Finishes, links, and seals each
    graph in place; returns [{part, iri, digest, previous, previous_iri}]."""
    logger.info("sealing %s: %s", run_id, [p for p, _, _ in parts])
    d = json.loads(DEPLOYMENT.read_text()) if DEPLOYMENT.exists() else None
    out = []
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        chain = entries()
        for part, g, iri in parts:
            rec = wrap(g, iri)
            try:
                deployment.finish(rec, RUNS / run_id / part, d)
            except ValueError as exc:
                # a statement about another run's node would escape this digest; keep the record, say so
                logger.error("sealing %s/%s: %s", run_id, part, exc, exc_info=True)
                rec.g.set((rec.run, PAI.digest, Literal(deployment.record_digest(rec.g, rec.run))))
            mine = next((e for e in chain if e["run"] == run_id and e["part"] == part), None)
            before = mine["previous"] if mine else (chain[-1]["digest"] if chain else None)
            before_iri = mine.get("previous_iri") if mine else (chain[-1]["iri"] if chain else None)
            rec.g.remove((rec.run, PAI.previousDigest, None))
            if before:
                rec.g.add((rec.run, PAI.previousDigest, Literal(before)))
            rec.g.set((rec.run, PAI.digest, Literal(deployment.record_digest(rec.g, rec.run))))
            digest = str(rec.g.value(rec.run, PAI.digest))
            row = {"run": run_id, "part": part, "iri": str(iri), "digest": digest, "previous": before,
                   "previous_iri": before_iri, "source": str(rec.g.value(rec.run, PAI.source) or ""),
                   "sealed": datetime.now(timezone.utc).isoformat()}
            if mine is None:
                chain.append(row)
                with open(CHAIN, "a") as f:
                    f.write(json.dumps(row) + "\n")
            elif mine["digest"] != digest:
                logger.warning("sealing %s/%s again gave a different digest than the chain holds", run_id, part)
            out.append(row)
    return out


def _source(iri):
    """The framework or format an earlier record came from, as its chain entry or its record file states it."""
    entry = next((e for e in entries() if e["iri"] == iri), None)
    if entry is None:
        return None
    if entry.get("source"):
        return entry["source"]
    path = RUNS / entry["run"] / entry["part"] / "record.ttl"
    if path.exists():
        g = Graph().parse(str(path), format="turtle")
        return str(g.value(URIRef(iri), PAI.source) or "") or None
    return None


def previous_node(g, sealed):
    """The earlier record each part follows, as a run with its source and digest, so CQ17 answers inside one run's
    record and the record still meets the shapes."""
    for row in sealed:
        if row.get("previous_iri") and row.get("previous"):
            prev = URIRef(row["previous_iri"])
            if (prev, PAI.digest, None) in g:
                # the earlier record is part of this graph (the other part of the same run)
                continue
            if (prev, PAI.source, None) not in g:
                source = _source(row["previous_iri"])
                if source:
                    g.add((prev, PAI.source, Literal(source)))
            g.add((prev, RDF.type, PAI.Run))
            g.add((prev, PAI.digest, Literal(row["previous"])))


def verify(run_id):
    """Recompute the digest of each part record of the run from its record.ttl, and check the link to the record
    before it and from the record after it."""
    chain = entries()
    out = []
    for i, e in enumerate(chain):
        if e["run"] != run_id:
            continue
        path = RUNS / run_id / e["part"] / "record.ttl"
        intact = None
        if path.exists():
            g = Graph().parse(str(path), format="turtle")
            run = URIRef(e["iri"])
            intact = str(g.value(run, PAI.digest)) == e["digest"] == deployment.record_digest(g, run)
        follows = (chain[i - 1]["digest"] if i else None) == e["previous"]
        nxt = chain[i + 1] if i + 1 < len(chain) else None
        out.append({**e, "position": i + 1, "length": len(chain), "intact": intact, "linked": follows,
                    "next": {"run": nxt["run"], "part": nxt["part"], "linked": nxt["previous"] == e["digest"]}
                    if nxt else None})
    return out
