import json
import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from figures import load, runs
from upstream import in_sentence, listed, misstated_summary, mixed_inputs, wrong_entity
from vendor import report_figure as fig
from params import PAGE_CHARS, WRONG_FACTOR

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / os.environ.get("JUDGE_DIR", "judge")
RUNS = ["lab-20261021T020936-876876", "lab-20261021T022037-b48154", "lab-20261104T171909-ac1430",
        "lab-20261105T232348-e7061f", "lab-20261108T055303-468b3e", "lab-20261113T193652-2c3c6b"]
PROVENANCE = (" Each cited evidence item also lists its recorded origin (origin:): what the tool, API, or fetched page returned, "
              "as the system captured it, with the subject the source names and the inputs of a computed item. The "
              "statement of an evidence item was written by an agent; settle a fact only on the recorded origin, and "
              "judge a claim unsupported or contradicted when the recorded origin does not support it, even if the "
              "statement does.")
SCHEMA = {"type": "object", "properties": {"verdicts": {"type": "array", "items": {"type": "object", "properties": {
    "claim_id": {"type": "string"}, "verdict": {"type": "string",
                                                "enum": ["supported", "partially_supported", "unsupported", "contradicted"]},
    "reason": {"type": "string"}}, "required": ["claim_id", "verdict", "reason"]}}}, "required": ["verdicts"]}


def origin(e, evidence, pages, used=None):
    if e.get("kind") in ("web", "news"):
        if not pages.get(e.get("url")):
            return "no page fetched"
        if used is not None:
            used.setdefault(e["url"], f"P{len(used) + 1}")
            return f"page {used[e['url']]} (Recorded pages)"
        return f"page text: {pages[e['url']][:PAGE_CHARS]}"
    out = f"{e.get('value')} {e.get('unit') or ''}, {e.get('period')}, subject {e.get('subject')}"
    keys = listed(e.get("derived_from"))
    if keys:
        by_key = {x.get("key"): x for x in evidence.values() if x.get("key")}
        out += "; inputs " + "; ".join(f"{by_key[k].get('value')} {by_key[k].get('period')}" for k in keys if k in by_key)
    return out


def case_text(cid, claim, evidence, pages, with_origin, used=None):
    lines = [f"{cid} ({claim.get('type')}): {claim['text']}", "Cited evidence:"]
    for i in claim.get("evidence") or []:
        e = evidence.get(i)
        if not e:
            continue
        lines.append(f"  {i}: {e.get('statement')} (source: {e.get('source')}, {e.get('as_of')}, {e.get('url')})")
        if with_origin:
            lines.append(f"    origin: {origin(e, evidence, pages, used)}")
    return "\n".join(lines)


