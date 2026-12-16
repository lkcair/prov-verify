"""One structured model call outside any agent framework, for replays of a recorded step (the Why measurements)."""

import json
import logging
import os

from common import bridge, providers

logger = logging.getLogger(__name__)


async def judge(provider, role, system, prompt, schema, requester="lab", run_id="", purpose="judge"):
    name = providers.model_for(provider, role)
    if provider == "claude-cli":
        reply = await bridge.acomplete(prompt, system=system, model=name, schema=schema, requester=requester,
                                       run_id=run_id, purpose=purpose)
        return reply.get("structured") or json.loads(reply.get("text") or "{}")
    if provider == "openrouter":
        import litellm
        r = await litellm.acompletion(model=f"openrouter/{name}", api_key=os.environ.get("OPENROUTER_API_KEY"),
                                      messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                                      response_format={"type": "json_schema",
                                                       "json_schema": {"name": "answer", "schema": schema}})
        return json.loads(r.choices[0].message.content)
    if provider == "gemini":
        from google import genai
        from google.genai import types
        client = genai.Client()
        r = await client.aio.models.generate_content(model=name, contents=prompt, config=types.GenerateContentConfig(
            system_instruction=system, response_mime_type="application/json", response_json_schema=schema))
        return json.loads(r.text)
    raise ValueError(provider)
