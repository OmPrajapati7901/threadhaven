"""Live check against a real OpenAI-compatible endpoint (Ollama or OmniRoute).

Skipped unless THREADHAVEN_LIVE_BASE_URL and THREADHAVEN_LIVE_MODEL are set; the optional
THREADHAVEN_LIVE_API_KEY is read here only for this test and never printed.
"""

import os

import pytest

from threadhaven_contracts.model_io import ChatMessage, Finished, ModelRequest, TextDelta, Usage
from threadhaven_providers.openai_compat import OpenAICompatAdapter

BASE_URL = os.environ.get("THREADHAVEN_LIVE_BASE_URL")
MODEL = os.environ.get("THREADHAVEN_LIVE_MODEL")
LIVE_MAX_TOKENS = 1500  # reasoning models spend tokens thinking before they answer


@pytest.mark.skipif(not (BASE_URL and MODEL), reason="THREADHAVEN_LIVE_* variables not set")
async def test_live_endpoint_streams_text_and_reports_the_served_model() -> None:
    assert BASE_URL
    assert MODEL
    adapter = OpenAICompatAdapter(
        base_url=BASE_URL, model=MODEL, api_key=os.environ.get("THREADHAVEN_LIVE_API_KEY", "local")
    )
    request = ModelRequest(
        model=MODEL,
        messages=[ChatMessage(role="user", content="Reply with exactly: Hello world")],
        max_output_tokens=LIVE_MAX_TOKENS,
    )

    events = [event async for event in adapter.stream(request)]

    usage = next(event for event in events if isinstance(event, Usage))
    print(f"served_model={usage.served_model}")  # noqa: T201
    assert any(isinstance(event, TextDelta) for event in events)
    assert usage.served_model
    assert isinstance(events[-1], Finished)
