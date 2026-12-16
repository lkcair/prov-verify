"""Authorization, account, and requester facts in PROV-VOC-Collab terms, shared by the converters.

Each model call answered through the Claude CLI bridge records the bridge's decision: which profile
and tools it allowed, under which account the call ran, and who asked for the run.
"""

from rdflib import RDF

from .config import COL, PAI, PROV


def policy(rec):
    n = rec.node("agent", PROV.SoftwareAgent, "bridge-policy", "Claude CLI bridge policy")
    return n


def account(rec, name):
    return rec.node("agent", PROV.Agent, f"account-{name}", name) if name else None


def requester(rec, who):
    if not who:
        return None
    person = rec.node("agent", PROV.Person, f"requester-{who}", who)
    rec.link(rec.run, COL.requestedBy, person)
    return person


def authorize(rec, step, event):
    # event: the native model_usage event, with authorization {decision, profile, tools, rule}
    authz = event.get("authorization") or {}
    if not authz or step is None:
        return None
    local = f"{rec.local(step)}-authorization"
    check = rec.step(local, COL.Authorization, step, "authorization", event.get("time"), event.get("time"),
                     "completed")
    rec.g.add((check, RDF.type, PAI.Check))
    rec.link(check, PROV.wasAssociatedWith, policy(rec))
    rec.link(check, COL.authorized, step)
    rec.link(check, PAI.checked, rec.iri("entity", f"{rec.local(step)}-input"))
    rec.set(check, PAI.outcome, "approve" if authz.get("decision") == "allow" else "block")
    rec.set(check, COL.decisionSource, authz.get("rule"))
    rec.link(step, COL.account, account(rec, event.get("account")))
    requester(rec, event.get("requester"))
    return check
