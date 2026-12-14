#!/bin/sh
cd <path>
while read ticker date; do
  case "$1" in
    ta) .venv/bin/python run_ta.py "$ticker" "$date" market,fundamentals,news >> batch-ta.log 2>&1 ;;
    adk) .venv-adk/bin/python run_adk.py "$ticker" >> batch-adk.log 2>&1 ;;
  esac
done < ${2:-runs.txt}
echo finished >> batch-$1.log
