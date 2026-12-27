"""The published results, computed again (ticket 6.2, #216): `python -m eoa.checker.frozen`.

- `verify <results>` reads the frozen files of `experiments/results/` and nothing else. It
  compares each file with its SHA-256 in `SHA256SUMS`, computes every column of both aggregates
  again from their rows, one per run, with the aggregate's own `cell_row`, compares the two
  classes as `eoa.checker.compare` does, and computes the benchmark's percentiles again from its
  raw times. It names each cell that differs, with both values.
- `agree <cells.csv> <published.csv>` compares the cells of a new execution with the published
  ones. A new execution may make 3 runs of a cell where 30 were published, so a count agrees when
  it is the same share of its runs: runs are deterministic (ADR 0008, Section 4), and no
  tolerance applies. Times are not compared.

`scripts/reproduce.sh` runs both inside the image, so a grader needs no Python. What neither
checks: `RESULTS.md` and the figures, which `docker/tests/` hold equal to the frozen files, and
that the rows are what the runs showed, which is the freeze's own check of the CI artifacts.

Exit status: 0 when nothing differs; 10 when a difference was printed, and not 1, which Docker and
Python give for failures of their own; 2 for input that cannot be read, with the reason on stderr.
Any other error is a defect and ends with its traceback and 70. This module imports no psycopg.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import traceback
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path

from eoa.checker.aggregate import (
    CELL_COLUMNS,
    COLUMNS,
    Cell,
    Run,
    cell_label,
    cell_order,
    cell_row,
)
from eoa.checker.compare import COUNT_COLUMNS, compare, read_cells
from eoa.checker.files import InputError, decimal, read_table, read_text
from eoa.harness.bench import CSV_COLUMNS, PERCENTILES, TIMES_COLUMNS, percentile
from eoa.services.contract import RunConfig, Verdict

CLASSES = ("arm64", "amd64")
SUMS = "SHA256SUMS"
# The columns of a row of `matrix-runs-<class>.csv` an aggregate is made of.
RUN_COLUMNS = (
    "run_id",
    *CELL_COLUMNS,
    "seed",
    "duplicates",
    "missing",
    "belief_mismatch",
    "restarts",
    "failed",
    "recovery_ms",
    "run_ms",
)
EXIT_DIFFERENT = 10
EXIT_REFUSED = 2
EXIT_INTERNAL = 70

Table = Mapping[str, str]


def _need(path: Path, header: Sequence[str], columns: Sequence[str]) -> None:
    absent = [name for name in columns if name not in header]
    if absent:
        raise InputError(f"{path} lacks the column {', '.join(absent)}")


def _run(where: str, row: Table) -> Run:
    """The run a row of `matrix-runs-<class>.csv` states."""

    def count(name: str) -> int:
        value = decimal(row[name])
        if value is None:
            raise InputError(f"{where}: {name} {row[name]!r} is not a count")
        return value

    def flag(name: str) -> bool:
        if row[name] not in ("true", "false"):
            raise InputError(f"{where}: {name} {row[name]!r} is not true or false")
        return row[name] == "true"

    try:
        config = RunConfig.from_json(
            {name: row[name] for name in ("run_id", *CELL_COLUMNS)} | {"seed": count("seed")}
        )
        verdict = Verdict(
            duplicates=count("duplicates"),
            missing=count("missing"),
            belief_mismatch=flag("belief_mismatch"),
            restarts=count("restarts"),
            recovery_ms=float(row["recovery_ms"]) if row["recovery_ms"] else None,
            run_ms=float(row["run_ms"]),
        )
    except InputError:
        raise
    except ValueError as error:
        raise InputError(f"{where} is not a run: {error}") from error
    return Run(config=config, verdict=verdict, failed=flag("failed"))


def recompute(path: Path) -> tuple[int, dict[Cell, dict[str, str]]]:
    """The number of runs `path` lists, and the aggregate's row of each of their cells."""
    header, rows = read_table(path)
    _need(path, header, RUN_COLUMNS)
    cells: dict[Cell, list[Run]] = {}
    seen: set[str] = set()
    for line, row in rows:
        where = f"{path} line {line}"
        run = _run(where, row)
        config = run.config
        if config.run_id in seen:
            raise InputError(f"{where}: the run {config.run_id} is listed more than once")
        seen.add(config.run_id)
        cell: Cell = (config.workload, config.durability, config.fix, config.fault)
        cells.setdefault(cell, []).append(run)
    return len(rows), {cell: cell_row(cell, runs) for cell, runs in cells.items()}


