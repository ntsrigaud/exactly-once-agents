"""Freeze the experiment's results: write the files of this directory from the CI artifacts.

    python3 -I experiments/results/freeze.py <artifacts> [<out>]

`<artifacts>` holds what the CI runs of `SOURCES` published, each artifact in a directory of its
name: `arm64/` and `amd64/` with the ten shards and the `cells.csv` of the full matrix, `bench/`
with the benchmark of both classes. The files written to `<out>` (this directory by default):

- `matrix-cells-<class>.csv`: the aggregate the matrix workflow published, byte for byte.
- `matrix-runs-<class>.csv`: one row per run (`RUN_COLUMNS`), in the order of the matrix.
- `matrix-containers.csv`: one row per shard, and so per container, with its kernel.
- `matrix-versions-<class>.json`: the versions every run of the class recorded, once.
- `bench-<class>/`: the four files of the benchmark, byte for byte.
- `sources.json`: `SOURCES`, where all of it comes from.
- `SHA256SUMS`: the digest of each file above, in the form `sha256sum -c` reads.

It refuses, with `FreezeError` and status 2, whatever would make the rows say something the runs
do not: a run of the matrix that is missing, one the matrix does not have or that is in another
shard than its own, a configuration that is not the matrix's, a second commit or image within a
class, versions that differ between two runs, and a host that is not a container id, since a
machine's own name is never published. It is no check of the aggregates: that is
`docker/tests/test_results.py`, which needs the frozen files alone.

Standard library only, with `eoa` from `src/`.
"""

import csv
import hashlib
import io
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eoa.checker.files import InputError, parse_json, read_object, read_text  # noqa: E402
from eoa.harness import matrix  # noqa: E402
from eoa.services.contract import RunConfig, Verdict  # noqa: E402

CLASSES = ("arm64", "amd64")
# Read from GitHub on 2026-12-27 (`gh run view <run> --json attempt,conclusion,headSha,jobs`):
# every job of the three runs succeeded at its first attempt, so no shard was run again.
SOURCES = {
    "matrix": {
        "name": "full",
        "commit": "f36312e466a1c6565488e852ab1cc1e163025744",
        "workflow": ".github/workflows/matrix.yml",
        "ci_runs": {"arm64": 51881692998, "amd64": 51883138572},
        "attempts": {"arm64": 1, "amd64": 1},
        "failed_shards": {"arm64": 0, "amd64": 0},
    },
    "benchmark": {
        "commit": "8150dd90cf923454b591fa2b0e97df622aecefc5",
        "workflow": ".github/workflows/bench.yml",
        "ci_runs": {"arm64": 51909117895, "amd64": 51909117895},
        "attempts": {"arm64": 1, "amd64": 1},
    },
}
BENCH_FILES = ("bench.csv", "times.csv", "method.json", "versions.json")
RUN_COLUMNS = (
    "class",
    "run_id",
    "workload",
    "durability",
    "fix",
    "fault",
    "seed",
    "duplicates",
    "missing",
    "belief_mismatch",
    "restarts",
    "failed",
    "recovery_ms",
    "run_ms",
    "git_sha",
    "image_id",
    "host",
    "arch",
)
CONTAINER_COLUMNS = ("class", "shard", "host", "arch", "kernel", "launcher", "runs")
# What a class's runs do not share: the container, and the kernel of the machine it ran on.
PER_CONTAINER = ("host", "kernel")
_CONTAINER_ID = re.compile(r"[0-9a-f]{12}")


class FreezeError(Exception):
    """Artifacts that are not the whole result; the message names the run or the file."""


def _flag(value):
    return "true" if value else "false"


def _ms(value):
    return "" if value is None else repr(value)


def _ended_failed(run_dir):
    path = run_dir / "events.jsonl"
    lines = [line for line in read_text(path).splitlines() if line.strip()]
    names = [parse_json(path, line)["event"] for line in lines]
    if not {"run_complete", "run_failed"} & set(names):
        raise FreezeError(f"{path} holds no end of the run")
    return "run_failed" in names


def _one(what, values):
    if len(values) != 1:
        raise FreezeError(f"{what} is not one value over the runs of a class: {sorted(values)}")
    return next(iter(values))


