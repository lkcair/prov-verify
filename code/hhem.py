import json
import sys
from pathlib import Path

import torch
from transformers import AutoModelForSequenceClassification

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from figures import load
from upstream import doc_of

MODEL = "vectara/hallucination_evaluation_model"


def main(dest, name="judge-u"):
    torch.set_num_threads(4)
    model = AutoModelForSequenceClassification.from_pretrained(MODEL, trust_remote_code=True).eval()
    out = {}
    for run, cases in json.loads((ROOT / "data" / name / "cases.json").read_text()).items():
        evidence = load(run)[1]
        pairs, keys = [], []
        for c in cases:
            ev = {**evidence, **(c.get("changed") or {})}
            pairs.append((doc_of(c["claim"], ev), c["claim"]["text"]))
            keys.append(f"{run}|{c['id']}")
        for i in range(0, len(pairs), 8):
            with torch.no_grad():
                scores = model.predict(pairs[i:i + 8])
            for k, s in zip(keys[i:i + 8], scores):
                out[k] = round(float(s), 4)
        print(run, len(out), flush=True)
    Path(dest).write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
