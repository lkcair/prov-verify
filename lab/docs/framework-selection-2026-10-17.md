# Agent framework selection: PROV-VOC paper and Report Lab plugins

Research report of 17/10/2026 (research agent, fresh sources read that day). Owner decision: keep all 17
integrations in the PROV-VOC paper, foreground the main ones. Items marked **unverified** were not confirmed at
their source.

## 1. Verdict

- Strands is already integrated (PROV-VOC.tex Setup line 884, converter `strands.py`, RQ2 paragraph line 970).
- The set is not weak: it holds every framework with adoption in two or more independent sources. What is weak is
  the justification and the presentation:
  - the rule is "monthly downloads" (line 883), which counts CI runs and dependent installs; AutoGen was excluded for
    maintenance mode while it had 12% in the 2025 survey;
  - the 17 mix kinds without naming them: graph orchestrators (LangGraph, MAF, ADK, Mastra), handoff SDKs (OpenAI
    Agents SDK, Strands, Pydantic AI, smolagents), team frameworks (CrewAI, Agno, AgentScope, AG2), a harness
    (Claude Agent SDK), retrieval/pipeline/program frameworks (LlamaIndex, Haystack, DSPy), a model SDK (Vercel);
  - RQ2 gives 17 equal paragraphs (about 1.5 pages), diluting the contrasts.
- Nothing big is missing. Llama Stack shows 17.4% in the 2026 survey but about 19k PyPI downloads a month (the two
  disagree). OpenClaw and Hermes Agent are assistant runtimes (harness tier).
- New argument: Measuring Agents in Production (arXiv 2512.04123v3, ICML 2026): 17 of 20 production case studies
  (85%) are built in house with direct API calls; of 29 teams with deployed agents, 60.7% use a framework (LangChain
  or LangGraph 25.0%, CrewAI 10.7%). The format converters (OTel GenAI, OpenInference) are the path for those
  systems and can be presented as a contribution, not only as the baseline.

## 2. Selection rule and core set (all 17 kept)

Core when at least 3 of: **S1** at least 4% in the Stack Overflow 2025 or 2026 agent-framework question (or its
official predecessor); **S2** a documented option of a hyperscaler managed runtime or built by a model vendor;
**S3** native delegation/handoff plus routing or parallel branches; **S4** top 10 by downloads among the 17
(secondary).

| Framework | S1 | S2 | S3 | S4 | Score |
|---|---|---|---|---|---|
| LangGraph | 2026 18.8% (LangChain 30.2%); 2025 16.2% | Google, Foundry, AgentCore | Y | 44.8M PyPI + 16.2M npm | 4 |
| OpenAI Agents SDK | 2026 23.8% | OpenAI, Foundry, AgentCore | Y | 12.4M + 9.1M | 4 |
| Google ADK | 2026 14.0% | Google | Y | 10.1M + 1.3M | 4 |
| Strands | 2026 4.0% | AWS AgentCore | Y | 37.1M + 2.4M (transitive) | 4 |
| Microsoft Agent Framework | via SK 5.0% + AutoGen 4.5% (2026) | Foundry | Y | 1.0M | 3 |
| CrewAI | 2026 5.5%, 2025 7.5% | weak | Y | 2.4M | 3+ |
| LlamaIndex | 2025 13.3% | weak | Y | 6.6M | 3 (weak S2) |
| Claude Agent SDK | not in the question | Anthropic, Foundry | partial | 29.8M + 51.9M | 2.5 |
| Pydantic AI | 2026 8.9% | n | partial | 23.9M | 2.5 |
| AG2 | n | Google template | Y | 0.16M | 2 |
| Mastra | 2026 3.0% | n | Y | 8.5M | 2 |
| Haystack | 2025 4.4% | n | partial | 0.57M | 1.5 |
| AgentScope | n | weak | Y | 0.20M | 1.5 |
| Vercel AI SDK | 2026 9.0% | n | n | model SDK | 1 |
| DSPy | 2026 3.6% | n | n | 5.3M | 1 |
| Agno | 2026 2.4% | n | Y | 1.8M | 1 |
| smolagents | 2026 2.6% | n | partial | 0.43M | 0.5 |

