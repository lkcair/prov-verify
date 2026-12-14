from collections import defaultdict
from pathlib import Path

from rdflib import OWL, RDF, RDFS, BNode, Graph, Literal

ONTOLOGY = Path(__file__).resolve().parent.parent / "ontology"


def terminology_graph():
    g = Graph()
    for f in [ONTOLOGY / "prov-o.ttl", ONTOLOGY / "prov-voc.ttl", *sorted((ONTOLOGY / "extensions").glob("*"))]:
        g.parse(f, format="xml" if f.suffix == ".owl" else "turtle")
    return g


def _closure(sup):
    out = {}
    for k in list(sup):
        seen, todo = set(), list(sup[k])
        while todo:
            x = todo.pop()
            if x not in seen:
                seen.add(x)
                todo.extend(sup.get(x, ()))
        out[k] = seen
    return defaultdict(set, out)


class Terminology:
    def __init__(self, t=None):
        t = t or terminology_graph()
        self.sup_p, self.sup_c = defaultdict(set), defaultdict(set)
        for s, o in t.subject_objects(RDFS.subPropertyOf):
            self.sup_p[s].add(o)
        for s, o in t.subject_objects(OWL.equivalentProperty):
            self.sup_p[s].add(o)
            self.sup_p[o].add(s)
        for s, o in t.subject_objects(RDFS.subClassOf):
            if not isinstance(o, BNode):
                self.sup_c[s].add(o)
        for s, o in t.subject_objects(OWL.equivalentClass):
            if not isinstance(o, BNode) and not isinstance(s, BNode):
                self.sup_c[s].add(o)
                self.sup_c[o].add(s)
        self.sup_p, self.sup_c = _closure(self.sup_p), _closure(self.sup_c)
        self.domain, self.range, self.inverse = defaultdict(set), defaultdict(set), defaultdict(set)
        for p, c in t.subject_objects(RDFS.domain):
            if not isinstance(c, BNode):
                self.domain[p].add(c)
        for p, c in t.subject_objects(RDFS.range):
            if not isinstance(c, BNode) and not str(c).startswith("http://www.w3.org/2001/XMLSchema#"):
                self.range[p].add(c)
        for p, q in t.subject_objects(OWL.inverseOf):
            self.inverse[p].add(q)
            self.inverse[q].add(p)
        self.chains = [((p, p), p) for p in t.subjects(RDF.type, OWL.TransitiveProperty)]
        self.chains += [(tuple(t.items(lst)), p) for p, lst in t.subject_objects(OWL.propertyChainAxiom)]


def fast_close(g, term):
    so, os_ = defaultdict(lambda: defaultdict(set)), defaultdict(lambda: defaultdict(set))
    facts, todo = set(), list(g)

    def add(t):
        if t not in facts:
            todo.append(t)

    while todo:
        s, p, o = todo.pop()
        if (s, p, o) in facts:
            continue
        facts.add((s, p, o))
        so[p][s].add(o)
        os_[p][o].add(s)
        if p == RDF.type:
            for c in term.sup_c.get(o, ()):
                add((s, RDF.type, c))
            continue
        for q in term.sup_p.get(p, ()):
            add((s, q, o))
        for c in term.domain.get(p, ()):
            add((s, RDF.type, c))
        if not isinstance(o, Literal):
            for c in term.range.get(p, ()):
                add((o, RDF.type, c))
            for q in term.inverse.get(p, ()):
                add((o, q, s))
        for chain, target in term.chains:
            for i, link in enumerate(chain):
                if link != p:
                    continue
                lefts = {s}
                for q in reversed(chain[:i]):
                    lefts = {x for y in lefts for x in os_[q].get(y, ())}
                rights = {o}
                for q in chain[i + 1:]:
                    rights = {y for x in rights for y in so[q].get(x, ())}
                for x in lefts:
                    for y in rights:
                        add((x, target, y))
    out = Graph()
    for t in facts:
        out.add(t)
    return out
