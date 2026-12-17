import json
import random
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from judge import FLAGGED, SCHEMA
from params import MINICHECK_THRESHOLD, PAGE_CHARS
import cases as C

SETS = (("GAIA", "processed_annotations_gaia"), ("SWE Bench", "processed_annotations_swe_bench"))
KINDS = ("Language-only", "Tool-related")
OUTPUT_CHARS = 3000
SYSTEM = (
    "You verify what an agent wrote in one step of a task. Judge each claim only against the evidence given for it. "
    "A step is supported when every result of a tool, every verification, and every fact that it states is in the "
    "evidence; plans and intentions need no evidence. partially_supported: the gist holds but a detail is off or "
    "unstated. unsupported: the step states a tool result, a verification, or a fact that the evidence does not "
    "establish. contradicted: the evidence says otherwise. Reasons at most 25 words; confidence from 0 to 1. Also give "
    "grounding: stated, computed, inferred, or speculative. Set needs_research to false.")


def load(path):
    return json.loads(re.sub(r",(\s*[\]}])", r"\1", Path(path).read_text()))


def walk(span, out):
    out.append(span)
    for child in span.get("child_spans") or []:
        walk(child, out)
    return out


def text_of(span):
    a = span.get("span_attributes") or {}
    return str(a.get("llm.output_messages.0.message.content") or a.get("output.value") or "")


def started(span):
    return datetime.fromisoformat(span["timestamp"].replace("Z", "+00:00"))


def ended(span):
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", span.get("duration") or "")
    h, mi, sec = (float(x or 0) for x in m.groups()) if m else (0, 0, 0)
    return started(span) + timedelta(seconds=3600 * h + 60 * mi + sec)


def build():
    base = ROOT / "data" / "third" / "trail" / "benchmarking"
    out = ROOT / "data" / "third-trail"
    out.mkdir(parents=True, exist_ok=True)
    rnd, saved = random.Random(20261208), {}
    for name, folder in SETS:
        for path in sorted((base / folder).glob("*.json")):
            errors = load(path).get("errors") or []
            spans = []
            for root in load(base / "data" / name / path.name)["spans"]:
                walk(root, spans)
            by = {s["span_id"]: s for s in spans}
            marked = {e.get("location") for e in errors}
            kind = lambda s: (s.get("span_attributes") or {}).get("openinference.span.kind")
            wanted = {}
            for e in errors:
                span = by.get(e.get("location"))
                if e.get("category") in KINDS and span and text_of(span):
                    wanted.setdefault(span["span_id"], e["category"])
            if not wanted:
                continue
            free = [s for s in spans if kind(s) == "LLM" and s["span_id"] not in marked and len(text_of(s)) >= 80]
            rnd.shuffle(free)
            chosen = [(i, c) for i, c in wanted.items()] + [(s["span_id"], "control") for s in free[:len(wanted)]]
            rnd.shuffle(chosen)
            tools = sorted((s for s in spans if text_of(s) and (kind(s) == "TOOL" or s["span_name"].startswith("Step"))),
                           key=ended)
            task = next((str((s.get("span_attributes") or {}).get("input.value") or "") for s in spans
                         if kind(s) == "AGENT"), "")[:1500]
            cases = []
            for n, (span_id, category) in enumerate(chosen, start=1):
                before = [t for t in tools if ended(t) <= started(by[span_id])]
                cases.append({"id": f"X{n}", "span": span_id, "category": category, "set": name,
                              "text": text_of(by[span_id])[:OUTPUT_CHARS],
                              "origin": [f"{(t['span_attributes'].get('tool.name') or t['span_name'])}: "
                                         f"{text_of(t)[:PAGE_CHARS]}" for t in before[-8:]]})
            saved[path.stem] = cases
            for arm in ("text", "provenance"):
                parts = []
                for c in cases:
                    lines = [f"{c['id']} (fact): {c['text']}", "Evidence:", f"  E1: the task. {task}"]
                    if arm == "provenance":
                        lines += [f"  E{k}: recorded tool output. {o}" for k, o in enumerate(c["origin"], start=2)]
                        if not c["origin"]:
                            lines.append("  The record holds no tool output generated before this step.")
                    parts.append("\n".join(lines))
                (out / f"lab-{path.stem}.p1.{arm}.json").write_text(json.dumps(
                    {"prompt": "\n\n".join(parts), "model": "opus", "profile": "none", "json_schema": SCHEMA,
                     "requester": "check@lab", "system": SYSTEM, "run_id": "trail-" + path.stem[:12],
                     "purpose": f"judge:{arm}"}))
    (out / "cases.json").write_text(json.dumps(saved, indent=1))
    cases = [c for v in saved.values() for c in v]
    print(len(saved), "traces", {k: sum(c["category"] == k for c in cases) for k in KINDS + ("control",)})


