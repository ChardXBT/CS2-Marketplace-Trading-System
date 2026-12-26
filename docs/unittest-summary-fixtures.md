<!-- unittest-summary-fixtures:3f51fe5f40161b73e8f393e43ba5fb71a1546ccf8c337e7c449802841224972c -->
# Unittest summary fixtures

Documentation only. Draft PR. Every fixture below is invented and minimal; expected counts and failure modes are derived strictly from assertions in `tests/test_unittest_counts.py`.

## Evidence source

| Artifact | Path | Symbol |
|---|---|---|
| Regression suite | `tests/test_unittest_counts.py` | — |
| Counter module | `.github/scripts/extract_unittest_counts.py` | `counter` via `load_counter_module()` |
| Workflow runner | `.github/scripts/run_unit_tests.sh` | `RUNNER_PATH` |
| Workflow definition | `.github/workflows/tests.yml` | `WORKFLOW_PATH` |

## Summary shape

The test helper `summary(run_count, status="OK", details="")` produces:

```
----------------------------------------------------------------------
Ran {N} tests in 0.012s

{STATUS}              ← or "{STATUS} ({details})" when details present
```

- The helper always emits **"tests"** (plural). Whether the parser accepts "test" (singular for N=1) is **not pinned** by this test file.
- The helper always uses timing **"0.012s"**. Real unittest output produces varying timing; `RealUnittestSummaryTests` confirms acceptance. The test rejects "0.01s" and "00.012s" (see R5, R11).
- The parser returns a dict with keys `run`, `failures`, `errors`, `skipped`.
- The CLI formatter `counter.format_counts()` produces `Unit test counts: run=N failures=N errors=N skipped=N\n`.

## Accepted fixtures

Each invented input uses the shape above. "Observed" = directly asserted by the test. "Derived" = inferred from adjacent assertions.

### F1 — Passing summary

| Field | Value |
|---|---|
| Invented input | `Ran 5 tests in 0.012s` + `OK` |
| Test | `UnittestCountParserTests.test_passing_summary_reports_exact_counts` |
| Expected counts (observed) | `run=5 failures=0 errors=0 skipped=0` |
| CLI stdout (derived) | `Unit test counts: run=5 failures=0 errors=0 skipped=0\n` |
| CLI exit (derived) | `0` |
| Workflow stdout (derived) | counts line + `Unit tests passed.\n` |
| Unpinned | CLI/workflow output for this exact input is derived from F2 and workflow tests, not directly asserted for 5 tests |

### F2 — Failing summary (failures + errors)

| Field | Value |
|---|---|
| Invented input | `Ran 7 tests in 0.012s` + `FAILED (failures=2, errors=1)` |
| Test | `UnittestCountParserTests.test_failing_summary_reports_exact_failure_and_error_counts` |
| Expected counts (observed) | `run=7 failures=2 errors=1 skipped=0` |
| CLI stdout (observed, 6/1/1/2 variant) | `Unit test counts: run=6 failures=1 errors=1 skipped=2\n` |
| CLI exit (observed) | `0` (counts are printed even when tests fail) |
| Workflow stdout (observed, 3/1/1/0 variant) | counts line + `::error title=Unit tests failed::...` |
| Workflow exit (observed) | `1` |

### F3 — Skipped summary

| Field | Value |
|---|---|
| Invented input | `Ran 4 tests in 0.012s` + `OK (skipped=3)` |
| Test | `UnittestCountParserTests.test_skipped_summary_reports_exact_skipped_count` |
| Expected counts (observed) | `run=4 failures=0 errors=0 skipped=3` |
| Workflow stdout (observed, 2/0/0/1 variant) | `Unit test counts: run=2 failures=0 errors=0 skipped=1\n` + `Unit tests passed.\n` |
| Workflow exit (observed) | `0` |
| Unpinned | CLI output for this exact input (derived from F1/F2) |

### F4 — Zero-run setup error

| Field | Value |
|---|---|
| Invented input | `Ran 0 tests in 0.012s` + `FAILED (errors=1)` |
| Test | `UnittestCountParserTests.test_zero_run_class_setup_error_summary_is_valid_unittest_output` |
| Expected counts (observed) | `run=0 failures=0 errors=1 skipped=0` |
| Note | Zero-run with `FAILED (errors=1)` is accepted by the parser |
| Unpinned | CLI exit code for this input; `summary(0)` alone (status `OK`, no errors) is accepted by the parser but CLI exit code is **not pinned** in this file. `test_unittest_ci_evidence.py` pins CLI exit=3 for that case but is out of scope. |

