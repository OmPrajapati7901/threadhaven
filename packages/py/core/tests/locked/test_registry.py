"""Locked tests for P0-16: the tool registry validates, bounds and never raises."""

import asyncio
import uuid
from pathlib import Path

import pytest
from pydantic import BaseModel, Field
from structlog.testing import capture_logs

from threadhaven_contracts.tools import EffectClass, ToolResult
from threadhaven_core.interfaces.tools import Handler, ToolContext, ToolDefinition
from threadhaven_core.tools.registry import ToolRegistry, UnknownTool

SECRET = "super-secret-detail-9137"  # noqa: S105


class EchoArgs(BaseModel):
    text: str = Field(min_length=1)
    times: int = 1


class Calls:
    def __init__(self) -> None:
        self.count = 0


def make_ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(run_id=uuid.uuid4(), tool_call_id="call-1", workspace_dir=tmp_path)


def make_tool(
    name: str,
    handler: Handler,
    timeout_s: float = 5.0,
) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        version="1",
        description="Echo text. Example: echo(text='hi').",
        args_model=EchoArgs,
        effect=EffectClass.READ_LOCAL,
        idempotent=True,
        timeout_s=timeout_s,
        handler=handler,
    )


async def noop(args: BaseModel, ctx: ToolContext) -> ToolResult:
    return ToolResult(ok=True, content="")


def counting_registry(calls: Calls) -> ToolRegistry:
    async def echo(args: BaseModel, ctx: ToolContext) -> ToolResult:
        calls.count += 1
        assert isinstance(args, EchoArgs)
        return ToolResult(ok=True, content=args.text * args.times)

    registry = ToolRegistry()
    registry.register(make_tool("test.echo", echo))
    return registry


def test_duplicate_registration_fails() -> None:
    registry = counting_registry(Calls())
    with pytest.raises(ValueError, match=r"test\.echo"):
        registry.register(make_tool("test.echo", noop))


def test_get_unknown_tool_raises_unknown_tool() -> None:
    with pytest.raises(UnknownTool):
        ToolRegistry().get("missing.tool")


def test_get_returns_the_registered_definition() -> None:
    registry = counting_registry(Calls())
    assert registry.get("test.echo").name == "test.echo"


def test_schemas_emit_a_json_schema_per_tool() -> None:
    registry = counting_registry(Calls())
    schemas = registry.schemas(["test.echo"])
    assert [schema.name for schema in schemas] == ["test.echo"]
    assert schemas[0].description == "Echo text. Example: echo(text='hi')."
    assert schemas[0].parameters == EchoArgs.model_json_schema()
    assert schemas[0].parameters["required"] == ["text"]


def test_schemas_for_an_unknown_name_raises_unknown_tool() -> None:
    with pytest.raises(UnknownTool):
        counting_registry(Calls()).schemas(["test.echo", "nope"])


async def test_valid_call_runs_the_handler(tmp_path: Path) -> None:
    calls = Calls()
    result = await counting_registry(calls).call(
        "test.echo", '{"text": "ab", "times": 2}', make_ctx(tmp_path)
    )
    assert result.ok
    assert result.content == "abab"
    assert calls.count == 1


@pytest.mark.parametrize(
    "arguments", ["{not json", "", "[]", "null", '{"text": ""}', '{"times": 2}', '{"text": 5}']
)
async def test_bad_json_or_invalid_arguments_return_not_ok_without_calling_the_handler(
    tmp_path: Path, arguments: str
) -> None:
    calls = Calls()
    result = await counting_registry(calls).call("test.echo", arguments, make_ctx(tmp_path))
    assert not result.ok
    assert result.content.startswith("invalid arguments: ")
    assert calls.count == 0


async def test_unknown_extra_arguments_do_not_reach_the_handler_as_fields(tmp_path: Path) -> None:
    calls = Calls()
    result = await counting_registry(calls).call(
        "test.echo", '{"text": "a", "x": 1}', make_ctx(tmp_path)
    )
    assert result.ok
    assert calls.count == 1


async def test_unknown_tool_name_returns_not_ok_without_raising(tmp_path: Path) -> None:
    result = await ToolRegistry().call("no.such_tool", "{}", make_ctx(tmp_path))
    assert not result.ok
    assert result.content == "unknown tool: no.such_tool"


async def test_handler_error_returns_not_ok_and_logs_the_message_but_hides_it(
    tmp_path: Path,
) -> None:
    async def boom(args: BaseModel, ctx: ToolContext) -> ToolResult:
        raise RuntimeError(SECRET)

    registry = ToolRegistry()
    registry.register(make_tool("test.boom", boom))
    ctx = make_ctx(tmp_path)
    with capture_logs() as logs:
        result = await registry.call("test.boom", '{"text": "a"}', ctx)
    assert not result.ok
    assert result.content == "tool failed: RuntimeError"
    assert SECRET not in result.content
    assert SECRET in repr(logs)
    assert any(entry.get("exc_info") for entry in logs)
    assert all(entry.get("run_id") == str(ctx.run_id) for entry in logs)


async def test_handler_raising_its_own_timeout_error_is_a_failure_not_a_timeout(
    tmp_path: Path,
) -> None:
    async def inner_timeout(args: BaseModel, ctx: ToolContext) -> ToolResult:
        raise TimeoutError(SECRET)

    registry = ToolRegistry()
    registry.register(make_tool("test.inner", inner_timeout))
    result = await registry.call("test.inner", '{"text": "a"}', make_ctx(tmp_path))
    assert not result.ok
    assert result.content == "tool failed: TimeoutError"


async def test_a_slow_handler_times_out(tmp_path: Path) -> None:
    never = asyncio.Event()
    cancelled = Calls()

    async def slow(args: BaseModel, ctx: ToolContext) -> ToolResult:
        try:
            await never.wait()
        except asyncio.CancelledError:
            cancelled.count += 1
            raise
        return ToolResult(ok=True, content="unreachable")

    registry = ToolRegistry()
    registry.register(make_tool("test.slow", slow, timeout_s=0.01))
    result = await registry.call("test.slow", '{"text": "a"}', make_ctx(tmp_path))
    assert not result.ok
    assert result.content == "timed out after 0.01 s"
    assert cancelled.count == 1


async def test_every_call_logs_one_line_with_the_run_context(tmp_path: Path) -> None:
    ctx = make_ctx(tmp_path)
    with capture_logs() as logs:
        await counting_registry(Calls()).call("test.echo", '{"text": "a"}', ctx)
    assert len(logs) == 1
    assert logs[0]["run_id"] == str(ctx.run_id)
    assert logs[0]["tool"] == "test.echo"
    assert logs[0]["ok"] is True
