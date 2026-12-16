"""The provenance log: every native event and span is appended to one Redis stream as it happens.

This is the execution plane of PROV-DIST. A producer never waits on the capture plane and never
raises into a run: when the broker is down the record goes to the run's spool file, which the
consumer drains later, so nothing is lost. The consumer (prov/consumer.py) lands each record in
bronze, conforms it into silver, and updates gold.
"""

import json
import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

STREAM = os.environ.get("provvoc_STREAM", "provvoc:lab:events")
URL = os.environ.get("provvoc_REDIS_URL", "redis://labterminal-redis:6379/3")
MAXLEN = int(os.environ.get("provvoc_STREAM_MAXLEN", "200000"))
RETRY_S = 30.0

_state = {"client": None, "down_since": None}
_lock = threading.Lock()


def _client():
    with _lock:
        if _state["client"] is not None:
            return _state["client"]
        if _state["down_since"] and time.monotonic() - _state["down_since"] < RETRY_S:
            return None
        try:
            import redis
            c = redis.Redis.from_url(URL, socket_timeout=2, socket_connect_timeout=2)
            c.ping()
            _state.update(client=c, down_since=None)
            logger.info("provenance stream %s on %s", STREAM, URL.rsplit("@", 1)[-1])
            return c
        except Exception as exc:
            _state["down_since"] = time.monotonic()
            logger.error("provenance broker unavailable, spooling: %s", exc)
            return None


def emit(run_id, part, source, record):
    """Append one record: source is "event" (a framework's native event) or "span" (OpenTelemetry).
    Returns the stream id, or None when the record was spooled."""
    payload = record if isinstance(record, str) else json.dumps(record, default=str)
    c = _client()
    if c is not None:
        try:
            return c.xadd(STREAM, {"run": run_id, "part": part, "source": source, "payload": payload,
                                   "emitted": f"{time.time():.6f}"}, maxlen=MAXLEN, approximate=True).decode()
        except Exception as exc:
            logger.error("xadd failed, spooling: %s", exc)
            with _lock:
                _state.update(client=None, down_since=time.monotonic())
    spool(run_id, part, source, payload)
    return None


def spool(run_id, part, source, payload):
    from common import runlog
    try:
        with open(runlog.run_dir(run_id, part) / "spool.jsonl", "a") as f:
            f.write(json.dumps({"source": source, "payload": payload, "emitted": time.time()}) + "\n")
    except Exception as exc:
        logger.error("spool write failed for %s/%s: %s", run_id, part, exc, exc_info=True)
