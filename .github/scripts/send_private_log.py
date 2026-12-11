#!/usr/bin/env python3
"""Send the encrypted-run log to Discord without echoing secrets to Actions."""

from __future__ import annotations

import os
import re
import time
import urllib.parse

import requests


MAX_LOG_CHARS = 54_000
HEAD_LOG_CHARS = 9_000
TAIL_LOG_CHARS = MAX_LOG_CHARS - HEAD_LOG_CHARS
LOG_READ_CHUNK_CHARS = 64 * 1024
# Keep enough lookahead for a complete credential prefix. Once the prefix
# matches, token characters can be discarded without buffering the suffix.
TOKEN_LOOKAHEAD = 128
_TOKEN_PATTERNS = {
    "github_classic": (r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}", r"[A-Za-z0-9]*"),
    "github_pat": (r"github_pat_[A-Za-z0-9_]{30,}", r"[A-Za-z0-9_]*"),
    "github_installation": (r"ghs_[0-9]{1,32}_eyJ[A-Za-z0-9._-]+", r"[A-Za-z0-9._-]*"),
    "discord_webhook": (
        r"(?i:https?://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/webhooks/)"
        r"[0-9]{1,32}/[A-Za-z0-9._-]+",
        r"[A-Za-z0-9._-]*",
    ),
    "discord_webhook_path": (r"(?i:/api/webhooks/)[0-9]{1,32}/[A-Za-z0-9._-]+", r"[A-Za-z0-9._-]*"),
}


def configured_secret_values(environment: dict[str, str] | None = None) -> set[str]:
    """Return configured secret strings and webhook fragments to redact."""
    env = os.environ if environment is None else environment
    secrets: set[str] = set()
    for name in (
        "CSFLOAT_API_KEY",
        "DISCORD_WEBHOOK_URL",
        "DISCORD_LOG_WEBHOOK_URL",
        "GIT_CRYPT_KEY",
        "GITHUB_TOKEN",
        "GH_PUSH_TOKEN",
    ):
        configured_secret = str(env.get(name, "") or "")
        secret = configured_secret.strip()
        if configured_secret:
            secrets.add(configured_secret)
        if secret:
            secrets.add(secret)
        if "WEBHOOK" in name and secret:
            try:
                parsed = urllib.parse.urlsplit(secret)
            except ValueError:
                continue
            for fragment in (
                parsed.path,
                parsed.path.rsplit("/", 1)[-1],
                f"{parsed.netloc}{parsed.path}",
            ):
                if len(fragment) >= 8:
                    secrets.add(fragment)

    return secrets


def redact_secrets(value: str, environment: dict[str, str] | None = None) -> str:
    """Use the same credential rules for status text and streamed log files."""
    redactor = StreamingRedactor(environment)
    return redactor.feed(value) + redactor.finish()


class StreamingRedactor:
    """Redact configured values and token formats even across read boundaries."""

    def __init__(self, environment: dict[str, str] | None = None):
        secrets = sorted(configured_secret_values(environment), key=len, reverse=True)
        self.lookahead = max(TOKEN_LOOKAHEAD, len(secrets[0]) if secrets else 0)
        patterns = []
        if secrets:
            patterns.append("(?P<secret>" + "|".join(map(re.escape, secrets)) + ")")
        for group, (pattern, _) in _TOKEN_PATTERNS.items():
            patterns.append(f"(?P<{group}>{pattern})")
        self.pattern = re.compile("|".join(patterns))
        self.buffer = ""
        self.continuation = None

    def feed(self, text: str) -> str:
        if self.continuation:
            end = re.match(self.continuation, text).end()
            if end == len(text):
                return ""
            self.continuation = None
            text = text[end:]
        self.buffer += text
        return self._drain(max(0, len(self.buffer) - self.lookahead))

    def finish(self) -> str:
        return self._drain(len(self.buffer))

    def _drain(self, limit: int) -> str:
        output = []
        pos = 0
        for match in self.pattern.finditer(self.buffer):
            if match.start() >= limit:
                break
            output.append(self.buffer[pos:match.start()])
            group = match.lastgroup
            if group == "secret":
                output.append("[REDACTED]")
            elif group == "discord_webhook":
                output.append("[REDACTED_DISCORD_WEBHOOK]")
            elif group == "discord_webhook_path":
                output.append("/api/webhooks/[REDACTED]")
            else:
                output.append("[REDACTED_GITHUB_TOKEN]")
            pos = match.end()
            if pos == len(self.buffer) and group in _TOKEN_PATTERNS:
                self.continuation = _TOKEN_PATTERNS[group][1]
        output.append(self.buffer[pos:limit])
        self.buffer = self.buffer[max(limit, pos):]
        return "".join(output)


