"""The table that traces the course's guide names what exists (ticket 5.6, #170, AC1 and AC2).

`docs/guide-traceability.md` says for each of the guide's four requirements and seven items to
submit which files, tests and documents meet it, or which ticket of milestone M04 will. A test
is named there as `<path>::<name>`, and a file by its path from the repository's root, both in
backticks, so every name can be looked up here: a file that moves or a test that is renamed
fails until the table follows. The README's messages, versions and ports are held to the
application's in the same way (ticket 5b.4, #191).

The image holds the ADRs and no other document, so these tests skip there; the native tier runs
them on a checkout. They import nothing of `eoa`.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TABLE = ROOT / "docs" / "guide-traceability.md"
# A document beside the table: where it is missing too, this is the image and no checkout.
GUIDE = ROOT / "docs" / "testing.md"
README = ROOT / "README.md"
ROW = re.compile(r"^\| ([RS]\d) \| (.*) \|$", re.M)
M04 = ("#19", "#20", "#21", "#22", "#23")
TOP = ("src/", "tests/", "docker/", "deploy/", "docs/", "experiments/", ".github/")
AT_THE_ROOT = ("Makefile", "README.md", "pyproject.toml", "uv.lock")
# The guide itself is the maintainer's and is not in the repository.
NOT_COMMITTED = ("docs/Announcement01-TermPorjectGuide.pdf",)


def named(text: str) -> list[str]:
    """What stands in backticks, outside links' targets."""
    return re.findall(r"`([^`\n]+)`", text)


def section(text: str, title: str) -> str:
    """The body of the `## <title>` section of `text`."""
    return text.partition(f"\n## {title}\n")[2].partition("\n## ")[0]


def defined(path: Path, name: str) -> bool:
    form = rf"^\s*async {name}\(" if path.suffix == ".js" else rf"^\s*(?:async )?def {name}\("
    return re.search(form, path.read_text(encoding="utf-8"), re.M) is not None


