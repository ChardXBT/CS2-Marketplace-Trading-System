"""Offline regression tests for the monitor workflow clock-skew shell step."""

from email.utils import formatdate
import os
from pathlib import Path
import subprocess
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXED_NOW = 1_760_000_000
MISSING = object()


def extract_step_block(workflow_text, step_name):
    marker = f"      - name: {step_name}\n"
    start = workflow_text.index(marker)
    end = workflow_text.find("\n      - name:", start + len(marker))
    if end == -1:
        end = len(workflow_text)
    return workflow_text[start:end]


def extract_run_script(step_block):
    marker = "        run: |\n"
    if marker not in step_block:
        raise AssertionError("clock-skew step must keep an inline run block")
    script_lines = []
    for line in step_block.split(marker, 1)[1].splitlines():
        if line.startswith("          "):
            script_lines.append(line[10:])
        elif line == "":
            script_lines.append("")
        else:
            break
    return "\n".join(script_lines) + "\n"


def http_date(epoch):
    return formatdate(epoch, localtime=False, usegmt=True)


class MonitorClockSkewWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow_text = (REPO_ROOT / ".github" / "workflows" / "monitor.yml").read_text(
            encoding="utf-8"
        )
        cls.step_block = extract_step_block(workflow_text, "Check runner clock skew")
        cls.script = extract_run_script(cls.step_block)

    def run_clock_step(self, header=MISSING):
        # Shell functions always win over PATH, including on Git Bash.
        shims = r"""
curl() {
    printf 'HTTP/2 200\r\n'
    if [ "$CURL_DATE_HEADER_PRESENT" = 1 ]; then
        printf 'Date: %s\r\n' "$CURL_DATE_HEADER"
    fi
    printf '\r\n'
}
date() {
    if [ "$#" -eq 2 ] && [ "$1" = "-u" ] && [ "$2" = "+%s" ]; then
        printf '%s\n' "$FIXED_NOW"
    else
        /usr/bin/date "$@"
    fi
}
"""
        env = {
            "PATH": "/usr/bin:/bin",
            "FIXED_NOW": str(FIXED_NOW),
            "CURL_DATE_HEADER_PRESENT": "0" if header is MISSING else "1",
            "CURL_DATE_HEADER": "" if header is MISSING else header,
        }
        bash = "bash"
        if os.name == "nt":
            bash = str(Path(os.environ["ProgramFiles"]) / "Git" / "bin" / "bash.exe")
            env["SystemRoot"] = os.environ["SystemRoot"]
        result = subprocess.run(
            [bash, "-e", "-o", "pipefail"],
            input=(shims + self.script).encode(),
            capture_output=True,
            env=env,
            timeout=15,
            check=False,
        )
        result.stdout = result.stdout.decode()
        result.stderr = result.stderr.decode()
        return result

    def assert_bounded_clean_result(self, result):
        self.assertEqual(
            result.returncode,
            0,
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        self.assertNotIn("syntax error", result.stderr.lower())
        self.assertNotIn("invalid date", result.stderr.lower())
        self.assertEqual(result.stderr, "")

    def test_step_remains_non_blocking_by_design(self):
        self.assertIn("continue-on-error: true", self.step_block)

    def test_valid_utc_date_calculates_zero_skew(self):
        result = self.run_clock_step(http_date(FIXED_NOW))
        self.assert_bounded_clean_result(result)
        self.assertEqual(result.stdout, "Runner clock skew 0s.\n")

    def test_empty_date_header_uses_bounded_warning(self):
        result = self.run_clock_step("")
        self.assert_bounded_clean_result(result)
        self.assertIn("::warning title=Clock skew unknown::", result.stdout)
        self.assertIn("Could not read the api.github.com Date header.", result.stdout)

    def test_missing_date_header_uses_bounded_warning(self):
        result = self.run_clock_step()
        self.assert_bounded_clean_result(result)
        self.assertIn("::warning title=Clock skew unknown::", result.stdout)
        self.assertIn("Could not read the api.github.com Date header.", result.stdout)

    def test_malformed_nonempty_date_uses_bounded_warning_without_arithmetic_error(self):
        result = self.run_clock_step("bogus")
        self.assert_bounded_clean_result(result)
        self.assertIn("::warning title=Clock skew unknown::", result.stdout)
        self.assertIn("Could not parse the api.github.com Date header.", result.stdout)

    def test_future_timestamp_calculates_negative_skew(self):
        result = self.run_clock_step(http_date(FIXED_NOW + 180))
        self.assert_bounded_clean_result(result)
        self.assertIn("::warning title=Runner clock skew::", result.stdout)
        self.assertIn("by -180s.", result.stdout)

    def test_past_timestamp_calculates_positive_skew(self):
        result = self.run_clock_step(http_date(FIXED_NOW - 180))
        self.assert_bounded_clean_result(result)
        self.assertIn("::warning title=Runner clock skew::", result.stdout)
        self.assertIn("by 180s.", result.stdout)

    def test_exactly_minus_120_seconds_is_not_a_warning(self):
        result = self.run_clock_step(http_date(FIXED_NOW + 120))
        self.assert_bounded_clean_result(result)
        self.assertEqual(result.stdout, "Runner clock skew -120s.\n")

    def test_exactly_plus_120_seconds_is_not_a_warning(self):
        result = self.run_clock_step(http_date(FIXED_NOW - 120))
        self.assert_bounded_clean_result(result)
        self.assertEqual(result.stdout, "Runner clock skew 120s.\n")


if __name__ == "__main__":
    unittest.main()
