"""The table that traces the course's guide names what exists (ticket 5.6, #170, AC1 and AC2).

`docs/guide-traceability.md` says for each of the guide's four requirements and seven items to
submit which files, tests and documents meet it. A test
is named there as `<path>::<name>`, and a file by its path from the repository's root, both in
backticks, so every name can be looked up here: a file that moves or a test that is renamed
fails until the table follows. The README's messages, versions and ports are held to the
application's in the same way (ticket 5b.4, #191), and so are the products, the prices and the
figures of the barista's measurement (ticket 6c.5, #245), and the walk's four cases to the charges
of the recorded run (ticket 6e.2, #273).

The image holds the ADRs and no other document, so these tests skip there; the native tier runs
them on a checkout.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
import unittest
from pathlib import Path

from eoa.model.order import REASONS
from eoa.model.wish import Choice, Wish, choose
from eoa.shop.catalogue import FACTS, MENU

ROOT = Path(__file__).resolve().parents[2]
TABLE = ROOT / "docs" / "guide-traceability.md"
# A document beside the table: where it is missing too, this is the image and no checkout.
GUIDE = ROOT / "docs" / "testing.md"
README = ROOT / "README.md"
ROW = re.compile(r"^\| ([RS]\d) \| (.*) \|$", re.M)
ADR = ROOT / "docs" / "adr" / "0014-the-cafe.md"
# The café's third measurement, of the code that is handed in: the figures come from its table.
MEASURED = "experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261231T030420Z.md"
# The version handed in is the café's; the last milestone keeps its older name (#294).
HANDED_IN = "v0.4.0"
MILESTONE = "M05 — Submission (v0.5.0)"
VIDEO = "https://youtu.be/pDyNkzvmQEY"
# The day on which the repository and its image became public (#23).
PUBLIC = "public since 2027-01-01 (#23)"
# The archive has no Git history, so the commit is given to `make up` there.
FROM_THE_ARCHIVE = "`make up EOA_GIT_SHA=$(cat COMMIT)`"
CRASH, LOST = "The agent crashes just after the payment", "The payment's reply is lost"
# How README.md and the table say the figures of its three parts.
FORMS = {
    "Orders read exactly": "{} of the {} plain orders",
    "Wishes understood": "{} of the {} wishes",
    "Follow-ups read exactly": "{} of the {} follow-ups",
}
TOP = ("src/", "tests/", "docker/", "deploy/", "docs/", "experiments/", ".github/")
AT_THE_ROOT = ("Makefile", "README.md", "pyproject.toml", "uv.lock")
# The guide itself is the maintainer's and is not in the repository.
NOT_COMMITTED = ("docs/Announcement01-TermPorjectGuide.pdf",)


# The text at https://www.apache.org/licenses/LICENSE-2.0.txt, byte for byte (#23, AC7).
APACHE_2_0 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"


def named(text: str) -> list[str]:
    """What stands in backticks, outside links' targets."""
    return re.findall(r"`([^`\n]+)`", text)


def section(text: str, title: str) -> str:
    """The body of the `## <title>` section of `text`."""
    return text.partition(f"\n## {title}\n")[2].partition("\n## ")[0]


def counts() -> dict[str, tuple[str, str]]:
    """How many of how many, for each part of the bar that the measurement's table counts so."""
    table = (ROOT / MEASURED).read_text(encoding="utf-8")
    rows = re.findall(r"^\| ([^|]+) \| (\d+) of (\d+) \| at least ", table, re.M)
    return {part: (found, of) for part, found, of in rows}


def dollars(cents: int) -> str:
    return f"${cents // 100}.{cents % 100:02}"


def defined(path: Path, name: str) -> bool:
    form = rf"^\s*async {name}\(" if path.suffix == ".js" else rf"^\s*(?:async )?def {name}\("
    return re.search(form, path.read_text(encoding="utf-8"), re.M) is not None


