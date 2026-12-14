import json
import random
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
from judge import FLAGGED, SCHEMA
from params import PAGE_CHARS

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


def evaluate():
    out = ROOT / "data" / "third-trail"
    saved = json.loads((out / "cases.json").read_text())
    cells, flags = {}, []
    for trace, cases in saved.items():
        got = {}
        for arm in ("text", "provenance"):
            path = out / f"lab-{trace}.p1.{arm}.reply.json"
            if path.exists():
                reply = json.loads(path.read_text())
                got[arm] = {v["claim_id"]: v["verdict"] in FLAGGED
                            for v in (reply.get("structured") or {}).get("verdicts", [])}
        for c in cases:
            cell = cells.setdefault(c["category"], {"n": 0, "judged": 0, "text": 0, "provenance": 0, "no_tool_output": 0})
            cell["n"] += 1
            cell["no_tool_output"] += not c["origin"]
            if all(c["id"] in got.get(arm, {}) for arm in ("text", "provenance")):
                flags.append({"trace": trace, "id": c["id"], "category": c["category"],
                              "text": got["text"][c["id"]], "provenance": got["provenance"][c["id"]]})
                cell["judged"] += 1
                for arm in ("text", "provenance"):
                    cell[arm] += got[arm][c["id"]]
    (ROOT / "data" / "third-trail-matrix.json").write_text(json.dumps(cells, indent=1))
    (ROOT / "data" / "third-trail-flags.json").write_text(json.dumps(flags))
    for key, cell in cells.items():
        print(f"{key:14}", cell)


if __name__ == "__main__":
    {"build": build, "evaluate": evaluate}[sys.argv[1]]()
