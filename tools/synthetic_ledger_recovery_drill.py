#!/usr/bin/env python3
"""Offline synthetic ledger backup, projection, and restore drill.

The command uses generated fixture JSON and a temporary plaintext SQLite ledger.
It creates a backup, deletes and rebuilds the mutable projection, restores the
primary after simulated corruption and deletion, and prints only redacted
counts, digests, and statuses. It uses no network, credentials,
accounts, marketplace data, or runtime trading state.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.synthetic_ledger.ledger import (  # noqa: E402
    LedgerValidationError,
    apply_migrations,
    connect,
    create_backup,
    import_fixture,
    ledger_state_digest,
    public_snapshot,
    rebuild_projection,
    restore_ledger_state,
)

RUN_AT = "2026-01-02T03:04:05Z"


def _load_fixture(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _restore_after_primary_loss(primary_path: Path, backup_path: Path, primary_state: str) -> dict:
    if primary_state == "corrupt":
        primary_path.write_bytes(b"synthetic-offline-corrupt-primary")
    elif primary_state == "missing":
        primary_path.unlink()
    else:
        raise ValueError("unknown simulated primary state")

    restored = restore_ledger_state(primary_path, backup_path, RUN_AT)
    conn = connect(primary_path)
    try:
        restored_digest = ledger_state_digest(conn)
    finally:
        conn.close()
    return {
        "simulated_primary_state": primary_state,
        "status": restored["status"],
        "automation_status": "blocked" if restored["automation_blocked"] else "unblocked",
        "recovery_hold_count": restored["recovery_hold_count"],
        "restored_state_digest": restored_digest,
        "verification_status": "matches_backup" if restored_digest == restored["backup_state_digest"] else "differs",
    }


def run_drill(fixture_path: Path, work_dir: Path) -> dict:
    primary_path = work_dir / "synthetic-ledger-primary.sqlite3"
    backup_path = work_dir / "synthetic-ledger-backup.sqlite3"

    conn = connect(primary_path)
    try:
        apply_migrations(conn, RUN_AT)
        imported = import_fixture(conn, _load_fixture(fixture_path), RUN_AT)
        digest_before_loss = ledger_state_digest(conn)
        backup = create_backup(conn, backup_path)
        lost_rows = conn.execute("SELECT COUNT(*) FROM projection_total").fetchone()[0]
        conn.execute("DELETE FROM projection_total")
        conn.commit()
        rebuilt = rebuild_projection(conn)
        digest_after_rebuild = ledger_state_digest(conn)
    finally:
        conn.close()

    restore_steps = [
        _restore_after_primary_loss(primary_path, backup_path, "corrupt"),
        _restore_after_primary_loss(primary_path, backup_path, "missing"),
    ]

    conn = connect(primary_path)
    try:
        final_snapshot = public_snapshot(conn)
    finally:
        conn.close()

    return {
        "schema_version": "synthetic-ledger-recovery-drill/1",
        "generated_by": "offline-synthetic-ledger-recovery-drill",
        "fixture": {
            "operation_rows_seen": imported["operation_rows_seen"],
            "created_count": imported["created_count"],
            "exact_duplicate_count": imported["exact_duplicate_count"],
            "conflict_count": imported["conflict_count"],
            "operation_intent_count": imported["operation_intent_count"],
            "ledger_entry_count": imported["ledger_entry_count"],
        },
        "backup": {
            "state_digest": backup["state_digest"],
            "operation_intent_count": backup["operation_intent_count"],
            "ledger_entry_count": backup["ledger_entry_count"],
        },
        "projection": {
            "lost_rows": lost_rows,
            "rebuilt_rows": len(rebuilt),
            "state_digest_after_rebuild": digest_after_rebuild,
            "rebuild_status": "matches_pre_loss" if digest_after_rebuild == digest_before_loss else "differs",
        },
        "restore": restore_steps,
        "final": {
            "counts": final_snapshot["counts"],
            "state_digest": final_snapshot["state_digest"],
            "verification_status": (
                "matches_backup" if final_snapshot["state_digest"] == backup["state_digest"] else "differs"
            ),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the offline synthetic ledger recovery drill.")
    parser.add_argument("fixture", type=Path, help="synthetic ledger fixture JSON")
    args = parser.parse_args()

    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            summary = run_drill(args.fixture, Path(temp_dir))
    except LedgerValidationError as exc:
        print(f"error:{exc.code}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, json.JSONDecodeError, UnicodeDecodeError):
        print("error:recovery_drill_failed", file=sys.stderr)
        return 2

    print(json.dumps(summary, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
