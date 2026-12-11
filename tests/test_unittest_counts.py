"""Offline tests for sanitized public unittest count evidence."""

import contextlib
import importlib.util
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNER_PATH = REPO_ROOT / ".github" / "scripts" / "run_unit_tests.sh"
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
            summary(3).replace("0.012s", "00.012s"),
            summary(3).replace("3 tests", "3\u0660 tests"),
            summary(0, "NO TESTS RAN", "errors=1"),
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

    def test_unreadable_non_file_log_fails_closed_without_details_or_path(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            unreadable_path = Path(temporary_directory) / "private.log"
            unreadable_path.mkdir()
            private_detail = "PRIVATE_UNREADABLE_DIRECTORY_CONTENT_test_secret_strategy"
            (unreadable_path / "nested.log").write_text(private_detail, encoding="utf-8")
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                result = counter.main([str(unreadable_path)])
            self.assertNotEqual(result, 0)
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(
                stderr.getvalue(),
                "Unit test counts unavailable: private unittest log is unreadable\n",
            )
            self.assertNotIn(str(unreadable_path), stderr.getvalue())
            self.assertNotIn(private_detail, stderr.getvalue())

    def test_cli_fails_closed_without_echoing_malformed_private_text(self):
        secret_detail = "partial private traceback test_secret_strategy"
        result, stdout, stderr = self.run_cli(secret_detail + "\nRan 2 tests in 0.001s\n")
        self.assertNotEqual(result, 0)
        self.assertEqual(stdout, "")
        self.assertNotIn(secret_detail, stdout + stderr)
        self.assertIn("malformed", stderr)


class WorkflowShellHarnessTests(unittest.TestCase):
    counts_unavailable_annotation = (
        "::error title=Unit test counts unavailable::Detailed output was kept out "
        "of Actions logs and sent to the private run-log webhook.\n"
    )
    malformed_stderr = (
        "Unit test counts unavailable: unittest summary is missing or malformed\n"
    )
    unreadable_stderr = (
        "Unit test counts unavailable: private unittest log is unreadable\n"
    )

    def run_workflow_shell(self, test_source, mutation=""):
        # Invoke the committed runner. Modify only the disposable log, after
        # unittest closes its redirect and before the real extractor reads it.
        block = step_block(WORKFLOW_PATH.read_text(encoding="utf-8"), "Run tests")
        self.assertIn("run: bash .github/scripts/run_unit_tests.sh", block)
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            tests_directory = root / "tests"
            tests_directory.mkdir()
            (tests_directory / "test_generated.py").write_text(test_source, encoding="utf-8")
            shim = root / "python-shim.sh"
            shim.write_text(
                r"""
python() {
    if [[ "$1" == */extract_unittest_counts.py ]]; then
        log=$RUNTIME_PRIVATE_LOG
        case "$UNITTEST_LOG_MUTATION" in
            malformed-trailing) printf 'PRIVATE_MALFORMED_TRAILING_DETAIL\n' >> "$log" ;;
            partial) printf 'PRIVATE_PARTIAL_DETAIL\nRan 2 tests in 0.001s\n' > "$log" ;;
            empty) : > "$log" ;;
            missing) rm "$log" ;;
            unreadable) mv "$log" "$log.contents" && mkdir "$log" ;;
            invalid-utf8) printf '\xff\xfePRIVATE_INVALID_UTF8_DETAIL_test_secret_strategy' > "$log" ;;
            '') ;;
            *) exit 64 ;;
        esac
    fi
    "$HARNESS_REAL_PYTHON" "$@"
}
""",
                encoding="utf-8",
                newline="\n",
            )
            private_log_path = root / "private.log"
            env = {
                "HOME": root.as_posix(),
                "PATH": "/usr/bin:/bin",
                "BASH_ENV": shim.as_posix(),
                "RUNTIME_PRIVATE_LOG": private_log_path.as_posix(),
                "GITHUB_SHA": "offline-workflow-shell-harness",
                "HARNESS_REAL_PYTHON": Path(sys.executable).as_posix(),
                "UNITTEST_LOG_MUTATION": mutation,
                "LC_ALL": "C.UTF-8",
            }
            bash = "bash"
            if os.name == "nt":
                bash = str(Path(os.environ["ProgramFiles"]) / "Git" / "bin" / "bash.exe")
                env["SystemRoot"] = os.environ["SystemRoot"]
            result = subprocess.run(
                [bash, RUNNER_PATH.as_posix()],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            result.private_log_is_directory = private_log_path.is_dir()
            if result.private_log_is_directory:
                private_log_path = root / "private.log.contents"
            private_log = private_log_path.read_bytes() if private_log_path.exists() else None
            return result, private_log

    def assert_count_unavailable_public_output(self, result, stderr, forbidden_details=()):
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, self.counts_unavailable_annotation)
        self.assertEqual(result.stderr, stderr)
        public_output = result.stdout + result.stderr
        self.assertNotIn("Traceback", public_output)
        self.assertNotIn("FAIL:", public_output)
        self.assertNotIn("test_secret_strategy", public_output)
        self.assertNotIn("/tmp/", public_output)
        for detail in forbidden_details:
            self.assertNotIn(detail, public_output)

    def test_passing_workflow_shell_prints_exact_counts_and_success(self):
        private_detail = "PRIVATE_PASSING_OUTPUT_test_secret_strategy"
        result, private_log = self.run_workflow_shell(
            "import unittest\n"
            "class Passing(unittest.TestCase):\n"
            "    def test_one(self): pass\n"
            f"    def test_two(self): print({private_detail!r})\n"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            result.stdout,
            "Unit test counts: run=2 failures=0 errors=0 skipped=0\n"
            "Unit tests passed.\n",
        )
        self.assertEqual(result.stderr, "")
        self.assertIn(b"[WORKFLOW] unit tests for offline-workflow-shell-harness", private_log)
        self.assertIn(private_detail.encode("utf-8"), private_log)
        self.assertNotIn(private_detail, result.stdout + result.stderr)

    def test_failing_workflow_shell_prints_exact_counts_then_fails_closed(self):
        private_detail = "PRIVATE_FAILURE_DETAIL_私有_test_secret_strategy"
        result, private_log = self.run_workflow_shell(
            "import unittest\n"
            "class Failing(unittest.TestCase):\n"
            f"    def test_failure(self): self.fail({private_detail!r})\n"
            f"    def test_error(self): raise RuntimeError({private_detail!r})\n"
            "    def test_passing(self): pass\n"
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stdout,
            "Unit test counts: run=3 failures=1 errors=1 skipped=0\n"
            "::error title=Unit tests failed::Detailed output was kept out of Actions "
            "logs and sent to the private run-log webhook.\n",
        )
        self.assertEqual(result.stderr, "")
        self.assertIn(private_detail.encode("utf-8"), private_log)
        public_output = result.stdout + result.stderr
        self.assertNotIn(private_detail, public_output)
        self.assertNotIn("test_secret_strategy", public_output)
        self.assertNotIn("FAIL:", public_output)
        self.assertNotIn("Traceback", public_output)

    def test_skipped_workflow_shell_prints_exact_skipped_count(self):
        private_detail = "PRIVATE_SKIPPED_RUN_OUTPUT_test_secret_strategy"
        result, private_log = self.run_workflow_shell(
            "import unittest\n"
            "class Skipped(unittest.TestCase):\n"
            "    @unittest.skip('private reason')\n"
            "    def test_skipped(self): pass\n"
            f"    def test_passing(self): print({private_detail!r})\n"
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            result.stdout,
            "Unit test counts: run=2 failures=0 errors=0 skipped=1\n"
            "Unit tests passed.\n",
        )
        self.assertEqual(result.stderr, "")
        self.assertIn(b"OK (skipped=1)", private_log)
        self.assertIn(private_detail.encode("utf-8"), private_log)
        self.assertNotIn(private_detail, result.stdout + result.stderr)

    def test_malformed_unittest_log_fails_closed_without_private_details(self):
        result, private_log = self.run_workflow_shell(
            "import unittest\n"
            "class Passing(unittest.TestCase):\n"
            "    def test_one(self): pass\n",
            mutation="malformed-trailing",
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, self.counts_unavailable_annotation)
        self.assertEqual(result.stderr, self.malformed_stderr)
        self.assertIn(b"PRIVATE_MALFORMED_TRAILING_DETAIL", private_log)
        self.assertNotIn("PRIVATE_MALFORMED_TRAILING_DETAIL", result.stdout + result.stderr)
        self.assertNotIn("Unit test counts:", result.stdout)

    def test_partial_unittest_log_fails_closed_without_private_details(self):
        result, private_log = self.run_workflow_shell(
            "import unittest\n"
            "class Passing(unittest.TestCase):\n"
            "    def test_one(self): pass\n",
            mutation="partial",
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, self.counts_unavailable_annotation)
        self.assertEqual(result.stderr, self.malformed_stderr)
        self.assertEqual(private_log, b"PRIVATE_PARTIAL_DETAIL\nRan 2 tests in 0.001s\n")
        self.assertNotIn("PRIVATE_PARTIAL_DETAIL", result.stdout + result.stderr)
        self.assertNotIn("Unit test counts:", result.stdout)

    def test_empty_unittest_log_fails_closed(self):
        result, private_log = self.run_workflow_shell(
            "import unittest\n"
            "class Passing(unittest.TestCase):\n"
            "    def test_one(self): pass\n",
            mutation="empty",
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, self.counts_unavailable_annotation)
        self.assertEqual(result.stderr, self.malformed_stderr)
        self.assertEqual(private_log, b"")
        self.assertNotIn("Unit test counts:", result.stdout)

    def test_missing_private_log_fails_closed_without_private_details(self):
        private_detail = "PRIVATE_MISSING_LOG_DETAIL_test_secret_strategy"
        result, private_log = self.run_workflow_shell(
            "import unittest\n"
            "class Passing(unittest.TestCase):\n"
            "    def test_missing_private_name(self):\n"
            f"        print({private_detail!r})\n",
            mutation="missing",
        )
        self.assertIsNone(private_log)
        self.assert_count_unavailable_public_output(
            result,
            self.unreadable_stderr,
            (private_detail, "test_missing_private_name"),
        )
        self.assertNotIn("Unit test counts:", result.stdout)

    def test_unreadable_private_log_fails_closed_without_private_details(self):
        private_detail = "PRIVATE_UNREADABLE_LOG_DETAIL_test_secret_strategy"
        result, private_log = self.run_workflow_shell(
            "import unittest\n"
            "class Passing(unittest.TestCase):\n"
            "    def test_unreadable_private_name(self):\n"
            f"        print({private_detail!r})\n",
            mutation="unreadable",
        )
        self.assertIn(private_detail.encode("utf-8"), private_log)
        self.assert_count_unavailable_public_output(
            result,
            self.unreadable_stderr,
            (private_detail, "test_unreadable_private_name"),
        )
        self.assertTrue(result.private_log_is_directory)
        self.assertNotIn("Unit test counts:", result.stdout)

    def test_invalid_utf8_private_log_fails_closed_without_private_details(self):
        result, private_log = self.run_workflow_shell(
            "import unittest\n"
            "class Passing(unittest.TestCase):\n"
            "    def test_invalid_utf8_private_name(self): pass\n",
            mutation="invalid-utf8",
        )
        self.assertEqual(
            private_log,
            b"\xff\xfePRIVATE_INVALID_UTF8_DETAIL_test_secret_strategy",
        )
        self.assert_count_unavailable_public_output(
            result,
            self.unreadable_stderr,
            ("PRIVATE_INVALID_UTF8_DETAIL", "test_invalid_utf8_private_name"),
        )
        self.assertNotIn("Unit test counts:", result.stdout)

    def test_failing_unittest_and_malformed_summary_fail_closed_without_private_details(self):
        private_detail = "PRIVATE_COMBINED_FAILURE_DETAIL_test_secret_strategy"
        result, private_log = self.run_workflow_shell(
            "import unittest\n"
            "class Failing(unittest.TestCase):\n"
            "    def test_combined_private_failure(self):\n"
            f"        self.fail({private_detail!r})\n",
            mutation="malformed-trailing",
        )
        self.assertIn(b"FAILED (failures=1)", private_log)
        self.assertIn(b"test_combined_private_failure", private_log)
        self.assertIn(private_detail.encode("utf-8"), private_log)
        self.assertIn(b"PRIVATE_MALFORMED_TRAILING_DETAIL", private_log)
        self.assert_count_unavailable_public_output(
            result,
            self.malformed_stderr,
            (private_detail, "test_combined_private_failure"),
        )
        self.assertNotIn("Unit test counts:", result.stdout)
        self.assertNotIn("Unit tests failed", result.stdout)


class UnitWorkflowPublicEvidenceTests(unittest.TestCase):
    def test_workflow_still_sends_full_log_privately(self):
        text = WORKFLOW_PATH.read_text(encoding="utf-8")
        send_block = step_block(text, "Send logs to Discord")
        self.assertIn("python .github/scripts/send_private_log.py", send_block)
        self.assertIn("DISCORD_LOG_WEBHOOK_URL", send_block)


if __name__ == "__main__":
    unittest.main()