Core: LangGraph, OpenAI Agents SDK, Google ADK, Strands, Microsoft Agent Framework, CrewAI (one vendor framework each
from Google, AWS, Microsoft, OpenAI plus the most used independent one; graph, handoff, and team designs). Optional
7th: Claude Agent SDK as the harness example (only record with an agent created during the run; Parcha in finance
production; BGL unverified).

Presenting the rest: one Setup sentence with the rule and its sources (downloads as reach, secondary); gen-frameworks
keeps all 17 rows with a Kind column and a Core marker; RQ2 full paragraphs for the core and one condensed paragraph
for the breadth (spans name no agent: LlamaIndex, DSPy, Haystack, smolagents; exact joins: AgentScope; matching
joins: smolagents, AG2; workflow spans with loops and branches: Mastra; TypeScript base: Vercel). Matrix, declared,
and cost tables keep all rows ("12 of 12 on all 17" is the generalization evidence).

## 3. lab plugin order after LangGraph + ADK

| # | Plugin | Role | Why | Native A2A |
|---|---|---|---|---|
| 1 | Strands | evidence swarm | swarm handoffs + shared memory, AWS backed | A2AServer / A2AAgent |
| 2 | OpenAI Agents SDK (on OpenRouter models) | compliance gate, skeptic | most used in 2026; guardrails first class | wrap with a2a-sdk |
| 3 | Microsoft Agent Framework | approval workflow, verifier pool | supersteps, edge groups, request_info approvals, Magentic | A2AAgent (Python beta) |
| 4 | CrewAI | bull/bear analyst crew, router flow | spans join events exactly | delegation client and server |
| 5 | Claude Agent SDK | deep filing reader, a subagent per claim | spawned agents, permission decisions | none found |
| 6 | Pydantic AI | typed claim extraction | typed outputs, decision spans, cost | FastA2A |
| 7 | AG2 | debate (prover, refuter, judge) | Who&When builds on AG2 CaptainAgent | not checked |

Later: LlamaIndex (long 10-K RAG), DSPy (optimize the verifier on FinDVer, EMNLP 2024).
Finance precedent: TradingAgents (arXiv 2412.20138) on langgraph; FinRobot v0 on AutoGen; LangGraph lists BlackRock,
J.P. Morgan, Morningstar, Klarna among its case studies. No named finance deployment found for ADK, Strands, or the
OpenAI Agents SDK (ADK has a Google KYC reference architecture).

## 4. Behaviors for the finance task (PROV-VOC second reference task)

| # | Behavior | PROV-VOC terms | CQ |
|---|---|---|---|
| B1 | claim decomposition | AgentInvocation generates Message | CQ3, CQ7 |
| B2 | routing per claim type with candidates and reason | Routing, candidate, selected, reason | CQ4 |
| B3 | cross-framework A2A handoff | Handoff, task status, artifacts | CQ3 |
| B4 | parallel fan-out and join | branch, partOf, times | CQ9, CQ10 |
| B5 | retry and fallback (yfinance 429 to EDGAR) | retryOf, attempt, errorType | CQ1, CQ2, CQ8 |
| B6 | data vintage (as-of price, restatements) | version; validAt (gap) | CQ5, CQ7 |
| B7 | retrieval over filings | Retrieval, Document | CQ7 |
| B8 | shared evidence ledger with a conflicting write | Memory, MemoryRecord, wasRevisionOf | CQ5, CQ10 |
| B9 | cross-session reuse, stale after restatement | Session, cross-request read | CQ5 |
| B10 | evaluator loop with a cap | Check, iteration, outcome | CQ6, CQ8 |
| B11 | vote by three models of different providers | Vote, votedFor, usedModel | CQ6, CQ12 |
| B12 | compliance guardrail + human approval | Check; Check by prov:Person | CQ6 |
| B13 | published report as effect | Effect, target, irreversible | CQ3, CQ6 |
| B14 | a spawned verifier per claim | spawnedBy | N5 |
| B15 | async A2A task and human interrupt | status interrupted, sequence | CQ10 |
| B16 | Strands swarm | handoffs, branches, shared memory | CQ3, CQ9 |
| B17 | tokens, cost, budget stop | inputTokens, outputTokens, cost, cancelled | CQ11 |
| B18 | replay settings | temperature, seed, contentCaptured | CQ12 |
| B19 | failure attribution against labeled claims | FailureAttribution | N26 |

