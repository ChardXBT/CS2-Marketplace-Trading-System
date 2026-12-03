"""Offline bounds tests for the private workflow-log reporter."""

import builtins
import importlib.util
import os
import re
import tempfile
import unittest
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
        text = ("H" * 20_000) + middle + ("T" * 33_995)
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
                if Path(file) == path and "rb" in mode:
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
        self.assertLessEqual(max(read_sizes), send_private_log.LOG_READ_CHUNK_BYTES)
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


if __name__ == "__main__":
    unittest.main()
