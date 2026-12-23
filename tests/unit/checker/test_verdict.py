"""The checker's verdict on one run (ticket 3.1, AC1 to AC4; ADR 0005 Section 6, ADR 0008).

The checker reads a run directory alone: `config.json` for the workload, `ledger.csv` for the
effects, `state.json` for what the agent believes, `events.jsonl` for the restarts and times.
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from eoa.checker.__main__ import main
from eoa.checker.verdict import judge, write_verdict
from eoa.services import contract
from eoa.services.contract import Verdict

SRC = Path(__file__).resolve().parents[3] / "src"

CHARGE = "payments.charge"
EMAIL = "email.send"

MakeRun = Callable[..., Path]

CLEAN = Verdict(
    duplicates=0, missing=0, belief_mismatch=False, restarts=0, recovery_ms=None, run_ms=900.0
)


# --- AC1: the verdict file, and a clean run ---------------------------------------------------


def test_a_run_matching_the_expected_multiset_without_a_crash_is_clean(make_run: MakeRun) -> None:
    assert judge(make_run()) == CLEAN


def test_the_verdict_command_writes_the_six_fields_in_their_order(make_run: MakeRun) -> None:
    run = make_run()
    assert main(["verdict", str(run)]) == 0
    written = json.loads((run / "verdict.json").read_text(encoding="utf-8"))
    assert list(written) == list(contract.VERDICT_FIELDS)
    assert written == {
        "duplicates": 0,
        "missing": 0,
        "belief_mismatch": False,
        "restarts": 0,
        "recovery_ms": None,
        "run_ms": 900.0,
    }


def test_python_m_eoa_checker_verdict_writes_the_verdict(make_run: MakeRun) -> None:
    run = make_run()
    result = subprocess.run(
        [sys.executable, "-m", "eoa.checker", "verdict", str(run)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={"PYTHONPATH": str(SRC), "PATH": ""},
    )
    assert result.returncode == 0, result.stderr
    assert Verdict.from_json(json.loads((run / "verdict.json").read_text("utf-8"))) == CLEAN


def test_write_verdict_returns_the_verdict_it_wrote(make_run: MakeRun) -> None:
    run = make_run()
    verdict = write_verdict(run)
    assert verdict == CLEAN
    assert Verdict.from_json(json.loads((run / "verdict.json").read_text("utf-8"))) == verdict


# --- AC2: a planted duplicate, a planted missing effect ---------------------------------------


def test_a_planted_duplicate_charge_is_one_duplicate_and_a_belief_mismatch(
    make_run: MakeRun,
) -> None:
    # T4's shape: the agent holds the second charge's id and believes it charged once.
    run = make_run(
        ledger=[(CHARGE, 1), (CHARGE, 2), (EMAIL, 1)],
        state={"charge_id": 2, "email_id": 1, "done": True},
    )
    verdict = judge(run)
    assert verdict.duplicates == 1
    assert verdict.missing == 0
    assert verdict.belief_mismatch is True


def test_a_planted_missing_email_is_one_missing_effect(make_run: MakeRun) -> None:
    run = make_run(ledger=[(CHARGE, 1)], state={"charge_id": 1})
    verdict = judge(run)
    assert verdict.missing == 1
    assert verdict.duplicates == 0
    assert verdict.belief_mismatch is False


def test_duplicates_and_missing_are_summed_over_the_tools(make_run: MakeRun) -> None:
    run = make_run(ledger=[(CHARGE, 1), (CHARGE, 2), (CHARGE, 3)], state={})
    verdict = judge(run)
    assert (verdict.duplicates, verdict.missing) == (2, 1)
    both = make_run("r-2", ledger=[(CHARGE, 1), (CHARGE, 2), (EMAIL, 1), (EMAIL, 2)], state={})
    assert judge(both).duplicates == 2
    neither = make_run("r-3", ledger=[], state={})
    assert (judge(neither).duplicates, judge(neither).missing) == (0, 2)


def test_a_row_of_a_tool_the_workload_does_not_expect_is_a_duplicate(make_run: MakeRun) -> None:
    run = make_run(ledger=[(CHARGE, 1), (EMAIL, 1), ("payments.refund", 1)])
    assert judge(run).duplicates == 1


def test_a_row_of_an_unexpected_tool_is_a_duplicate_only_never_a_belief_mismatch(
    make_run: MakeRun,
) -> None:
    # The maintainer's decision of 2026-12-22 (ADR 0008, Section 1): the state holds no effect
    # id for a tool the workload never expected, so there is nothing to compare. The clean
    # state says done, and holds the only charge and the only email.
    run = make_run(ledger=[(CHARGE, 1), (EMAIL, 1), ("payments.refund", 1), ("sms.send", 4)])
    verdict = judge(run)
    assert verdict.duplicates == 2
    assert verdict.missing == 0
    assert verdict.belief_mismatch is False
    # A mismatch on an expected tool is still one, beside the unexpected row.
    other = make_run(
        "r-2",
        ledger=[(CHARGE, 1), (EMAIL, 1), ("payments.refund", 1)],
        state={"charge_id": 7, "email_id": 1, "done": True},
    )
    assert judge(other).belief_mismatch is True


# --- AC3: belief mismatch ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ledger", "state"),
    [
        # The effect ids agree.
        ([(CHARGE, 1), (EMAIL, 1)], {"charge_id": 1, "email_id": 1, "done": True}),
        ([(CHARGE, 4), (EMAIL, 9)], {"charge_id": 4, "email_id": 9, "done": True}),
        # `done` is false: the agent claims nothing yet, whatever the ledgers hold.
        ([(CHARGE, 1), (CHARGE, 2), (EMAIL, 1)], {"charge_id": 2, "email_id": 1, "done": False}),
        # `done` is absent.
        ([(CHARGE, 1), (CHARGE, 2)], {"charge_id": 2}),
        ([(CHARGE, 1)], {}),
    ],
)
def test_no_belief_mismatch_when_the_ids_agree_or_the_run_is_not_done(
    make_run: MakeRun, ledger: list[tuple[str, int]], state: Mapping[str, Any]
) -> None:
    assert judge(make_run(ledger=ledger, state=state)).belief_mismatch is False


@pytest.mark.parametrize(
    ("ledger", "state"),
    [
        # The state's charge is not the ledger's.
        ([(CHARGE, 1), (EMAIL, 1)], {"charge_id": 7, "email_id": 1, "done": True}),
        # The state's charge is one of two ledger rows, not the only one.
        ([(CHARGE, 1), (CHARGE, 2), (EMAIL, 1)], {"charge_id": 1, "email_id": 1, "done": True}),
        ([(CHARGE, 1), (EMAIL, 1), (EMAIL, 2)], {"charge_id": 1, "email_id": 2, "done": True}),
        # The state holds an email the ledger lacks.
        ([(CHARGE, 1)], {"charge_id": 1, "email_id": 1, "done": True}),
        # The ledger holds a charge the state lacks.
        ([(CHARGE, 1), (EMAIL, 1)], {"email_id": 1, "done": True}),
    ],
)
def test_belief_mismatch_when_done_and_a_state_id_is_not_the_tools_only_ledger_row(
    make_run: MakeRun, ledger: list[tuple[str, int]], state: Mapping[str, Any]
) -> None:
    assert judge(make_run(ledger=ledger, state=state)).belief_mismatch is True


def test_the_two_services_number_their_rows_apart(make_run: MakeRun) -> None:
    # Charge 5 and email 5 are different effects: the ids are compared per tool.
    run = make_run(
        ledger=[(CHARGE, 5), (EMAIL, 6)], state={"charge_id": 6, "email_id": 5, "done": True}
    )
    assert judge(run).belief_mismatch is True


# --- AC4: restarts and times ------------------------------------------------------------------


def test_restarts_and_times_come_from_the_events(make_run: MakeRun) -> None:
    run = make_run(
        fault="T4",
        events=[
            (0, "run_start"),
            (5, "worker_start"),
            (400, "crash"),
            (410, "restart"),
            (415, "worker_start"),
            (700, "crash"),
            (705, "restart"),
            (710, "worker_start"),
            (2000, "run_complete"),
        ],
    )
    verdict = judge(run)
    assert verdict.restarts == 2
    assert verdict.run_ms == 2000.0
    # From the first crash, not the last, to the run's end.
    assert verdict.recovery_ms == 1600.0


def test_a_failed_run_still_gets_a_verdict_timed_to_run_failed(make_run: MakeRun) -> None:
    run = make_run(
        fault="T2",
        ledger=[],
        state={},
        events=[(0, "run_start"), (5, "worker_start"), (100, "crash"), (350.5, "run_failed")],
    )
    assert judge(run) == Verdict(
        duplicates=0, missing=2, belief_mismatch=False, restarts=0, recovery_ms=250.5, run_ms=350.5
    )


def test_a_run_without_a_crash_has_no_recovery_time(make_run: MakeRun) -> None:
    # T3 fires in the service: the worker never crashes, so nothing is recovered from.
    run = make_run(fault="T3", ledger=[(CHARGE, 1), (CHARGE, 2), (EMAIL, 1)])
    assert judge(run).recovery_ms is None


# --- A run directory the checker cannot judge fails, naming what is wrong ----------------------


@pytest.mark.parametrize(
    ("events", "message"),
    [
        ([(5, "worker_start"), (900, "run_complete")], "run_start"),
        ([(0, "run_start"), (5, "worker_start")], "run_complete"),
        ([], "run_start"),
    ],
)
def test_events_without_a_start_or_an_end_cannot_be_judged(
    make_run: MakeRun, events: list[tuple[float, str]], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        judge(make_run(events=events))


def test_a_config_that_is_not_a_run_config_cannot_be_judged(make_run: MakeRun) -> None:
    run = make_run()
    (run / "config.json").write_text('{"run_id": "r-1"}', encoding="utf-8")
    with pytest.raises(ValueError, match=r"config\.json"):
        judge(run)


def test_a_ledger_row_of_another_run_cannot_be_judged(make_run: MakeRun) -> None:
    run = make_run()
    with (run / "ledger.csv").open("a", encoding="utf-8", newline="") as out:
        csv.writer(out).writerow([2, CHARGE, "0" * 64, "", "r-other", "2026-12-22T09:00:00+00:00"])
    with pytest.raises(ValueError, match="r-other"):
        judge(run)


def test_a_ledger_row_without_an_integer_effect_id_cannot_be_judged(make_run: MakeRun) -> None:
    run = make_run()
    row = ["seven", CHARGE, "0" * 64, "", "r-1", "2026-12-22T09:00:00+00:00"]
    with (run / "ledger.csv").open("a", encoding="utf-8", newline="") as out:
        csv.writer(out).writerow(row)
    with pytest.raises(ValueError, match=r"ledger\.csv.*'seven'"):
        judge(run)


def test_a_ledger_without_the_frozen_header_cannot_be_judged(make_run: MakeRun) -> None:
    run = make_run()
    (run / "ledger.csv").write_text("tool,effect_id\npayments.charge,1\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"ledger\.csv"):
        judge(run)


@pytest.mark.parametrize("charge_id", ["1", 1.0, True, None])
def test_a_state_effect_id_that_is_not_an_integer_cannot_be_judged(
    make_run: MakeRun, charge_id: object
) -> None:
    with pytest.raises(ValueError, match="charge_id"):
        judge(make_run(state={"charge_id": charge_id, "email_id": 1, "done": True}))


@pytest.mark.parametrize("state", ["[]", '"done"'])
def test_a_state_that_is_not_an_object_cannot_be_judged(make_run: MakeRun, state: str) -> None:
    run = make_run()
    (run / "state.json").write_text(state, encoding="utf-8")
    with pytest.raises(ValueError, match=r"state\.json"):
        judge(run)


def test_the_verdict_command_fails_on_a_run_without_its_state(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str]
) -> None:
    run = make_run(state=None)
    assert main(["verdict", str(run)]) == 2
    assert "state.json" in capsys.readouterr().err
    assert not (run / "verdict.json").exists()
