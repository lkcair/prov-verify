"""Does the run's provenance help the verifier catch errors? A replay on recorded runs, with planted errors.

    python -m adk.verify_replay <run> [<run> ...] > out.json     (in the labterminal-lab container)

For each run, sentences of the published report are copied and altered in one controlled way each, and others are
kept as they were (controls). Each altered copy gets a new id, so the run's graph holds no node for it and cannot
reveal the original text. Error types, after a reviewer's review (10.4, 12.1):
  period      a date or year of the sentence moved (dates are not figures, so code does not check them)
  cause       an unsupported cause appended ("driven by ...")
  citation    the sentence cites another source of the same report, one that does not state it
  measure     the kind of measure swapped (price change and total return, one year and year to date)
  number      one figure changed by 7% (code's figure check sees it in both arms; reported apart)
The same verifier model judges the same sentences twice, with the same cited evidence and code's figure results:
  text        the cited evidence as text (VERIFIER_SYSTEM), one call
  provenance  the same, plus graph_node and graph_ancestors over the run's PROV-VOC graph (VERIFIER_SYSTEM +
              VERIFIER_GRAPH), within the production budget of graph reads
A planted error counts as caught when its verdict is not supported; a control counts as a false alarm when its verdict
is not supported. Partly supported is counted on both sides and reported apart. The number of runs is small: the result
shows a direction for these error types, not an effect size.
"""

import asyncio
import json
import random
import re
import sys
import time

from google.adk.agents import LlmAgent
from google.adk.runners import InMemoryRunner
from google.genai import types

from adk import models, plugin, workflow
from shared import why
from shared.report import VERIFIER_GRAPH, VERIFIER_SYSTEM, figure_check, verify_text

PROVIDER = "claude-cli"
CAUSES = [", driven by strong demand in China", ", because the company cut prices sharply", ", after a large buyback"]
SWAPS = [("price change", "total return"), ("total return", "price change"), ("year to date", "over one year"),
         ("over one year", "year to date"), ("one-year", "year-to-date")]
YEAR = re.compile(r"\b(20\d\d)\b")
NUM = re.compile(r"\$?(\d[\d,]*\.\d+|\d[\d,]{2,})")


def plant(claims, evidence, seed):
    rnd = random.Random(seed)
    pool = [c for c in claims if c.get("verdict") == "supported"]
    rnd.shuffle(pool)
    used, out = set(), []

    def take(pred, n):
        got = [c for c in pool if c["id"] not in used and pred(c)][:n]
        used.update(c["id"] for c in got)
        return got

    for c in take(lambda c: YEAR.search(c["text"]) and not c.get("figures"), 2) or take(lambda c: YEAR.search(c["text"]), 2):
        y = YEAR.search(c["text"]).group(1)
        out.append(("period", c, {**c, "text": c["text"].replace(y, str(int(y) - 2), 1)}))
    for c in take(lambda c: c.get("type") in ("fact", "assessment"), 2):
        out.append(("cause", c, {**c, "text": c["text"].rstrip(".") + rnd.choice(CAUSES) + "."}))
    for c in take(lambda c: not c.get("figures") and c.get("evidence"), 2):
        others = [i for i in evidence if i not in c["evidence"] and evidence[i].get("statement")]
        if others:
            out.append(("citation", c, {**c, "evidence": [rnd.choice(others)]}))
    for c in take(lambda c: any(a in c["text"] for a, _ in SWAPS), 2):
        a, b = next((a, b) for a, b in SWAPS if a in c["text"])
        out.append(("measure", c, {**c, "text": c["text"].replace(a, b, 1)}))
    for c in take(lambda c: c.get("figures") and NUM.search(c["figures"][0]["text"]), 2):
        f0 = c["figures"][0]["text"]
        m = NUM.search(f0)
        v = float(m.group(1).replace(",", ""))
        new = f"{v * 1.07:,.{len(m.group(1).split('.')[1]) if '.' in m.group(1) else 0}f}"
        nf = f0.replace(m.group(1), new)
        out.append(("number", c, {**c, "text": c["text"].replace(f0, nf, 1),
                                  "figures": [{**c["figures"][0], "text": nf}] + c["figures"][1:]}))
    for c in take(lambda c: True, 6):
        out.append(("control", c, dict(c)))
    cases = []
    for n, (kind, orig, alt) in enumerate(out, start=1):
        cases.append({"kind": kind, "of": orig["id"], "claim": {**alt, "id": f"X{n}"}, "original": orig["text"]})
    return cases


