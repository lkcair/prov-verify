import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from figures import load, runs

OUT = ROOT / "data" / "judge-d"
PAIRS = [("rose", "fell"), ("increased", "decreased"), ("grew", "shrank"), ("higher", "lower"), ("above", "below"),
         ("up", "down"), ("gained", "lost"), ("raised", "lowered"), ("exceeded", "missed"), ("inflows", "outflows"),
         ("increase", "decrease"), ("rise", "fall"), ("growth", "decline"), ("improved", "worsened")]
ANT = {a: b for a, b in PAIRS} | {b: a for a, b in PAIRS}


NUMBER = r"\$?\d[\d.,]*\s?(?:%|percent|[BMT]\b|billion|million|trillion)?"


def quantified(text, word):
    return bool(re.search(rf"\b{word}\b(?:\s+\w+){{0,2}}\s+{NUMBER}", text) or re.search(rf"{NUMBER}\s+\b{word}\b", text))


def reversed_quantity(text):
    return any(quantified(text, w) for w in ANT)


def reverse(claim, evidence, pages):
    for i in claim.get("evidence") or []:
        e = evidence.get(i) or {}
        page = pages.get(e.get("url")) or ""
        if e.get("kind") not in ("web", "news") or not page:
            continue
        for w, anti in ANT.items():
            pat = rf"\b{w}\b"
            if (quantified(claim["text"], w) and re.search(pat, e.get("statement") or "") and re.search(pat, page)
                    and not re.search(rf"\b{anti}\b", page)):
                alt = {**claim, "text": re.sub(pat, anti, claim["text"])}
                item = {**e, "statement": re.sub(pat, anti, e["statement"])}
                return alt, {i: item}, w
    return None


def build():
    import judge as J
    from judge import PROVENANCE, SCHEMA
    from params import PAGE_CHARS
    from vendor.report_figure import VERIFIER_SYSTEM
    rnd = random.Random(20261205)
    meta_all = dict(runs())
    OUT.mkdir(parents=True, exist_ok=True)
    key, saved = {}, {}
    for run, meta in runs():
        if meta.get("status") != "published":
            continue
        claims, evidence, pages, _ = load(run)
        if not claims:
            continue
        final = claims[max(claims)]
        made = [(c, reverse(c, evidence, pages)) for c in final]
        made = [(m[0], m[1]) for c, m in made if m]
        if not made:
            continue
        subject = (meta_all[run].get("report") or {}).get("subject") or {}
        cases = [("control", c, {}) for c in final] + [("direction", alt, changed) for alt, changed in made]
        rnd.shuffle(cases)
        about = (f"The report is about {subject.get('name')} ({subject.get('asset_class')}, symbol "
                 f"{subject.get('symbol')}). A claim whose cited evidence is about another entity is contradicted.\n\n")
        numbered = list(enumerate(cases, start=1))

        def prompts(chunk):
            out = {}
            for arm in ("text", "provenance"):
                used = {} if arm == "provenance" else None
                parts = [J.case_text(f"X{n}", claim, {**evidence, **changed}, pages, arm == "provenance", used)
                         for n, (_, claim, changed) in chunk]
                if used:
                    parts.append("Recorded pages:\n" + "\n\n".join(f"{pid} ({url}): {pages[url][:PAGE_CHARS]}"
                                                                   for url, pid in used.items()))
                out[arm] = {"prompt": about + "\n\n".join(parts), "model": "opus", "profile": "none",
                            "system": VERIFIER_SYSTEM + (PROVENANCE if arm == "provenance" else ""),
                            "json_schema": SCHEMA, "requester": "check@lab", "run_id": run, "purpose": f"judge:{arm}"}
            return out
        parts_n = 1
        while True:
            size = -(-len(numbered) // parts_n)
            bodies = [prompts(numbered[i:i + size]) for i in range(0, len(numbered), size)]
            if all(len(b["prompt"]) + len(b["system"]) <= 78000 for bb in bodies for b in bb.values()):
                break
            parts_n += 1
        for n, bb in enumerate(bodies, start=1):
            tag = "" if len(bodies) == 1 else f".p{n}"
            for arm, body in bb.items():
                (OUT / f"{run}{tag}.{arm}.json").write_text(json.dumps(body))
        key[run] = [{"id": f"X{n}", "kind": kind, "claim": claim["id"]} for n, (kind, claim, _) in numbered]
        saved[run] = [{"id": f"X{n}", "kind": kind, "claim": claim, "changed": changed} for n, (kind, claim, changed) in numbered]
    (OUT / "key.json").write_text(json.dumps(key, indent=1))
    (OUT / "cases.json").write_text(json.dumps(saved, default=str))
    print(Counter(k["kind"] for v in key.values() for k in v), len(key), "runs", len(list(OUT.glob("lab-*.json"))), "prompts")


if __name__ == "__main__":
    build()
