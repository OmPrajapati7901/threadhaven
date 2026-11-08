"""Key-like text out of vendor error messages before they reach run_events or a log line.

Vendor errors can echo part of the key they rejected ("Incorrect API key provided: sk-...").
Key shapes and credential-like Bearer tokens become ``***``; the rest of the message stays,
so the owner still sees what went wrong. Ordinary prose and short token prefixes stay intact.
"""

import re
from typing import Final

MASK: Final = "***"
_KEY_LIKE: Final = re.compile(
    r"(?<![A-Za-z0-9])sk[-_][A-Za-z0-9_\-.]+"
    r"|(?<![A-Za-z0-9_])(?:"
    r"AKIA[A-Z0-9]{16}(?![A-Za-z0-9_])"
    r"|gh[pos]_[A-Za-z0-9]{36}(?![A-Za-z0-9_])"
    r"|github_pat_[A-Za-z0-9]+_[A-Za-z0-9_]+(?![A-Za-z0-9_])"
    r"|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?![A-Za-z0-9_-])"
    r"|pk-lf-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![A-Za-z0-9_-])"
    r")"
)
_BEARER: Final = re.compile(r"(?i)\b(bearer\s+)(?=\S*[^A-Za-z\s])\S+")


def redact_keys(text: str) -> str:
    return _BEARER.sub(rf"\g<1>{MASK}", _KEY_LIKE.sub(MASK, text))