async def provenance_verifier(run_id, prompt):
    plugin.CURRENT.set((run_id, "check@lab", "verifier"))
    workflow._reads[run_id] = {"n": 0, "seen": set()}
    agent = LlmAgent(name="verifier", model=models.model(PROVIDER, "verifier", run_of=plugin.CURRENT.get),
                     output_schema=workflow.Verdicts, tools=[workflow.graph_node, workflow.graph_ancestors],
                     generate_content_config=types.GenerateContentConfig(temperature=0.2, max_output_tokens=8000),
                     instruction=VERIFIER_SYSTEM + VERIFIER_GRAPH)
    runner = InMemoryRunner(agent=agent, app_name="verify_replay")
    session = await runner.session_service.create_session(app_name="verify_replay", user_id="check@lab")
    text = ""
    async for ev in runner.run_async(user_id="check@lab", session_id=session.id,
                                     new_message=types.Content(role="user", parts=[types.Part(text=prompt)])):
        if ev.content and ev.content.parts:
            text = "".join(p.text or "" for p in ev.content.parts) or text
    reads = workflow._reads.pop(run_id, {"n": 0})["n"]
    return json.loads(text[text.index("{"): text.rindex("}") + 1]).get("verdicts", []), reads


def score(cases, verdicts):
    got = {v["claim_id"]: v for v in verdicts}
    rows = []
    for c in cases:
        v = got.get(c["claim"]["id"], {})
        rows.append({"kind": c["kind"], "id": c["claim"]["id"], "of": c["of"], "verdict": v.get("verdict", "missing"),
                     "flagged": v.get("verdict") not in ("supported", None), "reason": v.get("reason")})
    return rows


async def one(run_id):
    first = json.loads((why.runlog.RUNS / run_id / "meta.json").read_text())["report"]["claims"][0]["id"]
    meta, _, evidence = why._inputs(run_id, first)
    report = meta["report"]
    subject = report.get("subject") or {}
    cases = plant(report["claims"], evidence, seed=run_id)
    ev_list = list(evidence.values())
    about = (f"The report is about {subject.get('name')} ({subject.get('asset_class')}, symbol {subject.get('symbol')}). "
             "A claim whose cited evidence is about another entity is contradicted; list those evidence ids in "
             "off_subject_evidence.\n\n")
    parts = []
    for c in cases:
        check = figure_check(c["claim"], ev_list, None)
        c["code"] = check["outcome"]
        parts.append(verify_text(c["claim"], evidence, check, report.get("drafts") or 1))
    prompt = about + "\n\n".join(parts)
    t0 = time.perf_counter()
    text_out = await why.judge(PROVIDER, "verifier", VERIFIER_SYSTEM, prompt, why.VERDICTS, requester="check@lab",
                               run_id=run_id, purpose="replay:text")
    t1 = time.perf_counter()
    prov_out, reads = await provenance_verifier(run_id, prompt)
    t2 = time.perf_counter()
    return {"run": run_id, "ticker": report.get("ticker"), "cases": cases,
            "text": {"rows": score(cases, text_out.get("verdicts") or []), "seconds": round(t1 - t0, 1)},
            "provenance": {"rows": score(cases, prov_out), "seconds": round(t2 - t1, 1), "graph_reads": reads}}


def summary(results):
    kinds = ["period", "cause", "citation", "measure", "number", "control"]
    out = {}
    for arm in ("text", "provenance"):
        rows = [r for res in results for r in res[arm]["rows"]]
        out[arm] = {k: {"n": sum(r["kind"] == k for r in rows), "flagged": sum(r["kind"] == k and r["flagged"] for r in rows),
                        "partly": sum(r["kind"] == k and r["verdict"] == "partially_supported" for r in rows)}
                    for k in kinds}
        out[arm]["seconds"] = sum(res[arm]["seconds"] for res in results)
    out["provenance"]["graph_reads"] = sum(res["provenance"]["graph_reads"] for res in results)
    out["code_caught_numbers"] = sum(c["kind"] == "number" and c["code"] == "fail" for res in results for c in res["cases"])
    return out


async def main(runs):
    results = []
    for r in runs:
        results.append(await one(r))
    print(json.dumps({"summary": summary(results), "runs": results}, indent=1, default=str))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
