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

**Expectations.** For a cell the matrix gives `expect_duplicates`, every run must end with
`run_complete`, miss no effect and show exactly that many duplicates. A run that does not is
printed on a line starting with `UNEXPECTED`, after every run was made and aggregated, and the
shard returns 1. A cell without an expectation is only recorded.

A run that cannot be made (`HarnessError`) stops the shard at once, without an aggregate: an
aggregate never covers fewer runs than the shard has.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TextIO

from eoa.checker.aggregate import write_cells
from eoa.harness import HarnessError
from eoa.harness.matrix import Cell, Matrix, Shard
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
    expected = matrix.expect_duplicates.get(cell)
    if expected is None:
        return None
    if result.status == "run_complete" and verdict.missing == 0 and verdict.duplicates == expected:
        return None
    return (
        f"{config.run_id} ({cell.label}) has {verdict.duplicates} duplicates,"
        f" {verdict.missing} missing and ended {result.status}; its cell expects {expected}"
        " duplicates, none missing and run_complete"
    )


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
    """Run shard `shard` of `matrix` (of its one cell `cell`); 1 when a run is off, else 0."""
    configs = shard.take(matrix.configs(prefix, cell))
    scope = f" cell {cell.label}" if cell is not None else ""
    title = f"matrix {matrix.name}{scope} shard {shard.index}/{shard.count}"
    runs = root / contract.RUNS_ROOT
    present = sorted(path.name for path in runs.iterdir() if path.is_dir()) if runs.is_dir() else []
    if present:
        raise HarnessError(
            f"{runs} holds {len(present)} run directories already ({present[0]}, ...): the"
            " shard's aggregate would cover them; give the shard a root of its own (--root)"
        )
    started = time.monotonic()
    print(f"{title}: {len(configs)} runs under the prefix {prefix}", file=out, flush=True)
    off: list[str] = []
    expected = 0
    for number, config in enumerate(configs, start=1):
        result = run_one(config, root, stack, versions)
        verdict = result.verdict
        print(
            f"[{number}/{len(configs)}] {config.run_id} {result.status}"
            f" duplicates={verdict.duplicates} missing={verdict.missing}"
            f" belief_mismatch={str(verdict.belief_mismatch).lower()}"
            f" restarts={verdict.restarts} run_ms={verdict.run_ms:.0f}",
            file=out,
            flush=True,
        )
        expected += cell_of(config) in matrix.expect_duplicates
        reason = off_expectation(matrix, result)
        if reason is not None:
            off.append(reason)
    path = aggregate_path(root, prefix, shard)
    try:
        write_cells(runs, path)
    except (ValueError, OSError) as error:
        raise HarnessError(f"{title}: the checker cannot aggregate {runs}: {error}") from error
    print(f"aggregate {path}:", file=out)
    print(path.read_text(encoding="utf-8"), end="", file=out)
    for reason in off:
        print(f"UNEXPECTED: {reason}", file=out)
    if off:
        outcome = f"{len(off)} runs off their cell's expectation"
    elif expected:
        outcome = "every expectation met"
    else:
        outcome = "no expectation to meet"
    seconds = time.monotonic() - started
    print(f"{title}: {len(configs)} runs in {seconds:.1f} s, {outcome}", file=out, flush=True)
    return 1 if off else 0
