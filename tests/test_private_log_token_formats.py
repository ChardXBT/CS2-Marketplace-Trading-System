"""Synthetic format-level redaction checks for private workflow logs."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "send_private_log.py"
spec = importlib.util.spec_from_file_location("send_private_log", SCRIPT_PATH)
send_private_log = importlib.util.module_from_spec(spec)
spec.loader.exec_module(send_private_log)


def classic_token(prefix: str) -> str:
    return f"{prefix}_{'Aa1' * 12}"


def fine_grained_token() -> str:
    return f"github_pat_{'Aa1' * 8}_{'Zz9' * 20}"


def stateless_installation_token() -> str:
    header = f"eyJ{'Aa1-' * 6}"
    payload = "Bb2_" * 90
    signature = "Cc3-" * 22
    return f"ghs_123456_{header}.{payload}.{signature}"


class PrivateLogTokenFormatTests(unittest.TestCase):
    def test_classic_github_token_prefixes_are_redacted(self):
        for prefix in ("ghs", "gho", "ghp", "ghu", "ghr"):
            token = classic_token(prefix)
            with self.subTest(prefix=prefix):
                redacted = send_private_log.redact_secrets(
                    f"before {token} after",
                    {},
                )
                self.assertNotIn(token, redacted)
                self.assertEqual(redacted, "before [REDACTED_GITHUB_TOKEN] after")

    def test_fine_grained_github_token_format_is_redacted(self):
        token = fine_grained_token()
        redacted = send_private_log.redact_secrets(f"before {token} after", {})
        self.assertNotIn(token, redacted)
        self.assertEqual(redacted, "before [REDACTED_GITHUB_TOKEN] after")

    def test_stateless_installation_token_format_is_redacted(self):
        token = stateless_installation_token()
        redacted = send_private_log.redact_secrets(f"before {token} after", {})
        self.assertNotIn(token, redacted)
        self.assertEqual(redacted, "before [REDACTED_GITHUB_TOKEN] after")

    def test_embedded_multiline_and_case_adjacent_tokens_are_redacted(self):
        embedded = classic_token("ghp")
        multiline = fine_grained_token()
        log = (
            f"noise lowercase{embedded}UPPERCASE\n"
            f"next line ({multiline}) end"
        )
        redacted = send_private_log.redact_secrets(log, {})
        self.assertNotIn(embedded, redacted)
        self.assertNotIn(multiline, redacted)
        self.assertEqual(redacted.count("[REDACTED_GITHUB_TOKEN]"), 2)
        self.assertIn("noise lowercase", redacted)
        self.assertIn("next line", redacted)

    def test_duplicate_tokens_are_all_redacted(self):
        token = classic_token("gho")
        redacted = send_private_log.redact_secrets(f"{token}\n{token}", {})
        self.assertNotIn(token, redacted)
        self.assertEqual(redacted.count("[REDACTED_GITHUB_TOKEN]"), 2)

    def test_short_and_non_token_lookalikes_are_not_redacted(self):
        short_classic = f"ghp_{'a' * 19}"
        short_fine_grained = f"github_pat_{'a' * 29}"
        text = (
            f"{short_classic} {short_fine_grained} gho_ ghs_token "
            "ghs_123456_not-a-jwt\n"
            "ordinary prose about ghp tokens and github_pat formats stays readable"
        )
        self.assertEqual(send_private_log.redact_secrets(text, {}), text)

    def test_empty_unicode_and_large_ordinary_text_are_unchanged(self):
        self.assertEqual(send_private_log.redact_secrets("", {}), "")
        text = "plain é scan\n" + ("ordinary GitHub prose without credentials. " * 200)
        self.assertEqual(send_private_log.redact_secrets(text, {}), text)

    def test_existing_marketplace_and_discord_redaction_still_passes(self):
        marketplace_key = "synthetic-marketplace-key-123"
        webhook = "https://discord.com/api/webhooks/123456789012345678/synthetic-webhook-token"
        redacted = send_private_log.redact_secrets(
            f"key={marketplace_key} webhook={webhook}",
            {
                "CSFLOAT_API_KEY": marketplace_key,
                "DISCORD_WEBHOOK_URL": webhook,
            },
        )
        self.assertNotIn(marketplace_key, redacted)
        self.assertNotIn("synthetic-webhook-token", redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_large_input_redacts_credentials_across_chunk_and_retention_boundaries(self):
        tokens = [
            classic_token("ghs"),
            fine_grained_token(),
            stateless_installation_token(),
            "ghs_123456_eyJ" + "x" * 70_000 + ".payload.signature",
        ]
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "large.log"
            for token in tokens:
                with self.subTest(length=len(token)):
                    path.write_text(
                        "before " + token + " " + "z" * 70_000 + " " + token + " <push-helper> after",
                        encoding="utf-8",
                    )
                    bounded = send_private_log.read_log_bounded(
                        path, {"GH_PUSH_TOKEN": "<push-helper>"}, chunk_size=4093
                    )
                    report = send_private_log.truncate_bounded_log(bounded)
                    self.assertTrue(report.startswith("before [REDACTED_GITHUB_TOKEN] z"))
                    self.assertTrue(report.endswith("z [REDACTED_GITHUB_TOKEN] [REDACTED] after"))
                    self.assertNotIn(token[-16:], report)
                    self.assertLessEqual(len(report), 54_000)

    def test_script_entry_point_posts_only_redacted_synthetic_tokens_to_local_webhook(self):
        payloads = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payloads.append(json.loads(self.rfile.read(length).decode("utf-8")))
                self.send_response(204)
                self.end_headers()

            def log_message(self, format, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            classic = classic_token("ghs")
            fine_grained = fine_grained_token()
            stateless = stateless_installation_token()
            marketplace_key = "synthetic-marketplace-key-123"
            with tempfile.TemporaryDirectory() as tempdir:
                log_path = Path(tempdir) / "private.log"
                log_path.write_text(
                    f"first {classic}\nsecond {fine_grained}\nstateless {stateless}\nkey {marketplace_key}\n",
                    encoding="utf-8",
                )
                webhook = f"http://127.0.0.1:{server.server_port}/api/webhooks/1/local-test"
                env = {
                    "HOME": os.environ.get("HOME", ""),
                    "PATH": os.environ.get("PATH", ""),
                    "PYTHONIOENCODING": "utf-8",
                    "DISCORD_LOG_WEBHOOK_URL": webhook,
                    "CSFLOAT_API_KEY": marketplace_key,
                    "RUNTIME_PRIVATE_LOG": str(log_path),
                }
                if os.name == "nt":
                    env["SystemRoot"] = os.environ["SystemRoot"]
                result = subprocess.run(
                    [sys.executable, str(SCRIPT_PATH)],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        content = "".join(payload["content"] for payload in payloads)
        self.assertNotIn(classic, content)
        self.assertNotIn(fine_grained, content)
        self.assertNotIn(stateless, content)
        self.assertNotIn(marketplace_key, content)
        self.assertEqual(content.count("[REDACTED_GITHUB_TOKEN]"), 3)
        self.assertIn("[REDACTED]", content)


if __name__ == "__main__":
    unittest.main()
