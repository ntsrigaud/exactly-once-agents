"""Fixtures of the checker's unit tests: run directories in the layout of ADR 0005, Section 5.

`make_run` writes one run directory as the harness and the agent host leave it, before the
checker runs: `config.json`, `events.jsonl`, `ledger.csv` and `state.json`. Its defaults are a
clean W1 run: one charge and one email in the ledgers, a final state that holds their effect
ids and `done`, and a run that completes 900 ms after it started, without a crash.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from eoa.services.contract import LEDGER_COLUMNS, RunConfig

CHARGE = "payments.charge"
EMAIL = "email.send"

T0 = datetime(2026, 12, 22, 9, 0, 0, tzinfo=UTC)

# One ledger row: its tool and its effect id (each service numbers its own rows).
Row = tuple[str, int]
# One event: milliseconds after the run's start, and the event's name.
Event = tuple[float, str]

CLEAN_LEDGER: tuple[Row, ...] = ((CHARGE, 1), (EMAIL, 1))
CLEAN_STATE: Mapping[str, Any] = {
    "run_id": "r-1",
    "amount_cents": 1250,
    "email": "customer@example.test",
    "charge_id": 1,
    "email_id": 1,
    "done": True,
}
CLEAN_EVENTS: tuple[Event, ...] = ((0, "run_start"), (5, "worker_start"), (900, "run_complete"))

MakeRun = Callable[..., Path]


def timestamp(at: float) -> str:
    """The `ts` of an event `at` milliseconds after the run's start."""
    return (T0 + timedelta(milliseconds=at)).isoformat()


def write_ledger(path: Path, run_id: str, rows: Sequence[Row]) -> None:
    with path.open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(LEDGER_COLUMNS)
        for tool, effect_id in rows:
            writer.writerow([effect_id, tool, "0" * 64, "", run_id, T0.isoformat()])


def write_events(path: Path, run_id: str, events: Sequence[Event]) -> None:
    lines = [
        json.dumps({"ts": timestamp(at), "run_id": run_id, "event": event}) for at, event in events
    ]
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


@pytest.fixture
def make_run(tmp_path: Path) -> MakeRun:
    def make(
        run_id: str = "r-1",
        *,
        durability: str = "sync",
        fault: str = "none",
        fix: str = "none",
        ledger: Sequence[Row] = CLEAN_LEDGER,
        state: Mapping[str, Any] | None = CLEAN_STATE,
        events: Sequence[Event] = CLEAN_EVENTS,
        root: Path | None = None,
    ) -> Path:
        directory = (root or tmp_path) / run_id
        directory.mkdir(parents=True)
        config = RunConfig.from_json(
            {"run_id": run_id, "durability": durability, "fault": fault, "fix": fix}
        )
        (directory / "config.json").write_text(json.dumps(config.to_json()), encoding="utf-8")
        write_events(directory / "events.jsonl", run_id, events)
        write_ledger(directory / "ledger.csv", run_id, ledger)
        if state is not None:
            (directory / "state.json").write_text(json.dumps(dict(state)), encoding="utf-8")
        return directory

    return make
