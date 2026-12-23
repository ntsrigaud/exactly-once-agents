"""Malformed input ends each checker command with status 2 and the file's name (ADR 0008).

Status 1 is reserved for `compare` having printed a difference, so a damaged artifact must never
end a command with it, nor with a traceback: every test below goes through `main`, which ends
with status 70 and a traceback, and so fails the test, on any error other than the `InputError`
and `OSError` it reports as input (`test_internal_error.py`). The
shapes are those a reader of `eoa.checker` can meet: a zero-byte file, bytes that are not
UTF-8, text that is not JSON or not CSV, JSON of the wrong type at any level, a row with a
value too few or too many, and a number the harness never writes.
"""

from __future__ import annotations

import csv
import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

import eoa.checker.verdict as verdict_module
from eoa.checker.__main__ import main
from eoa.checker.verdict import write_verdict
from eoa.services.contract import LEDGER_COLUMNS

CHARGE = "payments.charge"
EMAIL = "email.send"
TS = "2026-12-22T09:00:00+00:00"
NOT_UTF8 = b"\xff\xfe\x00{"
# Deeper than the JSON decoder recurses: it raises RecursionError, which is no ValueError.
TOO_DEEP = "[" * 100_000
# Longer than the csv module's field limit: it raises csv.Error, which is no ValueError.
TOO_LONG = "7" * 200_000
# Too large for a float: arithmetic on it raises OverflowError, which is no ValueError.
TOO_LARGE = "1" + "0" * 400

MakeRun = Callable[..., Path]


def refused(capsys: pytest.CaptureFixture[str], argv: list[str], *named: str) -> str:
    """Run the command, which must end with status 2, print nothing, and name `named`."""
    assert main(argv) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("eoa.checker: ")
    assert "Traceback" not in captured.err
    for name in named:
        assert name in captured.err
    return captured.err


def no_verdict(capsys: pytest.CaptureFixture[str], run: Path, *named: str) -> str:
    error = refused(capsys, ["verdict", str(run)], *named)
    assert not (run / "verdict.json").exists()
    return error


def event(name: str = "run_start", ts: object = TS, run_id: object = "r-1") -> str:
    return json.dumps({"ts": ts, "run_id": run_id, "event": name})


def ledger_text(*rows: list[str]) -> str:
    lines = [",".join(LEDGER_COLUMNS), *(",".join(row) for row in rows)]
    return "".join(line + "\n" for line in lines)


def ledger_row(effect_id: str, tool: str = CHARGE, run_id: str = "r-1") -> list[str]:
    return [effect_id, tool, "0" * 64, "", run_id, TS]


# --- verdict: config.json ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        b"",
        NOT_UTF8,
        b"{",
        TOO_DEEP.encode(),
        # JSON, but not an object.
        b"5",
        b"[]",
        b'"w1"',
        b"null",
        b'["run_id", "durability", "fault"]',
        # An object that is not a RunConfig: a field absent, unknown, or of the wrong type.
        b'{"run_id": "r-1"}',
        b'{"run_id": "r-1", "durability": "sync", "fault": "none", "colour": "red"}',
        b'{"run_id": 5, "durability": "sync", "fault": "none"}',
        b'{"run_id": null, "durability": "sync", "fault": "none"}',
        b'{"run_id": ["r-1"], "durability": "sync", "fault": "none"}',
        b'{"run_id": "r-1", "durability": [], "fault": "none"}',
        b'{"run_id": "r-1", "durability": {}, "fault": "none"}',
        b'{"run_id": "r-1", "durability": "sync", "fault": "T9"}',
        b'{"run_id": "r-1", "durability": "sync", "fault": "none", "seed": "0"}',
        b'{"run_id": "r-1", "durability": "sync", "fault": "none", "occurrence": 1.5}',
        b'{"run_id": "r-1", "durability": "sync", "fault": "none", "workload": 1}',
    ],
)
def test_a_malformed_config_stops_the_verdict_naming_the_file(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    run = make_run()
    (run / "config.json").write_bytes(content)
    no_verdict(capsys, run, str(run / "config.json"))


def test_a_config_of_another_run_than_its_directory_stops_the_verdict(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str]
) -> None:
    # A copied run directory: its files are those of run r-1, its name says r-2.
    run = make_run()
    copy = run.parent / "r-2"
    shutil.copytree(run, copy)
    no_verdict(capsys, copy, str(copy / "config.json"), "'r-1'", "'r-2'")


