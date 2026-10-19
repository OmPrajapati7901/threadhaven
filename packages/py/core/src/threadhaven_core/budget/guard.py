"""Budget enforcement independent of persistence and provider calls."""

from collections.abc import Callable

from threadhaven_contracts.budget import BudgetLimit, RunBudget
from threadhaven_contracts.model_io import Usage


class BudgetExceeded(Exception):
    def __init__(self, limit: BudgetLimit, message: str) -> None:
        super().__init__(message)
        self.limit: BudgetLimit = limit


def estimate_tokens(text: str) -> int:
    """Approximate tokens as len(text) // 4 + 1; always positive and monotonic in length."""
    return len(text) // 4 + 1


class BudgetGuard:
    def __init__(
        self,
        budget: RunBudget,
        *,
        clock: Callable[[], float],
        started_at: float,
        tokens_used: int = 0,
    ) -> None:
        self._budget, self._tokens_used = budget, tokens_used
        self._clock, self._started_at = clock, started_at

    def check_before_call(
        self, *, prompt_tokens: int, max_output_tokens: int, steps_used: int
    ) -> None:
        budget = self._budget
        if steps_used + 1 > budget.max_steps:
            message = f"steps budget ({budget.max_steps}) reached: {steps_used} model calls made"
            raise BudgetExceeded("steps", message)
        if self._tokens_used + prompt_tokens + max_output_tokens > budget.max_total_tokens:
            message = (
                f"tokens budget ({budget.max_total_tokens}) would be exceeded: "
                f"{self._tokens_used} used + {prompt_tokens} prompt + {max_output_tokens} output"
            )
            raise BudgetExceeded("tokens", message)
        elapsed = self._clock() - self._started_at
        if elapsed > budget.max_wall_seconds:
            message = f"wall_seconds budget ({budget.max_wall_seconds}) passed: {elapsed:.1f}s"
            raise BudgetExceeded("wall_seconds", message)

    def record(self, usage: Usage) -> None:
        self._tokens_used += usage.input_tokens + usage.output_tokens

    @property
    def tokens_used(self) -> int:
        return self._tokens_used

    @property
    def tokens_remaining(self) -> int:
        return max(0, self._budget.max_total_tokens - self._tokens_used)
