import json
import sys
from collections import Counter
from pathlib import Path

from rdflib import Graph, Namespace, URIRef

sys.path.insert(0, str(Path(__file__).resolve().parent))
from inference import published

PROV = Namespace("http://www.w3.org/ns/prov#")


def main(dest):
    tally = Counter()
    for d, _ in published():
        g = Graph().parse(d / "merged.ttl")
        known = [p for p in g.predicates() if str(p).endswith("knownBy")]
        for p in set(known):
            for o in g.objects(None, p):
                tally[str(o)] += 1
        tally["used"] += len(set(g.subject_objects(PROV.used)))
        tally["generated"] += len(set(g.subject_objects(PROV.wasGeneratedBy)))
        tally["records"] += 1
    Path(dest).write_text(json.dumps(dict(tally), indent=1))
    print(dict(tally))


if __name__ == "__main__":
    main(sys.argv[1])
