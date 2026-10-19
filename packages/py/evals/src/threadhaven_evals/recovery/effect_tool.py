"""`fake.effect`: a test double for an external side effect, keyed by run_id:tool_call_id.

The effect is a line appended to `effects.log`, written only when its key is not there yet, so
a call re-run after a crash (same key) is recorded as a repeat in `effects.repeats.log` instead
of a second effect. Both files are written under an advisory lock on the effect log, with fsync,
so a SIGKILL never leaves a half-written effect behind a later reader's back.
"""

import asyncio
import fcntl
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from pydantic import BaseModel, Field

from threadhaven_contracts.tools import EffectClass, ToolResult
from threadhaven_core.interfaces.tools import ToolContext, ToolDefinition

NAME: Final = "fake.effect"
TIMEOUT_S: Final = 5.0
_SEPARATOR: Final = "\t"


class EffectArgs(BaseModel):
    label: str = Field(pattern=r"^[A-Za-z0-9 _.-]{1,64}$")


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


def _read(path: Path) -> list[Effect]:
    if not path.exists():
        return []
    effects: list[Effect] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, label = line.partition(_SEPARATOR)
        if key:
            effects.append(Effect(key, label))
    return effects


def read_effects(log_path: Path) -> list[Effect]:
    """Every effect performed, in log order."""
    return _read(log_path)


def read_repeats(log_path: Path) -> list[Effect]:
    """Every call that arrived again with a key already logged (and so did nothing)."""
    return _read(repeats_path(log_path))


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
