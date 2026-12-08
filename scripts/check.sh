#!/usr/bin/env bash
# scripts/check.sh — the repo's entire verification loop in one command.
# Run after ANY code change; a change is not done until this passes.
#   1. byte-compiles every tracked .py (catches syntax errors anywhere in the
#      3600-line live_dashboard.py, including inside rarely-hit branches)
#   2. imports every live module (catches import-time breakage; module imports
#      are side-effect-free by design — replayer.py depends on that)
#   3. runs the unit tests (test_asos_temp.py — ASOS rolling-5-min settlement
#      semantics; plain python, no pytest in this repo)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
PYTHON="${PYTHON:-python3}"
export PYTHONPATH="$PWD/scripts${PYTHONPATH:+:$PYTHONPATH}"

echo "[1/3] byte-compile all repository Python files"
# Use the working tree rather than Git's index so a staged or unstaged directory
# reorganization is verified before it is committed. Runtime data is excluded.
find . -type f -name '*.py' -not -path './.git/*' -not -path './data/*' \
  -not -path './.venv/*' -not -path './venv/*' -print0 | xargs -0 "$PYTHON" -m py_compile
echo "      OK"

echo "[2/3] import the live modules"
# NOT in this list: peak_robustness.py (hits a running dashboard's API at import
# time — it is a standalone script, never import it from library code).
"$PYTHON" -c "import live_dashboard, collector, replayer, forecast, dashboard, \
asos_temp, fetch_madis, fetch_metar, fetch_ensemble, kalshi_auth"
echo "      OK"

echo "[3/3] unit tests (test_asos_temp.py)"
"$PYTHON" scripts/test_asos_temp.py

echo "ALL CHECKS PASSED"
