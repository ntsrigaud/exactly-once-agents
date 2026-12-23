"""An error of the checker itself is status 70, told apart from input it cannot read (#97, AC5).

Status 2 says "this input cannot be read or judged" and names the file (ADR 0008). A defect of
the checker's own logic must not say that: a `ValueError` raised by its arithmetic is no finding
about a file. Nor may it end with Python's own status for an uncaught exception, 1, which is
`compare`'s "a difference was printed". So the readers raise `eoa.checker.files.InputError`, a
`ValueError`, for input, and `main` reports every other exception as the harness does
(`eoa.harness.__main__`): status 70, with the traceback.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

import eoa.checker.aggregate as aggregate_module
import eoa.checker.compare as compare_module
import eoa.checker.verdict as verdict_module
from eoa.checker import __main__ as cli
from eoa.checker import files
from eoa.checker.verdict import write_verdict

MakeRun = Callable[..., Path]

DEFECTS = [ValueError("a defect"), KeyError("a defect"), ZeroDivisionError("a defect")]


def defect(error: Exception) -> Callable[..., object]:
    def raises(*args: object, **kwargs: object) -> object:
        raise error

    return raises


def internal(capsys: pytest.CaptureFixture[str], argv: list[str], error: Exception) -> None:
    """Run the command, which must end with status 70 and the traceback of `error`."""
    assert cli.main(argv) == cli.EXIT_INTERNAL == 70
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback (most recent call last)" in captured.err
    assert f"{type(error).__name__}: " in captured.err
    assert captured.err.splitlines()[-1].startswith("eoa.checker: internal error")


@pytest.fixture
def runs(tmp_path: Path, make_run: MakeRun) -> Path:
    root = tmp_path / "runs"
    for run_id in ("none-1", "none-2"):
        write_verdict(make_run(run_id, root=root))
    return root


@pytest.fixture
def cells(runs: Path, tmp_path: Path) -> Path:
    out = tmp_path / "cells.csv"
    assert cli.main(["aggregate", str(runs), str(out)]) == 0
    return out


@pytest.mark.parametrize("error", DEFECTS, ids=lambda error: type(error).__name__)
def test_an_error_of_the_verdicts_own_logic_is_status_70_and_writes_no_verdict(
    make_run: MakeRun,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    run = make_run()
    monkeypatch.setattr(verdict_module, "effect_counts", defect(error))
    internal(capsys, ["verdict", str(run)], error)
    assert not (run / "verdict.json").exists()


@pytest.mark.parametrize("error", DEFECTS, ids=lambda error: type(error).__name__)
def test_an_error_of_the_aggregates_own_logic_is_status_70_and_writes_no_aggregate(
    runs: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    out = runs.parent / "cells.csv"
    monkeypatch.setattr(aggregate_module, "cell_row", defect(error))
    internal(capsys, ["aggregate", str(runs), str(out)], error)
    assert not out.exists()


@pytest.mark.parametrize("error", DEFECTS, ids=lambda error: type(error).__name__)
def test_an_error_of_the_comparisons_own_logic_is_status_70_never_a_difference(
    cells: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    # Python's own status for an uncaught exception is 1: "a difference was printed".
    monkeypatch.setattr(compare_module, "cell_order", defect(error))
    internal(capsys, ["compare", str(cells), str(cells)], error)


def test_the_wilson_interval_of_an_impossible_count_is_an_error_of_the_checker(
    runs: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A real one: `wilson` raises `ValueError` for a count no cell can hold. That is a defect of
    # the aggregation, never something a file said.
    wilson = aggregate_module.wilson
    monkeypatch.setattr(aggregate_module, "wilson", lambda k, n: wilson(n + 1, n))
    internal(capsys, ["aggregate", str(runs), str(runs.parent / "cells.csv")], ValueError())


def test_input_that_cannot_be_read_stays_status_2_without_a_traceback(
    make_run: MakeRun, runs: Path, cells: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = make_run()
    (run / "state.json").write_text(json.dumps({"done": "yes"}), encoding="utf-8")
    absent = run / "absent"
    bad = cells.with_name("bad.csv")
    bad.write_text("cell,rate\n", encoding="utf-8")
    (runs / "none-2" / "verdict.json").write_text("[]", encoding="utf-8")
    for argv, named in (
        # A damaged file (`InputError`) and a missing one (`OSError`), for each command.
        (["verdict", str(run)], str(run / "state.json")),
        (["verdict", str(absent)], str(absent)),
        (["aggregate", str(runs), str(runs.parent / "out.csv")], "verdict.json"),
        (["aggregate", str(absent), str(runs.parent / "out.csv")], str(absent)),
        (["compare", str(cells), str(bad)], str(bad)),
        (["compare", str(cells), str(absent)], str(absent)),
    ):
        assert cli.main(argv) == cli.EXIT_REFUSED == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("eoa.checker: ")
        assert named in captured.err
        assert "Traceback" not in captured.err
        assert "internal error" not in captured.err


def test_an_input_error_is_a_value_error_so_a_caller_of_the_readers_still_catches_it(
    make_run: MakeRun,
) -> None:
    # `eoa.harness` calls `write_verdict` and `write_cells` and catches `ValueError`.
    assert issubclass(files.InputError, ValueError)
    run = make_run()
    (run / "ledger.csv").write_text("", encoding="utf-8")
    with pytest.raises(files.InputError, match=r"ledger\.csv"):
        write_verdict(run)


def test_the_statuses_are_documented_with_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "Exit status: 0" in out
    assert "70 on an error of the checker itself" in out
    assert (cli.EXIT_DIFFERENT, cli.EXIT_REFUSED, cli.EXIT_INTERNAL) == (1, 2, 70)
