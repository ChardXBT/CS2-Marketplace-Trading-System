"""Offline harness for the dispatch watchdog workflow shell block."""

from pathlib import Path
import os
import subprocess
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXED_NOW_EPOCH = "1767226800"


def extract_watchdog_run_block():
    lines = (REPO_ROOT / ".github" / "workflows" / "watchdog.yml").read_text(encoding="utf-8").splitlines()
    start = None
    run_indent = None
    for index, line in enumerate(lines):
        if line.strip() == "run: |":
            start = index + 1
            run_indent = len(line) - len(line.lstrip())
            break
    if start is None:
        raise AssertionError("watchdog workflow has no literal run block")
    block = []
    for line in lines[start:]:
        indent = len(line) - len(line.lstrip())
        if line.strip() and indent <= run_indent:
            break
        block.append(line[run_indent + 2:] if line.strip() else "")
    script = "\n".join(block) + "\n"
    if 'date -u -d "$created_at" +%s' not in script:
        raise AssertionError("harness no longer matches the watchdog timestamp calculation")
    return script


DATE_STUB = r"""#!/usr/bin/env python3
import datetime
import os
import sys

if sys.argv[1:] == ["-u", "+%s"]:
    print(os.environ["FIXED_NOW_EPOCH"])
    raise SystemExit(0)
if len(sys.argv) == 5 and sys.argv[1:3] == ["-u", "-d"] and sys.argv[4] == "+%s":
    raw = sys.argv[3]
    try:
        parsed = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        print(f"date: invalid date '{raw}'", file=sys.stderr)
        raise SystemExit(1)
    print(int(parsed.timestamp()))
    raise SystemExit(0)
print("unsupported date stub invocation", file=sys.stderr)
raise SystemExit(2)
"""

GH_STUB = r"""#!/bin/sh
if [ "$1" = "api" ]; then
    printf '%s\n' "$FIXTURE_CREATED_AT"
    exit 0
fi
echo "unsupported gh stub invocation" >&2
exit 2
"""


def run_watchdog(created_at):
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        date_path = bin_dir / "date"
        gh_path = bin_dir / "gh"
        date_path.write_text(DATE_STUB, encoding="utf-8")
        gh_path.write_text(GH_STUB, encoding="utf-8")
        date_path.chmod(0o755)
        gh_path.chmod(0o755)
        script_path = root / "watchdog.sh"
        script_path.write_text(extract_watchdog_run_block(), encoding="utf-8")
        env = os.environ.copy()
        env.update({
            "PATH": f"{bin_dir}{os.pathsep}" + env.get("PATH", ""),
            "FIXTURE_CREATED_AT": created_at,
            "FIXED_NOW_EPOCH": FIXED_NOW_EPOCH,
            "WATCHED_WORKFLOW": "monitor.yml",
            "WATCHDOG_MAX_AGE_MINUTES": "45",
            "WATCHDOG_REDISPATCH": "false",
            "GITHUB_REPOSITORY": "synthetic-owner/synthetic-repo",
            "DISCORD_LOG_WEBHOOK_URL": "",
            "RUN_URL": "https://example.invalid/synthetic-run",
        })
        return subprocess.run(
            ["bash", str(script_path)],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )


class WatchdogWorkflowTests(unittest.TestCase):
    def test_watchdog_permissions_remain_read_only(self):
        text = (REPO_ROOT / ".github" / "workflows" / "watchdog.yml").read_text(encoding="utf-8")
        self.assertIn("    permissions:\n      actions: read\n      contents: read\n", text)
        self.assertNotIn("actions: write", text)

    def test_malformed_created_at_is_bounded_controlled_outcome(self):
        result = run_watchdog("not-a-real-date")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, output)
        self.assertIn("unparseable created_at timestamp", output)
        self.assertIn("::error title=Dispatcher stalled::", output)
        self.assertNotIn("invalid date", output)
        self.assertNotIn("arithmetic", output.lower())

    def test_valid_fresh_created_at_is_healthy(self):
        result = run_watchdog("2026-01-01T00:10:00Z")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Dispatcher healthy: newest monitor.yml run is 10 min old", result.stdout)

    def test_future_clock_skewed_created_at_keeps_negative_age_outcome(self):
        result = run_watchdog("2026-01-01T00:30:00Z")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, output)
        self.assertIn("newest monitor.yml run is -10 min old", output)

    def test_exactly_threshold_created_at_is_healthy(self):
        result = run_watchdog("2025-12-31T23:35:00Z")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("newest monitor.yml run is 45 min old", result.stdout)

    def test_over_threshold_created_at_is_controlled_stalled_outcome(self):
        result = run_watchdog("2025-12-31T23:34:00Z")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, output)
        self.assertIn("newest monitor.yml run is 46 min old", output)
        self.assertIn("::error title=Dispatcher stalled::", output)

    def test_empty_history_is_controlled_stalled_outcome(self):
        result = run_watchdog("")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, output)
        self.assertIn("no monitor.yml run was found", output)
        self.assertIn("::error title=Dispatcher stalled::", output)


if __name__ == "__main__":
    unittest.main()
