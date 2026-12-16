"""The silver conformer of one run: records in, in arrival order; PROV-VOC facts out, as a changelog.

Three engines: the ADK part, the LangGraph part, and the join between them, each with its own facts as the batch
converters keep their own records. evaluate() is called after each batch of records; seal() when the run is over.
"""

import logging
import time

from provdist.engine import Engine
from provdist.rules_adk import AdkRules
from provdist.rules_join import join
from provdist.rules_langgraph import LangGraphRules
from provdist.state import RunState
from provvoc.spans import seconds

logger = logging.getLogger(__name__)
LATENESS = 2.0


class Conformer:
    def __init__(self, run_id):
        self.run_id = run_id
        self.state = RunState(run_id)
        self.engines = {"adk": Engine(), "langgraph": Engine()}
        self.engines["join"] = Engine(reads=[self.engines["adk"].facts, self.engines["langgraph"].facts])
        self.adk = AdkRules(self.state, self.engines["adk"])
        self.lg = LangGraphRules(self.state, self.engines["langgraph"])
        self.engines["join"].add_rule(("join",), lambda b, sealed: join(
            b, sealed, self.state, self.engines["adk"].facts, self.engines["langgraph"].facts), self.state.adk.base)
        self.high = None           # the latest event time seen
        self.records = 0
        self.sealed = False
        self.conform_s = 0.0

    @staticmethod
    def event_time(source, record):
        try:
            if source == "span":
                return seconds(record.get("start_time")) if record.get("start_time") else None
            return seconds(record["time"]) if record.get("time") else None
        except (TypeError, ValueError):
            return None

    def add(self, part, source, record):
        """One record from the stream. Returns its event time."""
        added = self.state.add(part, source, record)
        self.records += 1
        t = self.event_time(source, added if source == "event" else (added or {}).get("raw", {}))
        if t is not None:
            self.high = t if self.high is None else max(self.high, t)
        if added is None:
            return t
        if part == "adk":
            if source == "span":
                self.adk.on_span(added)
            else:
                self.adk.on_event(added)
        return t

    @property
    def watermark(self):
        # the event time up to which silver is complete: records older than this that arrive later are still
        # written, in a later commit, so nothing is lost; the watermark only states completeness
        if self.sealed:
            return self.high
        return None if self.high is None else self.high - LATENESS

    def evaluate(self, sealed=False):
        """[(part, op, triple)] since the last call."""
        t0 = time.perf_counter()
        if sealed:
            self.lg.plan.seal()
        self.lg.refresh_keys()
        out = []
        for name in ("adk", "langgraph", "join"):
            asserts, retracts = self.engines[name].evaluate(sealed)
            out += [(name, "assert", t) for t in asserts] + [(name, "retract", t) for t in retracts]
        self.conform_s += time.perf_counter() - t0
        return out

    def seal(self):
        out = self.evaluate(sealed=True)
        self.sealed = True
        return out

    def stats(self):
        return {"records": self.records, "facts": {n: len(e.facts) for n, e in self.engines.items()},
                "rules": {n: len(e.rules) for n, e in self.engines.items()},
                "unfinished": {n: len([k for k in e.rules if k not in e.final]) for n, e in self.engines.items()},
                "evaluations": sum(e.evaluations for e in self.engines.values()),
                "conform_s": round(self.conform_s, 3), "sealed": self.sealed, "watermark": self.watermark}
