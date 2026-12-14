#!/bin/sh
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
T="$(mktemp -d)"
cp -r "$ROOT/code" "$T/"
mkdir -p "$T/data"
for x in "$ROOT"/data/*; do case "$(basename "$x")" in runs|third) ;; *) cp -r "$x" "$T/data/";; esac; done
ln -s "$ROOT/data/runs" "$T/data/runs"
ln -s "$ROOT/.venv" "$T/.venv"
sh "$T/code/run_all.sh" cases > "$T/cases.log" 2>&1
for d in judge-v judge judge-b judge-h judge-u; do
  bad=0
  for f in key.json cases.json $(cd "$ROOT/data/$d" && ls lab-*.json | grep -v reply); do
    cmp -s "$ROOT/data/$d/$f" "$T/data/$d/$f" || bad=$((bad + 1))
  done
  echo "$d differ $bad"
done
rm -rf "$T"
