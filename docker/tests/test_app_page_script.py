"""What the application's page does (ticket 5.5, #169, AC1 and AC4), run in Node.js.

`page_harness.js` runs `src/eoa/app/static/app.js` on the page's own elements, with a stand-in
for the document and for the server, and checks one scenario at a time: what a click sends, that
a double click confirms once, that a value holding markup stays text, and what each outcome
shows. No browser is started: the look of the page is for a person. Without `node` these tests
skip; `tests/unit/app/test_app_page.py` reads the files everywhere.

Run: make docker-test
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATIC = HERE.parents[1] / "src" / "eoa" / "app" / "static"
HARNESS = HERE / "page_harness.js"
NODE = shutil.which("node")
SCENARIOS = (
    "confirms_what_is_shown",
    "a_double_click_confirms_once",
    "a_crash_without_the_fix_shows_two_charges",
    "every_value_is_shown_as_text",
    "a_refusal_shows_its_reason_and_offers_nothing_to_confirm",
    "busy_keeps_the_proposal",
    "an_old_proposal_is_taken_off_the_screen",
    "a_lost_answer_says_the_payment_may_have_started",
    "a_run_not_ended_is_read_again_until_it_has_ended",
    "an_account_is_created_with_the_consent_that_was_shown",
)


class Elements(HTMLParser):
    """The page's elements that have an id."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[dict[str, object]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if "id" in given:
            self.found.append({"id": given["id"], "tag": tag, "attrs": given})


@unittest.skipIf(NODE is None, "node is not installed on this host")
class PageScript(unittest.TestCase):
    def node(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(NODE), str(HARNESS), *arguments],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_the_list_here_is_the_harness_s(self) -> None:
        listed = self.node("", "", "--list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout), list(SCENARIOS))

    def test_each_scenario_of_the_page(self) -> None:
        page = Elements()
        page.feed((STATIC / "index.html").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as folder:
            elements = Path(folder) / "elements.json"
            elements.write_text(json.dumps(page.found), encoding="utf-8")
            for scenario in SCENARIOS:
                with self.subTest(scenario):
                    result = self.node(str(STATIC / "app.js"), str(elements), scenario)
                    self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
