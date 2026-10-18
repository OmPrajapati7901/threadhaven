"""Locked tests for P0-08: run transitions match the diagram in docs/plan.md section 7."""

import itertools

import pytest

from threadhaven_contracts.runs import RunState as S
from threadhaven_core.runs.states import ALLOWED, TERMINAL, InvalidTransition, check_transition

# Written from the plan's diagram, independently of ALLOWED, so a slip in either one shows up.
PLAN_EDGES = frozenset(
    {
        (S.QUEUED, S.RUNNING),
        (S.QUEUED, S.CANCELLED),
        (S.RUNNING, S.WAITING_APPROVAL),
        (S.RUNNING, S.PAUSED),
        (S.RUNNING, S.NEEDS_ATTENTION),
        (S.RUNNING, S.COMPLETED),
        (S.RUNNING, S.COMPLETED_WITH_WARNINGS),
        (S.RUNNING, S.FAILED),
        (S.RUNNING, S.CANCELLING),
        (S.WAITING_APPROVAL, S.RUNNING),
        (S.WAITING_APPROVAL, S.PAUSED),
        (S.WAITING_APPROVAL, S.CANCELLING),
        (S.PAUSED, S.RUNNING),
        (S.PAUSED, S.CANCELLING),
        (S.NEEDS_ATTENTION, S.RUNNING),
        (S.NEEDS_ATTENTION, S.CANCELLING),
        (S.CANCELLING, S.CANCELLED),
    }
)
PLAN_TERMINAL = frozenset({S.COMPLETED, S.COMPLETED_WITH_WARNINGS, S.FAILED, S.CANCELLED})
ALL_PAIRS = list(itertools.product(S, repeat=2))


def test_state_values_are_the_stored_strings() -> None:
    assert [state.value for state in S] == [
        "queued",
        "running",
        "waiting_approval",
        "paused",
        "needs_attention",
        "cancelling",
        "completed",
        "completed_with_warnings",
        "failed",
        "cancelled",
    ]


@pytest.mark.parametrize(
    ("current", "target"), ALL_PAIRS, ids=[f"{a.value}->{b.value}" for a, b in ALL_PAIRS]
)
def test_a_move_is_allowed_exactly_when_the_plan_draws_it(current: S, target: S) -> None:
    if (current, target) in PLAN_EDGES:
        check_transition(current, target)
    else:
        with pytest.raises(InvalidTransition):
            check_transition(current, target)


def test_allowed_has_an_entry_for_every_state() -> None:
    assert set(ALLOWED) == set(S)


def test_terminal_states_have_no_outgoing_moves() -> None:
    assert PLAN_TERMINAL == TERMINAL
    for state in TERMINAL:
        assert ALLOWED[state] == frozenset()


@pytest.mark.parametrize("start", sorted(set(S) - PLAN_TERMINAL), ids=lambda s: s.value)
def test_every_non_terminal_state_can_reach_cancelled(start: S) -> None:
    seen = {start}
    frontier = [start]
    while frontier:
        for nxt in ALLOWED[frontier.pop()]:
            if nxt not in seen:
                seen.add(nxt)
                frontier.append(nxt)

    assert S.CANCELLED in seen


def test_the_error_names_both_states() -> None:
    with pytest.raises(InvalidTransition, match=r"^cannot move run from completed to running$"):
        check_transition(S.COMPLETED, S.RUNNING)
