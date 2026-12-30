"""The design documentation, `docs/design/` (#249 for its build, #20 for the café).

The PDF is built by `docs/design/build.sh`, which needs Docker and the network; no test builds it.
What is held here is that it is built with the report's tools and apart from the report, that every
file, table, service and route the document names is in the repository, with the numbers the code
has, and that its two figures are those of the code and can be read in print.

Standard library only, as the other tests of this directory are. A module of `eoa` that imports a
package is read as text, never imported.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESIGN = ROOT / "docs" / "design"
REPORT = ROOT / "docs" / "report"
sys.path[:0] = [str(ROOT / "src")]

from eoa.app import passwords, proposals, sessions  # noqa: E402
from eoa.model import order  # noqa: E402
from eoa.services import contract, dedup  # noqa: E402
from eoa.shop import catalogue  # noqa: E402

PLACEHOLDERS = ("[NAME: TO BE FILLED IN]", "[NUMBER: TO BE FILLED IN]")
ARCHITECTURE = "Architecture"
ORDER_PATH = "The Path of an Order"
ONCE = "How a Payment Is Made Once"
BARISTA = "The Barista"
PERSONAL = "Accounts, Consent and Personal Information"
LIMITS = "What Is Not Guaranteed"
SECTIONS = (
    "Introduction",
    "What the Café Has to Do",
    ARCHITECTURE,
    ORDER_PATH,
    ONCE,
    BARISTA,
    "Data Model",
    PERSONAL,
    LIMITS,
)
# The least width of the text column, in points: a letter of code is 5.25 pt wide in the text and
# 4.725 pt in a table, whose columns have 6 pt of room on each side.
COLUMN_PT = 455
CODE_WIDTH = int(COLUMN_PT / 5.25)
# TeX does not break a name set as code. With `\\sloppy` a line can be stretched by what a name of
# this length leaves empty before it; a longer one stands in a table or in a block of code.
NAME_WIDTH = 40
# The checkpointer's own table of its schema's versions (ADR 0002, fact F6): it holds no run.
OF_THE_CHECKPOINTER = {"checkpoint_migrations"}
EVALUATION = (
    "experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261229T051018Z.md"
)
WORDS = {3: "three", 4: "four"}


def text_of(path):
    return (ROOT / path).read_text(encoding="utf-8")


def read(name):
    return (DESIGN / name).read_text(encoding="utf-8")


def constant(path, name):
    """The number that the module at `path` gives to `name`, without importing the module."""
    found = re.search(rf"^{name}(?:: \w+)? = ([\d_.]+)$", text_of(path), re.M).group(1)
    return float(found) if "." in found else int(found)


# --- what the document holds ----------------------------------------------------------------------


def sections(text):
    """The body of each section of the first level, by its title."""
    parts = re.split(r"^# (.+?)(?: \{.*\})?$", text, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def table(text, label):
    """The rows of the table whose caption holds `\\label{tab:<label>}`, without its head."""
    lines = text.splitlines()
    at = next(i for i, line in enumerate(lines) if rf"\label{{tab:{label}}}" in line)
    rows = []
    for line in reversed(lines[: at - 1]):
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip("|").split("|")])
    rows.reverse()
    return rows[2:]


def names(cell):
    return re.findall(r"`([^`]+)`", cell)


def blocks(text):
    return re.findall(r"^```\w*\n(.*?)^```$", text, re.M | re.S)


def spans(text):
    """Every name set as code in the text, outside the blocks of code."""
    return re.findall(r"`([^`\n]+)`", re.sub(r"^```.*?^```$", "", text, flags=re.M | re.S))


def too_wide(text):
    """The names set as code that leave the text column, or their column of a table."""
    text = re.sub(r"^```.*?^```$", "", text, flags=re.M | re.S)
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


# --- what the repository holds --------------------------------------------------------------------


def app_tables():
    """The columns of each table the web application creates."""
    source = re.sub(r'"\n\s*(?:#.*\n\s*)*"', "", text_of("src/eoa/app/postgres.py"))
    found = {}
    for name, body in re.findall(r"CREATE TABLE IF NOT EXISTS (app_\w+) \((.*?)\)\"", source):
        found[name] = re.findall(r"(?:^|, )([a-z_]+) (?:TEXT|INTEGER|BIG\w+|TIMESTAMPTZ)\b", body)
    # What a database of before the café gets at the start.
    for name, added in re.findall(r"ALTER TABLE (app_\w+) (.*?)\"", source):
        found[name] += re.findall(r"ADD COLUMN IF NOT EXISTS (\w+)", added)
    return found


def run_tables():
    """The tables that hold something of a run, which an account's deletion empties of it."""
    intents = re.search(r'^INTENT_TABLE.* = "(\w+)"$', text_of("src/eoa/effects/intents.py"), re.M)
    store = text_of("src/eoa/app/store.py")
    checkpoints = re.findall(r'^    \("(\w+)", "thread_id"\),$', store, re.M)
    return {
        *contract.LEDGER_TABLES.values(),
        *dedup.DEDUP_TABLES.values(),
        intents.group(1),
        *checkpoints,
    }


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