def test_a_workload_the_checker_does_not_know_stops_the_verdict(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # `contract.WORKLOADS` may gain a workload before the checker learns to judge it.
    monkeypatch.setattr(verdict_module, "WORKLOADS", {})
    run = make_run()
    no_verdict(capsys, run, str(run / "config.json"), "'w1'")


# --- verdict: state.json ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        b"",
        NOT_UTF8,
        b"{",
        TOO_DEEP.encode(),
        b"5",
        b"[]",
        b"null",
        # `done` is true, false or absent: anything else is not a claim the checker can read.
        b'{"charge_id": 1, "email_id": 1, "done": "yes"}',
        b'{"charge_id": 1, "email_id": 1, "done": 1}',
        b'{"charge_id": 1, "email_id": 1, "done": null}',
        b'{"charge_id": [1], "email_id": 1, "done": true}',
        b'{"charge_id": 1, "email_id": {"id": 1}, "done": true}',
    ],
)
def test_a_malformed_state_stops_the_verdict_naming_the_file(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    run = make_run()
    (run / "state.json").write_bytes(content)
    no_verdict(capsys, run, str(run / "state.json"))


def test_a_state_effect_id_of_the_wrong_type_is_refused_even_when_not_done(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str]
) -> None:
    run = make_run(state={"charge_id": "1", "done": False})
    no_verdict(capsys, run, str(run / "state.json"), "charge_id")


@pytest.mark.parametrize("done", [True, False])
@pytest.mark.parametrize("key", ["charge_id", "email_id"])
@pytest.mark.parametrize("effect_id", [0, -1, -7])
def test_a_state_effect_id_the_ledger_never_issues_stops_the_verdict(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str], effect_id: int, key: str, done: bool
) -> None:
    # A service numbers its rows from 1 (a serial), so no reply ever carried 0 or less: the
    # ledger side refuses those spellings, and so does the state side (#97, AC1).
    run = make_run(state={"charge_id": 1, "email_id": 1, "done": done, key: effect_id})
    error = no_verdict(capsys, run, str(run / "state.json"), key)
    assert f" {effect_id} " in error


# --- verdict: ledger.csv ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        b"",
        NOT_UTF8,
        # The header is UTF-8 and a row is not.
        ",".join(LEDGER_COLUMNS).encode() + b"\n1,payments.charge,\xff,,r-1,x\n",
        # A row with a value too few (even the last one), and with a value too many.
        ledger_text(ledger_row("1")[:4]).encode(),
        ledger_text(ledger_row("1")[:5]).encode(),
        ledger_text(["1"]).encode(),
        ledger_text([*ledger_row("1"), "extra"]).encode(),
        # A field longer than the csv module reads.
        ledger_text(ledger_row(TOO_LONG)).encode(),
        ledger_text(["1", CHARGE, TOO_LONG, "", "r-1", TS]).encode(),
        # A header with a column twice, or in another order.
        (",".join([*LEDGER_COLUMNS, "run_id"]) + "\n").encode(),
        (",".join(reversed(LEDGER_COLUMNS)) + "\n").encode(),
    ],
)
def test_a_malformed_ledger_stops_the_verdict_naming_the_file(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    run = make_run()
    (run / "ledger.csv").write_bytes(content)
    no_verdict(capsys, run, str(run / "ledger.csv"))


@pytest.mark.parametrize(
    "effect_id",
    [
        "-7",
        "+7",
        " 7",
        "7 ",
        "0_7",
        "07",
        "0",
        "7.0",
        "7e0",
        "0x7",
        "",
        # Digits that are not ASCII, which `int` reads as 7.
        "\uff17",
        "\u0667",
        # More than the 18 digits the checker reads. A BIGSERIAL holds this one (its largest
        # id, 2**63 - 1, has 19 digits), but no ledger reaches it: 10**18 rows first.
        "1" * 19,
    ],
)
def test_an_effect_id_the_ledger_never_writes_stops_the_verdict(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str], effect_id: str
) -> None:
    run = make_run()
    with (run / "ledger.csv").open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(LEDGER_COLUMNS)
        writer.writerow(ledger_row(effect_id))
    error = no_verdict(capsys, run, str(run / "ledger.csv"), "effect_id")
    assert repr(effect_id) in error


