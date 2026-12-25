"""The benchmark of the fix's per-call overhead on the running stack (ticket 4c.1, #16, AC6).

The entrypoint's `bench` role is run here as a launcher runs it, `docker/entrypoint.sh bench`,
with small counts: `REPETITIONS` repetitions of `CALLS` calls for each fix value. It runs on
the stack of the launcher this tier is under: beside the processes `docker/allinone.sh`
started for `allinone it` (CI's `image arm64` job), or in the Compose stack's runner for
`make it`. A second all-in-one stack cannot be started inside the first one, so what
`allinone bench` adds to this, that the launcher starts the whole stack for the role and hands
it its arguments, is pinned where it can be, in `docker/tests/test_allinone.py`.

The module then reads what the role left: `bench.csv`, the raw times, `method.json` and
`versions.json`, and, in Postgres, the ledger of every repetition, which holds as many charges
as calls were timed, for each fix value, each under a key of its own. The ledger's serial also
shows that the blocks were made in the order `method.json` names, the fix values rotated by
repetition, and that order is printed with each block's first and last id. It prints the role's
output and `bench.csv`, so a CI log shows the times that were measured. No time is asserted
beyond being positive: the counts here are far too small for a result.

It skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` is set. The commit and
the image id of `versions.json` are the launcher's when it set them, else placeholders of this
test, as in `tests/integration/test_harness.py`.
"""

from __future__ import annotations

import csv
import importlib.util
import itertools
import json
import os
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