def routes():
    """Every path that a service of the repository answers on, as its code writes it."""
    found = set()
    for path in ("src/eoa/app/web.py", "src/eoa/services/contract.py", "src/eoa/runtime/client.py"):
        found.update(re.findall(r'"(/[\w/{}.-]*)"', text_of(path)))
    return found | {order.COMPLETIONS_PATH}


# --- what is named and is not there ---------------------------------------------------------------


def unknown_files(text):
    """The paths of the document that are no file and no directory of the repository."""
    paths = {name for name in spans(text) if re.fullmatch(r"\.?[\w-][\w.-]*(?:/[\w.-]+)+/?", name)}
    paths |= {
        name
        for name in spans(text)
        if re.fullmatch(r"[\w-]+\.(?:md|py|sh|yml|yaml|env|toml|lock|js|html|css|json)", name)
    }
    # A path too long for a line of text is a block of code of its own.
    paths |= {block.strip() for block in blocks(text) if re.fullmatch(r"[\w./-]+/[\w.-]+\n", block)}
    return sorted(path for path in paths if not (ROOT / path).exists())


def unknown_tables(text):
    """The names that have the form of a table and are none."""
    form = r"app_\w+|\w+_(?:ledger|dedup)|\w+_intents?|checkpoints?(?:_\w+)?"
    found = {name for name in spans(text) if re.fullmatch(form, name)}
    return sorted(found - set(app_tables()) - run_tables() - OF_THE_CHECKPOINTER)


def unknown_services(text):
    named = set(re.findall(r"`([\w-]+)` (?:service|container)\b", text))
    named |= {names(row[0])[0] for row in table(text, "services")}
    return sorted(named - set(compose_services()))


def unknown_routes(text):
    named = re.findall(r"^(?:GET|POST|PUT|PATCH|DELETE) (/\S*)$", "\n".join(spans(text)), re.M)
    return sorted(set(named) - routes())


def unknown_targets(text):
    makefile = text_of("Makefile")
    named = {name.split()[1] for name in spans(text) if name.startswith("make ")}
    return sorted(name for name in named if not re.search(rf"^{name}:", makefile, re.M))


CHECKS = (unknown_files, unknown_tables, unknown_services, unknown_routes, unknown_targets)


# --- a figure -------------------------------------------------------------------------------------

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


