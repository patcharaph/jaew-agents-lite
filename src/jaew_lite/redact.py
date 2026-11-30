"""Mask key-shaped strings before anything is written to the activity log or a draft."""

from __future__ import annotations

import re

_PATTERNS = [
    re.compile(r"sk-or-v1-[0-9a-f]{16,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{16,}=*"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password)\s*[=:]\s*\S+"),
]


def redact(text: str | None, limit: int = 2000) -> str:
    if not text:
        return ""
    for pat in _PATTERNS:
        text = pat.sub("[REDACTED]", text)
    return text if len(text) <= limit else text[: limit - 1] + "…"
