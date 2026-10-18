"""The run transition table (plan section 7) and the one function that enforces it."""

from threadhaven_contracts.runs import RunState as S

TERMINAL: frozenset[S] = frozenset({S.COMPLETED, S.COMPLETED_WITH_WARNINGS, S.FAILED, S.CANCELLED})

ALLOWED: dict[S, frozenset[S]] = {
    S.QUEUED: frozenset({S.RUNNING, S.CANCELLED}),
    S.RUNNING: frozenset(
        {
            S.WAITING_APPROVAL,
            S.PAUSED,
            S.NEEDS_ATTENTION,
            S.COMPLETED,
            S.COMPLETED_WITH_WARNINGS,
            S.FAILED,
            S.CANCELLING,
        }
    ),
    S.WAITING_APPROVAL: frozenset({S.RUNNING, S.PAUSED, S.CANCELLING}),
    S.PAUSED: frozenset({S.RUNNING, S.CANCELLING}),
    S.NEEDS_ATTENTION: frozenset({S.RUNNING, S.CANCELLING}),
    S.CANCELLING: frozenset({S.CANCELLED}),
    S.COMPLETED: frozenset(),
    S.COMPLETED_WITH_WARNINGS: frozenset(),
    S.FAILED: frozenset(),
    S.CANCELLED: frozenset(),
}


class InvalidTransition(Exception):
    """Raised when a run would move between two states not linked in ALLOWED."""


def check_transition(current: S, target: S) -> None:
    """Return None if `target` is in ALLOWED[current]; otherwise raise InvalidTransition
    with the message f"cannot move run from {current} to {target}"."""
    if target not in ALLOWED[current]:
        raise InvalidTransition(f"cannot move run from {current} to {target}")
