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

    def test_the_guide_gives_the_order_of_the_blocks_as_the_benchmark_rotates_it(self):
        # The benchmark's rule, read as text (see above): repetition r is the fix values
        # rotated left by r, and what ran is written to method.json.
        source = (ROOT / "src" / "eoa" / "harness" / "bench.py").read_text(encoding="utf-8")
        self.assertIn("FIXES[(repetition + position) % len(FIXES)]", source)
        self.assertIn('"order": ran,', source)
        self.assertIn('"bench order: "', source)
        fixes = ("none", "client", "server", "both")
        (item,) = [
            line
            for line in section(self.guide, "The Benchmark").splitlines()
            if line.startswith("- **The order.**")
        ]
        wanted = [
            "repetition {} {}".format(r, ", ".join(f"`{fix}`" for fix in fixes[r:] + fixes[:r]))
            for r in range(4)
        ]
        wanted += [
            "interleaved by repetition",
            "rotated left by r",
            "repetition 4 as repetition 0",
            "one of the four positions twice and each of the three others once",
            "`none` is first twice and `both` is last twice",
            "a multiple of four repetitions",
            "deterministic",
            "`method.json` (`order`",
            "`bench order:`",
            # What the order does not even out, said and not hidden.
            "dedup table grows only under `server` and `both`",
            "the intent log only under `client` and `both`",
        ]
        self.assertEqual(lacking(item, *wanted), [])
        docstring = re.sub(r"\s+", " ", source.split('"""')[1])
        same = "one of the four positions twice and each of the three others once"
        self.assertEqual(lacking(docstring, same), [])

    def test_the_guide_says_how_the_overhead_is_read_from_the_csv(self):
        (item,) = [
            line
            for line in section(self.guide, "The Benchmark").splitlines()
            if line.startswith("- **How H2 is read.**")
        ]
        wanted = (
            "no overhead column",
            "its `p50_ms` minus the `p50_ms` of `none` on the same architecture",
            "a difference of two medians",
            "1000 pooled calls",
            "not a median of paired differences",
            "The first timed call of each repetition is in the sample, 5 of the 1000",
            "by at most 5 places",
            "p99 is the 11th slowest of the 1000 times, so only 10 calls are slower",
            "The `arch` column holds the machine name (`aarch64`, `x86_64`)",
            "`arm64`, `amd64`",
        )
        self.assertEqual(lacking(item, *wanted), [])

    def test_the_guide_says_what_is_inside_the_timed_interval_and_what_is_outside(self):
        (item,) = [
            line
            for line in section(self.guide, "The Benchmark").splitlines()
            if line.startswith("- **What is timed.**")
        ]
        wanted = (
            "Inside the timed interval is the bound tool's call and nothing else",
            "Outside it, under every fix value",
            "the checkpoint writes",
            "the `PUT` that sets the variants",
            "the read of the ledger",
        )
        self.assertEqual(lacking(item, *wanted), [])
        # The clock is read around the tool's call alone, in these three lines of the node.
        source = (ROOT / "src" / "eoa" / "harness" / "bench.py").read_text(encoding="utf-8")
        self.assertIn(
            "        started = clock()\n"
            '        tools.charge(state["run_id"], state["amount_cents"])\n'
            "        times_ns.append(clock() - started)\n",
            source,
        )

    def test_the_guide_names_bench_yml_with_its_input_and_its_artifact(self):
        bench = yaml.safe_load((WORKFLOWS / "bench.yml").read_text(encoding="utf-8"))
        # PyYAML reads the key `on` as True.
        triggers = bench[True]
        inputs = triggers["workflow_dispatch"]["inputs"]
        self.assertEqual(set(triggers), {"pull_request", "workflow_dispatch"})
        self.assertEqual(triggers["pull_request"]["types"], ["labeled"])
        self.assertIn("github.event.label.name == 'bench'", bench["jobs"]["bench"]["if"])
        (upload,) = [
            step
            for step in bench["jobs"]["bench"]["steps"]
            if step.get("uses", "").startswith("actions/upload-artifact@")
        ]
        self.assertEqual(upload["with"]["name"], "bench-${{ env.COMMIT }}-${{ env.ARCH }}")
        # One item of the guide gives the workflow: its file, its two ways in (the label, on
        # both classes at the PR's head, and the dispatch with its input), why a dispatch
        # cannot start it before the release, what it runs and the artifact's name.
        lines = [
            line
            for line in section(self.guide, "The Benchmark").splitlines()
            if "`.github/workflows/bench.yml`" in line
        ]
        self.assertEqual(len(lines), 1)
        wanted = [f"`{name}`" for name in inputs]
        wanted += [f"`{option}`" for option in inputs["class"]["options"]]
        wanted += ["the label `bench`", "on both classes", "at that PR's head"]
        wanted += ["any other label", "only when its file is on the default branch"]
        wanted += ["`allinone bench`", "`bench-<commit>-<architecture>`", "`checked_out`"]
        self.assertEqual(lacking(lines[0], *wanted), [])
        self.assertNotIn("on a dispatch only", self.guide)

    def test_the_tiers_row_of_the_benchmark_in_ci_names_the_label_and_the_dispatch(self):
        rows = [
            line.split("|")
            for line in section(self.guide, "The Tiers").splitlines()
            if "`entrypoint.sh allinone bench`" in line
        ]
        self.assertEqual(len(rows), 1)
        self.assertEqual(lacking(rows[0][4], "the label `bench`", "a dispatch"), [])

    def test_the_checked_copy_is_said_of_the_three_workflows(self):
        # bench.yml takes its archive out of the working container through `checked_out` too
        # (docker/tests/test_workflow.py compares the function's text in the three files).
        lines = [line for line in self.guide.splitlines() if "one shell function" in line]
        self.assertEqual(len(lines), 1)
        wanted = ("in these three workflows", "`checked_out`", "the bench workflow")
        self.assertEqual(lacking(lines[0], *wanted), [])
        self.assertNotIn("two workflows", self.guide)


class AdrCountsTheRoles(unittest.TestCase):
    """ADR 0009 states how many roles the entrypoint takes (amended by ticket 4c.1, #16)."""

    NUMBERS = ("eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen")

    def test_the_latest_count_of_adr_0009_is_the_entrypoints(self):
        entrypoint = (ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
        listed = re.search(r"unknown role '\$\{role\}' \(([a-z, -]+)\)", entrypoint)
        self.assertIsNotNone(listed)
        roles = re.findall(r"[a-z][a-z-]*", listed.group(1))
        cases = re.findall(r"(?m)^  ([a-z][a-z-]*)\)$", entrypoint)
        self.assertEqual(sorted(roles), sorted(cases))
        (path,) = sorted((ROOT / "docs" / "adr").glob("0009-*.md"))
        counts = re.findall(r"takes (\w+) roles", path.read_text(encoding="utf-8"))
        self.assertEqual(counts[-1], self.NUMBERS[len(roles) - 8], roles)
        self.assertIn("bench", roles)
        self.assertIn("`.github/workflows/bench.yml`", path.read_text(encoding="utf-8"))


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
