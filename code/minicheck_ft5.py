import json
import sys
from pathlib import Path

import torch
from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from figures import load
from upstream import doc_of

MODEL = "lytang/MiniCheck-Flan-T5-Large"
NO, YES = 3, 209


def main(dest, name="judge-u"):
    torch.set_num_threads(4)
    tok = AutoTokenizer.from_pretrained(MODEL)
    model = AutoModelForSeq2SeqLM.from_pretrained(MODEL).eval()
    start = torch.tensor([[model.config.decoder_start_token_id]])

    def supported(doc, claim):
        x = tok("predict: " + doc + tok.eos_token + claim, truncation=True, max_length=512, return_tensors="pt")
        with torch.no_grad():
            logits = model(**x, decoder_input_ids=start).logits[0, 0, [NO, YES]]
        return torch.softmax(logits, -1)[1].item()

    print("sanity", round(supported("Revenue was $10 billion in 2025.", "Revenue was $10 billion in 2025."), 3),
          round(supported("Revenue was $10 billion in 2025.", "Revenue was $25 billion in 2025."), 3), flush=True)
    out = {}
    for run, cases in json.loads((ROOT / "data" / name / "cases.json").read_text()).items():
        evidence = load(run)[1]
        for c in cases:
            ev = {**evidence, **(c.get("changed") or {})}
            out[f"{run}|{c['id']}"] = round(supported(doc_of(c["claim"], ev), c["claim"]["text"]), 4)
        print(run, len(out), flush=True)
    Path(dest).write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
