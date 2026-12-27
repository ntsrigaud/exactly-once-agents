"""The frozen results of the experiment, `experiments/results/` (ticket 6.1, #18, AC1, AC3, AC4).

A reader with this repository and no access to CI can check the published numbers here: every
column of both aggregates is computed again from the committed rows, one per run, and every
frozen file is compared with its SHA-256. The tests also cover the script that froze the
files, on run directories made here: the CI artifacts it read are not in the repository.

Standard library only: `eoa.checker.stats` and `eoa.harness.matrix` load without the project's
dependencies. `eoa.checker.aggregate` does not (it imports the workload, and so httpx), so the
columns of an aggregate are computed here a second time, from the interval of `stats`.
"""

import csv
import hashlib
import json
import math
import re
import statistics
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "experiments" / "results"
sys.path[:0] = [str(RESULTS), str(ROOT / "src")]

import freeze  # noqa: E402

from eoa.checker.stats import wilson  # noqa: E402
from eoa.harness import matrix  # noqa: E402
from eoa.services.contract import RunConfig, Verdict  # noqa: E402

CLASSES = ("arm64", "amd64")
ARCHES = {"arm64": "aarch64", "amd64": "x86_64"}
FULL = matrix.load(ROOT / "experiments" / "matrix.yaml")["full"]
CONTAINER = re.compile(r"[0-9a-f]{12}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")


def table(path):
    with path.open(encoding="utf-8", newline="") as source:
        return list(csv.DictReader(source))


def runs_of(name):
    return table(RESULTS / f"matrix-runs-{name}.csv")


def cells_of(name):
    return table(RESULTS / f"matrix-cells-{name}.csv")


def label(row):
    return f"{row['durability']}/{row['fix']}/{row['fault']}"


def summary(values):
    if not values:
        return "", ""
    return f"{statistics.median(values):.3f}", f"{max(values):.3f}"


def aggregate(rows):
    """The columns of a cell's row, in the names of ADR 0008, Section 3, from its runs' rows."""
    n = len(rows)
    duplicates = [int(row["duplicates"]) for row in rows]
    counts = {
        "duplicate": sum(count > 0 for count in duplicates),
        "missing": sum(int(row["missing"]) > 0 for row in rows),
        "belief_mismatch": sum(row["belief_mismatch"] == "true" for row in rows),
    }
    cell = {"runs": str(n), "failed_runs": str(sum(row["failed"] == "true" for row in rows))}
    for rate, count in counts.items():
        low, high = wilson(count, n)
        cell[f"{rate}_runs"] = str(count)
        cell[f"{rate}_low"], cell[f"{rate}_high"] = f"{low:.4f}", f"{high:.4f}"
    cell["duplicates"] = str(sum(duplicates))
    cell["duplicates_per_run"] = f"{sum(duplicates) / n:.4f}"
    recovery = [float(row["recovery_ms"]) for row in rows if row["recovery_ms"]]
    cell["recovery_ms_median"], cell["recovery_ms_max"] = summary(recovery)
    cell["run_ms_median"], cell["run_ms_max"] = summary([float(row["run_ms"]) for row in rows])
    return cell