Why tab: execution questions map to CQ3/4/6/7/8/11 and the impact query; Shapley over the evidence a verdict depends
on by replaying the judge step (exact for n up to 8, sampling above); counterfactual replay with one intervention.

Vocabulary gaps: graded Attribution with a score; a replay/intervention link; validAt only on MemoryRecord (widen to
Entity); no abstain or insufficient-evidence outcome and no numeric confidence on a check; no Plan or Task term;
declared steps cannot be marked (knownBy is for edges); fallback vs retry only by convention; no loop-cap term.

## 5. Sources (accessed 17/10/2026)

- Stack Overflow 2026 survey, AI agent frameworks (n = 4,400): https://survey.stackoverflow.co/2026/ai/data
- Stack Overflow 2025 survey (3,758 responses): https://survey.stackoverflow.co/2025/ai
- Stack Overflow pulse April 2026 (chart and text disagree): https://stackoverflow.blog/2026/05/27/agents-on-a-leash-agentic-ai-remains-mostly-monitored-at-work/
- LangChain State of Agent Engineering (vendor sample): https://langchain.com/state-of-agent-engineering
- Measuring Agents in Production: https://arxiv.org/html/2512.04123v3
- MAST-Data: https://arxiv.org/html/2503.13657v3 ; Who&When: https://arxiv.org/html/2505.00212
- OpenAlex counts 2025 to 16/10/2026 (LangChain 1256, LangGraph 1023, AutoGen 367, CrewAI 364, DSPy 157, LlamaIndex
  141, ADK 40, Strands 13, ...; Agno, Haystack, AG2 noisy): https://api.openalex.org
- PyPI (pypistats.org) and npm (api.npmjs.org, 13/09 to 12/10/2026) counts as in the table.
- Strands launch: https://aws.amazon.com/blogs/opensource/introducing-strands-agents-an-open-source-ai-agents-sdk/
- AgentCore runtimes: https://aws.amazon.com/blogs/machine-learning/securely-launch-and-scale-your-agents-and-tools-on-amazon-bedrock-agentcore-runtime
- Google Agent Platform runtime guides: https://docs.cloud.google.com/agent-builder/agent-engine/overview
- ADK 2.0 at I/O 2026: https://virtualizationreview.com/articles/2026/05/19/google-io-26-fills-out-enterprise-agent-stack-with-managed-agents-adk-2.0.aspx
- Foundry hosted agents: https://devblogs.microsoft.com/all-things-azure/hostedagent/
- MAF 1.0 GA: https://techstrong.ai/features/microsoft-ships-agent-framework-1-0-a-production-ready-foundation-for-multi-agent-ai/
- AAIF: https://www.linuxfoundation.org/press/linux-foundation-announces-the-formation-of-the-agentic-ai-foundation
- A2A at the Linux Foundation: https://sdtimes.com/ai/googles-agent2agent-protocol-finds-new-home-at-the-linux-foundation/
- LangGraph case studies: https://docs.langchain.com/oss/python/langgraph/case-studies
- Parcha (Claude Agent SDK): https://claude.com/customers/parcha ; PwC (CrewAI): https://www.crewai.com/case-studies/pwc-accelerates-enterprise-scale-genai-adoption-with-crewai
- ADK KYC: https://cloud.google.com/blog/products/ai-machine-learning/build-kyc-agentic-workflows-with-googles-adk
- TradingAgents: https://arxiv.org/abs/2412.20138 ; FinRobot: https://github.com/AI4Finance-Foundation/FinRobot
- FinDVer: https://aclanthology.org/2024.emnlp-main.818 ; CLAIR-Fin: https://arxiv.org/pdf/2608.13706 (abstract only)
- Native A2A docs: LangGraph https://docs.langchain.com/langsmith/server-a2a ; Strands
  https://strandsagents.com/docs/user-guide/concepts/multi-agent/agent-to-agent/ ; MAF
  https://learn.microsoft.com/agent-framework/integrations/a2a ; CrewAI
  https://docs.crewai.com/v1.15.23/en/learn/a2a-agent-delegation.md ; Pydantic AI https://pydantic.dev/docs/ai/integrations/a2a/index.md

Unverified: A2A joining AAIF (one source); KPMG and Commerzbank on MAF; BGL on the Claude Agent SDK; Claude and OpenAI
SDKs as Foundry hosted options; Llama Stack status. arXiv and Semantic Scholar APIs returned 429 (OpenAlex used).