@pytest.mark.parametrize("effect_id", ["7", "10", "123456789012345678"])
def test_an_effect_id_is_a_positive_decimal_integer_as_the_ledger_writes_it(
    make_run: MakeRun, effect_id: str
) -> None:
    run = make_run(state={"charge_id": int(effect_id), "email_id": 1, "done": True})
    text = ledger_text(ledger_row(effect_id), ledger_row("1", tool=EMAIL))
    (run / "ledger.csv").write_text(text, encoding="utf-8")
    assert main(["verdict", str(run)]) == 0
    written = json.loads((run / "verdict.json").read_text(encoding="utf-8"))
    assert (written["duplicates"], written["missing"], written["belief_mismatch"]) == (0, 0, False)


def test_an_effect_id_listed_twice_for_one_tool_stops_the_verdict(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str]
) -> None:
    # A service numbers its rows with a serial, so the same row twice is a damaged export,
    # which would otherwise be counted as a duplicate effect.
    run = make_run(ledger=[(CHARGE, 1), (CHARGE, 1), (EMAIL, 1)])
    no_verdict(capsys, run, str(run / "ledger.csv"), CHARGE, "line 3")


def test_the_two_tools_may_hold_the_same_effect_id(make_run: MakeRun) -> None:
    assert main(["verdict", str(make_run(ledger=[(CHARGE, 1), (EMAIL, 1)]))]) == 0


def test_a_blank_line_of_the_ledger_is_not_a_row(make_run: MakeRun) -> None:
    run = make_run()
    rows = ledger_text(ledger_row("1"), [], ledger_row("1", tool=EMAIL))
    (run / "ledger.csv").write_text(rows + "\n", encoding="utf-8")
    assert main(["verdict", str(run)]) == 0
    written = json.loads((run / "verdict.json").read_text(encoding="utf-8"))
    assert (written["duplicates"], written["missing"]) == (0, 0)


# --- verdict: events.jsonl --------------------------------------------------------------------

START = event("run_start", "2026-12-22T09:00:00+00:00")
END = event("run_complete", "2026-12-22T09:00:01+00:00")


@pytest.mark.parametrize(
    ("lines", "line"),
    [
        # A line that is JSON but not an object.
        ([START, "5", END], 2),
        ([START, "[]", END], 2),
        ([START, '"crash"', END], 2),
        ([START, "null", END], 2),
        ([START, "true", END], 2),
        # A line that is not JSON.
        ([START, "{", END], 2),
        ([START, END, "run_complete"], 3),
        ([START, TOO_DEEP, END], 2),
        # An event of another run, or of none.
        ([START, event("crash", run_id="r-other"), END], 2),
        ([START, json.dumps({"ts": TS, "event": "crash"}), END], 2),
        ([START, event("crash", run_id=None), END], 2),
        ([event("run_start", run_id=["r-1"]), END], 1),
        # A `ts` that is absent, not a string, not a timestamp, or without its UTC offset.
        ([START, json.dumps({"run_id": "r-1", "event": "crash"}), END], 2),
        ([START, event("worker_start", ts=None), END], 2),
        ([START, event("worker_start", ts=1797930000), END], 2),
        ([START, event("worker_start", ts="yesterday"), END], 2),
        ([START, event("worker_start", ts="2026-12-22T09:00:00"), END], 2),
        ([event("run_start", ts="2026-12-22T09:00:00"), END], 1),
        ([START, event("run_complete", ts="2026-12-22"), END], 2),
        # An `event` that is absent, not a string, or not one of the frozen names.
        ([START, json.dumps({"ts": TS, "run_id": "r-1"}), END], 2),
        ([START, event(name="reboot"), END], 2),
        ([START, json.dumps({"ts": TS, "run_id": "r-1", "event": 5}), END], 2),
        ([START, json.dumps({"ts": TS, "run_id": "r-1", "event": ["crash"]}), END], 2),
        ([START, json.dumps({"ts": TS, "run_id": "r-1", "event": None}), END], 2),
    ],
)
def test_a_malformed_event_stops_the_verdict_naming_the_file_and_the_line(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str], lines: list[str], line: int
) -> None:
    run = make_run()
    (run / "events.jsonl").write_text("".join(text + "\n" for text in lines), encoding="utf-8")
    no_verdict(capsys, run, str(run / "events.jsonl"), f"line {line}")


