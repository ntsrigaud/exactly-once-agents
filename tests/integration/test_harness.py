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
tests read the image's own file, `/app/experiments/matrix.yaml`: beside it the image holds only
the frozen results of `experiments/`, and the command line runs one cell of its `smoke` matrix
without being given a file, which is the plain form of the entrypoint's `matrix` role (AC4).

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
import re
import time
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
    from eoa.harness.matrix import Cell, Expectation, Matrix, Shard
    from eoa.harness.matrix import read as read_matrix
    from eoa.harness.run import IMAGE_VERSIONS, STATE_KEYS, run_one, versions
    from eoa.harness.shard import aggregate_path, run_shard
    from eoa.harness.stack import Bounds, LiveStack, read_ledger, read_state
    from eoa.services import contract
    from eoa.services.contract import RunConfig, Verdict

DSN_ENV = "EOA_PG_DSN"
RUNS = 2
CLEAN = "sync/none/none"
T4 = "sync/none/T4"
# Per cell: the duplicate charges, the restarts and the belief mismatch of every run, as the
# committed smoke matrix expects them. What ADR 0002 and the Sprint 2 matrix establish, and at
# T3 the duplicate plan Section 4.3 predicts: the payments service commits and loses its reply
# (step 2 of the run protocol sets that variant), W1 sends the call again in the same worker.
# T3 is the one cell here in which step 2 has an effect: a harness that stopped setting
# variants would show no duplicate there.
ASSERTED = {
    CLEAN: (0, 0, False),
    T4: (1, 1, True),
    "exit/none/T5": (1, 1, True),
    "async/none/T5": (0, 1, False),
    "async/none/T3": (1, 0, True),
}
# The cells with a fix of the committed smoke matrix (ticket 4c.2, #17 AC2), which this module's
# shard does not run: eoa CI's smoke step does, on every run of the workflow, and
# `test_duplicate_repro.py` runs the same crash at T4 under `async` with each fix value here.
# ADR 0007, Section 5: one charge and one email, with the restart of the cell without a fix.
WITH_A_FIX = {
    "async/client/T4": (0, 1, False),
    "async/server/T4": (0, 1, False),
    "async/both/T4": (0, 1, False),
}
# The placeholders of this test where the launcher set neither (`allinone it` in CI).
NO_COMMIT = "0" * 40
NO_IMAGE = "sha256:" + "0" * 64


def expectation(charges: int, restarts: int, mismatch: bool) -> Expectation:
    return Expectation(
        duplicates={"payments.charge": charges, "email.send": 0},
        restarts=restarts,
        belief_mismatch=mismatch,
    )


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
    return {
        **os.environ,
        "EOA_GIT_SHA": os.environ.get("EOA_GIT_SHA") or NO_COMMIT,
        "EOA_IMAGE_ID": os.environ.get("EOA_IMAGE_ID") or NO_IMAGE,
    }


