"""The checker's command line: `python -m eoa.checker <command>`.

- `verdict <run_dir>` judges one run and writes its `verdict.json` (`eoa.checker.verdict`).
- `aggregate <runs> <out.csv>` writes one row per cell of the run directories under `runs`,
  with Wilson 95% intervals (`eoa.checker.aggregate`).
- `compare <a.csv> <b.csv>` prints each cell whose counts differ between two aggregates, and
  each cell only one of them holds; it prints nothing when they agree (`eoa.checker.compare`).

Exit status: 0 on success; 1 when `compare` printed a difference, as `diff` does; 2 when the
input cannot be read or judged, with the reason on stderr, naming the file. Status 1 means a
difference and nothing else: a missing, empty or damaged input file ends every command with 2,
never with 1 and never with a traceback. For 2, `main` reports `InputError` and `OSError` only,
and the readers raise nothing else for any content of a file (`eoa.checker.files`). 70 on an
error of the checker itself, any other exception, with its traceback on stderr: a `ValueError`
of the checker's own logic is no finding about a file, and Python's own status for an uncaught
exception is 1, which would read as a difference.
"""

from __future__ import annotations

import argparse
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path

from eoa.checker.aggregate import write_cells
from eoa.checker.compare import compare
from eoa.checker.files import InputError
from eoa.checker.verdict import write_verdict

# The exit statuses, beside 0: a difference `compare` printed; input that cannot be read or
# judged; an error of the checker itself (EX_SOFTWARE of sysexits.h, as `eoa.harness` uses it).
EXIT_DIFFERENT = 1
EXIT_REFUSED = 2
EXIT_INTERNAL = 70


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="python -m eoa.checker", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    verdict = commands.add_parser("verdict", help="judge one run and write its verdict.json")
    verdict.add_argument("run_dir", type=Path)
    aggregate = commands.add_parser("aggregate", help="write one row per cell of the runs")
    aggregate.add_argument("runs", type=Path)
    aggregate.add_argument("out", type=Path)
    comparison = commands.add_parser("compare", help="list the cells two aggregates differ on")
    comparison.add_argument("a", type=Path)
    comparison.add_argument("b", type=Path)
    return root


def run(args: argparse.Namespace) -> int:
    if args.command == "verdict":
        write_verdict(args.run_dir)
        return 0
    if args.command == "aggregate":
        write_cells(args.runs, args.out)
        return 0
    lines = compare(args.a, args.b)
    for line in lines:
        print(line)
    return EXIT_DIFFERENT if lines else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return run(args)
    except (InputError, OSError) as error:
        print(f"eoa.checker: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except Exception as error:
        # The last handler: a defect of the checker is never status 1, nor "bad input".
        traceback.print_exc(file=sys.stderr)
        print(f"eoa.checker: internal error: {error!r}", file=sys.stderr)
        return EXIT_INTERNAL


if __name__ == "__main__":
    raise SystemExit(main())
