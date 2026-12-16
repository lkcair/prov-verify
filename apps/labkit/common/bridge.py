"""Client of the host Claude CLI bridge (lab/bridge/bridge.py)."""

import asyncio
import logging
import os
import time

import httpx

logger = logging.getLogger(__name__)

URL = os.environ.get("LAB_BRIDGE_URL", "http://172.19.0.1:4025")
TOKEN = os.environ.get("LAB_BRIDGE_TOKEN", "")
RETRY = {429: 20.0, 502: 3.0, 504: 3.0}


class BridgeError(RuntimeError):
    def __init__(self, status, body):
        super().__init__(f"bridge {status}: {body.get('error')} {body.get('detail', '')}".strip())
        self.status, self.body = status, body


DECLARE = (" Declare the source of every number you write in prose. Right after the number, add one tag in square "
           "brackets: [tool] when a tool result in this conversation states it, [report] when a report or a message "
           "of another agent that you received states it, or [computed] when you calculated it yourself. Example: "
           "revenue of 143.8bn [tool], up 16% [computed]. Add no tag inside the arguments of tool calls, dates, or code.")


def payload(prompt, system, model, schema, profile, requester, run_id, purpose):
    if os.environ.get("PVERIFY_DECLARE") and profile == "none":
        system = (system or "") + DECLARE
    body = {"prompt": prompt, "system": system, "model": model, "profile": profile,
            "requester": requester, "run_id": run_id, "purpose": purpose}
    if schema:
        body["json_schema"] = schema
    return body


def _timeout(profile):
    return 660.0 if profile == "search" else 960.0


def complete(prompt, system="", model="sonnet", schema=None, profile="none", requester="lab", run_id="",
             purpose=""):
    body = payload(prompt, system, model, schema, profile, requester, run_id, purpose)
    for attempt in range(3):
        r = httpx.post(f"{URL}/v1/complete", json=body, headers={"Authorization": f"Bearer {TOKEN}"},
                       timeout=_timeout(profile))
        data = r.json()
        if r.status_code == 200:
            return data
        if r.status_code in RETRY and attempt < 2:
            logger.warning("bridge %s on %s, retrying", r.status_code, purpose)
            time.sleep(RETRY[r.status_code] * (attempt + 1))
            continue
        raise BridgeError(r.status_code, data)


async def acomplete(prompt, system="", model="sonnet", schema=None, profile="none", requester="lab", run_id="",
                    purpose=""):
    body = payload(prompt, system, model, schema, profile, requester, run_id, purpose)
    async with httpx.AsyncClient(timeout=_timeout(profile)) as client:
        for attempt in range(3):
            r = await client.post(f"{URL}/v1/complete", json=body, headers={"Authorization": f"Bearer {TOKEN}"})
            data = r.json()
            if r.status_code == 200:
                return data
            if r.status_code in RETRY and attempt < 2:
                logger.warning("bridge %s on %s, retrying", r.status_code, purpose)
                await asyncio.sleep(RETRY[r.status_code] * (attempt + 1))
                continue
            raise BridgeError(r.status_code, data)
