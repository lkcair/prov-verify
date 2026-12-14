import hashlib
import json
import sys
import time
from pathlib import Path

from rdflib import XSD, Graph, Literal, Namespace, URIRef

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "data" / "runs"
PAI = Namespace("https://w3id.org/prov-voc#")
PROV = Namespace("http://www.w3.org/ns/prov#")
ECHAR = {"\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r", '"': '\\"', "\\": "\\\\"}


def escaped(text):
    out = []
    for ch in text:
        c = ord(ch)
        if ch in ECHAR:
            out.append(ECHAR[ch])
        elif c <= 0x7 or c == 0xB or 0xE <= c <= 0x1F or c == 0x7F or 0xD800 <= c <= 0xDFFF or c in (0xFFFE, 0xFFFF):
            out.append(f"\\u{c:04X}")
        else:
            out.append(ch)
    return "".join(out)


def term(t):
    if isinstance(t, URIRef):
        return f"<{t}>"
    if t.language:
        return f'"{escaped(str(t))}"@{t.language}'
    if t.datatype is None or t.datatype == XSD.string:
        return f'"{escaped(str(t))}"'
    return f'"{escaped(str(t))}"^^<{t.datatype}>'


def digest(g, run):
    base = str(run)[: -len("run")]
    rows = sorted(f"{term(s)} {term(p)} {term(o)} .\n" for s, p, o in g
                  if str(s).startswith(base) and not (s == run and p == PAI.digest))
    return "sha256:" + hashlib.sha256("".join(rows).encode("utf-8")).hexdigest()


def reseal(g, run):
    g.set((run, PAI.digest, Literal(digest(g, run))))
    return str(g.value(run, PAI.digest))


def main(dest):
    chain = [json.loads(x) for x in (RUNS / "chain.jsonl").read_text().splitlines() if x.strip()]
    graphs, rows = {}, []
    t0 = time.perf_counter()
    for i, e in enumerate(chain):
        path = RUNS / e["run"] / e["part"] / "record.ttl"
        row = {"position": i + 1, "run": e["run"], "part": e["part"], "present": path.exists()}
        if path.exists():
            g = Graph().parse(path, format="turtle")
            run = URIRef(e["iri"])
            graphs[i] = (g, run)
            row["intact"] = str(g.value(run, PAI.digest)) == e["digest"] == digest(g, run)
            row["previous_stated"] = str(g.value(run, PAI.previousDigest) or "") or None
        row["linked"] = (chain[i - 1]["digest"] if i else None) == e["previous"]
        rows.append(row)
    verify_seconds = time.perf_counter() - t0
    changed = resealed = removed = inner = 0
    for i, (g, run) in graphs.items():
        values = [(s, o) for s, o in g.subject_objects(PROV.value) if isinstance(o, Literal)]
        if not values:
            continue
        s, o = values[0]
        h = Graph()
        h += g
        h.set((s, PROV.value, Literal(str(o) + " ")))
        changed += digest(h, run) != chain[i]["digest"]
        if i + 1 < len(chain):
            inner += 1
            resealed += reseal(h, run) != chain[i + 1]["previous"]
            removed += (chain[i - 1]["digest"] if i else None) != chain[i + 1]["previous"]
    out = {"length": len(chain), "present": sum(r["present"] for r in rows),
           "intact": sum(bool(r.get("intact")) for r in rows), "linked": sum(r["linked"] for r in rows),
           "not_intact": [r for r in rows if r["present"] and not r.get("intact")],
           "verify_seconds": round(verify_seconds, 2), "changed_detected": changed, "tested": len(graphs),
           "inner": inner, "reseal_detected": resealed, "removal_detected": removed}
    Path(dest).write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "not_intact"}, indent=1))
    print([(r["position"], r["run"], r["part"]) for r in out["not_intact"]])


if __name__ == "__main__":
    main(sys.argv[1])
