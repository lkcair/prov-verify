import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import infer_links as links
import systems
from direction import ANT, quantified
from figures import reformat
from judge import PROVENANCE, SCHEMA
from params import WRONG_FACTOR
from vendor import report_figure as fig

PER_CELL = 6
SWAP = {"B": "M", "M": "B", "billion": "million", "million": "billion", "T": "B", "trillion": "billion"}
WORD = re.compile(r"[a-z]{4,}")
STOP = set("with from that this were have about above below after before their there which would could should into over under than then they them also only".split())
SHARED = 1
PER_FIGURE = 3
DIGITS = 3


def units(text):
    out = []
    for line in (text or "").splitlines():
        line = re.sub(r"[*#>`]", "", line).strip()
        if not line:
            continue
        if line.startswith("|"):
            out.append(line)
            continue
        out += [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z$(])", line) if s.strip()]
    return out


LABEL = re.compile(r"(?:Section|Form|Rule|Article|Item|Part|No\.|#)\s*$", re.I)


URL = re.compile(r"(?:https?://|www\.)\S+")


def quantities(text):
    """The figures that a text states; a web address is blanked, since its digits identify a page."""
    text = URL.sub(lambda m: " " * len(m.group(0)), text or "")
    out, at = [], 0
    for said, p in links.figures(text):
        start = text.find(said, at)
        at = start + len(said) if start >= 0 else at
        plain = not re.search(r"[%$.,]|[A-Za-z]", said)
        if plain and len(re.sub(r"\D", "", said)) < 3:
            continue
        if plain and re.fullmatch(r"(?:19|20)\d\d", said.strip()):
            continue
        if plain and start >= 0 and LABEL.search(text[max(0, start - 12):start]):
            continue
        out.append((said, p))
    return out


def value(parsed):
    return float(parsed[0]) * parsed[2]


def in_origin(said, scope):
    parsed = fig.parse_figure(said)
    if len(re.sub(r"\D", "", said).lstrip("0")) < DIGITS:
        return False
    if any(links.same(v, parsed) for v in scope):
        return True
    plain = parsed[2] == 1 and not re.search(r"[%x]", said) and len(re.sub(r"\D", "", said)) >= 4
    return plain and any(links.same(v / s, parsed) for v in scope for s in links.SCALES[1:])


def agree(said, parsed, other, other_parsed):
    return ("%" in said) == ("%" in other) and (said.rstrip().endswith("x")) == (other.rstrip().endswith("x")) \
        and links.same(value(other_parsed), parsed)


def tags_of(raw):
    out = []
    for said, _ in quantities(raw):
        at = raw.find(said)
        m = re.match(r"\s*\[(tool|report|computed)\]", raw[at + len(said):]) if at >= 0 else None
        out.append(m.group(1) if m else None)
        raw = raw[at + len(said):] if at >= 0 else raw
    return out


def bind(sentence, reports, origins, tags=None):
    words = set(WORD.findall(sentence.lower()))
    evidence, skip = [], []
    found = quantities(sentence)
    if tags is not None and len(tags) != len(found):
        return None
    for n, (said, parsed) in enumerate(found):
        if tags is not None and tags[n] != "report":
            skip.append(said)
            continue
        best = None
        for name, report in reports.items():
            scope = [v for text in origins.get(report["agent"], []) for v in links.values_of(text)]
            for passage in report["units"]:
                hits = [(s, p) for s, p in quantities(passage) if agree(said, parsed, s, p) and in_origin(s, scope)]
                if not hits:
                    continue
                score = len(words & set(WORD.findall(passage.lower())) - STOP)
                if score >= (0 if tags is not None else SHARED) and (best is None or score > best[0]):
                    best = (score, name, passage, hits[0])
        if best is None:
            return None
        evidence.append({"report": best[1], "agent": reports[best[1]]["agent"], "text": best[2], "figure": best[3][0],
                         "said": said})
    return (evidence, skip) if evidence else None


def excerpts(evidence, origins):
    out = []
    for e in evidence:
        parsed = fig.parse_figure(e["figure"])
        others = [p for _, p in quantities(e["text"])]
        words = set(WORD.findall(e["text"].lower())) - STOP
        ranked = []
        for text in origins.get(e["agent"], []):
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            head = next((line for line in lines if re.search(r"[A-Za-z]{3}", line)), "")
            for line in lines:
                values = links.values_of(line)
                if parsed and links.match(parsed, values):
                    digits = re.sub(r"[^\d.]", "", e["figure"]).strip(".")
                    score = (2 * sum(bool(links.match(p, values)) for p in others) + 3 * (digits in line.replace(",", ""))
                             + (len(values) <= 3) + len(words & set(WORD.findall((head + " " + line).lower()))))
                    ranked.append((score, (head[:200] + " / " if head and head != line else "") + line[:300]))
        for _, line in sorted(ranked, key=lambda r: -r[0])[:PER_FIGURE]:
            if line not in out:
                out.append(line)
    return out[:8]


def change(said, kind):
    parsed = fig.parse_figure(said)
    if parsed is None:
        return None
    n, decimals, _ = parsed
    if kind == "digit":
        return reformat(said, float(n) + 10 ** -decimals)
    if kind == "wrong":
        return reformat(said, float(n) * WRONG_FACTOR)
    m = fig.FIGURE.search(said)
    unit = m.group(3) or ""
    return said[:m.start(3)] + SWAP[unit] + said[m.end(3):] if unit in SWAP else None


