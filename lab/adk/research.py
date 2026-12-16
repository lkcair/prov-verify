"""The ADK research team: a research lead that calls three single-turn searchers in parallel, with memory of what the
team already found in this run."""

from google.adk.agents import LlmAgent
from google.adk.tools import load_memory
from google.genai import types

from . import search_tools


async def remember(callback_context):
    # the lead's findings go to ADK's memory service, so a later request in the same run can load them
    inv = callback_context._invocation_context
    found = [e for e in inv.session.events if e.author == "research_lead" and e.content and any(
        p.text for p in e.content.parts or [] if not p.thought)]
    if found:
        await callback_context.add_events_to_memory(events=found[-1:])


def research_team(provider, m):
    config = types.GenerateContentConfig(temperature=0.2, max_output_tokens=4000)
    worker = dict(generate_content_config=config, mode="single_turn")
    if provider == "gemini":
        from google.adk.tools import google_search
        web = [google_search]
    else:
        web = [search_tools.web_search]
    web_searcher = LlmAgent(
        name="web_searcher", model=m("searcher"), description="Searches the web for facts about a company, with sources.",
        tools=web, **worker,
        instruction="You find facts on the web. Call web_search once or twice with focused queries, then reply with the "
                    "findings as a JSON list of {statement, url, published, publisher}. Keep only facts a page states.")
    filings_searcher = LlmAgent(
        name="filings_searcher", model=m("searcher"),
        description="Finds which recent SEC filings of a company discuss a topic.",
        tools=[search_tools.edgar_full_text_search], **worker,
        instruction="You search SEC filings. Call edgar_full_text_search with short exact phrases tied to the request "
                    "(for example a product, a risk, a lawsuit). Reply with the filings found as a JSON list of "
                    "{form, filed, period, url, phrase}.")
    news_searcher = LlmAgent(
        name="news_searcher", model=m("searcher"), description="Reads the latest news headlines about a company.",
        tools=[search_tools.company_news], **worker,
        instruction="Call company_news for the ticker. Reply with the headlines relevant to the request as a JSON list "
                    "of {title, url, published}. Headlines are reports, not verified facts.")
    return LlmAgent(
        name="research_lead", model=m("searcher"), generate_content_config=config, after_agent_callback=remember,
        description="Research lead: finds evidence on the web, in SEC filings, and in the news, always with sources.",
        sub_agents=[web_searcher, filings_searcher, news_searcher], tools=[load_memory],
        instruction="You lead a research team for financial research. First call load_memory with the ticker to see "
                    "what the team already found in this run. Then call the searchers you need, all at once in one "
                    "reply so they run in parallel: web_searcher for facts, filings_searcher for where SEC filings "
                    "discuss a topic, news_searcher for recent headlines. Call each searcher at most once. Finally reply "
                    "with JSON only: {\"findings\": [{\"statement\", \"url\", \"published\", \"found_by\", \"about\"}]}, "
                    "where about names the entity the finding describes, at most 10 "
                    "findings, each with its URL, newest and most primary first.")
