"""The report, `docs/submission/` (#312): the experiment, the fix and the design in one document.

The PDF itself is built by `docs/submission/build.sh`, which needs Docker and the network; no test
builds it. What is held here is what a reader could not see in the PDF: the tools are pinned,
every section is there, every reference is the one that was checked, every number of the
evaluation is computed again from the frozen files of `experiments/results/`, and what is said of
the café is what its code and its recorded files hold.

Standard library only, as the other tests of this directory are. A module of `eoa` that imports a
package is read as text, never imported.
"""

import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "docs" / "submission"
FIGURES = ROOT / "experiments" / "figures"
sys.path[:0] = [str(FIGURES), str(ROOT / "src")]

import frozen  # noqa: E402

from eoa.app import passwords, sessions  # noqa: E402
from eoa.checker.stats import wilson  # noqa: E402
from eoa.services import dedup  # noqa: E402
from eoa.services.contract import DURABILITIES, FAULTS, FIXES  # noqa: E402
from eoa.shop import catalogue  # noqa: E402

CLASSES = frozen.CLASSES
PLACEHOLDERS = ("[NAME: TO BE FILLED IN]", "[NUMBER: TO BE FILLED IN]")
# The file that was handed in on 2026-12-31.
HANDED_IN = "910722d3c5d3adce4c10b6b60f67bf80c34af7916bcfedd08feebf87ff8475ad"
# `scripts/bundle.sh` leaves that file out, and itself too: the archive has its own report.
A_CHECKOUT = (ROOT / "scripts" / "bundle.sh").exists()
VIDEO = "https://youtu.be/pDyNkzvmQEY"
REPOSITORY = "https://github.com/ntsrigaud/exactly-once-agents"
# The barista's evaluation, and the two before it.
MEASURED = "experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-"
EARLIER_FORM = f"{MEASURED}20261229T011352Z.md"
SECOND_TEST = f"{MEASURED}20261229T051018Z.md"
CAFE = f"{MEASURED}20261231T030420Z.md"
WORDS = {3: "three", 4: "four", 5: "five", 6: "six"}

