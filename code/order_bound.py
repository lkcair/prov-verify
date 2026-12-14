import json
from datetime import datetime
import sys
from pathlib import Path

from rdflib import RDF, Graph, URIRef

sys.path.insert(0, str(Path(__file__).resolve().parent))
from closure import Terminology, fast_close
from inference import LINEAGE, PAI, PROV, final_claims, published, reach


def ts(t):
    return datetime.fromisoformat(str(t).replace("Z", "+00:00"))


def times(g):
    end = {a: ts(t) for a, t in g.subject_objects(PROV.endedAtTime)}
    start = {a: ts(t) for a, t in g.subject_objects(PROV.startedAtTime)}
    return start, end


def generated_at(g, e, end):
    t = g.value(e, PROV.generatedAtTime)
    if t is not None:
        return ts(t)
    a = g.value(e, PROV.wasGeneratedBy)
    return end.get(a) if a is not None else None


def run(d, term):
    g = Graph().parse(d / "merged.ttl")
    closed = fast_close(g, term)
    nocomm = Graph()
    for t in g.triples((None, None, None)):
        if t[1] not in (PROV.wasInformedBy,) and "informedBy" not in str(t[1]) and "Message" not in str(t[1]):
            nocomm.add(t)
    closed_nc = fast_close(nocomm, term)
    start, end = times(g)
    tool_outputs = {e for e, a in g.subject_objects(PROV.wasGeneratedBy) if (a, RDF.type, PAI.ToolCall) in g}
    pairs = later = timed = later_nc = 0
    added = added_later = 0
    added_sentences = set()
    added_later_sentences = set()
    sentences_with_later = 0
    for c in final_claims(g):
        writer = g.value(c, PROV.wasGeneratedBy)
        ct = end.get(writer) if writer is not None else None
        hit = False
        lineage = reach(g, c, LINEAGE)
        for x in set(closed.objects(c, PAI.dependsOn)) & tool_outputs:
            beyond = x not in lineage
            if beyond:
                added += 1
                added_sentences.add(c)
            if not isinstance(x, URIRef):
                continue
            pairs += 1
            xt = generated_at(g, x, end)
            if ct is None or xt is None:
                continue
            timed += 1
            if xt > ct:
                later += 1
                hit = True
                later_nc += (c, PAI.dependsOn, x) in closed_nc
                if beyond:
                    added_later += 1
                    added_later_sentences.add(c)
        sentences_with_later += hit
    return {"run": d.name, "pairs": pairs, "timed": timed, "later": later, "later_without_communication": later_nc, "sentences_with_later": sentences_with_later,
            "added": added, "added_later": added_later, "added_sentences": len(added_sentences),
            "added_sentences_all_later": len({c for c in added_sentences if c in added_later_sentences})}


def main(dest):
    term = Terminology()
    out = [run(d, term) for d, _ in published()]
    Path(dest).write_text(json.dumps(out, indent=1))
    tot = {k: sum(r[k] for r in out) for k in ("pairs", "timed", "later", "later_without_communication", "sentences_with_later", "added", "added_later", "added_sentences", "added_sentences_all_later")}
    print(tot)


if __name__ == "__main__":
    main(sys.argv[1])