@pytest.fixture(scope="module")
def made(env: dict[str, str], tmp_path_factory: pytest.TempPathFactory) -> Made:
    matrix = Matrix(
        name="it",
        runs=RUNS,
        shards=1,
        cells=tuple(Cell.parse(label) for label in ASSERTED),
        expect={Cell.parse(label): expectation(*shown) for label, shown in ASSERTED.items()},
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
    assert len(made.configs) == RUNS * len(ASSERTED)
    assert "FAILED" not in made.output
    assert re.fullmatch(
        rf"matrix it shard 1/1: {len(made.configs)} runs made in \d+\.\d s, 0 ended run_failed,"
        r" 0 off their cell's expectation: every expectation met",
        made.output.splitlines()[-1],
    )


def test_the_committed_smoke_matrix_expects_what_this_shard_showed(dsn: str) -> None:
    # The matrix of this module is built in the test; its expectations are the image's own,
    # for the cells without a fix. The image's matrix also holds a cell for each fix value.
    smoke = read_matrix(cli.matrix_file({})).matrices["smoke"]
    assert {cell.label: expected for cell, expected in smoke.expect.items()} == {
        label: expectation(*shown) for label, shown in (ASSERTED | WITH_A_FIX).items()
    }
    assert [cell.label for cell in smoke.cells if cell.fix == "none"] == list(ASSERTED)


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
        assert found["image_id"] == made.env["EOA_IMAGE_ID"]
        assert found["host"] and found["arch"] and found["kernel"]


def test_under_compose_the_launcher_gave_the_commit_and_the_image_id() -> None:
    # `make it` starts the stack as `make matrix` does: the runner holds the commit of the
    # checkout and the id of the image it runs, never this module's placeholders. The
    # all-in-one launcher sets neither; its caller does (docker/allinone.sh).
    # Only the form is checked here: a container cannot ask the engine which image it runs.
    # That the id is the one of the image this stack runs is checked where it can be, by the
    # Makefile, which compares the image of every container of the stack with the id it gave
    # the runner before this module starts, and runs nothing on a stack that differs
    # (IT_SAME_IMAGE; docker/tests/test_makefile.py runs that against a stack of another image).
    if os.environ.get("EOA_LAUNCHER") != "compose":
        pytest.skip("the launcher is not compose: the caller of allinone sets them")
    assert re.fullmatch(r"[0-9a-f]{40}", os.environ.get("EOA_GIT_SHA", ""))
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", os.environ.get("EOA_IMAGE_ID", ""))
    assert os.environ["EOA_IMAGE_ID"] != NO_IMAGE


def test_ac6_t3_duplicates_the_charge_in_the_same_worker(made: Made) -> None:
    # Plan Section 4.3: the lost reply is retried and the call re-executed. No worker crashes.
    for config in made.of("async/none/T3"):
        directory = made.directory(config)
        verdict = judge(directory)
        assert (verdict.duplicates, verdict.missing, verdict.restarts) == (1, 0, 0)
        assert verdict.recovery_ms is None
        tools = [
            line.split(",")[1]
            for line in (directory / "ledger.csv").read_text(encoding="utf-8").splitlines()[1:]
        ]
        assert sorted(tools) == ["email.send", "payments.charge", "payments.charge"]
    assert len(made.of("async/none/T3")) == RUNS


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
    assert set(rows) == set(ASSERTED)
    for label, (duplicates, _, mismatch) in ASSERTED.items():
        row = rows[label]
        assert row["belief_mismatch_runs"] == str(RUNS if mismatch else 0)
        assert (row["runs"], row["failed_runs"], row["missing_runs"]) == (str(RUNS), "0", "0")
        assert row["duplicate_runs"] == str(RUNS if duplicates else 0)
        assert row["duplicates"] == str(RUNS * duplicates)
    assert path.read_text(encoding="utf-8") in made.output


def test_ac4_the_image_carries_no_run_directory_of_experiments(dsn: str) -> None:
    # docker/Dockerfile.dockerignore lets in experiments/matrix.yaml and, since ticket 6.2
    # (#216), the frozen results: no run directory of a host's experiments/runs/ is ever in an
    # image, whichever tool built it.
    default = cli.matrix_file({})
    assert default == Path(__file__).resolve().parents[2] / "experiments" / "matrix.yaml"
    assert sorted(path.name for path in default.parent.iterdir()) == ["matrix.yaml", "results"]
    assert sorted(read_matrix(default).matrices) == ["baseline", "full", "smoke"]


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


# --- AC1: every wait bounded. A read of the ledgers that waits on a lock ------------------------


def lock_payments_ledger(holder: Any) -> None:
    """Take the lock no reader gets past, in the open transaction of `holder`."""
    from psycopg import sql

    table = sql.Identifier(contract.LEDGER_TABLES["payments"])
    holder.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(table))


def test_a_ledger_read_that_waits_on_a_lock_fails_within_its_bound(dsn: str) -> None:
    # Without a statement timeout this read waits for as long as the lock is held: the ledgers
    # were read over a connection that had a connect timeout only.
    import psycopg

    run_id = f"locked-{uuid.uuid4().hex[:8]}"
    with psycopg.connect(dsn) as holder:
        lock_payments_ledger(holder)
        started = time.monotonic()
        with pytest.raises(StackError, match=f"the ledgers of {run_id}") as caught:
            read_ledger(dsn, run_id, statement_timeout_s=1)
        waited = time.monotonic() - started
        holder.rollback()
    assert "statement timeout" in str(caught.value)
    assert 0.9 <= waited < 10, waited
    # The lock gone, the same read answers.
    assert read_ledger(dsn, run_id, statement_timeout_s=1) == []


