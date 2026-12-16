import contextvars

from common import bridge

CURRENT = contextvars.ContextVar("current", default=("", "lab", ""))
SEARCH_LOG = contextvars.ContextVar("search_log", default=None)
FINDINGS = {
    "type": "object",
    "properties": {"findings": {"type": "array", "items": {
        "type": "object",
        "properties": {"statement": {"type": "string"}, "url": {"type": "string"},
                       "published": {"type": "string"}, "publisher": {"type": "string"}},
        "required": ["statement", "url"]}}},
    "required": ["findings"],
}


async def google_search(query: str) -> dict:
    """Search the web. Returns findings, each one fact with the URL of the page that states it and its date."""
    run_id, requester, agent = CURRENT.get()
    reply = await bridge.acomplete(
        f"Web search: {query}\n\nReturn at most 6 findings. Each finding is one fact you read on a page, with the URL "
        "of that page and its publication date.",
        system="You are a web search tool. You only report facts you read on a page.",
        model="sonnet", schema=FINDINGS, profile="search", requester=requester, run_id=run_id,
        purpose=f"tool:google_search:{agent}")
    log = SEARCH_LOG.get()
    if log:
        log(reply)
    return reply.get("structured") or {"findings": []}