def altered(sentence, evidence, kind, place, scope):
    if kind == "direction":
        word = next((w for w in ANT if quantified(sentence, w) and any(re.search(rf"\b{w}\b", e["text"]) for e in evidence)), None)
        if not word:
            return None
        swap = lambda t: re.sub(rf"\b{word}\b", ANT[word], t)
        return swap(sentence), [{**e, "text": swap(e["text"]) if place == "analyst" else e["text"]} for e in evidence]
    target = evidence[0]
    if place == "writer":
        new = change(target["said"], kind)
        if not new or new == target["said"]:
            return None
        parsed = fig.parse_figure(new)
        if in_origin(new, scope) or any(agree(new, parsed, s_, p) for e in evidence for s_, p in quantities(e["text"])):
            return None
        return sentence.replace(target["said"], new, 1), evidence
    new_figure = change(target["figure"], kind)
    if not new_figure or new_figure == target["figure"]:
        return None
    new_parsed, old = fig.parse_figure(new_figure), fig.parse_figure(target["said"])
    if kind == "unit":
        new_said = change(target["said"], kind)
    else:
        new_said = reformat(target["said"], value(new_parsed) / old[2])
    if not new_said or new_said == target["said"] or in_origin(new_said, scope) or in_origin(new_figure, scope):
        return None
    if not agree(new_said, fig.parse_figure(new_said), new_figure, new_parsed):
        return None
    changed = [{**e, "text": e["text"].replace(target["figure"], new_figure, 1)} if e is target else e for e in evidence]
    return sentence.replace(target["said"], new_said, 1), changed


def passages(evidence):
    out = []
    for e in evidence:
        if e["text"] not in out:
            out.append(e["text"])
    return out


def case_text(cid, sentence, evidence, origin):
    lines = [f"{cid} (fact): {sentence}", "Cited evidence:"]
    for n, text in enumerate(passages(evidence), start=1):
        lines.append(f"  E{n}: {text} (source: report of the {evidence[0]['agent']})")
    if origin is not None:
        lines.append("    origin: " + (" / ".join(origin) if origin else "no recorded tool output states these values"))
    return "\n".join(lines)


def build(system, only=(), declared=False):
    from vendor.report_figure import VERIFIER_SYSTEM
    out = ROOT / "data" / (f"third-{system}-declared" if declared else f"third-{system}")
    out.mkdir(parents=True, exist_ok=True)
    rnd, saved, tally = random.Random(20261208), {}, Counter()
    for run_dir in sorted(systems.RUNS[system].glob(systems.PREFIX[system] + "*")):
        if not (run_dir / systems.MARKER[system]).exists() or (only and run_dir.name not in only):
            continue
        if (run_dir / "declared").exists() != declared:
            continue
        run = systems.LOAD[system](run_dir)
        reports = {k: {**r, "units": units(r["text"])} for k, r in run["reports"].items()}
        pool, seen, skips = [], set(), {}
        for name, text in run["raw"].items():
            for raw in units(text):
                sentence = systems.clean(raw)
                tally["numeric_sentences"] += bool(quantities(sentence)) and not sentence.startswith("|")
                if sentence.startswith("|") or not 40 <= len(sentence) <= 400 or sentence in seen or not quantities(sentence):
                    continue
                bound = bind(sentence, reports, run["origins"], tags_of(raw) if declared else None)
                if bound:
                    seen.add(sentence)
                    skips[sentence] = bound[1]
                    pool.append((name, sentence, bound[0]))
        tally["bound_sentences"] += len(pool)
        rnd.shuffle(pool)
        cases = [("control", "none", s, e, e, skips[s]) for _, s, e in pool]
        for place in ("writer", "analyst"):
            for kind in ("digit", "wrong", "unit", "direction"):
                made = 0
                for _, sentence, evidence in pool:
                    scope = [v for e in evidence for text in run["origins"].get(e["agent"], []) for v in links.values_of(text)]
                    new = altered(sentence, evidence, kind, place, scope)
                    if new and made < PER_CELL:
                        made += 1
                        cases.append((kind, place, new[0], new[1], evidence, skips[sentence]))
        rnd.shuffle(cases)
        numbered = [{"id": f"X{n}", "kind": kind, "place": place, "sentence": sentence, "evidence": evidence,
                     "original": [e["text"] for e in true], "origin": excerpts(true, run["origins"]), "skip": skip}
                    for n, (kind, place, sentence, evidence, true, skip) in enumerate(cases, start=1)]
        saved[run_dir.name] = numbered
        if not numbered:
            continue
        tally.update(f"{c['place']}:{c['kind']}" for c in numbered)
        about = f"The texts are about {run['subject']}. A claim whose cited evidence is about another entity is contradicted.\n\n"
        parts = 1
        while True:
            size = -(-len(numbered) // parts)
            chunks = [numbered[i:i + size] for i in range(0, len(numbered), size)]
            bodies = [{arm: about + "\n\n".join(case_text(c["id"], c["sentence"], c["evidence"],
                                                           c["origin"] if arm == "provenance" else None) for c in chunk)
                       for arm in ("text", "provenance")} for chunk in chunks]
            if all(len(b) <= 70000 for body in bodies for b in body.values()):
                break
            parts += 1
        for n, body in enumerate(bodies, start=1):
            for arm, prompt in body.items():
                (out / f"lab-{run_dir.name}.p{n}.{arm}.json").write_text(json.dumps(
                    {"prompt": prompt, "model": "opus", "profile": "none", "json_schema": SCHEMA, "requester": "check@lab",
                     "system": VERIFIER_SYSTEM + (PROVENANCE if arm == "provenance" else ""), "run_id": run_dir.name,
                     "purpose": f"judge:{arm}"}))
    (out / "cases.json").write_text(json.dumps(saved, indent=1))
    (out / "tally.json").write_text(json.dumps({"runs": len(saved), **tally}, indent=1))
    print(system, len(saved), "runs", dict(tally))


if __name__ == "__main__":
    build(sys.argv[1], [a for a in sys.argv[2:] if a != "--declared"], "--declared" in sys.argv)
