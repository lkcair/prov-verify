"""PROV-Verify on TRAIL, run on PROV records as for TradingAgents and the ADK financial advisor.

record:   OpenInference spans -> OTel GenAI spans -> labkit otel_genai.convert (unchanged) -> inferred links
checks:   the checks of PROV-Verify and the other methods of RQ4 on the same 157 steps
prompts:  the LLM verifier on the cited text (what the step read) and the verifier with origin
evaluate: all methods, after the verdicts are back
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "runner" / "labkit"))
import cases as C
import trail as T
from inference import LINEAGE, reach
from judge import FLAGGED, SCHEMA
from provvoc.config import PAI, PROV
from provvoc.converters import otel_genai
from provvoc.spans import substantial
from rdflib import RDF, RDFS

OUT = ROOT / "data" / "third-trail-prov"
CONTEXT_CHARS = 30000
SPLIT_CHARS = 100000
# a step that states a retrieved, verified, or reported result
CLAIM = re.compile(
    r"\b(according to|(?:the )?(?:search|tool|observation|results?|page|document|record|source|agent|output)s? "
    r"(?:shows?|showed|returned|confirms?|confirmed|states?|stated|indicates?|indicated|says|said|lists?|listed|"
    r"reports?|reported)|(?:I|we) (?:have )?(?:found|verified|confirmed|retrieved|checked|located|obtained|identified|"
    r"determined|looked up)|(?:was|were|has been|have been) (?:found|verified|confirmed|retrieved|obtained)|"
    r"based on (?:the |my |our )?(?:search|results?|research|observations?|information|data|sources?))", re.I)
# a name: a capitalized word of six or more letters inside a sentence (not its first word)
CAPITAL = re.compile(r"^[A-Z][a-zA-Z]{5,}$")


def names(prose):
    """Capitalized words of six or more letters that are not the first word of their sentence."""
    out = set()
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", prose or ""):
        tokens = [re.sub(r"^\W+|\W+$", "", w) for w in sentence.split()]
        tokens = [w[:-2] if w.endswith("'s") else w for w in tokens if w]
        out |= {w for w in tokens[1:] if CAPITAL.match(w)}
    return out
WORD = re.compile(r"\b[A-Z][a-zA-Z]{5,}\b")  # names in the context and the recorded results


def kind(s):
    return (s.get("span_attributes") or {}).get("openinference.span.kind")


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def messages(a, side):
    out, n = [], 0
    while f"llm.{side}_messages.{n}.message.role" in a:
        content = str(a.get(f"llm.{side}_messages.{n}.message.content") or "")
        out.append({"role": a[f"llm.{side}_messages.{n}.message.role"], "parts": [{"type": "text", "content": content}]})
        n += 1
    return out


def row(sid, trace, parent, name, start, end, failed, attrs):
    return {"context": {"span_id": sid, "trace_id": trace}, "parent_id": parent, "name": name, "start_time": iso(start),
            "end_time": iso(end), "status": {"status_code": "ERROR" if failed else "OK"},
            "attributes": {k: v for k, v in attrs.items() if v is not None}, "events": [], "links": []}


def export(spans):
    """OTel GenAI spans of one trace: the mapping of OpenInference attributes, and the observation of each code step
    of the CodeAgent as the result of a python_interpreter call."""
    by = {s["span_id"]: s for s in spans}
    manager = next((s for s in spans if kind(s) == "AGENT" and s["span_name"].startswith("CodeAgent")), None)
    managed = ((manager or {}).get("span_attributes") or {}).get("smolagents.managed_agents.0.name") or "search_agent"

    def agent_span(s):
        while s:
            if kind(s) == "AGENT":
                return s
            s = by.get(s.get("parent_span_id"))

    rows = []
    for s in spans:
        a, k = s.get("span_attributes") or {}, kind(s)
        g = {}
        if k == "LLM":
            g = {"gen_ai.operation.name": "chat", "gen_ai.request.model": a.get("llm.model_name"),
                 "gen_ai.input.messages": json.dumps(messages(a, "input")),
                 "gen_ai.output.messages": json.dumps(messages(a, "output"))}
        elif k == "TOOL":
            g = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": a.get("tool.name") or s["span_name"],
                 "gen_ai.tool.call.arguments": a.get("input.value"), "gen_ai.tool.call.result": a.get("output.value")}
        elif k == "AGENT":
            g = {"gen_ai.operation.name": "invoke_agent",
                 "gen_ai.agent.name": "manager" if s["span_name"].startswith("CodeAgent") else managed}
        failed = s.get("status_code") == "Error"
        rows.append(row(s["span_id"], s["trace_id"], s.get("parent_span_id"), s["span_name"], T.started(s), T.ended(s),
                        failed, g))
        owner = agent_span(s)
        if k == "CHAIN" and s["span_name"].startswith("Step") and owner and owner["span_name"].startswith("CodeAgent") \
                and a.get("output.value"):
            llm = sorted((c for c in spans if c.get("parent_span_id") == s["span_id"] and kind(c) == "LLM"), key=T.ended)
            start = T.ended(llm[-1]) if llm else T.started(s)
            rows.append(row(s["span_id"] + "-exec", s["trace_id"], s["span_id"], "python_interpreter", start, T.ended(s),
                            failed, {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "python_interpreter",
                                     "gen_ai.tool.call.arguments": T.text_of(llm[-1]) if llm else None,
                                     "gen_ai.tool.call.result": a.get("output.value")}))
    return rows


def results_of(rec):
    """Every tool result of the record with its tool, status, end, and value."""
    out = []
    for call in rec.g.subjects(RDF.type, PAI.ToolCall):
        entity = rec.iri("entity", f"{rec.local(call)}-result")
        value = rec.g.value(entity, PROV.value)
        if value is None:
            continue
        out.append({"entity": entity, "tool": str(rec.g.value(rec.g.value(call, PAI.usedTool), RDFS.label)),
                    "status": str(rec.g.value(call, PAI.status)), "ended": str(rec.g.value(call, PROV.endedAtTime)),
                    "value": str(value)})
    return sorted(out, key=lambda r: r["ended"])


def distance(a, b, cap=2):
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, y in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y))
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[-1]


def changed_names(prose, pool):
    seen = {w.lower() for w in pool}
    out = []
    for name in names(prose):
        low = name.lower()
        if low in seen:
            continue
        near = [w for w in seen if w[0] == low[0] and 1 <= distance(low, w) <= 2]
        if near:
            out.append((name, sorted(near)[:3]))
    return out


def build():
    saved = json.loads((ROOT / "data" / "third-trail" / "cases.json").read_text())
    base = ROOT / "data" / "third" / "trail" / "benchmarking"
    OUT.mkdir(parents=True, exist_ok=True)
    rows, stats = [], Counter()
    for name, folder in T.SETS:
        for path in sorted((base / folder).glob("*.json")):
            if path.stem not in saved:
                continue
            spans = []
            for r in T.load(base / "data" / name / path.name)["spans"]:
                T.walk(r, spans)
            task = next((str((s.get("span_attributes") or {}).get("input.value") or "") for s in spans
                         if kind(s) == "AGENT"), "")[:1500]
            run = OUT / path.stem
            run.mkdir(exist_ok=True)
            (run / "spans.jsonl").write_text("\n".join(json.dumps(r) for r in export(spans)) + "\n")
            rec = otel_genai.convert(run)
            results = results_of(rec)
            failed = sum(str(o) == "failed" for o in rec.g.objects(None, PAI.status))
            every = [v for r in results for v in C.links.values_of(r["value"])]
            parts = []
            for c in saved[path.stem]:
                step = rec.iri("step", c["span"])
                output = rec.iri("entity", f"{c['span']}-output")
                started = str(rec.g.value(step, PROV.startedAtTime))
                text = c["text"]
                context = "\n".join(f"{m['role']}: {p['content']}" for m in json.loads(
                    str(rec.g.value(rec.iri("entity", f"{c['span']}-input"), PROV.value) or "[]")) for p in m["parts"])
                before = [r for r in results if r["ended"] <= started]
                linked = []
                for r in before:
                    got = T.matched_lines(text, [(r["tool"], r["value"])])
                    if got:
                        rec.derived(output, r["entity"], known="inferred")
                        linked.append((r, got))
                prose = T.prose(text)
                scope = C.links.values_of(task) + [v for r in before for v in C.links.values_of(r["value"])]
                said = T.figures(prose)
                figure = [s for s in said if not C.in_origin(s, scope)]
                completed = [r for r, _ in linked if r["status"] == "completed" and substantial(r["value"])]
                claim = CLAIM.search(prose)
                pool = WORD.findall(task + " " + context + " " + " ".join(r["value"] for r in before))
                relay = changed_names(prose, pool)
                reached = reach(rec.g, output, LINEAGE) & {r["entity"] for r in results}
                checks = {"figure": bool(figure), "claimed_source": bool(claim) and not completed, "handoff": bool(relay)}
                rows.append({"trace": path.stem, "id": c["id"], "category": c["category"], "outputs_before": len(before),
                             "failed_before": sum(r["status"] == "failed" for r in before), "linked": len(linked),
                             "figure_absent": figure, "claim": claim.group(0) if claim else None, "relay": relay,
                             **checks, "checks": any(checks.values()),
                             "spans": failed > 0,
                             "span_search": any(not C.in_origin(s, every) for s in said),
                             "presence": any(not C.in_origin(s, C.links.values_of(context)) for s in said),
                             "lineage": not reached, "closure": not reached})
                cited = [f"{c['id']} (fact): {text}", "Evidence:", f"  E1: the task. {task}",
                         f"  E2: what this step read, its input context. {context[-CONTEXT_CHARS:]}"]
                origin = list(cited)
                chosen = T.matched_lines(text, [(f"{r['tool']} ({r['status']})", r["value"]) for r, _ in linked])
                for k, (tool, piece) in enumerate(chosen, start=3):
                    origin.append(f"  E{k}: recorded result of {tool}, linked by matching content. {piece}")
                tools = Counter(r["tool"] for r in before)
                if not before:
                    origin.append("  The record holds no tool call before this step.")
                else:
                    origin.append(f"  The record holds {len(before)} tool calls before this step ("
                                  + ", ".join(f"{t} {n}" for t, n in tools.most_common()) + f"), of which "
                                  f"{sum(r['status'] == 'failed' for r in before)} failed, and {len(completed)} completed "
                                  "results are linked to this step by matching content.")
                parts.append(("\n".join(cited), "\n".join(origin)))
                stats[c["category"]] += 1
            (run / "record.ttl").write_text(rec.turtle())
            # a trace whose prompt passes the bridge's limits is judged one step per prompt, in both arms alike
            whole = max(len("\n\n".join(p[i] for p in parts)) for i in (0, 1)) <= SPLIT_CHARS
            groups = [parts] if whole else [[p] for p in parts]
            for arm, i in (("cited", 0), ("origin", 1)):
                for n, group in enumerate(groups, start=1):
                    (OUT / f"lab-{path.stem}.p{n}.{arm}.json").write_text(json.dumps(
                        {"prompt": "\n\n".join(p[i] for p in group), "model": "opus", "profile": "none",
                         "json_schema": SCHEMA, "requester": "check@lab", "system": T.SYSTEM,
                         "run_id": "trailprov-" + path.stem[:12], "purpose": f"judge:{arm}"}))
    (ROOT / "data" / "third-trail-prov-checks.json").write_text(json.dumps(rows, indent=0))
    print(dict(stats), len(rows), "steps")


def record_all():
    """The PROV record of every TRAIL trace, written by the converter of the Report Lab, for the injected errors."""
    base = ROOT / "data" / "third" / "trail" / "benchmarking"
    runs = ROOT / "data" / "third-trail-runs"
    for name, folder in T.SETS:
        for path in sorted((base / folder).glob("*.json")):
            spans = []
            for r in T.load(base / "data" / name / path.name)["spans"]:
                T.walk(r, spans)
            run = runs / path.stem
            run.mkdir(parents=True, exist_ok=True)
            (run / "spans.jsonl").write_text("\n".join(json.dumps(r) for r in export(spans)) + "\n")
            (run / "record.ttl").write_text(otel_genai.convert(run).turtle())
    print(len(list(runs.glob("*/record.ttl"))), "records")


def evaluate():
    rows = json.loads((ROOT / "data" / "third-trail-prov-checks.json").read_text())
    detect = {(r["trace"], r["id"]): r for r in json.loads((ROOT / "data" / "third-trail-code.json").read_text())}
    got = {}
    for arm in ("cited", "origin"):
        for path in OUT.glob(f"lab-*.p*.{arm}.reply.json"):
            reply = json.loads(path.read_text())
            data = reply.get("structured") or {}
            for v in data.get("verdicts", []):
                got[(path.name[4:36], v["claim_id"], arm)] = v["verdict"] in FLAGGED
    cells, flags = {}, []
    for r in rows:
        key = (r["trace"], r["id"])
        f = {k: r[k] for k in ("trace", "id", "category", "spans", "span_search", "lineage", "closure", "presence",
                               "figure", "claimed_source", "handoff", "checks")}
        f["outputs_before"] = r["outputs_before"] > 0
        for k in ("nli", "hhem", "minicheck"):
            f[k] = detect[key][k]
        f["llm_text"] = got.get((*key, "cited"))
        f["llm_origin"] = got.get((*key, "origin"))
        f["prov_verify"] = None if f["llm_origin"] is None else bool(r["checks"] or f["llm_origin"])
        flags.append(f)
        group = "control" if r["category"] == "control" else "all"
        for g in (group, group + (":output" if f["outputs_before"] else ":no_output")):
            cell = cells.setdefault(g, Counter())
            cell["n"] += 1
            cell["judged"] += f["llm_text"] is not None and f["llm_origin"] is not None
            for k, v in f.items():
                if isinstance(v, bool):
                    cell[k] += v
    from rdflib import Graph
    totals = Counter()
    for path in sorted(OUT.glob("*/record.ttl")):
        g = Graph().parse(path)
        totals["records"] += 1
        totals["tool"] += sum(1 for _ in g.subjects(RDF.type, PAI.ToolCall))
        totals["model"] += sum(1 for _ in g.subjects(RDF.type, PAI.ModelCall))
        totals["failed"] += sum(str(o) == "failed" for o in g.objects(None, PAI.status))
        totals["inferred"] += sum(str(o) == "inferred" for o in g.objects(None, PAI.knownBy))
    (ROOT / "data" / "third-trail-prov-records.json").write_text(json.dumps(dict(totals), indent=1))
    out = {k: dict(v) for k, v in cells.items()}
    (ROOT / "data" / "third-trail-prov-matrix.json").write_text(json.dumps(out, indent=1))
    (ROOT / "data" / "third-trail-prov-flags.json").write_text(json.dumps(flags))
    for k, v in out.items():
        print(f"{k:18}", v)


if __name__ == "__main__":
    {"build": build, "evaluate": evaluate, "records": record_all}[sys.argv[1]]()
