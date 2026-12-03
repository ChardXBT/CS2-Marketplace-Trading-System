#!/usr/bin/env bash
# Run the unittest suite while keeping detailed output in the private log.
# Public output is limited to aggregate numeric counts and generic errors.
set -u

if [ -z "${RUNTIME_PRIVATE_LOG:-}" ]; then
  echo "::error title=Unit test log unavailable::RUNTIME_PRIVATE_LOG is not set."
  exit 1
fi

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
LOG_PATH=$RUNTIME_PRIVATE_LOG

printf '[WORKFLOW] unit tests for %s\n' "${GITHUB_SHA:-unknown}" > "$LOG_PATH"

test_status=0
if PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 python -X utf8 -m unittest discover -s tests -p "test_*.py" >> "$LOG_PATH" 2>&1; then
  test_status=0
else
  test_status=$?
fi

count_status=0
if count_output=$(python "$SCRIPT_DIR/extract_unittest_counts.py" "$LOG_PATH"); then
  count_status=0
else
  count_status=$?
fi
if [ -n "$count_output" ]; then
  printf '%s\n' "$count_output"
fi

evidence_failed=0
if [ "$count_status" -eq 3 ]; then
  echo "::error title=Unit test discovery collected zero tests::The public log shows only the numeric count; detailed output was sent to the private run-log webhook."
  evidence_failed=1
elif [ "$count_status" -ne 0 ]; then
  echo "::error title=Unit test counts unavailable::Detailed output was kept out of Actions logs and sent to the private run-log webhook."
  evidence_failed=1
fi

if [ "$test_status" -ne 0 ]; then
  echo "::error title=Unit tests failed::Detailed output was kept out of Actions logs and sent to the private run-log webhook."
  exit 1
fi
if [ "$evidence_failed" -ne 0 ]; then
  exit 1
fi

echo "Unit tests passed."
