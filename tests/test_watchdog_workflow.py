"""Offline checks for the dispatcher watchdog workflow shell step."""

from datetime import datetime, timezone
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "watchdog.yml"
FIXED_NOW = int(datetime(2026, 1, 1, 0, 20, tzinfo=timezone.utc).timestamp())
FRESH_CREATED_AT = "2026-01-01T00:10:00Z"
STALE_CREATED_AT = "2025-12-31T23:20:00Z"
WEBHOOK_FIXTURE = "https://discord.invalid/secret-fixture"


DATE_STUB = r'''#!/usr/bin/env python3
import os
import sys
from datetime import datetime

fixed_now = int(os.environ["FIXED_NOW"])
args = sys.argv[1:]
if args == ["-u", "+%s"]:
    print(fixed_now)
elif len(args) == 4 and args[0] == "-u" and args[1] == "-d" and args[3] == "+%s":
    print(int(datetime.fromisoformat(args[2].replace("Z", "+00:00")).timestamp()))
else:
    print("unexpected date arguments: " + repr(args), file=sys.stderr)
    raise SystemExit(64)
'''

GH_STUB = r'''#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ["GH_ARGS_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")

mode = os.environ.get("GH_STUB_MODE", "success")
repository = os.environ["GITHUB_REPOSITORY"]
if args[:1] == ["api"]:
    endpoint = args[1]
    if mode == "api_failure":
        print("stub api failure: raw infrastructure detail", file=sys.stderr)
        raise SystemExit(7)
    if mode == "repo_api_failure" and endpoint == f"repos/{repository}":
        print("stub repository api failure", file=sys.stderr)
        raise SystemExit(7)
    if endpoint.startswith(f"repos/{repository}/actions/workflows/"):
        print(os.environ.get("CREATED_AT", ""))
        raise SystemExit(0)
    if endpoint == f"repos/{repository}":
        print("master")
        raise SystemExit(0)
    print("unexpected gh api endpoint: " + endpoint, file=sys.stderr)
    raise SystemExit(64)
if args[:1] == ["workflow"]:
    with open(os.environ["DISPATCH_LOG"], "a", encoding="utf-8") as handle:
        handle.write(json.dumps(args) + "\n")
    if mode == "workflow_failure":
        print("stub workflow dispatch failure", file=sys.stderr)
        raise SystemExit(7)
    raise SystemExit(0)
print("unexpected gh arguments: " + repr(args), file=sys.stderr)
raise SystemExit(64)
'''

CURL_STUB = r'''#!/bin/sh
printf '%s\n' "$*" >> "$CURL_ARGS_LOG"
cat > /dev/null
exit 0
'''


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


def write_executable(path, content):
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def run_watchdog_step(mode, created_at=FRESH_CREATED_AT, redispatch="false", webhook=WEBHOOK_FIXTURE):
    with tempfile.TemporaryDirectory(prefix="watchdog-workflow-") as temporary:
        root = Path(temporary)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        write_executable(bin_dir / "date", DATE_STUB)
        write_executable(bin_dir / "gh", GH_STUB)
        write_executable(bin_dir / "curl", CURL_STUB)
        script = root / "check.sh"
        script.write_text(extract_watchdog_run_block(), encoding="utf-8")
        gh_args_log = root / "gh-args.log"
        dispatch_log = root / "dispatches.log"
        curl_args_log = root / "curl-args.log"
        env = {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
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
            "GH_ARGS_LOG": str(gh_args_log),
            "DISPATCH_LOG": str(dispatch_log),
            "CURL_ARGS_LOG": str(curl_args_log),
        }
        completed = subprocess.run(
            ["bash", str(script)],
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
            "gh_args": gh_args_log.read_text(encoding="utf-8") if gh_args_log.exists() else "",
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

    def test_successful_stale_run_still_redispatches_once_when_enabled(self):
        outcome = run_watchdog_step("success", created_at=STALE_CREATED_AT, redispatch="true")
        combined = outcome["stdout"] + outcome["stderr"]
        self.assertEqual(0, outcome["returncode"], combined)
        self.assertIn("re-dispatched once", combined)
        dispatch_lines = [line for line in outcome["dispatches"].splitlines() if line]
        self.assertEqual(1, len(dispatch_lines), outcome["dispatches"])
        self.assertEqual("workflow", json.loads(dispatch_lines[0])[0])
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
