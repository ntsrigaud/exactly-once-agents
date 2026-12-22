"""The harness's command line: `python -m eoa.harness <command>`.

- `matrix <name> [--shard i/n] [--cell <durability>/<fix>/<fault>]` runs shard `i/n` (default
  `1/1`, everything) of the matrix `<name>` of the matrix file, or of its one cell, on the
  running stack of the launcher, and writes the shard's aggregate beside its run directories
  (`eoa.harness.shard`). The entrypoint's `matrix` role runs it, under Compose in the stack's
  runner and under all-in-one beside the stack's processes.
- `list <name> [--shard i/n] [--cell ...]` prints the run ids the same `matrix` command would
  run, one per line, and runs nothing.
- `show <name>` prints the matrix as one JSON line: `name`, `runs`, `shards`, `cells`,
  `total_runs` and `expect_duplicates`.

Options and their environment: `--file` (`EOA_MATRIX_FILE`; default `experiments/matrix.yaml`
beside `src/`), `--prefix` (`EOA_RUN_PREFIX`; default the UTC time the command starts, so each
execution has a prefix of its own) and `--root` (`EOA_HARNESS_ROOT`; default
`/tmp/eoa-harness`), under which the run directories are `experiments/runs/<run_id>/`. The
`matrix` command also needs `EOA_GIT_SHA` and `EOA_LAUNCHER` (`eoa.harness.run.versions`) and the
stack's addresses (`eoa.harness.stack`).

Exit status: 0 on success; 1 when a run is off its cell's expectation, each on a line starting
with `UNEXPECTED`; 2 when the command could not be carried out, with the reason on stderr. A
shard is checked whole before its first run: an unknown matrix or cell, a shard that would be
empty and a missing `EOA_GIT_SHA` end the command with 2 before the stack is reached.

`list` and `show` need the standard library alone: the modules that reach the stack are
imported by the `matrix` command only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from eoa.harness import HarnessError
from eoa.harness.matrix import MATRIX_FILE, Cell, Matrix, Shard, get, load
from eoa.services.contract import RunConfig

if TYPE_CHECKING:
    from eoa.harness.run import Stack

    class ClosableStack(Stack, Protocol):
        def close(self) -> None: ...


Connect = Callable[[Mapping[str, str]], "ClosableStack"]

HARNESS_ROOT = "/tmp/eoa-harness"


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


def _shard(
    args: argparse.Namespace, env: Mapping[str, str]
) -> tuple[Matrix, Shard, Cell | None, str, list[RunConfig]]:
    """The matrix, shard, cell and prefix the arguments name, and the shard's runs."""
    matrix = get(load(args.file or matrix_file(env)), args.name)
    shard = Shard.parse(args.shard)
    cell = Cell.parse(args.cell) if args.cell else None
    prefix = args.prefix or run_prefix(env)
    return matrix, shard, cell, prefix, shard.take(matrix.configs(prefix, cell))


def _matrix(args: argparse.Namespace, env: Mapping[str, str], connect: Connect | None) -> int:
    # Imported here: they load the workload and the stack's clients, which `list` and `show`
    # do without.
    from eoa.harness.run import IMAGE_VERSIONS, versions
    from eoa.harness.shard import run_shard

    matrix, shard, cell, prefix, _ = _shard(args, env)
    recorded = versions(env, Path(env.get("EOA_IMAGE_VERSIONS") or IMAGE_VERSIONS))
    if connect is None:
        from eoa.harness.stack import LiveStack

        connect = LiveStack.from_env
    stack = connect(env)
    try:
        return run_shard(
            matrix,
            shard,
            prefix,
            args.root or harness_root(env),
            stack,
            recorded,
            cell=cell,
            out=sys.stdout,
        )
    finally:
        stack.close()


def _show(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    matrix = get(load(args.file or matrix_file(env)), args.name)
    print(
        json.dumps(
            {
                "name": matrix.name,
                "runs": matrix.runs,
                "shards": matrix.shards,
                "cells": [cell.label for cell in matrix.cells],
                "total_runs": matrix.runs * len(matrix.cells),
                "expect_duplicates": {
                    cell.label: count for cell, count in matrix.expect_duplicates.items()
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
            for config in _shard(args, env)[4]:
                print(config.run_id)
            return 0
        return _show(args, env)
    except (ValueError, OSError, HarnessError) as error:
        print(f"eoa.harness: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