@unittest.skipUnless(TABLE.exists() or GUIDE.exists(), "the image holds no document but the ADRs")
class TheTable(unittest.TestCase):
    def setUp(self) -> None:
        self.text = TABLE.read_text(encoding="utf-8")
        self.rows = {
            number: [cell.strip() for cell in cells.split(" | ")]
            for number, cells in ROW.findall(self.text)
        }

    def section(self, title: str) -> str:
        return section(self.text, title)

    def test_it_has_the_four_requirements_and_the_seven_items_once_each(self) -> None:
        self.assertEqual(
            [number for number, _ in ROW.findall(self.text)],
            ["R1", "R2", "R3", "R4", "S1", "S2", "S3", "S4", "S5", "S6", "S7"],
        )

    def test_every_file_it_names_exists(self) -> None:
        paths = [each for each in named(self.text) if "::" not in each]
        paths = [each for each in paths if each.startswith(TOP) or each in AT_THE_ROOT]
        self.assertGreater(len(paths), 20)
        for path in paths:
            if path not in NOT_COMMITTED:
                with self.subTest(path):
                    self.assertTrue((ROOT / path).exists(), f"{path} does not exist")

    def test_every_link_leads_to_a_file(self) -> None:
        for link in re.findall(r"\]\((\.[^)#]+)", self.text):
            with self.subTest(link):
                self.assertTrue((TABLE.parent / link).exists(), f"{link} does not exist")

    def test_every_test_it_names_is_defined_in_its_file(self) -> None:
        tests = [each for each in named(self.text) if "::" in each]
        self.assertGreater(len(tests), 30)
        for each in tests:
            with self.subTest(each):
                path, _, name = each.partition("::")
                self.assertTrue((ROOT / path).is_file(), f"{path} does not exist")
                self.assertTrue(defined(ROOT / path, name), f"{path} defines no {name}")

    def test_no_test_is_named_without_its_file(self) -> None:
        for each in named(self.text):
            if re.match(r"test_\w+", each):
                self.fail(f"`{each}` is named without its path")

    def test_each_requirement_names_tests_and_is_left_to_no_ticket(self) -> None:
        for number in ("R1", "R2", "R3", "R4"):
            with self.subTest(number):
                met = self.rows[number][-1]
                self.assertIn("::", met)
                self.assertNotIn("**Not yet**", met)

    def test_each_item_names_what_meets_it_or_the_ticket_of_m04_that_will(self) -> None:
        self.assertNotIn("NOT YET FILLED", self.text)
        for number in ("S1", "S2", "S3", "S4", "S5", "S6", "S7"):
            with self.subTest(number):
                met, _, later = self.rows[number][-1].partition("**Not yet**")
                self.assertTrue(named(met) or later, f"{number} names nothing")
                if later:
                    waits_for = re.findall(r"#\d+", later)
                    self.assertTrue(waits_for, later)
                    self.assertEqual([each for each in waits_for if each not in M04], [])

    def test_the_use_of_ai_is_the_shop_s_assistant_with_its_measurement(self) -> None:
        # #210, AC4: R2 is met by the assistant, and the figures are those of its table.
        met = self.rows["R2"][-1]
        self.assertIn("`src/eoa/model/order.py`", met)
        (table,) = re.findall(r"`(experiments/model/results/orders-[^`]+\.md)`", met)
        measured = (ROOT / table).read_text(encoding="utf-8")
        (exact,) = re.findall(r"(\d+) of the 30 orders", met)
        self.assertRegex(measured, rf"\b{exact}(?:/| of (?:the )?)30\b")

    def test_the_recorded_run_is_named_by_the_commit_of_its_page(self) -> None:
        # #210: each document that says which run is recorded says the one the page holds.
        page = (ROOT / "docs/app/recorded-run.md").read_text(encoding="utf-8")
        (commit,) = re.findall(r"^\| Commit \| ([0-9a-f]{40}) \|$", page, re.M)
        guide = GUIDE.read_text(encoding="utf-8")
        for name, text in (
            ("S4", self.rows["S4"][-1]),
            ("What Is Still Missing", self.section("What Is Still Missing")),
            (
                "The Recorded Run",
                guide.partition("\n### The Recorded Run\n")[2].partition("\n### ")[0],
            ),
            (
                "Where It Has Run",
                README.read_text(encoding="utf-8")
                .partition("\n### Where It Has Run\n")[2]
                .partition("\n## ")[0],
            ),
        ):
            with self.subTest(name):
                self.assertIn(f"`{commit[:7]}`", text)

    def test_every_place_personal_information_is_stored_is_named(self) -> None:
        # AC2: the tables the application creates, and the eight a run writes to.
        stored = self.section("Where Personal Information Is Stored")
        made = (ROOT / "src/eoa/app/postgres.py").read_text(encoding="utf-8")
        own = re.findall(r"CREATE TABLE IF NOT EXISTS (app_\w+)", made)
        self.assertEqual(len(own), 6)
        # #205, AC9: each has a row of its own, with what it holds and a test of its deletion.
        for table in own:
            with self.subTest(table):
                rows = re.findall(rf"^\| `{table}` \| (.+) \| (.+) \|$", stored, re.M)
                self.assertEqual(len(rows), 1)
                holds, goes = rows[0]
                self.assertGreater(len(holds.split()), 3)
                self.assertRegex(goes, r"the deletion test|`tests/integration/\w+\.py::test_\w+`")
        deletion = (ROOT / "tests/unit/app/test_app_deletion.py").read_text(encoding="utf-8")
        of_a_run = re.findall(r'^\s+\("(\w+)", "(?:run_id|thread_id)"\),$', deletion, re.M)
        self.assertEqual(len(of_a_run), 8)
        for table in (*own, *of_a_run):
            with self.subTest(table):
                self.assertIn(f"`{table}`", stored)
        for place in ("model service", "command line", "browser", "Logs", "password of Postgres"):
            with self.subTest(place):
                self.assertIn(place, stored)

    def test_what_is_not_protected_is_said_for_each_item_of_the_adr(self) -> None:
        adr = (ROOT / "docs/adr/0012-application-accounts-consent-and-live-model.md").read_text(
            encoding="utf-8"
        )
        listed = adr.partition("\n### 8. ")[2].partition("\n### ")[0]
        items = re.findall(r"^- \*\*", listed, re.M)
        said = re.findall(r"^- \*\*", self.section("What Is Not Protected"), re.M)
        self.assertEqual(len(said), len(items))


