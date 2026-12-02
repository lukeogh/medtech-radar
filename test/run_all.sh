#!/usr/bin/env bash
# MedTech Radar acceptance suite. Runs the test runners in order against one
# throwaway database path. Works in Git Bash on Windows and in plain bash on
# Linux. Exits non-zero if any runner fails.
#
# Usage:  bash test/run_all.sh

set -u

# Resolve the Python interpreter. Prefer python3, fall back to python.
# A candidate must actually run. The Windows Store ships a fake python3
# alias that prints an install nag and exits non-zero, so probe each one.
PY=""
for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 \
            && "$candidate" -c "import sys" >/dev/null 2>&1; then
        PY="$candidate"
        break
    fi
done
if [ -z "$PY" ]; then
    echo "ERROR: no working python3 or python on PATH" >&2
    exit 1
fi

# cd to the repo root, one level up from this script.
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
cd "$SCRIPT_DIR/.." || exit 1

TEST_DB="test/test_radar.sqlite"
rm -f "$TEST_DB"

# Mock mode detection, matching the runners. An explicit RADAR_MOCK forces
# mock. Otherwise live only when ANTHROPIC_API_KEY is present in the
# environment or set to a non-empty value in .env.
have_key=0
if [ -n "${ANTHROPIC_API_KEY:-}" ]; then
    have_key=1
elif [ -f .env ] && grep -Eq '^[[:space:]]*ANTHROPIC_API_KEY[[:space:]]*=[[:space:]]*[^[:space:]#]+' .env; then
    have_key=1
fi

if [ -n "${RADAR_MOCK:-}" ]; then
    echo "=========================================================================="
    echo "MOCK MODE - RADAR_MOCK set explicitly, no live API calls this run."
    echo "=========================================================================="
elif [ "$have_key" -eq 0 ]; then
    export RADAR_MOCK=1
    echo "=========================================================================="
    echo "MOCK MODE - no API key found in env or .env"
    echo "Scoring uses the deterministic mocks in test/mocks.py and mocks_signals.py."
    echo "Fill ANTHROPIC_API_KEY in .env and rerun for live validation."
    echo "=========================================================================="
else
    echo "Live mode. ANTHROPIC_API_KEY found, runners will call the real API."
fi

overall=0
results=""

run_one() {
    name="$1"
    script="$2"
    echo
    echo "--------------------------------------------------------------------------"
    echo "RUNNING $name"
    echo "--------------------------------------------------------------------------"
    "$PY" "$script" --db "$TEST_DB"
    status=$?
    if [ "$status" -eq 0 ]; then
        results="$results
PASS  $name"
    else
        results="$results
FAIL  $name (exit $status)"
        overall=1
    fi
}

run_one "unit checks      (test/run_unit_test.py)"    "test/run_unit_test.py"
run_one "inbox pipeline   (test/run_inbox_test.py)"   "test/run_inbox_test.py"
run_one "monday digest    (test/run_digest_test.py)"  "test/run_digest_test.py"
run_one "signals pipeline (test/run_signals_test.py)" "test/run_signals_test.py"
run_one "hardening        (test/run_hardening_test.py)" "test/run_hardening_test.py"
run_one "score record     (test/run_record_test.py)" "test/run_record_test.py"
run_one "applied roles    (test/run_applied_test.py)" "test/run_applied_test.py"
run_one "prepare          (test/run_prepare_test.py)" "test/run_prepare_test.py"
run_one "cv page          (test/run_cv_test.py)" "test/run_cv_test.py"
run_one "cv page final    (test/run_cv_final_test.py)" "test/run_cv_final_test.py"
run_one "ops faults       (test/run_ops_test.py)" "test/run_ops_test.py"
run_one "scorer quotes    (test/run_quotes_test.py)" "test/run_quotes_test.py"
run_one "jobs page        (test/run_jobs_test.py)" "test/run_jobs_test.py"
run_one "insights page    (test/run_insights_test.py)" "test/run_insights_test.py"
run_one "applications board (test/run_board_test.py)" "test/run_board_test.py"
run_one "home page        (test/run_home_test.py)" "test/run_home_test.py"
run_one "watchlist        (test/run_watchlist_test.py)" "test/run_watchlist_test.py"
run_one "rate not stated  (test/run_rate_test.py)" "test/run_rate_test.py"
run_one "settings page    (test/run_settings_test.py)" "test/run_settings_test.py"
run_one "experience bank  (test/run_experience_test.py)" "test/run_experience_test.py"
run_one "add a role       (test/run_add_role_test.py)" "test/run_add_role_test.py"
run_one "fix-up           (test/run_fixup_test.py)" "test/run_fixup_test.py"
run_one "news sources     (test/run_sources_test.py)" "test/run_sources_test.py"
run_one "shared header    (test/run_header_test.py)" "test/run_header_test.py"
run_one "read advert first (test/run_read_first_test.py)" "test/run_read_first_test.py"
run_one "your rating      (test/run_feedback_test.py)" "test/run_feedback_test.py"
run_one "freelance lane   (test/run_freelance_test.py)" "test/run_freelance_test.py"
run_one "page snapshots   (test/run_snapshot_test.py)" "test/run_snapshot_test.py"

echo
echo "=========================================================================="
echo "SUMMARY$results"
echo "=========================================================================="
if [ "$overall" -ne 0 ]; then
    echo "RESULT: FAIL"
else
    echo "RESULT: PASS. All runners green."
fi
exit "$overall"
