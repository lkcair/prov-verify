# PROV-Verify

Code and data for *PROV-Verify: Preventing Hallucinations and Mistakes of Multi-Agent AI Systems with Data Provenance*.

| Folder | What it holds |
|---|---|
| `data/runs` | records of the deployed report system's runs (PROV records, events, and spans) |
| `data/third` | runs of TradingAgents and the ADK financial advisor, and the TRAIL traces (MIT, from patronus-ai/trail-benchmark) |
| `data` | injected errors, verdicts, and every result |
| `code` | scripts that build the injected errors and compute every result |
| `ontology` | PROV-O, the vocabulary with its extension, and its shapes |
| `paper` | the macros of every number in the paper and the generated figures |
| `apps` | scripts that ran TradingAgents v0.7.1 and the ADK financial advisor |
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
