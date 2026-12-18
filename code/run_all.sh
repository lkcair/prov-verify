#!/bin/sh
set -e
cd "$(dirname "$0")/.."
P=.venv/bin/python

if [ "$1" = "cases" ]; then
  $P code/figures.py data/figures.json
  $P code/levels.py build
  $P code/judge.py build
  JUDGE_DIR=judge-b $P code/judge.py build
  $P code/levels.py handoff
  $P code/levels.py unified
  exit 0
fi

if [ "$1" = "third" ]; then
  for s in tradingagents adk; do
    $P code/third_party/cases.py $s
    $P code/third_party/cases.py $s --declared
    $P code/third_party/own_errors.py $s
  done
  for s in tradingagents adk; do
    EVAL_THREADS=1 $P code/third_party/evaluate.py $s
    EVAL_THREADS=1 $P code/third_party/evaluate.py $s --declared
  done
  $P code/third_party/own_errors.py evaluate
  $P code/third_party/later_numbers.py
  $P code/third_party/trail_prov.py records
  $P code/third_party/cases.py trail-injected
  EVAL_THREADS=1 $P code/third_party/evaluate.py trail-injected
  $P -I code/third_party/trail.py build
  EVAL_THREADS=1 $P -I code/third_party/trail.py code
  $P -I code/third_party/trail.py evaluate
  $P code/third_party/trail_prov.py build
  $P code/third_party/trail_prov.py evaluate
  $P code/third_party/agreement.py
  $P code/third_party/cost.py
  python3 code/gen.py
  exit 0
fi

$P code/census.py data/census.json
$P code/deployment.py data/deployment.json
$P code/figures.py data/figures.json
$P code/proof_sources.py data/proof-sources.json
$P code/inference.py data/inference.json
$P code/impact.py data/impact.json
$P code/link_levels.py data/link-levels.json
$P code/audits.py data/audits.json
$P code/lineage_cost.py data/lineage-cost.json
$P code/order_bound.py data/order-bound.json
$P code/seal.py data/seal.json
$P code/shapes.py data/shapes.json
$P code/faults.py data/faults.json
$P code/marks.py data/marks.json
$P code/levels.py merge data/judge-u
JUDGE_DIR=judge-u $P code/judge.py score
SETS=judge-u $P code/levels.py local data/levels-local.json
$P code/levels.py records data/levels-records.json
$P code/span_search.py data/span-search.json
$P code/nli.py data/nli.json
$P code/hhem.py data/hhem.json
$P code/minicheck_ft5.py data/minicheck-ft5.json
$P code/matrix.py data/matrix.json
$P code/ctrl_flags.py data/ctrl-flags.json
$P code/repeat.py judge-u judge-u-rep data/judge-u-repeat.json
$P code/gen.py
$P code/figs.py
