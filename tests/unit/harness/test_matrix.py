"""The matrix file, its cells, run ids and shards (ticket 3.2, AC2 and AC3).

`experiments/matrix.yaml` is read by `eoa.harness.matrix`, which reads a small subset of YAML
with the standard library alone. These tests pin the subset against PyYAML on the forms the
file uses, the validation of a matrix against the frozen axes (ADR 0005), the run ids, and the
shards: for every shard count from 1 to 8 the shards are pairwise disjoint and their union is
the whole matrix.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from eoa.harness import matrix
from eoa.harness.matrix import Cell, Expectation, Matrix, Shard
from eoa.services import contract
from eoa.services.contract import RunConfig

BASELINE_CELLS = tuple(
    f"{durability}/none/{fault}"
    for durability in contract.DURABILITIES
    for fault in contract.FAULTS
)
SMOKE_CELLS = ("sync/none/none", "sync/none/T4", "exit/none/T5", "async/none/T5", "async/none/T3")

SAMPLE = """\
# Every cell actually run.
matrices:
  baseline:
    runs: 30
    shards: 8
    cells:
{baseline}
  smoke:
    runs: 3   # three runs of each
    shards: 1
    cells:
{smoke}
    expect:
      sync/none/none:
        duplicates:
          payments.charge: 0
          email.send: 0
        restarts: 0
        belief_mismatch: false
      sync/none/T4:
        duplicates:
          payments.charge: 1
        belief_mismatch: true
