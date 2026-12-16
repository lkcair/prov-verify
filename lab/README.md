# Report Lab

Full equity reports in which every sentence is checked against the sources it cites, written by agent frameworks
working together, with provenance captured as events happen and kept in layers (the PROV-DIST design) as PROV-VOC
facts. A Google ADK 2.x Workflow orchestrates; other frameworks plug in over A2A (today the LangGraph filings desk).
UI: the Lab tab of report-lab. Built 17 and 18/10/2026.

```
Next.js Lab tab -- /api/lab/* (Pro, requester = signed-in user) --> labterminal-lab :8000 (127.0.0.1:4026)
                                                                     Google ADK 2.13 Workflow + research team + Why
                                                                           |  A2A 1.0 (a2a-sdk 1.3.0)
                                                                           v
                                                                     labterminal-lab-desk :8002 (network only)
                                                                     LangGraph 1.2 filings desk
both services -- model calls --> lab-bridge (host systemd, 127.0.0.1 + 172.19.0.1:4025) --> logged-in Claude CLI
both services -- every native event and span, as it happens --> Redis stream provvoc:lab:events (labterminal-redis db 3)
    --> labterminal-lab-prov :8003 (network only): bronze, silver (Delta Lake), gold (labterminal-lab-pg,
        one PostgreSQL 16 database per site, and labterminal-lab-neo4j), the PROV-VOC record at the seal
```

## The workflow (Google ADK, `adk/workflow.py`)

`intake (code finds candidates) -> instrument (resolver) -> research (the research director, an ADK LlmAgent, asks
market_analyst and research_lead as agent tools and the LangGraph filings desk over A2A as a tool, in parallel, follows
up, and states why the evidence is enough) -> handoff -> write (LlmAgent writer, output schema) -> verify (figure check
in code, then the verifier LlmAgent reading the run's provenance graph; routes revise | research_more (back to the
director with the points it could not settle) | approve) -> approval (RequestInput, a person) -> publish (approve |
reject | redo -> instrument)`. Since 05/11 (owner: workflow for the steps that must happen, agent for the open part):
code keeps the director within limits in its tool callbacks (one market read, `MAX_RESEARCH` = 3 research calls a
run with the last kept for the verifier's gaps, `MAX_DIRECTOR_CALLS` = 6 tool calls a pass, the desk once and only
for an SEC registrant). Agent tools run in sessions of their own: the plugin files their events under the run through
the `lab_run` state key (`plugin.run_of`). Runs before 05/11 used coordinator -> routing -> analysts -> research_more;
the converters and the flow drawing read both.

