"""The instrument resolver on standard and non-standard symbols, with and without a person's note: what code found,
what the model chose, and what code corrected. The same prompt, schema, and checks as the workflow's instrument node.

Usage: python -m adk.check_instrument [SYMBOL[|note] ...]
"""

import json
import sys

from common import bridge, providers
from shared import data
from .workflow import RESOLVER_SYSTEM, Instrument, instrument_prompt, settle_instrument, widen

CASES = ["ETH", "ETH|the cryptocurrency, not the fund", "BTC", "AAPL", "SPY", "GC=F", "^GSPC", "EURUSD=X", "7203.T",
         "BRK-B", "JPM", "SPCX", "ETH|Ethan Allen the furniture company"]

if __name__ == "__main__":
    model = providers.model_for("claude-cli", "coordinator")
    for case in sys.argv[1:] or CASES:
        sym, _, note = case.partition("|")
        found = data.candidates(sym)
        if note:
            found = data.search_candidates(note, found)
        out = None
        if found["instruments"]:
            reply = bridge.complete(instrument_prompt(sym, found, None, note or None), system=RESOLVER_SYSTEM,
                                    model=model, schema=Instrument.model_json_schema(), requester="check@lab",
                                    run_id="check-instrument")
            out = reply.get("structured") or json.loads(reply.get("text") or "{}")
            if out.get("search_for"):
                found = widen(found, out["search_for"])
                reply = bridge.complete(instrument_prompt(sym, found, None, note or None), system=RESOLVER_SYSTEM,
                                        model=model, schema=Instrument.model_json_schema(), requester="check@lab",
                                        run_id="check-instrument")
                out = {**(reply.get("structured") or json.loads(reply.get("text") or "{}")), "searched": out["search_for"]}
        subject, checks = settle_instrument(out, found, sym)
        print(json.dumps({"typed": sym, "note": note or None, "searched": (out or {}).get("searched"),
                          "chose": (out or {}).get("symbol"),
                          "subject": f"{subject['name']} ({subject['asset_class']}, {subject['symbol'] or 'no symbol'})",
                          "sec": subject["sec_name"], "alternatives": subject["alternatives"], "code_corrected": checks,
                          "reason": ((out or {}).get("reason") or "")[:160]}))