@pytest.mark.parametrize(
    "content",
    [
        b"",
        NOT_UTF8,
        b"\n\n",
        # The events of a run that ends before it starts, or crashes after its end.
        "\n".join([event("run_start", "2026-12-22T09:00:05+00:00"), END]).encode(),
        "\n".join([START, END, event("crash", "2026-12-22T09:00:02+00:00")]).encode(),
        # No start, and no end.
        END.encode(),
        START.encode(),
    ],
)
def test_events_that_cannot_be_timed_stop_the_verdict_naming_the_file(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    run = make_run()
    (run / "events.jsonl").write_bytes(content)
    no_verdict(capsys, run, str(run / "events.jsonl"))


def test_blank_lines_between_events_are_not_events(make_run: MakeRun) -> None:
    run = make_run()
    (run / "events.jsonl").write_text(f"{START}\n\n{END}\r\n\n", encoding="utf-8")
    assert main(["verdict", str(run)]) == 0
    assert json.loads((run / "verdict.json").read_text(encoding="utf-8"))["run_ms"] == 1000.0


# --- aggregate --------------------------------------------------------------------------------


@pytest.fixture
def runs(tmp_path: Path, make_run: MakeRun) -> Path:
    """Two judged runs of one cell."""
    root = tmp_path / "runs"
    for run_id in ("none-1", "none-2"):
        write_verdict(make_run(run_id, root=root))
    return root


def no_aggregate(capsys: pytest.CaptureFixture[str], runs: Path, *named: str) -> str:
    out = runs.parent / "cells.csv"
    error = refused(capsys, ["aggregate", str(runs), str(out)], *named)
    assert not out.exists()
    return error


VERDICT = {
    "duplicates": 0,
    "missing": 0,
    "belief_mismatch": False,
    "restarts": 0,
    "recovery_ms": None,
    "run_ms": 900.0,
}


def verdict_with(**changed: object) -> bytes:
    return json.dumps({**VERDICT, **changed}).encode()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        NOT_UTF8,
        b"{",
        TOO_DEEP.encode(),
        b"5",
        b"[]",
        b"null",
        b'["duplicates", "missing", "belief_mismatch", "restarts", "recovery_ms", "run_ms"]',
        verdict_with(duplicates="0"),
        verdict_with(duplicates=-1),
        verdict_with(duplicates=1.0),
        verdict_with(missing=None),
        verdict_with(belief_mismatch=1),
        verdict_with(belief_mismatch="false"),
        verdict_with(restarts=[]),
        verdict_with(recovery_ms="1.0"),
        verdict_with(run_ms=None),
        verdict_with(run_ms="900"),
        verdict_with(run_ms=-1.0),
        verdict_with(colour="red"),
        # JSON's own spellings of values that are not finite numbers.
        b'{"duplicates": 0, "missing": 0, "belief_mismatch": false, "restarts": 0,'
        b' "recovery_ms": null, "run_ms": NaN}',
        b'{"duplicates": 0, "missing": 0, "belief_mismatch": false, "restarts": 0,'
        b' "recovery_ms": Infinity, "run_ms": 1}',
        b'{"duplicates": 0, "missing": 0, "belief_mismatch": false, "restarts": 0,'
        b' "recovery_ms": null, "run_ms": 1e999}',
        # Integers too large for the arithmetic of a cell.
        verdict_with(run_ms=0).replace(b'"run_ms": 0', b'"run_ms": ' + TOO_LARGE.encode()),
        verdict_with(recovery_ms=0).replace(
            b'"recovery_ms": 0', b'"recovery_ms": ' + TOO_LARGE.encode()
        ),
        verdict_with().replace(b'"duplicates": 0', b'"duplicates": ' + TOO_LARGE.encode()),
    ],
)
def test_a_malformed_verdict_stops_the_aggregate_naming_the_file(
    runs: Path, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    (runs / "none-2" / "verdict.json").write_bytes(content)
    no_aggregate(capsys, runs, str(runs / "none-2" / "verdict.json"))


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("events.jsonl", NOT_UTF8),
        ("events.jsonl", b"5\n"),
        ("events.jsonl", b"[]\n"),
        ("events.jsonl", b"{\n"),
        ("events.jsonl", event("run_failed", run_id="none-1").encode()),
        ("events.jsonl", json.dumps({"ts": TS, "run_id": "none-2", "event": 5}).encode()),
        ("config.json", b""),
        ("config.json", NOT_UTF8),
        ("config.json", b"[]"),
        ("config.json", b'{"run_id": "none-2"}'),
    ],
)
def test_a_malformed_file_of_a_run_stops_the_aggregate_naming_the_file(
    runs: Path, capsys: pytest.CaptureFixture[str], name: str, content: bytes
) -> None:
    (runs / "none-2" / name).write_bytes(content)
    no_aggregate(capsys, runs, str(runs / "none-2" / name))