class FrozenRunsTest(unittest.TestCase):
    """AC1 and AC4: the aggregates are committed, and the rows they are made of."""

    def test_every_run_of_the_matrix_has_one_row_on_each_class(self):
        expected = [cell.label for cell in FULL.cells for _ in range(FULL.runs)]
        self.assertEqual(len(expected), 2160)
        for name in CLASSES:
            with self.subTest(name):
                rows = runs_of(name)
                self.assertEqual([label(row) for row in rows], expected)
                self.assertEqual({row["class"] for row in rows}, {name})
                self.assertEqual({row["arch"] for row in rows}, {ARCHES[name]})
                prefix = rows[0]["run_id"].split("-")[0]
                ids = [config.run_id for config in FULL.configs(prefix)]
                self.assertEqual([row["run_id"] for row in rows], ids)

    def test_every_column_of_both_aggregates_follows_from_the_rows(self):
        for name in CLASSES:
            cells = {}
            for row in runs_of(name):
                cells.setdefault(label(row), []).append(row)
            frozen = cells_of(name)
            self.assertEqual([label(row) for row in frozen], [each.label for each in FULL.cells])
            for row in frozen:
                with self.subTest(name, cell=label(row)):
                    axes = {key: row[key] for key in ("workload", "durability", "fix", "fault")}
                    self.assertEqual({**axes, **aggregate(cells[label(row)])}, row)
                    self.assertEqual(axes["workload"], "w1")
                    self.assertEqual(row["runs"], str(FULL.runs))

    def test_each_run_names_the_commit_the_image_and_the_container(self):
        sources = json.loads((RESULTS / "sources.json").read_text(encoding="utf-8"))
        for name in CLASSES:
            rows = runs_of(name)
            commit = sources["matrix"]["commit"]
            self.assertEqual({row["git_sha"] for row in rows}, {commit})
            images = {row["image_id"] for row in rows}
            self.assertEqual(len(images), 1)
            self.assertRegex(images.pop(), IMAGE_ID)
            for row in rows:
                self.assertRegex(row["host"], rf"^{CONTAINER.pattern}$")

    def test_the_containers_are_those_of_the_rows_one_per_shard(self):
        containers = table(RESULTS / "matrix-containers.csv")
        for name in CLASSES:
            of_class = [row for row in containers if row["class"] == name]
            shards = [f"{index}/{FULL.shards}" for index in range(1, FULL.shards + 1)]
            self.assertEqual([row["shard"] for row in of_class], shards)
            counted = {}
            for row in runs_of(name):
                counted[row["host"]] = counted.get(row["host"], 0) + 1
            self.assertEqual({row["host"]: int(row["runs"]) for row in of_class}, counted)

    def test_the_benchmark_of_both_classes_is_whole(self):
        # bench.csv again from the raw times, by the method method.json states.
        for name in CLASSES:
            directory = RESULTS / f"bench-{name}"
            method = json.loads((directory / "method.json").read_text(encoding="utf-8"))
            self.assertEqual(method["percentile"], "nearest-rank")
            times = {}
            for row in table(directory / "times.csv"):
                times.setdefault((row["fix"], row["arch"]), []).append(row["ms"])
            self.assertEqual([fix for fix, _ in times], method["fixes"])
            rows = []
            for (fix, arch), texts in times.items():
                ordered = sorted(texts, key=float)
                self.assertEqual(len(ordered), method["calls"] * method["repetitions"])
                p50, p99 = (ordered[math.ceil(p * len(ordered) / 100) - 1] for p in (50, 99))
                count = str(len(ordered))
                rows.append({"fix": fix, "arch": arch, "count": count, "p50_ms": p50, "p99_ms": p99})
            self.assertEqual(table(directory / "bench.csv"), rows)
            versions = json.loads((directory / "versions.json").read_text(encoding="utf-8"))
            self.assertEqual(versions["arch"], ARCHES[name])

    def test_the_sha256_list_covers_every_frozen_file(self):
        listed = {}
        for line in (RESULTS / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            digest, name = line.split("  ", 1)
            listed[name] = digest
        found = {
            path.relative_to(RESULTS).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in RESULTS.rglob("*")
            if path.is_file() and path.suffix not in (".py", ".pyc") and path.name != "SHA256SUMS"
        }
        self.assertEqual(listed, found)
        self.assertEqual(len(listed), 16)

    def test_no_frozen_file_names_a_machine_a_user_or_an_address(self):
        for path in sorted(RESULTS.rglob("*")):
            if path.suffix not in (".csv", ".json"):
                continue
            text = path.read_text(encoding="utf-8").replace("python:3.12-slim@sha256:", "")
            with self.subTest(path.name):
                self.assertNotRegex(text, r"/home/|/Users/|[A-Za-z0-9._]@|https?://")
                self.assertNotRegex(text, r"\b(?:10|127|172|192)\.\d+\.\d+\.\d+\b")
        for name in CLASSES:
            versions = json.loads((RESULTS / f"bench-{name}" / "versions.json").read_text())
            self.assertRegex(versions["host"], rf"^{CONTAINER.pattern}$")
            shared = json.loads((RESULTS / f"matrix-versions-{name}.json").read_text())
            self.assertNotIn("host", shared)

    def test_the_sources_name_the_ci_runs_and_that_none_was_run_again(self):
        sources = json.loads((RESULTS / "sources.json").read_text(encoding="utf-8"))
        self.assertEqual(sources["matrix"]["ci_runs"], {"arm64": 51881692998, "amd64": 51883138572})
        self.assertTrue(sources["matrix"]["commit"].startswith("f36312e"))
        self.assertEqual(sources["benchmark"]["ci_runs"], {"arm64": 51909117895, "amd64": 51909117895})
        self.assertTrue(sources["benchmark"]["commit"].startswith("8150dd9"))
        # AC1: a shard that failed would have been run again, as a second attempt.
        self.assertEqual(sources["matrix"]["attempts"], {"arm64": 1, "amd64": 1})
        self.assertEqual(sources["matrix"]["failed_shards"], {"arm64": 0, "amd64": 0})


class ResultsPageTest(unittest.TestCase):
    """AC3: RESULTS.md lists every cell with its runs, its commit, its image id and its host."""

    @classmethod
    def setUpClass(cls):
        cls.page = (ROOT / "RESULTS.md").read_text(encoding="utf-8")

    def rows(self, name):
        section = self.page.split(f"### Class {name} ", 1)[1].split("\n#", 1)[0]
        lines = [line for line in section.splitlines() if line.startswith("|")]
        head, _, *body = ([cell.strip(" `") for cell in line.split("|")[1:-1]] for line in lines)
        return [dict(zip(head, row, strict=True)) for row in body]

    def test_every_cell_is_listed_with_its_runs_commit_image_and_host(self):
        for name in CLASSES:
            runs = runs_of(name)
            listed = self.rows(name)
            self.assertEqual([row["Cell"] for row in listed], [each.label for each in FULL.cells])
            for row, cell in zip(listed, cells_of(name), strict=True):
                with self.subTest(name, cell=row["Cell"]):
                    of_cell = [run for run in runs if label(run) == row["Cell"]]
                    self.assertEqual(row["Runs"], cell["runs"])
                    self.assertEqual(row["Runs with a duplicate"], cell["duplicate_runs"])
                    self.assertTrue(of_cell[0]["git_sha"].startswith(row["Commit"]))
                    image = of_cell[0]["image_id"].removeprefix("sha256:")
                    self.assertTrue(image.startswith(row["Image id"]))
                    hosts = len({run["host"] for run in of_cell})
                    self.assertEqual(row["Host"], f"{hosts} containers of `{name}`".strip("`"))

    def test_the_whole_commit_image_id_and_every_container_are_on_the_page(self):
        for name in CLASSES:
            runs = runs_of(name)
            for column in ("git_sha", "image_id", "host"):
                for value in {run[column] for run in runs}:
                    self.assertIn(value, self.page)
        for row in table(RESULTS / "matrix-containers.csv"):
            self.assertIn(row["kernel"], self.page)

    def test_the_page_says_what_the_image_id_and_the_host_are(self):
        self.assertIn("not a registry digest", self.page)
        self.assertIn("the container's name, not the machine's", self.page)
        self.assertNotIn("image digest", self.page.lower().replace("base image digest", ""))

    def test_the_page_names_its_sources_and_what_was_not_measured(self):
        for run in ("51881692998", "51883138572", "51909117895"):
            self.assertIn(run, self.page)
        self.assertIn("\n## What Was Not Measured\n", self.page)
        self.assertIn("\n## Where the Two Architectures Differ\n", self.page)


SMALL = matrix.Matrix(name="small", runs=2, shards=2, cells=(matrix.Cell("exit", "none", "T4"),))
PREFIX = "20260101T000000Z"
COMMIT = "a" * 40


def plant(directory, config, host="0123456789ab", verdict=None, end="run_complete", **changed):
    """One run directory, as the harness leaves it, of what freeze.py reads."""
    run = directory / config.run_id
    run.mkdir(parents=True)
    versions = {"python": "3.12", "launcher": "l", "host": host, "arch": "aarch64", "kernel": "k"}
    versions.update(git_sha=COMMIT, image_id="sha256:" + "b" * 64)
    versions.update(changed)
    judged = verdict or Verdict(1, 0, True, 1, 700.5, 1400.25)
    events = [{"ts": "x", "run_id": config.run_id, "event": name} for name in ("run_start", end)]
    files = {
        "config.json": json.dumps(config.to_json()),
        "versions.json": json.dumps(versions),
        "verdict.json": json.dumps(judged.to_json()),
        "events.jsonl": "".join(json.dumps(event) + "\n" for event in events),
    }
    for name, text in files.items():
        (run / name).write_text(text, encoding="utf-8")
    return run


class FreezeTest(unittest.TestCase):
    """AC4: the rows are the runs' own, and a run that is missing or foreign stops the script."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.configs = SMALL.configs(PREFIX)

    def shard(self, index):
        name = f"full-{COMMIT}-arm64-shard-{index}of2"
        return self.root / name / f"shard-{index}of2"

    def read(self):
        return freeze.read_runs(self.root, "arm64", COMMIT, SMALL)

    def test_a_row_holds_the_verdict_and_the_versions_of_its_run(self):
        plant(self.shard(1), self.configs[0])
        clean = Verdict(0, 0, False, 0, None, 800.0)
        plant(self.shard(2), self.configs[1], "ba9876543210", clean, end="run_failed")
        rows, containers, versions = self.read()
        self.assertEqual([row["run_id"] for row in rows], [run.run_id for run in self.configs])
        self.assertEqual(tuple(rows[0]), freeze.RUN_COLUMNS)
        first = {"class": "arm64", "fault": "T4", "seed": "0", "duplicates": "1", "missing": "0"}
        first.update(belief_mismatch="true", restarts="1", failed="false", recovery_ms="700.5")
        first.update(run_ms="1400.25", git_sha=COMMIT, host="0123456789ab", arch="aarch64")
        self.assertEqual({name: rows[0][name] for name in first}, first)
        self.assertEqual((rows[1]["recovery_ms"], rows[1]["failed"]), ("", "true"))
        self.assertEqual([row["shard"] for row in containers], ["1/2", "2/2"])
        self.assertEqual([row["host"] for row in containers], ["0123456789ab", "ba9876543210"])
        self.assertEqual([row["runs"] for row in containers], ["1", "1"])
        self.assertNotIn("host", versions)
        self.assertEqual(versions["python"], "3.12")

    def refused(self, reason):
        with self.assertRaisesRegex(freeze.FreezeError, reason):
            self.read()

    def test_a_run_that_is_not_there_is_refused(self):
        plant(self.shard(1), self.configs[0])
        self.shard(2).mkdir(parents=True)
        self.refused(self.configs[1].run_id)

    def test_a_run_of_another_commit_is_refused(self):
        plant(self.shard(1), self.configs[0])
        plant(self.shard(2), self.configs[1], git_sha="c" * 40)
        self.refused("git_sha")

    def test_two_images_in_one_class_are_refused(self):
        plant(self.shard(1), self.configs[0])
        plant(self.shard(2), self.configs[1], image_id="sha256:" + "d" * 64)
        self.refused("image_id")

    def test_a_host_that_is_no_container_id_is_refused(self):
        plant(self.shard(1), self.configs[0])
        plant(self.shard(2), self.configs[1], "my-laptop")
        self.refused("container id")

    def test_a_configuration_that_is_not_the_matrix_s_is_refused(self):
        plant(self.shard(1), self.configs[0])
        foreign = RunConfig.from_json({**self.configs[1].to_json(), "fault": "T5"})
        plant(self.shard(2), foreign)
        self.refused("configuration")


if __name__ == "__main__":
    unittest.main()