- market_analyst: ADK LlmAgent with `get_market_data` (yfinance, plus market cap and P/E from XBRL).
- research_team: ADK `research_lead` with single-turn sub-agents `web_searcher` (Claude CLI WebSearch/WebFetch
  through the bridge's `search` profile, or Gemini `google_search`), `filings_searcher` (EDGAR full-text search),
  `news_searcher` (Yahoo RSS); `load_memory`; at most 4 web searches per run.
- filings_desk: the LangGraph plugin over A2A (`desk/`): filings analyst and solvency analyst in parallel
  (`create_agent`, `RetryPolicy`), a filings note written to the LangGraph store, then the reply read back from it.
- Instrument (what the report is about): code finds every instrument the symbol can name (`shared/data.candidates`:
  the exact Yahoo quote, the `-USD` crypto pair, Yahoo search, the SEC registrant with that ticker); the ADK
  `instrument_resolver` chooses one into a formal `Instrument` (symbol, name, asset class, SEC filer, reason,
  alternatives). Code then checks it (`settle_instrument`): the symbol must be a candidate code found, and SEC filings
  apply only when the registrant is the same entity (`data.same_entity`). If no candidate fits the person's note, the
  resolver names `search_for`, code looks it up (`widen`), and the resolver chooses again over what exists. Checked on
  16 cases (`python -m adk.check_instrument`): ETH alone is the Grayscale ETF; with the note "the cryptocurrency",
  ETH-USD; with "Ethan Allen the furniture company", ETD with Ethan Allen's SEC filings; GOLD "the metal", GC=F;
  SP500, ^GSPC; TOYOTA, TM; also ^GSPC, GC=F, EURUSD=X, 7203.T, BRK-B, JPM, SPY. Why: ETH once mixed Yahoo's ETF price
  with Ethan Allen's SEC share count, and every sentence still matched its source.
- Subject checks: every evidence item names its subject. At handoff, market and filing items about another entity
  are set aside; the verifier is told the instrument and lists cited evidence about another entity
  (`off_subject_evidence`), which is removed and the draft revised. Both are PROV-VOC checks (`lab_identity`). The
  filings desk runs only for an SEC registrant.
- Checks added 30/11 (PROV-Verify): the figure check accepts a page or finding number only in a passage that shares
  the metric words of the sentence, and its period words when it names one; a value halfway between two roundings
  proves either; a computed item also proves a figure with the raw values of its declared inputs. Observed-source
  rule: a figure of a finding whose page was fetched that matches only the finding's statement fails (method
  `observed source`) and the draft returns to the writer. Hand-off check: each item of a desk answer is compared with
  the outputs the desk's tool calls returned under its key, read from the desk's recorded events
  (`workflow.desk_outputs`); an item that differs is set aside (contract check `handoff`). Tests: figure 16 of 16,
  contracts 11 of 11.
- Full pages (30/11): `shared/pages.full_text` fetches the full text of each page that WebFetch read (public hosts
  only, SEC pages with `SEC_USER_AGENT`, 8 MB and 400,000 characters at most); `search_tools` appends it to the page
  text the figure check reads and stores it under the run's `adk/pages/` with an `index.jsonl` of url, sha256, and
  length. The figure check reads six passages on each side of a number (`FIGURE_NEAR`), since a table keeps a number
  lines away from its label. A verdict counts as a flag when it is unsupported or contradicted, the rule by which
  `verify` returns a draft.
- A redo goes back to the instrument resolver with the person's note: a different instrument means fresh evidence,
  the same one means only a rewrite.
- The writer has no tools. An agent with tools and an output schema (the verifier) answers in the `answer` field of
  the reply schema (`common/chatproto.schema(tools, answer)`), which ADK then validates against its output schema.
- Approval: approve publishes; reject ends with nothing published; redo sends the draft back to the writer with the
  person's note (recorded as the PROV-VOC check outcome `edit`), at most 3 times, and the verifier's draft cap restarts.

Facts are written as session-state changes (`lab_routing`, `lab_evidence`, `lab_handoff`, `lab_claims`,
`lab_claim_checks`, `lab_check`, `lab_approval`, `lab_effect`) on the event of the node that produced them. ADK names
that event on the node's `invoke_node` span (`gcp.vertex.agent.associated_event_ids`), so each fact lands in its exact
step. Durable sessions: `DatabaseSessionService` (SQLite in the state volume); approval resumes the session.

Verified ADK 2.12 behaviour: routing maps and list routes, fan-out and `JoinNode` (a join waits for every
predecessor, so a chosen subset runs as dynamic nodes), `RetryConfig`, loops, `RequestInput` pause and resume,
`invoke_workflow` / `invoke_node` spans with telemetry schema 2. Dynamic nodes need `rerun_on_resume=True`. ADK caps
opentelemetry-api at 1.42.1 while the LangChain GenAI instrumentor needs 1.43 or later, so LangGraph runs in its own
service. ADK leaves `gen_ai.tool.call.id` off the span of parallel tool calls; the converter recovers it from the
native event with the same tool and arguments.

## The report (`shared/report.py`)