# The sections in their order.
SECTIONS = (
    "Introduction",
    "Background",
    "Research Questions",
    "Experimental Setup",
    "The Fix",
    "Evaluation",
    "The Application",
    "Testing and Use",
    "Related Work",
    "Limitations",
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
# The least width of the text column, in points: a letter of code is 5.25 pt wide in the text and
# 4.725 pt in a table, whose columns have 6 pt of room on each side.
COLUMN_PT = 455
CODE_WIDTH = int(COLUMN_PT / 5.25)
# TeX does not break a name set as code. With `\\sloppy` a line can be stretched by what a name of
# this length leaves empty before it; a longer one stands in a table or in a block of code.
NAME_WIDTH = 40


def read(name):
    return (REPORT / name).read_text(encoding="utf-8")


def text_of(path):
    return (ROOT / path).read_text(encoding="utf-8")


def constant(path, name):
    """The number that the module at `path` gives to `name`, without importing the module."""
    found = re.search(rf"^{name}(?:: \w+)? = ([\d_.]+)$", text_of(path), re.M).group(1)
    return float(found) if "." in found else int(found)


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


def names(cell):
    return re.findall(r"`([^`\n]+)`", cell)


def blocks(text):
    return re.findall(r"^```\w*\n(.*?)^```$", text, re.M | re.S)


def too_wide(text):
    """The names set as code that leave the text column, or their column of a table."""
    found = [
        name
        for line in text.splitlines()
        if not line.startswith("|")
        for name in names(line)
        if len(name) > NAME_WIDTH
    ]
    for head, rows in re.findall(r"^(\|[-|]+\|)\n((?:\|.*\n)+)", text, re.M):
        dashes = [len(part) for part in head.strip("|").split("|")]
        room = COLUMN_PT - 12 * len(dashes)
        for row in rows.splitlines():
            for cell, share in zip(row.strip("|").split("|"), dashes, strict=True):
                width = room * share / sum(dashes)
                # One letter more: a name can be followed by a comma.
                found += [name for name in names(cell) if (len(name) + 1) * 4.725 > width]
    return found


def pictures(text):
    """Each picture the text shows, with its attributes."""
    return re.findall(r"!\[[^\]]*\]\(([^)]+)\)(?:\{([^}]*)\})?", text)


def compose_services():
    """Each service of the application's stack with its networks."""
    body = text_of("deploy/compose.app.yaml").split("\nservices:\n", 1)[1]
    body = body.split("\nnetworks:\n", 1)[0]
    parts = re.split(r"^  ([a-z][\w-]*):\n", body, flags=re.M)
    found = {}
    for name, held in zip(parts[1::2], parts[2::2], strict=True):
        networks = re.search(r"^    networks: \[(.*)\]$", held, re.M)
        found[name] = set(networks.group(1).split(", ")) if networks else {"stack"}
    return found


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
                block = (name, row["fix"], int(row["repetition"]))
                self.blocks.setdefault(block, []).append(Decimal(row["ms"]))

    def p50(self, name, fix):
        return Decimal(self.bench[name][fix]["p50_ms"])

    def total(self, name, column, **where):
        """The sum of a column over the cells of a class, or over those with these values."""
        return sum(
            int(cell[column])
            for cell in self.data.cells[name]
            if all(cell[axis] == value for axis, value in where.items())
        )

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

    def cost(self):
        """The median of each fix and what it adds, on the workstation and on the laptop."""
        rows = [["Fix", "Workstation: median", "Added", "Laptop: median", "Added"]]
        for fix in FIXES:
            row = [fix]
            for name in CLASSES:
                more = self.p50(name, fix) - self.p50(name, "none")
                row += [f"{self.p50(name, fix):.1f} ms", f"{more:.1f} ms" if fix != "none" else ""]
            rows.append(row)
        return rows

    def repetitions(self, name):
        """The added median time of `both` in each repetition of the benchmark."""
        return [
            median(self.blocks[name, "both", index]) - median(self.blocks[name, "none", index])
            for index in range(self.data.method[name]["repetitions"])
        ]

    def numbers(self):
        """Every number the text of the evaluation may hold, beside those of its tables."""
        found = set(REGISTERED)
        for rows in (self.without_a_fix(), self.cost()):
            for row in rows:
                for cell in row:
                    found.update(NUMBER.findall(cell))
        cells = self.data.cells["arm64"]
        runs = int(frozen.one("the runs per cell", (cell["runs"] for cell in cells)))
        rows = [len(self.data.runs[name]) for name in CLASSES]
        found.update(map(str, (len(cells), runs, sum(rows))))
        for name in CLASSES:
            for column in ("runs", "duplicate_runs"):
                found.add(str(self.total(name, column, fix="none")))
            found.add(f"{self.p50(name, 'both') / self.p50(name, 'none'):.1f}")
            found.update(f"{more:.1f}" for more in self.repetitions(name))
            found.add(f"{median(self.blocks[name, 'none', 0]):.1f}")
        for count in (0, runs):
            found.update(f"{bound:.3f}" for bound in wilson(count, runs))
        found.add(f"{100 * wilson(0, runs)[1]:.1f}")
        method = self.data.method["arm64"]
        found.update((str(method["repetitions"]), str(method["calls"])))
        return found


def foreign(text, allowed):
    """The numbers of the evaluation's text that are not among `allowed`."""
    body = sections(text)["Evaluation"]
    body = re.sub(r"!\[(.*?)\]\([^)]*\)(?:\{width=\d+%\})?", r"\1", body)
    body = re.sub(r"\[@[^\]]*\]|\\(?:ref|label)\{[^}]*\}", "", body)
    return sorted({number for number in NUMBER.findall(body) if number not in allowed})


# --- a drawing ------------------------------------------------------------------------------------

SVG = "{http://www.w3.org/2000/svg}"
# The build draws `sans-serif` in DejaVu Sans. These are its widths, each rounded up, in thousandths
# of the size of the letters; a letter that is not here counts as the widest.
LETTERS = {
    300: "ijlI",
    420: " ,.!:;'()-/frtJ",
    600: "ckszvxyF?",
    640: "0123456789abdeghnopquELPSTY$",
    790: "ABCDGHKNOQRUVXZ&",
}
WIDTHS = {letter: width for width, letters in LETTERS.items() for letter in letters}
BOLD = 1.18
ROOM = 3  # between a text and the side of its box


class Figure:
    """A drawing: its boxes, which are groups with a name, and what stands outside of them."""

    def __init__(self, source):
        self.root = ElementTree.fromstring(source)
        self.boxes = {}
        self.texts = []  # each with its box's name, or ""
        for group in self.root.iter(f"{SVG}g"):
            rect = group.find(f"{SVG}rect")
            self.boxes[group.get("id")] = self.sides(rect)
            self.texts += [(group.get("id"), text) for text in group.findall(f"{SVG}text")]
        self.texts += [("", text) for text in self.root.findall(f"{SVG}text")]
        self.networks = {
            rect.get("id"): self.sides(rect)
            for rect in self.root.findall(f"{SVG}rect")
            if rect.get("id")
        }

    @staticmethod
    def sides(rect):
        x, y, width, height = (float(rect.get(name)) for name in ("x", "y", "width", "height"))
        return x, y, x + width, y + height

    @staticmethod
    def place(text):
        """The sides of the room that a text takes, or a little more."""
        size = float(text.get("font-size"))
        width = sum(WIDTHS.get(letter, 1000) for letter in text.text) * size / 1000
        width *= BOLD if text.get("font-weight") == "bold" else 1
        before = {"start": 0, "middle": 0.5, "end": 1}[text.get("text-anchor")]
        x, y = float(text.get("x")) - width * before, float(text.get("y"))
        return x, y - 0.76 * size, x + width, y + 0.24 * size

    def lines(self):
        """Each straight piece of the arrows, whose paths have M, H and V alone."""
        for path in self.root.iter(f"{SVG}path"):
            if path.get("fill") != "none":
                continue
            x = y = 0.0
            for letter, numbers in re.findall(r"([MHV])([\d. ]+)", path.get("d")):
                before, values = (x, y), [float(number) for number in numbers.split()]
                x, y = {"M": values, "H": [values[0], y], "V": [x, values[0]]}[letter]
                if letter != "M":
                    yield min(before[0], x), min(before[1], y), max(before[0], x), max(before[1], y)


def holds(outer, inner, room=0):
    return (
        outer[0] + room <= inner[0]
        and outer[1] + room <= inner[1]
        and inner[2] <= outer[2] - room
        and inner[3] <= outer[3] - room
    )


def meet(one, other):
    return one[0] < other[2] and other[0] < one[2] and one[1] < other[3] and other[1] < one[3]


def misplaced(figure):
    """The texts that leave their box or the figure, or that something else is drawn over."""
    page = (0, 0, *(float(side) for side in figure.root.get("viewBox").split()[2:]))
    found = []
    places = [(box, text.text, figure.place(text)) for box, text in figure.texts]
    for at, (box, words, place) in enumerate(places):
        wrong = not holds(page, place)
        if box:
            wrong |= not holds(figure.boxes[box], place, ROOM)
        else:
            wrong |= any(meet(place, sides) for sides in figure.boxes.values())
            wrong |= any(meet(place, line) for line in figure.lines())
        wrong |= any(meet(place, other) for _, _, other in places[at + 1 :])
        if wrong:
            found.append(words)
    return found


# --------------------------------------------------------------------------------------------------


class FolderTest(unittest.TestCase):
    """#312, AC1, AC2, AC4 and AC6: one folder, and nothing twice."""

    def tracked(self, *paths):
        if not (ROOT / ".git").exists():
            self.skipTest("the submitted archive has no Git history")
        command = ["git", "-C", str(ROOT), "ls-files", "-z", "--", *paths]
        done = subprocess.run(command, capture_output=True, text=True, check=True)
        return [name for name in done.stdout.split("\0") if name and (ROOT / name).exists()]

    def test_it_holds_the_report_its_source_and_what_builds_it(self):
        self.assertEqual(
            {name.removeprefix("docs/submission/") for name in self.tracked("docs/submission")},
            {
                ".gitignore",
                "Dockerfile",
                "Dockerfile.dockerignore",
                "README.md",
                "build.sh",
                "check_log.sh",
                "figures/architecture.svg",
                "figures/order-path.svg",
                "references.bib",
                "report.md",
                "report.pdf",
            },
        )

    def test_no_file_names_a_path_of_the_two_older_documents(self):
        # Only the changelog and the decisions do. The template's files are not the project's.
        old = re.compile(
            r"docs/(?:report|design)\b|(?<![\w-])design\.(?:md|pdf)\b|\.\./(?:report|design)/"
            r"|\btest_design\b"
        )
        history = (
            "CHANGELOG.md",
            "docs/adr/",
            ".agents/",
            ".claude/",
            "docker/tests/test_report.py",
        )
        self.assertFalse((ROOT / "docs" / "report").exists() or (ROOT / "docs" / "design").exists())
        found = []
        for name in self.tracked():
            held = (ROOT / name).read_bytes() if (ROOT / name).is_file() else b""
            if not name.startswith(history) and b"\0" not in held:
                found += [name] if old.search(held.decode("utf-8", "replace")) else []
        self.assertEqual(found, [])

    @unittest.skipUnless(A_CHECKOUT, "the submitted archive has the PDF as documents/report.pdf")
    def test_the_pdf_is_the_file_that_was_handed_in_and_the_only_one(self):
        self.assertEqual(
            hashlib.sha256((REPORT / "report.pdf").read_bytes()).hexdigest(), HANDED_IN
        )
        self.assertEqual(self.tracked("*.pdf"), ["docs/submission/report.pdf"])

    def test_the_source_keeps_its_placeholders(self):
        head = read("report.md").split("\n---\n", 1)[0]
        name, number = PLACEHOLDERS
        self.assertIn(f'\nauthor: "{name}"\n', head)
        self.assertIn(f'\nstudent-id: "{number}"\n', head)

    def test_no_picture_is_there_twice(self):
        shown = [name for name in self.tracked() if name.endswith((".png", ".jpg", ".svg"))]
        held = [hashlib.sha256((ROOT / name).read_bytes()).digest() for name in shown]
        self.assertGreater(len(held), 5)
        self.assertEqual(len(held), len(set(held)))
        # The report shows parts of the README's screenshots, each cut out by the build.
        self.assertEqual(
            [name for name in shown if re.search(r"submission/.*\.(png|jpg)", name)], []
        )
        cut = [path for path, _ in pictures(read("report.md")) if path.endswith(".png")]
        self.assertEqual(len(cut), 3)
        for path in cut:
            self.assertRegex(path, r"^\.\./app/")

    def test_the_readme_says_what_is_there_and_how_to_use_it(self):
        text = read("README.md")
        for words in (
            f"<{VIDEO}>",
            "`report.pdf`",
            "`documents/report.pdf`",
            "bash docs/submission/build.sh",
            "\nmake up\n",
            "\nmake up EOA_GIT_SHA=$(cat COMMIT)\n",
            "\nsh scripts/reproduce.sh app\n",
            "v0.4.0",
        ):
            with self.subTest(words):
                self.assertIn(words, text)
        for link in re.findall(r"\]\(([^)#:]+)(?:#[^)]*)?\)", text):
            with self.subTest(link):
                self.assertTrue((REPORT / link).exists())


class BuildTest(unittest.TestCase):
    """One command, pinned tools, the figures as they are frozen."""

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

    def test_the_context_holds_what_the_build_copies(self):
        allowed = read("Dockerfile.dockerignore").splitlines()
        self.assertIn("*", allowed)
        copied = re.findall(r"^COPY (?!--from)(.+) \S+$", read("Dockerfile"), re.M)
        for path in " ".join(copied).split():
            with self.subTest(path):
                self.assertIn(f"!{path}", allowed)
                self.assertTrue(list(ROOT.glob(path.rstrip("/"))))

    def test_the_build_has_each_picture_where_the_report_names_it(self):
        # The report names them from its own directory, as a reader of the Markdown file does.
        copies = re.findall(r"^COPY (?!--from)(.+) (\S+)$", read("Dockerfile"), re.M)
        targets = {source: target for sources, target in copies for source in sources.split()}
        self.assertIn("\nWORKDIR /report/docs/submission\n", read("Dockerfile"))
        shown = [path for path, _ in pictures(read("report.md"))]
        self.assertEqual(len(shown), 6)
        for path in shown:
            with self.subTest(path):
                found = (REPORT / path).resolve().relative_to(ROOT)
                held = [target for source, target in targets.items() if found.match(source)]
                self.assertEqual(held, [f"/report/{found.parent}/"])
                self.assertTrue((ROOT / found).exists())

    def test_each_part_that_is_cut_out_lies_in_its_picture(self):
        report = read("report.md")
        found = []
        for path, attributes in pictures(report):
            cut = re.search(r'crop="(\d+) (\d+) (\d+) (\d+)"', attributes)
            self.assertEqual(bool(cut), path.endswith(".png"), path)
            if cut:
                x, y, width, height = map(int, cut.groups())
                across, down = struct.unpack(">II", (REPORT / path).read_bytes()[16:24])
                self.assertTrue(x + width <= across and y + height <= down, path)
                found.append((path, x, y, width, height))
        # The parts that the file handed in shows.
        self.assertEqual(
            found,
            [
                ("../app/cafe-barista.png", 220, 56, 816, 813),
                ("../app/cafe-paid-twice.png", 440, 0, 816, 813),
                ("../app/cafe-operations.png", 20, 258, 1216, 850),
            ],
        )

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

    def test_a_warning_of_pandoc_fails_the_build(self):
        # A figure rsvg-convert cannot turn into PDF and an unknown citation are only warnings.
        options = (ROOT / "tools" / "pandoc" / "report.yaml").read_text(encoding="utf-8")
        self.assertIn("fail-if-warnings: true", options)
        self.assertIn("pdf-engine: tectonic", options)

    def test_nothing_in_the_text_stops_the_build(self):
        # A price without its backslash starts a formula, and a name too wide for its column of a
        # table leaves the page. Either is seen only when somebody builds the PDF.
        report = read("report.md")
        plain = re.sub(r"^```.*?^```$", "", report, flags=re.M | re.S)
        plain = re.sub(r"`[^`\n]+`", "", plain)
        self.assertNotRegex(plain, r"(?<!\\)\$")
        for line in "".join(blocks(report)).splitlines():
            self.assertLessEqual(len(line), CODE_WIDTH, line)
        self.assertEqual({letter for letter in report if not letter.isascii()} - {"é"}, set())
        self.assertEqual(too_wide(report), [])
        labels = re.findall(r"\\label\{([^}]+)\}|\{#(sec:[^}]+)\}", report)
        labels = [first or second for first, second in labels]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertEqual(set(re.findall(r"\\ref\{([^}]+)\}", report)) - set(labels), set())

    def test_a_name_too_wide_for_its_place_is_found(self):
        long = "src/" + "x" * NAME_WIDTH
        text = f"See `{long}`.\n\n| A | B |\n|-|----------|\n| `app_users` | `app_users` |\n"
        self.assertEqual(too_wide(text), [long, "app_users"])

    def build(self, report):
        """`build.sh` on a copy that holds `report`; the docker of it prints its arguments."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        copy = Path(directory.name).resolve() / "docs" / "submission"
        copy.mkdir(parents=True)
        shutil.copy(REPORT / "build.sh", copy)
        (copy / "report.md").write_text(report, encoding="utf-8")
        fake = Path(directory.name) / "bin" / "docker"
        fake.parent.mkdir()
        fake.write_text('#!/bin/sh\necho "docker $*"\n', encoding="utf-8")
        fake.chmod(0o755)
        env = {**os.environ, "PATH": f"{fake.parent}{os.pathsep}{os.environ['PATH']}"}
        command = ["bash", str(copy / "build.sh")]
        done = subprocess.run(command, capture_output=True, text=True, check=False, env=env)
        return done, copy

    def test_one_command_writes_the_pdf_and_leaves_no_image(self):
        # It is written beside the committed file, never over it.
        done, copy = self.build("---\nauthor: 'A. Student'\n---\n")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(
            done.stdout.splitlines(),
            [
                f"docker buildx build --progress=plain --file {copy}/Dockerfile"
                f" --output type=local,dest={copy}/out {copy.parents[1]}",
                f"report: {copy}/out/report.pdf",
            ],
        )
        self.assertIn("out/", read(".gitignore").splitlines())

    def test_the_build_warns_while_the_author_is_not_filled_in(self):
        report = read("report.md")
        name, number = PLACEHOLDERS
        for filled in (report, report.replace(name, "A. Student"), report.replace(number, "0")):
            done, _ = self.build(filled)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("WARNING", done.stderr)
            self.assertIn("author", done.stderr)
            self.assertIn("docs/submission/report.md", done.stderr)
        done, _ = self.build(report.replace(name, "A. Student").replace(number, "000000000"))
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_the_title_page_names_the_course(self):
        head = read("report.md").split("\n---\n", 1)[0]
        for words in ("CSIEM0140", "Distributed Systems", "term project"):
            self.assertIn(words, head)
        # The report once gave two more codes beside it.
        self.assertEqual(re.findall(r"CSIE\w*\d+", head), ["CSIEM0140"])

    def test_the_first_page_has_the_head_of_a_paper(self):
        # `title-block.lua` shows each of these fields, and the abstract below them.
        shown = (ROOT / "tools" / "pandoc" / "title-block.lua").read_text(encoding="utf-8")
        head = read("report.md").split("\n---\n", 1)[0]
        fields = re.findall(r'^  \{ "([a-z-]+)", "', shown, re.M)
        self.assertLessEqual({"author", "student-id", "date", "video", "repository"}, {*fields})
        for field in fields:
            with self.subTest(field):
                self.assertRegex(head, rf'(?m)^{field}: "\S')
        self.assertIn(f'\nvideo: "<{VIDEO}>"\n', head)
        self.assertIn(f'\nrepository: "<{REPOSITORY}>"\n', head)
        abstract = read("report.md").split("abstract: |\n", 1)[1].split("\n---\n", 1)[0]
        self.assertTrue(120 <= len(abstract.split()) <= 220, len(abstract.split()))

    def test_the_references_have_a_page_of_their_own(self):
        self.assertTrue(read("report.md").endswith("\n\\newpage\n\n# References {.unnumbered}\n"))

    def test_the_options_name_files_that_are_there(self):
        options = (ROOT / "tools" / "pandoc" / "report.yaml").read_text(encoding="utf-8")
        named = re.findall(r"\$\{\.\}/(\S+)", options)
        files = {path.name for path in (ROOT / "tools" / "pandoc").iterdir()}
        self.assertEqual(files - {"report.yaml"}, {name for name in named if "`" not in name})


class FiguresTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shown = [path for path, _ in pictures(read("report.md"))]
        cls.found = {
            path.name: Figure(path.read_text(encoding="utf-8"))
            for path in sorted((REPORT / "figures").glob("*.svg"))
        }

    def test_the_drawings_shown_are_the_files_there_are(self):
        drawn = [Path(path).name for path in self.shown if path.startswith("figures/")]
        self.assertEqual(sorted(drawn), ["architecture.svg", "order-path.svg"])
        self.assertEqual(set(drawn), set(self.found))

    def test_the_figure_of_the_results_is_a_frozen_one(self):
        # `test_figures.py` draws each again from the frozen files.
        frozen_ones = [path for path in self.shown if "experiments" in path]
        self.assertEqual(frozen_ones, ["../../experiments/figures/heatmap-exit.svg"])
        self.assertTrue((REPORT / frozen_ones[0]).exists())

    def test_each_service_is_drawn_in_its_networks(self):
        drawn = self.found["architecture.svg"]
        self.assertEqual(set(drawn.networks), {"edge", "stack"})
        self.assertEqual(
            {
                name: {each for each, sides in drawn.networks.items() if holds(sides, box)}
                for name, box in drawn.boxes.items()
            },
            {"browser": set(), **compose_services()},
        )

    def test_the_path_of_an_order_ends_with_the_receipt(self):
        steps = " ".join(text.text for _, text in self.found["order-path.svg"].texts)
        for step in ("what is meant", "basket", "Pay", "Charges the card", "receipt"):
            self.assertIn(step, steps)

    def test_every_text_has_its_place_and_can_be_read_in_print(self):
        self.assertTrue(self.found)
        for name, figure in self.found.items():
            with self.subTest(name):
                self.assertEqual(misplaced(figure), [])
                self.assertEqual(figure.root.get("font-family"), "sans-serif")
                self.assertTrue(figure.root.get("viewBox").startswith("0 0 454 "))
                sizes = [float(text.get("font-size")) for _, text in figure.texts]
                self.assertGreaterEqual(min(sizes), 8.5)

    def test_a_text_that_runs_over_is_found(self):
        source = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 454 60"><g id="a">'
            '<rect x="10" y="10" width="60" height="20"/>'
            '<text x="40" y="23" font-size="8.5" text-anchor="middle">{}</text></g>'
            '<path d="M70 20 H200" fill="none"/>'
            '<text x="100" y="{}" font-size="8.5" text-anchor="start">pays</text></svg>'
        )
        self.assertEqual(misplaced(Figure(source.format("short", 15))), [])
        self.assertEqual(
            misplaced(Figure(source.format("much too long", 23))), ["much too long", "pays"]
        )


class SectionsTest(unittest.TestCase):
    """Every section is there and written."""

    @classmethod
    def setUpClass(cls):
        cls.report = read("report.md")
        cls.found = sections(cls.report)

    def test_the_sections_are_there_in_their_order(self):
        self.assertEqual(list(self.found), [*SECTIONS, "References"])

    def test_every_section_is_written(self):
        for title in SECTIONS:
            with self.subTest(title):
                self.assertGreater(len(self.found[title].split()), 150)
        self.assertNotRegex(self.report, r"(?i)section waits|ticket \d")

    def test_the_report_is_a_paper_and_no_record_of_the_project(self):
        # The maintainer, 2026-12-30: what the course asks for, the numbers of the decisions and
        # the versions belong to the documents of the repository.
        for words in (
            r"ADR",
            r"course guide",
            r"docs/",
            r"[Vv]ersion \d+\.\d+\.\d",
            r"\| [RS]\d \|",
        ):
            with self.subTest(words):
                self.assertNotRegex(self.report, words)

    def test_the_benchmark_is_said_to_be_of_one_laptop(self):
        # `versions.json` names one host: the job ran on one of the two, and which is not recorded.
        text = (ROOT / "experiments" / "results" / "bench-amd64" / "versions.json").read_text()
        self.assertIsInstance(json.loads(text)["host"], str)
        self.assertIn("on the workstation and on one of the laptops", self.report)
        self.assertNotRegex(self.report, r"\d ms\)? on (?:the|two) laptops|on the laptops \(\d")

    def test_each_machine_is_named_once_by_its_processor(self):
        self.assertIn("two laptops with two cores each", self.report)
        for processor in ("i7-7500U", "i5-6300U"):
            with self.subTest(processor):
                self.assertEqual(self.report.count(f"Core {processor}"), 1)
                self.assertIn(processor, text_of("docs/adr/0004-self-hosted-runner-classes.md"))

    def test_the_versions_of_the_environment_are_those_of_the_runs(self):
        setup = self.found["Experimental Setup"]
        for name in ("matrix-versions-arm64", "matrix-versions-amd64", "bench-arm64/versions"):
            with self.subTest(name):
                held = json.loads(text_of(f"experiments/results/{name}.json"))
                postgres = held["debian_packages"]["postgresql-17"].split("-")[0]
                runtime = held["python_packages"]["langgraph"]
                self.assertIn(f"Postgres {postgres} ", setup)
                self.assertIn(f"(Python {held['python']}, LangGraph {runtime})", setup)
                self.assertIn(f"hold for LangGraph {runtime} ", self.found["Limitations"])

    def test_each_hypothesis_is_stated_as_registered_and_then_answered(self):
        for name in ("H1", "H2", "H3"):
            self.assertIn(f"*{name}:*", self.found["Research Questions"])
            self.assertRegex(self.found["Evaluation"], rf"\*\*{name} (?:is|could)\b")

    def test_the_scripted_model_is_said_to_be_the_experiment_s(self):
        self.assertIn("the model is a stand-in that returns", self.found["Experimental Setup"])
        self.assertIn("No language model is asked inside a run", self.found["The Application"])

    def test_the_faults_are_those_of_the_contract(self):
        rows = table(self.report, "faults")[1:]
        self.assertEqual([row[0] for row in rows], [fault for fault in FAULTS if fault != "none"])
        self.assertIn(f"and {WORDS[len(rows)]} faults", self.report.split("\n---\n", 1)[0])

    def test_the_fault_that_was_not_measured_is_named(self):
        self.assertRegex(self.found["Evaluation"], r"late commit[^.]*dropped before the runs")
        self.assertIn("We did not measure late commits", self.found["Limitations"])

    def test_the_restart_that_breaks_the_fix_is_a_known_limit(self):
        # ADR 0007, Section 7: a service that restarts forgets that deduplication is on.
        self.assertRegex(
            self.found["Limitations"], r"\*\*Restart of the service\.\*\*[^\n]*forgets this setting"
        )
        self.assertIn("make the fix survive a restart of the service", self.found["Conclusion"])

    def test_the_attempts_are_those_of_the_workload_and_of_the_supervisor(self):
        attempts = re.search(
            r"^TOOL_RETRY = RetryPolicy\(\n +max_attempts=(\d+),",
            text_of("src/eoa/workloads/w1.py"),
            re.M,
        ).group(1)
        restarts = constant("src/eoa/runtime/supervisor.py", "MAX_RESTARTS")
        setup = self.found["Experimental Setup"]
        self.assertRegex(setup, rf"retry policy[^\n]*at most {WORDS[int(attempts)]} times in all\.")
        self.assertRegex(setup, rf"starts a new one, at most {WORDS[restarts]} times\.")
        self.assertRegex(self.found["Evaluation"], r"retry policy itself makes the second call")

    def test_the_fix_is_the_one_of_the_code(self):
        fix = self.found["The Fix"]
        self.assertIn(f"at most {WORDS[int(dedup.DEDUP_WAIT_S)]} seconds", fix)
        (step,) = re.findall(
            r"^class StepFields\(NamedTuple\):\n.*\n\n((?:    \w+: .*\n)+)",
            text_of("src/eoa/effects/key.py"),
            re.M,
        )
        # The fifth is the position of the call in the node, which the caller counts.
        self.assertIn(f"a hash of {WORDS[len(step.splitlines()) + 1]} values", fix)
        values = ", ".join(f"`{name}`" for name in FIXES[:-1]) + f" and `{FIXES[-1]}`"
        self.assertIn(f"runs {WORDS[len(FIXES)]} values of the fix: {values}.", fix)


class ApplicationTest(unittest.TestCase):
    """The café, with the numbers of the code and of the recorded files."""

    @classmethod
    def setUpClass(cls):
        cls.report = read("report.md")
        cls.found = sections(cls.report)
        cls.application = cls.found["The Application"]
        cls.use = cls.found["Testing and Use"]

    def test_the_services_are_those_of_the_compose_file(self):
        (said,) = re.findall(r"^The café consists of .*$", self.application, re.M)
        services = compose_services()
        self.assertIn(f"consists of {WORDS[len(services)]} services", said)
        self.assertEqual({*names(said)} - {"sync"}, set(services))
        self.assertIn("All runs use the mode `sync`", said)
        self.assertIn('durability="sync"', text_of("src/eoa/app/web.py"))

    def test_the_protection_of_the_containers_is_that_of_the_compose_file(self):
        stack = text_of("deploy/compose.app.yaml")
        self.assertIn("Only `web` publishes a port, on the address 127.0.0.1.", self.application)
        self.assertEqual(re.findall(r'^    ports:\n      - "([\d.]+):', stack, re.M), ["127.0.0.1"])
        self.assertIn(
            "an ordinary user with a read-only file system and limits on its processors and memory",
            self.application,
        )
        for held in ("    <<: *hardening\n", "          cpus: ", "          memory: "):
            self.assertEqual(stack.count(held), len(compose_services()), held)
        self.assertRegex(stack, r'user: "10001:10001"\n  read_only: true\n')

    def test_the_commands_that_start_it_are_there(self):
        (start,) = re.findall(
            r"^\*\*Starting the application\.\*\*.*?(?=^## )", self.application, re.M | re.S
        )
        commands = [name for name in names(start) if name.startswith(("make ", "sh "))]
        self.assertEqual(commands, ["make up", "sh scripts/reproduce.sh app"])
        self.assertRegex(text_of("Makefile"), r"(?m)^up:")
        self.assertRegex(text_of("scripts/reproduce.sh"), r"(?m)^ *app\)")
        # The archive's name is the one that `scripts/bundle.sh` gives it.
        (block,) = blocks(start)
        unpack, enter, up = block.splitlines()
        self.assertRegex(unpack, r"^tar -xzf eoa-submission-\d+\.\d+\.\d+\.tar\.gz$")
        self.assertEqual(enter, unpack.replace("tar -xzf", "cd").removesuffix(".tar.gz"))
        self.assertEqual(up, "make up EOA_GIT_SHA=$(cat COMMIT)")
        # What a machine needs is what the README of the project says.
        needs = text_of("README.md").partition("### 1. What You Need")[2].partition("\n### ")[0]
        self.assertIn("at least 4 CPUs and about 8 GB of memory", needs)
        self.assertIn("4 processors and about 8 GB of memory", start)
        self.assertIn("a language model of 2.1 GB", text_of("README.md"))
        self.assertIn("downloads the language model (2.1 GB)", start)
        self.assertIn("`http://127.0.0.1:8000`", start)
        self.assertIn('"127.0.0.1:${EOA_APP_PORT:-8000}:8000"', text_of("deploy/compose.app.yaml"))

    def test_the_model_is_the_one_that_is_downloaded(self):
        self.assertIn("uses Qwen2.5-3B-Instruct, ", self.application)
        self.assertIn("=Qwen/Qwen2.5-3B-Instruct-GGUF\n", text_of("docker/llm/pins.env"))

    def test_the_numbers_of_the_code_stand_where_they_belong(self):
        products = re.search(
            r"^PRODUCTS_MAX: Final = (\d)$", text_of("src/eoa/model/wish.py"), re.M
        )
        quiet = constant("src/eoa/app/web.py", "DELETE_QUIET_S")
        for words in (
            f"selects up to {WORDS[int(products.group(1))]} products for a wish",
            f"a password of at least {passwords.PASSWORD_MIN} characters",
            f"at the logout or after {sessions.LIFETIME_S // 3600} hours",
            f"ended at least {quiet:.0f} seconds ago",
        ):
            with self.subTest(words):
                self.assertIn(words, self.application)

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
        (total,) = re.findall(r"^- \*\*The price, .*: \$(\S+)$", page, re.M)
        self.assertIn(rf"We placed the same order, for \${total}, four times", self.use)

    def test_the_picture_of_two_orders_is_described_as_it_is(self):
        # The README's walk makes the same two orders.
        mug = catalogue.MENU["mug"]
        price = f"{mug.price_cents // 100}.{mug.price_cents % 100:02}"
        self.assertIn(rf"another order, for \${price}, with the same crash", self.use)
        self.assertIn(f"Press **Pay ${price}**", text_of("README.md"))
        self.assertIn("The two first differ at step 5.", self.use)
        self.assertIn("with a mark at the **first difference**, step 5", text_of("README.md"))

    def test_the_barista_is_said_to_be_as_good_as_it_was_measured(self):
        measured = text_of(CAFE)
        counted = dict(re.findall(r"^\| (.+?) \| (\d+ of \d+) \| at least \d+ \|", measured, re.M))
        bars = dict(re.findall(r"^\| (.+?) \| \d+ of \d+ \| at least (\d+) \|", measured, re.M))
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
        alone = re.findall(r"^- \*\*Wishes that the .* read right.*\*\*: (\d+) of", measured, re.M)
        self.assertIn(
            f"our code alone understood {alone[0]} of the 25 and the keywords of the model alone"
            f" {alone[1]}.",
            self.use,
        )
        (seconds,) = re.findall(r"median ([\d.]+),", measured)
        self.assertIn(f"took about {float(seconds):.1f} s on a MacBook", self.use)
        self.assertIn("\n**The bar is met.**\n", measured)
        self.assertIn("All minimums were met", self.use)
        self.assertIn("| Orders: wrong baskets without a mark | 0 |", measured)
        self.assertIn("**Orders with a wrong basket and a mark**: 2,", measured)
        self.assertIn("In the two orders that remain wrong, the added product was marked", self.use)

    def test_the_times_on_the_laptop_are_the_recorded_ones(self):
        ((first, second),) = re.findall(
            r"The first order took ([\d.]+) s and the second ([\d.]+) s", text_of("docs/testing.md")
        )
        self.assertIn(f"two orders took {first} and {second} s", self.use)

    def test_the_three_rounds_on_the_same_texts_are_said(self):
        def texts(path):
            return re.findall(r"^\| \d+ \| ([^|]+) \| (`[^|]+) \|", text_of(path), re.M)

        self.assertEqual(len(texts(CAFE)), 75)
        self.assertEqual(texts(EARLIER_FORM), texts(CAFE))
        self.assertEqual(texts(SECOND_TEST), texts(CAFE))
        # The second test missed one minimum, that of the orders.
        second = text_of(SECOND_TEST)
        (orders,) = re.findall(r"^\| Orders read exactly \| (\d+) of 30 .* NOT MET", second, re.M)
        self.assertEqual(second.count("| NOT MET |"), 1)
        self.assertIn(f"only the orders missed their minimum, with {orders} of 30", self.use)
        (wishes,) = re.findall(
            r"^\| Wishes understood \| (\d+) of 25 ", text_of(EARLIER_FORM), re.M
        )
        self.assertIn("We wrote 75 texts", self.use)
        self.assertIn(f"first version understood only {wishes} of the 25 wishes", self.use)
        self.assertRegex(
            self.use, r"third and final test, made with the same texts[^#]*better than"
        )

    def test_where_the_tests_run_is_what_ci_does(self):
        self.assertIn(
            "on arm64 and x86_64, except for the integration tests, which it runs on arm64 only",
            self.use,
        )
        workflow = text_of(".github/workflows/eoa-ci.yml")
        step = workflow.partition("/app/tests/integration, against")[2].partition("run: |")[0]
        self.assertIn("if: matrix.arch == 'arm64'", step)

    def test_the_limitations_name_the_weak_points(self):
        limits = self.found["Limitations"]
        for words in (
            r"Payments in the café were made on arm64 only",
            r"late commits",
            r"tested with our own texts only",
            r"allerg",
            r"not encrypted",
            r"Login attempts are not limited",
        ):
            with self.subTest(words):
                self.assertRegex(limits, words)


class ReferencesTest(unittest.TestCase):
    """The references as they were checked against their sources."""

    @classmethod
    def setUpClass(cls):
        cls.report = read("report.md")
        cls.entries = {}
        for entry in re.split(r"^@", read("references.bib"), flags=re.M)[1:]:
            name = re.match(r"\w+\{([^,]+),", entry).group(1)
            cls.entries[name] = re.sub(r"\s+", " ", entry)

    def test_each_entry_has_the_full_title_and_the_place_that_were_checked(self):
        self.assertEqual(set(self.entries), set(REFERENCES))
        for name, (title, place) in REFERENCES.items():
            with self.subTest(name):
                found = re.search(r"\btitle = \{(.*?)\},? \w+ = ", self.entries[name]).group(1)
                self.assertEqual(re.sub(r"[{}]", "", found), title)
                self.assertIn(place, self.entries[name])

    def test_every_entry_is_cited_and_every_citation_has_an_entry(self):
        cited = set(re.findall(r"@([a-z][\w-]*[a-z0-9])", self.report))
        self.assertEqual(cited, set(REFERENCES))

    def test_the_corrections_of_the_check_are_kept(self):
        elle = self.entries["kingsbury2020elle"]
        self.assertRegex(elle, r"volume = \{14\}.*number = \{3\}.*pages = \{268--280\}")
        self.assertRegex(self.report, r"With frontier models, 56% of the episodes in which a write")

    def test_the_late_commit_claim_is_the_paper_s_and_no_theorem(self):
        # The full text calls it Proposition 1.
        self.assertRegex(
            self.report,
            r"verification-only\* policy[^#]*No such policy is exactly-once under late commits"
            r" without a bound on the time a request may be in flight\.",
        )
        self.assertNotRegex(self.report, r"(?i)theorem")


class NumbersTest(unittest.TestCase):
    """The numbers of the evaluation are those of the frozen files."""

    @classmethod
    def setUpClass(cls):
        cls.expected = Expected()
        cls.report = read("report.md")

    def test_the_tables_are_computed_again_from_the_frozen_files(self):
        self.assertEqual(table(self.report, "baseline"), self.expected.without_a_fix())
        self.assertEqual(table(self.report, "cost"), self.expected.cost())

    def test_the_numbers_of_each_answer_stand_where_they_belong(self):
        # A frozen number in the wrong place is wrong too.
        expected = self.expected
        evaluation = sections(self.report)["Evaluation"]
        none, both = ({c: expected.p50(c, fix) for c in CLASSES} for fix in ("none", "both"))
        more = {name: both[name] - none[name] for name in CLASSES}
        ratio = {name: both[name] / none[name] for name in CLASSES}
        cells = expected.data.cells["arm64"]
        runs = frozen.one("the runs per cell", (cell["runs"] for cell in cells))
        everything = sum(len(expected.data.runs[name]) for name in CLASSES)
        plain = frozen.one("runs", (expected.total(c, "runs", fix="none") for c in CLASSES))
        twice = frozen.one(
            "duplicates", (expected.total(c, "duplicate_runs", fix="none") for c in CLASSES)
        )
        method = expected.data.method["amd64"]
        steady = expected.repetitions("arm64")
        disturbed, *others = expected.repetitions("amd64")
        self.assertLess(disturbed, 0)
        for words in (
            f"give {len(cells)} cells. Each cell was run {runs} times on each architecture,"
            f" {everything} runs in all.",
            f"In all {twice} runs with a duplicate on each architecture,",
            f"Without a fix, {twice} of the {plain} runs on each architecture had a duplicate."
            " With `client`, `server` or `both`, none had.",
            f"with {method['repetitions']} repetitions of {method['calls']} calls for each value",
            f"takes {ratio['arm64']:.1f} times as long on the workstation and"
            f" {ratio['amd64']:.1f} times as long on the laptop",
            f"between {min(steady):.1f} and {max(steady):.1f} ms in all five repetitions",
            f"between {min(others):.1f} and {max(others):.1f} ms in four of them",
            f"In the first repetition the plain calls took"
            f" {median(expected.blocks['amd64', 'none', 0]):.1f} ms, about twice as long as later",
            "the added time stayed below 10 ms only on the workstation",
        ):
            with self.subTest(words):
                self.assertTrue(words in evaluation)
        self.assertLess(more["arm64"], 10)
        self.assertGreater(more["amd64"], 10)

    def test_what_is_said_of_all_runs_holds_for_all(self):
        expected = self.expected
        evaluation = sections(self.report)["Evaluation"]
        self.assertIn("Every run finished, and none lost a charge or an email.", evaluation)
        self.assertIn("The counts were identical on both architectures in every cell", evaluation)
        self.assertEqual(frozen.differing(expected.data), [])
        for name in CLASSES:
            with self.subTest(name):
                self.assertEqual(expected.total(name, "failed_runs"), 0)
                self.assertEqual(expected.total(name, "missing_runs"), 0)
                for fix in FIXES[1:]:
                    self.assertEqual(expected.total(name, "duplicate_runs", fix=fix), 0)
        # The agent believes in one charge wherever the ledger holds two.
        self.assertIn("the agent reported success and its final state held one charge", evaluation)
        for name in CLASSES:
            for run in expected.data.runs[name]:
                if run["duplicates"] != "0":
                    self.assertEqual((run["belief_mismatch"], run["failed"]), ("true", "false"))

    def test_no_other_number_is_in_the_evaluation(self):
        self.assertEqual(foreign(self.report, self.expected.numbers()), [])

    def test_a_number_that_is_not_frozen_is_found(self):
        allowed = self.expected.numbers()
        for wrong in ("28.9", "2161", "0.115"):
            report = self.report.replace("# Evaluation", f"# Evaluation\n\nIt is {wrong}.", 1)
            report = report.replace(f"It is {wrong}. {{#sec:evaluation}}", f"It is {wrong}.")
            self.assertEqual(foreign(report, allowed), [wrong])

    def test_every_zero_of_the_fixes_comes_with_its_interval(self):
        low, high = wilson(0, 30)
        evaluation = sections(self.report)["Evaluation"]
        self.assertIn(f"[{low:.3f}, {high:.3f}]", evaluation)
        self.assertIn(f"a true rate of up to {100 * high:.1f}%", evaluation)

    def says_the_times(self, conclusion, times):
        workstation, laptop = times
        words = f"{workstation} ms to a call on the workstation and {laptop} ms on the laptop"
        return words in conclusion

    def test_the_abstract_and_the_conclusion_hold_only_measured_numbers(self):
        abstract = self.report.split("abstract: |\n", 1)[1].split("\n---\n", 1)[0]
        found = sections(self.report)
        known = {*NUMBER.findall(found["Evaluation"]), *REGISTERED}
        # The added time alone is rounded to a millisecond, and only in its own sentence.
        times = re.search(
            r"added about (\d+) ms to a call on a workstation and (\d+) ms on a laptop", abstract
        )
        added = [
            self.expected.p50(name, "both") - self.expected.p50(name, "none") for name in CLASSES
        ]
        self.assertEqual(list(times.groups()), [f"{more:.0f}" for more in added])
        rest = abstract.replace(times.group(), "")
        self.assertEqual(sorted(set(NUMBER.findall(rest)) - known), [])
        # The conclusion adds the two sums of the recorded order.
        crash = table(self.report, "recorded")[1:3]
        sums = [row[3].replace("\\$", "") for row in crash]
        conclusion = found["Conclusion"].replace("\\$", "$")
        self.assertIn(
            f"costs the customer ${sums[0]} without the fix and ${sums[1]} with it", conclusion
        )
        self.assertEqual(sorted(set(NUMBER.findall(conclusion)) - known - {*sums}), [])
        times = [f"{more:.1f}" for more in added]
        self.assertTrue(self.says_the_times(conclusion, times))
        # Both numbers are measured, so only their places tell a conclusion that exchanges them.
        exchanged = conclusion.replace(times[0], "?").replace(times[1], times[0])
        exchanged = exchanged.replace("?", times[1])
        self.assertFalse(self.says_the_times(exchanged, times))


if __name__ == "__main__":
    unittest.main()
