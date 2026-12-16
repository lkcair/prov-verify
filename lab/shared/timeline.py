"""A readable timeline of a run from the native events of every framework, for the UI while it runs."""

import json

from common import runlog

DESK_NODES = {"filings": "filings analysis", "solvency": "solvency analysis", "note": "filings note to memory",
              "brief": "desk reply read from memory"}


def _rows(path):
    try:
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]
    except OSError:
        return []


def build(run_id, limit=500):
    try:
        requester = json.loads((runlog.RUNS / run_id / "meta.json").read_text()).get("requester")
    except (OSError, ValueError):
        requester = None
    out = []
    for e in _rows(runlog.RUNS / run_id / "adk" / "events.jsonl"):
        k, item = e["kind"], None
        if k == "event":
            ev = e["event"]
            node = ((ev.get("node_info") or {}).get("path") or "").rsplit("/", 1)[-1].split("@")[0]
            delta = (ev.get("actions") or {}).get("state_delta") or {}
            for p in (ev.get("content") or {}).get("parts") or []:
                if (p.get("function_call") or {}).get("name") == "adk_request_input":
                    out.append({"time": e["time"], "framework": "adk", "kind": "approval",
                                "what": "waiting for a person to approve"})
            if "lab_routing" in delta:
                r = delta["lab_routing"]
                out.append({"time": e["time"], "framework": "adk", "kind": "routing", "detail": r.get("reason"),
                            "what": f"{r.get('by', 'coordinator').replace('_', ' ')} asked {', '.join(r['selected'])} of {len(r['candidates'])} analysts"})
            for g in delta.get("lab_evidence") or []:
                via = " (LangGraph desk over A2A)" if g.get("via") else ""
                out.append({"time": e["time"], "framework": "adk", "kind": "evidence",
                            "what": f"{g['by'].replace('_', ' ')} gave {len(g['items'])} evidence items{via}"})
            if "lab_instrument" in delta:
                s = delta["lab_instrument"].get("subject") or {}
                out.append({"time": e["time"], "framework": "adk", "kind": "routing", "detail": delta["lab_instrument"].get("reason"),
                            "what": f"instrument: {s.get('name')} ({s.get('asset_class')}, {s.get('symbol') or 'no market symbol'})"})
            for f in delta.get("lab_identity") or []:
                out.append({"time": e["time"], "framework": "adk", "kind": "check",
                            "what": f"{f['by']} set aside {len(f['excluded'])} sources about another entity than {f.get('subject')}",
                            "detail": ", ".join(f"{x['id']} ({x.get('about')})" for x in f["excluded"])[:300]})
            for f in delta.get("lab_contract") or []:
                bad = [c for c in f.get("checks") or [] if c.get("outcome") == "fail"]
                out.append({"time": e["time"], "framework": "adk", "kind": "check" if not bad else "error",
                            "what": f"application checked the filings desk answer to request {f.get('request_id')}: "
                                    + (", ".join(c["name"] for c in bad) + " failed" if bad else
                                       f"{len(f.get('checks') or [])} checks passed"),
                            "detail": "; ".join(c.get("reason", "") for c in bad)[:300] or None})
            if "lab_handoff" in delta:
                out.append({"time": e["time"], "framework": "adk", "kind": "handoff", "what": f"handoff {delta['lab_handoff'].get('from', 'coordinator').replace('_', ' ')} to writer"})
            if "lab_claims" in delta:
                c = delta["lab_claims"]
                out.append({"time": e["time"], "framework": "adk", "kind": "draft",
                            "what": f"writer drafted {len(c['claims'])} sentences (draft {c['draft']})"})
            if "lab_check" in delta:
                c = delta["lab_check"]
                out.append({"time": e["time"], "framework": "adk", "kind": "check", "detail": c.get("reason"),
                            "what": f"verification of draft {c['iteration']}: {c['outcome']}"})
            if "lab_approval" in delta:
                a = delta["lab_approval"]
                who = "the requester" if a.get("person") in (None, requester) else a.get("person")
                out.append({"time": e["time"], "framework": "adk", "kind": "approval", "what": f"{who} answered {a['outcome']}"})
            if "lab_effect" in delta:
                out.append({"time": e["time"], "framework": "adk", "kind": "effect",
                            "what": f"published {delta['lab_effect']['target']}"})
            if node in ("intake",) and not delta.get("lab_routing"):
                out.append({"time": e["time"], "framework": "adk", "kind": "node", "what": "request received"})
        elif k == "agent_start":
            item = {"what": f"{e['agent'].replace('_', ' ')} started", "kind": "agent"}
        elif k == "tool_start":
            item = {"what": f"{(e.get('agent') or '').replace('_', ' ')} called {e['tool']}", "kind": "tool"}
        elif k == "tool_error":
            item = {"what": f"{e['tool']} failed ({e.get('error')}), retrying", "kind": "error"}
        elif k == "search_trace":
            item = {"what": f"web search through the Claude CLI ({len(e.get('tool_uses') or [])} searches and page reads)",
                    "kind": "search"}
        elif k == "a2a" and e.get("direction") == "request" and (e.get("body") or {}).get("method"):
            item = {"what": f"A2A message to the {e.get('agent', 'plugin').replace('_', ' ')} (LangGraph)", "kind": "a2a"}
        if item:
            out.append({"time": e["time"], "framework": "adk", **item})
    lg = _rows(runlog.RUNS / run_id / "langgraph" / "events.jsonl")
    names = {e["run_id"]: e.get("name") for e in lg if e.get("kind") == "chain_start"}
    for e in lg:
        k, item = e["kind"], None
        if k == "chain_start" and e.get("name") in DESK_NODES and e.get("name") == e.get("langgraph_node"):
            item = {"what": f"{DESK_NODES[e['name']]} started", "kind": "node"}
        elif k == "chain_end" and names.get(e["run_id"]) in DESK_NODES:
            item = {"what": f"{DESK_NODES[names[e['run_id']]]} finished", "kind": "node"}
        elif k == "tool_start":
            item = {"what": f"tool {e.get('name')}", "kind": "tool"}
        elif k == "evidence":
            item = {"what": f"{e['by'].replace('_', ' ')} gave {len(e['items'])} evidence items", "kind": "evidence"}
        elif k == "memory_write":
            item = {"what": f"{e['by'].replace('_', ' ')} wrote memory {e['key']}", "kind": "memory"}
        elif k == "task_start":
            item = {"what": "A2A task received from the ADK workflow", "kind": "a2a"}
        if item:
            out.append({"time": e["time"], "framework": "langgraph", **item})
    out.sort(key=lambda x: x["time"])
    return out[-limit:]


