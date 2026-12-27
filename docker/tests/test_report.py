"""The report, `docs/report/` (ticket 6.3, #217).

The PDF itself is built by `docs/report/build.sh`, which needs Docker and the network; no test
builds it. What is held here is what a reader could not see in the PDF: the tools are pinned,
every section is there, every reference is the one that was checked, and every number of the
evaluation is computed again from the frozen files of `experiments/results/`.

Standard library only, as the other tests of this directory are.
"""

import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "docs" / "report"
FIGURES = ROOT / "experiments" / "figures"
sys.path[:0] = [str(FIGURES), str(ROOT / "src")]

import frozen  # noqa: E402

from eoa.checker.stats import wilson  # noqa: E402
from eoa.services.contract import DURABILITIES, FAULTS, FIXES  # noqa: E402

CLASSES = frozen.CLASSES
PLACEHOLDER = "[AUTHOR NAME AND STUDENT NUMBER: TO BE FILLED IN]"
WAITS = "This section waits for the application"

# The sections in their order. False: a heading only, which says that ticket 7.2 (#20) writes it.
SECTIONS = {
    "Introduction": False,
    "Background": True,
    "Problem and Research Questions": True,
    "Coverage of the Project Proposal": True,
    "Harness and Docker Design": True,
    "The Fix": True,
    "Evaluation": True,
    "The Application": False,
    "Related Work": True,
    "Threats to Validity of the Experiment": True,
    "Limits of the Whole": False,
    "Conclusion": False,
}

# The references as checked on 2026-12-27: key, full title, where it is found.
REFERENCES = {
    "li2026exactlyonce": (
        "Where Does Exactly-Once Live? Model, Harness, and Tool-Contract Effects on Duplicate"
        " Side Effects in LLM Agents",
        "2609.29095",
    ),
    "balakrishnan2026logact": (
        "LogAct: Enabling Agentic Reliability via Shared Logs",
        "2604.07988",
    ),
    "mohammadi2026atomix": (
        "Atomix: Timely, Transactional Tool Use for Reliable Agentic Workflows",
        "2602.14849",
    ),
    "mansoor2026verified": (
        "Verified Tool Calls Improve LLM Agent Reliability Under Non-Atomic Failures",
        "2608.02645",
    ),
    "xu2026caplease": (
        "Beyond Single-Use Tokens: Durable Authorization State for Replay-Resistant LLM Agent"
        " Actions",
        "2608.01710",
    ),
    "zheng2026acrfence": (
        "ACRFence: Preventing Semantic Rollback Attacks in Agent Checkpoint-Restore",
        "2603.20625",
    ),
    "kingsbury2020elle": (
        "Elle: Inferring Isolation Anomalies from Experimental Observations",
        "10.14778/3430915.3430918",
    ),
    "garciamolina1987sagas": ("Sagas", "10.1145/38713.38742"),
    "saltzer1984endtoend": ("End-to-End Arguments in System Design", "10.1145/357401.357402"),
    "wilson1927probable": (
        "Probable Inference, the Law of Succession, and Statistical Inference",
        "10.1080/01621459.1927.10502953",
    ),
    "langgraph-checkpointers": (
        "Checkpointers",
        "https://docs.langchain.com/oss/python/langgraph/checkpointers",
    ),
    "langgraph-faulttolerance": (
        "Fault tolerance",
        "https://docs.langchain.com/oss/python/langgraph/fault-tolerance",
    ),
    "stripe-idempotent": (
        "Idempotent requests",
        "https://docs.stripe.com/api/idempotent_requests",
    ),
    "ietf-idempotency-key-09": (
        "The Idempotency-Key HTTP Header Field",
        "draft-ietf-httpapi-idempotency-key-header-09",
    ),
    "coulouris2012distributed": (
        "Distributed Systems: Concepts and Design",
        "9780132143011",
    ),
    "mcp-2026-07-28": (
        "Model Context Protocol Specification, version 2026-07-28: Key Changes",
        "https://modelcontextprotocol.io/specification/2026-07-28/changelog",
    ),
}
# Numbers the evaluation may hold that are no result: what the hypotheses registered, and the
# confidence level of the interval.
REGISTERED = {"10", "100", "95"}
NUMBER = re.compile(r"(?<![\w.,\\{-])[+-]?\d+(?:[.,]\d+)*(?![\w-])")


