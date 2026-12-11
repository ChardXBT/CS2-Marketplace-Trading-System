"""Offline checks for the dispatcher watchdog workflow shell step."""

from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "watchdog.yml"
FIXED_NOW = int(datetime(2026, 1, 1, 0, 20, tzinfo=timezone.utc).timestamp())
FRESH_CREATED_AT = "2026-01-01T00:10:00Z"
STALE_CREATED_AT = "2025-12-31T23:20:00Z"
WEBHOOK_FIXTURE = "https://discord.invalid/secret-fixture"


# Stub external calls in the same Bash process that executes the workflow.
# Keep the real GNU date parser, with a fixed clock for deterministic ages.
STUBS = r"""
date() {
    if [[ "$*" == '-u +%s' ]]; then
        printf '%s\n' "$FIXED_NOW"
    else
        command date "$@"
    fi
}
gh() {
    case "$1" in
        api)
            if [[ "$GH_STUB_MODE" == api_failure ]]; then
                echo "stub api failure" >&2
                return 7
            elif [[ "$2" == "repos/$GITHUB_REPOSITORY" ]]; then
                if [[ "$GH_STUB_MODE" == repo_api_failure ]]; then
                    echo "stub repository api failure" >&2
                    return 7
                fi
                echo master
            elif [[ "$2" == "repos/$GITHUB_REPOSITORY/actions/workflows/"* ]]; then
                printf '%s\n' "$CREATED_AT"
            else
                return 64
            fi ;;
        workflow)
            printf '%s\n' "$*" >> dispatches.log
            if [[ "$GH_STUB_MODE" == workflow_failure ]]; then
                echo "stub workflow dispatch failure" >&2
                return 7
            fi ;;
        *) return 64 ;;
    esac
}
if ! command -v jq >/dev/null; then
    jq() {
        [[ "$1 $2 $3" == "-cn --arg content" ]] || return 64
        printf '%s\n' "$4"
    }
fi
curl() {
    printf '%s\n' "$*" >> curl-args.log
    cat > /dev/null
}
"""


def extract_watchdog_run_block():
    """Extract the check step's literal shell block without a YAML dependency."""
    lines = WORKFLOW_PATH.read_text(encoding="utf-8").splitlines()
    step_index = next(
        index for index, line in enumerate(lines)
        if "- name: Check newest dispatched run" in line
    )
    run_index = next(
        index for index in range(step_index, len(lines))
        if lines[index].strip() == "run: |"
    )
    run_indent = len(lines[run_index]) - len(lines[run_index].lstrip(" "))
    content_indent = run_indent + 2
    block = []
    for line in lines[run_index + 1:]:
        if line.strip():
            indent = len(line) - len(line.lstrip(" "))
            if indent <= run_indent:
                break
            block.append(line[content_indent:])
        else:
            block.append("")
    return "\n".join(block) + "\n"


