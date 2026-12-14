import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from figures import binding_fails, load, perturb, presence_fails, runs, valid_error

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "judge-v"
KINDS = ["digit", "wrong", "unit", "period", "source"]
SAMPLED = ["digit", "unit", "period", "source"]
PER_KIND = 80


def number_errors():
    rnd = random.Random(20261124)
    out = []
    for run, meta in runs():
        claims, evidence, pages, _ = load(run)
        if not claims or meta.get("status") != "published":
            continue
        for c in claims[max(claims)]:
            if binding_fails(c, evidence, pages):
                continue
            for k in range(len(c.get("figures") or [])):
                for kind in KINDS:
                    alt = perturb(c, k, kind, evidence, rnd)
                    if alt is not None and valid_error(c, alt, k, kind, evidence, pages):
                        out.append((run, kind, alt))
    return out


def build():
    from judge import PROVENANCE, SCHEMA, case_text
    from params import PAGE_CHARS
    from vendor.report_figure import VERIFIER_SYSTEM
    errs = number_errors()
    print("all number errors", Counter(k for _, k, _ in errs))
    rnd = random.Random(20261130)
    chosen = []
    for kind in SAMPLED:
        pool = [e for e in errs if e[1] == kind]
        chosen += rnd.sample(pool, min(PER_KIND, len(pool)))
    by_run = defaultdict(list)
    for run, kind, alt in chosen:
        by_run[run].append((kind, alt, None))
    meta_all = dict(runs())
    from upstream import mixed_inputs, wrong_entity
    loaded = {r: load(r) for r in meta_all if meta_all[r].get("status") == "published"}
    donors = defaultdict(list)
    for claims_, evidence_, _, _ in loaded.values():
        for e in evidence_.values():
            if e.get("kind") == "filing" and e.get("metric") and e.get("display"):
                donors[(e["metric"], e.get("period"), e.get("unit"))].append(e)
    erng = random.Random(20261201)
    for run in sorted(by_run):
        claims_, evidence_, pages_, _ = loaded[run]
        subject = (meta_all[run].get("report") or {}).get("subject") or {}
        names = [n for n in (subject.get("name"), subject.get("sec_name")) if n]
        for c in claims_[max(claims_)]:
            if not c.get("figures") or binding_fails(c, evidence_, pages_):
                continue
            made = [("entity", wrong_entity(c, evidence_, donors, names, erng, only=k)) for k in range(len(c["figures"]))]
            made.append(("inputs", mixed_inputs(c, evidence_)))
            for kind, m in made:
                if m:
                    by_run[run].append((kind, m[0], m[1]))
    OUT.mkdir(parents=True, exist_ok=True)
    key, saved = {}, {}
    for run in sorted(by_run):
        claims, evidence, pages, _ = load(run)
        subject = (meta_all[run].get("report") or {}).get("subject") or {}
        cases = [("control", c, None) for c in claims[max(claims)] if c.get("figures")] + by_run[run]
        rnd.shuffle(cases)
        about = (f"The report is about {subject.get('name')} ({subject.get('asset_class')}, symbol "
                 f"{subject.get('symbol')}). A claim whose cited evidence is about another entity is contradicted.\n\n")
        def prompts(chunk):
            out = {}
            for arm in ("text", "provenance"):
                used = {} if arm == "provenance" else None
                parts = [case_text(f"X{n}", claim, ev or evidence, pages, arm == "provenance", used)
                         for n, (kind, claim, ev) in chunk]
                if used:
                    parts.append("Recorded pages:\n" + "\n\n".join(f"{pid} ({url}): {pages[url][:PAGE_CHARS]}"
                                                                   for url, pid in used.items()))
                out[arm] = {"prompt": about + "\n\n".join(parts), "model": "opus", "profile": "none",
                            "system": VERIFIER_SYSTEM + (PROVENANCE if arm == "provenance" else ""),
                            "json_schema": SCHEMA, "requester": "check@lab", "run_id": run, "purpose": f"judge:{arm}"}
            return out
        numbered = list(enumerate(cases, start=1))
        whole = prompts(numbered)
        if max(len(b["prompt"]) + len(b["system"]) for b in whole.values()) <= 78000:
            chunks = {"": whole}
        else:
            half = len(numbered) // 2
            chunks = {".p1": prompts(numbered[:half]), ".p2": prompts(numbered[half:])}
        for tag, bodies in chunks.items():
            for arm, body in bodies.items():
                (OUT / f"{run}{tag}.{arm}.json").write_text(json.dumps(body))
        key[run] = [{"id": f"X{n}", "kind": kind, "claim": claim["id"]} for n, (kind, claim, ev) in enumerate(cases, start=1)]
        saved[run] = [{"id": f"X{n}", "kind": kind, "claim": claim,
                       "changed": {i: ev[i] for i in claim.get("evidence") or [] if ev and i in ev and ev[i] is not evidence.get(i)}}
                      for n, (kind, claim, ev) in enumerate(cases, start=1)]
    (OUT / "key.json").write_text(json.dumps(key, indent=1))
    (OUT / "cases.json").write_text(json.dumps(saved, default=str))
    print({r: Counter(k["kind"] for k in v) for r, v in key.items()})


