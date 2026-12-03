"""Synthetic format-level redaction checks for private workflow logs."""

import importlib.util
import unittest
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "send_private_log.py"
spec = importlib.util.spec_from_file_location("send_private_log", SCRIPT_PATH)
send_private_log = importlib.util.module_from_spec(spec)
spec.loader.exec_module(send_private_log)


def classic_token(prefix: str) -> str:
    return f"{prefix}_{'Aa1' * 12}"


def fine_grained_token() -> str:
    return f"github_pat_{'Aa1' * 8}_{'Zz9' * 20}"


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

    def test_short_and_non_token_lookalikes_are_not_redacted(self):
        short_classic = f"ghp_{'a' * 19}"
        short_fine_grained = f"github_pat_{'a' * 29}"
        text = (
            f"{short_classic} {short_fine_grained} gho_ ghs_token\n"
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


if __name__ == "__main__":
    unittest.main()
