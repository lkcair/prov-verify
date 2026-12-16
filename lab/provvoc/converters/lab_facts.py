"""Facts of the lab workflow shared by the batch converter (lab_adk.py) and the silver rules (provdist), so
both state them identically: which instrument the run is about, and which sources were set aside as being about
another entity.
"""

from rdflib import RDFS, Namespace, URIRef

from ..config import PAI, PROV

DCT = Namespace("http://purl.org/dc/terms/")


def instrument(rec, f, step, eid, at):
    """lab_instrument: the candidates code found, the one the resolver chose, and why."""
    s = rec.step(f"{eid}-instrument", PAI.Step, step, "instrument resolution", at, at, "completed")
    rec.link(s, PROV.wasAssociatedWith, rec.agent(f["by"]))
    rec.set(s, PAI.reason, f.get("reason"))
    chosen = f.get("subject") or {}
    for c in f.get("candidates") or []:
        cand = rec.entity(f"instrument-{c['symbol']}", PROV.Entity, c.get("name") or c["symbol"])
        rec.set(cand, DCT.identifier, c["symbol"])
        rec.set(cand, DCT.type, c.get("asset_class"))
        if c.get("url"):
            rec.g.add((cand, RDFS.seeAlso, URIRef(c["url"])))
        rec.used(s, cand)
    if chosen.get("symbol"):
        subj = rec.entity(f"subject-{chosen['symbol']}", PROV.Entity, chosen.get("name") or chosen["symbol"])
        rec.set(subj, DCT.identifier, chosen["symbol"])
        rec.set(subj, DCT.type, chosen.get("asset_class"))
        rec.set(subj, DCT.publisher, chosen.get("exchange"))
        if chosen.get("sec_url"):
            rec.g.add((subj, RDFS.seeAlso, URIRef(chosen["sec_url"])))
        rec.generated(subj, s)
        rec.derived(subj, rec.iri("entity", f"instrument-{chosen['symbol']}"), "declared")
    return s


def identity(rec, f, step, eid, at):
    """lab_identity: each source set aside because it is about another entity than the run's instrument."""
    for x in f.get("excluded") or []:
        check = rec.step(f"{eid}-identity-{f['by']}-{x['id']}", PAI.Check, step, f"subject check of {x['id']}", at, at,
                         "completed")
        rec.link(check, PROV.wasAssociatedWith, rec.agent(f["by"]))
        rec.link(check, PAI.checked, rec.iri("entity", f"evidence-{x['id']}"))
        rec.set(check, PAI.outcome, "fail")
        rec.set(check, PAI.reason, f"about {x.get('about') or 'another entity'}, not {f.get('subject')}")


def contract(rec, f, step, eid, at):
    """lab_contract: the checks code ran on one answer of the filings desk (shared/contracts.py). The answer is one
    entity; each item set aside is an entity derived from it; each check is a pai:Check by the application that
    names what it evaluated (pai:checked, a kind of prov:used), its outcome, and its reason."""
    rid = f.get("request_id") or "unknown"
    answer = rec.entity(f"desk-answer-{rid}", PROV.Entity, f"filings desk answer to request {rid}",
                        f"request {rid} for {f.get('ticker')}: {f.get('items', 0)} items, "
                        f"{len(f.get('set_aside') or [])} set aside")
    items = {}
    for x in f.get("set_aside") or []:
        ent = rec.entity(f"desk-item-{rid}-{x['id']}", PROV.Entity, f"desk item {x['id']}, set aside",
                         x.get("statement") or x["id"])
        rec.derived(ent, answer, "declared")
        items[x["id"]] = ent
    for c in f.get("checks") or []:
        check = rec.step(f"{eid}-contract-{rid}-{c['name']}", PAI.Check, step,
                         f"{c['name']} check of the filings desk answer", at, at, "completed")
        rec.link(check, PROV.wasAssociatedWith, rec.agent(f.get("by") or "application"))
        rec.link(check, PAI.checked, answer)
        for i in c.get("items") or []:
            if i in items:
                rec.link(check, PAI.checked, items[i])
        rec.set(check, PAI.outcome, c["outcome"])
        rec.set(check, PAI.reason, c.get("reason"))
