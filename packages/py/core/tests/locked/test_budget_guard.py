"""Locked tests for P0-21: RunBudget and BudgetGuard on their own. A fake clock; no database."""

import pytest
from pydantic import ValidationError

from threadhaven_contracts.budget import RunBudget
from threadhaven_contracts.model_io import Usage
from threadhaven_core.budget.guard import BudgetExceeded, BudgetGuard, estimate_tokens


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def guard(budget: RunBudget, clock: FakeClock | None = None, tokens_used: int = 0) -> BudgetGuard:
    clock = clock or FakeClock()
    return BudgetGuard(budget, clock=clock, started_at=clock.now, tokens_used=tokens_used)


def test_run_budget_defaults_and_lower_bounds() -> None:
    budget = RunBudget()

    assert (budget.max_total_tokens, budget.max_steps, budget.max_wall_seconds) == (60_000, 12, 600)
    assert budget.max_cost_usd is None
    assert RunBudget.model_validate({"max_steps": 10}).max_total_tokens == 60_000
    for bad in ({"max_total_tokens": 999}, {"max_steps": 0}, {"max_wall_seconds": 9}):
        with pytest.raises(ValidationError):
            RunBudget.model_validate(bad)


def test_estimate_tokens_is_a_quarter_of_the_characters_plus_one() -> None:
    assert [estimate_tokens(text) for text in ("", "abc", "abcd", "a" * 400)] == [1, 1, 2, 101]


def test_a_call_may_reach_the_token_budget_exactly_but_not_pass_it() -> None:
    tokens = guard(RunBudget(max_total_tokens=2_000), tokens_used=1_000)

    tokens.check_before_call(prompt_tokens=900, max_output_tokens=100, steps_used=0)
    with pytest.raises(BudgetExceeded) as caught:
        tokens.check_before_call(prompt_tokens=901, max_output_tokens=100, steps_used=0)

    assert caught.value.limit == "tokens"
    assert str(caught.value).startswith("tokens")


def test_recorded_usage_counts_input_and_output_and_remaining_never_drops_below_zero() -> None:
    tokens = guard(RunBudget(max_total_tokens=2_000))
    assert (tokens.tokens_used, tokens.tokens_remaining) == (0, 2_000)

    tokens.record(Usage(input_tokens=1_200, output_tokens=300, cached_input_tokens=1_000))
    assert (tokens.tokens_used, tokens.tokens_remaining) == (1_500, 500)
    tokens.record(Usage(input_tokens=600, output_tokens=0))
    assert (tokens.tokens_used, tokens.tokens_remaining) == (2_100, 0)


def test_steps_used_plus_the_next_call_may_not_pass_max_steps() -> None:
    steps = guard(RunBudget(max_steps=2))

    steps.check_before_call(prompt_tokens=10, max_output_tokens=10, steps_used=1)
    with pytest.raises(BudgetExceeded) as caught:
        steps.check_before_call(prompt_tokens=10, max_output_tokens=10, steps_used=2)

    assert caught.value.limit == "steps"
    assert str(caught.value).startswith("steps")


def test_wall_time_is_measured_on_the_injected_clock_from_started_at() -> None:
    clock = FakeClock()
    timed = guard(RunBudget(max_wall_seconds=600), clock)

    clock.now += 600
    timed.check_before_call(prompt_tokens=10, max_output_tokens=10, steps_used=0)
    clock.now += 0.5
    with pytest.raises(BudgetExceeded) as caught:
        timed.check_before_call(prompt_tokens=10, max_output_tokens=10, steps_used=0)

    assert caught.value.limit == "wall_seconds"
    assert str(caught.value).startswith("wall_seconds")


def test_limits_are_checked_in_the_order_steps_tokens_wall_seconds() -> None:
    clock = FakeClock()
    every = guard(RunBudget(max_total_tokens=1_000, max_steps=1, max_wall_seconds=10), clock)
    clock.now += 11

    limits: list[str] = []
    for steps_used, prompt_tokens in ((1, 2_000), (0, 2_000), (0, 10)):
        with pytest.raises(BudgetExceeded) as caught:
            every.check_before_call(
                prompt_tokens=prompt_tokens, max_output_tokens=10, steps_used=steps_used
            )
        limits.append(caught.value.limit)

    assert limits == ["steps", "tokens", "wall_seconds"]
