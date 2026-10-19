"""`fake.effect`: a test double for an external side effect, keyed by run_id:tool_call_id.

The effect is a line appended to `effects.log`, written only when its key is not there yet, so
a call re-run after a crash (same key) is recorded as a repeat in `effects.repeats.log` instead
of a second effect. Both files are written under an advisory lock on the effect log, with fsync,
so a SIGKILL never leaves a half-written effect behind a later reader's back. A reader still
rejects a partial or malformed line rather than skipping it.
"""

import asyncio
import fcntl
import json
import os
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, Field

from threadhaven_contracts.tools import EffectClass, ToolResult
from threadhaven_core.interfaces.tools import ToolContext, ToolDefinition

NAME: Final = "fake.effect"
TIMEOUT_S: Final = 5.0
_SEPARATOR: Final = "\t"


class EffectArgs(BaseModel):
    label: str = Field(pattern=r"^[A-Za-z0-9 _.-]{1,64}$")  # the log's label rule


@dataclass(frozen=True)
class Effect:
    key: str  # run_id:tool_call_id
    label: str

    @property
    def run_id(self) -> str:
        return self.key.split(":", 1)[0]


def repeats_path(log_path: Path) -> Path:
    return log_path.with_name(f"{log_path.stem}.repeats{log_path.suffix}")


def _append(path: Path, line: str) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def record_effect(log_path: Path, effect: Effect) -> bool:
    """Append the effect unless its key is logged already; True when it was new. Blocking."""
    line = f"{effect.key}{_SEPARATOR}{effect.label}\n"
    with log_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)  # released when the file closes or we die
        if effect.key in {logged.key for logged in read_effects(log_path)}:
            _append(repeats_path(log_path), line)
            return False
        _append(log_path, line)
        return True


class MalformedEffectLog(ValueError):
    """A line of an effect log is partial or not `run_id:tool_call_id<TAB>label`."""


_LABEL: Final = re.compile(r"[A-Za-z0-9 _.-]{1,64}")


def _parse(path: Path, number: int, line: str) -> Effect:
    key, separator, label = line.partition(_SEPARATOR)
    run_id, _, call_id = key.partition(":")
    if not (separator and run_id and call_id and _LABEL.fullmatch(label)):
        raise MalformedEffectLog(f"{path.name} line {number} is malformed: {line[:80]!r}")
    return Effect(key, label)


def _read(path: Path) -> list[Effect]:
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    if text and not text.endswith("\n"):
        raise MalformedEffectLog(f"{path.name} ends with a partial line")
    return [_parse(path, n, line) for n, line in enumerate(text.splitlines(), start=1)]


def read_effects(log_path: Path) -> list[Effect]:
    """Every effect performed, in log order; MalformedEffectLog for a partial or bad line."""
    return _read(log_path)


def read_repeats(log_path: Path) -> list[Effect]:
    """Every call that arrived again with a key already logged (and so did nothing)."""
    return _read(repeats_path(log_path))


@dataclass(frozen=True)
class EffectAudit:
    duplicates: int  # a run's labelled effect performed more than once, under any key
    missing: int  # (run, scripted label) pairs never performed
    unexpected: int  # effects of these runs with a label the script never asks for
    problem: str | None = None  # the log is missing or malformed: nothing above is trusted
    repeats: int = 0  # deduplicated re-calls with a logged key; informational (M3 adds claims)


def scripted_labels(script: Path) -> list[str]:
    """The labels the script's `fake.effect` calls ask for, in script order."""
    turns: list[list[dict[str, Any]]] = json.loads(script.read_text(encoding="utf-8"))["turns"]
    calls = [event["call"] for turn in turns for event in turn if event["type"] == "tool_call"]
    return [json.loads(call["arguments_json"])["label"] for call in calls if call["name"] == NAME]


def audit_effects(log_path: Path, run_ids: Sequence[str], labels: Sequence[str]) -> EffectAudit:
    """Check that each run performed each scripted labelled effect exactly once."""
    if not log_path.exists():
        return EffectAudit(0, len(run_ids) * len(set(labels)), 0, f"{log_path.name} is missing")
    try:
        effects, repeats = read_effects(log_path), read_repeats(log_path)
    except MalformedEffectLog as error:
        return EffectAudit(0, 0, 0, str(error))
    wanted = set(run_ids)
    counts = Counter((effect.run_id, effect.label) for effect in effects if effect.run_id in wanted)
    return EffectAudit(
        duplicates=sum(count - 1 for count in counts.values()),
        missing=sum(1 for run in wanted for label in set(labels) if (run, label) not in counts),
        unexpected=sum(count for (_, label), count in counts.items() if label not in labels),
        repeats=len(repeats),
    )


def make_effect_tool(log_path: Path) -> ToolDefinition:
    async def handle(args: BaseModel, ctx: ToolContext) -> ToolResult:
        assert isinstance(args, EffectArgs)  # noqa: S101 (the registry validated args_model)
        effect = Effect(f"{ctx.run_id}:{ctx.tool_call_id}", args.label)
        if await asyncio.to_thread(record_effect, log_path, effect):
            return ToolResult(ok=True, content=f"recorded {args.label}")
        return ToolResult(ok=True, content=f"{args.label} was already recorded")

    return ToolDefinition(
        name=NAME,
        version="1",
        description='Record a labelled fake side effect once. Example: {"label": "effect 1"}',
        args_model=EffectArgs,
        effect=EffectClass.READ_LOCAL,  # a test double that P0's policy must allow
        idempotent=True,
        timeout_s=TIMEOUT_S,
        handler=handle,
    )