""".format(
    baseline="\n".join(f"      - {cell}" for cell in BASELINE_CELLS),
    smoke="\n".join(f"      - {cell}" for cell in SMOKE_CELLS),
)


def sample() -> dict[str, Matrix]:
    return matrix.parse(SAMPLE, "matrix.yaml")


def test_the_subset_reader_agrees_with_pyyaml_on_the_forms_the_file_uses() -> None:
    assert matrix.read_yaml_subset(SAMPLE, "matrix.yaml") == yaml.safe_load(SAMPLE)


def test_a_matrix_holds_its_runs_shards_cells_and_expectations() -> None:
    matrices = sample()
    assert sorted(matrices) == ["baseline", "smoke"]
    baseline, smoke = matrices["baseline"], matrices["smoke"]
    assert (baseline.name, baseline.runs, baseline.shards) == ("baseline", 30, 8)
    assert [cell.label for cell in baseline.cells] == list(BASELINE_CELLS)
    assert len(baseline.cells) == 18
    assert baseline.expect == {}
    assert (smoke.runs, smoke.shards) == (3, 1)
    assert [cell.label for cell in smoke.cells] == list(SMOKE_CELLS)
    assert smoke.expect == {
        Cell.parse("sync/none/none"): Expectation(
            duplicates={"payments.charge": 0, "email.send": 0}, restarts=0, belief_mismatch=False
        ),
        Cell.parse("sync/none/T4"): Expectation(
            duplicates={"payments.charge": 1}, belief_mismatch=True
        ),
    }


def test_an_expectation_names_the_duplicates_of_each_tool() -> None:
    # A tool the expectation does not name is expected to show no duplicate; what it does not
    # state of the restarts and the belief is not compared.
    charge = Expectation(duplicates={"payments.charge": 1})
    assert charge.of_each_tool() == {"payments.charge": 1, "email.send": 0}
    assert (charge.restarts, charge.belief_mismatch) == (None, None)
    assert charge.to_json() == {"duplicates": {"payments.charge": 1}}
    whole = Expectation(duplicates={"email.send": 0}, restarts=1, belief_mismatch=False)
    assert whole.of_each_tool() == {"payments.charge": 0, "email.send": 0}
    assert whole.to_json() == {
        "duplicates": {"email.send": 0},
        "restarts": 1,
        "belief_mismatch": False,
    }
    assert "payments.charge: 1" in charge.text() and "email.send: 0" in charge.text()
    assert "restarts: 1" in whole.text() and "belief_mismatch: false" in whole.text()


def test_true_and_false_are_read_as_the_value_of_a_key_only() -> None:
    text = "matrices:\n  m:\n    a: true\n    b: false\n"
    assert matrix.read_yaml_subset(text, "f") == {"matrices": {"m": {"a": True, "b": False}}}
    assert matrix.read_yaml_subset(text, "f") == yaml.safe_load(text)


def test_a_cell_is_durability_fix_fault_on_the_frozen_axes() -> None:
    cell = Cell.parse("sync/none/T4")
    assert (cell.workload, cell.durability, cell.fix, cell.fault) == ("w1", "sync", "none", "T4")
    assert cell.label == "sync/none/T4"
    for durability in contract.DURABILITIES:
        for fix in contract.FIXES:
            for fault in contract.FAULTS:
                assert Cell.parse(f"{durability}/{fix}/{fault}").label == (
                    f"{durability}/{fix}/{fault}"
                )


@pytest.mark.parametrize(
    "label",
    ["sync/none", "sync/none/T4/1", "sync/none/T9", "never/none/T4", "sync/all/T4", "", "//"],
)
def test_a_cell_off_the_axes_is_refused_naming_it(label: str) -> None:
    with pytest.raises(ValueError, match="cell"):
        Cell.parse(label)


def test_the_runs_of_a_matrix_are_its_cells_times_its_seeds_in_file_order() -> None:
    smoke = sample()["smoke"]
    configs = smoke.configs("p1")
    assert len(configs) == 15
    assert all(isinstance(config, RunConfig) for config in configs)
    assert [(config.durability, config.fix, config.fault) for config in configs[:3]] == [
        ("sync", "none", "none")
    ] * 3
    assert [config.seed for config in configs[:6]] == [0, 1, 2, 0, 1, 2]
    assert len(sample()["baseline"].configs("p1")) == 540


def test_a_run_id_is_derived_from_its_cell_and_seed_under_the_prefix() -> None:
    smoke = sample()["smoke"]
    first = [config.run_id for config in smoke.configs("p1")]
    again = [config.run_id for config in smoke.configs("p1")]
    rerun = [config.run_id for config in smoke.configs("p2")]
    assert first == again
    assert first[0] == "p1-w1-sync-none-none-s000"
    assert first[5] == "p1-w1-sync-none-T4-s002"
    assert len(set(first)) == len(first)
    # A re-run gets the same ids under a new prefix.
    assert [run_id.removeprefix("p1") for run_id in first] == [
        run_id.removeprefix("p2") for run_id in rerun
    ]
    assert not set(first) & set(rerun)


def test_one_cell_of_a_matrix_keeps_the_ids_it_has_in_the_matrix() -> None:
    smoke = sample()["smoke"]
    whole = {config.run_id for config in smoke.configs("p1")}
    cell = smoke.configs("p1", cell=Cell.parse("sync/none/T4"))
    assert [config.run_id for config in cell] == [
        "p1-w1-sync-none-T4-s000",
        "p1-w1-sync-none-T4-s001",
        "p1-w1-sync-none-T4-s002",
    ]
    assert {config.run_id for config in cell} <= whole


def test_a_cell_the_matrix_lacks_is_refused() -> None:
    with pytest.raises(ValueError, match="exit/both/T2"):
        sample()["smoke"].configs("p1", cell=Cell.parse("exit/both/T2"))


@pytest.mark.parametrize("prefix", ["", "-p", "a/b", "a b", "p" * 33, "é"])
def test_a_prefix_that_is_no_plain_name_is_refused(prefix: str) -> None:
    with pytest.raises(ValueError, match="prefix"):
        sample()["smoke"].configs(prefix)


def test_the_longest_run_id_is_a_valid_run_id() -> None:
    longest = Matrix(
        name="m", runs=1000, shards=1, cells=(Cell.parse("async/client/none"),)
    ).configs("p" * 32)[-1]
    assert longest.run_id == "p" * 32 + "-w1-async-client-none-s999"
    assert contract.check_run_id(longest.run_id) == longest.run_id


# --- AC3: the shards --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["baseline", "smoke"])
@pytest.mark.parametrize("count", range(1, 9))
def test_the_shards_are_pairwise_disjoint_and_their_union_is_the_matrix(
    name: str, count: int
) -> None:
    configs = sample()[name].configs("p1")
    whole = [config.run_id for config in configs]
    shards = [
        [config.run_id for config in Shard(index, count).take(configs)]
        for index in range(1, count + 1)
    ]
    for index, ids in enumerate(shards):
        assert ids, f"shard {index + 1}/{count} is empty"
        assert len(set(ids)) == len(ids)
        for other in shards[index + 1 :]:
            assert not set(ids) & set(other)
    assert sorted(run_id for ids in shards for run_id in ids) == sorted(whole)
    assert sum(len(ids) for ids in shards) == len(whole)
    assert max(map(len, shards)) - min(map(len, shards)) <= 1


@pytest.mark.parametrize("count", range(1, 9))
def test_the_shards_of_one_cell_are_disjoint_and_cover_it(count: int) -> None:
    configs = sample()["baseline"].configs("p1", cell=Cell.parse("sync/none/T4"))
    taken = [
        config.run_id
        for index in range(1, count + 1)
        for config in Shard(index, count).take(configs)
    ]
    assert sorted(taken) == sorted(config.run_id for config in configs)


def test_a_shard_is_written_i_of_n() -> None:
    shard = Shard.parse("3/8")
    assert (shard.index, shard.count) == (3, 8)
    assert shard.label == "3of8"
    assert Shard.parse("1/1") == Shard(1, 1)


@pytest.mark.parametrize("text", ["0/3", "4/3", "1/0", "a/b", "3", "1/2/3", "-1/3", "1/ 3", ""])
def test_a_shard_that_is_not_i_of_n_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="shard"):
        Shard.parse(text)


def test_more_shards_than_runs_are_refused_so_no_shard_is_empty() -> None:
    configs = sample()["smoke"].configs("p1", cell=Cell.parse("sync/none/T4"))
    assert len(Shard(3, 3).take(configs)) == 1
    with pytest.raises(ValueError, match=r"4 shards.*3 runs"):
        Shard(1, 4).take(configs)


# --- The file's form --------------------------------------------------------------------------


def bad(text: str) -> pytest.ExceptionInfo[ValueError]:
    with pytest.raises(ValueError) as caught:
        matrix.parse(text, "matrix.yaml")
    assert "matrix.yaml" in str(caught.value)
    return caught


def one(body: str) -> str:
    return "matrices:\n  m:\n" + body


VALID = "    runs: 2\n    shards: 1\n    cells:\n      - sync/none/T4\n"
# The expectation of the cell `sync/none/<fault>`, with the given body.
EXPECT = "    expect:\n      sync/none/{}:\n        {}\n"
CHARGE = "duplicates:\n          payments.charge: 1"


def test_a_minimal_matrix_is_read() -> None:
    only = matrix.parse(one(VALID), "matrix.yaml")["m"]
    assert (only.runs, only.shards, [cell.label for cell in only.cells]) == (
        2,
        1,
        ["sync/none/T4"],
    )


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "matrices"),
        ("matrices:\n", "matrices"),
        ("other:\n  m:\n" + VALID, "other"),
        ("matrices:\n  M x:\n" + VALID, "line 2"),
        (one("    shards: 1\n    cells:\n      - sync/none/T4\n"), "runs"),
        (one("    runs: 2\n    cells:\n      - sync/none/T4\n"), "shards"),
        (one("    runs: 2\n    shards: 1\n"), "cells"),
        (one("    runs: 0\n    shards: 1\n    cells:\n      - sync/none/T4\n"), "runs"),
        (one("    runs: two\n    shards: 1\n    cells:\n      - sync/none/T4\n"), "runs"),
        (one("    runs: 2\n    shards: 0\n    cells:\n      - sync/none/T4\n"), "shards"),
        (one("    runs: 2\n    shards: 3\n    cells:\n      - sync/none/T4\n"), "shards"),
        (one("    runs: 2\n    shards: 1\n    cells: sync/none/T4\n"), "cells"),
        (one(VALID + "      - sync/none/T4\n"), "twice"),
        (one(VALID + "      - sync/none/T9\n"), "T9"),
        (one(VALID + "    seeds: 3\n"), "seeds"),
        (one(VALID + "    expect_duplicates:\n      sync/none/T4: 1\n"), "expect_duplicates"),
        (one(VALID + EXPECT.format("none", "duplicates:\n          email.send: 0")), "none"),
        (one(VALID + "    expect:\n      sync/none/T4: 1\n"), "expect"),
        (one(VALID + "    expect:\n      - sync/none/T4\n"), "expect"),
        (one(VALID + EXPECT.format("T4", "restarts: 1")), "duplicates"),
        (one(VALID + EXPECT.format("T4", "duplicates: 1")), "duplicates"),
        (one(VALID + EXPECT.format("T4", "duplicates:\n          payments.refund: 1")), "refund"),
        (one(VALID + EXPECT.format("T4", "duplicates:\n          email.send: one")), "email.send"),
        (one(VALID + EXPECT.format("T4", "duplicates:\n          email.send: true")), "email"),
        (one(VALID + EXPECT.format("T4", CHARGE + "\n        restarts: true")), "restarts"),
        (one(VALID + EXPECT.format("T4", CHARGE + "\n        belief_mismatch: 1")), "belief"),
        (one(VALID + EXPECT.format("T4", CHARGE + "\n        missing: 0")), "missing"),
    ],
)
def test_a_matrix_that_is_not_one_is_refused_naming_the_file_and_the_fault(
    text: str, reason: str
) -> None:
    assert reason in str(bad(text).value)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("matrices:\n\tm:\n", "line 2"),
        ("matrices:\n   m:\n", "line 2"),
        ("matrices:\n  m:\n    runs: 2\n      shards: 1\n", "line 4"),
        ("matrices:\n  m:\n    runs: 2\n    runs: 3\n", "line 4"),
        ("matrices:\n  m:\n    runs: 2\n  - x\n", "line 4"),
        ("matrices:\n  m:\n    cells:\n      - a\n      b: 1\n", "line 5"),
        ("matrices:\n  m:\n    runs: [2]\n", "line 3"),
        ("matrices:\n  m:\n    runs: '2'\n", "line 3"),
        ("matrices:\n  m:\n    runs: 02\n", "line 3"),
        ("matrices:\n  m:\n    cells:\n      - true\n", "line 4"),
        ("matrices:\n  m:\n    cells:\n      - null\n", "line 4"),
        ("matrices:\n  m:\n    cells:\n      - a: b\n", "line 4"),
        ("matrices: &anchor\n", "line 1"),
        ("--- \nmatrices:\n", "line 1"),
        ("matrices:\n  m:\n    cells:\n", "line 3"),
    ],
)
def test_yaml_outside_the_subset_is_refused_naming_the_line(text: str, reason: str) -> None:
    with pytest.raises(ValueError) as caught:
        matrix.read_yaml_subset(text, "matrix.yaml")
    assert "matrix.yaml" in str(caught.value)
    assert reason in str(caught.value)


def test_comments_and_blank_lines_are_no_content() -> None:
    text = "# a\n\nmatrices:   # b\n\n  m:\n    runs: 2 # c\n    # d\n    shards: 1\n"
    assert matrix.read_yaml_subset(text, "f") == {"matrices": {"m": {"runs": 2, "shards": 1}}}
    assert matrix.read_yaml_subset(text, "f") == yaml.safe_load(text)


def test_load_reads_the_file_and_names_it_in_an_error(tmp_path: Path) -> None:
    path = tmp_path / "matrix.yaml"
    path.write_text(SAMPLE, encoding="utf-8")
    assert sorted(matrix.load(path)) == ["baseline", "smoke"]
    path.write_text("matrices:\n  m:\n    runs: x y\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"matrix\.yaml"):
        matrix.load(path)
    with pytest.raises(OSError, match=r"missing\.yaml"):
        matrix.load(tmp_path / "missing.yaml")


def test_get_names_the_matrices_the_file_holds() -> None:
    assert matrix.get(sample(), "smoke").name == "smoke"
    with pytest.raises(ValueError, match=r"no matrix 'full'.*baseline, smoke"):
        matrix.get(sample(), "full")
