"""What code finds for standard and non-standard symbols, before any model chooses.

Usage: python -m shared.check_instruments [SYMBOL ...]
"""

import json
import sys

from shared import data

SYMBOLS = ["AAPL", "ETH", "BTC", "ETH-USD", "SPY", "GC=F", "^GSPC", "EURUSD=X", "7203.T", "BRK-B", "JPM", "SPCX"]

if __name__ == "__main__":
    for sym in sys.argv[1:] or SYMBOLS:
        c = data.candidates(sym)
        print(json.dumps({"ticker": sym, "sec": c["sec"] and c["sec"]["name"],
                          "instruments": [(i["symbol"], i["name"], i["asset_class"], i["same_entity_as_sec"])
                                          for i in c["instruments"][:6]]}))
    assert data.same_entity("Apple Inc.", "APPLE INC")
    assert data.same_entity("JPMorgan Chase & Co.", "JPMORGAN CHASE & CO")
    assert not data.same_entity("Grayscale Ethereum Mini Trust ETF", "Ethan Allen Interiors Inc.")
    print("same_entity checks pass")
