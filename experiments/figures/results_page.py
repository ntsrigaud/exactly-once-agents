"""Write `RESULTS.md` at the top of the repository, from the frozen files alone.

Every number on the page is read or computed here from `experiments/results/`; the prose holds
none of its own. The page states what was measured and where it comes from, and draws no
conclusion beyond it.
"""

import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import differences
import frozen

from eoa.checker.stats import wilson
from eoa.services.contract import CRASH_POINTS, DURABILITIES, FIXES

SHORT = 12  # digits of a commit or an image id in the table of the cells


def _table(head, rows):
    lines = [f"| {' | '.join(head)} |", "|" + "---|" * len(head)]
    lines += [f"| {' | '.join(str(value) for value in row)} |" for row in rows]
    return "\n".join(lines)


def _interval(count, runs):
    low, high = wilson(count, runs)
    return f"[{low:.4f}, {high:.4f}]"


def _sources(data):
    matrix, bench = data.sources["matrix"], data.sources["benchmark"]
    rows = []
    for what, source, versions in (
        (f"Matrix `{matrix['name']}`", matrix, data.versions),
        ("Benchmark", bench, data.bench_versions),
    ):
        for name in frozen.CLASSES:
            image = versions[name]["image_id"]
            run = source["ci_runs"][name]
            rows.append((what, f"`{name}`", run, f"`{source['commit']}`", f"`{image}`"))
    return _table(("Results", "Class", "CI run", "Commit", "Image id"), rows)


def _by_fix(data):
    head = ["Fix", "Cells"]
    for name in frozen.CLASSES:
        head += [f"Runs, {name}", f"Runs with a duplicate, {name}"]
    rows = []
    for fix in FIXES:
        row = [f"`{fix}`"]
        for name in frozen.CLASSES:
            cells = [cell for cell in data.cells[name] if cell["fix"] == fix]
            if len(row) == 1:
                row.append(len(cells))
            row.append(sum(int(cell["runs"]) for cell in cells))
            row.append(sum(int(cell["duplicate_runs"]) for cell in cells))
        rows.append(row)
    return _table(head, rows)


def _duplicating(data, name):
    """The cells of class `name` with a duplicate, grouped by durability, in words."""
    parts = []
    for durability in DURABILITIES:
        found = {}
        for cell in data.cells[name]:
            if cell["durability"] == durability and int(cell["duplicate_runs"]):
                seen = f"{cell['duplicate_runs']} of {cell['runs']} runs"
                found.setdefault((cell["fix"], seen), []).append(cell["fault"])
        for (fix, seen), faults in found.items():
            cells = f"durability `{durability}`, fix `{fix}`"
            parts.append(f"- Class {name}, {cells}: {seen} at {', '.join(faults)}.")
    return parts or [f"- Class {name}: no cell has a run with a duplicate."]


def _totals(data, name):
    cells = data.cells[name]
    total = {column: sum(int(cell[column]) for cell in cells) for column in frozen.COUNT_COLUMNS}
    return (
        f"- Class {name}: {total['runs']} runs in {len(cells)} cells,"
        f" {total['failed_runs']} ended `run_failed`, {total['missing_runs']} miss an effect,"
        f" {total['duplicate_runs']} hold a duplicate ({total['duplicates']} duplicates in all),"
        f" {total['belief_mismatch_runs']} end with a belief the ledgers contradict."
    )


def _benchmark(data):
    rows = []
    for name in frozen.CLASSES:
        none = next(Decimal(row["p50_ms"]) for row in data.bench[name] if row["fix"] == "none")
        for row in data.bench[name]:
            p50, p99 = Decimal(row["p50_ms"]), Decimal(row["p99_ms"])
            more = "0" if row["fix"] == "none" else f"{p50 - none:+.3f}"
            fix = f"`{row['fix']}`"
            rows.append((f"`{name}`", fix, row["count"], f"{p50:.3f}", f"{p99:.3f}", more))
    return _table(("Class", "Fix", "Calls", "p50, ms", "p99, ms", "p50 minus `none`, ms"), rows)


