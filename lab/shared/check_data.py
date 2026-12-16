"""Live check of the data tools. Usage: python -m shared.check_data TICKER"""

import sys

from . import data

if __name__ == "__main__":
    t = sys.argv[1] if len(sys.argv) > 1 else "AAPL"
    for name, fn in (("xbrl", data.xbrl_evidence), ("filings", data.recent_filings), ("altman", data.altman),
                     ("market", data.market)):
        out = fn(t)
        rows = out.get("evidence") or out.get("filings") or []
        print(f"== {name}: {len(rows)} {out.get('error', '')}")
        for r in rows:
            print(f"   {r['title'][:46]:46} {str(r.get('display', ''))[:22]:22} <- {', '.join(r.get('derived_from', [])) or r.get('concept') or r.get('source', '')[:40]}")
