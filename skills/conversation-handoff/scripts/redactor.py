"""Deterministic secret and credential redactor for handoff artifacts."""

from __future__ import annotations

import re

_PLACEHOLDER_RE = re.compile(
    r"^(?:<[^>]+>|\$\{?[A-Za-z0-9_]+\}?|REDACTED.*|YOUR_[A-Z0-9_]+|CHANGEME|EXAMPLE.*|PLACEHOLDER.*|xxx+|null|none|true|false)$",
    re.IGNORECASE,
)

_TOKEN_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED:PRIVATE_KEY]",
    ),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}\b"), "[REDACTED:ANTHROPIC_KEY]"),
    (re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{20,}\b"), "[REDACTED:API_KEY]"),
    (re.compile(r"\brk_(?:live|test)_[A-Za-z0-9]{16,}\b"), "[REDACTED:STRIPE_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b"), "[REDACTED:GITHUB_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b"), "[REDACTED:GITHUB_PAT]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b"), "[REDACTED:GOOGLE_API_KEY]"),
    (re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{18,}\b"), "[REDACTED:SLACK_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED:AWS_ACCESS_KEY]"),
    (
        re.compile(
            r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"
        ),
        "[REDACTED:JWT]",
    ),
    (
        re.compile(r"(\bBearer\s+)([A-Za-z0-9_\-\.=]{20,})", re.IGNORECASE),
        r"\1[REDACTED:BEARER_TOKEN]",
    ),
    (
        re.compile(r"([a-zA-Z][a-zA-Z0-9+\-.]*://[^:\s/@]+:)([^@\s/]{6,})(@)"),
        r"\1[REDACTED:URL_PASSWORD]\3",
    ),
]

_ASSIGNMENT_RE = re.compile(
    r"""(?ix)
    (?P<prefix>\b[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY|CLIENT_SECRET|CSRF_TOKEN|ACCESS_KEY)\b\s*[:=]\s*)
    (?P<quote>["']?)
    (?P<val>[^\s"'`,;]{12,})
    (?P=quote)
    """
)


def _is_placeholder(value: str) -> bool:
    if "[REDACTED:" in value:
        return True
    if _PLACEHOLDER_RE.match(value):
        return True
    if "\\" in value or value.startswith(("/", "./", "../", "http://", "https://")):
        return True
    return False


def redact_text(text: str) -> tuple[str, int]:
    """Redact credentials while preserving variable names and file paths.

    Returns (redacted_text, replacement_count).
    """
    if not text:
        return text, 0

    total = 0
    result = text

    for pattern, replacement in _TOKEN_PATTERNS:
        result, count = pattern.subn(replacement, result)
        total += count

    def _replace_assignment(match: re.Match[str]) -> str:
        nonlocal total
        val = match.group("val")
        if _is_placeholder(val):
            return match.group(0)
        total += 1
        quote = match.group("quote")
        return f"{match.group('prefix')}{quote}[REDACTED:SECRET]{quote}"

    result = _ASSIGNMENT_RE.sub(_replace_assignment, result)
    return result, total
