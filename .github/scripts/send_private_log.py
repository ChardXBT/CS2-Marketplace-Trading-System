#!/usr/bin/env python3
"""Send the encrypted-run log to Discord without echoing secrets to Actions."""

from __future__ import annotations

import codecs
import os
import re
import time
import urllib.parse

import requests


MAX_LOG_CHARS = 54_000
HEAD_LOG_CHARS = 9_000
TAIL_LOG_CHARS = MAX_LOG_CHARS - HEAD_LOG_CHARS
LOG_READ_CHUNK_BYTES = 64 * 1024
# Discord webhook tokens are far shorter than this in practice. The bound keeps
# streaming redaction memory fixed while token-continuation state handles any
# additional token characters without buffering them.
MAX_WEBHOOK_TOKEN_CHARS = 4_096
WEBHOOK_ID_CHARS = 32
_TOKEN_CHARACTERS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-"
)


def configured_secret_values(environment: dict[str, str] | None = None) -> set[str]:
    """Return configured secret strings and webhook fragments to redact."""
    env = os.environ if environment is None else environment
    secrets: set[str] = set()
    for name in (
        "CSFLOAT_API_KEY",
        "DISCORD_WEBHOOK_URL",
        "DISCORD_LOG_WEBHOOK_URL",
    ):
        secret = str(env.get(name, "") or "").strip()
        if len(secret) >= 8:
            secrets.add(secret)
        if "WEBHOOK" in name and secret:
            parsed = urllib.parse.urlsplit(secret)
            for fragment in (
                parsed.path,
                parsed.path.rsplit("/", 1)[-1],
                f"{parsed.netloc}{parsed.path}",
            ):
                if len(fragment) >= 8:
                    secrets.add(fragment)
    return secrets


def redact_secrets(value: str, environment: dict[str, str] | None = None) -> str:
    """Remove configured secrets and Discord webhook paths from log text."""
    redacted = value
    for secret in sorted(configured_secret_values(environment), key=len, reverse=True):
        redacted = redacted.replace(secret, "[REDACTED]")
    redacted = re.sub(
        r"https?://(?:(?:canary|ptb)\.)?(?:discord(?:app)?\.com)/api/webhooks/"
        r"[0-9]+/[A-Za-z0-9._-]+",
        "[REDACTED_DISCORD_WEBHOOK]",
        redacted,
        flags=re.IGNORECASE,
    )
    redacted = re.sub(
        r"/api/webhooks/[0-9]+/[A-Za-z0-9._-]+",
        "/api/webhooks/[REDACTED]",
        redacted,
        flags=re.IGNORECASE,
    )
    return redacted


def _stream_redaction_pattern(environment: dict[str, str] | None = None):
    token = rf"[A-Za-z0-9._-]{{1,{MAX_WEBHOOK_TOKEN_CHARS}}}"
    webhook_id = rf"[0-9]{{1,{WEBHOOK_ID_CHARS}}}"
    parts = []
    secrets = sorted(configured_secret_values(environment), key=len, reverse=True)
    if secrets:
        parts.append("(?P<secret>" + "|".join(re.escape(secret) for secret in secrets) + ")")
    parts.append(
        "(?P<discord_webhook>"
        r"(?i:https?://(?:(?:canary|ptb)\.)?(?:discord(?:app)?\.com)/api/webhooks/"
        + webhook_id
        + "/"
        + token
        + "))"
    )
    parts.append(
        "(?P<discord_webhook_path>"
        r"(?i:/api/webhooks/"
        + webhook_id
        + "/"
        + token
        + "))"
    )
    longest_secret = max((len(secret) for secret in secrets), default=0)
    max_pattern_chars = max(
        longest_secret,
        MAX_WEBHOOK_TOKEN_CHARS + WEBHOOK_ID_CHARS + 128,
    )
    return re.compile("|".join(parts)), max_pattern_chars


def _stream_replacement(match: re.Match[str]) -> str:
    groups = match.groupdict()
    if groups.get("secret") is not None:
        return "[REDACTED]"
    if groups.get("discord_webhook") is not None:
        return "[REDACTED_DISCORD_WEBHOOK]"
    return "/api/webhooks/[REDACTED]"


