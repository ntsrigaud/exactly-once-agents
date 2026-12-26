"""The harness's command line, `python -m eoa.harness` (ticket 3.2, AC4 and AC5).

The entrypoint's `matrix` role runs `python -m eoa.harness matrix <name>` under either launcher;
`make cell` adds `--cell`. Exit status: 0; 1 when a run is off its cell's expectation or ended
with `run_failed`, and for nothing else; 2 when the shard could not be run, with the reason on
stderr; 70 for an error of the harness itself, with its traceback. The stack is `FakeStack`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
from harness_fakes import GIT_SHA, IMAGE_ID, IMAGE_VERSIONS, FakeStack

from eoa.harness import StackError
from eoa.harness import __main__ as cli
from eoa.harness.matrix import MATRIX_FILE, Cell, Matrix
from eoa.harness.run import VERSION_FIELDS
from eoa.services import contract
from eoa.services.contract import RunConfig

MATRICES = """\
matrices:
  smoke:
    runs: 3
    shards: 2
    cells:
      - sync/none/none
      - sync/none/T4
    expect:
      sync/none/none:
        duplicates:
          payments.charge: 0
          email.send: 0
      sync/none/T4:
        duplicates:
          payments.charge: 1
        restarts: 1
        belief_mismatch: true
  wrong:
    runs: 1
    shards: 1
    cells:
      - sync/none/T4
    expect:
      sync/none/T4:
        duplicates:
          payments.charge: 0
  plain:
    runs: 1
    shards: 1
    cells:
      - sync/none/none
"""

DIGEST = hashlib.sha256(MATRICES.encode("utf-8")).hexdigest()

Cli = Callable[..., int]


@pytest.fixture
def matrix_file(tmp_path: Path) -> Path:
    path = tmp_path / "matrix.yaml"
    path.write_text(MATRICES, encoding="utf-8")
    return path


@pytest.fixture
def harness(
    tmp_path: Path, matrix_file: Path, image_versions: Path, env: dict[str, str], stack: FakeStack
) -> Cli:
    """`main` with the test's matrix file, root, environment and stack."""
    env.update(
        EOA_MATRIX_FILE=str(matrix_file),
        EOA_HARNESS_ROOT=str(tmp_path / "root"),
        EOA_IMAGE_VERSIONS=str(image_versions),
        EOA_RUN_PREFIX="p1",
    )

    def main(*argv: str, connect: Callable[[Mapping[str, str]], FakeStack] | None = None) -> int:
        return cli.main(list(argv), env=env, connect=connect or (lambda env: stack))

    return main


def run_ids(root: Path) -> list[str]:
    return sorted(path.name for path in (root / contract.RUNS_ROOT).iterdir() if path.is_dir())


