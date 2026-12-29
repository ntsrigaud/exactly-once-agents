"""The report, `docs/report/` (#217 for the experiment, #20 for the rest).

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
sys.path[:0] = [str(FIGURES), str(ROOT / "src"), str(ROOT / "docker" / "tests")]

import frozen  # noqa: E402
from test_design import text_of, too_wide  # noqa: E402

from eoa.app import consent  # noqa: E402
from eoa.checker.stats import wilson  # noqa: E402
from eoa.services.contract import DURABILITIES, FAULTS, FIXES  # noqa: E402
from eoa.shop import catalogue  # noqa: E402

CLASSES = frozen.CLASSES
PLACEHOLDERS = ("[NAME: TO BE FILLED IN]", "[NUMBER: TO BE FILLED IN]")
# The barista's evaluation, that of its earlier form, and that of the version before it.
MEASURED = "experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-"
EARLIER_FORM = f"{MEASURED}20261229T011352Z.md"
CAFE = f"{MEASURED}20261229T051018Z.md"
VERSION_0_3_0 = f"{MEASURED}20261227T152805Z.md"

# The sections in their order.
SECTIONS = (
    "Introduction",
    "Background",
    "Problem and Research Questions",
    "Coverage of the Project Proposal",
    "Harness and Docker Design",
    "The Fix",
    "Evaluation",
    "The Application",
    "Related Work",
    "Threats to Validity of the Experiment",
    "Limits of the Whole",
    "Conclusion",
)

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
            found.update(self.recovery(name))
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
        found.update(map(str, self.after_a_lost_reply()))
        return found

    def after_a_lost_reply(self):
        """The runs per class with a duplicate and no fix: those of T3, and the others."""
        counts = set()
        for name in CLASSES:
            cells = [cell for cell in self.data.cells[name] if cell["fix"] == "none"]
            lost = sum(int(c["duplicate_runs"]) for c in cells if c["fault"] == "T3")
            counts.add((lost, sum(int(c["duplicate_runs"]) for c in cells) - lost))
        assert len(counts) == 1, "the classes differ: the text needs a number for each"
        return counts.pop()

    def recovery(self, name):
        """The smallest and the largest median time from the crash to the end of the run."""
        medians = [
            Decimal(cell["recovery_ms_median"])
            for cell in self.data.cells[name]
            if cell["recovery_ms_median"]
        ]
        return f"{min(medians):.3f}", f"{max(medians):.3f}"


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

    def check_log(self, *lines):
        """`check_log.sh` on a log that holds `lines`."""
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "build.log"
            log.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
            command = ["bash", str(REPORT / "check_log.sh"), str(log)]
            return subprocess.run(command, capture_output=True, text=True, check=False)

    def test_content_that_leaves_the_text_area_fails_the_check_of_the_log(self):
        # TeX only warns, and who reads the PDF misses the lost lines: it happened here. The lines
        # are those of real builds: a rule of 30 cm, a long line of code, and the report itself,
        # whose table is a tenth of a point too wide.
        high = (
            r"warning: texput.tex:1079: Overfull \vbox (136.57321pt too high) has occurred while"
            r" \output is active"
        )
        wide = (
            r"warning: texput.tex:1074: Overfull \hbox (348.00589pt too wide) in paragraph at"
            r" lines 1074--1074"
        )
        invisible = (
            r"warning: texput.tex:726: Overfull \hbox (0.10526pt too wide) in alignment at"
            r" lines 706--726"
        )
        for lost in (high, wide):
            with self.subTest(lost):
                done = self.check_log(invisible, lost)
                self.assertEqual(done.returncode, 1)
                self.assertIn(lost, done.stderr)
                self.assertNotIn(invisible, done.stderr)
        done = self.check_log(invisible)
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_a_log_that_cannot_be_read_is_no_pass(self):
        command = ["bash", str(REPORT / "check_log.sh"), str(REPORT / "no-such.log")]
        done = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 2)

    def test_a_search_of_the_log_that_fails_is_no_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "build.log"
            log.write_text("a log\n", encoding="utf-8")
            grep = Path(directory) / "bin" / "grep"
            grep.parent.mkdir()
            grep.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
            grep.chmod(0o755)
            env = {**os.environ, "PATH": f"{grep.parent}{os.pathsep}{os.environ['PATH']}"}
            command = ["bash", str(REPORT / "check_log.sh"), str(log)]
            done = subprocess.run(command, capture_output=True, text=True, check=False, env=env)
        self.assertEqual(done.returncode, 2)
        self.assertIn("could not be searched", done.stderr)

    def test_the_build_checks_its_log(self):
        dockerfile = read("Dockerfile")
        self.assertIn('SHELL ["/bin/bash", "-euo", "pipefail", "-c"]', dockerfile)
        self.assertRegex(dockerfile, r"\| tee /report/build\.log; \\\n +bash check_log\.sh ")
        self.assertIn("!docs/report/check_log.sh", read("Dockerfile.dockerignore").splitlines())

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

    def test_nothing_in_the_text_stops_the_build(self):
        # A price without its backslash starts a formula, and a name too wide for its column of a
        # table leaves the page. Either is seen only when somebody builds the PDF.
        report = read("report.md")
        plain = re.sub(r"`[^`\n]+`", "", report)
        self.assertNotRegex(plain, r"(?<!\\)\$")
        self.assertEqual(too_wide(report), [])
        labels = re.findall(r"\\label\{([^}]+)\}|\{#(sec:[^}]+)\}", report)
        labels = [first or second for first, second in labels]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertEqual(set(re.findall(r"\\ref\{([^}]+)\}", report)) - set(labels), set())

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
        name, number = PLACEHOLDERS
        for filled in (report, report.replace(name, "A. Student"), report.replace(number, "0")):
            done = self.build(filled)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("WARNING", done.stderr)
            self.assertIn("author", done.stderr)
        done = self.build(report.replace(name, "A. Student").replace(number, "000000000"))
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_the_title_page_names_the_course(self):
        head = read("report.md").split("\n---\n", 1)[0]
        for words in ("CSIE52400/CSIE71900/CSIEM0140", "Distributed Systems"):
            self.assertIn(words, head)
        self.assertIn("National Dong Hwa University", head)

    def test_the_first_page_has_the_head_of_a_paper(self):
        # `title-block.lua` shows each of these fields, and the abstract below them.
        shown = (ROOT / "tools" / "pandoc" / "title-block.lua").read_text(encoding="utf-8")
        for name in ("report.md", "../design/design.md"):
            head = read(name).split("\n---\n", 1)[0]
            for field in re.findall(r'^  \{ "([a-z-]+)", "', shown, re.M):
                with self.subTest(name, field=field):
                    self.assertRegex(head, rf'(?m)^{field}: "\S')
        abstract = read("report.md").split("abstract: |\n", 1)[1].split("\n---\n", 1)[0]
        self.assertTrue(120 <= len(abstract.split()) <= 220, len(abstract.split()))

    def test_the_abstract_holds_only_numbers_of_the_evaluation(self):
        report = read("report.md")
        abstract = report.split("abstract: |\n", 1)[1].split("\n---\n", 1)[0]
        known = set(NUMBER.findall(sections(report)["Evaluation"])) | REGISTERED
        self.assertEqual(sorted(set(NUMBER.findall(abstract)) - known), [])

    def test_the_options_name_files_that_are_there(self):
        options = (ROOT / "tools" / "pandoc" / "report.yaml").read_text(encoding="utf-8")
        named = re.findall(r"\$\{\.\}/(\S+)", options)
        files = {path.name for path in (ROOT / "tools" / "pandoc").iterdir()}
        self.assertEqual(files - {"report.yaml"}, {name for name in named if "`" not in name})


class SectionsTest(unittest.TestCase):
    """AC2: every section is there and written."""

    def test_the_sections_are_there_in_their_order(self):
        self.assertEqual(list(sections(read("report.md"))), [*SECTIONS, "References"])

    def test_every_section_is_written(self):
        found = sections(read("report.md"))
        for title in SECTIONS:
            with self.subTest(title):
                self.assertGreater(len(found[title].split()), 150)
        self.assertNotRegex(read("report.md"), r"(?i)section waits|ticket \d")

    def test_each_machine_has_one_name(self):
        # ADR 0004 has the two laptops; other documents call one of them by its processor.
        report = read("report.md")
        for name, processor in (("Dell Inspiron 5566", "i7-7500U"), ("ThinkPad X270", "i5-6300U")):
            with self.subTest(name):
                self.assertRegex(report, rf"{name} \(Intel Core {processor}\)")
                self.assertEqual(report.count(processor), 1)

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

    def test_the_restart_that_breaks_the_fix_is_a_condition_and_a_known_limit(self):
        # ADR 0007, Section 7: a service that restarts forgets that deduplication is on.
        found = sections(read("report.md"))
        self.assertIn(
            "**A service that restarts.**", found["Threats to Validity of the Experiment"]
        )
        for title in ("The Fix", "Evaluation"):
            with self.subTest(title):
                self.assertRegex(found[title], r"restart[^.]*\.[^#]*\\ref\{sec:threats\}")

    def test_the_retry_after_a_lost_reply_is_the_workload_s_own(self):
        found = sections(read("report.md"))
        attempts = re.search(
            r"^TOOL_RETRY = RetryPolicy\(\n +max_attempts=(\d+),",
            (ROOT / "src" / "eoa" / "workloads" / "w1.py").read_text(encoding="utf-8"),
            re.M,
        ).group(1)
        words = {"3": "three"}[attempts]
        self.assertRegex(
            found["Harness and Docker Design"], rf"retry policy[^#]*at most {words} times"
        )
        self.assertIn("retry policy of the workload", found["Evaluation"])


class ApplicationTest(unittest.TestCase):
    """#20, AC4 and AC5: the shop, with the numbers of the recorded files."""

    @classmethod
    def setUpClass(cls):
        cls.report = read("report.md")
        cls.found = sections(cls.report)
        cls.application = cls.found["The Application"]

    def test_the_shop_is_the_one_of_the_code(self):
        self.assertIn(f"{len(catalogue.MENU)} invented products", self.application)
        self.assertIn(f"version {consent.VERSION}", self.application)
        self.assertIn("Qwen2.5-3B-Instruct", self.application)

    def test_the_live_model_reads_and_the_scripted_one_is_the_control(self):
        self.assertRegex(self.application, r"No language model is asked inside a run")
        self.assertRegex(self.application, r"scripted model[^#]*control[^#]*ADR 0006")

    def test_one_order_is_shown_as_it_was_recorded(self):
        page = text_of("docs/app/recorded-run.md")
        recorded = re.findall(
            r"^\| (The .*) \| (Off|On) \| (\d) \| \$(\S+) \| (\d) \| yes \|$", page, re.M
        )
        shown = [
            [cell.replace("\\$", "") for cell in row] for row in table(self.report, "recorded")
        ]
        self.assertEqual(shown[1:], [list(row) for row in recorded])
        self.assertEqual([row[2] for row in shown[1:]], ["2", "1", "2", "1"])
        (typed,) = re.findall(r"^- \*\*Typed to the barista\*\*: (I'd .*)$", page, re.M)
        (total,) = re.findall(r"^- \*\*The price, .*: \$(\S+)$", page, re.M)
        sums = re.search(r"The orders cost \$(\S+), and \$(\S+) was charged\.", page).groups()
        self.assertIn(typed, self.application)
        for amount in (total, *sums):
            self.assertIn(rf"\${amount}", self.application)
        crash = page.split("### Crash, With the Fix Off", 1)[1].split("###", 1)[0]
        for time in re.findall(r"^\| (\S+) \| The card was charged", crash, re.M):
            self.assertIn(time, self.application)

    def test_the_barista_is_said_to_be_as_good_as_it_was_measured(self):
        counted = dict(
            re.findall(r"^\| (.+?) \| (\d+ of \d+) \| at least \d+ \|", text_of(CAFE), re.M)
        )
        bars = dict(
            re.findall(r"^\| (.+?) \| \d+ of \d+ \| at least (\d+) \|", text_of(CAFE), re.M)
        )
        self.assertEqual(
            [row[1:] for row in table(self.report, "barista")[1:]],
            [
                [counted[name], bars[name]]
                for name in (
                    "Orders read exactly",
                    "Wishes understood",
                    "Follow-ups read exactly",
                    "Texts that are no order: no line given",
                )
            ],
        )
        alone = re.findall(
            r"^- \*\*Wishes that the .* read right.*\*\*: (\d+) of", text_of(CAFE), re.M
        )
        self.assertRegex(self.application, rf"alone gave {alone[0]} of the 25")
        self.assertRegex(self.application, rf"keywords alone {alone[1]}\b")
        (median,) = re.findall(r"median ([\d.]+),", text_of(CAFE))
        self.assertIn(f"{median} s", self.application)
        self.assertIn("missed by one", self.application)

    def test_the_two_rounds_on_the_same_texts_are_said(self):
        def texts(path):
            return re.findall(r"^\| \d+ \| ([^|]+) \| (`[^|]+) \|", text_of(path), re.M)

        self.assertEqual(len(texts(CAFE)), 75)
        self.assertEqual(texts(EARLIER_FORM), texts(CAFE))
        (wishes,) = re.findall(
            r"^\| Wishes understood \| (\d+) of 25 ", text_of(EARLIER_FORM), re.M
        )
        self.assertRegex(self.application, r"present form was measured once, with 75 typed texts")
        self.assertRegex(self.application, rf"earlier form[^#]*only {wishes} of the 25 wishes")
        limits = self.found["Limits of the Whole"]
        self.assertRegex(limits, r"present form of the barista was measured once")
        self.assertRegex(limits, r"same texts[^.]*earlier form")

    def test_what_the_version_before_read_better_is_said(self):
        def verdicts(path):
            rows = re.findall(r"^\| \d+ \| order \| `(.+?)` \|.* \| (.+?) \| \S+ \|$", path, re.M)
            return dict(rows)

        now, before = verdicts(text_of(CAFE)), verdicts(text_of(VERSION_0_3_0))
        missed = [text for text, verdict in now.items() if verdict != "exact"]
        self.assertEqual((len(now), len(missed)), (30, 4))
        self.assertEqual([before[text] for text in missed], ["exact"] * 4)
        gained = [text for text, verdict in before.items() if verdict != "exact"]
        self.assertEqual((len(before), len(gained)), (30, 3))
        self.assertEqual([now[text] for text in gained], ["exact"] * 3)
        self.assertRegex(
            self.application,
            r"Version 0\.3\.0[^.]* read 27 of the 30, these four among them\. The café reads the"
            r" three that version declined",
        )

    def test_the_guide_is_traced_as_in_its_own_document(self):
        # The requirement's own words, and only files that the longer table names for it too.
        guide = {
            row[0]: row
            for line in text_of("docs/guide-traceability.md").splitlines()
            if re.match(r"\| [RS]\d \| ", line)
            for row in [[cell.strip() for cell in line.strip("|").split(" | ")]]
        }
        rows = table(self.report, "guide")[1:]
        self.assertEqual([row[0] for row in rows], list(guide))
        self.assertEqual(len(rows), 4 + 7)
        for number, asked, met in rows:
            with self.subTest(number):
                self.assertIn(asked.strip('"'), guide[number][1])
                # `table` strips the outer backticks of a cell, so a path is known by its form.
                paths = re.findall(r"[\w./-]*(?:/|\.md)[\w./-]*", met)
                self.assertEqual(bool(paths), number in ("S1", "S2", "S3", "S4", "S5"))
                for path in paths:
                    self.assertTrue((ROOT / path).exists(), path)
                    self.assertIn(path, " ".join(guide[number]))

    def test_the_limits_of_the_whole_name_the_weak_points(self):
        limits = self.found["Limits of the Whole"]
        for words in (
            r"[Nn]o payment of the café was made on an x86_64 machine",
            r"late commit",
            r"service that restarts",
            r"26 of the 30",
            r"allerg",
        ):
            with self.subTest(words):
                self.assertRegex(limits, words)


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
        lost, crashed = self.expected.after_a_lost_reply()
        tail = {fix: Decimal(self.expected.bench["amd64"][fix]["p99_ms"]) for fix in FIXES}
        first = {fix: median(self.expected.blocks["amd64", fix, 0]) for fix in FIXES}
        arm64, amd64 = (" and ".join(self.expected.recovery(name)) for name in CLASSES)
        for words in (
            f"Of the {with_duplicate} runs per class with a duplicate, {lost} are those of T3",
            f"The other {crashed} follow a crash",
            f"the p99 of a plain call, {tail['none']:.3f} ms, is above that of a call with"
            f" `server`, {tail['server']:.3f} ms",
            f"a plain call had a median of {first['none']:.3f} ms and a call with `client` one of"
            f" {first['client']:.3f} ms",
            f"between {arm64} ms in the cells of arm64 and between {amd64} ms in those of amd64",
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
