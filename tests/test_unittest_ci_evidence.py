"""Offline evidence tests for the public unittest CI gate."""

import contextlib
import importlib.util
import io
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
EXTRACTOR_PATH = REPO_ROOT / ".github" / "scripts" / "extract_unittest_counts.py"
RUNNER_PATH = REPO_ROOT / ".github" / "scripts" / "run_unit_tests.sh"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "tests.yml"


def load_extractor_module():
    spec = importlib.util.spec_from_file_location("extract_unittest_counts", EXTRACTOR_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


extractor = load_extractor_module()


def summary(run_count, status="OK", details=""):
    noun = "test" if run_count == 1 else "tests"
    status_line = status if not details else f"{status} ({details})"
    return (
        "some private output with sensitive test names\n"
        "----------------------------------------------------------------------\n"
        f"Ran {run_count} {noun} in 0.012s\n"
        "\n"
        f"{status_line}\n"
    )


class UnittestCountParserTests(unittest.TestCase):
    def test_passing_summary_reports_exact_counts(self):
        self.assertEqual(
            extractor.parse_unittest_counts(summary(5)),
            {"run": 5, "failures": 0, "errors": 0, "skipped": 0},
        )

    def test_failure_summary_reports_exact_failure_count(self):
        self.assertEqual(
            extractor.parse_unittest_counts(summary(7, "FAILED", "failures=2")),
            {"run": 7, "failures": 2, "errors": 0, "skipped": 0},
        )

    def test_import_error_summary_reports_exact_error_count(self):
        self.assertEqual(
            extractor.parse_unittest_counts(summary(1, "FAILED", "errors=1")),
            {"run": 1, "failures": 0, "errors": 1, "skipped": 0},
        )

    def test_zero_discovery_is_parseable_but_rejected_by_cli(self):
        self.assertEqual(
            extractor.parse_unittest_counts(summary(0)),
            {"run": 0, "failures": 0, "errors": 0, "skipped": 0},
        )
        self.assertEqual(
            extractor.parse_unittest_counts(summary(0, "NO TESTS RAN")),
            {"run": 0, "failures": 0, "errors": 0, "skipped": 0},
        )
        with self.assertRaises(ValueError):
            extractor.parse_unittest_counts(summary(1, "NO TESTS RAN"))
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "unittest.log"
            log.write_text(summary(0), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(EXTRACTOR_PATH), str(log)],
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertEqual(result.returncode, 3)
        self.assertEqual(
            result.stdout,
            "Unit test counts: run=0 failures=0 errors=0 skipped=0\n",
        )
        self.assertNotIn("sensitive test names", result.stderr)

    def test_empty_none_huge_unicode_malformed_and_duplicate_inputs_fail_closed(self):
        for malformed in (
            "",
            None,
            summary(3).replace("Ran 3 tests", "Ran 03 tests"),
            summary(3).replace("OK", "OK (failures=1, failures=1)"),
            summary(3).replace("OK", "OK (surprises=1)"),
            summary(3) + "trailing output\n",
            "----------------------------------------------------------------------\nRan 3 tests in 0.012s\nOK\n",
        ):
            with self.subTest(malformed=repr(malformed)):
                with self.assertRaises(ValueError):
                    extractor.parse_unittest_counts(malformed)

        huge = 10**30
        self.assertEqual(extractor.parse_unittest_counts(summary(huge))["run"], huge)
        unicode_output = "unicode private output é☃\n" + summary(2)
        self.assertEqual(extractor.parse_unittest_counts(unicode_output)["run"], 2)

    def test_missing_and_unreadable_logs_return_generic_error(self):
        missing = Path(tempfile.gettempdir()) / "definitely-missing-unittest-log"
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = extractor.main([str(missing)], stderr=stderr)
        self.assertEqual(rc, 2)
        self.assertIn("unreadable", stderr.getvalue())
        self.assertNotIn(str(missing), stderr.getvalue())


class UnittestWorkflowRunnerTests(unittest.TestCase):
    def write_fixture(self, root, source=None, filename="test_sample.py"):
        tests_dir = root / "tests"
        tests_dir.mkdir()
        (tests_dir / "__init__.py").write_text("", encoding="utf-8")
        if source is not None:
            (tests_dir / filename).write_text(source, encoding="utf-8")

    def run_fixture(self, source=None, filename="test_sample.py"):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        self.write_fixture(root, source, filename)
        private_log = root / "private.log"
        bash = "bash"
        env = {"PATH": os.environ["PATH"]}
        if os.name == "nt":
            bash = str(Path(os.environ["ProgramFiles"]) / "Git" / "bin" / "bash.exe")
            env["SystemRoot"] = os.environ["SystemRoot"]
        env.update(
            {
                "RUNTIME_PRIVATE_LOG": private_log.as_posix(),
                "GITHUB_SHA": "offline-synthetic-fixture",
            }
        )
        result = subprocess.run(
            [bash, RUNNER_PATH.as_posix()],
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        return tmp, result, private_log.read_text(encoding="utf-8")

    def assert_public_output_is_sanitized(self, result, forbidden):
        public_output = result.stdout + result.stderr
        for token in forbidden:
            self.assertNotIn(token, public_output)

    def test_empty_discovery_is_rejected_with_numeric_zero_count(self):
        tmp, result, private_log = self.run_fixture()
        self.addCleanup(tmp.cleanup)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unit test counts: run=0 failures=0 errors=0 skipped=0", result.stdout)
        self.assertIn("Unit test discovery collected zero tests", result.stdout)
        self.assertNotIn("Unit tests passed.", result.stdout)
        self.assertIn("Ran 0 tests", private_log)

    def test_function_only_discovery_is_rejected_with_numeric_zero_count(self):
        tmp, result, private_log = self.run_fixture(
            "def test_function_only_secret_name():\n    pass\n"
        )
        self.addCleanup(tmp.cleanup)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unit test counts: run=0 failures=0 errors=0 skipped=0", result.stdout)
        self.assertIn("Unit test discovery collected zero tests", result.stdout)
        self.assert_public_output_is_sanitized(result, ["test_function_only_secret_name"])
        self.assertIn("Ran 0 tests", private_log)

    def test_one_passing_testcase_succeeds_and_exposes_nonzero_count(self):
        tmp, result, private_log = self.run_fixture(
            "import unittest\n"
            "class PassingTest(unittest.TestCase):\n"
            "    def test_passing_secret_name(self):\n"
            "        self.assertTrue(True)\n"
        )
        self.addCleanup(tmp.cleanup)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Unit test counts: run=1 failures=0 errors=0 skipped=0", result.stdout)
        self.assertIn("Unit tests passed.", result.stdout)
        self.assertIn("Ran 1 test", private_log)
        self.assert_public_output_is_sanitized(result, ["test_passing_secret_name"])

    def test_failing_testcase_fails_and_exposes_count_without_test_name(self):
        tmp, result, private_log = self.run_fixture(
            "import unittest\n"
            "class FailingTest(unittest.TestCase):\n"
            "    def test_failing_secret_name(self):\n"
            "        self.assertEqual('public-token-must-not-leak', 'different')\n"
        )
        self.addCleanup(tmp.cleanup)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unit test counts: run=1 failures=1 errors=0 skipped=0", result.stdout)
        self.assertIn("Unit tests failed", result.stdout)
        self.assert_public_output_is_sanitized(
            result,
            ["test_failing_secret_name", "public-token-must-not-leak"],
        )
        self.assertIn("test_failing_secret_name", private_log)

    def test_import_error_fails_and_exposes_error_count_without_module_detail(self):
        tmp, result, private_log = self.run_fixture(
            "import definitely_missing_private_dependency_zz\n"
        )
        self.addCleanup(tmp.cleanup)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unit test counts: run=1 failures=0 errors=1 skipped=0", result.stdout)
        self.assertIn("Unit tests failed", result.stdout)
        self.assert_public_output_is_sanitized(result, ["definitely_missing_private_dependency_zz"])
        self.assertIn("definitely_missing_private_dependency_zz", private_log)


class WorkflowSurfaceTests(unittest.TestCase):
    def test_workflow_uses_plaintext_runner_and_keeps_private_output_out_of_public_log(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn("run: bash .github/scripts/run_unit_tests.sh", workflow)
        self.assertIn("permissions:\n      contents: read", workflow)
        self.assertIn("python .github/scripts/send_private_log.py", workflow)
        self.assertNotIn("cat $RUNTIME_PRIVATE_LOG", workflow)
        self.assertNotIn("cat \"$RUNTIME_PRIVATE_LOG\"", workflow)

    def test_runner_is_executable_shell_and_never_prints_private_log(self):
        if os.name != "nt":
            self.assertTrue(RUNNER_PATH.stat().st_mode & stat.S_IXUSR)
        script = RUNNER_PATH.read_text(encoding="utf-8")
        self.assertTrue(script.startswith("#!/usr/bin/env bash\n"))
        self.assertIn("python -X utf8 -m unittest discover -s tests -p \"test_*.py\"", script)
        self.assertNotIn("cat \"$LOG_PATH\"", script)
        self.assertNotIn("cat $LOG_PATH", script)
        self.assertNotIn("tail \"$LOG_PATH\"", script)

    def test_plaintext_gitattributes_cover_helper_runner_and_tests(self):
        attributes = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("/.github/scripts/extract_unittest_counts.py !filter !diff", attributes)
        self.assertIn("/.github/scripts/run_unit_tests.sh !filter !diff", attributes)
        self.assertIn("/tests/test_unittest_ci_evidence.py !filter !diff", attributes)
        self.assertIn("/tests/test_unittest_counts.py !filter !diff", attributes)


if __name__ == "__main__":
    unittest.main()