Sections: Bottom line, Results, Profitability, Cash flow and balance sheet, Solvency, Market and valuation, News,
risks, and events, What to watch; 16 to 24 sentences, each citing evidence ids and typed by its distance from the
evidence: fact (stated), derived (one operation on cited numbers, recomputed by the figure check from the inputs the
writer names), assessment, outlook (hedged, beyond the evidence). The verifier also rates each sentence's
grounding (stated, computed, inferred, speculative); the report shows writer type against verifier grounding.
Numbers come only from code (`shared/data.py`): SEC XBRL company facts (calendar frames, year-ago values, margins,
trailing twelve months from four consecutive quarters, the fiscal fourth quarter derived as 10-K annual minus three
10-Qs, free cash flow, shares), the SEC filing index, Altman Z'' with its inputs, and yfinance prices with market cap
and P/E. Stale XBRL series (older than 550 days) are dropped. Every item carries its exact origin. No en or em dashes.

## Verification (`verify` node, `shared/report.figure_check`, `provdist/service.py`)

Two checks per draft, both recorded in PROV-VOC terms that already exist (`pai:Check`, `pai:checked`, `pai:outcome`,
`pai:reason`, `prov:used`); no term was added.

1. **Figures, in code.** The writer lists every number of a sentence as a figure: its text as written, and the one
   evidence id it is copied from, or the ids of the inputs it was computed from. Code checks each figure against that
   source only, at the precision the sentence writes it (`$109B` passes for 109.417B, `$110B` fails): the raw value
   the API returned (`value match`), then for a research finding the text WebFetch returned for its page (`page
   match`), then the item's statement (`statement match`); a computed figure must come from one operation on its
   declared inputs (`recomputation`). A range is checked end by end. A number of the sentence with no figure, a figure
   bound to an item the claim does not cite, or a figure whose number is not in its source fails, and the draft goes
   back to the writer with the reason. Dates, years, quarters, form names, and "52-week" are not figures. Each figure is
   one `pai:Check` by `application` with `prov:used` the evidence it was compared against.
2. **The verifier, reading the run's provenance graph.** The verifier LlmAgent has two tools over silver as it
   stands mid-run: `graph_node` (nodes, up to 12 per call: types, label, value, edges, each derivation with its
   `knownBy`) and `graph_ancestors` (gold's closure, labelled). `verify` first waits (up to 30 s) until silver holds
   the draft's claims. The verifier is told code's figure results, must read the cited evidence of every claim that
   cites a research finding or failed a figure, settles facts only on what a tool, API, or fetched page returned
   (never on a `declared` derivation alone), and names the nodes it relied on. Those become `prov:used` of its
   `pai:Check`, kept only if a graph read in that verification returned them. At most 60 node reads per verification
   (`LAB_MAX_GRAPH_READS`). Service API: `GET /runs/{id}/node?iri=run:entity/claim-d1-C3` and
   `/runs/{id}/node/ancestors`; ids are compact (`run:` the workflow's nodes, `desk:` the desk's). Reads use the open
   conformer's indexed graphs under the consumer's lock, without copying: a copy per read held up the consumer and
   made silver fall behind the draft (MSFT, 21/10).

A WebFetch page node's value is the text WebFetch returned (the Claude CLI's reading of the page, at most 4,000
characters), so the figure check and the verifier read the same page text the record holds. Runs before 21/10 hold
the URL there.

Measured on 21/10 (MSFT twice, AAPL, NVDA; all published): the writer bound 52 to 59 figures per draft, about two
thirds matched on the API's raw value, 6 to 8 per run on the fetched page. The verifier read 7 to 29 nodes per draft
and rested its checks on them (46 checks on 93 nodes in one run). Silver equals the batch record on all four, SHACL
conforms. The check caught a figure the sentence did not contain, a sentence that rounded 66.2% to 66% while binding
66.2%, and a difference of rounded displays ($32.37B minus $22.44B written as $9.93B; the values give $9.92B); the
false failures of the first runs (ranges, "Oct 28", trillions, "declined", H200, 8-K item numbers, a two-value
input) are cases now: `python -m shared.check_figures` (16 cases on a recorded run's evidence).

Open: a batch's gold step sometimes takes 60 to 85 s for a few rows (seen before any verification ran, so not caused
by it), and the consumer is one thread, so the records of a new draft can reach silver after `verify`'s 30 s wait.
The verifier then reads the earlier nodes and the evidence, which are there, but not the new draft's claims.

