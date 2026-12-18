import json
import os
import sys
from collections import Counter
from pathlib import Path

import torch
from transformers import AutoModelForSeq2SeqLM, AutoModelForSequenceClassification, AutoTokenizer

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import cases as C
import infer_links as links
import systems
from judge import FLAGGED
from params import MINICHECK_THRESHOLD

ROWS = {("writer", "digit"): "writer_number", ("writer", "wrong"): "writer_number", ("writer", "unit"): "writer_number",
        ("writer", "direction"): "writer_direction", ("analyst", "digit"): "analyst_number",
        ("analyst", "wrong"): "analyst_number", ("analyst", "unit"): "analyst_number",
        ("analyst", "direction"): "analyst_direction", ("none", "control"): "control"}


def local(case, run):
    quantities = C.quantities(case["sentence"])
    texts = C.passages(case["evidence"])
    figures = [(s, p, e["agent"]) for e in case["evidence"] for s, p in C.quantities(e["text"])]
    every = [v for rows in run["origins"].values() for text in rows for v in links.values_of(text)]
    scope = {agent: [v for text in rows for v in links.values_of(text)] for agent, rows in run["origins"].items()}
    presence = search = figure = handoff = False
    for said, parsed in quantities:
        matched = [(s, agent) for s, p, agent in figures if C.agree(said, parsed, s, p)]
        presence |= not matched
        search |= not C.in_origin(said, every)
        if said in case.get("skip", ()):
            continue
        figure |= not matched
        handoff |= bool(matched) and not any(C.in_origin(s, scope.get(agent, [])) for s, agent in matched)
    return {"presence": presence, "span_search": search, "checks": figure or handoff, "doc": ["\n".join(texts)]}


def detectors(pairs):
    torch.set_num_threads(int(os.environ.get("EVAL_THREADS", "1")))
    out = {}
    tok = AutoTokenizer.from_pretrained("cross-encoder/nli-deberta-v3-base")
    model = AutoModelForSequenceClassification.from_pretrained("cross-encoder/nli-deberta-v3-base").eval()
    entail = {v.lower(): k for k, v in model.config.id2label.items()}["entailment"]
    scores = []
    for i, (doc, claim) in enumerate(pairs):
        if i % 200 == 0:
            print("nli", i, "of", len(pairs), flush=True)
        x = tok(doc, claim, truncation="only_first", max_length=512, return_tensors="pt")
        with torch.no_grad():
            scores.append(torch.softmax(model(**x).logits, -1)[0, entail].item())
    out["nli"] = scores
    model = AutoModelForSequenceClassification.from_pretrained("vectara/hallucination_evaluation_model", trust_remote_code=True).eval()
    scores = []
    for i in range(0, len(pairs), 8):
        if i % 200 == 0:
            print("hhem", i, "of", len(pairs), flush=True)
        with torch.no_grad():
            scores += [float(s) for s in model.predict(pairs[i:i + 8])]
    out["hhem"] = scores
    tok = AutoTokenizer.from_pretrained("lytang/MiniCheck-Flan-T5-Large")
    model = AutoModelForSeq2SeqLM.from_pretrained("lytang/MiniCheck-Flan-T5-Large").eval()
    start = torch.tensor([[model.config.decoder_start_token_id]])
    scores = []
    for i, (doc, claim) in enumerate(pairs):
        if i % 200 == 0:
            print("minicheck", i, "of", len(pairs), flush=True)
        x = tok("predict: " + doc + tok.eos_token + claim, truncation=True, max_length=512, return_tensors="pt")
        with torch.no_grad():
            scores.append(torch.softmax(model(**x, decoder_input_ids=start).logits[0, 0, [3, 209]], -1)[1].item())
    out["minicheck"] = scores
    return out


def verdicts(folder, run, arm):
    got = {}
    for path in sorted(folder.glob(f"lab-{run}.p*.{arm}.reply.json")):
        reply = json.loads(path.read_text())
        data = reply.get("structured") or reply.get("text") or {}
        if isinstance(data, str):
            data = json.loads(data[data.index("{"): data.rindex("}") + 1])
        got.update({v["claim_id"]: v["verdict"] in FLAGGED for v in data.get("verdicts", [])})
    return got