class BuildTest(unittest.TestCase):
    """A PDF of its own, with the report's tools."""

    def test_the_tools_are_the_report_s(self):
        ours, theirs = read("Dockerfile"), (REPORT / "Dockerfile").read_text(encoding="utf-8")
        tools = re.compile(r"^FROM \S+@sha256:[0-9a-f]{64} AS tools\n.*?(?=^FROM )", re.M | re.S)
        self.assertEqual(tools.search(ours).group(), tools.search(theirs).group())
        self.assertIn("COPY environment.yml ", tools.search(ours).group())

    def test_the_options_and_the_check_of_the_log_are_the_report_s(self):
        dockerfile = read("Dockerfile")
        self.assertIn('SHELL ["/bin/bash", "-euo", "pipefail", "-c"]', dockerfile)
        self.assertIn("COPY docs/report/check_log.sh ", dockerfile)
        self.assertRegex(
            dockerfile,
            r"pandoc --defaults \.\./\.\./tools/pandoc/report\.yaml --output /design/design\.pdf"
            r" design\.md 2>&1 \\\n +\| tee /design/build\.log; \\\n +bash check_log\.sh ",
        )

    def test_the_context_holds_what_the_build_copies(self):
        allowed = read("Dockerfile.dockerignore").splitlines()
        self.assertIn("*", allowed)
        copied = re.findall(r"^COPY (?!--from)(.+) \S+$", read("Dockerfile"), re.M)
        for path in " ".join(copied).split():
            with self.subTest(path):
                self.assertIn(f"!{path}", allowed)
                self.assertTrue((ROOT / path).exists())

    def test_the_figures_are_beside_the_document_in_the_build(self):
        # The document names them from its own directory, as a reader of the Markdown file does.
        self.assertIn("\nCOPY docs/design/design.md /design/docs/design/\n", read("Dockerfile"))
        self.assertIn(
            "\nCOPY docs/design/figures/ /design/docs/design/figures/\n", read("Dockerfile")
        )

    def test_the_pdf_is_a_file_of_its_own_apart_from_the_report(self):
        dockerfile = read("Dockerfile")
        self.assertEqual(re.findall(r"^FROM (\S+)", dockerfile, re.M)[-1], "scratch")
        last = dockerfile.rstrip().splitlines()[-1]
        self.assertEqual(last, "COPY --from=pdf /design/design.pdf /design.pdf")
        self.assertNotIn("report.md", dockerfile)
        for name in ("Dockerfile", "Dockerfile.dockerignore", "build.sh", "report.md"):
            with self.subTest(name):
                self.assertNotIn("docs/design", (REPORT / name).read_text(encoding="utf-8"))

    def build(self, document):
        """`build.sh` on a copy that holds `document`; the docker of it prints its arguments."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        copy = Path(directory.name).resolve() / "docs" / "design"
        copy.mkdir(parents=True)
        shutil.copy(DESIGN / "build.sh", copy)
        (copy / "design.md").write_text(document, encoding="utf-8")
        fake = Path(directory.name) / "bin" / "docker"
        fake.parent.mkdir()
        fake.write_text('#!/bin/sh\necho "docker $*"\n', encoding="utf-8")
        fake.chmod(0o755)
        env = {**os.environ, "PATH": f"{fake.parent}{os.pathsep}{os.environ['PATH']}"}
        command = ["bash", str(copy / "build.sh")]
        done = subprocess.run(command, capture_output=True, text=True, check=False, env=env)
        return done, copy

    def test_one_command_writes_the_pdf_and_leaves_no_image(self):
        done, copy = self.build("---\nauthor: 'A. Student'\n---\n")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(
            done.stdout.splitlines(),
            [
                f"docker buildx build --progress=plain --file {copy}/Dockerfile"
                f" --output type=local,dest={copy}/out {copy.parents[1]}",
                f"design: {copy}/out/design.pdf",
            ],
        )
        self.assertIn("out/", read(".gitignore").splitlines())
        self.assertIn("bash docs/design/build.sh", read("README.md"))

    def test_the_build_warns_while_the_author_is_not_filled_in(self):
        # The report's own placeholder: the text of `design.md` is the maintainer's to fill in.
        name, number = PLACEHOLDERS
        done, _ = self.build(f"---\nauthor: '{name}'\nstudent-id: '{number}'\n---\n")
        self.assertEqual(done.returncode, 0)
        self.assertIn("WARNING", done.stderr)
        self.assertIn("docs/design/design.md", done.stderr)
        done, _ = self.build(
            read("design.md").replace(name, "A. Student").replace(number, "000000000")
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_the_title_page_names_the_course(self):
        head = read("design.md").split("\n---\n", 1)[0]
        for words in ("Distributed Systems", "National Dong Hwa University", "\nauthor: "):
            self.assertIn(words, head)

    def test_nothing_in_the_text_stops_the_build(self):
        # A letter the fonts lack and a citation without an entry are warnings of pandoc's, a line
        # of code too wide for the page one of TeX's: each fails the build.
        text = read("design.md")
        self.assertEqual({letter for letter in text if not letter.isascii()} - {"é"}, set())
        plain = re.sub(r"`[^`\n]+`", "", re.sub(r"^```.*?^```$", "", text, flags=re.M | re.S))
        self.assertNotIn("@", plain)
        self.assertNotRegex(plain, r"(?<!\\)\$")
        for line in "".join(blocks(text)).splitlines():
            self.assertLessEqual(len(line), CODE_WIDTH, line)
        self.assertEqual(too_wide(text), [])
        labels = re.findall(r"\\label\{([^}]+)\}|\{#(sec:[^}]+)\}", text)
        labels = [first or second for first, second in labels]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertEqual(set(re.findall(r"\\ref\{([^}]+)\}", text)) - set(labels), set())

    def test_a_name_too_wide_for_its_place_is_found(self):
        long = "src/" + "x" * NAME_WIDTH
        text = f"See `{long}`.\n\n| A | B |\n|-|----------|\n| `app_users` | `app_users` |\n"
        self.assertEqual(too_wide(text), [long, "app_users"])


class SectionsTest(unittest.TestCase):
    def test_the_sections_are_there_in_their_order_and_written(self):
        found = sections(read("design.md"))
        self.assertEqual(tuple(found), SECTIONS)
        for title, body in found.items():
            with self.subTest(title):
                self.assertGreater(len(body.split()), 120)

    def test_the_document_describes_a_design_and_is_no_record_of_the_project(self):
        # The maintainer, 2026-12-30, as for the report: what the course asks for is traced in
        # `docs/guide-traceability.md`, and the history of the project is in the repository.
        text = read("design.md")
        for words in (
            r"ADR",
            r"docs/adr",
            r"(?i)\btickets?\b",
            r"#\d",
            r"(?i)\bversion \d|\bv\d+\.\d",
            r"(?i)\bguide\b",
            r"\| [RS]\d \|",
            r"tests/",
        ):
            with self.subTest(words):
                self.assertNotRegex(text, words)


class FiguresTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.found = {
            path.name: Figure(path.read_text(encoding="utf-8"))
            for path in sorted((DESIGN / "figures").glob("*.svg"))
        }

    def test_the_figures_shown_are_the_files_there_are(self):
        shown = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", read("design.md"))
        self.assertEqual(sorted(shown), ["figures/architecture.svg", "figures/order-path.svg"])
        self.assertEqual({Path(path).name for path in shown}, set(self.found))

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


class NamesTest(unittest.TestCase):
    """What the document names is in the repository."""

    @classmethod
    def setUpClass(cls):
        cls.design = read("design.md")

    def test_everything_named_is_in_the_repository(self):
        for check in CHECKS:
            with self.subTest(check.__name__):
                self.assertEqual(check(self.design), [])

    def test_a_name_that_is_not_there_is_found(self):
        wrong = (
            "`src/eoa/app/basket.py` `missing.md` `app_carts` `refunds_ledger` `effect_intent`"
            " the `mail` service, `GET /api/carts` `make app-start`"
            "\n\n```text\ndocs/no/such/record.md\n```"
        )
        found = [check(f"{self.design}\n{wrong}\n") for check in CHECKS]
        self.assertEqual(
            found,
            [
                ["docs/no/such/record.md", "missing.md", "src/eoa/app/basket.py"],
                ["app_carts", "effect_intent", "refunds_ledger"],
                ["mail"],
                ["/api/carts"],
                ["app-start"],
            ],
        )

    def test_the_services_are_those_of_the_compose_file(self):
        rows = table(self.design, "services")
        self.assertEqual({names(row[0])[0] for row in rows}, set(compose_services()))

    def test_the_tables_are_all_there_with_their_columns(self):
        rows = table(self.design, "app-tables")
        self.assertEqual({names(row[0])[0]: names(row[2]) for row in rows}, app_tables())
        found = [name for row in table(self.design, "run-tables") for name in names(row[0])]
        self.assertEqual(sorted(found), sorted(run_tables()))


class NumbersTest(unittest.TestCase):
    """A number of the document is the one the code or the recorded file has."""

    @classmethod
    def setUpClass(cls):
        cls.design = read("design.md")
        cls.found = sections(cls.design)

    def test_the_limits_of_an_order(self):
        self.assertEqual(
            [row[1] for row in table(self.design, "limits")],
            [
                f"1 to {proposals.TEXT_MAX} characters",
                f"1 to {catalogue.LINES_MAX}, each another product or another milk",
                f"1 to {catalogue.QUANTITY_MAX}",
                rf"At most \${catalogue.TOTAL_MAX_CENTS // 100:,}",
                f"{proposals.LIFETIME_S // 60} minutes",
                f"{constant('src/eoa/app/store.py', 'MAX_NOT_ENDED')}, over all users",
            ],
        )

    def test_the_numbers_stand_where_they_belong(self):
        restarts = constant("src/eoa/runtime/supervisor.py", "MAX_RESTARTS")
        worker = constant("src/eoa/runtime/supervisor.py", "WORKER_TIMEOUT_S")
        model = constant("src/eoa/model/live.py", "TOTAL_TIMEOUT_S")
        quiet = constant("src/eoa/app/web.py", "DELETE_QUIET_S")
        for title, words in (
            (ARCHITECTURE, f"at most {WORDS[restarts]} times"),
            (ARCHITECTURE, f"longer than {worker:.0f} seconds"),
            (ONCE, f"at most {WORDS[int(dedup.DEDUP_WAIT_S)]} seconds"),
            (BARISTA, f"{len(catalogue.MENU)} products"),
            (BARISTA, f"after {model:.0f} seconds"),
            (PERSONAL, f"{passwords.PASSWORD_MIN} to {passwords.PASSWORD_MAX} characters"),
            (PERSONAL, f"after {sessions.LIFETIME_S // 3600} hours"),
            (PERSONAL, f"at least {quiet:.0f} seconds"),
        ):
            with self.subTest(words):
                self.assertIn(words, self.found[title])

    def test_the_condition_of_the_fix_and_its_retries_are_stated(self):
        once = self.found[ONCE]
        self.assertRegex(once, r"service that restarts during a run[^#]*\\ref\{sec:limits\}")
        attempts = re.search(r"max_attempts=(\d+),", text_of("src/eoa/workloads/w1.py")).group(1)
        self.assertIn(f"at most {WORDS[int(attempts)]} times in all", once)

    def test_the_measurement_of_the_barista_is_the_recorded_one(self):
        for row, what in (("Orders read exactly", "orders"), ("Wishes understood", "wishes")):
            ((right, of),) = re.findall(
                rf"^\| {row} \| (\d+) of (\d+) \|", text_of(EVALUATION), re.M
            )
            self.assertIn(f"{right} of the {of} {what}", self.found[LIMITS])

    def test_each_failure_charges_as_it_was_recorded(self):
        recorded = re.findall(
            r"^\| (The .*) \| (Off|On) \| (\d) \| \$\S+ \| \d \| yes \|$",
            text_of("docs/app/recorded-run.md"),
            re.M,
        )
        found = [tuple(row[:3]) for row in table(self.design, "failures")]
        self.assertEqual(found, recorded)
        self.assertEqual(len(found), 4)


if __name__ == "__main__":
    unittest.main()
