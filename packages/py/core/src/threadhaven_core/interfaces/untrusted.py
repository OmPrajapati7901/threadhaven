"""Wrapper that marks fetched or read text as data, never as instructions."""

import html
import re
import unicodedata

# Invisible formatting characters that can hide text from a reader but not from a model.
_HIDDEN = frozenset("­؜᠎​‌‍‎‏⁠⁡⁢⁣⁤﻿‪‫‬‭‮⁦⁧⁨⁩")
_CLOSING_TAG = re.compile(r"</(?=untrusted)", re.IGNORECASE)


def _clean(text: str) -> str:
    kept = (
        char
        for char in text
        if char not in _HIDDEN and (char in "\n\t" or unicodedata.category(char) != "Cc")
    )
    return _CLOSING_TAG.sub("&lt;/", "".join(kept))


def wrap_untrusted(source: str, text: str) -> str:
    """Strip invisible and control characters, neutralise closing tags, and mark the source."""
    return f'<untrusted source="{html.escape(source, quote=True)}">\n{_clean(text)}\n</untrusted>'
