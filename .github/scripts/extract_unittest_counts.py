#!/usr/bin/env python3
"""Print aggregate unittest counts without exposing private test output."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
from typing import TextIO


SEPARATOR = "-" * 70
RAN_RE = re.compile(r"^Ran (?P<run>0|[1-9][0-9]*) tests? in (?:0|[1-9][0-9]*)\.[0-9]{3}s$")
STATUS_RE = re.compile(r"^(?P<status>OK|FAILED|NO TESTS RAN)(?: \((?P<details>.*)\))?$")
DETAIL_RE = re.compile(r"^(?P<name>[a-z ]+)=(?P<count>0|[1-9][0-9]*)$")
DETAIL_NAMES = {
    "failures",
    "errors",
    "skipped",
    "expected failures",
    "unexpected successes",
}


def _parse_details(details: str | None, status: str) -> dict[str, int]:
    counts = {name: 0 for name in DETAIL_NAMES}
    if details is None:
        if status == "FAILED":
            raise ValueError("FAILED status is missing count details")
        return counts
    if not details.strip():
        raise ValueError("empty count details")

    seen = set()
    for item in details.split(", "):
        match = DETAIL_RE.fullmatch(item)
        if match is None:
            raise ValueError("malformed count detail")
        name = match.group("name")
        if name not in DETAIL_NAMES:
            raise ValueError("unknown count detail")
        if name in seen:
            raise ValueError("duplicate count detail")
        seen.add(name)
        counts[name] = int(match.group("count"))
    return counts


def parse_unittest_counts(text: str) -> dict[str, int]:
    """Parse the final stdlib unittest summary, failing closed when malformed."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty unittest output")

    lines = text.rstrip().splitlines()
    if len(lines) < 4:
        raise ValueError("incomplete unittest output")
    separator, ran_line, blank_line, status_line = lines[-4:]
    if separator != SEPARATOR:
        raise ValueError("missing unittest separator")
    if blank_line != "":
        raise ValueError("missing blank line before unittest status")

    ran_match = RAN_RE.fullmatch(ran_line)
    if ran_match is None:
        raise ValueError("malformed unittest run-count line")
    status_match = STATUS_RE.fullmatch(status_line)
    if status_match is None:
        raise ValueError("malformed unittest status line")

    counts = _parse_details(status_match.group("details"), status_match.group("status"))
    failure_like = counts["failures"] + counts["errors"] + counts["unexpected successes"]
    if status_match.group("status") == "OK" and failure_like:
        raise ValueError("OK status cannot report failures or errors")
    if status_match.group("status") == "FAILED" and not failure_like:
        raise ValueError("FAILED status is missing a failure-like count")

    run = int(ran_match.group("run"))
    if status_match.group("status") == "NO TESTS RAN" and (run or status_match.group("details")):
        raise ValueError("NO TESTS RAN cannot report any results")

    return {
        "run": run,
        "failures": counts["failures"],
        "errors": counts["errors"],
        "skipped": counts["skipped"],
    }


def format_counts(counts: dict[str, int]) -> str:
    return (
        f"Unit test counts: run={counts['run']} failures={counts['failures']} "
        f"errors={counts['errors']} skipped={counts['skipped']}"
    )


def main(argv: list[str] | None = None, stderr: TextIO | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log_path", type=Path)
    args = parser.parse_args(argv)
    error_stream = sys.stderr if stderr is None else stderr

    try:
        text = args.log_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        print(
            "Unit test counts unavailable: private unittest log is unreadable",
            file=error_stream,
        )
        return 2

    try:
        counts = parse_unittest_counts(text)
    except ValueError:
        print(
            "Unit test counts unavailable: unittest summary is missing or malformed",
            file=error_stream,
        )
        return 2

    print(format_counts(counts))
    if counts["run"] == 0:
        print(
            "Unit test counts invalid: unittest discovery collected zero tests",
            file=error_stream,
        )
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
