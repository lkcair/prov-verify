"""Impact across runs: a document several runs read lives on every site holding one of them; asking what depends on it
goes to those sites only and returns the dependents of every run (here, the published reports that rest on it).

Usage: python -m provdist.check_impact   (inside labterminal-lab-prov)
"""

import json
from collections import Counter

from provdist.service import svc

if __name__ == "__main__":
    held = Counter()
    for site in svc.gold.sites.values():
        for iri in site.ids:
            if iri.startswith("https://www.sec.gov/Archives/"):
                held[iri] += 1
    shared = [iri for iri, n in held.most_common() if n > 1] or [iri for iri, _ in held.most_common(1)]
    for iri in shared[:3]:
        out = svc.gold.impact(iri)
        runs = Counter(r for _, r in out["dependents"] if r)
        effects = [d for d, _ in out["dependents"] if d.endswith("-effect")]
        print(json.dumps({"document": iri, "sites": out["sites"], "dependents": len(out["dependents"]),
                          "runs": dict(runs), "published_reports": len(effects)}))