def run_watchdog_step(mode, created_at=FRESH_CREATED_AT, redispatch="false", webhook=WEBHOOK_FIXTURE):
    with tempfile.TemporaryDirectory(prefix="watchdog-workflow-") as temporary:
        root = Path(temporary)
        dispatch_log = root / "dispatches.log"
        curl_args_log = root / "curl-args.log"
        bash = "bash"
        if os.name == "nt":
            bash = str(Path(os.environ["ProgramFiles"]) / "Git" / "bin" / "bash.exe")
        env = {
            "PATH": "/usr/bin:/bin",
            "FIXED_NOW": str(FIXED_NOW),
            "GITHUB_REPOSITORY": "ChardXBT/CS2-Marketplace-Trading-System",
            "WATCHED_WORKFLOW": "monitor.yml",
            "WATCHDOG_MAX_AGE_MINUTES": "45",
            "WATCHDOG_REDISPATCH": redispatch,
            "DISCORD_LOG_WEBHOOK_URL": webhook or "",
            "RUN_URL": "https://github.com/ChardXBT/CS2-Marketplace-Trading-System/actions/runs/1",
            "GH_TOKEN": "fixture-token",
            "GH_STUB_MODE": mode,
            "CREATED_AT": created_at,
        }
        if os.name == "nt":
            env["SystemRoot"] = os.environ["SystemRoot"]
        completed = subprocess.run(
            [bash, "-c", STUBS + extract_watchdog_run_block()],
            cwd=root,
            encoding="utf-8",
            env=env,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        return {
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
            "dispatches": dispatch_log.read_text(encoding="utf-8") if dispatch_log.exists() else "",
            "curl_args": curl_args_log.read_text(encoding="utf-8") if curl_args_log.exists() else "",
        }


class WatchdogWorkflowTests(unittest.TestCase):
    def test_permissions_remain_read_only(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn("permissions:\n      actions: read\n      contents: read", workflow)
        self.assertNotIn("actions: write", workflow)

    def test_api_failure_uses_controlled_alert_without_dispatch_or_secret(self):
        outcome = run_watchdog_step("api_failure", redispatch="true")
        combined = outcome["stdout"] + outcome["stderr"]
        self.assertEqual(0, outcome["returncode"], combined)
        self.assertIn("GitHub API failure while checking newest monitor.yml run", combined)
        self.assertIn("re-dispatch skipped because run freshness is unknown", combined)
        self.assertIn("::warning title=Dispatcher watchdog check failed::", combined)
        self.assertNotIn("stub api failure", combined)
        self.assertNotIn("secret-fixture", combined)
        self.assertNotIn("fixture-token", combined)
        self.assertEqual("", outcome["dispatches"])
        curl_calls = [line for line in outcome["curl_args"].splitlines() if line]
        self.assertEqual(1, len(curl_calls), outcome["curl_args"])
        self.assertIn("GitHub API failure while checking newest monitor.yml run", curl_calls[0])
        self.assertNotIn("secret-fixture", curl_calls[0])

    def test_api_failure_without_webhook_fails_through_controlled_error(self):
        outcome = run_watchdog_step("api_failure", webhook=None)
        combined = outcome["stdout"] + outcome["stderr"]
        self.assertEqual(1, outcome["returncode"], combined)
        self.assertIn("::error title=Dispatcher watchdog check failed::", combined)
        self.assertIn("No DISCORD_LOG_WEBHOOK_URL secret is configured", combined)
        self.assertNotIn("stub api failure", combined)
        self.assertEqual("", outcome["dispatches"])
        self.assertEqual("", outcome["curl_args"])

    def test_successful_fresh_run_exits_zero_without_alert_or_dispatch(self):
        outcome = run_watchdog_step("success", created_at=FRESH_CREATED_AT, redispatch="true")
        combined = outcome["stdout"] + outcome["stderr"]
        self.assertEqual(0, outcome["returncode"], combined)
        self.assertIn("Dispatcher healthy: newest monitor.yml run is 10 min old", combined)
        self.assertNotIn("::warning", combined)
        self.assertNotIn("::error", combined)
        self.assertEqual("", outcome["dispatches"])
        self.assertEqual("", outcome["curl_args"])

    def test_future_timestamps_are_clock_skew_without_a_dispatch(self):
        for stamp in ("2026-01-01T00:20:59Z", "2026-01-01T00:30:00Z"):
            with self.subTest(stamp=stamp):
                outcome = run_watchdog_step("success", created_at=stamp, redispatch="true")
                self.assertEqual(0, outcome["returncode"], outcome)
                self.assertIn("clock-skewed", outcome["stdout"])
                self.assertEqual("", outcome["dispatches"])
                self.assertEqual("", outcome["curl_args"])

    def test_malformed_timestamp_alerts_without_echoing_input_or_dispatching(self):
        for stamp in ("not-a-real-date", "tomorrow", "2026-02-30T00:00:00Z", "9" * 1024):
            with self.subTest(stamp=stamp):
                outcome = run_watchdog_step("success", created_at=stamp, redispatch="true")
                self.assertEqual(0, outcome["returncode"], outcome)
                self.assertIn("unparseable created_at timestamp", outcome["stdout"])
                self.assertIn("re-dispatch skipped", outcome["stdout"])
                self.assertEqual("", outcome["dispatches"])
                self.assertEqual(1, len(outcome["curl_args"].splitlines()))
                self.assertNotIn(stamp, outcome["stdout"] + outcome["stderr"] + outcome["curl_args"])

    def test_malformed_timestamp_without_webhook_fails_without_shell_errors(self):
        outcome = run_watchdog_step("success", created_at="invalid timestamp", webhook=None)
        self.assertEqual(1, outcome["returncode"], outcome)
        self.assertIn("::error title=Dispatcher watchdog check failed::", outcome["stdout"])
        self.assertEqual("", outcome["stderr"])

    def test_threshold_and_empty_history(self):
        for stamp, alerts, summary in (
            ("2025-12-31T23:35:00Z", 0, "45 min old"),
            ("2025-12-31T23:34:00Z", 1, "46 min old"),
            ("", 1, "no monitor.yml run was found"),
        ):
            with self.subTest(stamp=stamp):
                outcome = run_watchdog_step("success", created_at=stamp)
                self.assertEqual(0, outcome["returncode"], outcome)
                self.assertIn(summary, outcome["stdout"])
                self.assertEqual(alerts, len(outcome["curl_args"].splitlines()))

    def test_successful_stale_run_still_redispatches_once_when_enabled(self):
        outcome = run_watchdog_step("success", created_at=STALE_CREATED_AT, redispatch="true")
        combined = outcome["stdout"] + outcome["stderr"]
        self.assertEqual(0, outcome["returncode"], combined)
        self.assertIn("re-dispatched once", combined)
        dispatch_lines = [line for line in outcome["dispatches"].splitlines() if line]
        self.assertEqual(1, len(dispatch_lines), outcome["dispatches"])
        self.assertIn("workflow run monitor.yml", dispatch_lines[0])
        self.assertEqual(1, len([line for line in outcome["curl_args"].splitlines() if line]))

    def test_redispatch_repo_api_failure_is_controlled_and_does_not_dispatch(self):
        outcome = run_watchdog_step(
            "repo_api_failure", created_at=STALE_CREATED_AT, redispatch="true"
        )
        combined = outcome["stdout"] + outcome["stderr"]
        self.assertEqual(0, outcome["returncode"], combined)
        self.assertIn("re-dispatch skipped because GitHub API failure", combined)
        self.assertIn("::warning title=Dispatcher watchdog check failed::", combined)
        self.assertNotIn("stub repository api failure", combined)
        self.assertEqual("", outcome["dispatches"])
        self.assertEqual(1, len([line for line in outcome["curl_args"].splitlines() if line]))

    def test_redispatch_command_failure_is_controlled_after_dispatch_attempt(self):
        outcome = run_watchdog_step(
            "workflow_failure", created_at=STALE_CREATED_AT, redispatch="true"
        )
        combined = outcome["stdout"] + outcome["stderr"]
        self.assertEqual(0, outcome["returncode"], combined)
        self.assertIn("re-dispatch failed", combined)
        self.assertIn("::warning title=Dispatcher watchdog check failed::", combined)
        self.assertNotIn("stub workflow dispatch failure", combined)
        self.assertEqual(1, len([line for line in outcome["dispatches"].splitlines() if line]))
        self.assertEqual(1, len([line for line in outcome["curl_args"].splitlines() if line]))


if __name__ == "__main__":
    unittest.main()
