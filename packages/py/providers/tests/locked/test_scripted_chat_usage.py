"""Locked tests for P1-02 (ADR-0005): the served model and cached tokens reach the aggregate the
way real providers report them, so the model node reads one place for both. Counterpart of
P0-11's served-model test, on the same recorded OmniRoute stream."""

import json
from pathlib import Path

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessageChunk, HumanMessage

from threadhaven_contracts.model_io import Finished, ModelEvent, TextDelta, Usage
from threadhaven_providers.chat_models import ChatModelSpec, build_chat_model
from threadhaven_providers.scripted_chat import ScriptedChatModel

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "openai_compat"


async def aggregate(model: BaseChatModel) -> AIMessageChunk:
    total: AIMessageChunk | None = None
    async for chunk in model.astream([HumanMessage("hi")]):
        total = chunk if total is None else total + chunk
    assert total is not None
    return total


def turn(usage: Usage) -> list[ModelEvent]:
    return [TextDelta(text="Hello"), usage, Finished(reason="stop")]


async def test_a_scripted_served_model_and_cached_tokens_reach_the_aggregate() -> None:
    usage = Usage(input_tokens=20, output_tokens=8, cached_input_tokens=6, served_model="routed-7")

    total = await aggregate(ScriptedChatModel(turns=[turn(usage)]))

    assert total.response_metadata["model_name"] == "routed-7"
    assert total.response_metadata["finish_reason"] == "stop"
    assert total.usage_metadata is not None
    assert total.usage_metadata["input_tokens"] == 20
    assert total.usage_metadata["output_tokens"] == 8
    assert total.usage_metadata.get("input_token_details", {}).get("cache_read") == 6


async def test_without_them_neither_appears() -> None:
    total = await aggregate(ScriptedChatModel(turns=[turn(Usage(input_tokens=2, output_tokens=1))]))

    assert "model_name" not in total.response_metadata
    assert total.usage_metadata is not None
    assert total.usage_metadata.get("input_token_details", {}).get("cache_read", 0) == 0


async def test_chat_openai_reports_the_served_model_from_the_recorded_stream() -> None:
    body = (FIXTURES / "text.sse").read_bytes()
    first = next(line for line in body.decode().splitlines() if line.startswith("data: {"))

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    spec = ChatModelSpec(
        provider="openai_compat", model="m", api_key="local", base_url="http://fake.test/v1"
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    total = await aggregate(build_chat_model(spec, http_async_client=client))

    served = json.loads(first.removeprefix("data: "))["model"]
    assert served
    assert total.response_metadata["model_name"] == served
    assert total.usage_metadata is not None
    assert total.usage_metadata.get("input_token_details", {}).get("cache_read") == 18