def read_runs(directory, name, commit, of):
    """`(rows, containers, versions)` of class `name`: the runs of the matrix `of` in its shards.

    Every run of `of` must be there, in its own shard, and no other.
    """
    shards = []
    for index in range(1, of.shards + 1):
        shard = f"shard-{index}of{of.shards}"
        shards.append(directory / f"full-{commit}-{name}-{shard}" / shard)
    found = [{path.name: path for path in shard.iterdir() if path.is_dir()} for shard in shards]
    prefix = _one("the prefix", {run.split("-")[0] for runs in found for run in runs})
    configs = of.configs(prefix)
    rows = {}
    containers = []
    shared = {}
    for index, runs in enumerate(found, start=1):
        expected = matrix.Shard(index, of.shards).take(configs)
        differ = sorted(set(runs) ^ {config.run_id for config in expected})
        if differ:
            raise FreezeError(
                f"class {name}, shard {index}/{of.shards}: {len(differ)} runs are missing or not"
                f" the matrix's: {', '.join(differ[:3])}"
            )
        of_shard = set()
        for config in expected:
            run_dir = runs[config.run_id]
            if RunConfig.from_json(read_object(run_dir / "config.json", "a RunConfig")) != config:
                raise FreezeError(f"{run_dir}: its configuration is not the matrix's")
            verdict = Verdict.from_json(read_object(run_dir / "verdict.json", "a verdict"))
            versions = read_object(run_dir / "versions.json", "the run's versions")
            if versions["git_sha"] != commit:
                raise FreezeError(f"{run_dir}: git_sha {versions['git_sha']} is not {commit}")
            if not _CONTAINER_ID.fullmatch(versions["host"]):
                raise FreezeError(f"{run_dir}: its host is not a container id: not published")
            of_shard.add((versions["host"], versions["kernel"]))
            for key, value in versions.items():
                if key not in PER_CONTAINER and shared.setdefault(key, value) != value:
                    raise FreezeError(f"{run_dir}: {key} differs from another run's of the class")
            values = (
                name,
                config.run_id,
                config.workload,
                config.durability,
                config.fix,
                config.fault,
                config.seed,
                verdict.duplicates,
                verdict.missing,
                _flag(verdict.belief_mismatch),
                verdict.restarts,
                _flag(_ended_failed(run_dir)),
                _ms(verdict.recovery_ms),
                _ms(verdict.run_ms),
                versions["git_sha"],
                versions["image_id"],
                versions["host"],
                versions["arch"],
            )
            texts = [str(value) for value in values]
            rows[config.run_id] = dict(zip(RUN_COLUMNS, texts, strict=True))
        host, kernel = _one(f"the container of shard {index}", of_shard)
        values = (name, f"{index}/{of.shards}", host, shared["arch"], kernel, shared["launcher"])
        texts = (*values, str(len(expected)))
        containers.append(dict(zip(CONTAINER_COLUMNS, texts, strict=True)))
    return [rows[config.run_id] for config in configs], containers, shared


def _csv(columns, rows):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8")


def _json(data):
    return (json.dumps(data, indent=2) + "\n").encode("utf-8")


def _benchmark(directory, name):
    """The benchmark's files of class `name`, by their name here; its commit is checked."""
    commit = SOURCES["benchmark"]["commit"]
    executions = sorted((directory / f"bench-{commit}-{name}").iterdir())
    if len(executions) != 1:
        raise FreezeError(f"the benchmark of class {name} is {len(executions)} directories, not 1")
    versions = read_object(executions[0] / "versions.json", "the benchmark's versions")
    if versions["git_sha"] != commit or not _CONTAINER_ID.fullmatch(versions["host"]):
        raise FreezeError(f"{executions[0]}: not commit {commit}, or its host is no container id")
    return {f"bench-{name}/{file}": (executions[0] / file).read_bytes() for file in BENCH_FILES}


def freeze(artifacts):
    """The frozen files, by their path under this directory, from the directory `artifacts`."""
    commit = SOURCES["matrix"]["commit"]
    full = matrix.load(ROOT / "experiments" / "matrix.yaml")[SOURCES["matrix"]["name"]]
    files = {"sources.json": _json(SOURCES)}
    containers = []
    for name in CLASSES:
        rows, of_class, versions = read_runs(artifacts / name, name, commit, full)
        containers.extend(of_class)
        cells = artifacts / name / f"full-{commit}-{name}-cells" / "cells.csv"
        files[f"matrix-cells-{name}.csv"] = cells.read_bytes()
        files[f"matrix-runs-{name}.csv"] = _csv(RUN_COLUMNS, rows)
        files[f"matrix-versions-{name}.json"] = _json(versions)
        files.update(_benchmark(artifacts / "bench", name))
    files["matrix-containers.csv"] = _csv(CONTAINER_COLUMNS, containers)
    sums = [f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n" for name in sorted(files)]
    files["SHA256SUMS"] = "".join(sums).encode("utf-8")
    return files


def main(argv):
    if len(argv) not in (1, 2):
        print("usage: freeze.py <artifacts> [<out>]", file=sys.stderr)
        return 2
    out = Path(argv[1]) if len(argv) == 2 else HERE
    try:
        files = freeze(Path(argv[0]))
    except (FreezeError, InputError, OSError) as error:
        print(f"freeze: {error}", file=sys.stderr)
        return 2
    for name, data in files.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        print(f"{len(data):>8} {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
