import os
from pathlib import Path

from rdflib import Namespace

# PROV-VOC as the dissertation's code has it (PROV-VOC-Thesis, branch lab-merge), vendored for the lab. This
# file is the deployment's own: a local PROV-O copy, PROV-VOC-Collab as an extension, and RUNS from the environment.
ROOT = Path(__file__).resolve().parent
ONTOLOGY = ROOT / "ontology" / "prov-voc.ttl"
SHAPES = ROOT / "ontology" / "prov-voc-shapes.ttl"
# vocabularies a deployment adds beside PROV-VOC, such as PROV-VOC-Collab for authorization and approval
EXTENSIONS = tuple(sorted(str(p) for p in (ROOT / "ontology" / "extensions").glob("*") if p.suffix in (".owl", ".ttl")))
PROVO = str(ROOT / "ontology" / "prov-o.ttl")
RUNS = Path(os.environ.get("provvoc_RUNS", "/data/runs"))
QUERIES = ROOT / "queries" / "questions.rq"

PAI = Namespace("https://w3id.org/prov-voc#")
PROV = Namespace("http://www.w3.org/ns/prov#")
COL = Namespace("https://w3id.org/prov-voc-collab#")
RUN = "https://w3id.org/prov-voc/run/"
