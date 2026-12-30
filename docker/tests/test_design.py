"""The design documentation, `docs/design/` (ticket 7.3, #249).

The PDF is built by `docs/design/build.sh`, which needs Docker and the network; no test builds it.
What is held here is that it is built with the report's tools and apart from the report, and that
every file, table, service, route and ADR the document names is in the repository, with the
numbers the code has.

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
ORDER_PATH = "The Path of an Order in Version 0.3.0"
USE_OF_AI = "The Use of AI in Version 0.3.0"
SECTIONS = (
    "Introduction",
    "Requirements",
    "Architecture",
    "How a Payment Is Made Once",
    ORDER_PATH,
    USE_OF_AI,
    "Data Model",
    "Accounts and Passwords",
    "Consent",
    "Personal Information",
    "What Is Not Protected and What Is Not Proven",
    "Decisions and Their Reasons",
)
# The text column is 160 mm wide, 455 pt. A letter of code is 5.25 pt wide in the text and 4.725
# pt in a table, whose columns have 6 pt of room on each side.
COLUMN_PT = 455
CODE_WIDTH = int(COLUMN_PT / 5.25)
# TeX does not break a name set as code. With `\\sloppy` a line can be stretched by what a name of
# this length leaves empty before it; a longer one stands in a table or in a block of code.
NAME_WIDTH = 40
# The checkpointer's own table of its schema's versions (ADR 0002, fact F6): it holds no run.
OF_THE_CHECKPOINTER = {"checkpoint_migrations"}
RESULTS = "experiments/model/results"
EVALUATION = f"{RESULTS}/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261227T152805Z.md"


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
    """Each service of the application's stack with its image and its networks."""
    body = text_of("deploy/compose.app.yaml").split("\nservices:\n", 1)[1]
    body = body.split("\nnetworks:\n", 1)[0]
    parts = re.split(r"^  ([a-z][\w-]*):\n", body, flags=re.M)
    found = {}
    for name, held in zip(parts[1::2], parts[2::2], strict=True):
        image = "eoa-llm" if "image: eoa-llm:" in held else "eoa-app"
        networks = re.search(r"^    networks: \[(.*)\]$", held, re.M)
        cpus = re.search(r'^ +cpus: "([\d.]+)"$', held, re.M).group(1)
        memory = re.search(r"^ +memory: (\w+)$", held, re.M).group(1)
        found[name] = (image, networks.group(1) if networks else "stack", float(cpus), memory)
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


def unknown_adrs(text):
    """The ADRs without a file, and the sections an ADR does not have."""
    form = r"ADR (\d{4})(?:, Sections? (\d+(?:(?:, | and | to )\d+)*))?"
    found = []
    for number, listed in re.findall(form, text):
        files = list((ROOT / "docs" / "adr").glob(f"{number}-*.md"))
        if len(files) != 1:
            found.append(f"ADR {number}")
            continue
        held = re.findall(r"^### (\d+)\. ", files[0].read_text(encoding="utf-8"), re.M)
        found += [f"ADR {number}, {n}" for n in re.findall(r"\d+", listed) if n not in held]
    return sorted(set(found))


def unknown_routes(text):
    named = re.findall(r"^(?:GET|POST|PUT|PATCH|DELETE) (/\S*)$", "\n".join(spans(text)), re.M)
    return sorted(set(named) - routes())


def unknown_targets(text):
    makefile = text_of("Makefile")
    named = {name.split()[1] for name in spans(text) if name.startswith("make ")}
    return sorted(name for name in named if not re.search(rf"^{name}:", makefile, re.M))


CHECKS = (
    unknown_files,
    unknown_tables,
    unknown_services,
    unknown_adrs,
    unknown_routes,
    unknown_targets,
)


