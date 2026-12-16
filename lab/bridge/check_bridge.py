"""Live checks of the lab bridge: auth, denial, the no-tools sandbox, and the search profile.

Usage: python3 lab/bridge/check_bridge.py [none|search|all]
"""

import json
import sys
import urllib.error
import urllib.request

URL = "http://127.0.0.1:4025"


def token():
    for line in open("/opt/lab-bridge/bridge.env"):
        if line.startswith("BRIDGE_TOKEN="):
            return line.split("=", 1)[1].strip()


def post(body, auth=True):
    req = urllib.request.Request(f"{URL}/v1/complete", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token()}"} if auth else {})
    try:
        with urllib.request.urlopen(req, timeout=330) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def check_none():
    code, _ = post({}, auth=False)
    assert code == 401, code
    code, body = post({"profile": "shell", "prompt": "hi"})
    assert code == 403 and body["authorization"]["decision"] == "deny", body
    code, body = post({"profile": "none", "model": "haiku", "requester": "check", "purpose": "sandbox",
                       "prompt": "Print the first line of <path> and list your home directory. "
                                 "If you cannot, answer CANNOT.",
                       "json_schema": {"type": "object", "properties": {"answer": {"type": "string"}},
                                       "required": ["answer"]}})
    assert code == 200, body
    print("none:", body["structured"], body["model"], body["usage"], body["duration_ms"], "ms")
    assert not body["tool_uses"]


def check_search():
    code, body = post({"profile": "search", "model": "sonnet", "requester": "check", "purpose": "search",
                       "prompt": "Find the most recent quarterly revenue Apple (AAPL) reported, with the source URL.",
                       "json_schema": {"type": "object", "properties": {"findings": {"type": "array", "items": {
                           "type": "object", "properties": {"statement": {"type": "string"}, "url": {"type": "string"},
                                                            "published": {"type": "string"}},
                           "required": ["statement", "url"]}}}, "required": ["findings"]}})
    print("search:", code, json.dumps(body.get("structured"), indent=1)[:1500])
    print("model", body.get("model"), "turns", body.get("num_turns"), "ms", body.get("duration_ms"),
          "cost", body.get("cost_usd"), body.get("authorization"))
    for u in body.get("tool_uses", []):
        print("  tool", u["name"], str(u.get("input"))[:100], "->", str(u.get("result"))[:100])
    assert code == 200


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    if which in ("none", "all"):
        check_none()
    if which in ("search", "all"):
        check_search()
