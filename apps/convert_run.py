import sys

from provvoc import pipeline
from provvoc.converters import langgraph

pipeline.register("langgraph", langgraph.convert)
pipeline.main(*sys.argv[1:])