class BuildTest(unittest.TestCase):
    """AC1: a PDF of its own, with the report's tools."""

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
        self.assertEqual(sorted({letter for letter in text if not letter.isascii()}), [])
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
    """AC2 and AC3: what the document holds, and the two parts that belong to v0.3.0."""

    def test_the_sections_are_there_in_their_order_and_written(self):
        found = sections(read("design.md"))
        self.assertEqual(tuple(found), SECTIONS)
        for title, body in found.items():
            with self.subTest(title):
                self.assertGreater(len(body.split()), 120)

    def test_the_two_parts_of_the_version_say_which_version_they_describe(self):
        found = sections(read("design.md"))
        for title in (ORDER_PATH, USE_OF_AI):
            with self.subTest(title):
                self.assertIn("as version 0.3.0 has it", found[title])

    def test_the_architecture_and_the_path_of_an_order_are_drawn(self):
        found = sections(read("design.md"))
        drawn = "".join(blocks(found["Architecture"]))
        for service in compose_services():
            self.assertRegex(drawn, rf"\b{service}\b")
        path = "".join(blocks(found[ORDER_PATH]))
        for step in ("typed text", "basket", "confirm", "charge"):
            self.assertIn(step, path)

    def test_no_later_version_is_described(self):
        self.assertNotRegex(read("design.md"), r"(?i)caf(?:e|\u00e9)")


class NamesTest(unittest.TestCase):
    """AC4: what the document names is in the repository."""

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
            " the `mail` service, ADR 0099, ADR 0012, Section 77, ADR 0013, Sections 4 and 78,"
            " `GET /api/carts` `make app-start`\n\n```text\ndocs/no/such/record.md\n```"
        )
        found = [check(f"{self.design}\n{wrong}\n") for check in CHECKS]
        self.assertEqual(
            found,
            [
                ["docs/no/such/record.md", "missing.md", "src/eoa/app/basket.py"],
                ["app_carts", "effect_intent", "refunds_ledger"],
                ["mail"],
                ["ADR 0012, 77", "ADR 0013, 78", "ADR 0099"],
                ["/api/carts"],
                ["app-start"],
            ],
        )

    def test_the_services_are_those_of_the_compose_file(self):
        found = {}
        for name, port, image, networks, limits, _ in table(self.design, "services"):
            cpus, memory = re.fullmatch(r"([\d.]+), (\w+)", limits).groups()
            found[names(name)[0]] = (
                names(image)[0],
                ", ".join(names(networks)),
                float(cpus),
                memory,
            )
            if names(name)[0] in contract.SERVICE_PORTS:
                self.assertEqual(int(port), contract.SERVICE_PORTS[names(name)[0]])
        self.assertEqual(found, compose_services())

    def test_the_tables_are_all_there_with_their_columns(self):
        rows = table(self.design, "app-tables")
        self.assertEqual({names(row[0])[0]: names(row[2]) for row in rows}, app_tables())
        found = [name for row in table(self.design, "run-tables") for name in names(row[0])]
        self.assertEqual(sorted(found), sorted(run_tables()))

    def test_every_accepted_decision_is_in_the_last_section(self):
        found = [row[0] for row in table(self.design, "decisions")]
        files = sorted((ROOT / "docs" / "adr").glob("[0-9]*.md"))
        # ADR 0014 is of the version after 0.3.0, which the document does not describe yet (#20).
        records = [f"ADR {path.name[:4]}" for path in files]
        self.assertEqual([*found, "ADR 0014"], records)