ORIGIN_CHARS = 3000
LINE_CHARS = 300
WORDS = 3


def traces():
    """Yield each trace of cases.json with its spans, the outputs recorded before each case, and its task."""
    base = ROOT / "data" / "third" / "trail" / "benchmarking"
    saved = json.loads((ROOT / "data" / "third-trail" / "cases.json").read_text())
    for name, folder in SETS:
        for path in sorted((base / folder).glob("*.json")):
            if path.stem not in saved:
                continue
            spans = []
            for root in load(base / "data" / name / path.name)["spans"]:
                walk(root, spans)
            by = {s["span_id"]: s for s in spans}
            kind = lambda s: (s.get("span_attributes") or {}).get("openinference.span.kind")
            tools = sorted((s for s in spans if text_of(s) and (kind(s) == "TOOL" or s["span_name"].startswith("Step"))),
                           key=ended)
            task = next((str((s.get("span_attributes") or {}).get("input.value") or "") for s in spans
                         if kind(s) == "AGENT"), "")[:1500]
            out = []
            for c in saved[path.stem]:
                before = [(t["span_attributes"].get("tool.name") or t["span_name"], text_of(t))
                          for t in tools if ended(t) <= started(by[c["span"]])]
                out.append((c, before))
            yield path.stem, out, task


def prose(text):
    """The text of a step outside its code: no fenced or inline code, links, or tokens that mix letters and digits."""
    text = re.sub(r"```.*?(```|$)", " ", text or "", flags=re.S)
    text = re.sub(r"`[^`]*`", " ", text)
    text = re.sub(r"https?://\S+", " ", text)
    return re.sub(r"\b(?=\w*[A-Za-z])(?=\w*\d)\w+\b", " ", text)


def words(text):
    return {w for w in C.WORD.findall((text or "").lower()) if len(w) >= 6 and w not in C.STOP}


def figures(text):
    return [said for said, _ in C.quantities(text) if len(re.sub(r"\D", "", said).lstrip("0")) >= C.DIGITS]


def matched_lines(step, before):
    """The lines of the earlier outputs that state a figure of the step or share WORDS of its content words."""
    said, terms, found = figures(step), words(step), []
    for order, (name, text) in enumerate(before):
        for line in text.splitlines():
            for k in range(0, len(line), LINE_CHARS):
                piece = line[k:k + LINE_CHARS].strip()
                if not piece:
                    continue
                values = C.links.values_of(piece)
                hits = sum(C.in_origin(s, values) for s in said)
                shared = len(terms & words(piece))
                if hits or shared >= WORDS:
                    found.append((-(3 * hits + shared), order, k, name, piece))
    keep, size = [], 0
    for item in sorted(found):
        if size + len(item[4]) > ORIGIN_CHARS:
            break
        keep.append(item)
        size += len(item[4])
    return [(name, piece) for _, _, _, name, piece in sorted(keep, key=lambda x: (x[1], x[2]))]


def origin():
    """Prompts of the verifier with origin: the task and the matched lines of the recorded outputs."""
    out = ROOT / "data" / "third-trail"
    for stem, cases, task in traces():
        parts = []
        for c, before in cases:
            lines = [f"{c['id']} (fact): {c['text']}", "Evidence:", f"  E1: the task. {task}"]
            got = matched_lines(c["text"], before)
            lines += [f"  E{k}: recorded output of {name}. {piece}" for k, (name, piece) in enumerate(got, start=2)]
            if not before:
                lines.append("  The record holds no tool output generated before this step.")
            elif not got:
                lines.append(f"  The record holds {len(before)} outputs generated before this step, and none states a "
                             "figure of this step or shares its terms.")
            parts.append("\n".join(lines))
        (out / f"lab-{stem}.p1.origin.json").write_text(json.dumps(
            {"prompt": "\n\n".join(parts), "model": "opus", "profile": "none", "json_schema": SCHEMA,
             "requester": "check@lab", "system": SYSTEM, "run_id": "trail-" + stem[:12], "purpose": "judge:origin"}))
    print("origin prompts written")


