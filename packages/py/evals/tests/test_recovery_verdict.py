"""Branch tests for the effect audit, the verdict and the recovery CLI."""

import dataclasses
import uuid
from pathlib import Path

import pytest

from threadhaven_evals.recovery import cli
from threadhaven_evals.recovery.effect_tool import (
    EffectAudit,
    MalformedEffectLog,
    audit_effects,
    read_effects,
    scripted_labels,
)
from threadhaven_evals.recovery.harness import SCRIPT, Evidence, RecoveryFailed, RecoveryReport

LABELS = ["effect 1", "effect 2"]
REPORT = RecoveryReport(
    runs=2, completed=2, kills=1, duplicate_effects=0, duplicate_messages=0, resumed_attempts=2
)
EVIDENCE = Evidence(answers_not_one=0, effects=EffectAudit(0, 0, 0, repeats=1))


def write_log(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "effects.log"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_script_asks_for_two_labelled_effects() -> None:
    assert scripted_labels(SCRIPT) == LABELS


def test_an_audit_of_a_clean_log_finds_nothing_and_counts_repeats(tmp_path: Path) -> None:
    log = write_log(tmp_path, "r1:a\teffect 1\nr1:b\teffect 2\nother:a\teffect 1\n")
    (tmp_path / "effects.repeats.log").write_text("r1:a\teffect 1\n", encoding="utf-8")

    assert audit_effects(log, ["r1"], LABELS) == EffectAudit(0, 0, 0, None, repeats=1)


def test_an_audit_counts_duplicates_missing_and_unexpected_effects(tmp_path: Path) -> None:
    log = write_log(
        tmp_path,
        "r1:a\teffect 1\nr1:a\teffect 1\nr1:z\teffect 1\n"  # the same effect three times
        "r1:c\teffect 3\n"  # a label the script never asks for
        "r2:a\teffect 1\n"  # r2 never performed effect 2
        "other:a\teffect 1\nother:a\teffect 1\n",  # not a run being audited
    )

    audit = audit_effects(log, ["r1", "r2"], LABELS)

    assert (audit.duplicates, audit.missing, audit.unexpected) == (2, 2, 1)
    assert audit.problem is None


def test_an_audit_fails_when_the_log_is_missing(tmp_path: Path) -> None:
    audit = audit_effects(tmp_path / "effects.log", ["r1", "r2"], LABELS)

    assert audit == EffectAudit(0, 4, 0, "effects.log is missing")


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("r1:a\teffect 1\nr1:b\teff", "partial line"),
        ("r1:a effect 1\n", "line 1 is malformed"),
        ("r1:a\teffect 1\nr1\teffect 2\n", "line 2 is malformed"),
        ("r1:a\t\n", "line 1 is malformed"),
    ],
)
def test_a_partial_or_malformed_line_is_rejected_not_skipped(
    tmp_path: Path, text: str, reason: str
) -> None:
    log = write_log(tmp_path, text)

    with pytest.raises(MalformedEffectLog, match=reason):
        read_effects(log)
    audit = audit_effects(log, ["r1"], LABELS)
    assert audit.problem is not None
    assert reason in audit.problem


def test_failures_is_empty_for_a_clean_run() -> None:
    assert cli.failures(REPORT, EVIDENCE, runs=2, kills=1) == []


@pytest.mark.parametrize(
    ("report", "evidence", "runs", "kills", "reason"),
    [
        ({"runs": 0, "completed": 0}, {}, 0, 1, "runs must be at least 1"),
        ({"kills": 0}, {}, 2, 0, "kills must be at least 1"),
        ({"runs": 1, "completed": 1}, {}, 2, 1, "1 runs found, 2 created"),
        ({"completed": 1}, {}, 2, 1, "1 of 2 runs completed"),
        ({"kills": 0}, {}, 2, 1, "0 of 1 kills landed"),
        ({"resumed_attempts": 0}, {}, 2, 1, "no run was resumed"),
        ({"duplicate_effects": 1}, {}, 2, 1, "1 duplicate effects"),
        ({"duplicate_messages": 1}, {}, 2, 1, "1 runs saved two answers"),
        ({}, {"answers_not_one": 1}, 2, 1, "1 runs without one answer"),
        ({}, {"effects": EffectAudit(0, 0, 0, "effects.log is missing")}, 2, 1, "is missing"),
        ({}, {"effects": EffectAudit(0, 1, 0)}, 2, 1, "1 scripted effects never happened"),
        ({}, {"effects": EffectAudit(0, 0, 1)}, 2, 1, "1 unexpected effects"),
    ],
)
def test_failures_names_each_broken_promise(
    report: dict[str, int],
    evidence: dict[str, object],
    runs: int,
    kills: int,
    reason: str,
) -> None:
    reasons = cli.failures(
        dataclasses.replace(REPORT, **report),
        dataclasses.replace(EVIDENCE, **evidence),  # type: ignore[arg-type]
        runs=runs,
        kills=kills,
    )

    assert len(reasons) == 1
    assert reason in reasons[0]


@pytest.mark.parametrize("flag", ["--runs", "--kills"])
def test_the_cli_rejects_fewer_than_one_run_or_kill(flag: str) -> None:
    with pytest.raises(SystemExit):
        cli.main([flag, "0"])


def fake_recovery(
    monkeypatch: pytest.MonkeyPatch, outcome: tuple[RecoveryReport, Evidence] | Exception
) -> None:
    def write_worker_log(data_dir: Path) -> None:
        data_dir.mkdir(parents=True)
        lines = [f"log line {n}" for n in range(50)]
        (data_dir / "worker.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

    async def run(*, runs: int, kills: int, seed: int, data_dir: Path) -> object:
        write_worker_log(data_dir)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(cli, "run_with_evidence", run)


def test_the_cli_prints_pass_and_keeps_stderr_quiet(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_recovery(monkeypatch, (REPORT, EVIDENCE))

    assert cli.main(["--seed", "7", "--runs", "2", "--kills", "1"]) == 0
    out, err = capsys.readouterr()
    assert out == (
        "seed=7 runs=2 completed=2 kills=1 duplicate_effects=0 duplicate_messages=0 "
        "resumed_attempts=2 repeated_calls=1 PASS\n"
    )
    assert err == ""


def test_the_cli_prints_fail_with_reasons_and_the_worker_log_tail(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_recovery(monkeypatch, (dataclasses.replace(REPORT, completed=1), EVIDENCE))

    assert cli.main(["--seed", "3", "--runs", "2", "--kills", "1"]) == 1
    out, err = capsys.readouterr()
    assert out.endswith("repeated_calls=1 FAIL reason=1 of 2 runs completed\n")
    assert "log line 49" in err
    assert "log line 9\n" not in err  # only the last 40 lines
    assert "log line 10\n" in err


def test_the_cli_reports_a_harness_failure_as_fail(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_recovery(monkeypatch, RecoveryFailed("the worker failed with code 3"))

    assert cli.main(["--seed", "1"]) == 1
    out, err = capsys.readouterr()
    assert out == "seed=1 FAIL reason=the worker failed with code 3\n"
    assert "log line 49" in err


def test_the_log_tail_says_so_when_no_worker_wrote_a_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.write_log_tail(tmp_path)

    assert capsys.readouterr().err == "--- last 40 lines of worker.log ---\n"


def test_run_ids_are_audited_as_strings(tmp_path: Path) -> None:
    run_id = uuid.uuid4()
    log = write_log(tmp_path, f"{run_id}:a\teffect 1\n{run_id}:b\teffect 2\n")

    assert audit_effects(log, [str(run_id)], LABELS) == EffectAudit(0, 0, 0)
