import ast
import collections
import json
import os
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vendor import report_figure as fig
from vendor import report_presence as pres
from params import WRONG_FACTOR

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "data" / "runs"
FIRST_FIGURE_RUN = "lab-20261021T0139"


_FULL = None


def full_pages():
    global _FULL
    if _FULL is None:
        f = ROOT / "data" / "pages-full.json"
        _FULL = json.loads(f.read_text()) if f.exists() and os.environ.get("FULL_PAGES", "1") == "1" else {}
    return _FULL


def load(run):
    claims, evidence, pages, checks = _load(run)
    full = full_pages()
    pages = {u: t + ("\n\n" + full[u] if len(full.get(u) or "") > 500 else "") for u, t in pages.items()}
    return claims, evidence, pages, checks


def _load(run):
    claims, evidence, pages, checks = {}, {}, {}, collections.defaultdict(list)
    for line in (RUNS / run / "adk" / "events.jsonl").open():
        d = json.loads(line)
        if d.get("kind") == "search_trace":
            for u in d.get("tool_uses") or []:
                if u.get("name") == "WebFetch" and not u.get("is_error"):
                    pages[(u.get("input") or {}).get("url")] = u.get("result") or ""
            continue
        delta = ((d.get("event") or {}).get("actions") or {}).get("state_delta") or {}
        if "lab_claims" in delta:
            c = delta["lab_claims"]
            claims[c["draft"]] = c["claims"]
        if isinstance(delta.get("evidence"), list):
            for e in delta["evidence"]:
                if isinstance(e, dict) and e.get("id"):
                    evidence[e["id"]] = e
        for g in delta.get("lab_evidence") or []:
            for e in g.get("items") or []:
                evidence.setdefault(e["id"], e)
        for c in delta.get("lab_claim_checks") or []:
            if c.get("by") == "application":
                checks[c["draft"]].append(c)
    return claims, evidence, pages, checks


def runs():
    out = []
    for d in sorted(RUNS.glob("lab-2026*")):
        if not (d / "meta.json").exists() or d.name < FIRST_FIGURE_RUN:
            continue
        meta = json.loads((d / "meta.json").read_text())
        if meta.get("copy_of"):
            continue
        out.append((d.name, meta))
    return out


def reformat(text, value):
    m = fig.FIGURE.search(text)
    whole, frac = m.group(1), m.group(2) or ""
    decimals = len(frac)
    s = f"{abs(value):,.{decimals}f}" if "," in whole else f"{abs(value):.{decimals}f}"
    return text[:m.start(1)] + s + text[m.end(2) if m.group(2) else m.end(1):]


def perturb(claim, k, kind, evidence, rnd):
    f = claim["figures"][k]
    said = f["text"]
    p = fig.parse_figure(said)
    if p is None:
        return None
    n, decimals, scale = p
    v = float(n)
    m = fig.FIGURE.search(said)
    new_text, new_fig = None, dict(f)
    if kind == "digit":
        step = 10 ** -decimals
        new_text = reformat(said, v + step)
    elif kind == "wrong":
        new_text = reformat(said, v * WRONG_FACTOR)
    elif kind == "unit":
        unit = (m.group(3) or "")
        swap = {"B": "M", "M": "B", "billion": "million", "million": "billion", "T": "B", "trillion": "billion"}
        if unit not in swap:
            return None
        new_text = said[:m.start(3)] + swap[unit] + said[m.end(3):]
    elif kind == "period":
        e = evidence.get(f.get("evidence") or "")
        if not e or not e.get("metric") or e.get("kind") not in ("filing", "market", "computed"):
            return None
        siblings = [x for x in evidence.values() if x.get("metric") == e["metric"] and x.get("unit") == e.get("unit")
                    and x.get("period") != e.get("period") and x.get("subject") == e.get("subject")]
        values = [float(x["value"]) for x in siblings if str(x.get("value") or "").lstrip("-").replace(".", "", 1).isdigit()]
        values = [v for v in values if reformat(said, abs(v) / scale) != said]
        if not values:
            return None
        new_text = reformat(said, abs(rnd.choice(values)) / scale)
    elif kind == "source":
        others = [i for i in claim.get("evidence") or [] if i != f.get("evidence") and i in evidence]
        if not f.get("evidence") or not others:
            return None
        new_fig["evidence"] = rnd.choice(others)
        new_text = said
    if new_text is None or (new_text == said and kind != "source"):
        return None
    new_fig["text"] = new_text
    figures = list(claim["figures"])
    figures[k] = new_fig
    return {**claim, "text": claim["text"].replace(said, new_text, 1), "figures": figures}


def _inputs(e, evidence):
    keys = e.get("derived_from") or []
    if isinstance(keys, str):
        try:
            keys = ast.literal_eval(keys)
        except (ValueError, SyntaxError):
            keys = []
    by_key = {x.get("key"): x for x in evidence.values() if x.get("key")}
    return [v for k in keys if k in by_key for v in fig.raw_values(by_key[k])]