@unittest.skipUnless(TABLE.exists() or GUIDE.exists(), "the image holds no document but the ADRs")
class TheLicence(unittest.TestCase):
    """#23, AC7."""

    def setUp(self) -> None:
        self.cited = (ROOT / "CITATION.cff").read_text(encoding="utf-8")

    def test_the_file_is_the_unchanged_text_of_the_apache_license(self) -> None:
        text = (ROOT / "LICENSE").read_bytes()
        self.assertEqual(hashlib.sha256(text).hexdigest(), APACHE_2_0)

    def test_the_project_and_the_citation_name_the_same_licence(self) -> None:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project.get("license"), "Apache-2.0")
        self.assertEqual(re.findall(r"^license: (.+)$", self.cited, re.M), ["Apache-2.0"])

    def test_the_readme_says_what_it_covers_and_what_has_a_licence_of_its_own(self) -> None:
        text = section(README.read_text(encoding="utf-8"), "License")
        given = re.findall(r'^ +(?:- )?given-names: "(.+)"$', self.cited, re.M)
        family = re.findall(r'^ +(?:- )?family-names: "(.+)"$', self.cited, re.M)
        self.assertEqual((len(given), len(family)), (1, 1))
        for words in (
            f"Copyright 2026-2027 {given[0]} {family[0]}",
            "[Apache License 2.0](LICENSE)",
            "Qwen2.5-3B-Instruct",
            "Qwen RESEARCH LICENSE AGREEMENT",
        ):
            with self.subTest(words):
                self.assertIn(words, text)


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

    def test_each_requirement_names_tests(self) -> None:
        for number in ("R1", "R2", "R3", "R4"):
            with self.subTest(number):
                self.assertIn("::", self.rows[number][-1])

    def test_the_milestones_have_their_names(self) -> None:
        self.assertIn("M04 — Café (v0.4.0)", self.text)
        self.assertIn(MILESTONE, self.text)

    def test_the_version_handed_in_is_named_and_no_later_one(self) -> None:
        # #294, AC5: the milestone's name is the only place where a later version stands.
        self.assertIn(f"{HANDED_IN} is the version handed in", self.text)
        self.assertNotIn("0.5.0", self.text.replace(MILESTONE, ""))

    def test_the_video_is_in_the_archive_and_none_is_built_without_it(self) -> None:
        # #294, AC5: the page is read inside the archive, which `scripts/bundle.sh` builds.
        video = self.rows["S7"][-1]
        self.assertIn("folder `video/`", video)
        self.assertIn("`scripts/bundle.sh` builds no archive without it", video)
        self.assertIn(
            "`docker/tests/test_bundle_script.py::"
            "test_ac4_each_missing_file_is_named_and_all_at_once`",
            video,
        )

    def test_what_was_handed_in_is_said_as_done(self) -> None:
        # #21: the release, the bundle, the report and the video are no steps to come any more.
        self.assertNotIn("At the release", self.text)
        state = self.text.partition("\n## ")[0]
        self.assertIn("handed in on 2026-12-31", state)
        self.assertIn("no image files", state)
        for number in ("S1", "S3", "S4", "S6", "S7"):
            with self.subTest(number):
                self.assertIn("**Handed in** on 2026-12-31", self.rows[number][-1])

    def test_the_video_s_address_is_where_a_reader_looks_for_it(self) -> None:
        # #21, AC1.
        for name, text in (
            ("README.md", README.read_text(encoding="utf-8").partition("\n## ")[0]),
            ("the submission", (ROOT / "docs/submission/README.md").read_text(encoding="utf-8")),
            ("row S7", self.rows["S7"][-1]),
        ):
            with self.subTest(name):
                self.assertIn(VIDEO, text)

    def test_the_repository_and_the_image_are_public_and_nothing_is_to_come(self) -> None:
        # #23, AC6. #22, AC4: a test on a clean machine is not claimed, which the maintainer's own
        # test has replaced.
        self.assertNotIn("**Not yet**", self.text)
        for title, text in (
            ("the state", self.text.partition("\n## ")[0]),
            ("row S3", self.rows["S3"][-1]),
            ("What Is Still Missing", self.section("What Is Still Missing")),
        ):
            with self.subTest(title):
                self.assertIn(PUBLIC, text)
                self.assertNotIn("private", text)
                if title != "row S3":
                    self.assertIn("not tried on a clean machine", text)

    def test_each_document_that_says_where_ci_runs_says_the_runners_of_today(self) -> None:
        # #23, AC6.
        guide = GUIDE.read_text(encoding="utf-8")
        for name, text in (
            ("the state", self.text.partition("\n## ")[0]),
            ("the testing guide", guide.partition("\n## ")[0]),
        ):
            with self.subTest(name):
                for words in ("GitHub-hosted runners", "2027-01-01", "ADR 0004"):
                    self.assertIn(words, text)
        adr = (ROOT / "docs/adr/0004-self-hosted-runner-classes.md").read_text(encoding="utf-8")
        self.assertRegex(adr.partition("\n## ")[0], r"(?m)^\*\*Amended\*\*: 2027-01-01 \(.*#23\)")
        decision = adr.partition("\n## Decision\n")[2].partition("\n## ")[0]
        amended = decision.partition("(amended 2027-01-01")[2]
        for words in (
            *("GitHub-hosted runners", "have been public since 2027-01-01"),
            *('"ubuntu-24.04-arm"', '"macos-latest"', '"ubuntu-latest"'),
            "run 53108288987",  # of runners-smoke.yml, which the ADR asks for after a change
        ):
            with self.subTest("ADR 0004", words=words):
                self.assertIn(words, amended)
        # No job of eoa CI is said to run on a machine it has left.
        (native,) = re.findall(r"^\| Native \|.*$", guide, re.M)
        for machine in ("GB10", "MacBook"):
            self.assertNotIn(machine, native)

    def test_the_adrs_that_called_the_repository_private_are_amended(self) -> None:
        # #23, AC6. ADR 0011 had left a premise to this ticket: Docker and Compose on the image.
        for name, wanted in (
            ("0001-mvp-scope-and-delivery.md", ("ADR 0004, amended",)),
            (
                "0011-compose-launcher-stays-local.md",
                (
                    *("holds for the Paddock classes only", "No CI job runs Compose"),
                    *("Docker Server 29.4.2 and Docker Compose 5.1.3", "(#22)"),
                ),
            ),
        ):
            text = (ROOT / "docs" / "adr" / name).read_text(encoding="utf-8")
            with self.subTest(name):
                self.assertRegex(
                    text.partition("\n## ")[0], r"(?m)^\*\*Amended\*\*: 2027-01-01 \(.*#23\)"
                )
                decision = text.partition("\n## Decision\n")[2].partition("\n## ")[0]
                lines = [each for each in decision.splitlines() if "(amended 2027-01-01," in each]
                (amended,) = lines
                for words in ("public since 2027-01-01", "GitHub-hosted runners", *wanted):
                    self.assertIn(words, amended)

    def test_the_record_of_going_public_is_kept(self) -> None:
        # #23: AC1, the search for secrets; AC3, the hosts and the pull requests from outside;
        # AC5, that the guide asks for none of it. The steps themselves were made by hand.
        adr = (ROOT / "docs/adr/0004-self-hosted-runner-classes.md").read_text(encoding="utf-8")
        amended = adr.partition("(amended 2027-01-01, ticket")[2].partition("\n\n")[0]
        for name, text, words in (
            ("AC1", amended, "gitleaks 8.30.1 on 2,734 commits, pull requests included"),
            ("AC1", amended, "two hits, both false"),
            ("AC3", amended, "subscriptions are removed from the four hosts"),
            ("AC3", amended, "needs the maintainer's approval before its workflows run"),
            ("AC5", self.section("What Is Still Missing"), "which the guide does not ask for"),
        ):
            with self.subTest(name, words=words):
                self.assertIn(words, text)

    def where_it_ran(self) -> dict[str, str]:
        """The part of each document that says what was tried on which machine."""
        readme = section(README.read_text(encoding="utf-8"), "Start the Application")
        guide = GUIDE.read_text(encoding="utf-8")
        return {
            "README.md": readme.partition("\n### Where It Has Run\n")[2].partition("\n### ")[0],
            "the testing guide": guide.partition("\n### Where the Application Has Run\n")[
                2
            ].partition("\n## ")[0],
            "the table": self.section("What Is Still Missing"),
        }

    def test_the_test_of_the_package_is_told_with_its_machine_and_its_sums(self) -> None:
        # #22, AC1 to AC3: one order of $64.50, paid twice on x86_64 on the day it was handed in.
        # #316, AC6: each sum is held with its setting of the fix, so that the two cannot change
        # places unseen.
        sums = {
            "README.md": ("With the fix off the customer paid $129.00, and with it on $64.50",),
            "the testing guide": (
                'Fix off, at 23:17 Taipei time: "You paid twice", $129.00.',
                'Fix on, at 23:21: "Paid", charged once, $64.50.',
            ),
            "the table": ("the customer paid $129.00 with the fix off and $64.50 with it on",),
        }
        for name, text in self.where_it_ran().items():
            told = [line for line in text.splitlines() if "ThinkPad X270" in line]
            told = [line for line in told if "2026-12-31" in line and "v0.4.0" in line]
            with self.subTest(name):
                self.assertEqual(len(told), 1)
                for words in (*sums[name], "SSH tunnel", "two and a half minutes"):
                    self.assertIn(words, told[0])
                if name != "the table":
                    self.assertIn("`ac98dc9`", told[0])
        met = self.rows["S4"][-1]
        for words in (
            *("ThinkPad X270", "#22"),
            "an order of $64.50 with a crash just after the payment "
            "cost $129.00 with the fix off and $64.50 with it on",
        ):
            with self.subTest("row S4", words=words):
                self.assertIn(words, met)

    def test_the_times_of_the_barista_on_x86_64_have_their_days(self) -> None:
        # #316, AC6: the row knew the two fast answers alone, and gave them no day.
        met = self.rows["R2"][-1]
        for words in (
            "on the ThinkPad X270",
            # Two of the four were sent by a script (#23, AC6).
            "read four orders of four correctly",
            "two on 2026-12-29, in 8.3 and 16.4 s",
            "two on 2026-12-31, in about two and a half minutes each",
        ):
            with self.subTest(words):
                self.assertIn(words, met)

    def test_what_the_test_of_the_package_left_out_is_said(self) -> None:
        # #22, AC4.
        for name, text in self.where_it_ran().items():
            (left,) = [line for line in text.splitlines() if "**Not tested" in line] or [""]
            for words in (
                *("fresh Docker Engine", "new user", "without the network", "lost reply on x86_64"),
                *("`check`", "`smoke`", "`verify`"),
                "`sh scripts/reproduce.sh app`",
            ):
                with self.subTest(name, words=words):
                    self.assertIn(words, left)
            for words in ("`load`", "`demo`"):
                with self.subTest(name, words=words):
                    self.assertNotIn(words, left)

    def test_load_and_demo_from_the_package_are_told_with_what_they_showed(self) -> None:
        # #23, AC4: the facts in full stand once, in the testing guide.
        ending = "2 charges without the fix, 1 with it"
        digest = "1e80c8c39a6c76ff41637d8556d12a205ac900eb06941b5221009b9df597e70b"
        full = (f"ghcr.io/ntsrigaud/eoa-app@sha256:{digest}", "27.4 to 33.8 s", "was not measured")
        for name, text in self.where_it_ran().items():
            told = [line for line in text.splitlines() if "`demo`" in line]
            with self.subTest(name):
                self.assertEqual(len(told), 1)
                for words in (
                    "On 2027-01-01 the maintainer ran `sh scripts/reproduce.sh load`",
                    *("ThinkPad X270", ending),
                    *(full if name == "the testing guide" else ()),
                ):
                    self.assertIn(words, told[0])
                self.assertNotIn("No output", told[0])
        reproduce = (ROOT / "docs" / "REPRODUCE.md").read_text(encoding="utf-8")
        for words in ("On 2027-01-01 `load` and then `demo` ran", "'LIBARCHIVE.xattr.com.apple."):
            with self.subTest("the reproduction guide", words=words):
                self.assertIn(words, reproduce)

    def test_no_document_says_what_the_test_of_the_package_has_changed(self) -> None:
        # #22, AC3: sentences that were true before 2026-12-31.
        reproduce = ROOT / "docs" / "REPRODUCE.md"
        for path, old in (
            (GUIDE, "none of the three had been run for real"),
            (GUIDE, "**The café** has taken payments on the Mac only"),
            (TABLE, "No payment was made with either version there"),
            (TABLE, "**A payment of the shop on x86_64.**"),
            (reproduce, "will replace each by a measured one"),
        ):
            with self.subTest(path.name, old=old):
                self.assertEqual(path.read_text(encoding="utf-8").count(old), 0)

    def test_make_up_has_the_commit_wherever_the_package_was_started_with_it(self) -> None:
        for name, text in self.where_it_ran().items():
            for line in text.splitlines():
                if "v0.4.0" in line and "`make up" in line:
                    with self.subTest(name):
                        self.assertEqual(line.count("`make up"), line.count(FROM_THE_ARCHIVE))
        self.assertIn(FROM_THE_ARCHIVE, self.where_it_ran()["README.md"])

    def test_each_item_names_what_meets_it(self) -> None:
        self.assertNotIn("NOT YET FILLED", self.text)
        for number in ("S1", "S2", "S3", "S4", "S5", "S6", "S7"):
            with self.subTest(number):
                self.assertTrue(named(self.rows[number][-1]), f"{number} names nothing")

    def test_the_use_of_ai_is_the_barista_with_its_measurement(self) -> None:
        # #245, AC3: R2 is met by the barista, and the figures are those of its table.
        met = self.rows["R2"][-1]
        self.assertIn("barista", met)
        self.assertNotIn("assistant", re.sub(r"`[^`]+`", "", met))
        for path in ("src/eoa/model/order.py", "src/eoa/model/words.py", "src/eoa/model/wish.py"):
            self.assertIn(f"`{path}`", met)
        self.assertEqual(
            re.findall(r"`(experiments/model/results/orders-[^`]+\.md)`", met), [MEASURED]
        )
        for part, form in FORMS.items():
            with self.subTest(part):
                self.assertIn(form.format(*counts()[part]), met)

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
                self.assertNotIn("recorded yet", text)

    def test_what_the_recorded_run_covers_is_said_with_what_came_after_it(self) -> None:
        # #273, AC4: the record of #245 stays, so the guide says which parts it speaks for.
        guide = GUIDE.read_text(encoding="utf-8")
        run = guide.partition("\n### The Recorded Run\n")[2].partition("\n### ")[0]
        covers = run.partition("\n**What it covers.** ")[2].partition("\n\n")[0]
        paths = [each for each in named(covers) if each.startswith(TOP)]
        self.assertGreater(len(paths), 5)
        for path in paths:
            with self.subTest(path):
                self.assertTrue((ROOT / path).exists(), f"{path} does not exist")
        after = run.partition("\n**What it does not cover.** ")[2].partition("\n\n")[0]
        for words in ("`src/eoa/app/static/`", "#284", "`336578a`", "2, 1, 2 and 1"):
            with self.subTest(words):
                self.assertIn(words, after)

    def test_one_laptop_has_one_name(self) -> None:
        # The ThinkPad X270 is the laptop with the i5-6300U (ADR 0004).
        for path in (TABLE, GUIDE, README):
            with self.subTest(path.name):
                self.assertIn("ThinkPad X270 (i5-6300U", path.read_text(encoding="utf-8"))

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
        # The page shows the server's sentences as they are (#295).
        page = "\n".join(REASONS.values())
        port = self.value(r"^EOA_APP_PORT \?= (\d+)$", self.make)
        return "\n".join(
            (
                # Its function `say` prints `up: ` before each message.
                self.machine.replace("${port}", port).replace('say "', 'say "up: '),
                pull.replace("${tries}", self.value(r"^PULL_TRIES \?= (\d+)$", self.make)),
                fetch.replace("{TRIES}", self.value(r"^TRIES = (\d+)$", fetch)),
                page,
                self.make.replace("$$port", port).replace("$(IT_ID)", "local"),
            )
        )

    def test_every_message_it_quotes_is_one_the_application_gives(self) -> None:
        table = self.start.partition("\n### If It Does Not Work\n")[2].partition("\n### ")[0]
        cells = re.findall(r"^\| (.*?) \| .* \|$", table, re.M)[1:]
        messages = [message for cell in cells for message in named(cell)]
        self.assertGreaterEqual(len(messages), 5)
        printed = re.findall(r"^(?:app|up): .*$", self.start, re.M)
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
        shown = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (
                *sorted(static.glob("*.html")),
                *sorted(static.glob("*.js")),
                ROOT / "src/eoa/app/timeline.py",
                ROOT / "src/eoa/shop/catalogue.py",
            )
        )
        # What the page puts together from a text and a value.
        shown = shown.replace("${often(charges)}", "twice").replace("${money(value)}", "$5.00")
        caffeine = FACTS["caffeine"]["no"]
        shown += f"\n{caffeine[:1].upper()}{caffeine[1:]}"  # what a press asks for has a capital
        labels = re.findall(r"\*\*(.+?)\*\*", walk)
        for label in (
            *("Create the account", "What are you in the mood for?", "No caffeine", "no caffeine"),
            *("Add", "Something sweet", "That\u2019s all", "Your card statement", "Again"),
            *("Fix off", "Fix on", CRASH, LOST),
        ):
            with self.subTest(label):
                self.assertIn(label, labels)
        for each in (*labels, *re.findall(r'"([^"\n]+)"', walk)):
            with self.subTest(each):
                # The button to pay has the order's total after its word.
                self.assertIn(re.sub(r"^Pay \$[\d.]+$", "Pay", each), shown)

    def test_the_walk_s_products_and_sums_are_the_menu_s(self) -> None:
        # #245, AC1: a reader sees these products and prices, whatever the model's own words.
        walk = self.start.partition("\n### 4. ")[2].partition("\n### 7. Stop It\n")[0]

        def listed(choice: Choice) -> str:
            *most, last = (
                f"{each.product.name} for {dollars(each.product.price_cents)}"
                for each in choice.products
            )
            return f"{', '.join(most)} and {last}"

        wish = choose(Wish(served="hot", strength="mild", max_cents=500))
        # What was refused with a press stays refused: also when something sweet is asked for.
        refused = choose(Wish(served="hot", strength="mild", caffeine="no", max_cents=500))
        sweet = choose(Wish(group="bakery", caffeine="no"))
        for choice in (wish, refused, sweet):
            with self.subTest(listed(choice)):
                self.assertEqual(choice.more, 0)
                self.assertIn(listed(choice), walk)
        first = MENU["siesta"].price_cents + 2 * MENU["cookie"].price_cents
        mug = MENU["mug"].price_cents
        for words in (
            f"**Pay {dollars(first)}**",
            f"**Pay {dollars(mug)}**",
            f"{dollars(2 * mug)} instead of {dollars(mug)}",
            f"5 orders and 7 charges. The orders cost {dollars(first + 4 * mug)}, and the customer"
            f" paid {dollars(first + 6 * mug)}",
        ):
            with self.subTest(words):
                self.assertIn(words, walk)

    def test_the_four_cases_have_the_charges_of_the_recorded_run(self) -> None:
        # #273, AC2: the walk's table, the record's and the four orders of the testing guide.
        walk = self.start.partition("\n### 6. ")[2].partition("\n### ")[0]
        said = {"2": "You paid twice", "1": "Paid"}
        page = (ROOT / "docs/app/recorded-run.md").read_text(encoding="utf-8")
        form = rf"^\| ({CRASH}|{LOST}) \| (Off|On) \| (\d) \|"
        recorded = [
            (f"Fix {fix.lower()}", failure, said[charges], charges)
            for failure, fix, charges in re.findall(form, page, re.M)
        ]
        self.assertEqual([each[-1] for each in recorded], ["2", "1", "2", "1"])
        shown = rf"(Fix off|Fix on) \| ({CRASH}|{LOST}) \| ([^|]+)"
        self.assertEqual(re.findall(rf"^\| {shown} \| (\d) \|$", walk, re.M), recorded)
        guide = GUIDE.read_text(encoding="utf-8")
        checked = re.findall(rf"^\| \d \| {shown} \|", guide, re.M)
        self.assertEqual(checked, [each[:-1] for each in recorded])

    def test_what_the_walk_types_was_measured_to_be_read_right(self) -> None:
        walk = self.start.partition("\n### 4. ")[2].partition("\n### 5. ")[0]
        rows = (ROOT / MEASURED).read_text(encoding="utf-8").lower().splitlines()
        for text, verdict in (
            ("Something warm, not too strong, under $5", "| none | understood |"),
            # The two products that "Something sweet" has shown just before.
            ("two of the cookies", "after sunrise, cookie | 2 cookie | 2 cookie | none | exact |"),
        ):
            with self.subTest(text):
                self.assertIn(text, walk)
                (row,) = [row for row in rows if f"`{text.lower()}`" in row]
                self.assertIn(verdict, row)

    def test_the_figures_of_the_barista_are_those_of_the_table_and_of_the_record(self) -> None:
        # #245, AC4: README.md, ADR 0014 and the measurement's own table agree.
        said = self.start.partition("\n### What the Barista Can and Cannot Do\n")[2]
        said = said.partition("\n### ")[0]
        self.assertIn(f"]({MEASURED})", said)
        record = ADR.read_text(encoding="utf-8").partition("\n**The third round, ")[2]
        record = record.partition("\n### 10. ")[0]
        self.assertIn(MEASURED, record)
        self.assertEqual({*FORMS} - {*counts()}, set())
        for part, form in FORMS.items():
            with self.subTest(part):
                found, of = counts()[part]
                self.assertIn(form.format(found, of), said)
                self.assertIn(f"| {part} | {found} of {of} | ", record)
        table = (ROOT / MEASURED).read_text(encoding="utf-8")
        median = self.value(r"^- \*\*Seconds for a text\*\*: median ([\d.]+),", table)
        # The computer was busy with other work, so README.md rounds the time.
        self.assertIn(f"about {float(median):.1f} seconds", said)
        self.assertIn(f"{median} s", record)
        bar = self.value(r"^\| Orders read exactly \| [^|]+ \| at least (\d+) \|", table)
        self.assertIn(f"The bar was {bar}", said)
        wrong = self.value(r"^- \*\*Orders with a wrong basket and a mark\*\*: (\d+),", table)
        self.assertIn(f"{wrong} wrong baskets, both with a note", said)
        self.assertIn("| Orders: wrong baskets without a mark | 0 |", table)
        no_line = r"^\| Texts that are no order: no line given \| (\d+ of \d+) \|"
        self.assertEqual(self.value(no_line, table), "10 of 10")
        self.assertIn("None of the 10 texts that are no order", said)
        # Where It Has Run names the commit that was measured.
        commit = self.value(r"measured commit `([0-9a-f]{7})`", record)
        ran = README.read_text(encoding="utf-8").partition("\n### Where It Has Run\n")[2]
        ran = ran.partition("\n### ")[0]
        self.assertEqual(
            self.value(r"The barista was measured [^.]*, at commit `([0-9a-f]{7})`\.", ran), commit
        )

    def test_each_screenshot_is_shown_at_its_place(self) -> None:
        # #245, AC1: the part of README.md that tells what the picture shows.
        text = README.read_text(encoding="utf-8")
        shown = {
            "cafe-storefront.png": section(text, "The Application"),
            "cafe-barista.png": text.partition("\n### 4. ")[2].partition("\n### ")[0],
            "cafe-paid-twice.png": text.partition("\n### 5. ")[2].partition("\n### ")[0],
            "cafe-operations.png": text.partition("\n### 6. ")[2].partition("\n### ")[0],
        }
        self.assertEqual({path.name for path in (ROOT / "docs/app").glob("*.png")}, {*shown})
        for name, part in shown.items():
            with self.subTest(name):
                self.assertRegex(part, rf"!\[[^\]]{{40,}}\]\(docs/app/{re.escape(name)}\)")

    def test_every_link_and_every_image_is_there_and_an_image_has_words(self) -> None:
        text = README.read_text(encoding="utf-8")
        for mark, words, target in re.findall(r"(!?)\[([^\]]*)\]\(([^)#]+)\)", text):
            if not target.startswith("https://"):
                with self.subTest(target):
                    self.assertTrue((ROOT / target).is_file(), f"{target} does not exist")
                    self.assertTrue(words or not mark, f"{target} has no alternative text")

    def test_the_barista_has_its_name_in_the_readme_and_the_testing_guide(self) -> None:
        # What is quoted, bold or in backticks is a text of the application or a name in the code.
        for path in (README, GUIDE):
            text = path.read_text(encoding="utf-8")
            for old in ("Use the example", "Add it to my basket"):
                with self.subTest(path.name, old=old):
                    self.assertEqual(text.count(old), 0)
            own = re.sub(r'```.*?\n```|`[^`\n]+`|\*\*[^*\n]+\*\*|"[^"\n]+"', "", text, flags=re.S)
            with self.subTest(path.name):
                self.assertEqual(re.findall(r"(?i).{0,30}assistant.{0,30}", own), [])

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