def published(path: Path) -> dict[Cell, dict[str, str]]:
    """The rows of the published aggregate `path`, by their cell."""
    # `read_cells` refuses what is no aggregate: a cell off the axes or listed twice, a bad count.
    cells = read_cells(path)
    header, rows = read_table(path)
    _need(path, header, COLUMNS)
    return dict(zip(cells, (row for _, row in rows), strict=True))


def _unequal(what: str, table: Table, again: Table, source: str) -> list[str]:
    """One line, each column that differs with its value in the table and from its `source`."""
    differ = [
        f"{name} is {table[name] or 'empty'} in the table, {again[name] or 'empty'} from its"
        f" {source}"
        for name in again
        if table[name] != again[name]
    ]
    return [f"  {what}: {'; '.join(differ)}"] if differ else []


def check_digests(results: Path) -> tuple[str, list[str]]:
    path = results / SUMS
    listed: dict[str, str] = {}
    for number, line in enumerate(read_text(path).splitlines(), start=1):
        digest, separator, name = line.partition("  ")
        if not separator or not name or len(digest) != 64:
            raise InputError(f"{path} line {number} is not a SHA-256 and a file")
        listed[name] = digest
    lines = []
    for name, digest in listed.items():
        if not (results / name).is_file():
            lines.append(f"  {name}: listed, and not there")
        elif hashlib.sha256((results / name).read_bytes()).hexdigest() != digest:
            lines.append(f"  {name}: not the file that was listed")
    good = len(listed) - len(lines)
    for file in sorted(results.rglob("*")):
        name = file.relative_to(results).as_posix()
        # The script that froze the files is beside them and is no result.
        if file.is_file() and file.suffix not in (".py", ".pyc") and name not in (*listed, SUMS):
            lines.append(f"  {name}: there, and not listed")
    return f"digests: {good} of {len(listed)} files are the ones {SUMS} lists", lines


def check_class(results: Path, name: str) -> tuple[str, list[str]]:
    count, again = recompute(results / f"matrix-runs-{name}.csv")
    table = published(results / f"matrix-cells-{name}.csv")
    lines = []
    for cell in sorted(set(table) | set(again), key=cell_order):
        label = f"{name} {cell_label(cell)}"
        if cell not in table:
            lines.append(f"  {label}: its runs are there, the table has no row of it")
        elif cell not in again:
            lines.append(f"  {label}: the table has a row of it, none of its runs is there")
        else:
            lines += _unequal(label, table[cell], again[cell], "runs")
    title = f"{name}: {count} runs give {len(again)} cells"
    return f"{title}: {len(lines)} differ from the published table", lines


def check_classes(results: Path) -> tuple[str, list[str]]:
    paths = [results / f"matrix-cells-{name}.csv" for name in CLASSES]
    lines = [f"  {line}" for line in compare(*paths)]
    count = len(set().union(*(read_cells(path) for path in paths)))
    return f"{' and '.join(CLASSES)}: {count} cells: {len(lines)} differ between the two", lines


