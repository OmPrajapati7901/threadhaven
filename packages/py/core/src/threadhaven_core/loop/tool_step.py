"""One tool call as a step: policy, the registry call, tool events and the tool.call log line."""

import json
import re
import uuid
from typing import Any, Final, cast

import structlog
from langchain_core.messages import ToolMessage
from langgraph.runtime import Runtime

from threadhaven_contracts.model_io import ToolCall
from threadhaven_contracts.runs import StepState
from threadhaven_contracts.tools import ToolResult
from threadhaven_core.interfaces.tools import ToolContext
from threadhaven_core.loop.context import RunContext, sources_of
from threadhaven_core.loop.history import ToolTask
from threadhaven_core.policy.decide import Decision, decide

MAX_NAME_CHARS: Final = 64
MAX_PREVIEW_KEYS: Final = 20
MAX_PREVIEW_CHARS: Final = 200
MAX_SUMMARY_CHARS: Final = 200
_SAFE_NAME: Final = re.compile(r"[A-Za-z0-9_.-]{1,64}")

log = structlog.get_logger(__name__)


async def tool_node(state: ToolTask, runtime: Runtime[RunContext]) -> dict[str, Any]:
    """The graph's tool node: the one call it was sent (a Send per unanswered call), so a re-run
    on resume repeats at most that call. A cancel before it ends the run without the tool."""
    ctx = runtime.context
    if ctx.cancel.is_set():
        return {"outcome": "cancelled"}
    call = ToolCall(id=state["id"], name=state["name"], arguments_json=state["arguments_json"])
    result = await tool_step(ctx, call)
    message = ToolMessage(content=result.content, tool_call_id=call.id)
    return {"messages": [message], "sources": sources_of(result.data)}


async def tool_step(ctx: RunContext, call: ToolCall) -> ToolResult:
    """Run one call through policy and the registry, as one step with its events."""
    step_id, _ = await ctx.store.start_step(ctx.run_id, "tool")
    try:
        with structlog.contextvars.bound_contextvars(step_id=str(step_id)):
            return await _run_step(ctx, call, step_id)
    except Exception:  # a store write failed: the step must not stay running
        await ctx.store.discard_step(step_id, "interrupted")
        raise


async def _run_step(ctx: RunContext, call: ToolCall, step_id: uuid.UUID) -> ToolResult:
    started_fields = {
        "tool_call_id": call.id,
        "tool": call.name[:MAX_NAME_CHARS],
        "args_preview": args_preview(call.arguments_json),
    }
    await ctx.store.append(ctx.run_id, "tool.started", started_fields, step_id)
    started = ctx.clock()
    result = await _call(ctx, call, step_id)
    duration_ms = round((ctx.clock() - started) * 1000)
    log.info("tool.call", tool=call.name[:MAX_NAME_CHARS], ok=result.ok, duration_ms=duration_ms)
    completed = {"tool_call_id": call.id, "ok": result.ok, "summary": summary(result)}
    await ctx.store.append(ctx.run_id, "tool.completed", completed, step_id)
    await ctx.store.finish_step(step_id, StepState.SUCCEEDED, {"tool_call_id": call.id})
    return result


async def _call(ctx: RunContext, call: ToolCall, step_id: uuid.UUID) -> ToolResult:
    """The single policy call site. A name the run did not offer is answered as unknown, even
    when another run could use it: it reaches neither policy nor a handler."""
    if call.name not in {tool.name for tool in ctx.tools}:
        return ToolResult(ok=False, content=f"unknown tool: {_shown(call.name)}")
    policy = decide(ctx.registry.get(call.name))  # offered names are registered (schemas())
    if policy.decision is not Decision.ALLOW:
        fields = {"category": "policy", "message": policy.reason, "retryable": False}
        await ctx.store.append(ctx.run_id, "error", fields, step_id)
        return ToolResult(ok=False, content=policy.reason)
    context = ToolContext(run_id=ctx.run_id, tool_call_id=call.id, workspace_dir=ctx.workspace_dir)
    return await ctx.registry.call(call.name, call.arguments_json, context)


def _shown(name: str) -> str:
    """A model-supplied name, bounded and quoted unless it is plainly a tool name."""
    return name if _SAFE_NAME.fullmatch(name) else repr(name[:MAX_NAME_CHARS])


def args_preview(arguments_json: str) -> dict[str, Any]:
    """The call's arguments, bounded for display; {} when they are not a JSON object."""
    try:
        parsed: object = json.loads(arguments_json)
    except ValueError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    preview: dict[str, Any] = {}
    for key, value in list(cast(dict[str, object], parsed).items())[:MAX_PREVIEW_KEYS]:
        shown = value if isinstance(value, str) else json.dumps(value)
        preview[str(key)[:MAX_NAME_CHARS]] = shown[:MAX_PREVIEW_CHARS]
    return preview


def summary(result: ToolResult) -> str:
    """One short line for the timeline: the reason on failure, else the size of the result."""
    if not result.ok:
        return result.content[:MAX_SUMMARY_CHARS]
    hits: object = result.data.get("hits")
    if isinstance(hits, list):
        return f"{len(cast(list[object], hits))} hits"
    return f"{len(result.content)} characters"
