"""The harness's command line: `python -m eoa.harness <command>`.

- `matrix <name> [--shard i/n] [--cell <durability>/<fix>/<fault>]` runs shard `i/n` (default
  `1/1`, everything) of the matrix `<name>` of the matrix file, or of its one cell, on the
  running stack of the launcher, and writes the shard's aggregate beside its run directories
  (`eoa.harness.shard`). The entrypoint's `matrix` role runs it, under Compose in the stack's
  runner and under all-in-one beside the stack's processes.
- `list <name> [--shard i/n] [--cell ...]` prints the run ids the same `matrix` command would
  run, one per line, and runs nothing.
- `show <name>` prints the matrix as one JSON line: the `file` read and its `sha256`, then
  `name`, `runs`, `shards`, `cells`, `total_runs` and `expect`.

Options and their environment: `--file` (`EOA_MATRIX_FILE`; default `experiments/matrix.yaml`
beside `src/`, which is the image's own file, `/app/experiments/matrix.yaml`), `--prefix`
(`EOA_RUN_PREFIX`; default the UTC time the command starts, so each execution has a prefix of
its own) and `--root` (`EOA_HARNESS_ROOT`; default `/tmp/eoa-harness`), under which the run
directories are `experiments/runs/<run_id>/`. The `matrix` command also needs `EOA_GIT_SHA`,
`EOA_IMAGE_ID` and `EOA_LAUNCHER` (`eoa.harness.run.versions`) and the stack's addresses
(`eoa.harness.stack`).

**The matrix a result came from.** Without `--file` and `EOA_MATRIX_FILE` the matrix is the
image's, so the image fixes it. An override stays possible, for a matrix that is not committed,
and is never silent: the `matrix` command prints `matrix file <path> sha256 <digest>` first and
adds `matrix_file` and `matrix_sha256`, the absolute path and the SHA-256 of the bytes it
parsed, to the `versions.json` of every run. A run whose `matrix_file` is not
`/app/experiments/matrix.yaml`, or whose digest is not the one `show` prints in its image, did
not come from its image's matrix.

Exit status: 0 on success. 1 when a run is off its cell's expectation, each on a line starting
with `UNEXPECTED`, or ended with `run_failed`, each on a line starting with `FAILED`, in any
matrix; every run of the shard was made and aggregated, and 1 means nothing else. 2 when the
command could not be carried out, with the reason on stderr: a wrong argument, a missing
`EOA_GIT_SHA` or `EOA_IMAGE_ID`, a stack that cannot be reached, a run that could not be made,
which a step past its deadline is, and a root, a run directory or a file of one that cannot be
written (no permission, a full disk), named in the reason. 70 on an error of the harness itself,
any exception it does not expect, with its traceback on stderr: Python's own status for one is
1, which would read as a run off its expectation. A shard is checked whole before its first
run: an unknown matrix or cell, a shard that would be empty, a root under which the runs
directory cannot be created or written, one whose path holds a symbolic link that leads nowhere
included, and a missing commit or image id end the command with 2 before the stack is reached.

**Which errors are status 2.** `HarnessError` only. It is what the harness expects of the stack
and of a run, the system's refusal to write a run directory, one of its files or the shard's
aggregate included (`eoa.harness.run`, `eoa.harness.shard`), and `BadInputError`: what reading
the command's input raised, the matrix reader's `MatrixError` for the arguments, the prefix or
the matrix file (`eoa.harness.matrix`) or the `OSError` of reading that file, and a root that
cannot be written. Any other `ValueError` or `OSError` is an exception the harness does not
expect, like any other: status 70, never "the input was wrong". That holds inside the matrix
reader too: only its `MatrixError` is a refusal, so a defect of the reader is not reported as a
matrix file that is wrong. So is an error of the checker that is not its `InputError`, met while
a shard is judged or aggregated.

`list` and `show` need the standard library alone: the modules that reach the stack are
imported by the `matrix` command only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from eoa.harness import HarnessError
from eoa.harness.matrix import (
    MATRIX_FILE,
    Cell,
    Matrix,
    MatrixError,
    MatrixSource,
    Shard,
    get,
    read,
)
from eoa.services.contract import RUNS_ROOT, RunConfig

if TYPE_CHECKING:
    from eoa.harness.run import Stack

    class ClosableStack(Stack, Protocol):
        def close(self) -> None: ...


Connect = Callable[[Mapping[str, str]], "ClosableStack"]

HARNESS_ROOT = "/tmp/eoa-harness"
# The exit statuses, beside 0: a run off its expectation or failed; a command that could not be
# carried out; an error of the harness itself (EX_SOFTWARE of sysexits.h).
EXIT_OFF = 1
EXIT_REFUSED = 2
EXIT_INTERNAL = 70


def matrix_file(env: Mapping[str, str]) -> Path:
    """The matrix file: `EOA_MATRIX_FILE`, else the one beside `src/` (`/app` in the image)."""
    named = env.get("EOA_MATRIX_FILE")
    return Path(named) if named else Path(__file__).resolve().parents[3] / MATRIX_FILE


def harness_root(env: Mapping[str, str]) -> Path:
    return Path(env.get("EOA_HARNESS_ROOT") or HARNESS_ROOT)


def run_prefix(env: Mapping[str, str]) -> str:
    """The prefix of this execution's run ids: `EOA_RUN_PREFIX`, else the UTC time, now."""
    return env.get("EOA_RUN_PREFIX") or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="python -m eoa.harness",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = root.add_subparsers(dest="command", required=True)
    for name, text in (
        ("matrix", "run a shard of a matrix, then write and print its aggregate"),
        ("list", "print the run ids of a shard of a matrix"),
        ("show", "print a matrix as one JSON line"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("name", help="the matrix, as the matrix file names it")
        command.add_argument("--file", type=Path, help="the matrix file")
        if name == "show":
            continue
        command.add_argument("--shard", default="1/1", help="i/n: the i-th of n shards")
        command.add_argument("--cell", help="<durability>/<fix>/<fault>: that cell's runs only")
        command.add_argument("--prefix", help="the prefix of the run ids")
        if name == "matrix":
            command.add_argument("--root", type=Path, help="where the run directories go")
    return root


class BadInputError(HarnessError):
    """The command's input is wrong: an argument, the prefix, the matrix file or the root.

    Only the functions that read that input raise it: `_named` and `_shard`, from the
    `MatrixError` the matrix reader refused it with or the `OSError` of reading the matrix
    file, and `_writable`, for a root nothing can be written under. A `ValueError` that is not
    a `MatrixError` is never "bad input", not even out of the matrix reader, and nowhere else
    is an `OSError`.
    """


def _named(args: argparse.Namespace, env: Mapping[str, str]) -> tuple[MatrixSource, Matrix]:
    """The matrix file read (`--file`, else `EOA_MATRIX_FILE`, else the image's), and its matrix."""
    try:
        source = read(args.file or matrix_file(env))
        return source, get(source.matrices, args.name)
    except (MatrixError, OSError) as error:
        # The reader's refusal, or the system's of the file: any other exception out of the
        # reader, a plain `ValueError` included, is its defect (status 70).
        raise BadInputError(str(error)) from error


def _shard(
    args: argparse.Namespace, env: Mapping[str, str]
) -> tuple[MatrixSource, Matrix, Shard, Cell | None, str, list[RunConfig]]:
    """The file read, the matrix, shard, cell and prefix the arguments name, and the runs."""
    source, matrix = _named(args, env)
    try:
        shard = Shard.parse(args.shard)
        cell = Cell.parse(args.cell) if args.cell else None
        prefix = args.prefix or run_prefix(env)
        return source, matrix, shard, cell, prefix, shard.take(matrix.configs(prefix, cell))
    except MatrixError as error:
        raise BadInputError(str(error)) from error


def _writable(root: Path) -> None:
    """Refuse a root under which the runs directory cannot be created or written.

    It creates nothing: it looks at the nearest directory that exists, the runs directory or
    the one its first missing part would be made in. A symbolic link that leads nowhere (its
    target is missing, or it loops) is there too, although it "does not exist": no directory
    can be made at it or under it, and `mkdir` would answer "File exists" for it, which reads
    as a run directory that exists already (#117). A write that fails later all the same (a
    full disk) is the `HarnessError` of `eoa.harness.run` and `eoa.harness.shard`: status 2 too.
    """
    runs = root / RUNS_ROOT
    try:
        nearest = next(
            path for path in (runs, *runs.parents) if path.exists() or path.is_symlink()
        )
        if not nearest.exists():
            reason = (
                f"{nearest} is a symbolic link that leads to no file or directory, so the"
                " path cannot be used"
            )
        elif not nearest.is_dir():
            reason = f"{nearest} is not a directory"
        elif not os.access(nearest, os.W_OK | os.X_OK):
            reason = f"no permission to write in {nearest}"
        else:
            return
    except OSError as error:
        reason = str(error)
    raise BadInputError(
        f"the runs directory {runs} cannot be created or written: {reason}; name a root that"
        " can be written (--root, EOA_HARNESS_ROOT)"
    )


def _matrix(args: argparse.Namespace, env: Mapping[str, str], connect: Connect | None) -> int:
    # Imported here: they load the workload and the stack's clients, which `list` and `show`
    # do without.
    from eoa.harness.run import IMAGE_VERSIONS, versions
    from eoa.harness.shard import run_shard

    source, matrix, shard, cell, prefix, _ = _shard(args, env)
    root = args.root or harness_root(env)
    _writable(root)
    recorded = {
        **versions(env, Path(env.get("EOA_IMAGE_VERSIONS") or IMAGE_VERSIONS)),
        "matrix_file": source.file,
        "matrix_sha256": source.sha256,
    }
    if connect is None:
        from eoa.harness.stack import LiveStack

        connect = LiveStack.from_env
    stack = connect(env)
    print(f"matrix file {source.file} sha256 {source.sha256}", flush=True)
    try:
        return run_shard(
            matrix,
            shard,
            prefix,
            root,
            stack,
            recorded,
            cell=cell,
            out=sys.stdout,
        )
    finally:
        stack.close()


def _show(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    source, matrix = _named(args, env)
    print(
        json.dumps(
            {
                "file": source.file,
                "sha256": source.sha256,
                "name": matrix.name,
                "runs": matrix.runs,
                "shards": matrix.shards,
                "cells": [cell.label for cell in matrix.cells],
                "total_runs": matrix.runs * len(matrix.cells),
                "expect": {
                    cell.label: expected.to_json() for cell, expected in matrix.expect.items()
                },
            }
        )
    )
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    connect: Connect | None = None,
) -> int:
    """Run the command; `env` and `connect` stand in for the environment and the stack in tests."""
    args = parser().parse_args(argv)
    env = os.environ if env is None else env
    try:
        if args.command == "matrix":
            return _matrix(args, env, connect)
        if args.command == "list":
            for config in _shard(args, env)[5]:
                print(config.run_id)
            return 0
        return _show(args, env)
    except HarnessError as error:
        # `BadInputError` included; a bare `ValueError` or `OSError` is a defect, below.
        print(f"eoa.harness: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except Exception as error:
        # The last handler: a defect of the harness is never status 1.
        traceback.print_exc(file=sys.stderr)
        print(f"eoa.harness: internal error: {error!r}", file=sys.stderr)
        return EXIT_INTERNAL


if __name__ == "__main__":
    raise SystemExit(main())