class BoundedLog:
    """Count and retained ends of a redacted log without storing its middle."""

    def __init__(self, total_chars: int, head: str, tail: str, has_non_whitespace: bool):
        self.total_chars = total_chars
        self.head = head
        self.tail = tail
        self.has_non_whitespace = has_non_whitespace

    def complete_text(self) -> str:
        if self.total_chars > HEAD_LOG_CHARS + TAIL_LOG_CHARS:
            raise ValueError("complete text is available only within the retained budget")
        overlap = max(0, len(self.head) + len(self.tail) - self.total_chars)
        return self.head + self.tail[overlap:]


class BoundedLogBuilder:
    def __init__(self) -> None:
        self.total_chars = 0
        self.head_parts: list[str] = []
        self.head_chars = 0
        self.tail_parts: list[str] = []
        self.tail_chars = 0
        self.has_non_whitespace = False

    def append(self, text: str) -> None:
        if not text:
            return
        self.total_chars += len(text)
        if not self.has_non_whitespace and any(not char.isspace() for char in text):
            self.has_non_whitespace = True

        if self.head_chars < HEAD_LOG_CHARS:
            take = min(HEAD_LOG_CHARS - self.head_chars, len(text))
            self.head_parts.append(text[:take])
            self.head_chars += take

        self.tail_parts.append(text)
        self.tail_chars += len(text)
        excess = self.tail_chars - TAIL_LOG_CHARS
        while excess > 0 and self.tail_parts:
            first = self.tail_parts[0]
            if len(first) <= excess:
                self.tail_parts.pop(0)
                self.tail_chars -= len(first)
                excess -= len(first)
            else:
                self.tail_parts[0] = first[excess:]
                self.tail_chars -= excess
                excess = 0

    def finish(self) -> BoundedLog:
        return BoundedLog(
            total_chars=self.total_chars,
            head="".join(self.head_parts),
            tail="".join(self.tail_parts),
            has_non_whitespace=self.has_non_whitespace,
        )


def bounded_log_from_text(text: str) -> BoundedLog:
    builder = BoundedLogBuilder()
    builder.append(text)
    return builder.finish()