### F5 — Expected failure

| Field | Value |
|---|---|
| Invented input | `Ran 2 tests in 0.012s` + `OK (expected failures=1)` |
| Test | `UnittestCountParserTests.test_expected_and_unexpected_success_summaries_remain_valid` |
| Expected counts (observed) | `run=2 failures=0 errors=0 skipped=0` |
| Note | Expected failures do not increment `failures` or `skipped` |

### F6 — Unexpected success

| Field | Value |
|---|---|
| Invented input | `Ran 2 tests in 0.012s` + `FAILED (unexpected successes=1)` |
| Test | `UnittestCountParserTests.test_expected_and_unexpected_success_summaries_remain_valid` |
| Expected counts (observed) | `run=2 failures=0 errors=0 skipped=0` |
| Note | Status is `FAILED` but all failure/error/skipped counts are zero |

### F7 — Huge counts

| Field | Value |
|---|---|
| Invented input | `Ran 123456789012345678901234567890 tests in 0.012s` + `FAILED (skipped=2, errors=3, failures=4)` |
| Test | `UnittestCountParserTests.test_out_of_order_zero_and_huge_counts_are_exact` |
| Expected counts (observed) | `run=123456789012345678901234567890 failures=4 errors=3 skipped=2` |
| Note | Detail order in parentheses (`skipped=2, errors=3, failures=4`) does not match output order (`failures`, `errors`, `skipped`); parser handles arbitrary detail order |

### F8 — Unicode noise before summary

| Field | Value |
|---|---|
| Invented input | `测试 noise with test_secret_strategy names` + valid summary with `skipped=1` |
| Test | `UnittestCountParserTests.test_unicode_noise_before_the_summary_does_not_enter_public_output` |
| Expected counts (observed) | `run=2 failures=0 errors=0 skipped=1` |
| Boundary (observed) | `test_secret_strategy` must not appear in `counter.format_counts()` output |
| Unpinned | Exact `format_counts()` output for this input (only the negative assertion is pinned) |

## Rejected fixtures

All cases must raise `ValueError` from `counter.parse_unittest_counts()`. Source: `UnittestCountParserTests.test_malformed_partial_or_trailing_output_fails_closed`.

### R1 — Trailing noise

| Field | Value |
|---|---|
| Invented input | Valid `OK` summary + `unexpected trailing detail\n` appended after the status line |
| Expected | `ValueError` |
| CLI behavior (observed) | exit non-zero, stdout empty, "malformed" in stderr |
| Workflow behavior (observed) | exit `1`, counts-unavailable annotation, `Unit test counts unavailable: unittest summary is missing or malformed\n` |
| Unpinned | CLI exact stderr (only "malformed" substring asserted) |

### R2 — Truncated / partial output

| Field | Value |
|---|---|
| Invented input | `Ran 3 tests in 0.001s\n` (missing separator line and status line) |
| Expected | `ValueError` |
| Workflow behavior (observed) | exit `1`, counts-unavailable annotation, malformed stderr; private log contains `PRIVATE_PARTIAL_DETAIL\nRan 2 tests in 0.001s\n` |
| Unpinned | Whether the separator line alone or the status line alone is sufficient (both are absent in this case) |

### R3 — Empty / None / whitespace

| Field | Value |
|---|---|
| Invented inputs | `""`, `None`, `"   \n"` |
| Expected | `ValueError` for each |
| Workflow behavior (observed for empty) | exit `1`, counts-unavailable annotation, malformed stderr; private log is `b""` |

### R4 — Word instead of number

| Field | Value |
|---|---|
| Invented input | `Ran three tests in 0.012s` + `OK` |
| Expected | `ValueError` |

### R5 — Leading zeros

| Field | Value |
|---|---|
| Invented inputs | `Ran 03 tests in 0.012s` (leading-zero run count); `Ran 3 tests in 00.012s` (leading-zero timing); `FAILED (failures=01)` (leading-zero detail) |
| Expected | `ValueError` for each |

### R6 — Non-numeric / negative counts

| Field | Value |
|---|---|
| Invented inputs | `FAILED (failures=abc)`; `FAILED (failures=-1)` |
| Expected | `ValueError` for each |

### R7 — Duplicate detail keys

| Field | Value |
|---|---|
| Invented input | `FAILED (failures=1, failures=2)` |
| Expected | `ValueError` |

