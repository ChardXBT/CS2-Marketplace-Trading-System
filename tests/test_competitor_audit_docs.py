"""Consistency checks for public competitor-audit documentation."""

from pathlib import Path
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
LEDGER_DOC = "docs/competitor-audit/LEDGER_IDEMPOTENCY_REVIEW.md"


def competitor_audit_plaintext_exceptions(gitattributes_text):
    """Return competitor-audit plaintext exception lines from .gitattributes text."""
    exceptions = []
    for line in gitattributes_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("/docs/competitor-audit/") and stripped.endswith("!filter !diff"):
            exceptions.append(stripped)
    return exceptions


class CompetitorAuditDocumentationTests(unittest.TestCase):
    def test_ledger_review_acknowledges_current_public_operation_contract(self):
        text = (REPO_ROOT / LEDGER_DOC).read_text(encoding="utf-8")
        self.assertIn("src/market_contracts/operations.py", text)
        self.assertIn("tests/test_market_contracts.py", text)
        self.assertNotIn("implementation is not public plaintext", text)

    def test_ledger_review_uses_exact_public_plaintext_exceptions(self):
        gitattributes_text = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
        exceptions = competitor_audit_plaintext_exceptions(gitattributes_text)
        self.assertIn("/docs/competitor-audit/LEDGER_IDEMPOTENCY_REVIEW.md !filter !diff", exceptions)
        self.assertIn("/tests/test_competitor_audit_docs.py !filter !diff", gitattributes_text.splitlines())
        self.assertNotIn("/docs/competitor-audit/** !filter !diff", exceptions)

    def test_ledger_review_is_plain_utf8_without_ciphertext_null_bytes(self):
        raw = (REPO_ROOT / LEDGER_DOC).read_bytes()
        self.assertNotIn(b"\x00", raw)
        self.assertTrue(raw.decode("utf-8").startswith("# Ledger and idempotency review"))

    def test_plaintext_exception_parser_handles_empty_comments_and_nonmatching_lines(self):
        self.assertEqual(competitor_audit_plaintext_exceptions(""), [])
        self.assertEqual(competitor_audit_plaintext_exceptions("# /docs/competitor-audit/x !filter !diff"), [])
        self.assertEqual(competitor_audit_plaintext_exceptions("/docs/other/x.md !filter !diff"), [])
        self.assertEqual(competitor_audit_plaintext_exceptions("/docs/competitor-audit/x.md"), [])

    def test_plaintext_exception_parser_preserves_exact_paths(self):
        text = "/docs/competitor-audit/LEDGER_IDEMPOTENCY_REVIEW.md !filter !diff\n/docs/competitor-audit/** !filter !diff\n"
        self.assertEqual(
            competitor_audit_plaintext_exceptions(text),
            [
                "/docs/competitor-audit/LEDGER_IDEMPOTENCY_REVIEW.md !filter !diff",
                "/docs/competitor-audit/** !filter !diff",
            ],
        )


if __name__ == "__main__":
    unittest.main()