HKINDS = ["digit", "wrong", "unit", "period"]
HOUT = ROOT / "data" / "judge-h"
PER_HKIND = 60


def _listed(v):
    import ast
    if isinstance(v, str):
        try:
            v = ast.literal_eval(v)
        except (ValueError, SyntaxError):
            return [v]
    return list(v or [])


def linked(e, others, evidence):
    if any(e.get(x) is not None for x in ("prior_value", "yoy_pct")):
        return True
    by_key = {x.get("key"): x for x in evidence.values() if x.get("key")}
    inputs = [by_key[k] for k in _listed(e.get("derived_from")) if k in by_key]
    statement = e.get("statement") or ""
    if any(x.get("display") and x["display"] in statement for x in inputs):
        return True
    other_keys = {o.get("key") for o in others if o.get("key")}
    if any(x.get("key") in other_keys for x in inputs):
        return True
    for o in others:
        if o.get("metric") == e.get("metric") or e.get("key") in _listed(o.get("derived_from")):
            return True
    return False


def traceless(claim, ev, evidence):
    changed = [i for i in claim.get("evidence") or [] if ev.get(i) is not evidence.get(i)]
    for i in changed:
        e = evidence.get(i) or {}
        others = [ev.get(f.get("evidence") or "") or {} for f in claim["figures"] if f.get("evidence") != i]
        others += [ev.get(j) or {} for j in claim.get("evidence") or [] if j != i]
        if linked(e, others, evidence) and e.get("kind") != "web":
            return False
        if sum(1 for x in claim["figures"] if x.get("evidence") == i) > 1:
            return False
        if any(i in (x.get("inputs") or []) or (x.get("evidence") == i and x.get("inputs")) for x in claim["figures"]):
            return False
    return bool(changed)


def handoff_case(c, k, kind, evidence, pages, outputs, rnd):
    from figures import perturb, reformat
    from vendor import report_figure as fig
    f = c["figures"][k]
    e = evidence.get(f.get("evidence") or "")
    if not e or e.get("kind") not in ("filing", "market", "computed") or e.get("key") not in outputs:
        return None
    if not e.get("display") or e["display"] not in (e.get("statement") or "") or not isinstance(e.get("value"), (int, float)):
        return None

    alt = perturb(c, k, kind, evidence, rnd)
    if alt is None or not valid_error(c, alt, k, kind, evidence, pages):
        return None
    pa, pd = fig.parse_figure(alt["figures"][k]["text"]), fig.parse_figure(e["display"])
    if pa is None or pd is None:
        return None
    value = float(pa[0]) * pa[2] * (-1 if e["value"] < 0 else 1)
    display = reformat(e["display"], abs(value) / pd[2])
    if display == e["display"]:
        return None
    item = {**e, "value": value, "display": display, "statement": e["statement"].replace(e["display"], display)}
    for extra in ("prior_value", "yoy_pct"):
        item.pop(extra, None)
    ev = {**evidence, e["id"]: item}
    if fig.figure_check(alt, list(ev.values()), pages, strict=True)["outcome"] == "fail":
        return None
    return alt, ev, traceless(alt, ev, evidence)