## Model backends (`common/providers.py`)

`claude-cli` (default, bridge), `openrouter` (key in `/opt/lab-lab/lab.env`; OpenAI models refused), `gemini`
(`GOOGLE_API_KEY`). Adapters: `adk/models.py` (ADK `BaseLlm`), `desk/models.py` (LangChain `BaseChatModel`); the CLI
speaks no function calling, so `common/chatproto.py` constrains each reply with a JSON schema whose `tool_calls` can only
name the agent's tools.

## The bridge (`bridge/`)

Profiles decide tools (`none`; `search` = WebSearch + WebFetch only; anything else denied, returned as an authorization
decision); no settings, hooks, MCP, or CLAUDE.md; systemd hides `/root` behind a read-only tmpfs and binds back only
the CLI's files; token; loopback and compose gateway only; caps per minute and day, 3 concurrent calls; an audit line
per call without prompt or answer. Checks: `python3 lab/bridge/check_bridge.py all`.

## Provenance: event based, in layers (`common/stream.py`, `provdist/`, `provvoc/`)

The PROV-DIST implementation, one body of code from capture to query:

1. **Capture** (`common/stream.py`, `common/runlog.py`): every native event and every OpenTelemetry span of ADK,
   LangGraph, A2A, and the bridge is appended to the Redis stream `provvoc:lab:events` the moment it is written. A
   producer never waits and never raises; with the broker down a record goes to the run's `spool.jsonl`, drained later.
   The per-run JSONL files are still written beside the stream.
2. **Bronze** (`provdist/lake.py`): the consumer (`provdist/service.py`, a Redis consumer group) lands each batch raw in
   a Delta Lake table partitioned by source, one commit per batch, the stream id kept so a replay is deduplicated.
3. **Silver** (`provdist/conformer.py`, `engine.py`, `rules_adk.py`, `rules_lab.py`, `rules_langgraph.py`,
   `rules_join.py`): each record is conformed into PROV-VOC facts as it arrives, by keyed rules over the run's records
   (one per span, per native event, per workflow fact). A rule states what it can now and waits for what it needs
   (a span arrives when it ends, after its children); when a later record changes a rule's facts the difference is
   written as retract and assert, so silver (Delta Lake, partitioned by run bucket and hour) is a changelog. A watermark
   (latest event time minus 2 s) states completeness; records older than it still land, in a later commit. The rules
   reuse the PROV-VOC helpers through an overlay graph, so silver after the seal equals the batch record exactly
   (`provdist/check_equivalence.py`: 14 of 14 runs on 18/10, every part, every fact, including a live run whose
   provenance service was restarted mid-run).