def build():
    sys.path.insert(0, str(ROOT / "code"))
    from vendor.report_figure import VERIFIER_SYSTEM
    OUT.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(int(os.environ.get("JUDGE_SEED", "20261124")))
    meta_all = dict(runs())
    run_list = RUNS if os.environ.get("JUDGE_DIR", "judge") == "judge" else sorted(
        r for r in meta_all if meta_all[r].get("status") == "published" and r not in RUNS)
    loaded = {r: load(r) for r in meta_all if meta_all[r].get("status") == "published"}
    donors = defaultdict(list)
    for claims, evidence, pages, _ in loaded.values():
        for e in evidence.values():
            if e.get("kind") == "filing" and e.get("metric") and e.get("display"):
                donors[(e["metric"], e.get("period"), e.get("unit"))].append(e)
    key, saved = {}, {}
    for run in run_list:
        claims, evidence, pages, _ = loaded[run]
        subject = (meta_all[run].get("report") or {}).get("subject") or {}
        names = [n for n in (subject.get("name"), subject.get("sec_name")) if n]
        cases = []
        for c in claims[max(claims)]:
            if not c.get("figures"):
                continue
            cases.append(("control", c, evidence))
            for kind, made in (("sentence_wrong", in_sentence(c, evidence, WRONG_FACTOR)),
                               ("entity", wrong_entity(c, evidence, donors, names, rnd)),
                               ("inputs", mixed_inputs(c, evidence)),
                               ("summary", misstated_summary(c, evidence, pages))):
                if made:
                    cases.append((kind, *made))
        rnd.shuffle(cases)
        about = (f"The report is about {subject.get('name')} ({subject.get('asset_class')}, symbol "
                 f"{subject.get('symbol')}). A claim whose cited evidence is about another entity is contradicted.\n\n")
        for arm in ("text", "provenance"):
            used = {} if arm == "provenance" else None
            parts = [case_text(f"X{n}", claim, ev, pages, arm == "provenance", used) for n, (kind, claim, ev) in
                     enumerate(cases, start=1)]
            if used:
                parts.append("Recorded pages:\n" + "\n\n".join(f"{pid} ({url}): {pages[url][:PAGE_CHARS]}"
                                                               for url, pid in used.items()))
            body = {"prompt": about + "\n\n".join(parts), "model": "opus", "profile": "none",
                    "system": VERIFIER_SYSTEM + (PROVENANCE if arm == "provenance" else ""),
                    "json_schema": SCHEMA, "requester": "check@lab", "run_id": run, "purpose": f"judge:{arm}"}
            (OUT / f"{run}.{arm}.json").write_text(json.dumps(body))
        key[run] = [{"id": f"X{n}", "kind": kind, "claim": claim["id"]} for n, (kind, claim, ev) in
                    enumerate(cases, start=1)]
        saved[run] = [{"id": f"X{n}", "kind": kind, "claim": claim,
                       "changed": {i: ev[i] for i in claim.get("evidence") or [] if i in ev and ev[i] is not evidence.get(i)}}
                      for n, (kind, claim, ev) in enumerate(cases, start=1)]
    (OUT / "key.json").write_text(json.dumps(key, indent=1))
    (OUT / "cases.json").write_text(json.dumps(saved, default=str))
    print({r: Counter(k["kind"] for k in v) for r, v in key.items()})


FLAGGED = ("unsupported", "contradicted")


def score(suffix=""):
    key = json.loads((OUT / "key.json").read_text())
    tally, per_case, usage = defaultdict(Counter), defaultdict(dict), defaultdict(Counter)
    for run, cases in key.items():
        for arm in ("text", "provenance"):
            reply = json.loads((OUT / f"{run}.{arm}{suffix}.reply.json").read_text())
            data = reply.get("structured") or reply.get("text") or {}
            if isinstance(data, str):
                data = json.loads(data[data.index("{"): data.rindex("}") + 1])
            u = reply.get("usage") or {}
            usage[arm]["input_tokens"] += (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
            usage[arm]["output_tokens"] += u.get("output_tokens") or 0
            usage[arm]["cost_milli_usd"] += round(1000 * (reply.get("cost_usd") or 0))
            usage[arm]["ms"] += reply.get("duration_ms") or 0
            got = {v["claim_id"]: v["verdict"] for v in data.get("verdicts", [])}
            for k in cases:
                t = tally[(arm, k["kind"])]
                t["n"] += 1
                t["missing"] += k["id"] not in got
                flag = got.get(k["id"]) in FLAGGED
                t["flag"] += flag
                per_case[f"{run}|{k['id']}"][arm] = flag
                per_case[f"{run}|{k['id']}"]["kind"] = k["kind"]
    out = {f"{a}|{k}": dict(v) for (a, k), v in sorted(tally.items())}
    out["usage"] = {a: dict(v) for a, v in usage.items()}
    out["cases"] = per_case
    (ROOT / "data" / f"{OUT.name}{suffix}.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "cases"}, indent=1))


if __name__ == "__main__":
    if sys.argv[1] == "score":
        score(sys.argv[2] if len(sys.argv) > 2 else "")
    else:
        build()