@unittest.skipUnless(README.exists() or GUIDE.exists(), "the image holds no document but the ADRs")
class TheReadme(unittest.TestCase):
    """What README.md tells a grader is what the application says (ticket 5b.4, #191)."""

    def setUp(self) -> None:
        self.start = section(README.read_text(encoding="utf-8"), "Start the Application")
        self.make = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.machine = (ROOT / "docker/machine.sh").read_text(encoding="utf-8")

    def value(self, form: str, text: str) -> str:
        found = re.search(form, text, re.M)
        self.assertIsNotNone(found, form)
        return found.group(1)

    def sources(self) -> str:
        """The texts the messages come from, with the values of a start without arguments."""
        pull = (ROOT / "docker/pull.sh").read_text(encoding="utf-8")
        fetch = (ROOT / "docker/llm/fetch.py").read_text(encoding="utf-8")
        page = (ROOT / "src/eoa/model/validate.py").read_text(encoding="utf-8")
        port = self.value(r"^EOA_APP_PORT \?= (\d+)$", self.make)
        return "\n".join(
            (
                # Its function `say` prints `app-up: ` before each message.
                self.machine.replace("${port}", port).replace('say "', 'say "app-up: '),
                pull.replace("${tries}", self.value(r"^PULL_TRIES \?= (\d+)$", self.make)),
                fetch.replace("{TRIES}", self.value(r"^TRIES = (\d+)$", fetch)),
                page,
                self.make.replace("$(EOA_APP_PORT)", port).replace("$(IT_ID)", "local"),
            )
        )

    def test_every_message_it_quotes_is_one_the_application_gives(self) -> None:
        table = self.start.partition("\n### If It Does Not Work\n")[2].partition("\n### ")[0]
        cells = re.findall(r"^\| (.*?) \| .* \|$", table, re.M)[1:]
        messages = [message for cell in cells for message in named(cell)]
        self.assertGreaterEqual(len(messages), 5)
        printed = re.findall(r"^app(?:-up)?: .*$", self.start, re.M)
        self.assertEqual(len(printed), 3)
        sources = self.sources()
        for message in (*messages, *printed):
            # `...` stands for a name that differs from one machine to another.
            for part in message.split("..."):
                with self.subTest(message):
                    self.assertTrue(part.strip() in sources, f"no source holds {part!r}")

    def test_every_label_the_walk_names_is_on_the_pages(self) -> None:
        # #210, AC3: from the first order to the stop, what is bold is a label or a title of one
        # of the two pages, and what is quoted is a text they show.
        walk = self.start.partition("\n### 4. ")[2].partition("\n### 7. Stop It\n")[0]
        static = ROOT / "src/eoa/app/static"
        names = ("index.html", "operations.html", "shop.js", "operations.js", "app.js")
        shown = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (
                *(static / name for name in names),
                ROOT / "src/eoa/app/timeline.py",
                ROOT / "src/eoa/shop/catalogue.py",
            )
        ).replace("${often(charges)}", "twice")
        labels = re.findall(r"\*\*(.+?)\*\*", walk)
        for label in ("Add it to my basket", "Fix off", "Fix on", "Your card statement"):
            self.assertIn(label, labels)
        for each in (*labels, *re.findall(r'"([^"\n]+)"', walk)):
            with self.subTest(each):
                # The button to pay has the order's total after its word.
                self.assertIn(re.sub(r"^Pay \$[\d.]+$", "Pay", each), shown)

    def test_the_oldest_engine_it_names_is_the_one_the_start_asks_for(self) -> None:
        needs = self.value(r"^NEEDS_ENGINE=(\d+)$", self.machine)
        self.assertEqual(re.findall(r"Docker Engine (\d+) or later", self.start), [needs])

    def test_the_longest_wait_for_the_model_is_the_adapter_s(self) -> None:
        live = (ROOT / "src/eoa/model/live.py").read_text(encoding="utf-8")
        bound = self.value(r"^TOTAL_TIMEOUT_S\b[^=]*= (\d+)", live)
        self.assertEqual(re.findall(r"waits at most (\d+) seconds", self.start), [bound])

    def test_the_tunnel_has_the_same_port_at_both_ends(self) -> None:
        # The application accepts the `Host` values of EOA_APP_PORT alone.
        port = self.value(r"^EOA_APP_PORT \?= (\d+)$", self.make)
        ends = re.findall(r"^ssh -L (\d+):127\.0\.0\.1:(\d+) ", self.start, re.M)
        self.assertEqual(ends, [(port, port)])


if __name__ == "__main__":
    unittest.main()
