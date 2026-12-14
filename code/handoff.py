import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from vendor import report_figure as fig

FIELDS = ("value", "prior_value", "yoy_pct", "unit", "period", "subject")


def _items(obj):
    if isinstance(obj, dict):
        if obj.get("key") and "value" in obj:
            yield obj
        for v in obj.values():
            yield from _items(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _items(v)


def tool_outputs(run):
    out = {}
    for f in sorted((ROOT / "data" / "runs" / run).glob("*/events.jsonl")):
        for line in f.read_text().splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("kind") != "tool_end":
                continue
            o = ev.get("output") if "output" in ev else ev.get("result")
            if isinstance(o, str):
                try:
                    o = json.loads(o)
                except ValueError:
                    continue
            for item in _items(o):
                out.setdefault(item["key"], []).append(item)
    return out


def _same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(b)))
    return a == b


def matches(item, outputs):
    return any(all(_same(item.get(k), o.get(k)) for k in FIELDS if k in item and k in o) for o in outputs)


def handoff(claim, evidence, outputs):
    bad = []
    for i in claim.get("evidence") or []:
        e = evidence.get(i) or {}
        if not fig.raw_values(e) or e.get("key") not in outputs:
            continue
        if not matches(e, outputs[e["key"]]):
            bad.append(i)
    return bad
