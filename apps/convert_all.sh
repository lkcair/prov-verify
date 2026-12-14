#!/bin/sh
cd <path>
for d in ../runs/ta-20261208T* ../runs/adk-20261208T*; do
  id=$(basename $d)
  case $id in ta-*) part=langgraph; py=../.venv/bin/python ;; *) part=adk; py=../.venv/bin/python ;; esac
  [ -e $d/$part/record.ttl ] && continue
  [ -e $d/state.json ] || continue
  provvoc_RUNS=<path> $py convert_run.py $id $part > $d/convert.log 2>&1; echo "$id $?"
done
echo finished
