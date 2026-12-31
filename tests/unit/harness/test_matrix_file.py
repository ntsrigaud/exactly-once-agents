"""The committed matrix file, at the harness's default path (ticket 3.2, AC2 and AC4).

`experiments/matrix.yaml` is in the image (`docker/Dockerfile.dockerignore` lets that one file
of `experiments/` into the build context), at the path `python -m eoa.harness` reads without
`--file`: `/app/experiments/matrix.yaml`. These tests run in the image's `unit` role and on the
native runners' checkout, and read the file the harness would: they pin the matrices this sprint
runs, so an image whose matrix is another one fails its own unit tests.
`docker/tests/test_make.py::MatrixFile` checks the same file on the checkout against PyYAML.

A result is tied to the matrix it came from by `matrix.read`, which gives the SHA-256 of the
bytes it parsed: the harness records it in each run's `versions.json` (`test_cli.py`).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from eoa.harness import __main__ as cli
from eoa.harness import matrix
from eoa.harness.matrix import MATRIX_FILE, Cell
from eoa.services import contract

FILE = cli.matrix_file({})
# The five cells without a fix, as since ticket 3.2, then one cell with a crash fault for each
# fix value (ticket 4c.2, #17 AC2): the crash at T4 under `async`, which duplicates the charge
# without a fix (ADR 0007, Section 5: `async`, `T4`, 2/1) and gives 1/1 under every fix value.
SMOKE_NONE_CELLS = (
    "sync/none/none",
    "sync/none/T4",
    "exit/none/T5",
    "async/none/T5",
    "async/none/T3",
)
SMOKE_FIX_CELLS = ("async/client/T4", "async/server/T4", "async/both/T4")
SMOKE_CELLS = SMOKE_NONE_CELLS + SMOKE_FIX_CELLS
# Per cell: the duplicate charges, the restarts and the belief mismatch of every run. No cell
# expects a duplicate email.
SMOKE_EXPECTS = {
    "sync/none/none": (0, 0, False),
    "sync/none/T4": (1, 1, True),
    "exit/none/T5": (1, 1, True),
    "async/none/T5": (0, 1, False),
    # Plan Section 4.3: the lost reply is retried in the same worker, a duplicate without a crash.
    "async/none/T3": (1, 0, True),
    # ADR 0007, Section 5: every cell with a fix is one charge and one email, so no duplicate
    # and no belief mismatch; "the fix removes the duplicate, not the crash", so the one restart
    # of the cell's `none` cell stays.
    "async/client/T4": (0, 1, False),
    "async/server/T4": (0, 1, False),
    "async/both/T4": (0, 1, False),
}


def test_the_default_matrix_file_is_beside_src_and_exists() -> None:
    assert Path(matrix.__file__).resolve().parents[3] / MATRIX_FILE == FILE
    assert FILE.is_file(), f"{FILE} is missing: the image must carry experiments/matrix.yaml"


def test_the_file_defines_baseline_full_and_smoke() -> None:
    assert sorted(matrix.load(FILE)) == ["baseline", "full", "smoke"]


def test_full_is_every_cell_of_the_three_axes_30_runs_each_2160_runs() -> None:
    # Ticket 4c.2, #17 AC1: durability x fix x fault as `contract` freezes them (ADR 0005), each
    # cell once, in the order of the axes; ADR 0007, Section 5, states the outcome of each.
    full = matrix.load(FILE)["full"]
    axes = [
        Cell(durability=durability, fix=fix, fault=fault)
        for durability in contract.DURABILITIES
        for fix in contract.FIXES
        for fault in contract.FAULTS
    ]
    assert list(full.cells) == axes
    assert (len(contract.DURABILITIES), len(contract.FIXES), len(contract.FAULTS)) == (3, 4, 6)
    assert (len(full.cells), len(set(full.cells)), full.runs) == (72, 72, 30)
    assert len(full.configs("p1")) == 2160
    # As `baseline`: the matrix is the measurement, and no cell has an expectation.
    assert full.expect == {}


def test_full_holds_baseline_as_its_cells_without_a_fix() -> None:
    matrices = matrix.load(FILE)
    without_a_fix = [cell for cell in matrices["full"].cells if cell.fix == "none"]
    assert without_a_fix == list(matrices["baseline"].cells)
    assert matrices["full"].runs == matrices["baseline"].runs


def test_full_runs_in_10_shards_of_216_runs() -> None:
    # The count the matrix workflow takes from the file (ticket 4c.4, #163 AC2): 216 runs a
    # shard, so that a shard job pays the image download ten times and not 48 (25 min 36 s was
    # the slowest measured on the amd64 class, run 51354658844), and still ends inside its 90
    # minutes there with every step at its slowest. The arithmetic is in the file;
    # `docker/tests/test_workflow.py` holds the bound.
    full = matrix.load(FILE)["full"]
    assert full.shards == 10
    sizes = {
        len(matrix.Shard(index, full.shards).take(full.configs("p1")))
        for index in range(1, full.shards + 1)
    }
    assert sizes == {216}


def test_every_shard_of_full_holds_3_runs_of_every_cell() -> None:
    # Ticket 4c.4, #163 AC2. With 48 shards a cell's 30 runs went to 30 different shards, one
    # run each. With fewer shards than runs a cell's runs share shards: a shard takes every
    # tenth run of the list, a cell is 30 runs in a row, and 10 divides 30, so each shard takes
    # exactly 3 runs of every one of the 72 cells. No cell is tied to one shard: its runs are in
    # all ten, and a shard that is lost takes 3 of the 30 runs of each cell, not a cell.
    full = matrix.load(FILE)["full"]
    assert full.runs % full.shards == 0
    for index in range(1, full.shards + 1):
        taken = matrix.Shard(index, full.shards).take(full.configs("p1"))
        seeds: dict[tuple[str, str, str], list[int]] = {}
        for config in taken:
            seeds.setdefault((config.durability, config.fix, config.fault), []).append(config.seed)
        assert set(seeds) == {(cell.durability, cell.fix, cell.fault) for cell in full.cells}
        # The same three seeds of every cell: those of the shard's residue modulo 10.
        assert set(map(tuple, seeds.values())) == {(index - 1, index + 9, index + 19)}
        # So every shard holds every durability, every fix value and every fault equally.
        assert {config.durability for config in taken} == set(contract.DURABILITIES)
        assert {config.fix for config in taken} == set(contract.FIXES)
        assert {config.fault for config in taken} == set(contract.FAULTS)


def test_show_full_prints_72_cells_and_2160_runs(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["show", "full"], env={}) == 0
    shown = json.loads(capsys.readouterr().out)
    assert (shown["name"], shown["runs"], shown["shards"]) == ("full", 30, 10)
    assert (len(shown["cells"]), shown["total_runs"]) == (72, 2160)
    assert shown["expect"] == {}


def test_baseline_is_18_cells_of_30_runs_540_runs_in_8_shards() -> None:
    baseline = matrix.load(FILE)["baseline"]
    assert [cell.label for cell in baseline.cells] == [
        f"{durability}/none/{fault}"
        for durability in ("exit", "async", "sync")
        for fault in ("none", "T2", "T3", "T4", "T5", "T6")
    ]
    assert (len(baseline.cells), baseline.runs, baseline.shards) == (18, 30, 8)
    assert len(baseline.configs("p1")) == 540
    assert baseline.expect == {}


def test_smoke_is_its_eight_named_cells_of_3_runs_24_runs() -> None:
    matrices = matrix.load(FILE)
    smoke = matrices["smoke"]
    assert [cell.label for cell in smoke.cells] == list(SMOKE_CELLS)
    assert (smoke.runs, smoke.shards) == (3, 1)
    assert len(smoke.configs("p1")) == 24
    assert set(smoke.cells) <= set(matrices["full"].cells)


def test_smoke_keeps_its_five_cells_without_a_fix_which_are_cells_of_baseline() -> None:
    matrices = matrix.load(FILE)
    without_a_fix = [cell for cell in matrices["smoke"].cells if cell.fix == "none"]
    assert [cell.label for cell in without_a_fix] == list(SMOKE_NONE_CELLS)
    assert set(without_a_fix) <= set(matrices["baseline"].cells)


def test_smoke_has_a_cell_with_a_crash_fault_for_each_fix_value() -> None:
    # Ticket 4c.2, #17 AC2: eoa CI proves each fix value on every PR, on a fault that crashes
    # the worker and that duplicates the charge when the cell has no fix.
    smoke = matrix.load(FILE)["smoke"]
    with_a_fix = [cell for cell in smoke.cells if cell.fix != "none"]
    assert [cell.label for cell in with_a_fix] == list(SMOKE_FIX_CELLS)
    assert {cell.fix for cell in with_a_fix} == set(contract.FIXES) - {"none"}
    for cell in with_a_fix:
        assert cell.fault in contract.WORKER_CRASH_POINTS, cell.label
        # The same fault without a fix duplicates the charge. That cell is at durability `sync`
        # whatever the durability of this one: smoke has no `none` cell for each.
        unfixed = smoke.expect[Cell(durability="sync", fix="none", fault=cell.fault)]
        assert unfixed.duplicates["payments.charge"] == 1, cell.label
        assert smoke.expect[cell].of_each_tool() == {"payments.charge": 0, "email.send": 0}
        assert (smoke.expect[cell].restarts, smoke.expect[cell].belief_mismatch) == (1, False)


def test_smoke_expects_the_sprint_2_verdicts_the_duplicate_of_t3_and_none_with_a_fix() -> None:
    smoke = matrix.load(FILE)["smoke"]
    assert {cell.label for cell in smoke.expect} == set(SMOKE_CELLS) == set(SMOKE_EXPECTS)
    for label, (charges, restarts, mismatch) in SMOKE_EXPECTS.items():
        expected = smoke.expect[Cell.parse(label)]
        # Each expectation names both tools: the duplicate is a charge, never an email.
        assert expected.duplicates == {"payments.charge": charges, "email.send": 0}, label
        assert (expected.restarts, expected.belief_mismatch) == (restarts, mismatch), label


def test_every_cell_is_on_the_frozen_axes() -> None:
    for each in matrix.load(FILE).values():
        for cell in each.cells:
            assert cell.durability in contract.DURABILITIES
            assert cell.fix in contract.FIXES
            assert cell.fault in contract.FAULTS


def test_the_shards_the_file_names_split_each_matrix_whole() -> None:
    for each in matrix.load(FILE).values():
        whole = [config.run_id for config in each.configs("p1")]
        shards = [
            [config.run_id for config in matrix.Shard(index, each.shards).take(each.configs("p1"))]
            for index in range(1, each.shards + 1)
        ]
        assert sorted(run for shard in shards for run in shard) == sorted(whole)
        assert len(set(whole)) == len(whole)


# --- The file a result came from --------------------------------------------------------------


def test_read_gives_the_matrices_with_the_digest_of_the_bytes_it_parsed() -> None:
    source = matrix.read(FILE)
    assert source.file == str(FILE)
    assert source.sha256 == hashlib.sha256(FILE.read_bytes()).hexdigest()
    assert source.matrices == matrix.load(FILE)


def test_another_matrix_file_has_another_digest(tmp_path: Path) -> None:
    other = tmp_path / "matrix.yaml"
    other.write_bytes(FILE.read_bytes() + b"# changed\n")
    source = matrix.read(other)
    assert source.file == str(other)
    assert source.sha256 != matrix.read(FILE).sha256
    assert source.matrices == matrix.load(FILE)


def test_a_relative_file_is_recorded_by_its_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "m.yaml").write_bytes(FILE.read_bytes())
    monkeypatch.chdir(tmp_path)
    assert matrix.read(Path("m.yaml")).file == str(tmp_path / "m.yaml")


def test_a_file_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    damaged = tmp_path / "matrix.yaml"
    damaged.write_bytes(b"matrices:\n  \xff\n")
    with pytest.raises(ValueError, match="not UTF-8"):
        matrix.read(damaged)