def _cells(data, name):
    hosts = {}
    for run in data.runs[name]:
        hosts.setdefault(frozen.label(run), set()).add(run["host"])
    commit = data.versions[name]["git_sha"][:SHORT]
    image = data.versions[name]["image_id"].removeprefix("sha256:")[:SHORT]
    rows = []
    for cell in data.cells[name]:
        count, runs = int(cell["duplicate_runs"]), int(cell["runs"])
        label = frozen.label(cell)
        rows.append(
            (
                f"`{label}`",
                runs,
                cell["failed_runs"],
                count,
                _interval(count, runs),
                cell["missing_runs"],
                cell["belief_mismatch_runs"],
                cell["run_ms_median"],
                f"`{commit}`",
                f"`{image}`",
                f"{len(hosts[label])} containers",
            )
        )
    head = (
        "Cell",
        "Runs",
        "Failed",
        "Runs with a duplicate",
        "Wilson 95% interval of their rate",
        "Runs with a missing effect",
        "Runs with a belief mismatch",
        "Median time of a run, ms",
        "Commit",
        "Image id",
        "Host",
    )
    return _table(head, rows)


def _containers(data):
    head = ("Class", "Shard", "Host", "Architecture", "Kernel", "Runs")
    keys = ("class", "shard", "host", "arch", "kernel", "runs")
    rows = [
        [f"`{row[key]}`" if key == "host" else row[key] for key in keys]
        for row in data.containers
    ]
    for name in frozen.CLASSES:
        versions = data.bench_versions[name]
        host = f"`{versions['host']}`"
        rows.append([name, "benchmark", host, versions["arch"], versions["kernel"], "none"])
    return _table(head, rows)


def _shards(data):
    matrix = data.sources["matrix"]
    parts = []
    for name in frozen.CLASSES:
        count = sum(1 for row in data.containers if row["class"] == name)
        failed, attempt = matrix["failed_shards"][name], matrix["attempts"][name]
        which = f"attempt {attempt} of the run"
        parts.append(f"on {name}, {failed} of the {count} shards failed ({which})")
    return " and ".join(parts)


def _again(data):
    """Whether the run of a class was attempted more than once, from the recorded attempts."""
    attempts = data.sources["matrix"]["attempts"]
    again = [name for name in frozen.CLASSES if attempts[name] != 1]
    if not again:
        return "None was run again."
    return " ".join(f"The run of {name} was attempted {attempts[name]} times." for name in again)