def build_handoff():
    from handoff import tool_outputs
    from judge import PROVENANCE, SCHEMA
    from params import PAGE_CHARS
    from vendor.report_figure import VERIFIER_SYSTEM
    import judge as J
    rnd = random.Random(20261202)
    meta_all = dict(runs())
    pool = defaultdict(list)
    loaded = {}
    for run, meta in runs():
        if meta.get("status") != "published":
            continue
        claims, evidence, pages, _ = loaded.setdefault(run, load(run))
        outputs = tool_outputs(run)
        if not claims:
            continue
        for c in claims[max(claims)]:
            if binding_fails(c, evidence, pages):
                continue
            for k in range(len(c.get("figures") or [])):
                for kind in HKINDS:
                    made = handoff_case(c, k, kind, evidence, pages, outputs, rnd)
                    if made:
                        pool[kind].append((run, "h_" + kind, made[0], made[1], made[2]))
    print("hand-off pool", {k: (len(v), sum(x[4] for x in v)) for k, v in pool.items()})
    chosen = []
    for kind in HKINDS:
        by_agent = defaultdict(list)
        for x in pool[kind]:
            item = next(iter(v for i, v in x[3].items() if v is not loaded[x[0]][1].get(i)), {})
            by_agent[item.get("by") or "research_team"].append(x)
        for agent, items in sorted(by_agent.items()):
            clean = [x for x in items if x[4]]
            traced = [x for x in items if not x[4]]
            chosen += rnd.sample(clean, min(12, len(clean)))
            chosen += rnd.sample(traced, min(12, len(traced)))
    by_run = defaultdict(list)
    for run, kind, alt, ev, _ in chosen:
        by_run[run].append((kind, alt, ev))
    HOUT.mkdir(parents=True, exist_ok=True)
    key, saved = {}, {}
    for run in sorted(by_run):
        claims, evidence, pages, _ = loaded[run]
        outputs = tool_outputs(run)
        subject = (meta_all[run].get("report") or {}).get("subject") or {}
        cases = [("control", c, None) for c in claims[max(claims)] if c.get("figures")] + by_run[run]
        rnd.shuffle(cases)
        about = (f"The report is about {subject.get('name')} ({subject.get('asset_class')}, symbol "
                 f"{subject.get('symbol')}). A claim whose cited evidence is about another entity is contradicted.\n\n")

        def text_of(cid, claim, ev, with_origin, used):
            lines = [f"{cid} ({claim.get('type')}): {claim['text']}", "Cited evidence:"]
            for i in claim.get("evidence") or []:
                e = ev.get(i)
                if not e:
                    continue
                lines.append(f"  {i}: {e.get('statement')} (source: {e.get('source')}, {e.get('as_of')}, {e.get('url')})")
                if with_origin:
                    rec = (outputs.get(e.get("key")) or [None])[0]
                    shown = {**e, **{x: rec.get(x) for x in ("value", "unit", "period", "subject") if x in rec}} if rec else e
                    lines.append(f"    origin: {J.origin(shown, ev, pages, used)}")
            return "\n".join(lines)

        def prompts(chunk):
            out = {}
            for arm in ("text", "provenance"):
                used = {} if arm == "provenance" else None
                parts = [text_of(f"X{n}", claim, ev or evidence, arm == "provenance", used) for n, (kind, claim, ev) in chunk]
                if used:
                    parts.append("Recorded pages:\n" + "\n\n".join(f"{pid} ({url}): {pages[url][:PAGE_CHARS]}"
                                                                   for url, pid in used.items()))
                out[arm] = {"prompt": about + "\n\n".join(parts), "model": "opus", "profile": "none",
                            "system": VERIFIER_SYSTEM + (PROVENANCE if arm == "provenance" else ""),
                            "json_schema": SCHEMA, "requester": "check@lab", "run_id": run, "purpose": f"judge:{arm}"}
            return out
        numbered = list(enumerate(cases, start=1))
        whole = prompts(numbered)
        if max(len(b["prompt"]) + len(b["system"]) for b in whole.values()) <= 78000:
            chunks = {"": whole}
        else:
            half = len(numbered) // 2
            chunks = {".p1": prompts(numbered[:half]), ".p2": prompts(numbered[half:])}
        for tag, bodies in chunks.items():
            for arm, body in bodies.items():
                (HOUT / f"{run}{tag}.{arm}.json").write_text(json.dumps(body))
        key[run] = [{"id": f"X{n}", "kind": kind, "claim": claim["id"]} for n, (kind, claim, ev) in numbered]
        saved[run] = [{"id": f"X{n}", "kind": kind, "claim": claim,
                       "changed": {i: ev[i] for i in claim.get("evidence") or [] if ev and i in ev and ev[i] is not evidence.get(i)}}
                      for n, (kind, claim, ev) in numbered]
    (HOUT / "key.json").write_text(json.dumps(key, indent=1))
    (HOUT / "cases.json").write_text(json.dumps(saved, default=str))
    print({r: Counter(k["kind"] for k in v) for r, v in key.items()})


