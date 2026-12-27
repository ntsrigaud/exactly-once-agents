"""scripts/reproduce.sh inside the built image: `check`, `demo`, `verify` and `cell` (ticket 6.2).

No container of this tier can start another one (ADR 0011: no runner class runs Docker), so the
script meets a stand-in `docker` here. The stand-in answers what the script asks about the
machine, and carries out for real, in this image, every command the script gives to a container:
the harness on the running stack, tar, the aggregate and `eoa.checker.frozen`. So the runs, the
ledgers `demo` prints and the numbers `verify` computes are real.

What this does not show, and the maintainer runs by hand: Docker and Compose themselves (the
stack going up and down, `load`, `build`, the pull), the bind mount of `./out` with `:z` and the
owner Docker gives its files, SELinux, and a rootless Docker. docker/tests/test_reproduce_script.py
holds the options the script passes for them.

The module skips unless `EOA_PG_DSN` names the stack's Postgres, as every module of this tier.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[2]
COMMIT = "0123456789abcdef0123456789abcdef01234567"
IMAGE_ID = "sha256:" + "a" * 64
# The script's directory in the runner; its stack ends with it, so the stand-in removes it.
RUNS = Path("/tmp/eoa-grader")

STUB = r"""
import json, os, shutil, subprocess, sys

args = sys.argv[1:]
line = " ".join(args)
state = os.environ["STUB_STATE"]

def carry_out(command, **env):
    raise SystemExit(subprocess.run(command, env=os.environ | env).returncode)

if args[0] == "info":
    print("28.1.1|8|16000000000|" + os.uname().machine + "|linux|/|[]")
elif line == "compose version --short":
    print("2.35.1")
elif line == "compose up --help":
    print("      --wait-timeout int   Maximum duration in seconds")
elif args[:2] == ["image", "inspect"]:
    print("sha256:" + "a" * 64, {"aarch64": "arm64", "x86_64": "amd64"}[os.uname().machine])
elif args[0] == "compose" and args[5] == "up":
    with open(state, "w") as file:
        json.dump({name: os.environ[name] for name in ("EOA_GIT_SHA", "EOA_IMAGE_ID")}, file)
elif args[0] == "compose" and args[5] == "down":
    shutil.rmtree("/tmp/eoa-grader", ignore_errors=True)
elif args[0] == "compose" and args[5:8] == ["exec", "-T", "runner"]:
    with open(state) as file:
        told = json.load(file)
    # One run of a cell stands for its 30, to stay within the tier's time.
    one = ["--shard", "1/30"] if "--cell" in args and "--shard" not in args else []
    carry_out(args[8:] + one, **told)
elif args[0] == "run":
    mounts = [args[n + 1] for n, each in enumerate(args) if each == "-v"]
    command = args[args.index("runner") + 1:]
    if mounts:
        host = mounts[0].removesuffix(":/out:z")
        command = [host + each[4:] if each.startswith("/out/") else each for each in command]
    carry_out(command)
elif args[0] == "create":
    print("1" * 64)
elif args[0] in ("ps", "rm") or args[1] == "ls":
    pass
else:
    sys.exit("stand-in docker: not expected: " + line)