def read(name):
    return (REPORT / name).read_text(encoding="utf-8")


def sections(text):
    """The body of each section of the first level, by its title."""
    parts = re.split(r"^# (.+?)(?: \{.*\})?$", text, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def table(text, label):
    """The rows of the table whose caption holds `\\label{tab:<label>}`, as lists of cells."""
    lines = text.splitlines()
    at = next(i for i, line in enumerate(lines) if rf"\label{{tab:{label}}}" in line)
    rows = []
    for line in reversed(lines[: at - 1]):
        if not line.startswith("|"):
            break
        rows.append([cell.strip(" `") for cell in line.strip("|").split("|")])
    rows.reverse()
    return [rows[0], *rows[2:]]


def median(values):
    """The nearest rank, as the benchmark's own percentile (`method.json`)."""
    return sorted(values)[math.ceil(len(values) / 2) - 1]


class Expected:
    """What the evaluation may say, computed from the frozen files."""

    def __init__(self):
        self.data = frozen.load()
        self.bench = {name: {row["fix"]: row for row in self.data.bench[name]} for name in CLASSES}
        self.blocks = {}
        for name in CLASSES:
            for row in frozen._rows(f"bench-{name}/times.csv"):
                key = (name, row["fix"], int(row["repetition"]))
                self.blocks.setdefault(key, []).append(Decimal(row["ms"]))

    def p50(self, name, fix):
        return Decimal(self.bench[name][fix]["p50_ms"])

    def by_fix(self):
        head = ["Fix", "Cells", "Runs per class"]
        rows = [[*head, *(f"With a duplicate, {name}" for name in CLASSES)]]
        for fix in FIXES:
            cells = {
                name: [cell for cell in self.data.cells[name] if cell["fix"] == fix]
                for name in CLASSES
            }
            runs = {sum(int(cell["runs"]) for cell in cells[name]) for name in CLASSES}
            counts = [sum(int(c["duplicate_runs"]) for c in cells[name]) for name in CLASSES]
            rows.append([fix, str(len(cells["arm64"])), str(runs.pop()), *map(str, counts)])
        return rows

    def without_a_fix(self):
        rows = [["Durability", *("No fault" if fault == "none" else fault for fault in FAULTS)]]
        for durability in DURABILITIES:
            row = [durability]
            for fault in FAULTS:
                found = {
                    f"{cell['duplicate_runs']} of {cell['runs']}"
                    for name in CLASSES
                    for cell in self.data.cells[name]
                    if (cell["durability"], cell["fix"], cell["fault"])
                    == (durability, "none", fault)
                }
                assert len(found) == 1, "the classes differ: the table needs a column for each"
                row.append(found.pop())
            rows.append(row)
        return rows

    def benchmark(self):
        """Class, fix, p50, p99, p50 minus that of `none` (with a sign and without), p50 over it."""
        rows = []
        for name in CLASSES:
            none = self.p50(name, "none")
            for fix in FIXES:
                p50, p99 = self.p50(name, fix), Decimal(self.bench[name][fix]["p99_ms"])
                more = [f"{p50 - none:+.3f}", f"{p50 - none:.3f}", f"{p50 / none:.2f}"]
                rows.append([name, fix, f"{p50:.3f}", f"{p99:.3f}", *more])
        return rows

    def repetitions(self):
        count = self.data.method["arm64"]["repetitions"]
        rows = [["Class", *map(str, range(count))]]
        for name in CLASSES:
            row = [name]
            for index in range(count):
                both, none = (median(self.blocks[name, fix, index]) for fix in ("both", "none"))
                row.append(f"{both - none:+.3f}")
            rows.append(row)
        return rows

    def numbers(self):
        """Every number the text of the evaluation may hold, beside those of its tables."""
        found = set(REGISTERED)
        for rows in (self.by_fix(), self.without_a_fix(), self.benchmark(), self.repetitions()):
            for row in rows:
                for cell in row:
                    found.update(NUMBER.findall(cell))
        cells = self.data.cells["arm64"]
        runs = int(frozen.one("the runs per cell", (cell["runs"] for cell in cells)))
        rows = [len(self.data.runs[name]) for name in CLASSES]
        found.update(map(str, (len(cells), runs, *rows, sum(rows))))
        for name in CLASSES:
            of_class = self.data.cells[name]
            found.update(
                str(sum(int(cell[column]) for cell in of_class)) for column in frozen.COUNT_COLUMNS
            )
            recovery = [
                Decimal(c["recovery_ms_median"]) for c in of_class if c["recovery_ms_median"]
            ]
            found.update(f"{value:.3f}" for value in (min(recovery), max(recovery)))
            found.update(
                f"{median(self.blocks[name, fix, index]):.3f}"
                for fix in FIXES
                for index in range(self.data.method[name]["repetitions"])
            )
        for count in (0, runs):
            found.update(f"{bound:.4f}" for bound in wilson(count, runs))
        method = self.data.method["arm64"]
        found.update((str(method["repetitions"]), str(method["calls"])))
        found.add(self.bench["arm64"]["none"]["count"])
        found.add(f"{self.p50('amd64', 'none') / self.p50('arm64', 'none'):.1f}")
        return found


def foreign(text, allowed):
    """The numbers of the evaluation's text that are not among `allowed`."""
    body = sections(text)["Evaluation"]
    body = re.sub(r"!\[(.*?)\]\([^)]*\)(?:\{width=\d+%\})?", r"\1", body)
    body = re.sub(r"\[@[^\]]*\]|ADR \d{4}|\\(?:ref|label)\{[^}]*\}", "", body)
    return sorted({number for number in NUMBER.findall(body) if number not in allowed})


class BuildTest(unittest.TestCase):
    """AC1: one command, pinned tools, the figures as they are frozen."""

    def test_the_environment_pins_each_tool_to_one_version_of_conda_forge(self):
        text = (ROOT / "environment.yml").read_text(encoding="utf-8")
        channels = re.search(r"^channels:\n((?: +- .*\n)+)", text, re.M).group(1)
        self.assertEqual(re.findall(r"- (\S+)", channels), ["conda-forge", "nodefaults"])
        pins = text.split("dependencies:\n", 1)[1]
        self.assertEqual(
            dict(re.findall(r"^ +- ([\w-]+)=([\d.]+)$", pins, re.M)),
            {
                "pandoc": "3.11",
                "tectonic": "0.17.0",
                "librsvg": "2.62.4",
                "font-ttf-dejavu": "2.37",
            },
        )

    def test_the_build_uses_that_environment_on_a_base_pinned_by_digest(self):
        dockerfile = read("Dockerfile")
        bases = re.findall(r"^FROM (\S+)", dockerfile, re.M)
        self.assertRegex(bases[0], r"^docker\.io/mambaorg/micromamba:\S+@sha256:[0-9a-f]{64}$")
        self.assertEqual(bases[-1], "scratch")
        self.assertIn("COPY environment.yml ", dockerfile)
        self.assertIn("COPY experiments/figures/*.svg ", dockerfile)

    def test_content_that_runs_off_a_page_fails_the_build(self):
        # TeX only warns, and the lost lines are missed by who reads the PDF: it happened here.
        dockerfile = read("Dockerfile")
        self.assertRegex(dockerfile, r"if grep -F 'Overfull \\vbox' [^;]+; then[^;]+; \\\n +exit 1")
        self.assertIn('SHELL ["/bin/bash", "-euo", "pipefail", "-c"]', dockerfile)

    def test_a_warning_of_pandoc_fails_the_build(self):
        # A figure rsvg-convert cannot turn into PDF and an unknown citation are only warnings.
        options = (ROOT / "tools" / "pandoc" / "report.yaml").read_text(encoding="utf-8")
        self.assertIn("fail-if-warnings: true", options)
        self.assertIn("pdf-engine: tectonic", options)

    def test_the_output_is_a_local_file_that_git_ignores_and_leaves_no_image(self):
        script = read("build.sh")
        self.assertIn("docker buildx build", script)
        self.assertIn("--output type=local,dest=", script)
        self.assertNotRegex(script, r"docker (?:run|create|build |image)|--load|--tag| -t ")
        self.assertIn("out/", read(".gitignore").splitlines())
        self.assertIn("docs/report/build.sh", read("README.md"))

    def test_the_report_shows_every_figure_of_the_frozen_results(self):
        shown = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", read("report.md"))
        found = [(REPORT / target).resolve() for target in shown]
        self.assertEqual(sorted(found), sorted(FIGURES.glob("*.svg")))

    def build(self, report):
        """`build.sh` on a copy that holds `report`, with a docker that only succeeds."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        copy = Path(directory.name) / "docs" / "report"
        copy.mkdir(parents=True)
        shutil.copy(REPORT / "build.sh", copy)
        (copy / "report.md").write_text(report, encoding="utf-8")
        fake = Path(directory.name) / "bin" / "docker"
        fake.parent.mkdir()
        fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake.chmod(0o755)
        env = {**os.environ, "PATH": f"{fake.parent}{os.pathsep}{os.environ['PATH']}"}
        command = ["bash", str(copy / "build.sh")]
        return subprocess.run(command, capture_output=True, text=True, check=False, env=env)

    def test_the_build_warns_while_the_author_is_not_filled_in(self):
        report = read("report.md")
        done = self.build(f"---\nauthor: '{PLACEHOLDER}'\n---\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("WARNING", done.stderr)
        self.assertIn("author", done.stderr)
        done = self.build(report.replace(PLACEHOLDER, "A. Student (000000000)"))
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_the_title_page_names_the_course(self):
        head = read("report.md").split("\n---\n", 1)[0]
        for words in ("CSIE52400/CSIE71900/CSIEM0140", "Distributed Systems"):
            self.assertIn(words, head)
        self.assertIn("National Dong Hwa University", head)


class SectionsTest(unittest.TestCase):
    """AC2: what is written, and what waits for the shop."""

    def test_the_sections_are_there_in_their_order(self):
        self.assertEqual(list(sections(read("report.md"))), [*SECTIONS, "References"])

    def test_a_section_is_written_or_says_that_it_waits(self):
        found = sections(read("report.md"))
        for title, written in SECTIONS.items():
            with self.subTest(title):
                if written:
                    self.assertGreater(len(found[title].split()), 150)
                    self.assertNotIn(WAITS, found[title])
                else:
                    self.assertIn(WAITS, found[title])

    def test_each_hypothesis_is_stated_as_registered_and_then_answered(self):
        found = sections(read("report.md"))
        for name in ("H1", "H2", "H3"):
            self.assertIn(f"**{name}.**", found["Problem and Research Questions"])
            self.assertIn(f"**{name}**", found["Evaluation"])

    def test_the_model_of_the_experiment_is_called_a_control(self):
        design = sections(read("report.md"))["Harness and Docker Design"]
        self.assertIn("control", design)
        self.assertIn("live model", design)

    def test_the_fault_that_was_not_measured_is_named(self):
        evaluation = sections(read("report.md"))["Evaluation"]
        self.assertIn("late commit was not measured", evaluation)


class ReferencesTest(unittest.TestCase):
    """AC3 and AC4: the references as they were checked against their sources."""

    @classmethod
    def setUpClass(cls):
        cls.report = read("report.md")
        cls.entries = {}
        for entry in re.split(r"^@", read("references.bib"), flags=re.M)[1:]:
            key = re.match(r"\w+\{([^,]+),", entry).group(1)
            cls.entries[key] = re.sub(r"\s+", " ", entry)

    def test_each_entry_has_the_full_title_and_the_place_that_were_checked(self):
        self.assertEqual(set(self.entries), set(REFERENCES))
        for key, (title, place) in REFERENCES.items():
            with self.subTest(key):
                found = re.search(r"\btitle = \{(.*?)\},? \w+ = ", self.entries[key]).group(1)
                self.assertEqual(re.sub(r"[{}]", "", found), title)
                self.assertIn(place, self.entries[key])

    def test_every_entry_is_cited_and_every_citation_has_an_entry(self):
        cited = set(re.findall(r"@([a-z][\w-]*[a-z0-9])", self.report))
        self.assertEqual(cited, set(REFERENCES))

    def test_the_corrections_of_the_check_are_kept(self):
        self.assertIn("LIMBO", self.report)
        elle = self.entries["kingsbury2020elle"]
        self.assertRegex(elle, r"volume = \{14\}.*number = \{3\}.*pages = \{268--280\}")
        text = re.sub(r"\s+", " ", self.report)
        self.assertRegex(text, r"frontier models[^.]*56%[^.]*74%")
        self.assertRegex(text, r"key on every write[^.]*28% to 4%")

    def test_the_late_commit_claim_is_the_abstract_s_and_no_theorem(self):
        # The full text calls it Proposition 1.
        self.assertIn(
            '"We prove that no verification-only policy is exactly-once under late commits without'
            ' a bound on in-flight time."',
            self.report,
        )
        self.assertNotRegex(self.report, r"(?i)theorem")


class NumbersTest(unittest.TestCase):
    """AC5: the numbers of the evaluation are those of the frozen files."""

    @classmethod
    def setUpClass(cls):
        cls.expected = Expected()
        cls.report = read("report.md")

    def test_the_tables_are_computed_again_from_the_frozen_files(self):
        for label, rows in (
            ("baseline", self.expected.without_a_fix()),
            ("repetitions", self.expected.repetitions()),
        ):
            with self.subTest(label):
                self.assertEqual(table(self.report, label), rows)

    def test_the_numbers_of_each_answer_stand_where_they_belong(self):
        # A frozen number in the wrong place is wrong too.
        evaluation = sections(self.report)["Evaluation"]
        none, both = ({c: self.expected.p50(c, fix) for c in CLASSES} for fix in ("none", "both"))
        more = {name: both[name] - none[name] for name in CLASSES}
        ratio = {name: both[name] / none[name] for name in CLASSES}
        by_fix = {row[0]: row for row in self.expected.by_fix()[1:]}
        runs, with_duplicate = by_fix["none"][2:4]
        self.assertEqual(
            {row[3:][i] for f, row in by_fix.items() if f != "none" for i in (0, 1)}, {"0"}
        )
        for words in (
            f"has {runs} runs per class. Without a fix {with_duplicate} of them hold a duplicate."
            " With `client`, `server` or `both` the number is 0.",
            f"grows by {more['arm64']:.3f} ms on arm64 and by {more['amd64']:.3f} ms on amd64",
            f"a plain call takes {none['amd64']:.3f} ms there,"
            f" {none['amd64'] / none['arm64']:.1f} times the {none['arm64']:.3f} ms",
            f"takes {ratio['arm64']:.2f} times as long on arm64 and {ratio['amd64']:.2f} times",
            f"Holds on arm64 ({more['arm64']:+.3f} ms)."
            f" Does not hold on amd64 ({more['amd64']:+.3f} ms)",
        ):
            with self.subTest(words):
                self.assertTrue(words in evaluation)
        self.assertLess(more["arm64"], 10)
        self.assertGreater(more["amd64"], 10)

    def test_no_other_number_is_in_the_evaluation(self):
        self.assertEqual(foreign(self.report, self.expected.numbers()), [])

    def test_a_number_that_is_not_frozen_is_found(self):
        allowed = self.expected.numbers()
        for wrong in ("28.451", "2161", "0.1136"):
            report = self.report.replace("# Evaluation", f"# Evaluation\n\nIt is {wrong}.", 1)
            self.assertEqual(foreign(report, allowed), [wrong])

    def test_every_zero_of_the_fixes_comes_with_its_interval(self):
        low, high = wilson(0, 30)
        evaluation = sections(self.report)["Evaluation"]
        self.assertIn(f"[{low:.4f}, {high:.4f}]", evaluation)


if __name__ == "__main__":
    unittest.main()
