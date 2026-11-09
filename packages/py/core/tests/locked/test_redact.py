"""Locked tests for P1-04 (AGENTS.md: secrets never go into logs, events or traces): redact_keys
masks every key shape the Langfuse mask relies on, keeps the text around it, and leaves
look-alikes that are not keys unchanged."""

import pytest

from threadhaven_core.loop.redact import MASK, redact_keys

GITHUB_36 = "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
JWT = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
    ".eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6Ik93bmVyIn0"
    ".SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
)


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("Incorrect API key provided: sk-proj-AbC123_x-y today", "sk-proj-AbC123_x-y"),
        ("anthropic said sk-ant-api03-Zz9_8-yy refused", "sk-ant-api03-Zz9_8-yy"),
        ("key sk_live_0123456789 refused", "sk_live_0123456789"),
        ("Authorization: Bearer abc.def-123 rejected", "abc.def-123"),
        ("aws key AKIAIOSFODNN7EXAMPLE in a note", "AKIAIOSFODNN7EXAMPLE"),
        (f"token ghp_{GITHUB_36} leaked", f"ghp_{GITHUB_36}"),
        (f"token gho_{GITHUB_36} leaked", f"gho_{GITHUB_36}"),
        (f"token ghs_{GITHUB_36} leaked", f"ghs_{GITHUB_36}"),
        (
            "token github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyz leaked",
            "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyz",
        ),
        (f"cookie {JWT} expired", JWT),
        (
            "langfuse pk-lf-1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d set",
            "pk-lf-1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d",
        ),
        (
            "langfuse sk-lf-9f8e7d6c-5b4a-3f2e-1d0c-9b8a7f6e5d4c set",
            "sk-lf-9f8e7d6c-5b4a-3f2e-1d0c-9b8a7f6e5d4c",
        ),
    ],
)
def test_each_key_shape_is_masked_and_the_text_around_it_kept(text: str, secret: str) -> None:
    redacted = redact_keys(text)

    before, after = text.split(secret)
    assert redacted == f"{before}{MASK}{after}"


@pytest.mark.parametrize(
    "text",
    [
        "task-runner failed: disk full, risk_score 0.4",
        "AKIA is the prefix of an AWS access key id",
        "AKIASHORT is too short to be a key",
        "the ghp_ prefix marks a GitHub token",
        "ghp_short is too short to be a token",
        "github_pat_ alone is only a prefix",
        "eyJhbGciOi is half a header, not a token",
        "see notes.v1.md and report.final.pdf",
        "pk-lfx and pk-1 are not Langfuse keys",
        "a bearer of good news",
    ],
)
def test_look_alikes_that_are_not_keys_stay_unchanged(text: str) -> None:
    assert redact_keys(text) == text
