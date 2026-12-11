#!/usr/bin/env python3
"""Offline synthetic ledger prototype runner.

The command reads generated fixture JSON, applies the plaintext migration to an
ephemeral or caller-selected SQLite file, imports the fixture idempotently, and
prints only a redacted JSON summary. It uses no network, credentials, accounts,
marketplace data, or runtime trading state.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.synthetic_ledger.ledger import (  # noqa: E402
    apply_migrations,
    connect,
    import_fixture,
    ledger_state_digest,
    public_snapshot,
)

RUN_AT = "2026-01-02T03:04:05Z"


def _load_fixture(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def run_fixture(fixture_path: Path, db_path: Path) -> dict:
    conn = connect(db_path)
    try:
        applied = apply_migrations(conn, RUN_AT)
        import_summary = import_fixture(conn, _load_fixture(fixture_path), RUN_AT)
        snapshot = public_snapshot(conn)
        return {
            "schema_version": "synthetic-ledger-run-summary/1",
            "migration_versions": snapshot["migration_versions"],
            "newly_applied_migrations": applied,
            "import": import_summary,
            "counts": snapshot["counts"],
            "state_digest": ledger_state_digest(conn),
        }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the offline synthetic ledger fixture.")
    parser.add_argument("fixture", type=Path, help="synthetic ledger fixture JSON")
    parser.add_argument(
        "--db",
        type=Path,
        help="SQLite database path; defaults to a temporary file that is removed after the run",
    )
    args = parser.parse_args()

    if args.db is not None:
        summary = run_fixture(args.fixture, args.db)
    else:
        with tempfile.TemporaryDirectory() as temp_dir:
            summary = run_fixture(args.fixture, Path(temp_dir) / "synthetic-ledger.sqlite3")
    print(json.dumps(summary, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