def draw(data):
    first, second = (frozen.class_label(data, name) for name in frozen.CLASSES)
    runs = frozen.one("the runs", (row["runs"] for name in data.cells for row in data.cells[name]))
    faults = ", ".join(f"`{point}`" for point in CRASH_POINTS)
    method = data.method["arm64"]
    if method != data.method["amd64"]:
        raise ValueError("the benchmarks of the two classes were not made by one method")
    benches = data.bench_versions.values()
    base = frozen.one("the base image", (each["base_image"] for each in data.versions.values()))
    launcher = frozen.one("the launcher", (row["launcher"] for row in (*data.containers, *benches)))
    rows = sum(len(data.runs[name]) for name in frozen.CLASSES)
    tool = method["tool"]
    matrix = data.sources["matrix"]
    figures = "\n\n".join(
        f"![Runs with a duplicate, durability {mode}](./experiments/figures/heatmap-{mode}.svg)"
        for mode in DURABILITIES
    )
    charts = "\n\n".join(
        f"![Time of one call, class {name}](./experiments/figures/latency-{name}.svg)"
        for name in frozen.CLASSES
    )
    return f"""# Results

This page is written by `experiments/figures/results_page.py` from the frozen files of `experiments/results/`; do not edit it. It says what was measured, where each number comes from and what was not measured. The terms (cell, fault, fix, duplicate, belief mismatch) are those of [ADR 0005](./docs/adr/0005-frozen-harness-interfaces.md), [ADR 0007](./docs/adr/0007-fix-protocol-intent-log-and-server-dedup.md) and [ADR 0008](./docs/adr/0008-statistics-wilson-intervals-and-verdict-definitions.md).

## Where the Numbers Come From

{_sources(data)}

- **The classes** are the runner classes of [ADR 0004](./docs/adr/0004-self-hosted-runner-classes.md): {first} and {second}. The amd64 class is two machines, laptops with different processors that take the jobs of one class; the arm64 class is one. Every run was made in CI, in the image built from the commit, under the launcher `{launcher}`.
- **The image id** is the identifier of the image's configuration on the machine that built it. It is not a registry digest: the image was pushed to no registry. The base image has one, `{base}`.
- **The shards**: {_shards(data)}. {_again(data)}
- **The frozen files** hold one row for each of the {rows} runs (`matrix-runs-*.csv`), the aggregates the matrix workflow published (`matrix-cells-*.csv`), the containers and the versions of the runs, and the benchmark's four files per class. `docker/tests/test_results.py` computes every column of both aggregates from the rows, and compares each file with `experiments/results/SHA256SUMS`; `docker/tests/test_figures.py` draws the figures and this page again and compares the bytes. Both run in `make docker-test`, with no access to CI.

## The Matrix

{chr(10).join(_totals(data, name) for name in frozen.CLASSES)}

{_by_fix(data)}

The cells with a duplicate:

{chr(10).join(line for name in frozen.CLASSES for line in _duplicating(data, name))}

A cell where 0 of {runs} runs hold a duplicate has the Wilson 95% interval {_interval(0, int(runs))}: the runs do not exclude a rate up to its upper bound.

{figures}

## Where the Two Architectures Differ

{differences.draw(data).rstrip()}

## The Benchmark

The time of one `{tool}` call under each fix value, with no fault, at durability `{method['durability']}`: {method['repetitions']} repetitions of {method['calls']} calls. A percentile is the nearest rank, a time that was measured. The last column is a difference of two medians, each over all calls of its fix value, taken before rounding; it is not a median of paired differences, and nothing beyond it is claimed ([docs/testing.md](./docs/testing.md), The Benchmark).

{_benchmark(data)}

{charts}

## What Was Not Measured

- **Other workloads and a live model.** Every run is workload W1 with the scripted model (ADR 0006). The live model of the application was never called in a run of the matrix or of the benchmark.
- **Other faults.** A run has at most one fault, one of {faults}, at its first occurrence. A second crash in one run is no cell of the matrix.
- **A request still in flight.** No fault of the matrix leaves one, so the cells cannot show the difference between the fixes `client` and `both` that ADR 0007 (Section 7) states: `client` alone can then write a second effect. An integration test shows it, not these runs.
- **A rate below the interval's bound.** {runs} runs per cell cannot tell a rate of 0 from a small one (above).
- **The fix's cost elsewhere.** The benchmark times `{tool}` alone: not the email service, not a call after a fault, not the checkpoints, and no durability but `{method['durability']}`.
- **The architectures' speed.** The classes are different machines, shared with other jobs (ADR 0004). Their times are given side by side and are not compared; no time was tested for significance.
- **The Compose launcher.** No run of the matrix or of the benchmark on this page was made under it.

## Every Cell

Matrix `{matrix['name']}`, in the matrix's order. The commit and the image id are cut to {SHORT} digits; they are whole in the first table. A cell's runs are spread over the shards of its class, one container each: the containers are in the next section.

### Class {first}

{_cells(data, "arm64")}

### Class {second}

{_cells(data, "amd64")}

## The Hosts

A run records its host as the container's name, not the machine's, which this page does not give. The kernel is the machine's.

{_containers(data)}
"""


if __name__ == "__main__":
    frozen.run(draw, frozen.ROOT / "RESULTS.md")