def test_a_run_directory_missing_its_events_stops_the_aggregate(
    runs: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (runs / "none-2" / "events.jsonl").unlink()
    no_aggregate(capsys, runs, "events.jsonl", "none-2")


def test_a_copied_run_directory_stops_the_aggregate(
    runs: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The copy holds the configuration and the verdict of none-1: counted, it would be a
    # third run of the cell that was never made.
    shutil.copytree(runs / "none-1", runs / "none-1-copy")
    no_aggregate(capsys, runs, str(runs / "none-1-copy" / "config.json"), "'none-1'")


def test_a_run_id_seen_twice_stops_the_aggregate(
    runs: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A link to a run directory is that run again under another name.
    (runs / "none-3").symlink_to(runs / "none-1", target_is_directory=True)
    no_aggregate(capsys, runs, "'none-1'", "twice", "none-3")


def test_runs_that_is_not_a_directory_stops_the_aggregate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for runs in (tmp_path / "absent", tmp_path / "file"):
        (tmp_path / "file").write_text("", encoding="utf-8")
        refused(capsys, ["aggregate", str(runs), str(tmp_path / "cells.csv")], str(runs))


# --- compare ----------------------------------------------------------------------------------


@pytest.fixture
def cells(runs: Path, tmp_path: Path) -> Path:
    """The aggregate of `runs`: its header and the row of the cell w1/sync/none/none."""
    out = tmp_path / "cells.csv"
    assert main(["aggregate", str(runs), str(out)]) == 0
    return out


def damaged(cells: Path, row: Callable[[list[str]], list[str]]) -> Path:
    """A copy of the aggregate whose only row is `row` of the original's values."""
    header, values = cells.read_text(encoding="utf-8").splitlines()
    path = cells.with_name("damaged.csv")
    path.write_text(f"{header}\n{','.join(row(values.split(',')))}\n", encoding="utf-8")
    return path


def no_comparison(capsys: pytest.CaptureFixture[str], cells: Path, bad: Path, *named: str) -> None:
    # Whichever side holds it, and compared with itself as well.
    for argv in ([str(cells), str(bad)], [str(bad), str(cells)], [str(bad), str(bad)]):
        refused(capsys, ["compare", *argv], str(bad), *named)


def test_an_aggregate_row_shorter_than_its_header_stops_the_comparison(
    cells: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A truncated cells.csv: the cell's four values and nothing after them.
    bad = damaged(cells, lambda values: values[:4])
    no_comparison(capsys, cells, bad, "w1,sync,none,none", "line 2")


@pytest.mark.parametrize("keep", [1, 5, 20])
def test_an_aggregate_row_with_a_value_too_few_stops_the_comparison(
    cells: Path, capsys: pytest.CaptureFixture[str], keep: int
) -> None:
    no_comparison(capsys, cells, damaged(cells, lambda values: values[:keep]), "line 2")


def test_an_aggregate_row_with_a_value_too_many_stops_the_comparison(
    cells: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    no_comparison(capsys, cells, damaged(cells, lambda values: [*values, "0"]), "line 2")


@pytest.mark.parametrize(
    "count", ["x", "", "-1", "+1", " 1", "1 ", "1.0", "01", "1_0", "\uff11", "1" * 19, TOO_LONG]
)
@pytest.mark.parametrize("column", [4, 15])
def test_a_count_the_aggregate_never_writes_stops_the_comparison(
    cells: Path, capsys: pytest.CaptureFixture[str], count: str, column: int
) -> None:
    # Columns 4 and 15 are `runs` and `duplicates`.
    def row(values: list[str]) -> list[str]:
        return [*values[:column], count, *values[column + 1 :]]

    no_comparison(capsys, cells, damaged(cells, row))


@pytest.mark.parametrize(
    ("column", "value"),
    [
        # Columns 0 to 3 are `workload`, `durability`, `fix` and `fault`.
        (0, "w2"),
        (0, ""),
        (1, "fsync"),
        (1, "SYNC"),
        (1, ""),
        (2, "idempotent"),
        (2, " none"),
        (2, ""),
        (3, "T9"),
        (3, "t4"),
        (3, "T4 "),
        (3, ""),
        # A value of another axis.
        (1, "T4"),
        (3, "sync"),
    ],
)
def test_a_cell_value_off_the_axes_of_the_contract_stops_the_comparison(
    cells: Path, capsys: pytest.CaptureFixture[str], column: int, value: str
) -> None:
    # `aggregate` writes the values of a `RunConfig` only, so a cell off `contract.WORKLOADS`,
    # `DURABILITIES`, `FIXES` or `FAULTS` is a damaged file: two files that hold the same
    # unknown cell must not agree (#97, AC2).
    def row(values: list[str]) -> list[str]:
        return [*values[:column], value, *values[column + 1 :]]

    no_comparison(capsys, cells, damaged(cells, row), "line 2", repr(value))


@pytest.mark.parametrize("content", [b"", NOT_UTF8, b"\n", b'"workload,durability\n'])
def test_a_file_that_is_not_csv_text_stops_the_comparison(
    cells: Path, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    bad = cells.with_name("damaged.csv")
    bad.write_bytes(content)
    no_comparison(capsys, cells, bad)


def test_an_aggregate_without_a_cell_stops_the_comparison(
    cells: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The header alone: two such files would otherwise agree on nothing at all.
    bad = cells.with_name("damaged.csv")
    bad.write_text(cells.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
    no_comparison(capsys, cells, bad, "no cell")


def test_an_aggregate_with_a_column_twice_stops_the_comparison(
    cells: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    header, values = cells.read_text(encoding="utf-8").splitlines()
    bad = cells.with_name("damaged.csv")
    bad.write_text(f"{header},runs\n{values},31\n", encoding="utf-8")
    no_comparison(capsys, cells, bad, "twice")


def test_an_aggregate_that_is_a_directory_stops_the_comparison(
    cells: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    no_comparison(capsys, cells, cells.parent)


# --- JSON nested about as deep as the decoder reads (#97, AC6) --------------------------------
#
# `TOO_DEEP` is far past the decoder's limit, so the decoder refuses it. A value just under the
# limit parses, and whatever touches it afterwards recurses again: its `repr` in an error
# message, most of all. The limit depends on the interpreter and on the depth of the stack, so
# the tests measure it, then take every depth from well under it to just over it.


def nested(depth: int) -> str:
    return "[" * depth + "]" * depth


def reads(depth: int) -> bool:
    try:
        json.loads(nested(depth))
    except RecursionError:
        return False
    return True


def depths_around_the_decoder_limit() -> list[int]:
    """About 900 levels, and each depth from 24 under the deepest `json.loads` reads to 3 over."""
    low, high = 1, 2
    while reads(high):
        low, high = high, high * 2
        assert high <= 2**22, "json.loads has no depth limit here: this sweep needs one"
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if reads(middle) else (low, middle)
    return sorted({900, *range(max(low - 24, 1), low + 4)})


def read_or_refused(capsys: pytest.CaptureFixture[str], argv: list[str], named: str) -> None:
    """The command reads its input (0) or refuses it naming `named` (2): never a traceback."""
    status = main(argv)
    captured = capsys.readouterr()
    assert status in (0, 2)
    if status == 2:
        assert captured.err.startswith("eoa.checker: ")
        assert named in captured.err
        assert "Traceback" not in captured.err


@pytest.mark.parametrize(
    ("name", "template"),
    [
        ("config.json", '{"run_id": "r-1", "durability": DEEP, "fault": "none"}'),
        ("config.json", '{"run_id": DEEP, "durability": "sync", "fault": "none"}'),
        ("config.json", '{"run_id": "r-1", "durability": "sync", "fault": "none", "seed": DEEP}'),
        ("config.json", '{"run_id": "r-1", "durability": "sync", "fault": "none", "x": DEEP}'),
        ("state.json", "DEEP"),
        ("state.json", '{"charge_id": DEEP, "email_id": 1, "done": true}'),
        ("state.json", '{"charge_id": 1, "email_id": 1, "done": DEEP}'),
        # A key the checker does not read.
        ("state.json", '{"charge_id": 1, "email_id": 1, "done": true, "note": DEEP}'),
        ("events.jsonl", f'{START}\n{{"ts": "{TS}", "run_id": "r-1", "event": DEEP}}\n{END}\n'),
        ("events.jsonl", f'{START}\n{{"ts": DEEP, "run_id": "r-1", "event": "crash"}}\n{END}\n'),
        ("events.jsonl", f'{START}\n{{"ts": "{TS}", "run_id": DEEP, "event": "crash"}}\n{END}\n'),
        ("events.jsonl", f"{START}\nDEEP\n{END}\n"),
        # A field of an event the checker does not read.
        (
            "events.jsonl",
            f'{START}\n{{"ts": "{TS}", "run_id": "r-1", "event": "crash", "x": DEEP}}\n{END}\n',
        ),
    ],
)
def test_a_run_file_nested_about_as_deep_as_the_decoder_reads_is_read_or_refused(
    make_run: MakeRun, capsys: pytest.CaptureFixture[str], name: str, template: str
) -> None:
    run = make_run()
    for depth in depths_around_the_decoder_limit():
        (run / name).write_text(template.replace("DEEP", nested(depth)), encoding="utf-8")
        read_or_refused(capsys, ["verdict", str(run)], str(run / name))


@pytest.mark.parametrize(
    "field", ["duplicates", "missing", "belief_mismatch", "restarts", "recovery_ms", "run_ms", "x"]
)
def test_a_verdict_nested_about_as_deep_as_the_decoder_reads_is_read_or_refused(
    runs: Path, capsys: pytest.CaptureFixture[str], field: str
) -> None:
    path = runs / "none-2" / "verdict.json"
    out = runs.parent / "cells.csv"
    template = json.dumps({**VERDICT, field: "DEEP"}).replace('"DEEP"', "DEEP")
    for depth in depths_around_the_decoder_limit():
        path.write_text(template.replace("DEEP", nested(depth)), encoding="utf-8")
        read_or_refused(capsys, ["aggregate", str(runs), str(out)], str(path))
