#!/usr/bin/env bash
# Runs one test case: bash tests/run.sh TC_S1_1
# The cases are in run_case.py. The last line printed is "PASS <case>" or "FAIL <case>: <why>".
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" || exit 1
exec python3 "$here/run_case.py" "$@"