def lock_checkpoints(holder: Any) -> None:
    """The same lock on the checkpointer's table, which the final state is read from."""
    holder.execute("LOCK TABLE checkpoints IN ACCESS EXCLUSIVE MODE")


def test_a_state_read_that_waits_on_a_lock_fails_within_its_bound(made: Made, dsn: str) -> None:
    # The final state has the bound the ledgers have: the server ends the statement that
    # waits on the lock. `made` ran first, so the checkpointer's tables exist.
    import psycopg

    run_id = f"locked-{uuid.uuid4().hex[:8]}"
    with psycopg.connect(dsn) as holder:
        lock_checkpoints(holder)
        started = time.monotonic()
        with pytest.raises(StackError, match=f"the final state of {run_id}") as caught:
            read_state(dsn, run_id, statement_timeout_s=1)
        waited = time.monotonic() - started
        holder.rollback()
    assert "statement timeout" in str(caught.value)
    # At least the timeout, so the read did wait on the lock; far under the default of 30 s,
    # so the bound it was given is the one the connection had.
    assert 0.9 <= waited < 10, waited
    # The lock gone, the same read answers.
    assert read_state(dsn, run_id, statement_timeout_s=1) == {}
    assert read_state(dsn, made.configs[0].run_id, statement_timeout_s=1)["done"] is True


@pytest.mark.parametrize(
    ("lock", "unread"),
    [(lock_payments_ledger, "the ledgers of"), (lock_checkpoints, "the final state of")],
    ids=["ledgers", "final-state"],
)
def test_a_locked_read_stops_the_shard_as_any_run_that_cannot_be_made(
    lock: Any,
    unread: str,
    env: dict[str, str],
    dsn: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The run itself goes through; the lock is taken once its events are read, before step 4
    # reads the ledgers and then the final state. The harness records it as it records every
    # run it cannot make: the shard stops with status 2, the reason names the run and the
    # step, the run directory has no verdict and the shard no aggregate.
    # The stack is the one `LiveStack.from_env` makes, with a statement timeout of 1 s in its
    # bounds, far under the default of 30 s: the wait asserted below is under 10 s only if
    # that configured bound reached the connection of the reader that met the lock.
    import psycopg

    plain = {key: value for key, value in env.items() if key != "EOA_MATRIX_FILE"}
    prefix = f"it{uuid.uuid4().hex[:8]}"
    run_id = f"{prefix}-w1-sync-none-none-s000"
    with psycopg.connect(dsn) as holder:

        def connect(env: Any) -> Any:
            stack = LiveStack.from_env(env, Bounds(statement_s=1))
            events = stack.events

            def events_then_lock(run_id: str) -> str:
                text = events(run_id)
                lock(holder)
                return text

            stack.events = events_then_lock  # type: ignore[method-assign]  # the test wraps events
            return stack

        argv = ["matrix", "smoke", "--cell", CLEAN, "--prefix", prefix, "--root", str(tmp_path)]
        started = time.monotonic()
        status = cli.main(argv, env=plain, connect=connect)
        waited = time.monotonic() - started
        holder.rollback()
    err = capsys.readouterr().err
    assert status == 2, err
    assert f"eoa.harness: run {run_id}: {unread} {run_id} could not be read" in err
    assert "statement timeout" in err
    assert Bounds().statement_s == 30
    assert waited < 10, waited
    directory = contract.run_dir(tmp_path, run_id)
    assert sorted(path.name for path in directory.iterdir()) == ["config.json", "versions.json"]
    assert sorted(path.name for path in (tmp_path / contract.RUNS_ROOT).iterdir()) == [run_id]
    # The run was made on the stack: once the lock is gone its rows can be read.
    assert [effect.tool for effect in read_ledger(dsn, run_id)] == list(contract.TOOLS.values())


def test_a_postgres_that_does_not_answer_is_a_stack_error_within_its_bound(dsn: str) -> None:
    # Nothing listens on port 1 of this host: the connection is refused, not waited for.
    nowhere = "postgresql://postgres@127.0.0.1:1/postgres"
    with pytest.raises(StackError, match="final state"):
        read_state(nowhere, "r-1")
    with pytest.raises(StackError, match="ledgers"):
        read_ledger(nowhere, "r-1")
