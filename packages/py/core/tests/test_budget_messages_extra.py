"""The guard's error messages carry the numbers the card shows."""

import pytest

from threadhaven_contracts.budget import RunBudget
from threadhaven_core.budget.guard import BudgetExceeded, BudgetGuard


def guard(budget: RunBudget, tokens_used: int = 0) -> BudgetGuard:
    return BudgetGuard(budget, clock=lambda: 0.0, started_at=0.0, tokens_used=tokens_used)


def test_steps_message_names_the_limit_and_the_calls_made() -> None:
    with pytest.raises(BudgetExceeded) as caught:
        guard(RunBudget(max_steps=1)).check_before_call(
            prompt_tokens=1, max_output_tokens=1, steps_used=1
        )
    assert caught.value.limit == "steps"
    assert str(caught.value) == "steps budget (1) reached: 1 model calls made"


def test_tokens_message_shows_the_breakdown() -> None:
    with pytest.raises(BudgetExceeded) as caught:
        guard(RunBudget(max_total_tokens=2000), tokens_used=1800).check_before_call(
            prompt_tokens=412, max_output_tokens=100, steps_used=0
        )
    assert caught.value.limit == "tokens"
    expected = "tokens budget (2000) would be exceeded: 1800 used + 412 prompt + 100 output"
    assert str(caught.value) == expected
