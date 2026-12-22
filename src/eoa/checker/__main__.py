"""The checker's command line: `python -m eoa.checker <command>`.

- `verdict <run_dir>` judges one run and writes its `verdict.json` (`eoa.checker.verdict`).

Exit status: 0 on success, 2 when the input cannot be read or judged, with the reason on stderr.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from eoa.checker.verdict import write_verdict


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="python -m eoa.checker", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    verdict = commands.add_parser("verdict", help="judge one run and write its verdict.json")
    verdict.add_argument("run_dir", type=Path)
    return root


def run(args: argparse.Namespace) -> int:
    write_verdict(args.run_dir)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return run(args)
    except (ValueError, OSError) as error:
        print(f"eoa.checker: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