UOUT = ROOT / "data" / "judge-u"


def build_unified():
    from handoff import tool_outputs
    from judge import PROVENANCE, SCHEMA
    from params import PAGE_CHARS
    from vendor.report_figure import VERIFIER_SYSTEM
    import judge as J
    rnd = random.Random(20261203)
    take = {"judge-v": {"digit", "unit", "period", "source"},
            "judge-h": {"h_digit", "h_wrong", "h_unit", "h_period"}, "judge": set(), "judge-b": set()}
    by_run = defaultdict(list)
    wrong = []
    for name in ("judge-v", "judge-h", "judge", "judge-b"):
        for run, cases in json.loads((ROOT / "data" / name / "cases.json").read_text()).items():
            for c in cases:
                if c["kind"] in take[name]:
                    by_run[run].append((c["kind"], c["claim"], c.get("changed") or {}))
                elif c["kind"] == "sentence_wrong":
                    wrong.append((run, c["claim"], c.get("changed") or {}))
    for run, claim, changed in rnd.sample(wrong, PER_KIND):
        by_run[run].append(("wrong", claim, changed))
    meta_all = dict(runs())
    from upstream import misstated_summary, mixed_inputs, wrong_entity
    donors = defaultdict(list)
    for r, meta in meta_all.items():
        if meta.get("status") == "published":
            for e in load(r)[1].values():
                if e.get("kind") == "filing" and e.get("metric") and e.get("display"):
                    donors[(e["metric"], e.get("period"), e.get("unit"))].append(e)
    erng = random.Random(20261204)
    upstream_pool = defaultdict(list)
    published = [r for r, m in meta_all.items() if m.get("status") == "published" and load(r)[0]]
    for run in sorted(set(published) | set(by_run)):
        claims_, evidence_, pages_, _ = load(run)
        subject = (meta_all[run].get("report") or {}).get("subject") or {}
        names = [n for n in (subject.get("name"), subject.get("sec_name")) if n]
        for c in claims_[max(claims_)]:
            if not c.get("figures") or binding_fails(c, evidence_, pages_):
                continue
            made = [("entity", wrong_entity(c, evidence_, donors, names, erng, only=k)) for k in range(len(c["figures"]))]
            made.append(("inputs", mixed_inputs(c, evidence_)))
            made.append(("summary", misstated_summary(c, evidence_, pages_)))
            for kind, m in made:
                if m:
                    upstream_pool[kind].append((run, m[0], {i: m[1][i] for i in m[0].get("evidence") or [] if m[1].get(i) is not evidence_.get(i)}))
    seen = {(r, c["id"]) for r, c, _ in upstream_pool["summary"]}
    for name in ("judge", "judge-b"):
        for run, cases in json.loads((ROOT / "data" / name / "cases.json").read_text()).items():
            evidence_ = load(run)[1]
            for c in cases:
                if c["kind"] != "summary" or (run, c["claim"]["id"]) in seen:
                    continue
                seen.add((run, c["claim"]["id"]))
                ev = {**evidence_, **(c.get("changed") or {})}
                upstream_pool["summary"].append((run, c["claim"], c.get("changed") or {}))
    from direction import reverse
    for run in sorted(published):
        claims_, evidence_, pages_, _ = load(run)
        for c in claims_[max(claims_)]:
            made = reverse(c, evidence_, pages_)
            if made:
                upstream_pool["direction"].append((run, made[0], made[1]))
    print("traceless upstream pool", {k: len(v) for k, v in upstream_pool.items()})
    for kind, pool in upstream_pool.items():
        def clean(x):
            ev_ = {**load(x[0])[1], **x[2]}
            return traceless(x[1], ev_, load(x[0])[1])
        tagged = [(x, clean(x)) for x in pool]
        first = [x for x, t in tagged if t]
        rest = [x for x, t in tagged if not t]
        cap = 80 if kind in ("summary", "direction") else 30
        pick = rnd.sample(first, min(cap // 2, len(first)))
        pick += rnd.sample(rest, min(cap - len(pick), len(rest)))
        for run, claim, changed in pick:
            by_run[run].append((kind, claim, changed))
    UOUT.mkdir(parents=True, exist_ok=True)
    key, saved = {}, {}
    for run in sorted(by_run):
        claims, evidence, pages, _ = load(run)
        outputs = tool_outputs(run)
        subject = (meta_all[run].get("report") or {}).get("subject") or {}
        cases = [("control", c, {}) for c in claims[max(claims)] if c.get("figures")] + by_run[run]
        rnd.shuffle(cases)
        about = (f"The report is about {subject.get('name')} ({subject.get('asset_class')}, symbol "
                 f"{subject.get('symbol')}). A claim whose cited evidence is about another entity is contradicted.\n\n")

        def text_of(cid, claim, ev, with_origin, used):
            lines = [f"{cid} ({claim.get('type')}): {claim['text']}", "Cited evidence:"]
            for i in claim.get("evidence") or []:
                e = ev.get(i)
                if not e:
                    continue
                lines.append(f"  {i}: {e.get('statement')} (source: {e.get('source')}, {e.get('as_of')}, {e.get('url')})")
                if with_origin:
                    rec = (outputs.get(e.get("key")) or [None])[0]
                    shown = {**e, **{x: rec.get(x) for x in ("value", "unit", "period", "subject") if x in rec}} if rec else e
                    lines.append(f"    origin: {J.origin(shown, ev, pages, used)}")
            return "\n".join(lines)

        def prompts(chunk):
            out = {}
            for arm in ("text", "provenance"):
                used = {} if arm == "provenance" else None
                parts = [text_of(f"X{n}", claim, {**evidence, **changed}, arm == "provenance", used)
                         for n, (kind, claim, changed) in chunk]
                if used:
                    parts.append("Recorded pages:\n" + "\n\n".join(f"{pid} ({url}): {pages[url][:PAGE_CHARS]}"
                                                                   for url, pid in used.items()))
                out[arm] = {"prompt": about + "\n\n".join(parts), "model": "opus", "profile": "none",
                            "system": VERIFIER_SYSTEM + (PROVENANCE if arm == "provenance" else ""),
                            "json_schema": SCHEMA, "requester": "check@lab", "run_id": run, "purpose": f"judge:{arm}"}
            return out
        numbered = list(enumerate(cases, start=1))
        parts_n = 1
        while True:
            size = -(-len(numbered) // parts_n)
            groups = [numbered[i:i + size] for i in range(0, len(numbered), size)]
            bodies = [prompts(g) for g in groups]
            if all(len(b["prompt"]) + len(b["system"]) <= 78000 for bb in bodies for b in bb.values()):
                break
            parts_n += 1
        for n, bb in enumerate(bodies, start=1):
            tag = "" if len(bodies) == 1 else f".p{n}"
            for arm, body in bb.items():
                (UOUT / f"{run}{tag}.{arm}.json").write_text(json.dumps(body))
        flag = {n: kind != "control" and traceless(claim, {**evidence, **changed}, evidence) for n, (kind, claim, changed) in numbered}
        def agent(changed):
            item = next(iter(changed.values()), None)
            return "writer" if item is None else (item.get("by") or "research_team")
        key[run] = [{"id": f"X{n}", "kind": kind, "claim": claim["id"], "traceless": flag[n], "by": agent(changed)}
                    for n, (kind, claim, changed) in numbered]
        saved[run] = [{"id": f"X{n}", "kind": kind, "claim": claim, "changed": changed, "traceless": flag[n]}
                      for n, (kind, claim, changed) in numbered]
    (UOUT / "key.json").write_text(json.dumps(key, indent=1))
    (UOUT / "cases.json").write_text(json.dumps(saved, default=str))
    print(Counter(k["kind"] for v in key.values() for k in v), len(list(UOUT.glob("lab-*.json"))), "prompts")


def merge(out=None):
    OUT_ = Path(out) if out else OUT
    for f in sorted(OUT_.glob("*.p1.*.reply.json")):
        run, arm = f.name.split(".p1.")[0], f.name.split(".p1.")[1].split(".")[0]
        replies = [json.loads(x.read_text()) for x in sorted(OUT_.glob(f"{run}.p*.{arm}.reply.json"))]
        verdicts, usage, cost, ms = [], {}, 0, 0
        for r in replies:
            data = r.get("structured") or r.get("text") or {}
            if isinstance(data, str):
                data = json.loads(data[data.index("{"): data.rindex("}") + 1])
            verdicts += data.get("verdicts", [])
            for k_, v_ in (r.get("usage") or {}).items():
                if isinstance(v_, (int, float)):
                    usage[k_] = usage.get(k_, 0) + v_
            cost += r.get("cost_usd") or 0
            ms += r.get("duration_ms") or 0
        (OUT_ / f"{run}.{arm}.reply.json").write_text(json.dumps(
            {"structured": {"verdicts": verdicts}, "usage": usage, "cost_usd": cost, "duration_ms": ms}))
        print("merged", run, arm, len(verdicts))


def local(dest):
    from upstream import MiniCheck, doc_of, provenance
    valid = {(run, alt["id"], alt["text"], json.dumps(alt["figures"], sort_keys=True)) for run, _, alt in number_errors()}
    mc = MiniCheck()
    meta_all = dict(runs())
    rows = []
    from handoff import tool_outputs
    import os
    keep = [r for r in (json.loads(Path(dest).read_text()) if Path(dest).exists() else []) if os.environ.get("SETS") and r["set"] not in os.environ["SETS"].split(",")]
    rows = keep
    for name in (os.environ["SETS"].split(",") if os.environ.get("SETS") else ("judge-v", "judge", "judge-b", "judge-h", "judge-u")):
        saved = json.loads((ROOT / "data" / name / "cases.json").read_text())
        for run, cases in saved.items():
            claims, evidence, pages, _ = load(run)
            outputs = tool_outputs(run)
            subject = (meta_all[run].get("report") or {}).get("subject") or {}
            names = [n for n in (subject.get("name"), subject.get("sec_name")) if n]
            for case in cases:
                if name in ("judge", "judge-b") and case["kind"] in ("control", "entity", "inputs"):
                    continue
                claim = case["claim"]
                ev = {**evidence, **(case.get("changed") or {})}
                prov = provenance(claim, ev, pages, names, outputs)
                ok = case["kind"] not in KINDS or (run, claim["id"], claim["text"], json.dumps(claim["figures"], sort_keys=True)) in valid
                if case["kind"] == "direction":
                    from direction import reversed_quantity
                    ok = reversed_quantity(claim["text"])
                rows.append({"set": name, "run": run, "id": case["id"], "kind": case["kind"], "claim": claim["id"], "valid": ok,
                             "presence": presence_fails(claim, ev), "binding": binding_fails(claim, ev, pages),
                             "checks": bool(prov["figures"] or prov["identity"] or prov["inputs"] or prov["handoff"]),
                             "handoff": bool(prov["handoff"]),
                             "minicheck": round(mc.supported(doc_of(claim, ev), claim["text"]), 4)})
        print(name, len(rows), flush=True)
    Path(dest).write_text(json.dumps(rows, indent=1))


def records(dest):
    from rdflib import RDF, Graph, Namespace
    from rdflib import URIRef
    from inference import LINEAGE, PAI, PROV, final_claims, published, reach, walk
    out = {}
    for d, meta in published():
        g = Graph().parse(d / "merged.ttl")
        adj = defaultdict(set)
        for p in LINEAGE:
            for s_, o_ in g.subject_objects(p):
                if isinstance(s_, URIRef) and isinstance(o_, URIRef):
                    adj[s_].add(o_)
        table = {(n, m) for n in list(adj) for m in walk(adj, n)}
        tools = {e for e, a in g.subject_objects(PROV.wasGeneratedBy) if (a, RDF.type, PAI.ToolCall) in g}
        failed = {a for a in g.subjects(RDF.type, PAI.ToolCall)
                  if str(g.value(a, PAI.status) or "") not in ("", "completed", "ok", "success")}
        for c in final_claims(g):
            reached = reach(g, c, LINEAGE)
            calls = {a for x in reached & tools for a in g.objects(x, PROV.wasGeneratedBy)}
            out[f"{d.name}|{str(c).rsplit('-', 1)[-1]}"] = {"spans_error": bool(calls & failed),
                                                           "lineage_no_tool": not (reached & tools),
                                                           "closure_no_tool": not any((c, t) in table for t in tools)}
    Path(dest).write_text(json.dumps(out, indent=1))
    print(len(out), Counter(v["spans_error"] for v in out.values()), Counter(v["lineage_no_tool"] for v in out.values()),
          Counter(v["closure_no_tool"] for v in out.values()))


if __name__ == "__main__":
    {"build": lambda: build(), "merge": lambda: merge(sys.argv[2] if len(sys.argv) > 2 else None), "handoff": lambda: build_handoff(), "unified": lambda: build_unified(), "local": lambda: local(sys.argv[2]), "records": lambda: records(sys.argv[2])}[sys.argv[1]]()
