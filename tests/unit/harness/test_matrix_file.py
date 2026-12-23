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
from pathlib import Path

import pytest

from eoa.harness import __main__ as cli
from eoa.harness import matrix
from eoa.harness.matrix import MATRIX_FILE, Cell
from eoa.services import contract

FILE = cli.matrix_file({})
SMOKE_CELLS = ("sync/none/none", "sync/none/T4", "exit/none/T5", "async/none/T5", "async/none/T3")
# Per cell: the duplicate charges, the restarts and the belief mismatch of every run. No cell
# expects a duplicate email.
SMOKE_EXPECTS = {
    "sync/none/none": (0, 0, False),
    "sync/none/T4": (1, 1, True),
    "exit/none/T5": (1, 1, True),
    "async/none/T5": (0, 1, False),
    # Plan Section 4.3: the lost reply is retried in the same worker, a duplicate without a crash.
    "async/none/T3": (1, 0, True),
}


def test_the_default_matrix_file_is_beside_src_and_exists() -> None:
    assert Path(matrix.__file__).resolve().parents[3] / MATRIX_FILE == FILE
    assert FILE.is_file(), f"{FILE} is missing: the image must carry experiments/matrix.yaml"


def test_the_file_defines_baseline_and_smoke() -> None:
    assert sorted(matrix.load(FILE)) == ["baseline", "smoke"]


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


def test_smoke_is_its_five_named_cells_of_3_runs_15_runs() -> None:
    matrices = matrix.load(FILE)
    smoke = matrices["smoke"]
    assert [cell.label for cell in smoke.cells] == list(SMOKE_CELLS)
    assert (smoke.runs, smoke.shards) == (3, 1)
    assert len(smoke.configs("p1")) == 15
    assert set(smoke.cells) <= set(matrices["baseline"].cells)


def test_smoke_expects_the_sprint_2_verdicts_and_the_duplicate_of_t3() -> None:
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
