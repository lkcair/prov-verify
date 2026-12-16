"""A2A client for calling agent plugins (other frameworks). Every A2A request and response is logged as a native
event of the calling run, which the PROV-VOC A2A converter reads."""

import json
import logging

import httpx
from a2a.client import A2ACardResolver, ClientFactory
from a2a.client.client import ClientConfig
from a2a.helpers.proto_helpers import new_text_message
from a2a.types.a2a_pb2 import Role, SendMessageRequest

logger = logging.getLogger(__name__)


async def send(base, agent, run_id, text, events, timeout=900):
    async def wire_request(r):
        events("a2a", direction="request", agent=agent, method=r.method, path=r.url.path,
               body=json.loads(r.content) if r.content else None)

    async def wire_response(r):
        await r.aread()
        try:
            body = r.json() if r.content else None
        except ValueError:
            body = None
        events("a2a", direction="response", agent=agent, status=r.status_code, path=r.request.url.path, body=body)

    async with httpx.AsyncClient(timeout=timeout, event_hooks={"request": [wire_request], "response": [wire_response]}) as hx:
        card = await A2ACardResolver(hx, base).get_agent_card()
        client = ClientFactory(ClientConfig(httpx_client=hx, streaming=False)).create(card)
        message = new_text_message(text, context_id=run_id, role=Role.ROLE_USER)
        logger.info("A2A to %s (%s) run=%s", agent, base, run_id)
        async for event in client.send_message(SendMessageRequest(message=message)):
            task = event.task
            answer = " ".join(p.text for a in task.artifacts for p in a.parts if p.text)
            return {"task_id": task.id, "state": task.status.state, "answer": answer, "card": card.name}
    return {"answer": "", "state": None}
