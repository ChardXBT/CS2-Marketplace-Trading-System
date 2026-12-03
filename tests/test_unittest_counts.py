"""Offline tests for sanitized public unittest count evidence."""

import contextlib
import importlib.util
import io
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".github" / "scripts" / "extract_unittest_counts.py"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "tests.yml"


def load_counter_module():
    spec = importlib.util.spec_from_file_location("extract_unittest_counts", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


counter = load_counter_module()


def summary(run_count, status="OK", details=""):
    status_line = status if not details else f"{status} ({details})"
    return (
        "----------------------------------------------------------------------\n"
        f"Ran {run_count} tests in 0.012s\n"
        "\n"
        f"{status_line}\n"
    )


def step_block(text, step_name):
    match = re.search(
        rf"^[ \t]*- name: {re.escape(step_name)}\n"
        r"(?P<block>.*?)(?=^[ \t]*- name:|\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    return match.group("block") if match else ""


class UnittestCountParserTests(unittest.TestCase):
    def test_passing_summary_reports_exact_counts(self):
        self.assertEqual(
            counter.parse_unittest_counts(summary(5)),
            {"run": 5, "failures": 0, "errors": 0, "skipped": 0},
        )

    def test_failing_summary_reports_exact_failure_and_error_counts(self):
        self.assertEqual(
            counter.parse_unittest_counts(summary(7, "FAILED", "failures=2, errors=1")),
            {"run": 7, "failures": 2, "errors": 1, "skipped": 0},
        )

    def test_skipped_summary_reports_exact_skipped_count(self):
        self.assertEqual(
            counter.parse_unittest_counts(summary(4, "OK", "skipped=3")),
            {"run": 4, "failures": 0, "errors": 0, "skipped": 3},
        )

    def test_zero_run_class_setup_error_summary_is_valid_unittest_output(self):
        self.assertEqual(
            counter.parse_unittest_counts(summary(0, "FAILED", "errors=1")),
            {"run": 0, "failures": 0, "errors": 1, "skipped": 0},
        )

    def test_expected_and_unexpected_success_summaries_remain_valid(self):
        self.assertEqual(
            counter.parse_unittest_counts(summary(2, "OK", "expected failures=1")),
            {"run": 2, "failures": 0, "errors": 0, "skipped": 0},
        )
        self.assertEqual(
            counter.parse_unittest_counts(summary(2, "FAILED", "unexpected successes=1")),
            {"run": 2, "failures": 0, "errors": 0, "skipped": 0},
        )

    def test_out_of_order_zero_and_huge_counts_are_exact(self):
        huge = 123456789012345678901234567890
        self.assertEqual(
            counter.parse_unittest_counts(
                summary(huge, "FAILED", "skipped=2, errors=3, failures=4")
            ),
            {"run": huge, "failures": 4, "errors": 3, "skipped": 2},
        )
        self.assertEqual(
            counter.parse_unittest_counts(summary(0)),
            {"run": 0, "failures": 0, "errors": 0, "skipped": 0},
        )

    def test_unicode_noise_before_the_summary_does_not_enter_public_output(self):
        text = "测试 noise with test_secret_strategy names\n" + summary(2, "OK", "skipped=1")
        self.assertEqual(
            counter.parse_unittest_counts(text),
            {"run": 2, "failures": 0, "errors": 0, "skipped": 1},
        )
        self.assertNotIn("test_secret_strategy", counter.format_counts(counter.parse_unittest_counts(text)))

    def test_parser_does_not_use_network_access(self):
        with mock.patch("socket.socket", side_effect=AssertionError("network use")):
            self.assertEqual(counter.parse_unittest_counts(summary(1))["run"], 1)

    def test_malformed_partial_or_trailing_output_fails_closed(self):
        malformed_outputs = [
            "",
            None,
            "   \n",
            "Ran 3 tests in 0.001s\n",
            summary(3).replace("Ran 3 tests", "Ran three tests"),
            summary(3).replace("Ran 3 tests in 0.012s", "Ran 03 tests in 0.012s"),
            summary(3).replace("Ran 3 tests in 0.012s", "Ran 3 tests in 0.01s"),
            summary(3, "FAILED", "failures=abc"),
            summary(3, "FAILED", "failures=-1"),
            summary(3, "FAILED", "failures=01"),
            summary(3, "FAILED", "failures=1, failures=2"),
            summary(3, "BROKEN"),
            summary(3, "OK", "failures=1"),
            summary(3, "FAILED", "skipped=1"),
            summary(3) + "unexpected trailing detail\n",
        ]
        for text in malformed_outputs:
            with self.subTest(case=repr(text)[-80:]):
                with self.assertRaises(ValueError):
                    counter.parse_unittest_counts(text)


class RealUnittestSummaryTests(unittest.TestCase):
    def run_real_unittest(self, source):
        with tempfile.TemporaryDirectory() as temporary_directory:
            Path(temporary_directory, "test_generated.py").write_text(source, encoding="utf-8")
            return subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-m",
                    "unittest",
                    "discover",
                    "-s",
                    temporary_directory,
                    "-p",
                    "test_*.py",
                ],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )

    def test_real_passing_unittest_summary_has_exact_counts(self):
        result = self.run_real_unittest(
            "import unittest\n"
            "class Passing(unittest.TestCase):\n"
            "    def test_one(self): pass\n"
            "    def test_two(self): pass\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            counter.parse_unittest_counts(result.stderr),
            {"run": 2, "failures": 0, "errors": 0, "skipped": 0},
        )

    def test_real_failing_unittest_summary_has_exact_counts(self):
        result = self.run_real_unittest(
            "import unittest\n"
            "class Failing(unittest.TestCase):\n"
            "    def test_failure(self): self.fail('private detail')\n"
            "    def test_error(self): raise RuntimeError('private error')\n"
            "    def test_passing(self): pass\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            counter.parse_unittest_counts(result.stderr),
            {"run": 3, "failures": 1, "errors": 1, "skipped": 0},
        )
        self.assertIn("test_failure", result.stderr)
        self.assertNotIn("test_failure", counter.format_counts(counter.parse_unittest_counts(result.stderr)))

    def test_real_skipped_unittest_summary_has_exact_counts(self):
        result = self.run_real_unittest(
            "import unittest\n"
            "class Skipped(unittest.TestCase):\n"
            "    @unittest.skip('private reason')\n"
            "    def test_skipped(self): pass\n"
            "    def test_passing(self): pass\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            counter.parse_unittest_counts(result.stderr),
            {"run": 2, "failures": 0, "errors": 0, "skipped": 1},
        )


