"""One shard of a matrix: its runs, one after the other, then its aggregate (ticket 3.2, AC4).

`run_shard` makes exactly the runs of shard `i/n` of a matrix, or of one of its cells, each
through `eoa.harness.run.run_one`, in the matrix's order and one at a time, so no run's times
depend on another's. It then writes the shard's aggregate beside the run directories, as
`<prefix>-cells-<i>of<n>.csv` under `experiments/runs`, with the code of `python -m eoa.checker
aggregate`, and prints it.

**The aggregate covers the shard, not the matrix.** A shard takes every n-th run, so it holds
some runs of every cell: the matrix's own `cells.csv` is `python -m eoa.checker aggregate` over
the run directories of all its shards together, never a merge of the shards' files. The runs
directory must hold no run directory when a shard starts, so that its aggregate covers its runs
and no other; each shard has a root of its own (`--root`).

**Expectations.** For a cell the matrix gives an expectation (`matrix.Expectation`), every run
must end with `run_complete`, miss no effect and show exactly the duplicates it states of each
ledger tool, none of a tool it does not name: one duplicate email never passes for one duplicate
charge. Where the expectation states `restarts` or `belief_mismatch`, the run must show that
too. A run that does not is printed on a line starting with `UNEXPECTED`, after every run was
made and aggregated, and the shard returns 1. A cell without an expectation is only recorded.

**Failed runs.** A run that ends with `run_failed` is judged and aggregated like any other, and
counted in the aggregate's `failed_runs` (ADR 0008): it is never dropped. It also fails its
shard, in every matrix and whether or not its cell has an expectation: no fault of a cell makes
a run fail (plan Section 4.3), only a worker past its timeout, the restart limit or a stopped
agent host do, so a failed run is trouble to look at, never a measurement to pass over. Each is
printed on a line starting with `FAILED`, and the shard returns 1.

**The summary.** The last line counts the runs made, those that ended `run_failed`, by their
ids, and those off their cell's expectation.

A run that cannot be made (`HarnessError`) stops the shard at once, without an aggregate: an
aggregate never covers fewer runs than the shard has. A step past its deadline
(`eoa.harness.stack`) is such a run, and stopping is also what keeps the step it abandoned from
meeting a later run: the harness makes none.

A shard the system refuses to read or to write is a `HarnessError` too, and says which of the
two happened: a runs directory that cannot be listed and run directories the checker cannot
read "cannot be read", as does an aggregate that cannot be read back; a run directory or a file
of one (`eoa.harness.run`) and an aggregate "cannot be written", each naming its path. Of the
checker's errors while it aggregates, only
its `InputError` (`eoa.checker.files`) is "the checker cannot aggregate": any other exception
is a defect and is passed on as it is, which the command line ends with status 70.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

from eoa.checker.aggregate import aggregate, write_cells
from eoa.checker.files import InputError
from eoa.harness import HarnessError
from eoa.harness.matrix import LEDGER_TOOLS, Cell, Expectation, Matrix, Shard
from eoa.harness.run import Result, Stack, run_one
from eoa.services import contract
from eoa.services.contract import RunConfig


def aggregate_path(root: Path, prefix: str, shard: Shard) -> Path:
    """The shard's aggregate, beside its run directories."""
    return root / contract.RUNS_ROOT / f"{prefix}-cells-{shard.label}.csv"


def cell_of(config: RunConfig) -> Cell:
    return Cell(
        durability=config.durability, fix=config.fix, fault=config.fault, workload=config.workload
    )


def off_expectation(matrix: Matrix, result: Result) -> str | None:
    """Why the run is off its cell's expectation; `None` when it meets it or the cell has none."""
    config, verdict = result.config, result.verdict
    cell = cell_of(config)
    expected = matrix.expect.get(cell)
    if expected is None:
        return None
    shown = Expectation(
        duplicates={tool: result.duplicated.get(tool, 0) for tool in LEDGER_TOOLS},
        restarts=verdict.restarts,
        belief_mismatch=verdict.belief_mismatch,
    )
    if (
        result.status == "run_complete"
        and verdict.missing == 0
        # Every tool, also one off `LEDGER_TOOLS` that the ledger file should never hold.
        and verdict.duplicates == sum(shown.duplicates.values())
        and shown.duplicates == expected.of_each_tool()
        and expected.restarts in (None, shown.restarts)
        and expected.belief_mismatch in (None, shown.belief_mismatch)
    ):
        return None
    return (
        f"{config.run_id} ({cell.label}) shows {shown.text()}, {verdict.missing} missing and"
        f" ended {result.status}; its cell expects {expected.text()}, none missing and"
        " run_complete"
    )