HAVE_DEPS = all(importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg"))

if HAVE_DEPS:
    from eoa.effects.intents import INTENT_TABLE
    from eoa.effects.key import logical_step_key
    from eoa.harness import bench
    from eoa.harness.run import IMAGE_VERSIONS
    from eoa.harness.stack import read_ledger
    from eoa.runtime import worker
    from eoa.services.contract import FIXES

DSN_ENV = "EOA_PG_DSN"
ENTRYPOINT = Path(__file__).resolve().parents[2] / "docker" / "entrypoint.sh"
CALLS = 5
REPETITIONS = 2
# The role's own bound here: 40 calls take seconds, and a role that hangs fails the test.
ROLE_TIMEOUT_S = 150
# The placeholders of this test where the launcher set neither (`allinone it` in CI).
# The fix values of each of the REPETITIONS repetitions, in the order their blocks are run.
ORDER = [["none", "client", "server", "both"], ["client", "server", "both", "none"]]
NO_COMMIT = "0" * 40
NO_IMAGE = "sha256:" + "0" * 64


@dataclass
class Made:
    """One execution of the role: where, with what, and what it returned and printed."""

    root: Path
    prefix: str
    env: dict[str, str]
    status: int
    out: str
    err: str

    @property
    def directory(self) -> Path:
        return self.root / bench.BENCH_ROOT / self.prefix

    def run_id(self, fix: str, repetition: int) -> str:
        return bench.bench_config(self.prefix, fix, repetition).run_id

    def rows(self, name: str) -> list[dict[str, str]]:
        with (self.directory / name).open(encoding="utf-8", newline="") as source:
            return list(csv.DictReader(source))


def role(env: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    """`docker/entrypoint.sh bench <arguments>`, as a launcher runs the role."""
    return subprocess.run(
        [str(ENTRYPOINT), "bench", *arguments],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=ROLE_TIMEOUT_S,
    )


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_DEPS:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    return url


@pytest.fixture(scope="module")
def made(dsn: str, tmp_path_factory: pytest.TempPathFactory) -> Made:
    env = {
        **os.environ,
        "EOA_GIT_SHA": os.environ.get("EOA_GIT_SHA") or NO_COMMIT,
        "EOA_IMAGE_ID": os.environ.get("EOA_IMAGE_ID") or NO_IMAGE,
    }
    # The role is told where to write and under which name: the launcher's own root and
    # prefix, when it set them, are for its matrix.
    root = tmp_path_factory.mktemp("bench")
    prefix = f"it{uuid.uuid4().hex[:8]}"
    done = role(
        env,
        "--calls",
        str(CALLS),
        "--repetitions",
        str(REPETITIONS),
        "--prefix",
        prefix,
        "--root",
        str(root),
    )
    return Made(root, prefix, env, done.returncode, done.stdout, done.stderr)


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_role_ends_with_0_and_prints_a_line_per_fix_value(
    made: Made, capsys: pytest.CaptureFixture[str]
) -> None:
    with capsys.disabled():
        print(f"\nbench role ({os.environ.get('EOA_LAUNCHER')}):\n{made.out}{made.err}")
        if (made.directory / "bench.csv").is_file():
            print((made.directory / "bench.csv").read_text(encoding="utf-8"))
    assert made.status == 0, made.err
    lines = made.out.splitlines()
    assert [line.split()[1] for line in lines[: len(FIXES)]] == list(FIXES)
    for line in lines[: len(FIXES)]:
        assert f": {CALLS * REPETITIONS} calls, p50 " in line
        assert line.endswith(f"({bench.METHOD})")
    # The order the blocks were run in, after the rows: the fix values rotated by repetition.
    assert lines[len(FIXES)] == "bench order: " + "; ".join(
        f"r{repetition} {' '.join(fixes)}" for repetition, fixes in enumerate(ORDER)
    )
    assert lines[-1].startswith(f"bench: {len(FIXES) * CALLS * REPETITIONS} calls made in ")
    assert lines[-1].endswith(f"each with its charge in the ledger: {made.directory}/bench.csv")


def test_the_role_writes_the_csv_the_raw_times_the_method_and_versions_json(made: Made) -> None:
    assert sorted(path.name for path in made.directory.iterdir()) == sorted(bench.FILES)
    assert [path.name for path in (made.root / bench.BENCH_ROOT).iterdir()] == [made.prefix]


def test_the_csv_has_a_row_per_fix_value_and_architecture(made: Made) -> None:
    arch = read(made.directory / "versions.json")["arch"]
    rows = made.rows("bench.csv")
    assert [tuple(row) for row in rows] == [bench.CSV_COLUMNS] * len(FIXES)
    assert [(row["fix"], row["arch"]) for row in rows] == [(fix, arch) for fix in FIXES]
    assert arch == os.uname().machine
    for row in rows:
        assert row["count"] == str(CALLS * REPETITIONS)
        assert 0 < float(row["p50_ms"]) <= float(row["p99_ms"])


def test_the_raw_times_are_every_call_and_give_the_csvs_percentiles(made: Made) -> None:
    arch = read(made.directory / "versions.json")["arch"]
    times = made.rows("times.csv")
    assert [tuple(row) for row in times] == [bench.TIMES_COLUMNS] * len(times)
    assert [(row["fix"], row["arch"], row["repetition"], row["call"]) for row in times] == [
        (fix, arch, str(repetition), str(call))
        for fix in FIXES
        for repetition in range(REPETITIONS)
        for call in range(CALLS)
    ]
    assert all(float(row["ms"]) > 0 for row in times)
    summary = {row["fix"]: row for row in made.rows("bench.csv")}
    for fix in FIXES:
        pooled = [float(row["ms"]) for row in times if row["fix"] == fix]
        # Nearest rank: each percentile is one of the times, so the two files agree exactly.
        assert float(summary[fix]["p50_ms"]) == bench.percentile(pooled, 50)
        assert float(summary[fix]["p99_ms"]) == bench.percentile(pooled, 99)
        assert summary[fix]["p50_ms"] in {row["ms"] for row in times if row["fix"] == fix}


def test_the_method_file_names_the_percentile_and_the_counts(made: Made) -> None:
    method = read(made.directory / "method.json")
    assert method["percentile"] == bench.METHOD == "nearest-rank"
    assert method["percentile_definition"] == bench.METHOD_DEFINITION
    assert (method["calls"], method["repetitions"]) == (CALLS, REPETITIONS)
    assert (method["tool"], method["fixes"]) == ("payments.charge", list(FIXES))
    assert (method["durability"], method["fault"], method["unit"]) == ("sync", "none", "ms")
    assert method["order"] == ORDER
    assert method["order_definition"] == bench.ORDER_DEFINITION


def test_the_ledger_shows_the_blocks_were_made_in_the_order_the_method_file_names(
    made: Made, dsn: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # A charge's `effect_id` is the payments ledger's serial, so it grows in the order the
    # charges were made: the ids of a block lie wholly before those of the block after it.
    order = read(made.directory / "method.json")["order"]
    named = [(repetition, fix) for repetition, fixes in enumerate(order) for fix in fixes]
    assert named == bench.schedule(REPETITIONS)
    spans: dict[tuple[int, str], tuple[int, int]] = {}
    for repetition, fix in named:
        ids = [effect.effect_id for effect in read_ledger(dsn, made.run_id(fix, repetition))]
        assert len(ids) == CALLS, (repetition, fix)
        spans[repetition, fix] = (min(ids), max(ids))
    with capsys.disabled():
        print(f"\nbench order, as method.json names it: {order}")
        print(f"bench blocks, by their first and last effect_id: {spans}")
    assert sorted(named, key=lambda block: spans[block][0]) == named
    for before, after in itertools.pairwise(named):
        assert spans[before][1] < spans[after][0], (before, after)


def test_versions_json_holds_the_fields_a_runs_has(made: Made) -> None:
    image = read(IMAGE_VERSIONS)
    found = read(made.directory / "versions.json")
    assert {key: found[key] for key in image} == image
    assert found["python_packages"]["langgraph"]
    assert found["launcher"] == os.environ["EOA_LAUNCHER"]
    assert found["git_sha"] == made.env["EOA_GIT_SHA"]
    assert found["image_id"] == made.env["EOA_IMAGE_ID"]
    assert found["host"] and found["arch"] and found["kernel"]


def test_the_ledger_holds_as_many_charges_as_calls_for_each_fix_value(made: Made, dsn: str) -> None:
    for fix in FIXES:
        for repetition in range(REPETITIONS):
            run_id = made.run_id(fix, repetition)
            effects = read_ledger(dsn, run_id)
            assert [effect.tool for effect in effects] == ["payments.charge"] * CALLS, run_id
            assert {effect.run_id for effect in effects} == {run_id}
            assert len({effect.effect_id for effect in effects}) == CALLS


def test_each_charge_of_a_fix_value_that_sends_a_key_has_its_own(made: Made, dsn: str) -> None:
    for fix in FIXES:
        keys: list[str | None] = []
        for repetition in range(REPETITIONS):
            run_id = made.run_id(fix, repetition)
            found = [effect.idempotency_key for effect in read_ledger(dsn, run_id)]
            if fix != "none":
                # The key of the n-th call is the logical step key of the n-th execution of
                # the node `charge` on the repetition's thread, call index 0 (ADR 0007).
                assert sorted(key or "" for key in found) == sorted(
                    logical_step_key(run_id, step, "charge", ("__pregel_pull", "charge"), 0)
                    for step in range(1, CALLS + 1)
                ), run_id
            keys.extend(found)
        if fix == "none":
            assert keys == [None] * (CALLS * REPETITIONS)
        else:
            assert len(set(keys)) == CALLS * REPETITIONS, fix


def test_the_calls_went_through_the_intent_log_where_the_fix_value_has_one(
    made: Made, dsn: str
) -> None:
    # The path the worker uses: under a fix value whose decorator logs intents, every timed
    # call left its committed intent, under the key of its ledger row; under the others, none.
    import psycopg
    from psycopg import sql

    select = sql.SQL("SELECT idempotency_key, state FROM {} WHERE run_id = %s").format(
        sql.Identifier(INTENT_TABLE)
    )
    logged_fixes = []
    with psycopg.connect(dsn) as conn:
        for fix in FIXES:
            logged = fix != "none" and worker.switches_of(fix).intent_log
            if logged:
                logged_fixes.append(fix)
            for repetition in range(REPETITIONS):
                run_id = made.run_id(fix, repetition)
                intents = conn.execute(select, (run_id,)).fetchall()
                if not logged:
                    assert intents == [], run_id
                    continue
                assert {state for _, state in intents} == {"committed"}, run_id
                assert sorted(key for key, _ in intents) == sorted(
                    effect.idempotency_key or "" for effect in read_ledger(dsn, run_id)
                )
    assert logged_fixes == ["client", "both"]


def test_a_prefix_is_used_once(made: Made, dsn: str) -> None:
    before = {path.name: path.read_bytes() for path in made.directory.iterdir()}
    again = role(
        made.env,
        "--calls",
        "1",
        "--repetitions",
        "1",
        "--prefix",
        made.prefix,
        "--root",
        str(made.root),
    )
    assert again.returncode == 2, again.stderr
    assert "a prefix is used once" in again.stderr
    assert {path.name: path.read_bytes() for path in made.directory.iterdir()} == before
    # Nothing was called: the ledger of the first repetition is as the first execution left it.
    assert len(read_ledger(dsn, made.run_id("none", 0))) == CALLS