class StreamingRedactor:
    """Apply bounded-memory streaming redaction to decoded log text."""

    def __init__(self, environment: dict[str, str] | None = None):
        self.pattern, self.max_pattern_chars = _stream_redaction_pattern(environment)
        self.buffer = ""
        self.discarding_token_continuation = False

    def feed(self, text: str) -> str:
        if text:
            self.buffer += text
        return self._drain(final=False)

    def finish(self) -> str:
        return self._drain(final=True)

    def _discard_token_continuation(self) -> None:
        if not self.discarding_token_continuation:
            return
        end = 0
        while end < len(self.buffer) and self.buffer[end] in _TOKEN_CHARACTERS:
            end += 1
        self.buffer = self.buffer[end:]
        # An empty buffer keeps the state so a token split across reads remains
        # part of the same match. The first non-token character ends it.
        if self.buffer and self.buffer[0] not in _TOKEN_CHARACTERS:
            self.discarding_token_continuation = False

    def _drain(self, final: bool) -> str:
        output: list[str] = []
        while True:
            self._discard_token_continuation()
            if not self.buffer:
                break
            if final:
                process_limit = len(self.buffer)
            else:
                process_limit = len(self.buffer) - self.max_pattern_chars
                if process_limit <= 0:
                    break

            match = self.pattern.search(self.buffer)
            if match is not None and match.start() < process_limit:
                output.append(self.buffer[: match.start()])
                output.append(_stream_replacement(match))
                if (
                    match.groupdict().get("discord_webhook") is not None
                    or match.groupdict().get("discord_webhook_path") is not None
                ):
                    token_length = len(match.group(0).rsplit("/", 1)[-1])
                    self.discarding_token_continuation = token_length == MAX_WEBHOOK_TOKEN_CHARS
                self.buffer = self.buffer[match.end() :]
                continue

            if final:
                output.append(self.buffer)
                self.buffer = ""
                break
            output.append(self.buffer[:process_limit])
            self.buffer = self.buffer[process_limit :]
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
    chunk_size: int = LOG_READ_CHUNK_BYTES,
) -> BoundedLog:
    """Read, redact, count, and retain a UTF-8 log in bounded memory."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    redactor = StreamingRedactor(environment)
    raw_retained = BoundedLogBuilder()
    redacted_retained = BoundedLogBuilder()
    with open(log_path, "rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            decoded = decoder.decode(chunk)
            raw_retained.append(decoded)
            redacted_retained.append(redactor.feed(decoded))
        decoded = decoder.decode(b"", final=True)
        raw_retained.append(decoded)
        redacted_retained.append(redactor.feed(decoded))
        redacted_retained.append(redactor.finish())

    raw = raw_retained.finish()
    if raw.total_chars <= MAX_LOG_CHARS:
        # Preserve the original whole-string redaction semantics whenever the
        # retained budget already covers the input. The streaming path is only
        # for inputs whose unredacted middle cannot be held in memory.
        return bounded_log_from_text(redact_secrets(raw.complete_text(), environment))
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
        next_retained = max_chars - marker_base_chars - len(str(bounded.total_chars - retained_chars))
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


def prepare_log_text(bounded: BoundedLog, environment: dict[str, str] | None = None) -> str:
    env = os.environ if environment is None else environment
    if not bounded.has_non_whitespace:
        bounded = bounded_log_from_text("(no output)")
    status = (
        f"job={env.get('JOB_STATUS', 'unknown')} "
        f"admission={env.get('ADMISSION_OUTCOME', 'unknown')} "
        f"checkout={env.get('CHECKOUT_OUTCOME', 'unknown')} "
        f"setup_python={env.get('SETUP_PYTHON_OUTCOME', 'unknown')} "
        f"git_crypt={env.get('PREPARE_GIT_CRYPT_OUTCOME', 'unknown')} "
        f"dependencies={env.get('DEPENDENCIES_OUTCOME', 'unknown')} "
        f"unlock={env.get('UNLOCK_OUTCOME', 'unknown')} "
        f"validation={env.get('VALIDATION_OUTCOME', 'unknown')} "
        f"monitor={env.get('MONITOR_OUTCOME', 'unknown')} "
        f"checkpoint={env.get('CHECKPOINT_OUTCOME', 'unknown')}"
    )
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
