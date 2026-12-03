"""Regression tests for unit-workflow private-log status metadata."""

import importlib.util
import os
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".github" / "scripts" / "send_private_log.py"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "tests.yml"


def load_send_private_log():
    inserted_fake_requests = "requests" not in sys.modules
    if inserted_fake_requests:
        fake_requests = types.ModuleType("requests")

        class RequestException(Exception):
            pass

        fake_requests.RequestException = RequestException
        fake_requests.post = None
        sys.modules["requests"] = fake_requests

    try:
        spec = importlib.util.spec_from_file_location("send_private_log", SCRIPT_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        if inserted_fake_requests:
            del sys.modules["requests"]
    return module


send_private_log = load_send_private_log()


def workflow_text():
    return WORKFLOW_PATH.read_text(encoding="utf-8")


def step_block(text, step_name):
    match = re.search(
        rf"^[ \t]*- name: {re.escape(step_name)}\n"
        r"(?P<block>.*?)(?=^[ \t]*- name:|\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    return match.group("block") if match else ""


def send_log_env_entries(text):
    block = step_block(text, "Send logs to Discord")
    entries = {}
    in_env = False
    env_indent = 0
    for line in block.splitlines():
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if re.match(r"^\s*env:\s*$", line):
            in_env = True
            env_indent = indent
            continue
        if not in_env:
            continue
        if indent <= env_indent:
            break
        match = re.match(r"^\s*([A-Z][A-Z0-9_]*):\s*(.*?)\s*$", line)
        if match:
            entries[match.group(1)] = match.group(2)
    return entries


class UnitWorkflowMetadataTests(unittest.TestCase):
    def test_unit_workflow_passes_complete_available_step_outcomes(self):
        self.assertEqual(
            send_log_env_entries(workflow_text()),
            {
                "DISCORD_LOG_WEBHOOK_URL": "${{ secrets.DISCORD_LOG_WEBHOOK_URL }}",
                "RUN_URL": "https://github.com/${{ github.repository }}/actions/runs/${{ github.run_id }}",
                "JOB_STATUS": "${{ job.status }}",
                "CHECKOUT_OUTCOME": "${{ steps.checkout.outcome }}",
                "SETUP_PYTHON_OUTCOME": "${{ steps.setup_python.outcome }}",
                "PREPARE_GIT_CRYPT_OUTCOME": "${{ steps.prepare_git_crypt.outcome }}",
                "DEPENDENCIES_OUTCOME": "${{ steps.dependencies.outcome }}",
                "WHEELHOUSE_OUTCOME": "${{ steps.verify_wheels.outcome }}",
                "UNLOCK_OUTCOME": "${{ steps.unlock.outcome }}",
                "VALIDATION_OUTCOME": "${{ steps.worktree.outcome }}",
                "MONITOR_OUTCOME": "${{ steps.tests.outcome }}",
            },
        )

    def test_unit_workflow_ids_every_reported_step(self):
        text = workflow_text()
        for step_name, step_id in (
            ("Checkout repository code", "checkout"),
            ("Set up Python", "setup_python"),
            ("Prepare git-crypt", "prepare_git_crypt"),
            ("Install dependencies", "dependencies"),
            ("Verify vendored wheelhouse matches requirements", "verify_wheels"),
            ("Unlock git-crypt", "unlock"),
            ("Run tests", "tests"),
            ("Verify the test run left the checkout unchanged", "worktree"),
        ):
            block = step_block(text, step_name)
            self.assertIn(f"id: {step_id}", block, step_name)

    def test_send_logs_runs_for_unlock_failure_without_becoming_failure_critical(self):
        block = step_block(workflow_text(), "Send logs to Discord")
        self.assertIn("continue-on-error: true", block)
        self.assertIn("steps.checkout.outcome == 'success'", block)
        self.assertNotIn("steps.unlock.outcome == 'success'", block)

    def test_reporter_dependencies_are_installed_before_unlock(self):
        text = workflow_text()
        self.assertLess(
            text.index("- name: Install dependencies"),
            text.index("- name: Unlock git-crypt"),
        )


class PrivateLogReporterMetadataTests(unittest.TestCase):
    def run_reporter(self, outcome_env, log_text="synthetic log"):
        posts = []

        class Response:
            status_code = 204

        def fake_post(url, json, timeout):
            posts.append({"url": url, "json": json, "timeout": timeout})
            return Response()

        with tempfile.TemporaryDirectory() as temporary_directory:
            log_path = Path(temporary_directory) / "private.log"
            if log_text is not None:
                log_path.write_text(log_text, encoding="utf-8")
            env = {
                "DISCORD_LOG_WEBHOOK_URL": "https://example.test/webhook",
                "RUNTIME_PRIVATE_LOG": str(log_path),
                "RUN_URL": "https://example.test/actions/runs/1",
                **outcome_env,
            }
            with mock.patch.dict(os.environ, env, clear=True):
                with mock.patch.object(send_private_log.requests, "post", fake_post):
                    result = send_private_log.main()

        self.assertEqual(result, 0)
        self.assertEqual(len(posts), 1)
        content = posts[0]["json"]["content"]
        match = re.search(r"^\[WORKFLOW STATUS\] (?P<status>.*)$", content, re.MULTILINE)
        self.assertIsNotNone(match, content)
        return match.group("status"), content

    def successful_workflow_env(self):
        values = {
            "JOB_STATUS": "success",
            "CHECKOUT_OUTCOME": "success",
            "SETUP_PYTHON_OUTCOME": "success",
            "PREPARE_GIT_CRYPT_OUTCOME": "success",
            "DEPENDENCIES_OUTCOME": "success",
            "WHEELHOUSE_OUTCOME": "success",
            "UNLOCK_OUTCOME": "success",
            "VALIDATION_OUTCOME": "success",
            "MONITOR_OUTCOME": "success",
        }
        workflow_keys = send_log_env_entries(workflow_text())
        return {
            key: values[key]
            for key in workflow_keys
            if key in values
        }

    def test_successful_workflow_env_has_no_invented_or_unavailable_outcomes(self):
        status, _ = self.run_reporter(self.successful_workflow_env())
        self.assertNotIn("unknown", status)
        self.assertNotIn("admission=", status)
        self.assertNotIn("checkpoint=", status)
        for expected in (
            "job=success",
            "checkout=success",
            "setup_python=success",
            "git_crypt=success",
            "dependencies=success",
            "wheelhouse=success",
            "unlock=success",
            "validation=success",
            "monitor=success",
        ):
            self.assertIn(expected, status)

    def test_test_failure_is_reported_truthfully(self):
        env = self.successful_workflow_env()
        env["JOB_STATUS"] = "failure"
        env["MONITOR_OUTCOME"] = "failure"
        status, _ = self.run_reporter(env)
        self.assertIn("job=failure", status)
        self.assertIn("monitor=failure", status)
        self.assertIn("validation=success", status)
        self.assertNotIn("unknown", status)

    def test_unlock_failure_and_skipped_steps_are_reported_truthfully(self):
        env = self.successful_workflow_env()
        env.update(
            {
                "JOB_STATUS": "failure",
                "UNLOCK_OUTCOME": "failure",
                "VALIDATION_OUTCOME": "skipped",
                "MONITOR_OUTCOME": "skipped",
            }
        )
        status, _ = self.run_reporter(env)
        self.assertIn("unlock=failure", status)
        self.assertIn("validation=skipped", status)
        self.assertIn("monitor=skipped", status)
        self.assertNotIn("unknown", status)

    def test_missing_empty_and_whitespace_outcomes_are_omitted(self):
        status, _ = self.run_reporter(
            {
                "JOB_STATUS": "success",
                "CHECKOUT_OUTCOME": "success",
                "SETUP_PYTHON_OUTCOME": "",
                "PREPARE_GIT_CRYPT_OUTCOME": "   ",
                "UNLOCK_OUTCOME": "skipped",
            }
        )
        self.assertEqual(status, "job=success checkout=success unlock=skipped")
        self.assertEqual(send_private_log.workflow_status({}), "unavailable")

    def test_monitor_only_outcomes_are_included_when_available(self):
        self.assertEqual(
            send_private_log.workflow_status(
                {
                    "JOB_STATUS": "success",
                    "ADMISSION_OUTCOME": "success",
                    "CHECKOUT_OUTCOME": "success",
                    "CHECKPOINT_OUTCOME": "success",
                }
            ),
            "job=success admission=success checkout=success checkpoint=success",
        )

    def test_unicode_and_missing_logs_do_not_hide_status_metadata(self):
        status, content = self.run_reporter(
            {"JOB_STATUS": "success", "CHECKOUT_OUTCOME": "success"},
            "unicode log é configure\nsecond line",
        )
        self.assertEqual(status, "job=success checkout=success")
        self.assertIn("unicode log é configure", content)

        status, content = self.run_reporter(
            {"JOB_STATUS": "failure", "UNLOCK_OUTCOME": "failure"},
            None,
        )
        self.assertEqual(status, "job=failure unlock=failure")
        self.assertIn("Private run log was unavailable", content)


if __name__ == "__main__":
    unittest.main()
