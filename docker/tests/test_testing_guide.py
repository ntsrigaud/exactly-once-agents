"""docs/testing.md against what it describes: the Makefile's targets, the configured gates of
.agents/config.json, the two CI entry points of the matrix, and the unit tier's file names
(ticket 4a.8, #96, AC1). The ADRs that describe CI name the same two entry points (AC2).

The guide is prose, so only what a reader acts on is pinned: a `make <target>` it cites exists,
a configured command is the one the config holds, and a workflow step or input it names is one
the workflow has.
"""

import json
import re
import unittest
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs" / "testing.md"
WORKFLOWS = ROOT / ".github" / "workflows"

CODE_SPAN = re.compile(r"`([^`\n]+)`")
CITED = re.compile(r"\bmake ([a-z][a-z0-9-]*)")
# A rule line: its targets, then a colon that opens neither `:=` nor a target-specific variable.
RULE = re.compile(r"^([a-z][a-z0-9-]*(?: [a-z][a-z0-9-]*)*):(?!=)(?![^\n]*=)", re.MULTILINE)

CONFIGURED = ("lint_command", "test_command", "coverage_command", "integration_test_command")


def cited_targets(text):
    """The targets of every `make <target>` inside a code span of `text`."""
    return {target for span in CODE_SPAN.findall(text) for target in CITED.findall(span)}


def makefile_targets(makefile):
    """The targets the rules of `makefile` define."""
    return {target for rule in RULE.findall(makefile) for target in rule.split()}


def section(text, heading):
    """The body of the `## <heading>` section of `text`."""
    parts = text.split(f"## {heading}\n")
    assert len(parts) == 2, f"no one section '## {heading}'"
    return parts[1].split("\n## ")[0]


def lacking(text, *wanted):
    """Those of `wanted` that `text` does not hold: a short failure, never the whole document."""
    return [each for each in wanted if each not in text]


def smoke_step_name():
    workflow = yaml.safe_load((WORKFLOWS / "eoa-ci.yml").read_text(encoding="utf-8"))
    (step,) = [step for step in workflow["jobs"]["image"]["steps"] if step.get("id") == "smoke"]
    return step["name"]


class CitedTargets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guide = GUIDE.read_text(encoding="utf-8")
        cls.targets = makefile_targets((ROOT / "Makefile").read_text(encoding="utf-8"))

    def test_every_target_the_guide_cites_is_a_target_of_the_makefile(self):
        cited = cited_targets(self.guide)
        self.assertGreaterEqual(len(cited), 10, cited)
        self.assertEqual(cited - self.targets, set(), "docs/testing.md cites a missing target")

    def test_a_cited_target_the_makefile_lacks_is_found(self):
        text = "Run `make no-such-target`, then `time make gate-lint | tail -n 5`; make believe."
        self.assertEqual(cited_targets(text), {"no-such-target", "gate-lint"})
        self.assertEqual(cited_targets(text) - self.targets, {"no-such-target"})

    def test_only_a_rule_defines_a_target(self):
        makefile = "A := b\nfirst second: VALUE = 1\nthird: first\n\techo\nfourth fifth:\n"
        self.assertEqual(makefile_targets(makefile), {"third", "fourth", "fifth"})

    def test_the_guide_cites_the_gates_and_the_matrix_targets(self):
        wanted = {"gate-lint", "gate-test", "coverage", "docker-test", "matrix", "cell"}
        self.assertEqual(wanted - cited_targets(self.guide), set())


class ConfiguredGates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guide = GUIDE.read_text(encoding="utf-8")
        cls.config = json.loads((ROOT / ".agents" / "config.json").read_text(encoding="utf-8"))

    def test_the_guide_gives_each_configured_command_as_the_config_holds_it(self):
        # One table row per key, `| `<key>` | `<command>` | ...`: a command that changes in the
        # config and not in the guide fails here.
        for key in CONFIGURED:
            with self.subTest(key=key):
                row = rf"^\| `{key}` \| `{re.escape(self.config[key])}` \|"
                self.assertIsNotNone(re.search(row, self.guide, re.M), row)

    def test_the_guide_names_the_static_checks_beside_the_configured_gates(self):
        # `make docker-test` is no configured gate: the guide says so where it lists them.
        gates = section(self.guide, "The Configured Gates")
        self.assertEqual(lacking(gates, "`make docker-test`", "`review_commands`"), [])