def main(system, declared=False):
    label = f"third-{system}-declared" if declared else f"third-{system}"
    folder = ROOT / "data" / label
    saved = json.loads((folder / "cases.json").read_text())
    rows, run_failed = [], {}
    for name, cases in saved.items():
        run = systems.LOAD[system](systems.RUNS[system] / name)
        run_failed[name] = run["failed"]
        text, origin = verdicts(folder, name, "text"), verdicts(folder, name, "provenance")
        for case in cases:
            rows.append({"run": name, "id": case["id"], "row": ROWS[(case["place"], case["kind"])], **local(case, run),
                         "claim": case["sentence"], "llm_text": text.get(case["id"]), "llm_origin": origin.get(case["id"])})
    # the detectors are deterministic: a case whose sentence and cited text are unchanged keeps its earlier flags
    earlier = {}
    if os.environ.get("REUSE_CASES") and os.environ.get("REUSE_FLAGS"):
        old_cases = json.loads(Path(os.environ["REUSE_CASES"]).read_text())
        old_flags = {(f["run"], f["id"]): f for f in json.loads(Path(os.environ["REUSE_FLAGS"]).read_text())}
        for name, cases in old_cases.items():
            for case in cases:
                f = old_flags.get((name, case["id"]))
                if f is not None:
                    earlier[(case["sentence"], "\n".join(C.passages(case["evidence"])))] = f
    reused = [earlier.get((r["claim"], r["doc"][0])) for r in rows]
    todo = [r for r, f in zip(rows, reused) if f is None]
    print(len(rows) - len(todo), "cases reuse their detector flags,", len(todo), "scored", flush=True)
    pairs = [(doc, r["claim"]) for r in todo for doc in r["doc"]]
    flat, scores, at = detectors(pairs) if pairs else {"nli": [], "hhem": [], "minicheck": []}, {"nli": [], "hhem": [], "minicheck": []}, 0
    fresh = {}
    for r in todo:
        fresh[id(r)] = {k: max(flat[k][at:at + len(r["doc"])]) for k in scores}
        at += len(r["doc"])
    for r, f in zip(rows, reused):
        for k in scores:
            if f is None:
                scores[k].append(fresh[id(r)][k])
            else:
                below = {"nli": 0.5, "hhem": 0.5, "minicheck": MINICHECK_THRESHOLD}[k]
                scores[k].append(below - 1 if f[k] else below + 1)
    cells, flat_rows = {}, []
    for i, r in enumerate(rows):
        flags = {"spans": run_failed[r["run"]] > 0, "span_search": r["span_search"], "closure": False, "lineage": False,
                 "presence": r["presence"], "nli": scores["nli"][i] < 0.5, "hhem": scores["hhem"][i] < 0.5,
                 "minicheck": scores["minicheck"][i] < MINICHECK_THRESHOLD, "llm_text": bool(r["llm_text"]),
                 "checks": r["checks"], "llm_origin": bool(r["llm_origin"]),
                 "prov_verify": bool(r["checks"] or r["llm_origin"])}
        flat_rows.append({"run": r["run"], "id": r["id"], "row": r["row"], **{k: bool(v) for k, v in flags.items()}})
        for key in {r["row"], "control" if r["row"] == "control" else "all"}:
            cell = cells.setdefault(key, Counter())
            cell["n"] += 1
            cell["judged"] += r["llm_text"] is not None
            for column, hit in flags.items():
                cell[column] += bool(hit)
    out = {k: dict(v) for k, v in cells.items()}
    (ROOT / "data" / f"{label}-matrix.json").write_text(json.dumps(out, indent=1))
    (ROOT / "data" / f"{label}-flags.json").write_text(json.dumps(flat_rows))
    for key, cell in out.items():
        print(f"{key:18}", cell)


if __name__ == "__main__":
    main(sys.argv[1], "--declared" in sys.argv)