NODES = ["intake", "instrument", "research", "handoff", "write", "verify", "approval", "publish"]
# runs before the research director had a coordinator, routing, analysts, and research_more nodes
OLD_NODES = ["intake", "instrument", "coordinator", "routing", "analysts", "handoff", "write", "verify", "research_more",
             "approval", "publish"]
ANALYST_NODES = {"market_analyst": "market_analyst", "research_team": "research_lead"}


def flow(run_id, status):
    """Where the run is in the workflow, from the node path ADK writes on every event: each node done, active, pending,
    or skipped, how often it ran, and the analysts' own states."""
    seen, done, last = {}, {}, None
    sub_seen, sub_done, selected, a2a = set(), set(), None, {"request": False, "response": False}
    redos, subject = 0, None
    for e in _rows(runlog.RUNS / run_id / "adk" / "events.jsonl"):
        if e["kind"] == "a2a":
            a2a[e.get("direction", "request")] = True
            continue
        if e["kind"] != "event":
            continue
        ev = e["event"]
        info = ev.get("node_info") or {}
        parts = (info.get("path") or "").split("/")
        if len(parts) < 2:
            continue
        top, _, n = parts[1].partition("@")
        n = int(n) if n.isdigit() else 1
        seen[top] = max(seen.get(top, 0), n)
        last = top
        if len(parts) == 2 and info.get("output_for"):
            done[top] = max(done.get(top, 0), n)
        if len(parts) >= 3:
            sub = parts[2].split("@")[0]
            sub_seen.add(sub)
            if len(parts) == 3 and info.get("output_for"):
                sub_done.add(sub)
        delta = (ev.get("actions") or {}).get("state_delta") or {}
        if "lab_routing" in delta:
            selected = delta["lab_routing"]["selected"]
        if "lab_instrument" in delta:
            subject = delta["lab_instrument"].get("subject")
        if (delta.get("lab_approval") or {}).get("outcome") == "edit":
            redos += 1
    # agents asked as tools run in sessions of their own, so their start and end come from the plugin's callbacks
    for e in _rows(runlog.RUNS / run_id / "adk" / "events.jsonl"):
        if e["kind"] == "agent_start":
            sub_seen.add(e.get("agent"))
        elif e["kind"] == "agent_end":
            sub_done.add(e.get("agent"))
    live = status in ("queued", "running", "recording")
    finished = status in ("published", "rejected")
    nodes = []
    old = "research" not in seen and any(n in seen for n in ("coordinator", "routing", "analysts"))
    for name in (OLD_NODES if old else NODES):
        if name == "approval" and status == "awaiting_approval":
            state = "active"
        elif live and last == name and status != "recording":
            state = "active"
        elif name in seen or (finished and name in ("approval", "publish")):
            state = "done"
        else:
            state = "pending"
        if name in ("research_more", "instrument") and name not in seen and (finished or status == "awaiting_approval"):
            # no more research was needed; or the run is older than the instrument step
            state = "skipped"
        if name == "publish" and status == "rejected":
            state = "rejected"
        if status == "failed" and last == name:
            state = "failed"
        nodes.append({"id": name, "state": state, "runs": seen.get(name, 0)})
    analysts = {}
    for a in ("market_analyst", "filings_desk", "research_team"):
        if selected is not None and a not in selected:
            analysts[a] = "skipped"
        elif a == "filings_desk":
            analysts[a] = "done" if a2a["response"] else "active" if a2a["request"] else "pending"
        else:
            sub = ANALYST_NODES[a]
            analysts[a] = "done" if sub in sub_done else "active" if sub in sub_seen else "pending"
    return {"nodes": nodes, "analysts": analysts, "selected": selected, "current": last if live else None,
            "recording": status == "recording", "subject": subject,
            "old": old,
            "loops": {"drafts": seen.get("write", 0), "verifications": seen.get("verify", 0),
                      "research_more": seen.get("research_more", 0) if old else max(seen.get("research", 0) - 1, 0),
                      "redos": redos}}
