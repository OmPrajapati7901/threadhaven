"""The tool registry: validates arguments, bounds the run time and never raises to the caller."""

import asyncio
import re
from collections.abc import Iterable

import structlog
from pydantic import ValidationError

from threadhaven_contracts.model_io import ToolSchema
from threadhaven_contracts.tools import ToolResult
from threadhaven_core.interfaces.tools import ToolContext, ToolDefinition

log = structlog.get_logger(__name__)


class UnknownTool(KeyError):
    """No tool is registered under that name."""


MAX_NAME_CHARS = 64
MAX_REASON_CHARS = 512
_SAFE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _display_name(name: str) -> str:
    """A model-supplied name, bounded and quoted unless it is plainly a tool name."""
    if _SAFE_NAME.fullmatch(name):
        return name
    return repr(name[:MAX_NAME_CHARS])


def _failure(content: str) -> ToolResult:
    return ToolResult(ok=False, content=content)


def _location(loc: tuple[int | str, ...]) -> str:
    return ".".join(str(part)[:MAX_NAME_CHARS] for part in loc) or "arguments"


def _describe(error: ValidationError) -> str:
    details = error.errors(include_url=False, include_input=False, include_context=False)
    parts = (f"{_location(item['loc'])}: {item['msg']}" for item in details)
    return "; ".join(parts)[:MAX_REASON_CHARS]


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}

    def register(self, definition: ToolDefinition) -> None:
        if definition.name in self._tools:
            raise ValueError(f"tool already registered: {definition.name}")
        self._tools[definition.name] = definition

    def get(self, name: str) -> ToolDefinition:
        try:
            return self._tools[name]
        except KeyError:
            raise UnknownTool(name) from None

    def schemas(self, names: Iterable[str]) -> list[ToolSchema]:
        definitions = [self.get(name) for name in names]
        return [
            ToolSchema(
                name=definition.name,
                description=definition.description,
                parameters=definition.args_model.model_json_schema(),
            )
            for definition in definitions
        ]

    async def call(self, name: str, arguments_json: str, ctx: ToolContext) -> ToolResult:
        """Run one tool call. Always returns a result; the model sees only a short reason."""
        bound = log.bind(
            run_id=str(ctx.run_id), tool_call_id=ctx.tool_call_id, tool=_display_name(name)
        )
        result, error = await self._run(name, arguments_json, ctx)
        if error is not None:
            bound.error("tool_call", ok=False, error_type=type(error).__name__, exc_info=error)
        elif result.ok:
            bound.info("tool_call", ok=True)
        else:
            bound.warning("tool_call", ok=False, reason=result.content)
        return result

    async def _run(
        self, name: str, arguments_json: str, ctx: ToolContext
    ) -> tuple[ToolResult, Exception | None]:
        try:
            definition = self.get(name)
        except UnknownTool:
            return _failure(f"unknown tool: {_display_name(name)}"), None
        try:
            args = definition.args_model.model_validate_json(arguments_json)
        except ValidationError as error:
            return _failure(f"invalid arguments: {_describe(error)}"), None
        deadline = asyncio.timeout(definition.timeout_s)
        try:
            async with deadline:
                return await definition.handler(args, ctx), None
        except Exception as error:  # a tool never crashes a run; the log keeps the detail
            if isinstance(error, TimeoutError) and deadline.expired():
                return _failure(f"timed out after {definition.timeout_s:g} s"), None
            return _failure(f"tool failed: {type(error).__name__}"), error