def _aggregate(title: str, runs: Path, path: Path) -> str:
    """Write the aggregate of the run directories under `runs` to `path`; the text written.

    The system's refusal (`OSError`) is reported as what it was, a read or a write, whether or
    not the error names a path: the run directories are read once before anything is written,
    so a failure there is one of reading, and one of `write_cells` after it is one of writing
    the aggregate (#117). The checker's writer reads them again; a shard holds few enough runs.
    """
    try:
        try:
            aggregate(runs)
        except OSError as error:
            raise HarnessError(
                f"{title}: the run directories under {runs} cannot be read: {error}"
            ) from error
        try:
            write_cells(runs, path)
        except OSError as error:
            raise HarnessError(
                f"{title}: the aggregate {path} cannot be written: {error}"
            ) from error
    except InputError as error:
        # The checker's "this input is wrong", and nothing else: any other error of the checker
        # is a defect, which the command line reports as one (status 70).
        raise HarnessError(f"{title}: the checker cannot aggregate {runs}: {error}") from error
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise HarnessError(
            f"{title}: the aggregate {path} cannot be read back, once written: {error}"
        ) from error


def run_shard(
    matrix: Matrix,
    shard: Shard,
    prefix: str,
    root: Path,
    stack: Stack,
    versions: Mapping[str, Any],
    *,
    cell: Cell | None = None,
    out: TextIO,
) -> int:
    """Run shard `shard` of `matrix` (of its one cell `cell`).

    1 when a run is off its cell's expectation or ended with `run_failed`, else 0.
    """
    configs = shard.take(matrix.configs(prefix, cell))
    scope = f" cell {cell.label}" if cell is not None else ""
    title = f"matrix {matrix.name}{scope} shard {shard.index}/{shard.count}"
    runs = root / contract.RUNS_ROOT
    try:
        present = (
            sorted(path.name for path in runs.iterdir() if path.is_dir()) if runs.is_dir() else []
        )
    except OSError as error:
        raise HarnessError(f"{title}: the runs directory {runs} cannot be read: {error}") from error
    if present:
        raise HarnessError(
            f"{runs} holds {len(present)} run directories already ({present[0]}, ...): the"
            " shard's aggregate would cover them; give the shard a root of its own (--root)"
        )
    started = time.monotonic()
    print(f"{title}: {len(configs)} runs under the prefix {prefix}", file=out, flush=True)
    off: list[str] = []
    failed: list[RunConfig] = []
    expected = 0
    for number, config in enumerate(configs, start=1):
        result = run_one(config, root, stack, versions)
        verdict = result.verdict
        by_tool = ",".join(f"{tool}:{count}" for tool, count in result.duplicated.items())
        print(
            f"[{number}/{len(configs)}] {config.run_id} {result.status}"
            f" duplicates={verdict.duplicates} duplicated={by_tool or '-'}"
            f" missing={verdict.missing}"
            f" belief_mismatch={str(verdict.belief_mismatch).lower()}"
            f" restarts={verdict.restarts} run_ms={verdict.run_ms:.0f}",
            file=out,
            flush=True,
        )
        expected += cell_of(config) in matrix.expect
        reason = off_expectation(matrix, result)
        if reason is not None:
            off.append(reason)
        if result.status != "run_complete":
            failed.append(config)
    path = aggregate_path(root, prefix, shard)
    written = _aggregate(title, runs, path)
    print(f"aggregate {path}:", file=out)
    print(written, end="", file=out)
    for reason in off:
        print(f"UNEXPECTED: {reason}", file=out)
    for config in failed:
        print(
            f"FAILED: {config.run_id} ({cell_of(config).label}) ended run_failed",
            file=out,
        )
    if off or failed:
        outcome = "NOT AS EXPECTED"
    elif expected:
        outcome = "every expectation met"
    else:
        outcome = "no expectation to meet"
    ids = f" ({', '.join(config.run_id for config in failed)})" if failed else ""
    seconds = time.monotonic() - started
    print(
        f"{title}: {len(configs)} runs made in {seconds:.1f} s, {len(failed)} ended run_failed"
        f"{ids}, {len(off)} off their cell's expectation: {outcome}",
        file=out,
        flush=True,
    )
    return 1 if off or failed else 0
