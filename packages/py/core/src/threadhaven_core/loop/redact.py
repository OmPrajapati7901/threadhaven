"""Key-like text out of vendor error messages before they reach run_events or a log line.

Vendor errors can echo part of the key they rejected ("Incorrect API key provided: sk-...").
Key shapes and credential-like Bearer tokens become ``***``; the rest of the message stays,
so the owner still sees what went wrong. Ordinary prose and short token prefixes stay intact.
"""

import re
from typing import Final

MASK: Final = "***"
# An sk- key needs 8 or more characters after the prefix, so "sk-learn" stays.
_KEY_LIKE: Final = re.compile(
    r"(?<![A-Za-z0-9])sk[-_][A-Za-z0-9_\-.]{8,}"
    r"|(?<![A-Za-z0-9_])(?:"
    r"AKIA[A-Z0-9]{16}(?![A-Za-z0-9_])"
    r"|gh[pos]_[A-Za-z0-9]{36}(?![A-Za-z0-9_])"
    r"|github_pat_[A-Za-z0-9]+_[A-Za-z0-9_]+(?![A-Za-z0-9_])"
    r"|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?![A-Za-z0-9_-])"
    r"|pk-lf-[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![A-Za-z0-9_-])"
    r")"
)
# A Bearer token holds a digit, or a symbol between letters or digits: "Bearer abc.def-1" is
# masked, while prose such as "Bearer Bob." or "a bearer of good news" stays.
_BEARER_CHAR: Final = r"[A-Za-z0-9._~+/=\-]"
_BEARER: Final = re.compile(
    rf"(?i)\b(bearer\s+)(?={_BEARER_CHAR}*(?:[0-9]|[._~+/\-][A-Za-z0-9])){_BEARER_CHAR}+"
)


def redact_keys(text: str) -> str:
    return _BEARER.sub(rf"\g<1>{MASK}", _KEY_LIKE.sub(MASK, text))