### R8 — Unknown status

| Field | Value |
|---|---|
| Invented input | `Ran 3 tests in 0.012s` + `BROKEN` (not `OK` or `FAILED`) |
| Expected | `ValueError` |

### R9 — Arabic-Indic digit

| Field | Value |
|---|---|
| Invented input | `Ran 3\u0660 tests in 0.012s` (Arabic-Indic zero `٠` embedded in count) |
| Expected | `ValueError` |

### R10 — Status/detail mismatch

| Field | Value |
|---|---|
| Invented inputs | `OK (failures=1)` (OK with failures); `FAILED (skipped=1)` (FAILED without failures or errors); `NO TESTS RAN (errors=1)` |
| Expected | `ValueError` for each |
| Unpinned | `NO TESTS RAN` without details is **not tested** in this file. `test_unittest_ci_evidence.py` accepts it but is out of scope. |

### R11 — Modified timing

| Field | Value |
|---|---|
| Invented inputs | `Ran 3 tests in 0.01s` (2 decimal places instead of 3); `Ran 3 tests in 00.012s` (leading zero, also listed under R5) |
| Expected | `ValueError` for each |
| Gap | Real unittest produces varying timing with 3+ decimal places and is accepted. The exact accepted timing pattern is not documented by the tests. |

## CLI diagnostic boundaries

Source: `UnittestCountCliTests` in `tests/test_unittest_counts.py`.

| Scenario | Exit | stdout | stderr | Pinned? |
|---|---|---|---|---|
| Valid summary | `0` | `Unit test counts: run=N failures=N errors=N skipped=N\n` | empty | Exact (observed for 6/1/1/2) |
| Malformed input | non-zero | empty | contains "malformed" | Substring only |
| Missing log file | non-zero | empty | path not in stderr | Negative only |
| Invalid UTF-8 log | non-zero | empty | private content not in stderr | Negative only |
| Unreadable (directory) log | non-zero | empty | `Unit test counts unavailable: private unittest log is unreadable\n` | Exact |

Forbidden in all CLI public output (stdout + stderr):
- `Traceback`
- `FAIL:`
- `test_secret_strategy` and any private detail strings
- File system paths

## Workflow shell diagnostic boundaries

Source: `WorkflowShellHarnessTests` in `tests/test_unittest_counts.py`.

| Scenario | Exit | stdout | stderr | Pinned? |
|---|---|---|---|---|
| Passing tests | `0` | counts line + `Unit tests passed.\n` | empty | Exact (2/0/0/0) |
| Failing tests | `1` | counts line + failed error annotation | empty | Exact (3/1/1/0) |
| Skipped tests | `0` | counts line + `Unit tests passed.\n` | empty | Exact (2/0/0/1) |
| Malformed log (trailing) | `1` | counts-unavailable annotation | malformed stderr | Exact |
| Partial log | `1` | counts-unavailable annotation | malformed stderr | Exact |
| Empty log | `1` | counts-unavailable annotation | malformed stderr | Exact |
| Missing log | `1` | counts-unavailable annotation | unreadable stderr | Exact |
| Unreadable (directory) log | `1` | counts-unavailable annotation | unreadable stderr | Exact |
| Invalid UTF-8 log | `1` | counts-unavailable annotation | unreadable stderr | Exact |
| Failing tests + malformed log | `1` | counts-unavailable annotation | malformed stderr | Exact |

Workflow annotation strings:
- Unavailable: `::error title=Unit test counts unavailable::Detailed output was kept out of Actions logs and sent to the private run-log webhook.\n`
- Failed: `::error title=Unit tests failed::Detailed output was kept out of Actions logs and sent to the private run-log webhook.\n`

Workflow stderr strings:
- Malformed: `Unit test counts unavailable: unittest summary is missing or malformed\n`
- Unreadable: `Unit test counts unavailable: private unittest log is unreadable\n`

Private log forwarding: `UnitWorkflowPublicEvidenceTests.test_workflow_still_sends_full_log_privately` asserts the workflow step "Send logs to Discord" invokes `.github/scripts/send_private_log.py` with env `DISCORD_LOG_WEBHOOK_URL`.

Forbidden in all workflow public output: `Traceback`, `FAIL:`, `test_secret_strategy`, `/tmp/`, file paths, private detail strings.

## Missing log vs. invalid UTF-8

