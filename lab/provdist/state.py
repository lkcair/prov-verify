"""What a run's conformer knows: the records that have arrived, per part, in arrival order."""

import json
from collections import defaultdict
from urllib.parse import quote

from provvoc.config import COL, PAI, PROV, RUN
from provvoc.spans import exception_type, seconds


def parse_span(s):
    """One exported span in the form the PROV-VOC converters read (provvoc.spans.read, row by row)."""
    attrs = s.get("attributes") or {}
    status = (s.get("status") or {}).get("status_code", "UNSET")
    return {
        "id": s["context"]["span_id"], "trace": s["context"]["trace_id"], "parent": s.get("parent_id"),
        "name": s.get("name", ""), "start": s.get("start_time"), "end": s.get("end_time"),
        "status": "failed" if status == "ERROR" else "completed",
        "error": attrs.get("error.type") or (exception_type(s) or (s.get("status") or {}).get("description")
                                             if status == "ERROR" else None),
        "attrs": attrs, "events": s.get("events") or [], "links": s.get("links") or [],
        "raw": s,
    }


class Part:
    def __init__(self, base):
        self.base = base
        self.events = []
        self.spans = {}
        self.span_order = []
        self.children = defaultdict(list)
        self.head = None
        self.version = 0

    def add_event(self, e):
        if e.get("kind") == "run" and self.head is None:
            self.head = e
        self.events.append(e)
        self.version += 1

    def add_span(self, raw):
        s = parse_span(raw)
        if s["id"] in self.spans:
            return None
        self.spans[s["id"]] = s
        self.span_order.append(s["id"])
        self.children[s["parent"]].append(s["id"])
        self.version += 1
        return s

    def depth(self, s):
        n = 0
        while s["parent"] in self.spans:
            s, n = self.spans[s["parent"]], n + 1
        return n

    def ordered_spans(self):
        # the converters read spans by start time, a child after its parent when clocks tie
        return sorted(self.spans.values(), key=lambda s: (seconds(s["start"]) if s["start"] else 0, self.depth(s)))

    def chain_closed(self, s):
        """Whether every ancestor of s has arrived (spans end, and are exported, after their children)."""
        while s["parent"] is not None:
            if s["parent"] not in self.spans:
                return False
            s = self.spans[s["parent"]]
        return True

    def kind(self, *kinds):
        return [e for e in self.events if e.get("kind") in kinds]


def base_iri(source_word, run_id):
    return f"{RUN}{quote(source_word, safe='')}/{quote(str(run_id), safe='')}/"


VOCAB = {"prov:": str(PROV), "pai:": str(PAI), "col:": str(COL), "rdf:": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
         "rdfs:": "http://www.w3.org/2000/01/rdf-schema#", "dct:": "http://purl.org/dc/terms/",
         "xsd:": "http://www.w3.org/2001/XMLSchema#"}


def graph_names(run_id):
    """Short prefixes for a run's own nodes (run: the ADK workflow's, desk: the LangGraph desk's) and the vocabularies,
    as the verifier reads the graph."""
    return {"run:": base_iri("google-adk", f"adk-{run_id}"), "desk:": base_iri("langgraph", f"desk-{run_id}"), **VOCAB}


def compact(iri, names):
    s = str(iri)
    for prefix, ns in names.items():
        if s.startswith(ns):
            return prefix + s[len(ns):]
    return s


def expand(text, names):
    for prefix, ns in names.items():
        if text.startswith(prefix):
            return ns + text[len(prefix):]
    return text


class RunState:
    def __init__(self, run_id):
        self.run_id = run_id
        # the plugins name their runs adk-<run> and desk-<run> (adk/plugin.py, desk/server.py)
        self.adk = Part(base_iri("google-adk", f"adk-{run_id}"))
        self.langgraph = Part(base_iri("langgraph", f"desk-{run_id}"))
        self.sealed = False

    def part(self, name):
        return self.adk if name == "adk" else self.langgraph

    def add(self, part, source, payload):
        p = self.part(part)
        record = json.loads(payload) if isinstance(payload, str) else payload
        if source == "span":
            return p.add_span(record)
        p.add_event(record)
        return record
