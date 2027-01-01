from __future__ import annotations

import re

from app.inference.privacy import contains_sensitive_markers

_CREDENTIAL_PATTERNS = (
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\b(?:gh[pousr]_|github_pat_|xox[baprs]-)[0-9A-Za-z_-]{12,}\b"),
    re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{25,}\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", re.IGNORECASE),
    re.compile(
        r"\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?):\/\/[^/\s:@]+:[^@\s/]+@",
        re.IGNORECASE,
    ),
)
_SECRET_ASSIGNMENT = re.compile(
    r"(?<![A-Za-z0-9])(?:password|passwd|passphrase|api[_ -]?key|client[_ -]?secret|"
    r"secret[_ -]?key|access[_ -]?token|refresh[_ -]?token|auth[_ -]?token)(?![A-Za-z0-9])"
    r"\s*[:=]\s*(?:\"([^\"]+)\"|'([^']+)'|([^\s,;]+))",
    re.IGNORECASE,
)
_PLACEHOLDER_VALUES = {
    "example",
    "hidden",
    "none",
    "not-set",
    "not_set",
    "null",
    "placeholder",
    "redacted",
    "unset",
    "your_api_key_here",
    "your_key_here",
}


def contains_credential_secret(text: str) -> bool:
    """Detect common credential formats and explicit credential assignments.

    This is a conservative heuristic, not a complete secret scanner. It is
    deliberately applied to every memory sensitivity level: credentials should
    not be stored as durable memories, even in local-only sensitive memory.
    """
    if any(pattern.search(text) for pattern in _CREDENTIAL_PATTERNS):
        return True
    for match in _SECRET_ASSIGNMENT.finditer(text):
        value = next((part for part in match.groups() if part is not None), "")
        normalized = value.strip().strip("\"'").casefold()
        if normalized not in _PLACEHOLDER_VALUES and len(normalized) >= 8:
            return True
    return False


def validate_memory_content(content: str, *, sensitivity: str) -> None:
    """Reject credentials and require an explicit local-only choice for sensitive data."""
    if contains_credential_secret(content):
        raise ValueError(
            "Credential-like values cannot be saved as memories. Keep API keys, passwords, "
            "tokens, private keys, and connection credentials in a secrets manager."
        )
    if sensitivity == "normal" and contains_sensitive_markers(content):
        raise ValueError(
            "This text appears to contain sensitive information. Use :remember-sensitive "
            "only when you intentionally want it stored locally; sensitive memories are "
            "never included in external AI context."
        )
