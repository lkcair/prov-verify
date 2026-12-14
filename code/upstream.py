import ast
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

sys.path.insert(0, str(Path(__file__).resolve().parent))
from figures import RUNS, load, reformat, runs
from vendor import contracts, entity
from vendor import report_figure as fig
from params import MINICHECK_THRESHOLD, WRONG_FACTOR

MODEL = "lytang/MiniCheck-RoBERTa-Large"


class MiniCheck:
    def __init__(self):
        torch.set_num_threads(4)
        self.tok = AutoTokenizer.from_pretrained(MODEL)
        self.model = AutoModelForSequenceClassification.from_pretrained(MODEL).eval()

    def supported(self, doc, claim):
        x = self.tok(doc, claim, truncation="only_first", max_length=512, return_tensors="pt")
        with torch.no_grad():
            p = torch.softmax(self.model(**x).logits, -1)[0, 1].item()
        return p


def listed(v):
    if isinstance(v, list):
        return v
    try:
        return ast.literal_eval(v) if v else []
    except (ValueError, SyntaxError):
        return []


def doc_of(claim, evidence):
    return "\n".join(str(evidence[i].get("statement") or "") for i in claim.get("evidence") or [] if i in evidence)


def strict_figures(claim, evidence, pages):
    out = fig.figure_check(claim, list(evidence.values()), pages, strict=True)
    bad = [f for f in out["figures"] if f["outcome"] == "fail"]
    for f in out["figures"]:
        e = evidence.get(f.get("evidence") or "")
        if f["outcome"] == "pass" and f["method"] == "statement match" and e and pages.get(e.get("url")):
            bad.append(f)
    return bool(bad)


def identity(claim, evidence, names):
    return any(evidence[i].get("subject") and names and not any(entity.same_entity(evidence[i]["subject"], n) for n in names)
               for i in claim.get("evidence") or [] if i in evidence and evidence[i].get("kind") in ("market", "filing", "computed"))


def inputs(claim, evidence):
    by_key = {e.get("key"): e for e in evidence.values() if e.get("key")}
    for i in claim.get("evidence") or []:
        e = evidence.get(i) or {}
        if e.get("kind") != "computed" or e.get("by") not in ("filings_analyst", "solvency_analyst"):
            continue
        keys = listed(e.get("derived_from"))
        ins = [by_key[k] for k in keys if k in by_key]
        if ins and contracts.inputs_problem(e, ins):
            return True
    return False


def provenance(claim, evidence, pages, names, outputs=None):
    from handoff import handoff
    return {"figures": strict_figures(claim, evidence, pages), "identity": identity(claim, evidence, names),
            "inputs": inputs(claim, evidence), "handoff": handoff(claim, evidence, outputs or {})}


def wrong_entity(claim, evidence, donors, names, rnd, only=None):
    for k, f in enumerate(claim.get("figures") or []):
        if only is not None and k != only:
            continue
        e = evidence.get(f.get("evidence") or "")
        if not e or e.get("kind") != "filing" or not e.get("metric"):
            continue
        others = [evidence.get(x.get("evidence") or "") or {} for j, x in enumerate(claim["figures"]) if j != k]
        if any(e.get("key") in listed(o.get("derived_from")) for o in others):
            continue
        v0 = abs(float(e.get("value") or 0))
        pool = [d for d in donors[(e["metric"], e.get("period"), e.get("unit"))]
                if not any(entity.same_entity(d.get("subject"), n) for n in names) and d.get("value") != e.get("value")
                and v0 and 0.6 <= abs(float(d["value"])) / v0 <= 1.6]
        p = fig.parse_figure(f["text"])
        if not pool or p is None or e.get("display") not in (e.get("statement") or ""):
            continue
        d = rnd.choice(pool)
        new_text = reformat(f["text"], abs(float(d["value"])) / p[2])
        if new_text == f["text"]:
            continue
        cik = re.search(r"/edgar/data/(\d+)/", str(d.get("url") or ""))
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik.group(1)):010d}.json" if cik else d.get("url")
        item = {**d, "id": e["id"], "key": e.get("key"), "url": url,
                "statement": e["statement"].replace(e["display"], d["display"])}
        ev = {**evidence, e["id"]: item}
        figures = [dict(x) for x in claim["figures"]]
        figures[k]["text"] = new_text
        return {**claim, "text": claim["text"].replace(f["text"], new_text, 1), "figures": figures}, ev
    return None


def misstated_summary(claim, evidence, pages):
    for k, f in enumerate(claim.get("figures") or []):
        e = evidence.get(f.get("evidence") or "")
        if not e or e.get("kind") not in ("web", "news") or not pages.get(e.get("url")):
            continue
        p = fig.parse_figure(f["text"])
        if p is None or f["text"] not in (e.get("statement") or ""):
            continue
        new_text = reformat(f["text"], float(p[0]) * WRONG_FACTOR)
        if new_text == f["text"]:
            continue
        ev = {**evidence, e["id"]: {**e, "statement": e["statement"].replace(f["text"], new_text)}}
        figures = [dict(x) for x in claim["figures"]]
        figures[k]["text"] = new_text
        return {**claim, "text": claim["text"].replace(f["text"], new_text, 1), "figures": figures}, ev
    return None


