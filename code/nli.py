import json
import sys
from pathlib import Path

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from figures import load
from upstream import doc_of

MODEL = "cross-encoder/nli-deberta-v3-base"


def main(dest, name="judge-u"):
    torch.set_num_threads(4)
    tok = AutoTokenizer.from_pretrained(MODEL)
    model = AutoModelForSequenceClassification.from_pretrained(MODEL).eval()
    entail = {v.lower(): k for k, v in model.config.id2label.items()}["entailment"]
    out = {}
    for run, cases in json.loads((ROOT / "data" / name / "cases.json").read_text()).items():
        evidence = load(run)[1]
        for c in cases:
            ev = {**evidence, **(c.get("changed") or {})}
            x = tok(doc_of(c["claim"], ev), c["claim"]["text"], truncation="only_first", max_length=512, return_tensors="pt")
            with torch.no_grad():
                p = torch.softmax(model(**x).logits, -1)[0, entail].item()
            out[f"{run}|{c['id']}"] = round(p, 4)
        print(run, len(out), flush=True)
    Path(dest).write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