4. **Gold** (`provdist/gold.py`): the dependency edges among the facts (prov:used, wasGeneratedBy, wasDerivedFrom,
   wasInformedBy, and rdfs:seeAlso to the document a source names, shared across runs) in one PostgreSQL database per
   site (a run's site from a consistent-hash ring; 2 sites), each kept three ways as facts arrive in any order:
   adjacency (recursive query), closure (one probe), and a 2-hop label index (pruned landmark labelling, updated by a
   resumed pruned search from each new edge); Neo4j holds the same edges. `provdist/check_gold.py` asks sampled audits of
   every form and of silver and fails on any disagreement: 168 audits on 14 runs, none; median per audit closure
   0.24 ms, index 0.44 ms, adjacency 0.53 ms, Neo4j 2.5 ms, silver scan 213 ms. An impact query on a shared 10-Q
   reaches both sites and returns the dependents of the 4 runs that read it (`provdist/check_impact.py`).
5. **Record** (`provdist/record.py`): when the orchestrator seals a run (a control record on the stream, through
   `POST /runs/{id}/seal`, also after a failure), its silver facts are checked against the SHACL shapes, closed under
   OWL 2 RL, asked the 18 competency questions, and written as `merged.ttl`, `lineage.json`, and the answers; the
   spans-only record (what OpenTelemetry alone answers) is converted from the spans in bronze. If the provenance
   service is down, the ADK server builds the same record with the batch converters (`shared/provenance.record_run`).
   Silver rows are read back with the Turtle parser (`record.facts_graph`): rdflib's `from_n3` read an escaped quote
   inside a literal as a backslash and a quote (05/11), which `check_equivalence` now catches by comparing the stored
   form.
6. **Seal and chain** (`shared/sealing.py`): each part record is finished as the dissertation's PROV-VOC does
   (`provvoc/deployment.finish`: EU AI Act and DPV roles from `provvoc/data/deployment.json`, a digest per agent
   configuration and per recorded value, the record digest over canonical N-Triples), then states the digest of the
   part record sealed before it (`previousDigest`) and is sealed again. The chain is `runs/chain.jsonl`, append-only,
   one line per part record; the merged record carries the earlier record's run, source, and digest, so CQ17 answers
   in one run. `GET /runs/{id}/chain` recomputes the digests from `record.ttl` and checks both links.
   `python -m shared.reseal` sealed the 40 runs recorded before 05/11, oldest first (records 1 to 56). Record 57
   (`lab-20261105T192157-413b18`, ADK side, a verification run) does not verify: it was sealed from silver read with
   `from_n3` and its `record.ttl` was rebuilt after the fix, which is the change the chain is there to show.

Gold is derived data: `POST /gold/rebuild` (`python -m provdist.rebuild_gold`) clears every site and Neo4j and writes
every run's edges again from silver, `POST /gold/resync?run=` repairs one run, and a retracted edge redoes only its part of the site
(`Site.rebuild_part`: the vertices linked to it through vertices with edges of their own, stopping at shared sources;
a full rebuild of 13k edges held the consumer for 6 minutes on 05/11; tested against a traversal on random runs), `GET /gold/integrity` counts edges
naming missing vertices and edges missing from the closure (`check_gold` fails on either). Each site has one writer
connection, used only by the consumer under its lock, and per-thread autocommit readers for the API: on 18/10 a read
that ended with a rollback on the shared connection discarded the writer's uncommitted vertices, leaving edges that
named no vertex, and a failed write left the connection aborted for every later batch; a failed gold write now rolls
back, reloads the site, retries once, and otherwise schedules a resync from silver, while bronze and silver keep the
batch. Restarting the consumer rebuilds every open run from bronze and writes only what silver lacks. Measured live
(`provdist/check_live.py`, AAPL, 18/10): 84 records in bronze and 239 facts in silver 16 s into the run, 3,109 facts
at 64 s, the service restarted there (rebuilt from 213 bronze records, 0 rows rewritten), 10,452 facts at the seal;
the record from silver took 161 s (the OWL 2 RL closure) and answered 10 of 12 questions; with `desk_retry`, 12 of 12.
Sealed runs keep their record summary in `runs/<run>/provdist-record.json`. A failed run is sealed too, so the run
that failed at the writer (`lab-20261018T021620-b9162c`) has a record (7 of 12) that the batch path never built. The service API (via
the ADK server and `/api/lab/runs/{id}/...`): `layers`, `changes` (latest silver facts), `audit?u&v` (every gold form,
timed), `ancestors?iri`, `/impact?iri` (every site holding the document). PROV-VOC is the dissertation's code
(host `<path>`, branch `lab-merge`, which also holds the Lab's converter work):
`ontology/prov-voc.ttl` and `prov-voc-shapes.ttl` (84 terms, explanations and digests included), PROV-VOC-Collab in
`ontology/extensions/`, the converters (ADK with the Workflow plan in P-Plan, LangGraph, A2A, OTel GenAI),
`attribution.py`, `deployment.py`, and `queries/questions.rq` (18 questions). Only `config.py` and `data/` are the
Lab's own; copy the rest from that branch when it changes. Lab pieces: `converters/lab_adk.py` (workflow facts),
`converters/lab.py` (desk evidence and memory), `collab.py` (authorization, account, requester). The ADK plugin
emits the Workflow's graph (`plugin.graph`), so each run records its plan and which planned step each node ran
(batch converter and `rules_adk.plan` alike). Evidence holders are chosen
in a fixed order (tool results before model messages, then by IRI), so the same records always give the same record.

Competency questions: 18 (CQ13 persons who verified, CQ14 other AI systems, CQ15 attribution, CQ16 counterfactual,
CQ17 chain, CQ18 why-not). Published runs answer 14 to 15; CQ2 (failures) and CQ8 (retries) when a step fails and is
retried, CQ15 and CQ16 once a sentence is explained. For tests, `POST /runs` with `fault: "desk_retry"` (API only; the web proxy never forwards it) makes the
filings node fail once after its agent ran (`InjectedFault`, named in the record) and LangGraph's RetryPolicy retry
it: run `lab-20261018T071247-979ec2` answers all 12.

## Why (`shared/why.py`)

Per sentence: the audit queries over the closed record (including a why-not question: drafts and evidence a check left
out), Shapley values of the cited sources by replaying the verifier on subsets (`provvoc/attribution.py`: exact up to 8
sources, permutation sampling above, `LAB_SHAPLEY_PERMUTATIONS`, default 16; value function = the verifier's
probability that the sentence is supported; baseline = no evidence), and counterfactual replays with each chosen source
withheld (Fisher exact test per source, Benjamini-Hochberg over the sources of one job). Recorded in `why.ttl` as
Explanation, Attribution, Counterfactual (`replayOf` the verifier's call that judged the sentence), and CausalEstimate,
a record beside the sealed one, so explaining later leaves the chain intact. Evidence comes from the report's own
sources (every analyst), so runs that reached no plugin measure too.

## UI

`components/terminal/LabTab.tsx` (form, collapsible report list, approval with redo, and each report's compact header with
its state, the next action, and two separate checks, the report's sentences and the record, over three tabs: Report, Run,
and Provenance; the first tab follows the run, then only the reader changes it; tabs follow the ARIA tabs pattern with
arrow keys), `components/lab/RunTab.tsx` (six steps, what the run is doing now, agents and frameworks on demand,
problems with the results they affected, plan, event log closed), palette (a reviewer's review, 16/11/2026): blue for
selection and the main action, green done, amber attention, red failure, work in progress neutral with a spinner, every
state with a word and an icon, text contrast measured at 4.5:1 or more; axe-core 4.10 (WCAG 2.2 AA tags) finds no
violation in any tab or state, desktop or phone,
`components/lab/Observability.tsx` (the Provenance tab: when provenance is captured, report check against record check,
then the layers, each with its state and what it does not show, a vertical pipeline from the PROV-VOC
integration layer through bronze, silver, gold, infer, check, and seal; what inference adds; the map; the questions,
with the gold audit of a sentence against a source and any SPARQL SELECT or ASK over the record (`POST
/runs/{id}/sparql`, `shared/sparql.py`: child process killed after 20 s, no SERVICE, 200 rows); integrity; the steps, problems, and plan
are exported to the Run tab; from `GET /runs/{id}/observe`, which
`shared/observe.py` computes and caches in `runs/<run>/observe.json`), `components/lab/LabFlow.tsx`
(the agentic flow drawn live, each step streaming down into a PROV-VOC integration layer bar, a drawing aid from the node path ADK writes on every event, `shared/timeline.flow`), `components/lab/ReportView.tsx`
(what was checked behind the badge, with the result per sentence and per number and the limits; method and scope;
sentences that need attention; sections, typed sentences with word marks, numbered citations; per sentence its numbers
and cited evidence with missing fields marked; sources with exact lineage; a fund's cash flow section is headed Fund assets
and flows), `ClaimWhy.tsx`,
`ProvMap.tsx` (process band on a timeline, data band from sources to the report), `Layers.tsx` (stream, bronze,
silver, gold, and record filling live, the latest silver facts, and a gold audit timed per form),
`app/api/lab/[...path]/route.ts` (Pro gate, owner-only runs). `app/lab-preview/` renders the Lab with no terminal
around it only when the container has `LAB_PREVIEW=1` (404 otherwise), for screenshots against recorded responses.
Deploy from this worktree: `docker build -t labterminal:latest --build-arg NEXT_PUBLIC_SUPABASE_URL=... --build-arg
NEXT_PUBLIC_SUPABASE_ANON_KEY=...` (values in the main checkout's `.env`), then in the main checkout
`docker compose up -d --no-build labterminal`. `labterminal:prev` is the web image before 05/11 (the Lab images before 05/11 were removed for disk).

## Operations

Sharing a run with another user: copy its run directory under a new id matching `lab-YYYYMMDDTHHMMSS-<6 hex>`, set
`requester` to the user and `copy_of` to the original. The copy reads the original's layers, chain, and IRIs, and the
study (`shared/study.py`) skips it.

```bash
bash lab/bridge/install.sh            # bridge (host)
bash lab/setup-env.sh                 # /opt/lab-lab/lab.env with the bridge token
bash lab/provdist/setup-env.sh        # /opt/lab-lab/provdist.env: gold PostgreSQL and Neo4j credentials
cd lab && docker compose -f docker-compose.lab.yml up -d --build
python3 lab/check_e2e.py AAPL "" approve             # full run through the API (redo, desk_retry also)
python3 lab/check_why.py <run_id> C1 C2 C3            # audit, Shapley, counterfactual
docker exec labterminal-lab python -m provdist.check_equivalence     # silver after the seal = batch record
docker exec labterminal-lab-prov python -m provdist.check_gold       # gold forms agree with silver
docker exec labterminal-lab python -m provdist.backfill              # old runs through the stream
docker exec labterminal-lab-prov python -m provdist.check_impact     # a shared document, every site
python3 lab/provdist/check_live.py AAPL --restart                         # live run, layers filling, restart
docker exec labterminal-lab python -m adk.rerecord <run_id>          # batch record from the files
docker exec labterminal-lab python -m shared.reseal                   # seal runs not yet in the chain
curl -s 127.0.0.1:4026/runs/<run_id>/chain                                # digests and links of a run
provvoc_RUNS=<copy> python -m shared.study out.json                         # dissertation case study (on a copy)
# then, in the thesis code: python -m provvoc.labgen out.json base.json why.json; runs started by the check scripts
# (requester lab-check or check@lab) are real runs and count as verification runs (19 of 37 on 08/11/2026)
```

## Adding a framework

Order and reasons in `docs/framework-selection-2026-10-17.md` (Strands, OpenAI Agents SDK, Microsoft Agent
Framework, CrewAI, Claude Agent SDK, Pydantic AI, AG2). A plugin is one service that answers A2A for its run (context
id = run id), logs a `task_start` with the A2A message id and trace, writes its spans and native events through
`common/runlog` (so they reach the stream), and has one PROV-VOC converter and its silver rules; the workflow calls it
from the `analysts` node with `common/a2a_client.send`, and the join links it to the ADK record.

Known gap (08/11/2026): run `lab-20261106T001039-528391` was streamed while the A2A rule crashed on the desk's
JSON-RPC error answer, so its live silver lacks the 15 facts of that failed handoff (batch record and Observability
are complete). Fixed in `provvoc/converters/a2a.py` (thesis 1f58320); `check_equivalence` now passes for it on replay.
A `POST /replay/<run>` would rewrite it but also appends the run's records to bronze again, so it was left as is.
