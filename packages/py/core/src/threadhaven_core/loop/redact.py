"""Key-like text out of vendor error messages before they reach run_events or a log line.

Vendor errors can echo part of the key they rejected ("Incorrect API key provided: sk-..."). A
word starting ``sk-`` or ``sk_`` and the token after ``Bearer`` become ``***``; the rest of the
message stays, so the owner still sees what went wrong.
"""

import re
from typing import Final

MASK: Final = "***"
_KEY_LIKE: Final = re.compile(r"(?<![A-Za-z0-9])sk[-_][A-Za-z0-9_\-.]+")
_BEARER: Final = re.compile(r"(?i)\b(bearer\s+)\S+")


def redact_keys(text: str) -> str:
    return _BEARER.sub(rf"\g<1>{MASK}", _KEY_LIKE.sub(MASK, text))