"""


class Grader:
    """A copy of what the submitted archive holds, and a directory to call the script from."""

    def __init__(self, tmp: Path) -> None:
        self.tree = tmp / "tree"
        self.here = tmp / "here"
        self.temporary = tmp / "tmp"
        for path in (self.here, self.temporary, tmp / "bin", self.tree / "experiments"):
            path.mkdir(parents=True)
        shutil.copytree(APP / "scripts", self.tree / "scripts")
        self.results = self.tree / "experiments" / "results"
        shutil.copytree(APP / "experiments" / "results", self.results)
        (self.tree / "COMMIT").write_text(COMMIT + "\n", encoding="utf-8")
        docker = tmp / "bin" / "docker"
        docker.write_text(f"#!{sys.executable}\n{STUB}", encoding="utf-8")
        docker.chmod(0o755)
        self.env = os.environ | {
            "PATH": f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "TMPDIR": str(self.temporary),
            "STUB_STATE": str(tmp / "stack.json"),
        }

    def script(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str(self.tree / "scripts" / "reproduce.sh"), *args],
            cwd=self.here,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=120,
        )


@pytest.fixture
def grader(tmp_path: Path) -> Grader:
    if not os.environ.get("EOA_PG_DSN"):
        pytest.skip("EOA_PG_DSN is not set")
    assert not RUNS.exists(), f"{RUNS} is there before the test"
    return Grader(tmp_path)


def test_ac1_check_passes_with_the_tools_of_a_plain_debian(grader: Grader) -> None:
    done = grader.script("check")
    # The disk of the runner is not this test's subject; every other line is.
    lines = [line for line in done.stdout.splitlines() if " disk: " not in line]
    assert [line.split(":")[0] for line in lines[:5]] == [
        "ok       docker",
        "ok       compose",
        "ok       machine",
        "ok       commit",
        "ok       image",
    ], done.stdout + done.stderr


def test_ac1_demo_charges_twice_without_the_fix_and_once_with_it(grader: Grader) -> None:
    done = grader.script("demo")
    assert done.returncode == 0, done.stdout + done.stderr
    printed = [line.split() for line in done.stdout.splitlines() if line.endswith(" key")]
    assert [(row[0], " ".join(row[3:])) for row in printed] == [
        ("payments.charge", "no key"),
        ("payments.charge", "no key"),
        ("email.send", "no key"),
        ("payments.charge", "with a key"),
        ("email.send", "with a key"),
    ], done.stdout
    assert done.stdout.endswith("demo: as expected: 2 charges without the fix, 1 with it\n")
    assert "had written the charge's result in its intent log before" in " ".join(
        done.stdout.split()
    )
    assert (grader.here / "out" / ".gitignore").read_text(encoding="utf-8") == "*\n"
    # The printed rows are those of the two ledgers, and the runs' files are all there.
    runs = sorted(path.parent for path in (grader.here / "out").rglob("verdict.json"))
    assert len(runs) == 2, runs
    ids = {
        line.split(",")[0]
        for run in runs
        for line in (run / "ledger.csv").read_text(encoding="utf-8").splitlines()[1:]
    }
    assert {row[2].rstrip(",") for row in printed} == ids
    for run in runs:
        text = (run / "versions.json").read_text(encoding="utf-8")
        assert COMMIT in text and IMAGE_ID in text
        assert "SIGKILL" in (run / "events.jsonl").read_text(encoding="utf-8")
    assert not RUNS.exists()


def test_ac3_verify_computes_the_published_tables_again(grader: Grader) -> None:
    done = grader.script("verify")
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert lines[1:3] == [
        f"{name}: 2160 runs give 72 cells: 0 differ from the published table"
        for name in ("arm64", "amd64")
    ]
    assert lines[-1] == "verify: the published numbers follow from the published runs"


def test_ac3_verify_names_a_cell_that_was_changed(grader: Grader) -> None:
    table = grader.results / "matrix-cells-amd64.csv"
    text = table.read_text(encoding="utf-8")
    changed = text.replace("w1,sync,none,T4,30,0,30,", "w1,sync,none,T4,30,0,29,")
    assert changed != text
    table.write_text(changed, encoding="utf-8")
    done = grader.script("verify")
    assert done.returncode == 1, done.stdout + done.stderr
    named = [line for line in done.stdout.splitlines() if line.startswith("  amd64 ")]
    assert len(named) == 1, done.stdout
    assert "w1/sync/none/T4: duplicate_runs is 29 in the table, 30 from its runs" in named[0]


def test_ac3_verify_without_a_table_says_first_what_it_could_check(grader: Grader) -> None:
    (grader.results / "matrix-cells-amd64.csv").unlink()
    done = grader.script("verify")
    assert done.returncode == 2, done.stdout + done.stderr
    assert done.stdout.startswith("digests: 15 of 16 files are the ones SHA256SUMS lists\n")
    assert "the published results could not be computed again" in done.stderr


def test_ac1_a_new_run_of_a_cell_is_compared_with_the_published_one(grader: Grader) -> None:
    done = grader.script("cell", "sync/none/T4")
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines()[-4:-2] == [
        "w1/sync/none/T4: same: a duplicate in 1 of 1 runs here, in 30 of 30 published",
        "agree: 1 of 1 cells are as published",
    ]
    assert done.stdout.endswith("cell sync/none/T4: as published\n")


def test_ac1_a_cell_the_experiment_does_not_have_is_refused(grader: Grader) -> None:
    done = grader.script("cell", "sync/none/T9")
    assert done.returncode == 2, done.stdout
    assert "sync/none/T9 is no cell of the experiment" in done.stderr