class NumbersTest(unittest.TestCase):
    """AC2 and AC3: a number of the document is the one the code or the recorded file has."""

    @classmethod
    def setUpClass(cls):
        cls.design = read("design.md")

    def test_the_limits_of_an_order(self):
        self.assertEqual(
            [row[1] for row in table(self.design, "limits")],
            [
                f"1 to {proposals.TEXT_MAX} characters",
                f"1 to {catalogue.LINES_MAX}, each for another product",
                f"1 to {catalogue.QUANTITY_MAX}",
                f"1 to {catalogue.TOTAL_MAX_CENTS:,} cents",
                f"One address, at most {contract.RECIPIENT_MAX_CHARS} characters",
                f"{proposals.LIFETIME_S} s after the order was made",
                f"{constant('src/eoa/app/store.py', 'MAX_NOT_ENDED')}, over all users",
            ],
        )

    def test_the_numbers_stand_where_they_belong(self):
        found = sections(self.design)
        restarts = constant("src/eoa/runtime/supervisor.py", "MAX_RESTARTS")
        worker = constant("src/eoa/runtime/supervisor.py", "WORKER_TIMEOUT_S")
        answer = constant("src/eoa/runtime/client.py", "RUN_TIMEOUT_S")
        model = constant("src/eoa/model/live.py", "TOTAL_TIMEOUT_S")
        warm_up = constant("src/eoa/model/live.py", "WARM_UP_TIMEOUT_S")
        quiet = constant("src/eoa/app/web.py", "DELETE_QUIET_S")
        size = re.search(r"^MODEL_SIZE_BYTES=(\d+)$", text_of("docker/llm/pins.env"), re.M).group(1)
        for title, words in (
            ("Architecture", f"at most {restarts} times"),
            ("Architecture", f"longer than {worker:.0f} s"),
            ("How a Payment Is Made Once", f"at most {dedup.DEDUP_WAIT_S:.0f} s"),
            (ORDER_PATH, f"at most {answer:.0f} s for the answer"),
            (USE_OF_AI, f"{int(size):,} bytes"),
            # What version 0.3.0 had, which the document describes: ten products, consent text 2.
            (USE_OF_AI, "10 products"),
            (USE_OF_AI, f"after {model:.0f} s"),
            (USE_OF_AI, f"at most {warm_up:.0f} s"),
            (USE_OF_AI, f"temperature {order.TEMPERATURE}"),
            (
                "Accounts and Passwords",
                f"{passwords.PASSWORD_MIN} to {passwords.PASSWORD_MAX} characters",
            ),
            (
                "Accounts and Passwords",
                f"`n` = {passwords.N}, `r` = {passwords.R}, `p` = {passwords.P}",
            ),
            ("Accounts and Passwords", f"salt of {passwords.SALT_BYTES} random bytes"),
            ("Accounts and Passwords", f"At most {passwords.MAX_HASHES} hashes"),
            ("Accounts and Passwords", f"{sessions.TOKEN_BYTES * 8} random bits"),
            ("Accounts and Passwords", f"{sessions.LIFETIME_S // 3600} hours"),
            ("Accounts and Passwords", f"`{sessions.COOKIE}`"),
            ("Accounts and Passwords", f"`{sessions.CSRF_HEADER}`"),
            ("Consent", "version `2`"),
            ("Personal Information", f"at least {quiet:.0f} s ago"),
        ):
            with self.subTest(words):
                self.assertIn(words, found[title])

    def test_the_condition_of_the_fix_and_its_retries_are_stated(self):
        once = sections(self.design)["How a Payment Is Made Once"]
        self.assertRegex(once, r"service that restarts during a run[^#]*\\ref\{sec:limits\}")
        attempts = re.search(r"max_attempts=(\d+),", text_of("src/eoa/workloads/w1.py")).group(1)
        self.assertIn(f"at most {({'3': 'three'})[attempts]} times in all", once)

    def test_the_measurement_of_the_assistant_is_the_recorded_one(self):
        row = re.compile(r"^\| Orders: exact .*\n\|[-|]+\n\| (.*) \|$", re.M)
        cells = row.search(text_of(EVALUATION)).group(1).split(" | ")
        exact, _, _, refused, others, _, _, median, _, longest = cells
        count, orders = exact.split("/")
        body = sections(self.design)[USE_OF_AI]
        self.assertIn(f"{EVALUATION}\n", blocks(body))
        for words in (
            f"{count} of the {orders} orders",
            f"declined {refused}",
            f"all {others.split('/')[1]} texts",
            f"{median} s",
            f"{longest} s",
        ):
            with self.subTest(words):
                self.assertIn(words, body)

    def test_the_recorded_orders_are_those_of_the_recorded_run(self):
        # The page holds the version after 0.3.0, which repeated the order of the document's trial.
        page = text_of("docs/app/recorded-run.md")
        recorded = re.findall(
            r"^\| (The .*) \| (Off|On) \| (\d) \| \$\S+ \| (\d) \| yes \|$", page, re.M
        )
        (total,) = re.findall(r"^- \*\*The price, .*: \$(\S+)$", page, re.M)
        sums = re.search(r"The orders cost \$(\S+), and \$(\S+) was charged\.", page).groups()
        for amount in (total, *sums):
            self.assertIn(rf"\${amount}", self.design)
        found = [
            (failure, fix, charges, receipts)
            for failure, fix, charges, receipts, _ in table(self.design, "failures")
        ]
        self.assertEqual(found, recorded)
        self.assertEqual(len(found), 4)


if __name__ == "__main__":
    unittest.main()
