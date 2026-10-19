"""`python -m threadhaven_evals.recovery.cli --seed N`: one kill -9 recovery run and its verdict.

Prints `seed=N <report fields> repeated_calls=R PASS`, or `... FAIL reason=...` and exits 1;
on a failure the tail of the workers' stderr goes to stderr before the temporary data dir is
removed. Repeated calls are informational (see the harness docstring).
"""

import argparse
import asyncio
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Final

from threadhaven_evals.recovery.harness import (
    WORKER_LOG,
    Evidence,
    RecoveryFailed,
    RecoveryReport,
    run_with_evidence,
)

LOG_TAIL_LINES: Final = 40


def failures(report: RecoveryReport, evidence: Evidence, *, runs: int, kills: int) -> list[str]:
    """Why the run fails its verdict; empty when it passes."""
    effects = evidence.effects
    checks = [
        (runs >= 1, f"runs must be at least 1, got {runs}"),
        (kills >= 1, f"kills must be at least 1, got {kills}"),
        (report.runs == runs, f"{report.runs} runs found, {runs} created"),
        (report.completed == report.runs, f"{report.completed} of {report.runs} runs completed"),
        (report.kills == kills, f"{report.kills} of {kills} kills landed"),
        (report.resumed_attempts >= 1, "no run was resumed"),
        (report.duplicate_effects == 0, f"{report.duplicate_effects} duplicate effects"),
        (report.duplicate_messages == 0, f"{report.duplicate_messages} runs saved two answers"),
        (evidence.answers_not_one == 0, f"{evidence.answers_not_one} runs without one answer"),
        (effects.problem is None, str(effects.problem)),
        (effects.missing == 0, f"{effects.missing} scripted effects never happened"),
        (effects.unexpected == 0, f"{effects.unexpected} unexpected effects"),
    ]
    return [reason for ok, reason in checks if not ok]


def at_least_one(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def write_log_tail(data_dir: Path) -> None:
    path = data_dir / WORKER_LOG
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    sys.stderr.write(f"--- last {LOG_TAIL_LINES} lines of {WORKER_LOG} ---\n")
    sys.stderr.writelines(f"{line}\n" for line in lines[-LOG_TAIL_LINES:])


def verdict_line(
    seed: int, report: RecoveryReport, evidence: Evidence, reasons: Sequence[str]
) -> str:
    fields = " ".join(f"{name}={value}" for name, value in asdict(report).items())
    line = f"seed={seed} {fields} repeated_calls={evidence.effects.repeats}"
    return f"{line} FAIL reason={'; '.join(reasons)}" if reasons else f"{line} PASS"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Kill a worker mid-run and report recovery.")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--runs", type=at_least_one, default=10)
    parser.add_argument("--kills", type=at_least_one, default=5)
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="threadhaven-recovery-") as temporary:
        data_dir = Path(temporary) / ".data"
        try:
            report, evidence = asyncio.run(
                run_with_evidence(
                    runs=args.runs, kills=args.kills, seed=args.seed, data_dir=data_dir
                )
            )
        except RecoveryFailed as error:
            sys.stdout.write(f"seed={args.seed} FAIL reason={error}\n")
            write_log_tail(data_dir)
            return 1
        reasons = failures(report, evidence, runs=args.runs, kills=args.kills)
        sys.stdout.write(f"{verdict_line(args.seed, report, evidence, reasons)}\n")
        if reasons:
            write_log_tail(data_dir)
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