def valid_error(orig, alt, k, kind, evidence, pages=None):
    fa = alt["figures"][k]
    e = evidence.get(fa.get("evidence") or "")
    pa = fig.parse_figure(fa["text"])
    if not e or pa is None:
        return False
    values = fig.raw_values(e) + _inputs(e, evidence)
    if fig.raw_values(e) or kind == "source":
        values += [v for v, _ in fig.numbers(e.get("statement"))]
    page = (pages or {}).get(e.get("url"))
    if page:
        values += fig.context_numbers(page, alt["text"], fa["text"])
    if any(fig._same_tie(v, *pa) for v in values):
        return False
    if kind == "source":
        return True
    po = fig.parse_figure(orig["figures"][k]["text"])
    return po is not None and abs(float(pa[0]) * pa[2] - float(po[0]) * po[2]) > 0.5 * 10 ** -pa[1] * pa[2]


def presence_fails(claim, evidence):
    ev = [{"id": i, **e} for i, e in evidence.items()]
    return pres.numeric_check(claim, ev)["outcome"] == "fail"


def binding_fails(claim, evidence, pages):
    return fig.figure_check(claim, list(evidence.values()), pages, strict=True)["outcome"] == "fail"


def main(dest):
    rnd = random.Random(20261124)
    result = {"replay": collections.Counter(), "methods_final": collections.Counter(), "proof_runs": [],
              "draft1": collections.Counter(), "perturb": {}, "draft1_failures": []}
    kinds = ["digit", "wrong", "unit", "period", "source"]
    pert = {k: collections.Counter() for k in kinds}
    for run, meta in runs():
        claims, evidence, pages, checks = load(run)
        for draft, cs in claims.items():
            failed = {c["claim"] for c in checks.get(draft, []) if c["outcome"] == "fail"}
            seen = {c["claim"] for c in checks.get(draft, [])}
            for c in cs:
                if c["id"] not in seen:
                    continue
                out = fig.figure_check(c, list(evidence.values()), pages)
                same = (out["outcome"] == "fail") == (c["id"] in failed)
                result["replay"]["same" if same else "different"] += 1
                if not same:
                    result.setdefault("replay_diff", []).append([run, draft, c["id"]])
        if not claims:
            continue
        first = min(claims)
        for c in checks.get(first, []):
            result["draft1"][(c["outcome"], c["method"])] += 1
            if c["outcome"] == "fail":
                result["draft1_failures"].append({"run": run, "claim": c["claim"], "text": c.get("text"),
                                                  "reason": c.get("reason"), "method": c.get("method")})
        if meta.get("status") != "published":
            continue
        last = max(claims)
        methods = collections.Counter(c["method"] for c in checks.get(last, []) if c["outcome"] == "pass")
        result["methods_final"].update(methods)
        result["proof_runs"].append({"run": run, "ticker": meta.get("ticker"), "methods": dict(methods)})
        for c in claims[last]:
            if binding_fails(c, evidence, pages):
                continue
            for k in range(len(c.get("figures") or [])):
                for kind in kinds:
                    alt = perturb(c, k, kind, evidence, rnd)
                    if alt is None or not valid_error(c, alt, k, kind, evidence, pages):
                        continue
                    pert[kind]["n"] += 1
                    bf, pf = binding_fails(alt, evidence, pages), presence_fails(alt, evidence)
                    pert[kind]["binding"] += bf
                    pert[kind]["presence"] += pf
                    pert[kind]["only_binding"] += bf and not pf
                    pert[kind]["only_presence"] += pf and not bf
                    src = evidence.get(alt["figures"][k].get("evidence") or "") or {}
                    typ = "text" if src.get("kind") in ("web", "news") or not fig.raw_values(src) else "structured"
                    pert[kind][f"n_{typ}"] += 1
                    pert[kind][f"binding_{typ}"] += bf
    controls = collections.Counter()
    for run, meta in runs():
        if meta.get("status") != "published":
            continue
        claims, evidence, pages, _ = load(run)
        if not claims:
            continue
        for c in claims[max(claims)]:
            if not c.get("figures"):
                continue
            controls["n"] += 1
            controls["binding"] += binding_fails(c, evidence, pages)
            controls["presence"] += presence_fails(c, evidence)
    result["perturb"] = {k: dict(v) for k, v in pert.items()}
    result["controls"] = dict(controls)
    result["replay"] = dict(result["replay"])
    result["methods_final"] = dict(result["methods_final"])
    result["draft1"] = {f"{o} {m}": n for (o, m), n in result["draft1"].items()}
    Path(dest).write_text(json.dumps(result, indent=1, default=str))
    print(json.dumps({k: v for k, v in result.items() if k not in ("proof_runs", "draft1_failures")}, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
