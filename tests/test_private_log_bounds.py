"""Offline bounds tests for the private workflow-log reporter."""

import builtins
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / ".github" / "scripts" / "send_private_log.py"
spec = importlib.util.spec_from_file_location("send_private_log", SCRIPT_PATH)
send_private_log = importlib.util.module_from_spec(spec)
spec.loader.exec_module(send_private_log)

MAX_CHARS = 54_000
ENV = {
    "JOB_STATUS": "success",
    "ADMISSION_OUTCOME": "success",
    "CHECKOUT_OUTCOME": "success",
    "SETUP_PYTHON_OUTCOME": "success",
    "PREPARE_GIT_CRYPT_OUTCOME": "success",
    "DEPENDENCIES_OUTCOME": "success",
    "UNLOCK_OUTCOME": "success",
    "VALIDATION_OUTCOME": "success",
    "MONITOR_OUTCOME": "success",
    "CHECKPOINT_OUTCOME": "success",
    "RUN_URL": "https://example.invalid/run/1",
}


def write_text(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def report_from_text(text: str, env=None) -> str:
    bounded = send_private_log.bounded_log_from_text(text)
    return send_private_log.prepare_log_text(bounded, env or ENV)


def omitted_count(report: str) -> int:
    match = re.search(r"\.\.\. (\d+) log characters omitted \.\.\.", report)
    if match is None:
        return 0
    return int(match.group(1))


def retained_count(report: str) -> int:
    match = re.search(r"\n\n\.\.\. (\d+) log characters omitted \.\.\.\n\n", report)
    if match is None:
        return len(report)
    return len(report) - len(match.group(0))


class PrivateLogBoundsTests(unittest.TestCase):
    def test_empty_input_reports_no_output_offline(self):
        report = report_from_text("")
        self.assertLessEqual(len(report), MAX_CHARS)
        self.assertIn("(no output)", report)
        self.assertNotIn("log characters omitted", report)

    def test_exactly_at_cap_input_is_not_truncated(self):
        text = "x" * MAX_CHARS
        bounded = send_private_log.bounded_log_from_text(text)
        report = send_private_log.truncate_bounded_log(bounded)
        self.assertEqual(len(report), MAX_CHARS)
        self.assertNotIn("log characters omitted", report)
        self.assertEqual(report, text)

    def test_cap_plus_one_input_fits_cap_preserves_ends_and_counts_omission(self):
        middle = "MIDDLE"
        text = ("H" * 9_000) + middle + ("T" * 44_995)
        self.assertEqual(len(text), MAX_CHARS + 1)
        bounded = send_private_log.bounded_log_from_text(text)
        report = send_private_log.truncate_bounded_log(bounded)
        self.assertLessEqual(len(report), MAX_CHARS)
        self.assertTrue(report.startswith("H" * 100))
        self.assertTrue(report.endswith("T" * 100))
        self.assertNotIn(middle, report)
        self.assertEqual(omitted_count(report), len(text) - retained_count(report))

    def test_large_sparse_input_is_counted_exactly_and_truncated_within_cap(self):
        pieces = []
        for index in range(250):
            pieces.append(f"line-{index:04d}\n")
            pieces.append(" " * 700)
        text = "HEAD" + "".join(pieces) + "é🙂TAIL"
        bounded = send_private_log.bounded_log_from_text(text)
        report = send_private_log.truncate_bounded_log(bounded)
        self.assertLessEqual(len(report), MAX_CHARS)
        self.assertTrue(report.startswith("HEADline-0000"))
        self.assertTrue(report.endswith("é🙂TAIL"))
        self.assertEqual(omitted_count(report), len(text) - retained_count(report))

    def test_unicode_counts_characters_not_bytes(self):
        text = "é🙂" * (MAX_CHARS // 2)
        self.assertEqual(len(text), MAX_CHARS)
        self.assertGreater(len(text.encode("utf-8")), MAX_CHARS)
        bounded = send_private_log.bounded_log_from_text(text)
        report = send_private_log.truncate_bounded_log(bounded)
        self.assertEqual(report, text)
        self.assertLessEqual(len(report), MAX_CHARS)

    def test_triple_backticks_are_neutralized_after_truncation(self):
        text = "before```middle" + ("x" * (MAX_CHARS + 100)) + "```after"
        report = report_from_text(text)
        self.assertNotIn("```", report)
        self.assertIn("before'''middle", report)
        self.assertTrue(report.endswith("'''after"))
        self.assertLessEqual(len(report), MAX_CHARS)


    def test_cap_boundary_lengths_remain_exact_and_truthful(self):
        for length in (MAX_CHARS - 1, MAX_CHARS, MAX_CHARS + 1, MAX_CHARS + 2, 100_000):
            with self.subTest(length=length):
                text = "x" * length
                bounded = send_private_log.bounded_log_from_text(text)
                report = send_private_log.truncate_bounded_log(bounded)
                self.assertLessEqual(len(report), MAX_CHARS)
                if length <= MAX_CHARS:
                    self.assertEqual(report, text)
                else:
                    self.assertEqual(len(report), MAX_CHARS)
                    self.assertEqual(omitted_count(report), length - retained_count(report))

    def test_whitespace_only_large_input_is_reported_as_empty(self):
        text = " \t\n" * 30_000
        report = report_from_text(text)
        self.assertIn("(no output)", report)
        self.assertNotIn("log characters omitted", report)
        self.assertLessEqual(len(report), MAX_CHARS)

    def test_malformed_utf8_uses_replacement_without_unbounded_reads(self):
        payload = b"before\xff\xfe" + ("é🙂" * 100).encode("utf-8") + b"after"
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "malformed.log"
            path.write_bytes(payload)
            bounded = send_private_log.read_log_bounded(path, environment={}, chunk_size=3)
        expected = payload.decode("utf-8", errors="replace")
        self.assertEqual(bounded.total_chars, len(expected))
        self.assertEqual(bounded.complete_text(), expected)


    def test_text_mode_preserves_universal_newline_semantics(self):
        payload = b"one\r\ntwo\rthree\n"
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "newlines.log"
            path.write_bytes(payload)
            bounded = send_private_log.read_log_bounded(path, environment={}, chunk_size=4)
        self.assertEqual(bounded.complete_text(), "one\ntwo\nthree\n")

    def test_discord_webhook_redaction_survives_read_chunk_boundaries(self):
        webhook = "https://discord.com/api/webhooks/123456789012345678/token.value_-"
        text = "prefix " + webhook + " suffix"
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "webhook.log"
            write_text(path, text)
            bounded = send_private_log.read_log_bounded(path, environment={}, chunk_size=5)
        redacted = bounded.complete_text()
        self.assertNotIn("token.value_-", redacted)
        self.assertIn("[REDACTED_DISCORD_WEBHOOK]", redacted)
        self.assertTrue(redacted.startswith("prefix "))
        self.assertTrue(redacted.endswith(" suffix"))


    def test_workflow_prefix_is_redacted_before_output(self):
        secret = "prefix-secret-value"
        env = {**ENV, "RUN_URL": f"https://example.invalid/{secret}", "CSFLOAT_API_KEY": secret}
        report = report_from_text("safe log", env)
        self.assertNotIn(secret, report)
        self.assertIn("[REDACTED]", report)

    def test_reader_uses_fixed_size_chunks_and_bounded_retention(self):
        text = ("abcdefgh" * 30_000) + "end"
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "large.log"
            write_text(path, text)
            read_sizes = []
            real_open = builtins.open

            class TrackingReader:
                def __init__(self, wrapped):
                    self.wrapped = wrapped

                def read(self, size=-1):
                    read_sizes.append(size)
                    return self.wrapped.read(size)

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, traceback):
                    self.wrapped.close()
                    return False

            def tracking_open(file, mode="r", *args, **kwargs):
                wrapped = real_open(file, mode, *args, **kwargs)
                if Path(file) == path and "r" in mode and "b" not in mode:
                    return TrackingReader(wrapped)
                return wrapped

            try:
                builtins.open = tracking_open
                bounded = send_private_log.read_log_bounded(path, environment={})
            finally:
                builtins.open = real_open

        self.assertTrue(read_sizes)
        self.assertNotIn(-1, read_sizes)
        self.assertNotIn(0, read_sizes)
        self.assertLessEqual(max(read_sizes), send_private_log.LOG_READ_CHUNK_CHARS)
        self.assertEqual(bounded.total_chars, len(text))
        self.assertLessEqual(len(bounded.head), send_private_log.HEAD_LOG_CHARS)
        self.assertLessEqual(len(bounded.tail), send_private_log.TAIL_LOG_CHARS)

    def test_streaming_redaction_covers_secret_split_across_read_chunks(self):
        secret = "split-secret-value"
        chunk_size = 8
        prefix_len = chunk_size - 3
        text = ("a" * prefix_len) + secret + ("z" * 100)
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "secret.log"
            write_text(path, text)
            bounded = send_private_log.read_log_bounded(
                path,
                environment={"CSFLOAT_API_KEY": secret},
                chunk_size=chunk_size,
            )
        report = report_from_text(bounded.complete_text(), {**ENV, "CSFLOAT_API_KEY": secret})
        self.assertNotIn(secret, report)
        self.assertIn("[REDACTED]", report)


    def test_main_posts_one_redacted_offline_report_to_local_webhook(self):
        secret = "local-entrypoint-secret"
        requests_received = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                requests_received.append(json.loads(body.decode("utf-8"))["content"])
                self.send_response(204)
                self.end_headers()

            def log_message(self, format, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                log_path = Path(tmpdir) / "entrypoint.log"
                write_text(log_path, f"before {secret}```after")
                env = os.environ.copy()
                env.update(ENV)
                env.update(
                    {
                        "DISCORD_LOG_WEBHOOK_URL": (
                            f"http://127.0.0.1:{server.server_port}/api/webhooks/123456789012345678/token"
                        ),
                        "RUNTIME_PRIVATE_LOG": str(log_path),
                        "CSFLOAT_API_KEY": secret,
                    }
                )
                result = subprocess.run(
                    [sys.executable, str(SCRIPT_PATH)],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=10,
                    check=False,
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(len(requests_received), 1)
        content = requests_received[0]
        self.assertIn("before [REDACTED]'''after", content)
        self.assertNotIn(secret, content)
        self.assertNotIn("```\nbefore", content)


if __name__ == "__main__":
    unittest.main()
