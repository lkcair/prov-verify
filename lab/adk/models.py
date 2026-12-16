"""Model backends for ADK: the host Claude CLI through the bridge, OpenRouter through LiteLLM, or Gemini."""

import json
import logging
import os
from typing import AsyncGenerator, Callable, Optional

from google.adk.models.base_llm import BaseLlm
from google.adk.models._capabilities import LlmCapabilities
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from common import bridge, chatproto, providers

logger = logging.getLogger(__name__)


def _turns(req: LlmRequest):
    turns = []
    system = req.config.system_instruction if req.config else None
    if system:
        text = system if isinstance(system, str) else " ".join(
            p.text or "" for p in (system.parts if hasattr(system, "parts") else []) if p.text)
        turns.append({"role": "system", "text": text})
    for content in req.contents:
        role = "assistant" if content.role == "model" else "user"
        texts, calls = [], []
        for p in content.parts or []:
            if p.thought:
                continue
            if p.text:
                texts.append(p.text)
            if p.function_call:
                calls.append({"id": p.function_call.id, "name": p.function_call.name,
                              "arguments": p.function_call.args or {}})
            if p.function_response:
                turns.append({"role": "tool", "tool_call_id": p.function_response.id,
                              "name": p.function_response.name,
                              "text": json.dumps(p.function_response.response, default=str)[:20000]})
        if texts or calls:
            turns.append({"role": role, "text": "\n".join(texts), "tool_calls": calls})
    return turns


def _tools(req: LlmRequest):
    specs = []
    for tool in (req.config.tools or []) if req.config else []:
        for fd in getattr(tool, "function_declarations", None) or []:
            params = fd.parameters_json_schema or (
                fd.parameters.model_dump(mode="json", exclude_none=True) if fd.parameters else None)
            specs.append({"name": fd.name, "description": fd.description or "", "parameters": params})
    return specs


def _json_schema(schema):
    # ADK hands an output schema as a pydantic class, a raw dict, or a google Schema
    if schema is None:
        return None
    if isinstance(schema, dict):
        return schema
    if hasattr(schema, "model_json_schema"):
        return schema.model_json_schema()
    if hasattr(schema, "json_schema") and schema.json_schema is not None:
        return schema.json_schema.model_dump(mode="json", exclude_none=True)
    return None


class ClaudeCLI(BaseLlm):
    """An ADK model whose turns are answered by the host's logged-in Claude CLI."""

    run_of: Optional[Callable[[], tuple]] = None
    on_reply: Optional[Callable[..., None]] = None

    @property
    def capabilities(self) -> LlmCapabilities:
        return LlmCapabilities(output_schema_and_tools=True)

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False
                                     ) -> AsyncGenerator[LlmResponse, None]:
        turns, tools = _turns(llm_request), _tools(llm_request)
        schema = None
        if llm_request.config:
            schema = _json_schema(llm_request.config.response_json_schema or llm_request.config.response_schema)
        run_id, requester, agent = self.run_of() if self.run_of else ("", "lab", "")
        try:
            reply = await bridge.acomplete(
                chatproto.prompt(turns, tools, schema), system=chatproto.system_of(turns, tools),
                model=llm_request.model or self.model, schema=chatproto.schema(tools, schema) if tools else schema,
                requester=requester, run_id=run_id, purpose=f"adk:{agent}")
        except bridge.BridgeError as exc:
            logger.error("bridge refused %s: %s", agent, exc)
            if self.on_reply:
                self.on_reply(None, exc.body.get("authorization"), "", [])
            yield LlmResponse(error_code=str(exc.status), error_message=str(exc))
            return
        text, calls = chatproto.parse(reply, tools)
        parts = [types.Part(function_call=types.FunctionCall(id=c["id"], name=c["name"], args=c["arguments"]))
                 for c in calls]
        if text and not calls:
            parts = [types.Part(text=text)]
        usage = reply.get("usage") or {}
        if self.on_reply:
            self.on_reply(reply, reply.get("authorization"), text if not calls else "", calls)
        yield LlmResponse(
            content=types.Content(role="model", parts=parts or [types.Part(text="")]),
            model_version=reply.get("model"),
            finish_reason=types.FinishReason.STOP,
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=usage.get("input_tokens"), candidates_token_count=usage.get("output_tokens"),
                cached_content_token_count=usage.get("cache_read_tokens"),
                total_token_count=(usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0)),
            custom_metadata={"cost_usd": reply.get("cost_usd"), "served_by": "claude-cli",
                             "tool_calls": [c["id"] for c in calls]})


def model(provider, role, run_of=None, on_reply=None):
    name = providers.model_for(provider, role)
    if provider == "claude-cli":
        return ClaudeCLI(model=name, run_of=run_of, on_reply=on_reply)
    if provider == "openrouter":
        from google.adk.models.lite_llm import LiteLlm
        return LiteLlm(model=f"openrouter/{name}", api_key=os.environ.get("OPENROUTER_API_KEY"))
    if provider == "gemini":
        return name  # ADK's own Gemini class resolves the model name
    raise ValueError(provider)