def mixed_inputs(claim, evidence):
    by_key = {x.get("key"): x for x in evidence.values() if x.get("key")}
    for k, f in enumerate(claim.get("figures") or []):
        e = evidence.get(f.get("evidence") or "")
        if not e or not str(e.get("metric") or "").endswith("_yoy"):
            continue
        keys = listed(e.get("derived_from"))
        if len(keys) != 2 or not all(x in by_key for x in keys):
            continue
        now, before = by_key[keys[0]], by_key[keys[1]]
        swap = [x for x in evidence.values() if x.get("metric") == before.get("metric") and x.get("key") not in keys
                and x.get("unit") == before.get("unit") and x.get("subject") == before.get("subject")]
        p = fig.parse_figure(f["text"])
        if p is None:
            continue
        found = None
        for w in swap:
            try:
                v = (float(now["value"]) / float(w["value"]) - 1) * 100
            except (ZeroDivisionError, ValueError, TypeError):
                continue
            new_text = reformat(f["text"], abs(v))
            if new_text != f["text"] and (v < 0) == (float(e["value"]) < 0):
                found = (w, v, new_text)
                break
        if found is None:
            continue
        w, v, new_text = found
        old_display = e.get("display") or ""
        new_display = reformat(old_display, abs(v)) if fig.parse_figure(old_display) else old_display
        label = str(e.get("metric") or "").replace("_yoy", "").replace("_", " ")
        item = {**e, "value": round(v, 2), "derived_from": [keys[0], w["key"]], "display": new_display,
                "statement": f"{label.capitalize()} changed {new_display.lstrip('+-')} year over year."}
        ev = {**evidence, e["id"]: item}
        figures = [dict(x) for x in claim["figures"]]
        figures[k]["text"] = new_text
        return {**claim, "text": claim["text"].replace(f["text"], new_text, 1), "figures": figures}, ev
    return None


def in_sentence(claim, evidence, factor):
    for k, f in enumerate(claim.get("figures") or []):
        p = fig.parse_figure(f["text"])
        if p is None:
            continue
        v = float(p[0]) * factor if factor else float(p[0]) + 10 ** -p[1]
        new_text = reformat(f["text"], v)
        if new_text == f["text"]:
            continue
        figures = [dict(x) for x in claim["figures"]]
        figures[k]["text"] = new_text
        return {**claim, "text": claim["text"].replace(f["text"], new_text, 1), "figures": figures}, evidence
    return None


def main(dest):
    rnd = random.Random(20261124)
    mc = MiniCheck()
    loaded = {run: (meta, load(run)) for run, meta in runs() if meta.get("status") == "published"}
    donors = defaultdict(list)
    for run, (meta, (claims, evidence, pages, checks)) in loaded.items():
        for e in evidence.values():
            if e.get("kind") == "filing" and e.get("metric") and e.get("display"):
                donors[(e["metric"], e.get("period"), e.get("unit"))].append(e)
    rows = []
    for run, (meta, (claims, evidence, pages, checks)) in loaded.items():
        if not claims:
            continue
        subject = (meta.get("report") or {}).get("subject") or {}
        names = [n for n in (subject.get("name"), subject.get("sec_name")) if n]
        for c in claims[max(claims)]:
            if not c.get("figures"):
                continue
            cases = [("control", c, evidence)]
            for kind, made in (("sentence_wrong", in_sentence(c, evidence, WRONG_FACTOR)),
                               ("sentence_digit", in_sentence(c, evidence, None)),
                               ("entity", wrong_entity(c, evidence, donors, names, rnd)),
                               ("summary", misstated_summary(c, evidence, pages)),
                               ("inputs", mixed_inputs(c, evidence))):
                if made:
                    cases.append((kind, *made))
            for kind, claim, ev in cases:
                p = mc.supported(doc_of(claim, ev), claim["text"])
                prov = provenance(claim, ev, pages, names)
                deployed = fig.figure_check(claim, list(ev.values()), pages)["outcome"] == "fail"
                rows.append({"run": run, "claim": c["id"], "kind": kind, "minicheck": round(p, 4),
                             "deployed_figures": deployed, **prov})
        print(run, len(rows), flush=True)
    summary = defaultdict(Counter)
    for r in rows:
        s = summary[r["kind"]]
        s["n"] += 1
        s["minicheck_flag"] += r["minicheck"] < MINICHECK_THRESHOLD
        s["deployed_figures"] += r["deployed_figures"]
        s["strict_figures"] += r["figures"]
        s["identity"] += r["identity"]
        s["inputs"] += r["inputs"]
        s["provenance_any"] += r["figures"] or r["identity"] or r["inputs"]
    out = {"summary": {k: dict(v) for k, v in summary.items()}, "rows": rows}
    Path(dest).write_text(json.dumps(out, indent=1))
    print(json.dumps(out["summary"], indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
