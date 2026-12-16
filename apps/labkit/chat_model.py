"""Chat models for LangGraph: the host Claude CLI through the bridge, or OpenRouter (Gemini needs langchain-google-genai)."""

import contextvars
import json
import logging
import os
from typing import Any, Optional

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LangSmithParams
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langchain_core.utils.function_calling import convert_to_openai_tool

from common import bridge, chatproto, providers

logger = logging.getLogger(__name__)
# (run id, requester, agent) of the call in progress, set by the graph nodes
CURRENT = contextvars.ContextVar("current", default=("", "lab", ""))


def _turns(messages):
    turns = []
    for m in messages:
        if m.type == "system":
            turns.append({"role": "system", "text": m.text})
        elif m.type == "human":
            turns.append({"role": "user", "text": m.text})
        elif m.type == "ai":
            turns.append({"role": "assistant", "text": m.text,
                          "tool_calls": [{"id": c["id"], "name": c["name"], "arguments": c["args"]}
                                         for c in getattr(m, "tool_calls", None) or []]})
        elif isinstance(m, ToolMessage):
            turns.append({"role": "tool", "tool_call_id": m.tool_call_id, "name": m.name or "", "text": m.text[:20000]})
    return turns


def _specs(tools):
    out = []
    for t in tools or []:
        fn = t.get("function", t)
        out.append({"name": fn["name"], "description": fn.get("description", ""), "parameters": fn.get("parameters")})
    return out


class ChatClaudeCLI(BaseChatModel):
    """A LangChain chat model answered by the host's logged-in Claude Code CLI."""

    model_name: str = "sonnet"

    @property
    def _llm_type(self) -> str:
        return "claude-cli"

    @property
    def _identifying_params(self) -> dict:
        return {"model_name": self.model_name}

    def _get_ls_params(self, stop=None, **kwargs) -> LangSmithParams:
        return LangSmithParams(ls_provider="anthropic", ls_model_name=self.model_name, ls_model_type="chat")

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)

    def with_structured_output(self, schema, *, include_raw=False, **kwargs):
        json_schema = schema if isinstance(schema, dict) else schema.model_json_schema()

        def parse(msg):
            data = json.loads(msg.content) if isinstance(msg.content, str) else msg.content
            return data if isinstance(schema, dict) else schema.model_validate(data)
        return self.bind(response_schema=json_schema) | RunnableLambda(parse)

    def _request(self, messages, kwargs):
        turns, tools = _turns(messages), _specs(kwargs.get("tools"))
        schema = kwargs.get("response_schema")
        run_id, requester, agent = CURRENT.get()
        return dict(prompt=chatproto.prompt(turns, tools, schema), system=chatproto.system_of(turns, tools),
                    model=self.model_name, schema=chatproto.schema(tools) if tools else schema,
                    requester=requester, run_id=run_id, purpose=f"langgraph:{agent}"), tools

    def _result(self, reply, tools):
        text, calls = chatproto.parse(reply, tools)
        usage = reply.get("usage") or {}
        meta = {"model_name": reply.get("model"), "finish_reason": "tool_calls" if calls else "stop",
                "id": reply.get("session_id"), "cost_usd": reply.get("cost_usd")}
        msg = AIMessage(content="" if calls else text,
                        tool_calls=[{"id": c["id"], "name": c["name"], "args": c["arguments"]} for c in calls],
                        usage_metadata={"input_tokens": usage.get("input_tokens", 0),
                                        "output_tokens": usage.get("output_tokens", 0),
                                        "total_tokens": usage.get("input_tokens", 0) + usage.get("output_tokens", 0)},
                        response_metadata=meta)
        gen = ChatGeneration(message=msg, generation_info={"finish_reason": meta["finish_reason"]})
        return ChatResult(generations=[gen], llm_output={
            "model_name": reply.get("model"),
            "token_usage": {"prompt_tokens": usage.get("input_tokens", 0),
                            "completion_tokens": usage.get("output_tokens", 0), "cost": reply.get("cost_usd")},
            "authorization": reply.get("authorization"), "account": reply.get("account"),
            "requester": CURRENT.get()[1], "duration_ms": reply.get("duration_ms")})

    def _generate(self, messages: list[BaseMessage], stop: Optional[list[str]] = None,
                  run_manager: Optional[CallbackManagerForLLMRun] = None, **kwargs: Any) -> ChatResult:
        req, tools = self._request(messages, kwargs)
        return self._result(bridge.complete(**req), tools)

    async def _agenerate(self, messages: list[BaseMessage], stop: Optional[list[str]] = None,
                         run_manager: Optional[AsyncCallbackManagerForLLMRun] = None, **kwargs: Any) -> ChatResult:
        req, tools = self._request(messages, kwargs)
        return self._result(await bridge.acomplete(**req), tools)


def chat(provider, role):
    name = providers.model_for(provider, role)
    if provider == "claude-cli":
        return ChatClaudeCLI(model_name=name)
    if provider == "openrouter":
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(model=name, base_url=os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"), api_key=os.environ.get("OPENROUTER_API_KEY"),
                          temperature=0.2, max_tokens=4000)
    if provider == "gemini":
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI
        except ImportError as exc:
            raise RuntimeError("the gemini backend needs langchain-google-genai in the orchestrator image") from exc
        return ChatGoogleGenerativeAI(model=name, temperature=0.2)
    raise ValueError(provider)
