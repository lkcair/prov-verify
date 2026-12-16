"""Cases for the figure check (shared.report.figure_check) on the evidence of a recorded run.

Usage: python -m shared.check_figures [RUN_ID]   (default: the AAPL run of 19/10/2026; exits 1 on any wrong outcome)
"""

import json
import sys

from common import runlog
from shared.report import figure_check

RUN = "lab-20261019T120211-85c456"

# (claim id, sentence or None for the run's own, figures, expected outcome, what the case shows)
CASES = [
    ("C4", None, [{"text": "$109.42B", "evidence": "F1"}, {"text": "16.4%", "evidence": "F3"},
                  {"text": "$94.04B", "evidence": "F2"}], "pass", "copied figures, each from its own item"),
    ("C4", None, [{"text": "$109.42B", "evidence": "F2"}, {"text": "16.4%", "evidence": "F3"},
                  {"text": "$94.04B", "evidence": "F2"}], "fail", "right number bound to the wrong item"),
    ("C4", None, [{"text": "$109.42B", "evidence": "F1"}, {"text": "16.4%", "evidence": "F3"}], "fail",
     "a number of the sentence with no figure"),
    ("C7", None, [{"text": "$128.93B", "evidence": "F71"}, {"text": "$466.82B", "evidence": "F64"},
                  {"text": "27.6%", "inputs": ["F71", "F64"]}], "pass", "derived figure recomputed from its inputs"),
    ("C7", None, [{"text": "$128.93B", "evidence": "F71"}, {"text": "$466.82B", "evidence": "F64"},
                  {"text": "27.6%", "inputs": ["F71", "F1"]}], "fail", "an input the claim does not cite"),
    ("C2", None, [{"text": "39.4x", "evidence": "M13"}, {"text": "36.1%", "evidence": "M3"}], "pass", "rounded ratio"),
    ("X1", "Revenue was about $109B.", [{"text": "$109B", "evidence": "F1"}], "pass", "rounding the source allows"),
    ("X2", "Revenue was about $110B.", [{"text": "$110B", "evidence": "F1"}], "fail", "rounding the source does not allow"),
    ("X3", "Revenue went from $109.42B to $94.04B; results are due Oct 28, 2026.",
     [{"text": "$109.42B to $94.04B", "evidence": "F3"}], "pass", "a range, and a month-name date that is no figure"),
    ("X4", "Revenue went from $109.42B to $95.04B.", [{"text": "$109.42B to $95.04B", "evidence": "F3"}], "fail",
     "a range with one wrong end"),
    ("X5", "Market cap was $3.949T, or $3.95 trillion.",
     [{"text": "$3.949T", "evidence": "RX"}, {"text": "$3.95 trillion", "evidence": "RX"}], "pass",
     "trillions in a finding (MSFT, 21/10: failed three drafts before)"),
    ("X6", "NVIDIA filed an 8-K covering items 1.01, 2.03 and 7.01; the 10-Q names H200 and H20 chips.", [], "pass",
     "8-K item numbers and product codes are no figures (NVDA, 21/10)"),
    ("X7", "The Altman Z'' score is in the safe zone.", [{"text": "12.17", "evidence": "S12"}], "fail",
     "a figure the sentence does not contain"),
    ("X8", "Revenue declined 22.6% on Dec. 5, 2026.", [{"text": "22.6%", "evidence": "RY"}], "pass",
     "a word that starts like a month (declined) is no date (MSFT, 21/10)"),
    ("X9", "The close of $339.50 is about 2.5% below the 52-week high of $348.15.",
     [{"text": "$339.50", "evidence": "RZ"}, {"text": "$348.15", "evidence": "RR"},
      {"text": "2.5%", "inputs": ["RZ", "RR"]}], "pass",
     "recomputed from an input whose value is a range (AAPL, 21/10)"),
    ("X10", "Debt of $32.37B exceeded cash of $22.44B by $9.93B.",
     [{"text": "$32.37B", "evidence": "RD"}, {"text": "$22.44B", "evidence": "RC"},
      {"text": "$9.93B", "inputs": ["RD", "RC"]}], "fail",
     "a difference of rounded displays: 32.366B minus 22.443B is 9.92B (NVDA, 21/10)"),
]


def main(run):
    evidence, claims = {}, {}
    for line in open(runlog.RUNS / run / "adk" / "events.jsonl"):
        row = json.loads(line)
        if row.get("kind") != "event":
            continue
        delta = ((row["event"].get("actions") or {}).get("state_delta")) or {}
        for g in delta.get("lab_evidence") or []:
            for item in g["items"]:
                evidence[item["id"]] = item
        if "lab_claims" in delta:
            claims = {c["id"]: c for c in delta["lab_claims"]["claims"]}
    # items as the other runs recorded them, for cases this run's evidence does not hold
    evidence.update({e["id"]: e for e in [
        {"id": "RX", "kind": "web", "statement": "Yahoo Finance shows a market cap of $3.949T and a trailing P/E of 29.63."},
        {"id": "RY", "kind": "computed", "value": -22.63, "unit": "%", "statement": "Long-term debt changed -22.6%."},
        {"id": "RZ", "kind": "market", "value": 339.5, "unit": "USD/shares", "statement": "AAPL closed at $339.50."},
        {"id": "RR", "kind": "market", "value": [243.42, 348.15], "unit": "USD",
         "statement": "AAPL's 52-week range was $243.42 to $348.15."},
        {"id": "RD", "kind": "filing", "value": 32366000000, "unit": "USD", "statement": "Long-term debt was $32.37B."},
        {"id": "RC", "kind": "filing", "value": 22443000000, "unit": "USD", "statement": "Cash was $22.44B."}]})
    bad = 0
    for cid, text, figures, want, what in CASES:
        base = claims.get(cid) or {"id": cid, "evidence": sorted({f.get("evidence") for f in figures} - {None, ""})}
        claim = {**base, "text": text or base.get("text", ""), "figures": figures}
        out = figure_check(claim, list(evidence.values()))
        good = out["outcome"] == want
        bad += not good
        print(f"{'ok ' if good else 'BAD'} {what}: {out['outcome']} | {out['reason']}")
    print(f"{len(CASES) - bad} of {len(CASES)} cases as expected")
    return bad


if __name__ == "__main__":
    sys.exit(1 if main(sys.argv[1] if len(sys.argv) > 1 else RUN) else 0)
