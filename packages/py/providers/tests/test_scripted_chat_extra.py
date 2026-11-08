"""Script validation, empty turns, cancellation and instance isolation."""

import asyncio
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage
from pydantic import ValidationError

from threadhaven_contracts.model_io import Finished, ModelEvent, TextDelta
from threadhaven_providers.scripted_chat import ScriptedChatModel, ScriptExhausted


@pytest.mark.parametrize("streaming", [False, True])
async def test_empty_turn_is_consumed_and_raises(streaming: bool) -> None:
    model = ScriptedChatModel(turns=[[], [TextDelta(text="next"), Finished(reason="stop")]])

    async def call() -> None:
        if streaming:
            _ = [chunk async for chunk in model.astream("hi")]
        else:
            await model.ainvoke("hi")

    with pytest.raises(ValueError, match="empty scripted turn"):
        await call()

    assert (await model.ainvoke("again")).content == "next"
    assert model.calls == [[HumanMessage("hi")], [HumanMessage("again")]]


async def test_empty_script_raises_exhausted_and_records_the_call() -> None:
    model = ScriptedChatModel(turns=[])

    with pytest.raises(ScriptExhausted):
        await model.ainvoke("hi")

    assert model.calls == [[HumanMessage("hi")]]


def test_sync_generation_is_explicitly_unsupported() -> None:
    model = ScriptedChatModel(turns=[])

    with pytest.raises(NotImplementedError):
        model.invoke("hi")


@pytest.mark.parametrize(
    ("document", "error"),
    [("{", ValueError), ("{}", KeyError), ('{"turns": [[{"type": "unknown"}]]}', ValidationError)],
)
def test_from_json_rejects_invalid_scripts(
    tmp_path: Path, document: str, error: type[Exception]
) -> None:
    path = tmp_path / "script.json"
    path.write_text(document)

    with pytest.raises(error):
        ScriptedChatModel.from_json(path)


def test_from_json_propagates_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        ScriptedChatModel.from_json(tmp_path / "absent.json")


async def test_models_have_separate_mutable_state() -> None:
    turn: list[ModelEvent] = [TextDelta(text="hi"), Finished(reason="stop")]
    first = ScriptedChatModel(turns=[turn])
    second = ScriptedChatModel(turns=[turn])

    await first.ainvoke("first")

    assert second.calls == []
    assert second.bound_tools == []
    assert (await second.ainvoke("second")).content == "hi"


async def test_cancellation_during_injected_sleep_propagates() -> None:
    sleeping = asyncio.Event()

    async def block(_: float) -> None:
        sleeping.set()
        await asyncio.Event().wait()

    model = ScriptedChatModel(turns=[[TextDelta(text="never")]], sleep=block)
    task = asyncio.create_task(model.ainvoke("hi"))
    await sleeping.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    with pytest.raises(ScriptExhausted):
        await model.ainvoke("next")