| Dimension | Missing log | Invalid UTF-8 log |
|---|---|---|
| CLI test | `test_missing_or_invalid_utf8_log_fails_closed_without_details` | same |
| CLI exit | non-zero | non-zero |
| CLI stdout | empty | empty |
| CLI stderr | path not leaked (negative assertion) | content not leaked (negative assertion) |
| CLI exact stderr | **not pinned** | **not pinned** |
| Workflow test | `test_missing_private_log_fails_closed_without_private_details` | `test_invalid_utf8_private_log_fails_closed_without_private_details` |
| Workflow exit | `1` | `1` |
| Workflow stdout | counts-unavailable annotation | counts-unavailable annotation |
| Workflow stderr | `...private unittest log is unreadable\n` (exact) | `...private unittest log is unreadable\n` (exact) |
| Private log state | `None` (file removed) | `b"\xff\xfe..."` (invalid bytes present) |
| Workflow categorization | unreadable | unreadable (same message) |
| CLI categorization | **not pinned** | **not pinned** |

**Key finding**: The workflow shell categorizes both missing and invalid-UTF-8 as "unreadable" with the same stderr message. The CLI tests do not pin the exact stderr for either case, so the CLI may or may not use the same categorization. Additionally, the unreadable-directory CLI test (`test_unreadable_non_file_log_fails_closed_without_details_or_path`) does pin the exact stderr as `...private unittest log is unreadable\n`, but the missing and invalid-UTF-8 CLI tests do not.

## Network safety

`UnittestCountParserTests.test_parser_does_not_use_network_access` patches `socket.socket` with `AssertionError("network use")` and confirms `counter.parse_unittest_counts(summary(1))["run"] == 1`. The parser must not touch the network.

## Real unittest integration

`RealUnittestSummaryTests` runs real `python -m unittest discover` in a temp directory and parses `result.stderr`.

| Test | Synthetic source | Expected counts (observed) | Returncode (observed) |
|---|---|---|---|
| `test_real_passing_unittest_summary_has_exact_counts` | 2 passing | `run=2 failures=0 errors=0 skipped=0` | `0` |
| `test_real_failing_unittest_summary_has_exact_counts` | 1 fail + 1 error + 1 pass | `run=3 failures=1 errors=1 skipped=0` | non-zero |
| `test_real_skipped_unittest_summary_has_exact_counts` | 1 skip + 1 pass | `run=2 failures=0 errors=0 skipped=1` | `0` |

Boundary (observed): In the failing case, `test_failure` appears in `result.stderr` but must not appear in `counter.format_counts()` output. No real log text is reproduced here.

## Gaps and unpinned outcomes

1. **Singular "test" form**: `test_unittest_counts.py` helper always uses "tests" (plural). Whether the parser accepts "Ran 1 test" (singular) is not tested in this file.
2. **`NO TESTS RAN` without details**: Not tested in `test_unittest_counts.py`. `test_unittest_ci_evidence.py` accepts it but is out of scope.
3. **CLI exit codes**: Only `!= 0` is pinned for CLI failures. Workflow tests pin exit `1`. The `test_unittest_ci_evidence.py` file pins CLI exit `3` for zero-run but is out of scope.
4. **CLI stderr for missing log**: Only path absence asserted.
5. **CLI stderr for invalid UTF-8**: Only content absence asserted.
6. **CLI stderr for malformed**: Only "malformed" substring asserted.
7. **Timing format**: Test rejects "0.01s" and "00.012s" but the accepted timing pattern is not documented. Real unittest output with 3+ decimal places is accepted.
8. **`format_counts()` exact output**: Pinned only for specific test cases (6/1/1/2 in CLI, 2/0/0/0, 3/1/1/0, 2/0/0/1 in workflow). Other count combinations are derived.
9. **Separator line requirement**: The truncated case (R2) omits both separator and status line. Whether the separator alone is required is not isolated.
10. **Parser implementation**: Not accessible. All expectations are derived from test assertions only.
11. **Cross-file consistency**: `test_unittest_ci_evidence.py` exists with overlapping but different assertions (different `summary()` helper, zero-run CLI exit=3, `NO TESTS RAN` accepted without details). Consistency between the two files is not tested.

## Related artifact

`tests/test_unittest_ci_evidence.py` contains a parallel regression suite with a different `summary()` helper (singular/plural noun, prepended noise line) and additional assertions for zero-run CLI behavior (exit code 3). It is listed for reference only; this document does not incorporate its assertions.
