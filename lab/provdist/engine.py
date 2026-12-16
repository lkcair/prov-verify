"""Keyed rules over a run's records: the silver conformer's engine.

A rule is a function of the records that have arrived; it returns the PROV-VOC facts it can state now and whether it is
final. The engine evaluates a rule when its record arrives and again, after every batch, while it is not final; the
difference against what the rule said before becomes the silver changelog (assert, retract). A fact several rules
state stays until the last of them withdraws it. At seal every rule is evaluated once more with nothing left to wait
for, so the facts in silver after the seal are the run's record.

Rules write through Builder, which has the PROV-VOC Record API and writes into a scratch graph while reading the
run's current facts, so the PROV-VOC helpers (model and tool calls, authorization, A2A) are reused unchanged.
"""

import logging
from collections import Counter

from rdflib import Graph

from provvoc.record import Record

logger = logging.getLogger(__name__)


class Overlay(Graph):
    """Writes go to this graph; reads see these writes and the run's current facts."""

    def __init__(self, bases):
        super().__init__()
        self.bases = bases

    def triples(self, pattern, context=None):
        seen = set()
        for t in super().triples(pattern):
            seen.add(t)
            yield t
        for base in self.bases:
            for t in base.triples(pattern):
                if t not in seen:
                    seen.add(t)
                    yield t


class Builder(Record):
    """The Record API over an overlay, for one evaluation of one rule."""

    def __init__(self, base_iri, bases):
        self.g = Overlay(bases)
        self.base = base_iri
        self.run = self._run_iri()
        self.versions = {}

    def _run_iri(self):
        from rdflib import URIRef
        return URIRef(self.base + "run")

    def written(self):
        return set(Graph.triples(self.g, (None, None, None)))


class Engine:
    def __init__(self, reads=()):
        self.facts = Graph()          # the facts this engine states
        self.reads = list(reads)      # other engines' facts its rules may read (the join reads every part)
        self.refs = Counter()         # how many rules state each fact
        self.out = {}                 # rule key -> set of facts it states
        self.rules = {}               # rule key -> (function, base iri)
        self.final = set()
        self.dirty = set()
        self.evaluations = 0

    def add_rule(self, key, fn, base):
        if key not in self.rules:
            self.rules[key] = (fn, base)
        self.dirty.add(key)

    def touch(self, key):
        if key in self.rules:
            self.final.discard(key)
            self.dirty.add(key)

    def _apply(self, key, new, asserts, retracts):
        old = self.out.get(key, set())
        for t in new - old:
            self.refs[t] += 1
            if self.refs[t] == 1:
                self.facts.add(t)
                asserts.append(t)
        for t in old - new:
            self.refs[t] -= 1
            if self.refs[t] == 0:
                del self.refs[t]
                self.facts.remove(t)
                retracts.append(t)
        self.out[key] = new

    def evaluate(self, sealed=False):
        """Evaluate dirty and unfinished rules; returns (asserts, retracts) since the last call."""
        asserts, retracts = [], []
        keys = list(self.rules) if sealed else [k for k in self.rules if k in self.dirty or k not in self.final]
        # rules run in the order they were added, which is the order their records arrived
        for key in keys:
            fn, base = self.rules[key]
            b = Builder(base, [self.facts] + self.reads)
            try:
                done = fn(b, sealed)
            except Exception as exc:
                logger.error("rule %s failed: %s", key, exc, exc_info=True)
                done = sealed
            self.evaluations += 1
            self._apply(key, b.written(), asserts, retracts)
            if done or sealed:
                self.final.add(key)
        self.dirty.clear()
        return asserts, retracts
