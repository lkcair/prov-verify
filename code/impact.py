import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from rdflib import RDFS, Graph

sys.path.insert(0, str(Path(__file__).resolve().parent))
from closure import Terminology, fast_close
from inference import LINEAGE, PAI, PROV, final_claims, published, reach


def docs_of(g, nodes):
    return {str(d) for n in nodes for d in g.objects(n, RDFS.seeAlso)}


def main(dest):
    term = Terminology()
    direct, lineage, inferred = defaultdict(set), defaultdict(set), defaultdict(set)
    sentences = 0
    for d, meta in published():
        g = Graph().parse(d / "merged.ttl")
        closed = fast_close(g, term)
        for c in final_claims(g):
            sentences += 1
            cited = set(g.objects(c, PROV.wasDerivedFrom))
            key = f"{d.name}|{str(c).rsplit('/', 1)[-1]}"
            for doc in docs_of(g, cited):
                direct[doc].add(key)
            for doc in docs_of(g, reach(g, c, LINEAGE)):
                lineage[doc].add(key)
            for doc in docs_of(closed, cited | set(closed.objects(c, PAI.dependsOn))):
                inferred[doc].add(key)
    shared = {doc for doc in inferred if len({k.split("|")[0] for k in inferred[doc]}) > 1}
    pairs_direct = sum(len(direct[doc]) for doc in shared)
    pairs_lineage = sum(len(lineage[doc]) for doc in shared)
    pairs_inferred = sum(len(inferred[doc]) for doc in shared)
    assert all(lineage[doc] <= inferred[doc] for doc in shared), "a traversal reached a sentence that inference did not"
    top = sorted(shared, key=lambda doc: -len(inferred[doc]))[:5]
    out = {"sentences": sentences, "documents": len(inferred), "shared_documents": len(shared),
           "pairs_direct": pairs_direct, "pairs_lineage": pairs_lineage, "pairs_inferred": pairs_inferred,
           "top": [{"doc": doc, "runs": len({k.split('|')[0] for k in inferred[doc]}),
                    "direct": len(direct[doc]), "lineage": len(lineage[doc]), "inferred": len(inferred[doc])} for doc in top]}
    Path(dest).write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
