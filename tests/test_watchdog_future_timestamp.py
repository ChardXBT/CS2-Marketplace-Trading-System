"""Offline regression tests for future timestamps in the dispatch watchdog."""

from datetime import datetime, timezone
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "watchdog.yml"
FIXED_NOW = int(datetime(2026, 1, 1, 0, 20, tzinfo=timezone.utc).timestamp())
WEBHOOK_FIXTURE = "https://discord.invalid/watchdog-fixture"


DATE_STUB = """#!/bin/sh
if [ "$#" -eq 2 ] && [ "$1" = "-u" ] && [ "$2" = "+%s" ]; then
  printf '%s\\n' "$FIXED_NOW"
  exit 0
fi
exec /usr/bin/date "$@"
"""

GH_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$GH_ARGS_LOG"
if [ "$1" = "api" ]; then
  printf '%s\\n' "$CREATED_AT"
  exit 0
fi
if [ "$1" = "workflow" ]; then
  printf '%s\\n' "$*" >> "$DISPATCH_LOG"
  exit 0
fi
echo "unexpected gh arguments: $*" >&2
exit 64
"""

CURL_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$CURL_ARGS_LOG"
cat > /dev/null
exit 0
"""


def iso_timestamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def extract_watchdog_run_block():
    lines = WORKFLOW_PATH.read_text(encoding="utf-8").splitlines()
    step_index = next(
        index
        for index, line in enumerate(lines)
        if "- name: Check newest dispatched run" in line
    )
    run_index = next(
        index
        for index in range(step_index, len(lines))
        if lines[index].strip() == "run: |"
    )
    run_indent = len(lines[run_index]) - len(lines[run_index].lstrip(" "))
    content_indent = run_indent + 2
    block = []
    for line in lines[run_index + 1 :]:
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


def run_watchdog_step(created_at):
    with tempfile.TemporaryDirectory(prefix="watchdog-future-") as temporary:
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
            "WATCHDOG_REDISPATCH": "false",
            "DISCORD_LOG_WEBHOOK_URL": WEBHOOK_FIXTURE,
            "RUN_URL": "https://example.invalid/watchdog-run",
            "GH_TOKEN": "fixture-token",
            "CREATED_AT": created_at or "",
            "GH_ARGS_LOG": str(gh_args_log),
            "DISPATCH_LOG": str(dispatch_log),
            "CURL_ARGS_LOG": str(curl_args_log),
        }
        completed = subprocess.run(
            ["/bin/bash", str(script)],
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
            "dispatches": dispatch_log.read_text(encoding="utf-8")
            if dispatch_log.exists()
            else "",
            "curl_args": curl_args_log.read_text(encoding="utf-8")
            if curl_args_log.exists()
            else "",
        }


def combined_output(outcome):
    return outcome["stdout"] + outcome["stderr"]


class WatchdogFutureTimestampTests(unittest.TestCase):
    def test_permissions_remain_read_only(self):
        workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertIn("permissions:\n      actions: read\n      contents: read", workflow)
        self.assertNotIn("actions: write", workflow)

    def test_future_timestamp_is_fresh_clock_skewed_evidence(self):
        outcome = run_watchdog_step(iso_timestamp(FIXED_NOW + 600))
        combined = combined_output(outcome)
        self.assertEqual(0, outcome["returncode"], combined)
        self.assertIn("Dispatcher healthy:", combined)
        self.assertIn("clock-skewed", combined)
        self.assertNotIn("Dispatcher stalled", combined)
        self.assertNotIn("-10 min old", combined)
        self.assertEqual("", outcome["curl_args"])
        self.assertEqual("", outcome["dispatches"])

    def test_subminute_future_timestamp_remains_healthy(self):
        outcome = run_watchdog_step(iso_timestamp(FIXED_NOW + 59))
        combined = combined_output(outcome)
        self.assertEqual(0, outcome["returncode"], combined)
        self.assertIn("Dispatcher healthy:", combined)
        self.assertNotIn("Dispatcher stalled", combined)
        self.assertEqual("", outcome["curl_args"])

    def test_exactly_threshold_age_remains_healthy(self):
        outcome = run_watchdog_step(iso_timestamp(FIXED_NOW - 45 * 60))
        combined = combined_output(outcome)
        self.assertEqual(0, outcome["returncode"], combined)
        self.assertIn("Dispatcher healthy: newest monitor.yml run is 45 min old", combined)
        self.assertNotIn("Dispatcher stalled", combined)
        self.assertEqual("", outcome["curl_args"])

    def test_one_minute_over_threshold_remains_stalled(self):
        outcome = run_watchdog_step(iso_timestamp(FIXED_NOW - 46 * 60))
        combined = combined_output(outcome)
        self.assertEqual(0, outcome["returncode"], combined)
        self.assertIn("newest monitor.yml run is 46 min old", combined)
        self.assertIn("::warning title=Dispatcher stalled::", combined)
        self.assertEqual(1, len(outcome["curl_args"].splitlines()))
        self.assertEqual("", outcome["dispatches"])

    def test_empty_run_history_still_alerts(self):
        outcome = run_watchdog_step(None)
        combined = combined_output(outcome)
        self.assertEqual(0, outcome["returncode"], combined)
        self.assertIn("no monitor.yml run was found", combined)
        self.assertIn("::warning title=Dispatcher stalled::", combined)
        self.assertEqual(1, len(outcome["curl_args"].splitlines()))


if __name__ == "__main__":
    unittest.main()