def sentences(text):
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", text or "")]
    return [p[:400] for p in parts if len(p.split()) >= 5]


def chunks(text, size=1500):
    return [text[k:k + size] for k in range(0, max(len(text), 1), size)]


def code_and_detectors():
    """Observed-source rule in code, and the three detectors on the evidence of the verifier with origin."""
    from evaluate import detectors
    rows, pairs = [], []
    for stem, cases, task in traces():
        for c, before in cases:
            scope = C.links.values_of(task) + [v for _, text in before for v in C.links.values_of(text)]
            absent = [s for s in figures(prose(c["text"])) if not C.in_origin(s, scope)]
            got = matched_lines(c["text"], before)
            doc = "the task. " + task + "\n" + "\n".join(f"{name}: {piece}" for name, piece in got)
            claims, docs = sentences(prose(c["text"])), chunks(doc)
            rows.append({"trace": stem, "id": c["id"], "category": c["category"], "outputs": len(before),
                         "matched": len(got), "absent": absent, "at": len(pairs), "claims": len(claims),
                         "docs": len(docs)})
            pairs += [(d, s) for s in claims for d in docs]
    print(len(rows), "steps", len(pairs), "pairs", flush=True)
    flat = detectors(pairs)
    for r in rows:
        at, nd = r.pop("at"), r["docs"]
        for k in ("nli", "hhem", "minicheck"):
            per = [max(flat[k][at + i * nd: at + (i + 1) * nd]) for i in range(r["claims"])]
            r[k] = bool(per) and min(per) < (MINICHECK_THRESHOLD if k == "minicheck" else 0.5)
        r["code"] = bool(r["absent"])
    (ROOT / "data" / "third-trail-code.json").write_text(json.dumps(rows, indent=0))
    print("saved", len(rows))


def evaluate():
    out = ROOT / "data" / "third-trail"
    saved = json.loads((out / "cases.json").read_text())
    code_path = ROOT / "data" / "third-trail-code.json"
    code = {(r["trace"], r["id"]): r for r in json.loads(code_path.read_text())} if code_path.exists() else {}
    arms = ("text", "provenance", "origin")
    cells, flags = {}, []
    for trace, cases in saved.items():
        got = {}
        for arm in arms:
            path = out / f"lab-{trace}.p1.{arm}.reply.json"
            if path.exists():
                reply = json.loads(path.read_text())
                got[arm] = {v["claim_id"]: v["verdict"] in FLAGGED
                            for v in (reply.get("structured") or {}).get("verdicts", [])}
        for c in cases:
            row = {"trace": trace, "id": c["id"], "category": c["category"], "outputs_before": bool(c["origin"])}
            for arm in arms:
                row[arm] = got.get(arm, {}).get(c["id"])
            extra = code.get((trace, c["id"]), {})
            for k in ("code", "nli", "hhem", "minicheck"):
                row[k] = extra.get(k)
            row["prov_verify"] = None if row["origin"] is None or row["code"] is None else bool(row["code"] or row["origin"])
            flags.append(row)
            keys = (c["category"], c["category"] + (":output" if c["origin"] else ":no_output"))
            for key in keys:
                cell = cells.setdefault(key, {"n": 0, "judged": 0, "no_tool_output": 0})
                cell["n"] += 1
                cell["no_tool_output"] += not c["origin"]
                cell["judged"] += row["text"] is not None and row["provenance"] is not None
                for k in arms + ("code", "nli", "hhem", "minicheck", "prov_verify"):
                    if row[k] is not None:
                        cell[k] = cell.get(k, 0) + row[k]
                        cell[k + "_n"] = cell.get(k + "_n", 0) + 1
    (ROOT / "data" / "third-trail-matrix.json").write_text(json.dumps(cells, indent=1))
    (ROOT / "data" / "third-trail-flags.json").write_text(json.dumps(flags))
    for key, cell in cells.items():
        print(f"{key:24}", cell)

if __name__ == "__main__":
    {"build": build, "evaluate": evaluate, "origin": origin, "code": code_and_detectors}[sys.argv[1]]()