class MatrixEntries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guide = GUIDE.read_text(encoding="utf-8")
        cls.matrix = yaml.safe_load((WORKFLOWS / "matrix.yml").read_text(encoding="utf-8"))

    def test_the_tiers_table_has_a_row_whose_local_commands_are_matrix_and_cell(self):
        rows = [line.split("|") for line in section(self.guide, "The Tiers").splitlines()]
        local = [cited_targets(row[3]) for row in rows if len(row) > 4]
        self.assertIn({"matrix", "cell"}, local)

    def test_the_guide_names_the_smoke_matrix_step_of_eoa_ci(self):
        wanted = (f'"{smoke_step_name()}"', "`allinone matrix smoke`")
        self.assertEqual(lacking(self.guide, *wanted), [])

    def test_the_guide_names_matrix_yml_with_its_inputs_and_its_label(self):
        # PyYAML reads the key `on` as True.
        triggers = self.matrix[True]
        inputs = triggers["workflow_dispatch"]["inputs"]
        self.assertEqual(set(inputs), {"class", "matrix", "shards"})
        self.assertEqual(triggers["pull_request"]["types"], ["labeled"])
        self.assertIn("github.event.label.name == 'matrix'", self.matrix["jobs"]["build"]["if"])
        # One line of the guide gives both ways in: the dispatch with its inputs, and the label.
        lines = [line for line in self.guide.splitlines() if "`workflow_dispatch`" in line]
        self.assertEqual(len(lines), 1, "one line of docs/testing.md names `workflow_dispatch`")
        wanted = [f"`{name}`" for name in inputs]
        wanted += ["`.github/workflows/matrix.yml`", "the label `matrix`"]
        self.assertEqual(lacking(lines[0], *wanted), [])


class BenchEntries(unittest.TestCase):
    """The guide names `make bench` and the bench workflow, what they measure and where the
    output goes (ticket 4c.1, #16, AC5)."""

    @classmethod
    def setUpClass(cls):
        cls.guide = GUIDE.read_text(encoding="utf-8")

    def test_the_tiers_table_has_a_row_whose_local_command_is_bench(self):
        rows = [line.split("|") for line in section(self.guide, "The Tiers").splitlines()]
        local = [cited_targets(row[3]) for row in rows if len(row) > 4]
        self.assertIn({"bench"}, local)

    def test_the_guide_says_what_the_benchmark_measures_and_where_its_output_goes(self):
        wanted = (
            "`make bench`",
            "`payments.charge`",
            "`none`, `client`, `server` and `both`",
            "5 repetitions of 200 calls",
            "`eoa.runtime.worker.bind_tools`",
            "`experiments/bench/<prefix>/`",
            "`bench.csv`",
            "`times.csv`",
            "`method.json`",
            "`versions.json`",
            "nearest rank",
            "`p50_ms`",
            "`p99_ms`",
            "A prefix is used once",
        )
        self.assertEqual(lacking(section(self.guide, "The Benchmark"), *wanted), [])

    def test_the_file_names_and_columns_the_guide_gives_are_the_benchmarks(self):
        # The names are constants of src/eoa/harness/bench.py, read as text: this suite runs
        # on a host without the package's dependencies.
        source = (ROOT / "src" / "eoa" / "harness" / "bench.py").read_text(encoding="utf-8")
        for constant in (
            'CSV_COLUMNS = ("fix", "arch", "count", "p50_ms", "p99_ms")',
            'METHOD = "nearest-rank"',
            'BENCH_ROOT = "experiments/bench"',
            "CALLS = 200",
            "REPETITIONS = 5",
        ):
            with self.subTest(constant=constant):
                self.assertIn(f"\n{constant}\n", source)


class UnitTestFileNames(unittest.TestCase):
    """The rule the guide states: one basename per test file across a suite."""

    def test_no_two_test_files_of_a_suite_share_a_basename(self):
        for suite in ("tests/unit", "tests/property"):
            root = ROOT / suite
            if not root.is_dir():
                continue
            with self.subTest(suite=suite):
                # The premise of the rule: no package files, so a module is named by its
                # basename alone.
                self.assertEqual(sorted(root.rglob("__init__.py")), [])
                names = Counter(path.name for path in root.rglob("test_*.py"))
                self.assertEqual({name: n for name, n in names.items() if n > 1}, {})

    def test_the_guide_states_the_rule(self):
        guide = GUIDE.read_text(encoding="utf-8")
        self.assertEqual(lacking(guide, "unique basename", "`__init__.py`"), [])


class AdrsNameTheCiEntryPoints(unittest.TestCase):
    """ADRs 0005, 0009 and 0011 describe what CI runs: each names the matrix's entry points."""

    def test_each_adr_names_the_smoke_matrix_step_and_matrix_yml(self):
        for number in ("0005", "0009", "0011"):
            (path,) = sorted((ROOT / "docs" / "adr").glob(f"{number}-*.md"))
            text = path.read_text(encoding="utf-8")
            with self.subTest(adr=path.name):
                wanted = (f'"{smoke_step_name()}"', "`.github/workflows/matrix.yml`")
                self.assertEqual(lacking(text, *wanted), [])


if __name__ == "__main__":
    unittest.main()
