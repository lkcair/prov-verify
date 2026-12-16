from langchain_core.callbacks import BaseCallbackHandler


class Native(BaseCallbackHandler):
    """LangChain callbacks as native events, the fields the PROV-VOC LangGraph converter reads."""

    def __init__(self, events):
        self.events = events

    def meta(self, metadata):
        keep = ("langgraph_node", "langgraph_step", "langgraph_triggers", "langgraph_checkpoint_ns", "thread_id")
        return {k: v for k, v in (metadata or {}).items() if k in keep}

    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, metadata=None, name=None, **kw):
        self.events("chain_start", run_id=run_id, parent_run_id=parent_run_id, name=name or kw.get("run_name"),
                    reads=sorted(inputs) if isinstance(inputs, dict) else None, **self.meta(metadata))

    def on_chain_end(self, outputs, *, run_id, **kw):
        self.events("chain_end", run_id=run_id, writes=sorted(outputs) if isinstance(outputs, dict) else None)

    def on_chain_error(self, error, *, run_id, **kw):
        self.events("chain_error", run_id=run_id, error=type(error).__name__)

    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, metadata=None, **kw):
        self.events("model_start", run_id=run_id, parent_run_id=parent_run_id, **self.meta(metadata))

    def on_llm_end(self, response, *, run_id, **kw):
        out = response.llm_output or {}
        self.events("model_end", run_id=run_id, usage=out.get("token_usage") or {}, model=out.get("model_name"),
                    authorization=out.get("authorization"), account=out.get("account"),
                    requester=out.get("requester"), duration_ms=out.get("duration_ms"))

    def on_tool_start(self, serialized, input_str, *, run_id, parent_run_id=None, metadata=None, **kw):
        self.events("tool_start", run_id=run_id, parent_run_id=parent_run_id, name=(serialized or {}).get("name"),
                    input=input_str, **self.meta(metadata))

    def on_tool_end(self, output, *, run_id, **kw):
        self.events("tool_end", run_id=run_id, output=str(getattr(output, "content", output)))

    def on_tool_error(self, error, *, run_id, **kw):
        self.events("tool_error", run_id=run_id, error=type(error).__name__)

    def on_custom_event(self, name, data_, *, run_id, metadata=None, **kw):
        self.events(name, run_id=run_id, **data_, **self.meta(metadata))

