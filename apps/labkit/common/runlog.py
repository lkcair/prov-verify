"""Capture: OpenTelemetry spans as each framework emits them, and its native events.

Each record goes to the provenance stream as it happens (common/stream.py) and to the run's files.

Several runs can be in flight in one process, so spans are routed to a run by trace. A trace is
buffered until one of its spans names the run (through a session or conversation attribute, or a
trace that a caller registered), then written to that run's spans.jsonl.
"""

import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from common import stream

logger = logging.getLogger(__name__)

RUNS = Path(os.environ.get("provvoc_RUNS", "/data/runs"))
SESSION_KEYS = ("gen_ai.conversation.id", "gcp.vertex.agent.session_id", "session.id")


def run_dir(run_id, part):
    d = RUNS / run_id / part
    d.mkdir(parents=True, exist_ok=True)
    return d


class Events:
    """Native events of one framework for one run, one JSON object per line."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        # files live at RUNS/<run>/<part>/events.jsonl
        self.run_id, self.part = self.path.parent.parent.name, self.path.parent.name

    def __call__(self, kind, **fields):
        row = {"time": datetime.now(timezone.utc).isoformat(), "kind": kind, **fields}
        line = json.dumps(row, default=str)
        stream.emit(self.run_id, self.part, "event", line)
        with self.lock, open(self.path, "a") as f:
            f.write(line + "\n")


class Router:
    """Maps traces to runs and writes each run's spans."""

    def __init__(self, part, session_to_run=None):
        self.part = part
        self.session_to_run = session_to_run or (lambda s: s)
        self.trace_run, self.pending = {}, {}
        self.lock = threading.Lock()

    def register(self, trace_id, run_id):
        with self.lock:
            self.trace_run[trace_id] = run_id
            backlog = self.pending.pop(trace_id, [])
        for line in backlog:
            self._write(run_id, line)

    def _write(self, run_id, line):
        stream.emit(run_id, self.part, "span", line)
        with open(run_dir(run_id, self.part) / "spans.jsonl", "a") as f:
            f.write(line + "\n")

    def export(self, span):
        trace_id = format(span.context.trace_id, "032x")
        line = span.to_json(indent=None)
        attrs = span.attributes or {}
        session = next((attrs[k] for k in SESSION_KEYS if attrs.get(k)), None)
        with self.lock:
            run_id = self.trace_run.get(trace_id)
            if run_id is None and session:
                run_id = self.session_to_run(str(session))
                if run_id:
                    self.trace_run[trace_id] = run_id
            if run_id is None:
                self.pending.setdefault(trace_id, []).append(line)
                if span.parent is None:
                    logger.warning("trace %s ended without a run; %d spans dropped", trace_id,
                                   len(self.pending.pop(trace_id)))
                return
            backlog = self.pending.pop(trace_id, [])
        for b in backlog:
            self._write(run_id, b)
        self._write(run_id, line)


def install(service, router):
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

    class Exporter(SpanExporter):
        def export(self, spans):
            for s in spans:
                try:
                    router.export(s)
                except Exception as exc:
                    logger.error("span export failed: %s", exc, exc_info=True)
            return SpanExportResult.SUCCESS

    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(SimpleSpanProcessor(Exporter()))
    trace.set_tracer_provider(provider)
    return provider