class UnittestCountCliTests(unittest.TestCase):
    def run_cli(self, text):
        with tempfile.TemporaryDirectory() as temporary_directory:
            log_path = Path(temporary_directory) / "private.log"
            log_path.write_text(text, encoding="utf-8")
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                result = counter.main([str(log_path)])
        return result, stdout.getvalue(), stderr.getvalue()

    def test_cli_prints_only_aggregate_counts(self):
        secret_detail = "test_secret_strategy failed with investment details"
        result, stdout, stderr = self.run_cli(
            f"{secret_detail}\n{summary(6, 'FAILED', 'failures=1, errors=1, skipped=2')}"
        )
        self.assertEqual(result, 0)
        self.assertEqual(stdout, "Unit test counts: run=6 failures=1 errors=1 skipped=2\n")
        self.assertEqual(stderr, "")
        self.assertNotIn(secret_detail, stdout + stderr)
        self.assertNotIn("FAIL:", stdout + stderr)
        self.assertNotIn("Traceback", stdout + stderr)

    def test_missing_or_invalid_utf8_log_fails_closed_without_details(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            missing_path = Path(temporary_directory) / "missing.log"
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                missing_result = counter.main([str(missing_path)])
            self.assertNotEqual(missing_result, 0)
            self.assertEqual(stdout.getvalue(), "")
            self.assertNotIn(str(missing_path), stderr.getvalue())

            invalid_path = Path(temporary_directory) / "invalid.log"
            invalid_path.write_bytes(b"\xff\xfeprivate-detail")
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                invalid_result = counter.main([str(invalid_path)])
            self.assertNotEqual(invalid_result, 0)
            self.assertEqual(stdout.getvalue(), "")
            self.assertNotIn("private-detail", stderr.getvalue())

    def test_cli_fails_closed_without_echoing_malformed_private_text(self):
        secret_detail = "partial private traceback test_secret_strategy"
        result, stdout, stderr = self.run_cli(secret_detail + "\nRan 2 tests in 0.001s\n")
        self.assertNotEqual(result, 0)
        self.assertEqual(stdout, "")
        self.assertNotIn(secret_detail, stdout + stderr)
        self.assertIn("malformed", stderr)


class UnitWorkflowPublicEvidenceTests(unittest.TestCase):
    def test_run_tests_step_invokes_counter_after_private_capture(self):
        block = step_block(WORKFLOW_PATH.read_text(encoding="utf-8"), "Run tests")
        self.assertIn('>> "$RUNTIME_PRIVATE_LOG" 2>&1', block)
        self.assertRegex(
            block,
            r"python\s+\.github/scripts/extract_unittest_counts\.py\s+\"\$RUNTIME_PRIVATE_LOG\"",
        )
        self.assertLess(
            block.index('>> "$RUNTIME_PRIVATE_LOG" 2>&1'),
            block.index("extract_unittest_counts.py"),
        )

    def test_run_tests_step_does_not_print_private_log_details(self):
        block = step_block(WORKFLOW_PATH.read_text(encoding="utf-8"), "Run tests")
        forbidden_public_reads = (
            'cat "$RUNTIME_PRIVATE_LOG"',
            'tail "$RUNTIME_PRIVATE_LOG"',
            'head "$RUNTIME_PRIVATE_LOG"',
            'echo "$(cat ',
        )
        for fragment in forbidden_public_reads:
            self.assertNotIn(fragment, block)
        self.assertIn("Unit test counts:", SCRIPT_PATH.read_text(encoding="utf-8"))

    def test_workflow_still_sends_full_log_privately(self):
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        send_block = step_block(text, "Send logs to Discord")
        self.assertIn("python .github/scripts/send_private_log.py", send_block)
        self.assertIn("DISCORD_LOG_WEBHOOK_URL", send_block)


if __name__ == "__main__":
    unittest.main()
