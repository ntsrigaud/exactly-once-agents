"""What the application's page does (tickets 5.5, #169, AC1 and AC4, and 5.6, #170, AC11), run in
Node.js.

`page_harness.js` runs `src/eoa/app/static/app.js` on the page's own elements, with a stand-in
for the document and for the server, and checks one scenario at a time: what a click sends, that
a double click confirms once, that a value holding markup stays text, what each outcome shows,
and that nothing of another payment or another user is left on the page.
No browser is started: the look of the page is for a person. Without `node` these tests skip;
`tests/unit/app/test_app_page.py` reads the files everywhere.

Run: make docker-test
"""

from __future__ import annotations

import json
import re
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
    "the_text_is_that_of_the_payment_shown_when_two_ended_alike",
    "the_text_says_whether_the_failed_payment_shown_was_charged",
    "a_poll_that_finds_nothing_new_is_not_read_out",
    "another_payment_s_card_is_not_left_while_the_next_is_read",
    "a_late_answer_of_the_model_is_not_shown_to_the_next_user",
    "a_late_confirmation_changes_nothing_for_the_next_user",
    "a_confirmation_takes_only_its_own_proposal_off_the_screen",
    "nothing_of_a_user_is_left_for_the_next",
    "a_late_list_is_not_shown_to_the_next_user",
    "an_older_list_does_not_replace_a_newer_one",
    "an_earlier_payment_s_result_is_labelled_after_a_refusal",
    "an_earlier_payment_s_result_is_labelled_until_the_new_one_is_confirmed",
    "a_payment_confirmed_before_a_newer_request_is_an_earlier_one",
    "an_application_that_cannot_be_reached_after_a_confirmation_is_said_and_tried_again",
    "what_cannot_be_read_is_not_said_of_another_payment_or_user",
    "a_payment_whose_confirmation_was_lost_is_an_earlier_one_after_a_new_request",
    "without_a_request_no_payment_is_called_an_earlier_one",
    "a_payment_whose_confirmation_was_lost_is_looked_for_and_shown",
    "a_payment_that_does_not_show_is_given_up_and_said",
    "another_payment_alike_is_not_taken_for_the_lost_one",
    "a_new_request_ends_the_search_for_a_lost_payment",
    "a_confirmation_lost_after_a_newer_request_is_said_and_takes_nothing_over",
    "a_result_that_was_read_stays_known_when_only_the_list_fails",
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

    def test_the_two_notices_say_what_the_scenarios_show_them_for(self) -> None:
        # The harness has the page's elements without their text, so the words are read here.
        page = " ".join((STATIC / "index.html").read_text(encoding="utf-8").split())
        for name, words in (
            ("result-earlier", ("earlier payment, not of your latest request",)),
            ("result-unread", ("cannot be reached", "keeps trying", "Do not pay again")),
        ):
            told = page.partition(f'id="{name}"')[2].partition("</p>")[0]
            for each in words:
                with self.subTest(name, words=each):
                    self.assertIn(each, told)

    def test_the_page_s_lifetime_of_a_proposal_is_the_server_s(self) -> None:
        # The page reads from it when a proposal was made, and so which payments are older.
        page = (STATIC / "app.js").read_text(encoding="utf-8")
        server = (STATIC.parent / "proposals.py").read_text(encoding="utf-8")
        here = re.findall(r"^const PROPOSAL_MS = (\d+) \* 1000;", page, re.M)
        self.assertEqual(here, re.findall(r"^LIFETIME_S = (\d+)$", server, re.M))
        self.assertEqual(len(here), 1)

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
