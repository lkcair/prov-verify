# PROV-Verify

Code and data for *PROV-Verify: Preventing Hallucinations and Mistakes of Multi-Agent AI Systems with Data Provenance*.

| Folder | What it holds |
|---|---|
| `data/runs` | records of the deployed report system's runs (PROV records, events, and spans) |
| `data/third` | runs of TradingAgents and the ADK financial advisor, and the TRAIL traces (MIT, from patronus-ai/trail-benchmark) |
| `data/third-trail-runs`, `data/third-trail-prov` | the PROV record of every TRAIL trace, written by the converters of the Report Lab, and the records, checks, and verdicts of its labeled steps |
| `data` | injected errors, verdicts, and every result |
| `code` | scripts that build the injected errors and compute every result |
| `ontology` | PROV-O, the vocabulary with its extension, and its shapes |
| `paper` | the macros of every number in the paper and the generated figures |
| `lab` | the Report Lab: ADK workflow, LangGraph filings desk, checks, recorder, PROV converters, and provenance service |
| `apps` | scripts that ran TradingAgents v0.7.1 and the ADK financial advisor |
| `apps/labkit` | the recorder, chat adapters, and the `provvoc` converters used on those two systems |
| `references` | cited papers under an open license |

Run with Python 3.11:

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt --extra-index-url https://download.pytorch.org/whl/cpu
sh code/check_repro.sh      # rebuilds the injected errors from the runs; prints "differ 0" for each set
sh code/run_all.sh          # every result of the deployed system, then paper/gen-numbers.tex
sh code/run_all.sh third    # the systems built by others
```

The detectors (NLI, HHEM, and MiniCheck) download their models from Hugging Face and take hours on a CPU.
LLM verdicts are stored next to each prompt as `*.reply.json`; `code/judge_worker.sh` requests missing ones from an LLM endpoint.

## Recorder and converters (`apps/labkit`)

`apps/requirements-tradingagents.txt` (Python 3.13) and `apps/requirements-adk.txt` (Python 3.12) list the packages
of the two environments that ran the systems. The first one also converts the runs to PROV records:

```bash
cd apps/labkit
provvoc_RUNS=../../data/third/runs python convert_run.py ta-20261208T023234-msft langgraph
provvoc_RUNS=../../data/third/runs python convert_run.py adk-20261208T023244-msft adk
```

A conversion rewrites `record.ttl` and `spans.ttl` of the run; the result is the same graph as the stored one.

## Report Lab (`lab`)

Each service has its own `requirements.txt` and Dockerfile (`adk`, `desk`, `provdist`). Tests on the recorded runs:

```bash
cd lab
provvoc_RUNS=../data/runs python -m shared.check_figures     # 16 of 16 cases
provvoc_RUNS=../data/runs python -m shared.check_contracts   # 11 of 11 cases
```

To run the whole Lab, create the network and Redis that it joins, write its env files, and start it:

```bash
docker network create report-lab
docker run -d --name labterminal-redis --network report-lab redis:7
bash lab/setup-env.sh        # writes lab.env; add provdist.env with the Postgres and Neo4j passwords
cd lab && docker compose -f docker-compose.lab.yml up -d --build
```

The agents call models through `lab/bridge` (the Claude CLI of the host) or OpenRouter (`OPENROUTER_API_KEY`).
