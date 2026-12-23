"""The harness on the running stack, under either launcher (ticket 3.2, AC1, AC4 and AC6).

`eoa.harness` is the code of the run protocol (ADR 0005, Section 4). This module runs one shard
of a small matrix with it on the real stack: the tool services, the agent host and Postgres of
the launcher this run is under. `make it` runs it in the Compose stack's runner; `allinone it`
runs it beside the processes `docker/allinone.sh` starts. It then reads what the shard left:

- every run directory holds the six files of ADR 0005, Section 5, each from its writer (AC1);
- the shard's aggregate, written by the checker, lies beside the run directories (AC4);
- the verdicts agree with the Sprint 2 matrix (`tests/integration/test_w1_faults.py`): no
  duplicate without a fault, one duplicate charge in every run that crashes at T4 (AC6).

The matrix file itself is pinned by the unit tests; here the matrix is built in the test, with a
prefix of its own, since the stack's ledgers and agent host keep every run they ever saw. Two
tests read the image's own file, `/app/experiments/matrix.yaml`: it is the only file of
`experiments/` in the image, and the command line runs one cell of its `smoke` matrix without
being given a file, which is the plain form of the entrypoint's `matrix` role (AC4).

It skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` is set. The commit of
`versions.json` is `EOA_GIT_SHA` when the launcher set it, else a placeholder of this test: the
harness's refusal to run without one is a unit test (`tests/unit/harness/test_run.py`).
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

HAVE_DEPS = all(importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg"))

if HAVE_DEPS:
    from eoa.checker.verdict import judge
    from eoa.harness import HarnessError, StackError
    from eoa.harness import __main__ as cli
    from eoa.harness.matrix import Cell, Matrix, Shard
    from eoa.harness.matrix import read as read_matrix
    from eoa.harness.run import IMAGE_VERSIONS, STATE_KEYS, run_one, versions
    from eoa.harness.shard import aggregate_path, run_shard
    from eoa.harness.stack import LiveStack, read_ledger, read_state
    from eoa.services import contract
    from eoa.services.contract import RunConfig, Verdict

DSN_ENV = "EOA_PG_DSN"
RUNS = 2
CLEAN = "sync/none/none"
T4 = "sync/none/T4"
# Asserted: what ADR 0002 and the Sprint 2 matrix establish. Recorded: printed, not asserted.
ASSERTED = {CLEAN: 0, T4: 1, "exit/none/T5": 1, "async/none/T5": 0}
RECORDED = ("async/none/T3",)


@dataclass
class Made:
    """A shard the module ran: where, with what, and what it returned and printed."""

    root: Path
    prefix: str
    env: dict[str, str]
    status: int
    output: str
    configs: list[RunConfig]

    def directory(self, config: RunConfig) -> Path:
        return contract.run_dir(self.root, config.run_id)

    def of(self, label: str) -> list[RunConfig]:
        cell = Cell.parse(label)
        return [
            config
            for config in self.configs
            if (config.durability, config.fix, config.fault)
            == (cell.durability, cell.fix, cell.fault)
        ]


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_DEPS:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    return url


@pytest.fixture(scope="module")
def env(dsn: str) -> dict[str, str]:
    return {**os.environ, "EOA_GIT_SHA": os.environ.get("EOA_GIT_SHA") or "0" * 40}


@pytest.fixture(scope="module")
def made(env: dict[str, str], tmp_path_factory: pytest.TempPathFactory) -> Made:
    matrix = Matrix(
        name="it",
        runs=RUNS,
        shards=1,
        cells=tuple(Cell.parse(label) for label in (*ASSERTED, *RECORDED)),
        expect_duplicates={Cell.parse(label): count for label, count in ASSERTED.items()},
    )
    root = tmp_path_factory.mktemp("harness")
    prefix = f"it{uuid.uuid4().hex[:8]}"
    out = io.StringIO()
    with LiveStack.from_env(env) as stack:
        status = run_shard(matrix, Shard(1, 1), prefix, root, stack, versions(env), out=out)
    return Made(root, prefix, env, status, out.getvalue(), matrix.configs(prefix))


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_shard_ran_every_run_and_met_every_expectation(
    made: Made, capsys: pytest.CaptureFixture[str]
) -> None:
    with capsys.disabled():
        print(f"\nharness shard ({os.environ.get('EOA_LAUNCHER')}):\n{made.output}")
    assert made.status == 0, made.output
    assert "UNEXPECTED" not in made.output
    runs = made.root / contract.RUNS_ROOT
    assert sorted(path.name for path in runs.iterdir() if path.is_dir()) == sorted(
        config.run_id for config in made.configs
    )
    assert len(made.configs) == RUNS * (len(ASSERTED) + len(RECORDED))


def test_ac1_every_run_directory_holds_its_six_files(made: Made) -> None:
    for config in made.configs:
        directory = made.directory(config)
        assert sorted(path.name for path in directory.iterdir()) == sorted(contract.RUN_DIR_FILES)
        assert RunConfig.from_json(read(directory / "config.json")) == config


def test_ac1_versions_tie_the_run_to_the_image_the_launcher_and_the_commit(made: Made) -> None:
    image = read(IMAGE_VERSIONS)
    for config in made.configs:
        found = read(made.directory(config) / "versions.json")
        assert {key: found[key] for key in image} == image
        assert found["python_packages"]["langgraph"]
        assert found["launcher"] == os.environ["EOA_LAUNCHER"]
        assert found["git_sha"] == made.env["EOA_GIT_SHA"]
        assert found["host"] and found["arch"] and found["kernel"]


def test_ac1_the_events_are_the_agent_hosts(made: Made) -> None:
    with LiveStack.from_env(made.env) as stack:
        for config in made.configs:
            text = (made.directory(config) / "events.jsonl").read_text(encoding="utf-8")
            assert text == stack.events(config.run_id)
            events = [json.loads(line) for line in text.splitlines()]
            assert all(event["run_id"] == config.run_id for event in events)
            assert all(event["event"] in contract.EVENTS for event in events)
            assert events[0]["event"] == "run_start"
            assert events[-1]["event"] == "run_complete"


def test_ac1_the_ledger_file_holds_the_runs_rows_of_both_ledgers(made: Made, dsn: str) -> None:
    for config in made.configs:
        with (made.directory(config) / "ledger.csv").open(encoding="utf-8", newline="") as source:
            reader = csv.DictReader(source)
            rows = list(reader)
            assert tuple(reader.fieldnames or ()) == contract.LEDGER_COLUMNS
        in_postgres = read_ledger(dsn, config.run_id)
        assert [(int(row["effect_id"]), row["tool"]) for row in rows] == [
            (effect.effect_id, effect.tool) for effect in in_postgres
        ]
        assert {row["run_id"] for row in rows} == {config.run_id}
        assert {row["tool"] for row in rows} == set(contract.TOOLS.values())


def test_ac1_the_state_file_is_the_final_checkpoint_without_messages(made: Made, dsn: str) -> None:
    for config in made.configs:
        state = read(made.directory(config) / "state.json")
        assert set(state) == set(STATE_KEYS)
        assert state["run_id"] == config.run_id
        assert state["done"] is True
        assert isinstance(state["charge_id"], int) and isinstance(state["email_id"], int)
        checkpoint = read_state(dsn, config.run_id)
        assert "messages" in checkpoint
        assert {key: checkpoint[key] for key in STATE_KEYS} == state


def test_ac1_the_verdict_file_is_the_checkers(made: Made) -> None:
    for config in made.configs:
        directory = made.directory(config)
        assert Verdict.from_json(read(directory / "verdict.json")) == judge(directory)


def test_ac6_the_verdicts_agree_with_the_sprint_2_matrix(made: Made) -> None:
    for config in made.of(CLEAN):
        verdict = judge(made.directory(config))
        assert (verdict.duplicates, verdict.missing, verdict.belief_mismatch) == (0, 0, False)
        assert (verdict.restarts, verdict.recovery_ms) == (0, None)
    for config in made.of(T4):
        directory = made.directory(config)
        verdict = judge(directory)
        assert (verdict.duplicates, verdict.missing, verdict.restarts) == (1, 0, 1)
        # The duplicate is a charge: two rows of payments.charge, one of email.send.
        tools = [
            line.split(",")[1]
            for line in (directory / "ledger.csv").read_text(encoding="utf-8").splitlines()[1:]
        ]
        assert sorted(tools) == ["email.send", "payments.charge", "payments.charge"]
        assert verdict.belief_mismatch is True
        assert verdict.recovery_ms is not None and verdict.recovery_ms > 0
    assert len(made.of(CLEAN)) == len(made.of(T4)) == RUNS


def test_ac4_the_shards_aggregate_lies_beside_its_run_directories(made: Made) -> None:
    path = aggregate_path(made.root, made.prefix, Shard(1, 1))
    assert path.parent == made.root / contract.RUNS_ROOT
    with path.open(encoding="utf-8", newline="") as source:
        rows = {
            f"{row['durability']}/{row['fix']}/{row['fault']}": row
            for row in csv.DictReader(source)
        }
    assert set(rows) == {*ASSERTED, *RECORDED}
    for label, duplicates in ASSERTED.items():
        row = rows[label]
        assert (row["runs"], row["failed_runs"], row["missing_runs"]) == (str(RUNS), "0", "0")
        assert row["duplicate_runs"] == str(RUNS if duplicates else 0)
        assert row["duplicates"] == str(RUNS * duplicates)
    assert path.read_text(encoding="utf-8") in made.output


def test_ac4_the_image_carries_the_matrix_file_and_nothing_else_of_experiments(dsn: str) -> None:
    # docker/Dockerfile.dockerignore lets in experiments/matrix.yaml alone: no run directory of
    # a host's experiments/runs/ is ever in an image, whichever tool built it.
    default = cli.matrix_file({})
    assert default == Path(__file__).resolve().parents[2] / "experiments" / "matrix.yaml"
    assert sorted(path.name for path in default.parent.iterdir()) == ["matrix.yaml"]
    assert sorted(read_matrix(default).matrices) == ["baseline", "smoke"]


def test_ac4_the_command_line_runs_a_cell_of_the_images_matrix_without_a_file(
    env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The plain form of the entrypoint's `matrix` role, as both launchers run it: no `--file`,
    # no EOA_MATRIX_FILE, nothing on standard input. Each run names the image's file.
    plain = {key: value for key, value in env.items() if key != "EOA_MATRIX_FILE"}
    prefix = f"it{uuid.uuid4().hex[:8]}"
    argv = ["matrix", "smoke", "--cell", CLEAN, "--prefix", prefix, "--root", str(tmp_path)]
    assert cli.main(argv, env=plain) == 0, capsys.readouterr()
    image = read_matrix(cli.matrix_file({}))
    out = capsys.readouterr().out
    assert out.splitlines()[0] == f"matrix file {image.file} sha256 {image.sha256}"
    assert "every expectation met" in out.splitlines()[-1]
    runs = sorted(path for path in (tmp_path / contract.RUNS_ROOT).iterdir() if path.is_dir())
    assert [path.name for path in runs] == [f"{prefix}-w1-sync-none-none-s00{n}" for n in range(3)]
    for directory in runs:
        found = read(directory / "versions.json")
        assert (found["matrix_file"], found["matrix_sha256"]) == (image.file, image.sha256)
    assert aggregate_path(tmp_path, prefix, Shard(1, 1)).is_file()


def test_a_thread_without_a_checkpoint_has_the_empty_state(dsn: str) -> None:
    assert read_state(dsn, f"never-ran-{uuid.uuid4().hex[:8]}") == {}
    assert read_ledger(dsn, f"never-ran-{uuid.uuid4().hex[:8]}") == []


def test_a_run_id_is_run_once_on_a_stack(made: Made, tmp_path: Path) -> None:
    again = made.configs[0]
    with LiveStack.from_env(made.env) as stack, pytest.raises(HarnessError) as caught:
        run_one(again, tmp_path, stack, versions(made.env))
    assert again.run_id in str(caught.value)
    assert "409" in str(caught.value)
    assert not (contract.run_dir(tmp_path, again.run_id) / "verdict.json").exists()


def test_a_postgres_that_does_not_answer_is_a_stack_error_within_its_bound(dsn: str) -> None:
    # Nothing listens on port 1 of this host: the connection is refused, not waited for.
    nowhere = "postgresql://postgres@127.0.0.1:1/postgres"
    with pytest.raises(StackError, match="final state"):
        read_state(nowhere, "r-1")
    with pytest.raises(StackError, match="ledgers"):
        read_ledger(nowhere, "r-1")
