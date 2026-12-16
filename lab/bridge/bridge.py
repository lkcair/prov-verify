#!/usr/bin/env python3
"""HTTP bridge from the lab lab services to the host's logged-in Claude Code CLI.

The `claude` binary and its login live on the host, so this small service runs there and the
lab containers call it through the compose network gateway (172.19.0.1:4025).

Safety layers, all required:
  1. Profiles decide the tools. `none` runs with no tools at all; `search` allows only
     WebSearch and WebFetch, which read the web and cannot touch a file or run a command.
     Any other profile is denied, and the denial is returned as an authorization decision.
  2. No settings, hooks, MCP servers, or CLAUDE.md: --setting-sources "", --strict-mcp-config,
     --system-prompt replaces the default prompt, cwd is an empty directory.
  3. The systemd unit hides /root behind an empty tmpfs and binds back only the CLI's own
     files, so even a future CLI tool could not read the rest of the home directory.
  4. Bearer token; listens on loopback and the lab compose gateway only, never 0.0.0.0.
  5. Per-minute and per-day caps, a concurrency limit, and a wall-clock timeout per call.
  6. An audit line per call (requester, run, profile, decision, model, tokens, cost), never the
     prompt or the answer.

Each response carries what the provenance record needs: the canonical model that answered,
token usage, cost, the tools the CLI used, and the authorization decision for the call.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logger = logging.getLogger("lab-bridge")

TOKEN = os.environ.get("BRIDGE_TOKEN", "")
PORT = int(os.environ.get("BRIDGE_PORT", "4025"))
BINDS = [h for h in os.environ.get("BRIDGE_BINDS", "127.0.0.1,172.19.0.1").split(",") if h]
DEFAULT_MODEL = os.environ.get("BRIDGE_MODEL", "sonnet")
MODELS = set(os.environ.get("BRIDGE_MODELS", "haiku,sonnet,opus,fable").split(","))
WORKSPACE = os.environ.get("BRIDGE_WORKSPACE", "/opt/lab-bridge/workspace")
AUDIT = os.environ.get("BRIDGE_AUDIT", "/opt/lab-bridge/audit.jsonl")
CLAUDE_BIN = os.environ.get("CLAUDE_BIN", "claude")
MAX_PER_MIN = int(os.environ.get("BRIDGE_MAX_PER_MIN", "40"))
MAX_PER_DAY = int(os.environ.get("BRIDGE_MAX_PER_DAY", "1500"))
MAX_CONCURRENT = int(os.environ.get("BRIDGE_MAX_CONCURRENT", "3"))
MAX_PROMPT_CHARS = int(os.environ.get("BRIDGE_MAX_PROMPT_CHARS", "80000"))

PROFILES = {
    "none": {"tools": [], "timeout": int(os.environ.get("BRIDGE_TIMEOUT_S", "150")), "max_turns": 4},
    "search": {"tools": ["WebSearch", "WebFetch"], "timeout": int(os.environ.get("BRIDGE_SEARCH_TIMEOUT_S", "300")),
               "max_turns": 12},
}

_lock = threading.Lock()
_slots = threading.BoundedSemaphore(MAX_CONCURRENT)
_recent: deque[float] = deque()
_day = {"stamp": time.strftime("%Y-%m-%d"), "count": 0}


def quota_ok() -> tuple[bool, str]:
    with _lock:
        today = time.strftime("%Y-%m-%d")
        if today != _day["stamp"]:
            _day.update(stamp=today, count=0)
        if _day["count"] >= MAX_PER_DAY:
            return False, f"daily cap reached ({MAX_PER_DAY})"
        now = time.monotonic()
        while _recent and now - _recent[0] > 60:
            _recent.popleft()
        if len(_recent) >= MAX_PER_MIN:
            return False, f"rate limit ({MAX_PER_MIN}/min)"
        _recent.append(now)
        _day["count"] += 1
        return True, ""


def audit(row: dict) -> None:
    row = {"time": datetime.now(timezone.utc).isoformat(), **row}
    try:
        with _lock, open(AUDIT, "a") as f:
            f.write(json.dumps(row) + "\n")
    except OSError as exc:
        logger.error("audit write failed: %s", exc)


def decide(profile: str, model: str) -> dict:
    spec = PROFILES.get(profile)
    if spec is None:
        return {"decision": "deny", "profile": profile, "tools": [], "rule": f"unknown profile '{profile}'"}
    if model not in MODELS:
        return {"decision": "deny", "profile": profile, "tools": [], "rule": f"model '{model}' not allowed"}
    tools = spec["tools"]
    rule = "no tools" if not tools else "web read only: " + ", ".join(tools)
    return {"decision": "allow", "profile": profile, "tools": tools, "rule": f"profile {profile}: {rule}"}


def build_cmd(prompt: str, system: str, model: str, schema: dict | None, spec: dict) -> list[str]:
    cmd = [CLAUDE_BIN, "-p", prompt, "--model", model,
           "--output-format", "stream-json", "--verbose",
           "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
           "--max-turns", str(spec["max_turns"]),
           "--system-prompt", system or "You are a careful financial research assistant."]
    if spec["tools"]:
        cmd += ["--tools", ",".join(spec["tools"]), "--allowed-tools", *spec["tools"]]
    else:
        cmd += ["--tools", ""]
    if schema:
        cmd += ["--json-schema", json.dumps(schema)]
    return cmd


def parse_stream(stdout: str) -> dict:
    # stream-json: one JSON object per line; tool_use blocks arrive in assistant messages,
    # their results in user messages, and the last line is the result
    uses, results, final = {}, {}, None
    for line in stdout.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        content = (msg.get("message") or {}).get("content") or []
        if kind == "assistant":
            for block in content:
                if isinstance(block, dict) and block.get("type") in ("tool_use", "server_tool_use"):
                    uses[block.get("id")] = {"name": block.get("name"), "input": block.get("input")}
        elif kind == "user":
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    body = block.get("content")
                    if isinstance(body, list):
                        body = " ".join(b.get("text", "") for b in body if isinstance(b, dict))
                    results[block.get("tool_use_id")] = {"result": str(body)[:4000],
                                                         "is_error": bool(block.get("is_error"))}
        elif kind == "result":
            final = msg
    tool_uses = [{"id": k, **v, **results.get(k, {})} for k, v in uses.items() if v["name"] != "StructuredOutput"]
    return {"final": final, "tool_uses": tool_uses}


def run(data: dict) -> tuple[int, dict]:
    profile = (data.get("profile") or "none").strip()
    model = (data.get("model") or DEFAULT_MODEL).strip()
    requester = str(data.get("requester") or "unknown")[:120]
    run_id = str(data.get("run_id") or "")[:120]
    purpose = str(data.get("purpose") or "")[:120]
    prompt = (data.get("prompt") or "").strip()
    system = (data.get("system") or "").strip()
    schema = data.get("json_schema")
    authz = decide(profile, model)
    base = {"requester": requester, "run_id": run_id, "purpose": purpose, "profile": profile, "model": model}
    if authz["decision"] != "allow":
        audit({**base, "decision": "deny", "rule": authz["rule"]})
        return 403, {"error": authz["rule"], "authorization": authz}
    if not prompt:
        return 400, {"error": "empty prompt"}
    if len(prompt) + len(system) > MAX_PROMPT_CHARS:
        audit({**base, "decision": "deny", "rule": "prompt too long"})
        return 413, {"error": f"prompt over {MAX_PROMPT_CHARS} chars", "authorization": {**authz, "decision": "deny",
                                                                                            "rule": "prompt too long"}}
    if schema is not None and not isinstance(schema, dict):
        return 400, {"error": "json_schema must be an object"}
    ok, why = quota_ok()
    if not ok:
        audit({**base, "decision": "deny", "rule": why})
        return 429, {"error": why, "authorization": {**authz, "decision": "deny", "rule": why}}
    spec = PROFILES[profile]
    env = {"HOME": "/root", "PATH": "<path>:/usr/local/bin:/usr/bin:/bin", "CI": "1", "NO_COLOR": "1",
           "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    started = time.time()
    with _slots:
        try:
            proc = subprocess.run(build_cmd(prompt, system, model, schema, spec), capture_output=True, text=True,
                                  timeout=spec["timeout"], cwd=WORKSPACE, env=env, check=False)
        except subprocess.TimeoutExpired:
            audit({**base, "decision": "allow", "error": "timeout"})
            logger.error("timeout after %ss run=%s purpose=%s", spec["timeout"], run_id, purpose)
            return 504, {"error": "timeout", "authorization": authz}
    parsed = parse_stream(proc.stdout)
    final = parsed["final"]
    if final is None or final.get("is_error") or proc.returncode != 0:
        detail = (final or {}).get("result") or (final or {}).get("errors") or proc.stderr[-400:] or proc.stdout[-400:]
        audit({**base, "decision": "allow", "error": "cli error"})
        logger.error("cli error rc=%s run=%s: %s", proc.returncode, run_id, str(detail)[:300])
        return 502, {"error": "cli error", "detail": str(detail)[:300], "authorization": authz}
    usage_by_model = final.get("modelUsage") or {}
    canonical = max(usage_by_model, key=lambda m: usage_by_model[m].get("outputTokens", 0)) if usage_by_model else model
    usage = final.get("usage") or {}
    body = {
        "text": (final.get("result") or "").strip(),
        "structured": final.get("structured_output"),
        "model": canonical,
        "alias": model,
        "provider": "anthropic",
        "usage": {"input_tokens": usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
                  + usage.get("cache_creation_input_tokens", 0),
                  "output_tokens": usage.get("output_tokens", 0),
                  "cache_read_tokens": usage.get("cache_read_input_tokens", 0)},
        "cost_usd": final.get("total_cost_usd"),
        "duration_ms": int((time.time() - started) * 1000),
        "num_turns": final.get("num_turns"),
        "stop_reason": final.get("stop_reason"),
        "session_id": final.get("session_id"),
        "tool_uses": parsed["tool_uses"],
        "permission_denials": final.get("permission_denials") or [],
        "authorization": authz,
        "account": "claude-cli host login",
    }
    audit({**base, "decision": "allow", "served": canonical, "in": body["usage"]["input_tokens"],
           "out": body["usage"]["output_tokens"], "cost": body["cost_usd"], "tools": len(body["tool_uses"]),
           "ms": body["duration_ms"]})
    logger.info("ok run=%s purpose=%s profile=%s model=%s ms=%d cost=%s", run_id, purpose, profile, canonical,
                body["duration_ms"], body["cost_usd"])
    return 200, body


class Handler(BaseHTTPRequestHandler):
    server_version = "lab-bridge/1.0"

    def log_message(self, fmt, *args):
        logger.debug(fmt, *args)

    def reply(self, code: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def authorized(self) -> bool:
        return bool(TOKEN) and self.headers.get("Authorization", "") == f"Bearer {TOKEN}"

    def do_GET(self):  # noqa: N802
        if self.path != "/healthz":
            return self.reply(404, {"error": "not found"})
        if not self.authorized():
            return self.reply(401, {"error": "unauthorized"})
        with _lock:
            used = _day["count"]
        self.reply(200, {"status": "ok", "used_today": used, "cap": MAX_PER_DAY,
                         "profiles": {k: v["tools"] for k, v in PROFILES.items()}, "models": sorted(MODELS)})

    def do_POST(self):  # noqa: N802
        if self.path != "/v1/complete":
            return self.reply(404, {"error": "not found"})
        if not self.authorized():
            logger.warning("401 from %s", self.client_address[0])
            return self.reply(401, {"error": "unauthorized"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 400_000:
            return self.reply(400, {"error": "bad length"})
        try:
            data = json.loads(self.rfile.read(length))
        except ValueError:
            return self.reply(400, {"error": "invalid json"})
        try:
            code, body = run(data)
        except Exception as exc:  # never let one request take the server down
            logger.error("request failed: %s", exc, exc_info=True)
            code, body = 500, {"error": "internal error"}
        self.reply(code, body)


def main() -> int:
    logging.basicConfig(level=os.environ.get("BRIDGE_LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)-8s %(message)s", stream=sys.stdout)
    if not TOKEN:
        logger.error("BRIDGE_TOKEN is empty; refusing to start")
        return 1
    os.makedirs(WORKSPACE, exist_ok=True)

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    servers = []
    for host in BINDS:
        if host in ("0.0.0.0", "::"):
            logger.error("refusing to bind %s: Docker bypasses UFW", host)
            continue
        for attempt in range(30):
            # the compose gateway appears only once Docker has created the network
            try:
                socket.inet_aton(host)
                servers.append(Server((host, PORT), Handler))
                logger.info("listening on %s:%d", host, PORT)
                break
            except OSError as exc:
                if attempt == 29:
                    logger.warning("could not bind %s:%d (%s)", host, PORT, exc)
                time.sleep(2)
    if not servers:
        return 1
    for s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    logger.info("bridge up profiles=%s models=%s caps=%d/min %d/day concurrency=%d",
                {k: v["tools"] for k, v in PROFILES.items()}, sorted(MODELS), MAX_PER_MIN, MAX_PER_DAY, MAX_CONCURRENT)
    while True:
        time.sleep(3600)


# --- LLM input/output log (03/12/2026, owner's order: every LLM input and output is
# logged). One JSON line per call with the full prompt/system and the full answer, in
# llm_io.jsonl next to this file (the only path this unit may write; rotated 1 year by
# /etc/logrotate.d/llm-io). Wraps the request function; nothing else changes.
_IO_LOG = os.environ.get("BRIDGE_IO_LOG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "llm_io.jsonl"))
_IO_MAX = 256 * 1024
_io_lock = threading.Lock()


def _io_cap(v):
    if isinstance(v, str) and len(v) > _IO_MAX:
        return v[:_IO_MAX] + f"...[truncated {len(v) - _IO_MAX} chars]"
    return v


def _io_write(rec):
    try:
        rec = {k: _io_cap(v) for k, v in rec.items()}
        line = json.dumps(rec, ensure_ascii=False, default=str)
        with _io_lock, open(_IO_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as exc:  # never break the bridge because of the log
        logger.error("llm io log write failed: %s", exc, exc_info=True)


_run_without_io_log = run


def run(data: dict) -> tuple[int, dict]:
    started = time.time()
    status, body = _run_without_io_log(data)
    body = body if isinstance(body, dict) else {}
    _io_write({
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "source": "claude-bridge", "bridge": os.path.basename(os.path.dirname(os.path.abspath(__file__))),
        "status": status, "requester": data.get("requester"), "run_id": data.get("run_id"),
        "purpose": data.get("purpose"), "profile": data.get("profile"),
        "model_requested": data.get("model"), "model_answered": body.get("model"),
        "system": data.get("system"), "prompt": data.get("prompt"),
        "json_schema": json.dumps(data.get("json_schema"), ensure_ascii=False) if data.get("json_schema") else None,
        "response_text": body.get("text"),
        "structured": json.dumps(body.get("structured"), ensure_ascii=False) if body.get("structured") is not None else None,
        "tool_uses": json.dumps(body.get("tool_uses"), ensure_ascii=False) if body.get("tool_uses") else None,
        "usage": body.get("usage"), "cost_usd": body.get("cost_usd"),
        "error": body.get("error"), "detail": body.get("detail"),
        "duration_ms": int((time.time() - started) * 1000),
    })
    return status, body


if __name__ == "__main__":
    raise SystemExit(main())