def check_benchmark(results: Path, name: str) -> tuple[str, list[str]]:
    path = results / f"bench-{name}" / "times.csv"
    header, rows = read_table(path)
    _need(path, header, TIMES_COLUMNS)
    times: dict[tuple[str, str], list[float]] = {}
    for line, row in rows:
        try:
            ms = float(row["ms"])
        except ValueError as error:
            raise InputError(f"{path} line {line}: ms {row['ms']!r} is not a time") from error
        times.setdefault((row["fix"], row["arch"]), []).append(ms)
    again = {}
    for (fix, arch), pooled in times.items():
        ranks = (f"{percentile(pooled, percent):.6f}" for percent in PERCENTILES)
        values = (fix, arch, str(len(pooled)), *ranks)
        again[fix, arch] = dict(zip(CSV_COLUMNS, values, strict=True))
    path = results / f"bench-{name}" / "bench.csv"
    header, summary = read_table(path)
    _need(path, header, CSV_COLUMNS)
    table = {(row["fix"], row["arch"]): row for _, row in summary}
    if set(table) != set(again) or len(table) != len(summary):
        raise InputError(f"{path} does not hold one row for each fix value of its times")
    lines = []
    for key, row in table.items():
        lines += _unequal(f"benchmark {name} {'/'.join(key)}", row, again[key], "times")
    title = f"benchmark {name}: {len(rows)} times give {len(again)} rows"
    return f"{title}: {len(lines)} differ from the published table", lines


def verify(results: Path) -> int:
    """Print what was computed again and each difference; the number of differences.

    Each check is printed before the next one starts, so a file that cannot be read ends the
    command after what could be said, such as the digest line that names it.
    """
    checks = (
        partial(check_digests, results),
        *(partial(check_class, results, name) for name in CLASSES),
        partial(check_classes, results),
        *(partial(check_benchmark, results, name) for name in CLASSES),
    )
    found = 0
    for check in checks:
        title, lines = check()
        print("\n".join((title, *lines)), flush=True)
        found += len(lines)
    if found:
        print(f"verify: {found} difference{'s' if found > 1 else ''}, named above")
    else:
        print("verify: the published numbers follow from the published runs")
    return found


def agree(new: Path, table: Path) -> int:
    """Print one line per cell of `new`; the number that are not as in the published `table`."""
    here = read_cells(new)
    there = read_cells(table)
    different = 0
    for cell, counts in here.items():
        runs = counts[0]
        if runs == 0:
            raise InputError(f"{new}: the cell {cell_label(cell)} has no run")
        if cell not in there:
            different += 1
            print(f"{cell_label(cell)}: DIFFERS: not in the published table")
            continue
        of = there[cell][0]
        differ = [
            f"{name} {a} in {runs} runs here, {b} in {of} published"
            for name, a, b in zip(COUNT_COLUMNS[1:], counts[1:], there[cell][1:], strict=True)
            if a * of != b * runs
        ]
        if differ:
            different += 1
            print(f"{cell_label(cell)}: DIFFERS: {'; '.join(differ)}")
        else:
            index = COUNT_COLUMNS.index("duplicate_runs")
            print(
                f"{cell_label(cell)}: same: a duplicate in {counts[index]} of {runs} runs here,"
                f" in {there[cell][index]} of {of} published"
            )
    print(f"agree: {len(here) - different} of {len(here)} cells are as published")
    return different


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="python -m eoa.checker.frozen", description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    one = commands.add_parser("verify", help="compute the published results again")
    one.add_argument("results", type=Path)
    two = commands.add_parser("agree", help="compare a new aggregate with a published one")
    two.add_argument("new", type=Path)
    two.add_argument("published", type=Path)
    return root


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "verify":
            found = verify(args.results)
        else:
            found = agree(args.new, args.published)
    except (InputError, OSError) as error:
        print(f"eoa.checker.frozen: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except Exception as error:
        traceback.print_exc(file=sys.stderr)
        print(f"eoa.checker.frozen: internal error: {error!r}", file=sys.stderr)
        return EXIT_INTERNAL
    return EXIT_DIFFERENT if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
