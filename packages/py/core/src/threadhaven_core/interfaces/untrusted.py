"""Wrapper that marks fetched or read text as data, never as instructions."""

import html
import unicodedata

# Dropped by category: format, private use, unassigned, surrogate, line and paragraph separators.
_DROPPED_CATEGORIES = frozenset({"Cf", "Co", "Cn", "Cs", "Zl", "Zp"})
# Characters whose category is a letter, mark or symbol but which render as nothing, or hide text.
_INVISIBLE = frozenset({0x034F, 0x3164, 0x115F, 0x1160, 0x2800})
_TAG_CHARACTERS = range(0xE0000, 0xE0080)
_VARIATION_SELECTORS = range(0xFE00, 0xFE10)


def _is_dropped(char: str) -> bool:
    if char in "\n\t":
        return False
    code = ord(char)
    return (
        code in _INVISIBLE
        or code in _TAG_CHARACTERS
        or code in _VARIATION_SELECTORS
        or unicodedata.category(char) in _DROPPED_CATEGORIES | {"Cc"}
    )


def _clean(text: str) -> str:
    # NFKC first so look-alikes (fullwidth angle brackets) become the characters they imitate.
    visible = "".join(char for char in unicodedata.normalize("NFKC", text) if not _is_dropped(char))
    # Every "<" is escaped, so the body can neither close the wrapper nor forge a tag.
    return visible.replace("<", "&lt;")


def wrap_untrusted(source: str, text: str) -> str:
    """Normalise, strip invisible characters, escape tag openers, and mark the source."""
    return f'<untrusted source="{html.escape(source, quote=True)}">\n{_clean(text)}\n</untrusted>'