def test_matrix_runs_the_whole_matrix_by_default(
    harness: Cli, tmp_path: Path, stack: FakeStack, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness("matrix", "smoke") == 0
    assert len(stack.ran) == 6
    assert len(run_ids(tmp_path / "root")) == 6
    out = capsys.readouterr().out
    assert out.splitlines()[1] == "matrix smoke shard 1/1: 6 runs under the prefix p1"
    assert (tmp_path / "root" / contract.RUNS_ROOT / "p1-cells-1of1.csv").is_file()
    assert stack.closed


def test_matrix_names_its_matrix_file_and_digest_before_the_first_run(
    harness: Cli, matrix_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness("matrix", "smoke") == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first == f"matrix file {matrix_file} sha256 {DIGEST}"


def test_the_versions_of_every_run_hold_the_matrix_file_and_its_digest(
    harness: Cli, tmp_path: Path, matrix_file: Path
) -> None:
    # The image's file is the default; `--file` and EOA_MATRIX_FILE override it. Whichever was
    # read, each run records its path and the SHA-256 of its bytes, so a result whose matrix is
    # not its image's shows it.
    assert harness("matrix", "smoke", "--cell", "sync/none/T4") == 0
    for run_id in run_ids(tmp_path / "root"):
        path = contract.run_dir(tmp_path / "root", run_id) / "versions.json"
        versions = json.loads(path.read_text(encoding="utf-8"))
        assert versions["matrix_file"] == str(matrix_file)
        assert versions["matrix_sha256"] == DIGEST


def test_an_overriding_file_is_the_one_recorded(
    harness: Cli, tmp_path: Path, matrix_file: Path
) -> None:
    other = tmp_path / "other.yaml"
    other.write_text(MATRICES + "# another file\n", encoding="utf-8")
    assert harness("matrix", "smoke", "--cell", "sync/none/T4", "--file", str(other)) == 0
    digest = hashlib.sha256(other.read_bytes()).hexdigest()
    assert digest != DIGEST
    for run_id in run_ids(tmp_path / "root"):
        path = contract.run_dir(tmp_path / "root", run_id) / "versions.json"
        versions = json.loads(path.read_text(encoding="utf-8"))
        assert (versions["matrix_file"], versions["matrix_sha256"]) == (str(other), digest)


def test_matrix_runs_its_shard_under_its_prefix_in_its_root(
    harness: Cli, tmp_path: Path, stack: FakeStack
) -> None:
    root = tmp_path / "elsewhere"
    assert harness("matrix", "smoke", "--shard", "2/2", "--prefix", "p2", "--root", str(root)) == 0
    assert run_ids(root) == [
        "p2-w1-sync-none-T4-s000",
        "p2-w1-sync-none-T4-s002",
        "p2-w1-sync-none-none-s001",
    ]
    assert (root / contract.RUNS_ROOT / "p2-cells-2of2.csv").is_file()


def test_matrix_with_a_cell_runs_that_cell(harness: Cli, stack: FakeStack) -> None:
    assert harness("matrix", "smoke", "--cell", "sync/none/T4") == 0
    assert [config.fault for config in stack.ran] == ["T4", "T4", "T4"]


def test_the_versions_of_every_run_hold_the_commit_and_the_launcher(
    harness: Cli, tmp_path: Path
) -> None:
    assert harness("matrix", "smoke", "--cell", "sync/none/T4") == 0
    for run_id in run_ids(tmp_path / "root"):
        path = contract.run_dir(tmp_path / "root", run_id) / "versions.json"
        versions = json.loads(path.read_text(encoding="utf-8"))
        assert (versions["git_sha"], versions["launcher"]) == (GIT_SHA, "allinone")
        assert versions["python"] == "3.12.16"


def test_the_versions_of_every_run_hold_the_image_digest_and_exactly_the_named_fields(
    harness: Cli, tmp_path: Path
) -> None:
    # ADR 0005, Section 5: the image's own versions plus the fields of `VERSION_FIELDS`.
    assert harness("matrix", "smoke", "--cell", "sync/none/T4") == 0
    for run_id in run_ids(tmp_path / "root"):
        path = contract.run_dir(tmp_path / "root", run_id) / "versions.json"
        versions = json.loads(path.read_text(encoding="utf-8"))
        assert versions["image_id"] == IMAGE_ID
        assert set(versions) == set(IMAGE_VERSIONS) | set(VERSION_FIELDS)


def test_without_the_image_digest_no_run_starts(
    harness: Cli, env: dict[str, str], stack: FakeStack, capsys: pytest.CaptureFixture[str]
) -> None:
    del env["EOA_IMAGE_ID"]
    assert harness("matrix", "smoke") == 2
    assert "EOA_IMAGE_ID" in capsys.readouterr().err
    assert stack.calls == []


def test_a_run_off_its_expectation_is_status_1(
    harness: Cli, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness("matrix", "wrong") == 1
    assert "UNEXPECTED: p1-w1-sync-none-T4-s000" in capsys.readouterr().out


def test_a_failed_run_is_status_1_in_a_matrix_without_expectations(
    harness: Cli, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    failing = FakeStack(status="run_failed")
    assert harness("matrix", "plain", connect=lambda env: failing) == 1
    out = capsys.readouterr().out
    assert "FAILED: p1-w1-sync-none-none-s000 (sync/none/none) ended run_failed" in out
    assert harness("matrix", "plain", "--root", str(tmp_path / "second")) == 0


# --- Status 70: an error of the harness itself, never status 1 ----------------------------------


def test_an_internal_error_is_status_70_with_its_traceback(
    harness: Cli, capsys: pytest.CaptureFixture[str]
) -> None:
    # Python ends with status 1 on an uncaught exception, the status of a run off its
    # expectation: a defect of the harness must not read as a finding about the runtime.
    def connect(env: Mapping[str, str]) -> FakeStack:
        raise RuntimeError("a defect of the harness")

    assert harness("matrix", "smoke", connect=connect) == cli.EXIT_INTERNAL == 70
    err = capsys.readouterr().err
    assert "Traceback (most recent call last)" in err
    assert "RuntimeError: a defect of the harness" in err
    assert err.splitlines()[-1].startswith("eoa.harness: internal error")


def test_an_internal_error_midway_closes_the_stack(
    harness: Cli, stack: FakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    def events(run_id: str) -> str:
        raise ZeroDivisionError("a defect")

    monkeypatch.setattr(stack, "events", events)
    assert harness("matrix", "smoke") == 70
    assert stack.closed


INTERNAL = [ValueError("a defect of the harness"), OSError("a defect of the harness")]


@pytest.mark.parametrize("error", INTERNAL, ids=lambda error: type(error).__name__)
def test_a_value_or_os_error_that_is_not_bad_input_is_status_70_with_its_traceback(
    harness: Cli, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    # Status 2 says the command's input was wrong (#97, AC3). Past the arguments, the
    # environment and the matrix file, an error of these two types is a defect like any other:
    # the stack and the runs raise `HarnessError` for what they expect.
    def connect(env: Mapping[str, str]) -> FakeStack:
        raise error

    assert harness("matrix", "smoke", connect=connect) == 70
    err = capsys.readouterr().err
    assert "Traceback (most recent call last)" in err
    assert f"{type(error).__name__}: a defect of the harness" in err
    assert err.splitlines()[-1].startswith("eoa.harness: internal error")


@pytest.mark.parametrize("error", INTERNAL, ids=lambda error: type(error).__name__)
def test_a_value_or_os_error_midway_through_a_shard_is_status_70_and_closes_the_stack(
    harness: Cli,
    stack: FakeStack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    def state(run_id: str) -> Mapping[str, object]:
        raise error

    monkeypatch.setattr(stack, "state", state)
    assert harness("matrix", "smoke") == 70
    assert "Traceback (most recent call last)" in capsys.readouterr().err
    assert stack.closed


@pytest.mark.parametrize("command", ["matrix", "list", "show"])
@pytest.mark.parametrize(
    ("content", "reason"),
    [
        # A matrix file that is a `ValueError` to read, and one that is an `OSError`.
        (b"\xff\xfe matrices:\n", "is not UTF-8"),
        (b"matrices:\n  smoke: 5\n", "matrix 'smoke'"),
        (None, "matrix.yaml"),
    ],
)
def test_a_matrix_file_that_cannot_be_read_stays_status_2_without_a_traceback(
    harness: Cli,
    matrix_file: Path,
    stack: FakeStack,
    capsys: pytest.CaptureFixture[str],
    command: str,
    content: bytes | None,
    reason: str,
) -> None:
    if content is None:
        matrix_file.unlink()
    else:
        matrix_file.write_bytes(content)
    assert harness(command, "smoke") == 2
    err = capsys.readouterr().err
    assert err.startswith("eoa.harness: ")
    assert reason in err
    assert "Traceback" not in err
    assert stack.calls == []


# --- Status 70: a defect of the matrix reader is no bad input (#117, AC1) -----------------------

READER_DEFECTS = [
    ValueError("a defect of the reader"),
    KeyError("a defect of the reader"),
    TypeError("a defect of the reader"),
]


@pytest.mark.parametrize("command", ["matrix", "list", "show"])
@pytest.mark.parametrize("defect", READER_DEFECTS, ids=lambda defect: type(defect).__name__)
def test_a_defect_inside_the_matrix_reader_is_status_70_with_its_traceback(
    harness: Cli,
    stack: FakeStack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
    defect: Exception,
) -> None:
    # The reader refuses its input with `MatrixError` and with nothing else, so an exception of
    # another type out of it, a plain `ValueError` included, is the reader's own fault: reported
    # as bad input, it would send the operator to a matrix file that is right.
    def defective(*args: object) -> None:
        raise defect

    monkeypatch.setattr("eoa.harness.matrix._block", defective)
    assert harness(command, "smoke") == cli.EXIT_INTERNAL == 70
    err = capsys.readouterr().err
    assert "Traceback (most recent call last)" in err
    assert f"{type(defect).__name__}: " in err
    assert "a defect of the reader" in err
    assert err.splitlines()[-1].startswith("eoa.harness: internal error")
    assert stack.calls == []


@pytest.mark.parametrize("command", ["matrix", "list"])
def test_a_defect_in_deriving_the_runs_of_a_shard_is_status_70_with_its_traceback(
    harness: Cli,
    stack: FakeStack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    # The shard, the cell, the prefix and the runs are read with the reader too: the same rule.
    def configs(self: Matrix, prefix: str, cell: Cell | None = None) -> list[RunConfig]:
        raise ValueError("a defect of the reader")

    monkeypatch.setattr(Matrix, "configs", configs)
    assert harness(command, "smoke") == 70
    err = capsys.readouterr().err
    assert "Traceback (most recent call last)" in err
    assert err.splitlines()[-1].startswith("eoa.harness: internal error")
    assert stack.calls == []


@pytest.mark.parametrize("command", ["matrix", "list", "show"])
@pytest.mark.parametrize(
    ("content", "reason"),
    [
        # What Python itself refuses before the reader does: an integer of more digits than
        # `int` reads, and more levels than the reader recurses. Bad input all the same.
        ("matrices:\n  smoke:\n    runs: " + "9" * 5000 + "\n", "line 3"),
        ("".join(" " * level + "k:\n" for level in range(1200)), "nested"),
    ],
    ids=["digits", "depth"],
)
def test_a_matrix_file_python_itself_refuses_is_status_2_without_a_traceback(
    harness: Cli,
    matrix_file: Path,
    stack: FakeStack,
    capsys: pytest.CaptureFixture[str],
    command: str,
    content: str,
    reason: str,
) -> None:
    matrix_file.write_text(content, encoding="utf-8")
    assert harness(command, "smoke") == 2
    err = capsys.readouterr().err
    assert err.startswith("eoa.harness: ")
    assert reason in err
    assert "Traceback" not in err
    assert stack.calls == []


def test_a_shard_of_too_many_digits_is_status_2_without_a_traceback(
    harness: Cli, stack: FakeStack, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness("list", "smoke", "--shard", "1/" + "9" * 5000) == 2
    err = capsys.readouterr().err
    assert err.startswith("eoa.harness: ")
    assert "Traceback" not in err
    assert stack.calls == []


# --- Status 2: a root, a run directory or a file of one that cannot be written (#97) ------------


def refused_before_the_stack(
    harness: Cli, capsys: pytest.CaptureFixture[str], stack: FakeStack, root: Path, source: str
) -> str:
    """`matrix` under `root`, given by `source`, ends 2 with one line and never meets the stack.

    It returns that line.
    """
    connected: list[bool] = []

    def connect(env: Mapping[str, str]) -> FakeStack:
        connected.append(True)
        return stack

    argv = ["matrix", "smoke", *(["--root", str(root)] if source == "--root" else [])]
    assert harness(*argv, connect=connect) == cli.EXIT_REFUSED == 2
    err = capsys.readouterr().err
    assert err.startswith("eoa.harness: ")
    assert len(err.splitlines()) == 1
    assert str(root / contract.RUNS_ROOT) in err
    assert "cannot be created or written" in err
    assert "Traceback" not in err
    assert (connected, stack.calls) == ([], [])
    return err


@pytest.mark.parametrize("source", ["--root", "EOA_HARNESS_ROOT"])
def test_a_root_that_cannot_be_created_is_status_2_before_the_stack_is_reached(
    harness: Cli,
    tmp_path: Path,
    env: dict[str, str],
    stack: FakeStack,
    capsys: pytest.CaptureFixture[str],
    source: str,
) -> None:
    # The root is an argument of the command, so a root nothing can be written under is the
    # operator's to correct, not a defect: "the shard could not be run". Under a regular file
    # no user, root included, makes a directory, so the case holds on the image tier too.
    (tmp_path / "file").write_text("", encoding="utf-8")
    root = tmp_path / "file" / "root"
    env["EOA_HARNESS_ROOT"] = str(root)
    refused_before_the_stack(harness, capsys, stack, root, source)


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes under a directory without permission")
@pytest.mark.parametrize("depth", [0, 1, 3])
def test_a_root_without_permission_is_status_2_before_the_stack_is_reached(
    harness: Cli,
    tmp_path: Path,
    stack: FakeStack,
    capsys: pytest.CaptureFixture[str],
    depth: int,
) -> None:
    # The root itself, or a directory still to be made 1 or 3 levels under a read-only one.
    read_only = tmp_path / "read-only"
    read_only.mkdir()
    read_only.chmod(0o555)
    root = read_only.joinpath(*["below"] * depth)
    try:
        refused_before_the_stack(harness, capsys, stack, root, "--root")
    finally:
        read_only.chmod(0o755)
    assert list(read_only.iterdir()) == []


@pytest.mark.parametrize("target", ["nothing", "link"], ids=["dangling", "loop"])
@pytest.mark.parametrize("below", [[], ["root"], ["a", "b"]], ids=["itself", "under", "deeper"])
def test_a_root_through_a_symlink_to_nothing_is_status_2_naming_the_link(
    harness: Cli,
    tmp_path: Path,
    stack: FakeStack,
    capsys: pytest.CaptureFixture[str],
    target: str,
    below: list[str],
) -> None:
    # A symbolic link whose target does not exist, or that leads back to itself, is no
    # directory and nothing can be made at it or under it: `mkdir` answers "File exists" for
    # the link, which read as "the run directory exists already: take a new prefix" after the
    # stack was reached (#117, AC2). The root is unusable, and the link is why.
    link = tmp_path / "link"
    link.symlink_to(tmp_path / target)
    err = refused_before_the_stack(harness, capsys, stack, link.joinpath(*below), "--root")
    assert f"{link} is a symbolic link" in err
    assert "exists already" not in err
    assert sorted(path.name for path in tmp_path.iterdir() if path.is_dir()) == []


def test_a_runs_directory_that_is_a_symlink_to_nothing_is_status_2_naming_the_link(
    harness: Cli, tmp_path: Path, stack: FakeStack, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "root"
    link = root / contract.RUNS_ROOT
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path / "nothing")
    err = refused_before_the_stack(harness, capsys, stack, root, "--root")
    assert f"{link} is a symbolic link" in err
    assert "exists already" not in err


def test_a_root_through_a_symlink_to_a_directory_is_used(harness: Cli, tmp_path: Path) -> None:
    # Only a link that leads nowhere is refused: one to a directory is that directory.
    (tmp_path / "disk").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "disk")
    assert harness("matrix", "smoke", "--root", str(tmp_path / "link" / "root")) == 0
    assert len(run_ids(tmp_path / "disk" / "root")) == 6


def test_the_check_of_the_root_creates_nothing(
    harness: Cli, tmp_path: Path, env: dict[str, str]
) -> None:
    # A shard refused after the check (no image id) leaves the file system as it found it.
    del env["EOA_IMAGE_ID"]
    root = tmp_path / "a" / "b"
    assert harness("matrix", "smoke", "--root", str(root)) == 2
    assert not (tmp_path / "a").exists()


@pytest.mark.parametrize("name", [*contract.RUN_DIR_FILES, "-cells-1of1.csv"])
def test_a_write_that_fails_midway_is_status_2_naming_the_file_and_closes_the_stack(
    harness: Cli,
    tmp_path: Path,
    stack: FakeStack,
    capsys: pytest.CaptureFixture[str],
    disk_full: Callable[[str], None],
    name: str,
) -> None:
    # A full disk met by any file of a run directory, or by the shard's aggregate: the same
    # status for each, 2, since the same thing happened to each.
    disk_full(name)
    assert harness("matrix", "smoke") == 2
    err = capsys.readouterr().err
    assert err.startswith("eoa.harness: ")
    assert "Traceback" not in err
    assert "No space left on device" in err
    written = re.search(r"\S*" + re.escape(name), err)
    assert written is not None
    assert written.group().lstrip("'").startswith(str(tmp_path / "root" / contract.RUNS_ROOT))
    assert stack.closed


@pytest.mark.parametrize(
    "writer", ["eoa.harness.run.write_verdict", "eoa.harness.shard.write_cells"]
)
@pytest.mark.parametrize("error", [ValueError("a defect of the checker"), KeyError("a defect")])
def test_a_defect_of_the_checker_met_in_a_shard_is_status_70_with_its_traceback(
    harness: Cli,
    stack: FakeStack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    writer: str,
    error: Exception,
) -> None:
    # Only the checker's `InputError` says "this input is wrong" (AC5); the harness passes any
    # other error of the checker on, so the two commands give one defect one status (AC3).
    def defective(*args: object) -> None:
        raise error

    monkeypatch.setattr(writer, defective)
    assert harness("matrix", "smoke") == 70
    err = capsys.readouterr().err
    assert "Traceback (most recent call last)" in err
    assert err.splitlines()[-1].startswith("eoa.harness: internal error")
    assert stack.closed


def test_the_statuses_are_documented_with_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--help"], env={})
    out = " ".join(capsys.readouterr().out.split())
    assert "Exit status: 0" in out
    assert "70 on an error of the harness itself" in out
    assert "`run_failed`" in out
    # A root or a file that cannot be written is "could not be carried out", 2, never 70 (#97).
    assert "a root, a run directory or a file of one that cannot be written" in out
    assert "A run directory that cannot be written is one of them" not in out
    assert (cli.EXIT_OFF, cli.EXIT_REFUSED, cli.EXIT_INTERNAL) == (1, 2, 70)


@pytest.mark.parametrize(
    ("argv", "reason"),
    [
        (("matrix", "full"), "no matrix 'full'"),
        (("matrix", "smoke", "--shard", "3/2"), "shard"),
        (("matrix", "smoke", "--shard", "1/7"), "7 shards"),
        (("matrix", "smoke", "--cell", "sync/none/T9"), "T9"),
        (("matrix", "smoke", "--cell", "exit/none/T2"), "exit/none/T2"),
        (("matrix", "smoke", "--prefix", "a/b"), "prefix"),
        (("matrix", "smoke", "--file", "/no/such/matrix.yaml"), "/no/such/matrix.yaml"),
        (("list", "full"), "no matrix 'full'"),
        (("show", "full"), "no matrix 'full'"),
    ],
)
def test_a_shard_that_cannot_be_run_is_status_2_with_the_reason(
    harness: Cli,
    stack: FakeStack,
    capsys: pytest.CaptureFixture[str],
    argv: tuple[str, ...],
    reason: str,
) -> None:
    assert harness(*argv) == 2
    err = capsys.readouterr().err
    assert err.startswith("eoa.harness: ")
    assert reason in err
    assert stack.calls == []


def test_without_the_commit_no_run_starts(
    harness: Cli, env: dict[str, str], stack: FakeStack, capsys: pytest.CaptureFixture[str]
) -> None:
    del env["EOA_GIT_SHA"]
    connected: list[bool] = []

    def connect(env: Mapping[str, str]) -> FakeStack:
        connected.append(True)
        return stack

    assert harness("matrix", "smoke", connect=connect) == 2
    assert "EOA_GIT_SHA" in capsys.readouterr().err
    assert connected == []


def test_a_stack_that_cannot_be_reached_is_status_2(
    harness: Cli, capsys: pytest.CaptureFixture[str]
) -> None:
    def connect(env: Mapping[str, str]) -> FakeStack:
        raise StackError("EOA_PG_DSN must name the stack's Postgres database")

    assert harness("matrix", "smoke", connect=connect) == 2
    assert "EOA_PG_DSN" in capsys.readouterr().err


def test_a_run_that_fails_midway_is_status_2_and_the_stack_is_closed(
    harness: Cli, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = FakeStack(fail_at="ledger")
    assert harness("matrix", "smoke", connect=lambda env: broken) == 2
    assert "ledger failed" in capsys.readouterr().err
    assert broken.closed


def test_list_prints_the_run_ids_of_a_shard_without_a_stack(
    harness: Cli, stack: FakeStack, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness("list", "smoke", "--shard", "1/2", "--prefix", "p9") == 0
    assert capsys.readouterr().out.splitlines() == [
        "p9-w1-sync-none-none-s000",
        "p9-w1-sync-none-none-s002",
        "p9-w1-sync-none-T4-s001",
    ]
    assert harness("list", "smoke", "--cell", "sync/none/T4") == 0
    assert capsys.readouterr().out.splitlines() == [
        "p1-w1-sync-none-T4-s000",
        "p1-w1-sync-none-T4-s001",
        "p1-w1-sync-none-T4-s002",
    ]
    assert stack.calls == []


def test_show_prints_the_matrix_as_one_json_line(
    harness: Cli, matrix_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness("show", "smoke") == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    assert json.loads(out) == {
        "file": str(matrix_file),
        "sha256": DIGEST,
        "name": "smoke",
        "runs": 3,
        "shards": 2,
        "cells": ["sync/none/none", "sync/none/T4"],
        "total_runs": 6,
        "expect": {
            "sync/none/none": {"duplicates": {"payments.charge": 0, "email.send": 0}},
            "sync/none/T4": {
                "duplicates": {"payments.charge": 1},
                "restarts": 1,
                "belief_mismatch": True,
            },
        },
    }


def test_the_defaults_come_from_the_environment_then_from_the_image(tmp_path: Path) -> None:
    app = Path(cli.__file__).resolve().parents[3]
    assert cli.matrix_file({}) == app / MATRIX_FILE
    assert cli.matrix_file({"EOA_MATRIX_FILE": "/x/m.yaml"}) == Path("/x/m.yaml")
    assert cli.harness_root({}) == Path("/tmp/eoa-harness")
    assert cli.harness_root({"EOA_HARNESS_ROOT": str(tmp_path)}) == tmp_path
    assert cli.run_prefix({"EOA_RUN_PREFIX": "p7"}) == "p7"
    # Without one, the time the command started: a new prefix for each execution.
    assert re.fullmatch(r"\d{8}T\d{6}Z", cli.run_prefix({}))
    assert re.fullmatch(r"\d{8}T\d{6}Z", cli.run_prefix({"EOA_RUN_PREFIX": ""}))


def test_the_usage_names_the_three_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["--help"], env={})
    assert caught.value.code == 0
    out = capsys.readouterr().out
    for command in ("matrix", "list", "show"):
        assert command in out
