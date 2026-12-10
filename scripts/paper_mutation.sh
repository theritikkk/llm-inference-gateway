#!/usr/bin/env bash
# Phase 1: mutation testing of src/gateway/cache/ and src/gateway/router.py.
# Writes the mutation score and the surviving mutants (with diffs).
#   bash scripts/paper_mutation.sh
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${OUT:-bench/results/paper/mutation}"
mkdir -p "$OUT"
PYTHONPATH=src:. .venv/bin/python -c "from bench.paper import meta; meta.write(__import__('pathlib').Path('$OUT'), meta.collect(phase='mutation', seed=0, config={'paths': ['src/gateway/cache/', 'src/gateway/router.py']}))"
rm -rf mutants
s=$(date +%s)
PYTHONPATH=src:. .venv/bin/mutmut run --max-children "${JOBS:-6}" 2>&1 | tail -n 5 | tee "$OUT/run_tail.txt" || true
echo "wall_s=$(( $(date +%s)-s ))" >>"$OUT/run_tail.txt"
.venv/bin/mutmut results --all true >"$OUT/results_all.txt" 2>&1 || true
PYTHONPATH=src:. .venv/bin/python -m bench.paper.mutation_report "$OUT"
# A failing baseline (mutmut's clean run) leaves every mutant "not checked":
# that is a harness failure, not a score.
PYTHONPATH=src:. .venv/bin/python -c "import json,sys; s=json.load(open('$OUT/summary.json'))['mutation_score']; sys.exit(0 if s is not None else 'no mutation score: baseline test run failed, see $OUT/run_tail.txt')"