def read_log_bounded(
    log_path: str,
    environment: dict[str, str] | None = None,
    chunk_size: int = LOG_READ_CHUNK_CHARS,
) -> BoundedLog:
    """Read, redact, count, and retain a UTF-8 log in bounded memory."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    redactor = StreamingRedactor(environment)
    redacted_retained = BoundedLogBuilder()
    with open(log_path, "r", encoding="utf-8", errors="replace") as handle:
        while True:
            decoded = handle.read(chunk_size)
            if not decoded:
                break
            redacted_retained.append(redactor.feed(decoded))
        redacted_retained.append(redactor.finish())

    return redacted_retained.finish()


def omission_marker(omitted: int) -> str:
    return f"\n\n... {omitted} log characters omitted ...\n\n"


def truncate_bounded_log(bounded: BoundedLog, max_chars: int = MAX_LOG_CHARS) -> str:
    """Render retained text with the omission marker inside the exact budget."""
    if bounded.total_chars <= max_chars:
        return bounded.complete_text()

    marker_base_chars = len(omission_marker(0)) - 1
    retained_chars = max_chars - marker_base_chars - len(str(bounded.total_chars))
    for _ in range(16):
        next_retained = (
            max_chars
            - marker_base_chars
            - len(str(bounded.total_chars - retained_chars))
        )
        if next_retained == retained_chars:
            break
        retained_chars = next_retained
    if retained_chars <= 0:
        raise ValueError("max_chars is too small for a truthful omission marker")

    head_chars = min(len(bounded.head), retained_chars)
    tail_chars = min(len(bounded.tail), retained_chars - head_chars)
    head = bounded.head[:head_chars]
    tail = bounded.tail[len(bounded.tail) - tail_chars :] if tail_chars else ""
    omitted = bounded.total_chars - head_chars - tail_chars
    return head + omission_marker(omitted) + tail


def prepend_log_text(prefix: str, bounded: BoundedLog) -> BoundedLog:
    total_chars = len(prefix) + bounded.total_chars
    if total_chars <= MAX_LOG_CHARS:
        return bounded_log_from_text(prefix + bounded.complete_text())
    return BoundedLog(
        total_chars=total_chars,
        head=(prefix + bounded.head)[:HEAD_LOG_CHARS],
        tail=bounded.tail,
        has_non_whitespace=True,
    )


STATUS_FIELDS = (
    ("job", "JOB_STATUS"),
    ("admission", "ADMISSION_OUTCOME"),
    ("checkout", "CHECKOUT_OUTCOME"),
    ("setup_python", "SETUP_PYTHON_OUTCOME"),
    ("git_crypt", "PREPARE_GIT_CRYPT_OUTCOME"),
    ("dependencies", "DEPENDENCIES_OUTCOME"),
    ("wheelhouse", "WHEELHOUSE_OUTCOME"),
    ("unlock", "UNLOCK_OUTCOME"),
    ("validation", "VALIDATION_OUTCOME"),
    ("monitor", "MONITOR_OUTCOME"),
    ("checkpoint", "CHECKPOINT_OUTCOME"),
)


def workflow_status(environment: dict[str, str] | None = None) -> str:
    """Build a status header only from outcomes the caller actually provided."""
    env = os.environ if environment is None else environment
    parts = []
    for label, variable in STATUS_FIELDS:
        value = str(env.get(variable, "") or "").strip()
        if value:
            parts.append(f"{label}={value}")
    return " ".join(parts) or "unavailable"


def prepare_log_text(bounded: BoundedLog, environment: dict[str, str] | None = None) -> str:
    env = os.environ if environment is None else environment
    if not bounded.has_non_whitespace:
        bounded = bounded_log_from_text("(no output)")
    status = workflow_status(env)
    run_url = env.get("RUN_URL", "")
    prefix = redact_secrets(f"[WORKFLOW STATUS] {status}\n[RUN] {run_url}\n\n", env)
    combined = prepend_log_text(prefix, bounded)
    return truncate_bounded_log(combined).replace("```", "'''")


def main() -> int:
    webhook = os.environ.get("DISCORD_LOG_WEBHOOK_URL", "").strip()
    if not webhook:
        raise SystemExit("DISCORD_LOG_WEBHOOK_URL is not configured")

    try:
        log_path = os.environ.get("RUNTIME_PRIVATE_LOG", "/tmp/bot_output.txt")
        bounded = read_log_bounded(log_path, environment=os.environ)
    except OSError as exc:
        bounded = bounded_log_from_text(
            f"[WORKFLOW] Private run log was unavailable: {type(exc).__name__}"
        )

    log = prepare_log_text(bounded, os.environ)
    chunks = [log[i : i + 1800] for i in range(0, len(log), 1800)]
    chunks = chunks or ["(no output)"]
    failed_chunks = 0
    for index, chunk in enumerate(chunks):
        message = f"**📋 Bot Log [{index + 1}/{len(chunks)}]**\n```\n{chunk}\n```"
        sent = False
        for attempt in range(5):
            wait = min(15, 2**attempt)
            try:
                # Keep the requests transport that delivered this webhook before
                # the private-log hardening change. Discord returns 403 to the
                # runner's default Python-urllib user agent, while the same
                # existing webhook accepts requests' established client profile.
                response = requests.post(
                    webhook,
                    json={"content": message, "allowed_mentions": {"parse": []}},
                    timeout=15,
                )
                status_code = response.status_code
                if status_code in (200, 204):
                    sent = True
                    break
                if status_code == 429:
                    try:
                        body = response.json()
                        retry_after = float(body.get("retry_after", 2))
                    except (ValueError, TypeError):
                        retry_after = 2
                    wait = min(60, max(1, retry_after + 1))
                if 400 <= status_code < 500 and status_code != 429:
                    print(
                        f"Discord HTTP {status_code}; private log endpoint "
                        f"rejected chunk {index + 1}"
                    )
                    break
                print(
                    f"Discord HTTP {status_code}; retrying chunk {index + 1} "
                    f"in {wait}s ({attempt + 1}/5)"
                )
            except (requests.RequestException, OSError, TimeoutError, ValueError) as exc:
                print(
                    f"Discord transport error {type(exc).__name__}; retrying "
                    f"chunk {index + 1} in {wait}s ({attempt + 1}/5)"
                )
            if attempt < 4:
                time.sleep(wait)
        if not sent:
            failed_chunks += 1
            print(f"Chunk {index + 1} was not delivered")
        if index + 1 < len(chunks):
            time.sleep(1)

    if failed_chunks:
        print(
            "::warning title=Private Discord log unavailable::"
            "The monitor result is authoritative; update the dedicated "
            "DISCORD_LOG_WEBHOOK_URL secret to restore private log delivery."
        )
        raise SystemExit(
            f"Discord delivery failed for {failed_chunks}/{len(chunks)} chunks"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
