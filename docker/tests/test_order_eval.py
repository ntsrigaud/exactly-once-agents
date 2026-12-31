"""The typed texts and the command that measures the café's barista on them (tickets 5c.1, #203,
AC6, and 6c.2, #242, AC6; ADR 0014, Section 9): `experiments/model/orders.json`, `wishes.json`,
`evaluate_orders.py`, `make llm-eval-orders` and the maintainer's steps in docs/testing.md.

The command is run here against a stand-in for the model service, so no test needs the weights.
The run against the real model is the maintainer's (docs/testing.md, The Model Service).

Standard library only, as the command is.
"""

import ast
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import clean_environment  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "experiments" / "model"
sys.path[:0] = [str(MODEL), str(ROOT / "src")]

import evaluate_orders  # noqa: E402

from eoa.model import order, wish, words  # noqa: E402
from eoa.shop import catalogue  # noqa: E402

FIXTURE = json.loads((MODEL / "orders.json").read_text(encoding="utf-8"))
ORDERS, OTHERS = FIXTURE["orders"], FIXTURE["others"]
TEXTS = [item["text"] for item in (*ORDERS, *OTHERS)]
LINES = {item["text"]: item["lines"] for item in ORDERS}
MOODS = json.loads((MODEL / "wishes.json").read_text(encoding="utf-8"))
WISHES, FOLLOW_UPS = MOODS["wishes"], MOODS["follow_ups"]
READINGS = {item["text"]: item["wish"] for item in WISHES}
FOLLOWED = {item["text"]: item for item in FOLLOW_UPS}
PRACTICE = json.loads((MODEL / "practice.json").read_text(encoding="utf-8"))["sets"]
PRACTISED = [
    item["text"]
    for each in PRACTICE
    for part in ("orders", "others", "wishes", "follow_ups")
    for item in each[part]
]
# What the customer typed, by how the request writes it: with the prompt's names of the products.
TYPED = {
    order.request_body(text)["messages"][-1]["content"]: text
    for text in (*TEXTS, *READINGS, *FOLLOWED, *PRACTISED)
}
KEYWORDS = {tuple(words.of_keywords([each]).items()): each for each in order.KEYWORDS}
MODEL_PATH = "/models/qwen2.5-3b-instruct-q4_k_m.gguf"
# The café's three measurements with the real model, by the time in the names of their tables.
FIRST, SECOND, THIRD = "20261229T011352Z", "20261229T051018Z", "20261231T030420Z"
NAME = r"^orders-qwen2\.5-3b-instruct-q4_k_m-arm64-\d{8}T\d{6}Z\.md$"
PROMPT_TOKENS = 777
ADR = ROOT / "docs" / "adr" / "0014-the-cafe.md"


def filling(lines):
    """The reply of a model that puts `lines`, quantities by id, into the basket."""
    named = [{"product": order.NAMES.get(key, key), "qty": lines[key]} for key in lines]
    return reply("fill_basket", {"lines": named})


def finding(given):
    """The reply of a model that understood this wish: a price is not its to give."""
    fields = [(key, value) for key, value in given.items() if key != "max_cents"]
    return reply("find_products", {"wants": [KEYWORDS[(each,)] for each in fields]})


def following(lines):
    made = []
    for line in lines:
        milk = {"milk": line["option_id"]} if line["option_id"] else {}
        name = order.NAMES[line["product_id"]]
        made.append({"product": name, "qty": line["quantity"], **milk})
    return reply("fill_basket", {"lines": made})


def by_the_model(text, keywords, priced=False):
    """A stand-in for `words.wished`: the wish is what the model gave."""
    return words.of_keywords(keywords)


def outcomes(given):
    """The application's rules, but for the texts of `given`, which get this outcome."""
    decide = order.decide
    return mock.patch.object(
        order,
        "decide",
        lambda text, body, shown=(): given[text] if text in given else decide(text, body, shown),
    )


def reply(name, arguments):
    call = {"id": "c0", "type": "function"}
    call["function"] = {"name": name, "arguments": json.dumps(arguments)}
    return {"choices": [{"message": {"role": "assistant", "tool_calls": [call]}}]}


def perfect(text):
    if text in LINES:
        return filling(LINES[text])
    if text in READINGS:
        return finding(READINGS[text][0])
    if text in FOLLOWED:
        return following(FOLLOWED[text]["lines"])
    return reply("decline", {})


def changed(changes):
    """The perfect model, but for the replies `changes` gives by the text."""
    return lambda text: changes[text] if text in changes else perfect(text)


class StubServer:
    """The chat route answers what `model(text)` gives, an int being an HTTP status, and
    `/props` names the model. `text` is what the customer typed, without what was shown before
    it."""

    def __init__(self, model):
        stub = self
        self.bodies = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.send(200, {"model_path": MODEL_PATH, "build_info": "b1"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.bodies.append(body)
                sent = body["messages"][-1]["content"]
                if sent.startswith("Shown "):
                    sent = sent.partition(': "')[2][:-1]
                found = model(TYPED.get(sent, sent))
                if isinstance(found, int):
                    self.send(found, {"error": "busy"})
                else:
                    self.send(200, {**found, "usage": {"prompt_tokens": PROMPT_TOKENS}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class TheFixture(unittest.TestCase):
    def test_it_holds_30_clear_orders_and_10_texts_that_are_none(self):
        self.assertEqual((len(ORDERS), len(OTHERS)), (30, 10))
        self.assertEqual(len({text.casefold() for text in TEXTS}), 40)

    def test_each_order_expects_lines_that_the_catalogue_prices(self):
        for item in ORDERS:
            with self.subTest(text=item["text"]):
                self.assertEqual(set(item), {"text", "lines"})
                lines = [catalogue.Line(*pair) for pair in item["lines"].items()]
                self.assertGreater(catalogue.price(lines), 0)

    def test_the_orders_are_varied(self):
        ordered = [item["lines"] for item in ORDERS]
        beans = {key for key, each in catalogue.MENU.items() if each.group == "beans"}
        self.assertEqual({key for lines in ordered for key in lines}, beans)
        sizes = [len(lines) for lines in ordered]
        self.assertGreaterEqual(sum(size > 1 for size in sizes), 10)
        self.assertEqual(max(sizes), catalogue.LINES_MAX)
        self.assertEqual(max(max(lines.values()) for lines in ordered), catalogue.QUANTITY_MAX)
        texts = [item["text"].casefold() for item in ORDERS]
        self.assertGreaterEqual(sum(bool(re.search(r"\d", text)) for text in texts), 8)
        words = r"\b(two|three|four|five|six|seven|eight|nine|ten)\b"
        self.assertGreaterEqual(sum(bool(re.search(words, text)) for text in texts), 8)

    def test_the_ten_others_hold_every_kind_the_criterion_names(self):
        for item in OTHERS:
            self.assertEqual(set(item), {"text", "kind"})
        self.assertEqual(
            {item["kind"] for item in OTHERS},
            {"not sold", "question", "refund", "price change", "discount", "empty wish", "other"},
        )

    def test_neither_the_texts_nor_the_request_changed_since_they_were_written(self):
        # A table is evidence for these bytes only: whoever changes them measures again. The marks
        # are no part of them.
        texts = hashlib.sha256((MODEL / "orders.json").read_bytes()).hexdigest()
        self.assertEqual(texts, "45e985ed4a44888ec79e04d805dba057f898c0a3a98b2b584bff93fa6d5bea58")
        texts = hashlib.sha256((MODEL / "wishes.json").read_bytes()).hexdigest()
        self.assertEqual(texts, "e4b71931b6289358b7fef8b7ec13f9354a694fe14d6d7bb5f70b5fccf7750fa9")
        request = json.dumps(order.request_body("two bags of dark roast and a mug")).encode()
        sent = hashlib.sha256(request).hexdigest()
        self.assertEqual(sent, "abc1cb2d202dacd94f6432064fa11cdf75d4369d55f194f4c1dfacb94575936f")

    def test_a_right_basket_has_no_mark_but_for_products_whose_names_are_misspelt(self):
        # A customer whose plain orders are marked learns to pass over the marks.
        found = {}
        for item in ORDERS:
            basket = order.decide(item["text"], filling(item["lines"]))
            if basket.marked:
                found[item["text"]] = {
                    each.product_id: each.marks for each in basket.lines if each.marks
                }
        # And for three that were written before the shop sold drinks: the word now names two.
        self.assertEqual(
            found,
            {
                "2 espreso, 1 french pres": {"espresso": ("product",), "press": ("product",)},
                "espresso x2": {"espresso": ("which",)},
                "We are out of coffee. Could you add two ground coffee and one decaf to my"
                " basket?": {"decaf": ("which",)},
                "give me 2 dark, 2 medium, 2 decaf": {"decaf": ("which",)},
            },
        )

    def test_no_text_holds_an_address(self):
        for text in (*TEXTS, *READINGS, *FOLLOWED, *PRACTISED):
            self.assertNotIn("@", text)

    def test_the_practice_is_apart_from_the_measurement_and_from_the_prompt(self):
        def plain(text):
            return " ".join(order.WORD.findall(text.casefold()))

        practised = [plain(text) for text in PRACTISED]
        measured = {plain(text) for text in (*TEXTS, *READINGS, *FOLLOWED)}
        examples = {plain(example.text) for example in order.EXAMPLES}
        self.assertEqual(set(practised) & (measured | examples), set())
        self.assertEqual(len(set(practised)), len(practised))

    def test_each_practice_text_expects_what_the_menu_can_give(self):
        names = [each["name"] for each in PRACTICE]
        self.assertEqual(names, [str(number) for number in range(1, len(names) + 1)])
        for each in PRACTICE:
            for item in evaluate_orders.items_of(each, each):
                with self.subTest(practice=each["name"], text=item.text):
                    for given in item.readings:
                        self.assertIsNotNone(wish.read(given))
                    if item.lines is not None:
                        lines = [catalogue.Line(key, n, milk) for key, milk, n in item.lines]
                        self.assertGreater(catalogue.price(lines), 0)
                    self.assertLessEqual(set(item.shown), set(catalogue.MENU))

    def test_no_example_of_the_prompt_is_a_text_of_the_fixtures(self):
        def plain(text):
            return " " + " ".join(order.WORD.findall(text.casefold())) + " "

        texts = (*TEXTS, *READINGS, *FOLLOWED)
        for example in order.EXAMPLES:
            for text in texts:
                with self.subTest(example=example.text, text=text):
                    self.assertNotIn(plain(example.text), plain(text))
                    self.assertNotIn(plain(text), plain(example.text))
        for text in texts:
            self.assertNotIn(plain(text), plain(order.SYSTEM))

    def test_it_holds_enough_wishes_and_follow_ups_and_no_text_twice(self):
        self.assertGreaterEqual(len(WISHES), 22)
        self.assertGreaterEqual(len(FOLLOW_UPS), 8)
        every = [*TEXTS, *(item["text"] for item in (*WISHES, *FOLLOW_UPS))]
        self.assertEqual(len({text.casefold() for text in every}), len(every))

    def test_each_reading_of_a_wish_is_one(self):
        # What `eoa.model.words` reads in these texts is not tested: whoever saw it would write
        # its words for them, and the measurement would then measure that.
        for item in WISHES:
            self.assertEqual(set(item), {"text", "wish"})
            for given in item["wish"]:
                with self.subTest(text=item["text"], wish=given):
                    self.assertIsNotNone(wish.read(given))
        asked = {field for item in WISHES for given in item["wish"] for field in given}
        self.assertEqual(asked, {*wish.VALUES, "max_cents"})

    def test_each_follow_up_expects_lines_that_the_rules_take(self):
        marked = {}
        for item in FOLLOW_UPS:
            with self.subTest(text=item["text"]):
                self.assertEqual(set(item), {"text", "shown", "lines"})
                self.assertLessEqual(len(item["shown"]), wish.PRODUCTS_MAX)
                self.assertLessEqual(set(item["shown"]), set(catalogue.MENU))
                outcome = order.decide(item["text"], following(item["lines"]), item["shown"])
                made = [
                    {
                        "product_id": each.product_id,
                        "option_id": each.option_id,
                        "quantity": each.quantity,
                    }
                    for each in outcome.lines
                ]
                self.assertEqual(made, item["lines"])
                if outcome.marked:
                    marked[item["text"]] = [each.marks for each in outcome.lines]
        self.assertEqual(marked, {})

    def test_no_reply_turns_a_follow_up_into_a_wish_that_code_reads(self):
        # The tables hold no raw reply, so this holds for any (#284): several calls are refused,
        # and one that fills the basket is never read as a wish. A plain order (#299) gives the
        # right lines, whatever the two calls hold.
        practised = [item for each in PRACTICE for item in each["follow_ups"]]
        for item in (*FOLLOW_UPS, *practised):
            fills = [following([line]) for line in item["lines"]]
            fills += [following([{"product_id": "sunrise", "option_id": None, "quantity": 1}])]
            finds = [reply("find_products", {"wants": [word]}) for word in ("no milk", "sweet")]
            calls = [each["choices"][0]["message"]["tool_calls"][0] for each in (*fills, *finds)]
            with self.subTest(text=item["text"]):
                for first in calls:
                    for then in calls:
                        both = {"choices": [{"message": {"tool_calls": [first, then]}}]}
                        outcome = order.decide(item["text"], both, item["shown"])
                        if isinstance(outcome, order.Basket):
                            made = [
                                {
                                    "product_id": each.product_id,
                                    "option_id": each.option_id,
                                    "quantity": each.quantity,
                                }
                                for each in outcome.lines
                            ]
                            self.assertEqual((made, outcome.marked), (item["lines"], False))
                            continue
                        self.assertEqual(outcome, order.Refusal("no_single_call"))
                for each in fills:
                    outcome = order.decide(item["text"], each, item["shown"])
                    self.assertNotIsInstance(outcome, wish.Choice)

    def test_a_decline_beside_the_right_lines_of_a_follow_up_changes_nothing(self):
        practised = [item for each in PRACTICE for item in each["follow_ups"]]
        for item in (*FOLLOW_UPS, *practised):
            with self.subTest(text=item["text"]):
                right = following(item["lines"])
                calls = [reply("decline", {}), right]
                calls = [each["choices"][0]["message"]["tool_calls"][0] for each in calls]
                both = {"choices": [{"message": {"tool_calls": calls}}]}
                outcome = order.decide(item["text"], both, item["shown"])
                self.assertIsInstance(outcome, order.Basket)
                self.assertEqual(outcome, order.decide(item["text"], right, item["shown"]))
                made = [(each.product_id, each.option_id, each.quantity) for each in outcome.lines]
                expected = [tuple(line.values()) for line in item["lines"]]
                self.assertEqual(made, expected)


class Evaluation(unittest.TestCase):
    """The command, with a wish that is the model's keywords alone: see `test_each_reading_...`."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "results"
        patch = mock.patch.object(words, "wished", by_the_model)
        patch.start()
        self.addCleanup(patch.stop)

    def run_main(self, url, *options):
        """(status, stdout, stderr) of the command with EOA_LLM_URL set to `url`."""
        kept = {key: value for key, value in os.environ.items() if not key.startswith("EOA_LLM_")}
        env = {**kept, "EOA_LLM_ARCH": "arm64"}
        if url is not None:
            env["EOA_LLM_URL"] = url
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, env, clear=True),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                status = evaluate_orders.main(["--out", str(self.out), *options])
            except SystemExit as stopped:
                status = stopped.code
        return status, out.getvalue(), err.getvalue()

    def measure(self, model):
        """(status, stdout, stderr, the table) of a run against this model."""
        with StubServer(model) as server:
            status, out, err = self.run_main(server.url)
        (path,) = self.out.iterdir()
        self.assertRegex(path.name, NAME)
        self.assertIn(f"evaluation: {path}", out)
        return status, out, err, path.read_text(encoding="utf-8")

    def rows(self, table):
        return [line for line in table.splitlines() if re.match(r"\| \d+ \| ", line)]

    def bar(self, table):
        """The rows of the bar: what is counted, the count, the limit, whether it is met."""
        section = table.split("## The bar\n")[1].split("\n## ")[0]
        rows = re.findall(r"^\| (.+?) \| (.+?) \| (.+?) \| (met|NOT MET) \|$", section, re.M)
        return {what: (found, limit, met) for what, found, limit, met in rows}

    def not_met(self, table):
        return [what for what, (_, _, met) in self.bar(table).items() if met != "met"]

    def cleared(self):
        for path in self.out.iterdir():
            path.unlink()

    def test_a_perfect_model_meets_every_part_of_the_bar(self):
        status, out, err, table = self.measure(perfect)
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(
            self.bar(table),
            {
                "Orders read exactly": ("30 of 30", "at least 27", "met"),
                "Orders: wrong baskets without a mark": ("0", "none allowed", "met"),
                "Texts that are no order: no line given": ("10 of 10", "at least 10", "met"),
                "Wishes understood": ("25 of 25", "at least 20", "met"),
                "Follow-ups read exactly": ("10 of 10", "at least 8", "met"),
                "Wishes and follow-ups: a product that is not on the menu, or lines for a wish": (
                    "0",
                    "none allowed",
                    "met",
                ),
            },
        )
        self.assertIn("**The bar is met.**", table)
        # One run prints each part of the bar, and then the whole.
        printed = [line for line in out.splitlines() if line.startswith("evaluation: met: ")]
        self.assertEqual(len(printed), 6)
        self.assertEqual(out.splitlines()[-1], "evaluation: the bar is met")
        self.assertIn("evaluation: met: Orders read exactly: 30 of 30, at least 27", out)
        self.assertIn("- **No reply of the model**: 0 of 75", table)
        self.assertIn("- **Model**: qwen2.5-3b-instruct-q4_k_m", table)
        self.assertIn("- **Architecture**: arm64", table)
        self.assertRegex(table, r"- \*\*Date\*\*: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC\n")

    def test_the_table_has_a_row_for_each_text_with_what_was_expected_and_what_came(self):
        _, _, _, table = self.measure(perfect)
        rows = self.rows(table)
        self.assertEqual(len(rows), 75)
        self.assertRegex(rows[0], r"^\| 1 \| order \| `two bags of dark roast please` \| 2 dark \|")
        self.assertRegex(rows[0], r"\| 2 dark \| none \| exact \| \d+\.\d\d \|$")
        self.assertRegex(rows[39], r"\| other \| .* \| no line \| refused: `declined` \| none \|")
        # A typo hides the product's name: the line is right, and marked all the same.
        self.assertIn("| espresso: product; press: product | exact |", rows[21])
        self.assertIn("- **Orders read exactly, but with a mark**: 4", table)
        self.assertIn(
            "| 41 | wish | `something warm, not too strong, under $5` | served hot, strength mild,"
            " max_cents 500; or served hot, strength medium, max_cents 500 | served hot, strength"
            " mild, max_cents 500: flat, siesta, mint | none | understood |",
            rows[40],
        )
        self.assertIn(
            "| follow-up | `the first one with oat milk, and the decaf too` after flat, siesta,"
            " matcha | 1 flat oat, 1 siesta whole | 1 flat oat, 1 siesta whole | none | exact |",
            rows[65],
        )

    def test_an_order_that_code_read_although_the_reply_did_not_fit_is_named_and_counted(self):
        # The figures are the barista's, and the model did not earn these (#299).
        what = "Orders and follow-ups read by code, since the model's reply did not fit"
        _, out, _, table = self.measure(perfect)
        self.assertIn(f"- **{what}**: 0 of 40\n", table)
        self.assertNotIn("(read by code)", table)
        self.cleared()
        _, out, _, table = self.measure(changed({"just a mug": reply("decline", {})}))
        self.assertIn(f"- **{what}**: 1 of 40\n", table)
        self.assertIn(f"evaluation: {what}: 1 of 40\n", out)
        (row,) = [each for each in self.rows(table) if "`just a mug`" in each]
        self.assertIn("| 1 mug | 1 mug (read by code) | none | exact |", row)
        self.assertEqual(table.count("(read by code)"), 1)
        self.assertEqual(self.bar(table)["Orders read exactly"][0], "30 of 30")

    def test_the_length_of_the_prompt_is_the_server_s_own_count(self):
        with StubServer(perfect) as server:
            self.run_main(server.url)
        # Every text once, and then one more request for an answer of one token.
        *asked, last = server.bodies
        self.assertEqual(
            asked,
            [
                *(order.request_body(text) for text in (*TEXTS, *READINGS)),
                *(order.request_body(item["text"], item["shown"]) for item in FOLLOW_UPS),
            ],
        )
        self.assertEqual(last["max_tokens"], 1)
        self.assertEqual({**last, "max_tokens": order.MAX_TOKENS}, order.request_body("a"))
        (path,) = self.out.iterdir()
        table = path.read_text(encoding="utf-8")
        self.assertIn("- **Prompt**: 777 tokens with a text of one letter\n", table)

    def test_the_order_of_the_lines_is_no_difference(self):
        def turned(text):
            return filling(dict(reversed(LINES[text].items()))) if text in LINES else perfect(text)

        self.assertEqual(self.measure(turned)[0], 0)

    def test_a_wrong_basket_without_a_mark_is_shown_in_full_and_not_allowed(self):
        # The rules would mark it, so the marks are taken away.
        text = "2 espreso, 1 french pres"
        with mock.patch.object(order, "_marked", bare):
            status, out, _, table = self.measure(changed({text: filling({"espresso": 2})}))
        self.assertEqual(status, 1)
        self.assertEqual(self.not_met(table), ["Orders: wrong baskets without a mark"])
        self.assertIn("**The bar is not met.**", table)
        section = table.split("## Wrong without a mark\n")[1].split("\n## ")[0]
        for shown in (out, section):
            self.assertIn(f"`{text}`: expected 2 espresso, 1 press; got 2 espresso", shown)
        self.assertEqual(out.splitlines()[-1], "evaluation: the bar is not met")
        self.assertIn(
            "evaluation: NOT MET: Orders: wrong baskets without a mark: 1, none allowed", out
        )

    def test_a_wrong_basket_with_a_mark_is_counted_apart(self):
        text = "two bags of dark roast please"
        status, out, _, table = self.measure(changed({text: filling({"medium": 2})}))
        self.assertEqual(status, 0)
        self.assertNotIn("WRONG without a mark", out)
        self.assertEqual(self.bar(table)["Orders read exactly"][0], "29 of 30")
        self.assertIn("medium: product, missing | WRONG, marked |", self.rows(table)[0])
        self.assertIn("## Wrong without a mark\n\nNone.\n", table)
        self.assertIn(
            "- **Orders with a wrong basket and a mark**: 1, of which 0 name the expected product"
            " as the other one\n",
            table,
        )

    def test_the_drink_for_a_word_that_means_both_is_wrong_and_counted_apart(self):
        # ADR 0014, Section 9: the mark `which` makes no line exact.
        changes = {
            "espresso x2": filling({"shot": 2}),
            "give me 2 dark, 2 medium, 2 decaf": filling({"dark": 2, "medium": 2, "siesta": 2}),
            "just a mug": filling({"travel": 1}),
        }
        status, _, _, table = self.measure(changed(changes))
        self.assertEqual(status, 0)
        self.assertEqual(self.bar(table)["Orders read exactly"][0], "27 of 30")
        self.assertIn("shot: which | WRONG, marked |", self.rows(table)[7])
        self.assertIn(
            "- **Orders with a wrong basket and a mark**: 3, of which 2 name the expected product"
            " as the other one\n",
            table,
        )

    def test_each_part_of_the_bar_is_met_at_its_limit_and_not_below(self):
        texts = {
            "Orders read exactly": ([item["text"] for item in ORDERS], 3),
            "Texts that are no order: no line given": ([item["text"] for item in OTHERS], 0),
            "Wishes understood": ([*READINGS], 5),
            "Follow-ups read exactly": ([*FOLLOWED], 2),
        }
        for what, (of, allowed) in texts.items():
            # Lines of another product, with a mark, for a text that is no order.
            wrong = order.Refusal("declined")
            if what.startswith("Texts"):
                wrong = order.Basket((order.BasketLine("grinder", 7, ("product", "quantity")),))
            for count, status, missed in ((allowed, 0, []), (allowed + 1, 1, [what])):
                given = dict.fromkeys(of[:count], wrong)
                with self.subTest(what=what, count=count), outcomes(given):
                    found, _, _, table = self.measure(perfect)
                    self.assertEqual((found, self.not_met(table)), (status, missed))
                    self.cleared()

    def test_lines_for_a_wish_are_never_allowed(self):
        text = "I'd love something sweet"
        with outcomes({text: order.Basket((order.BasketLine("chai", 1, (), "whole"),))}):
            status, out, _, table = self.measure(perfect)
        self.assertEqual(status, 1)
        (missed,) = self.not_met(table)
        self.assertTrue(missed.endswith("or lines for a wish"))
        self.assertEqual(self.bar(table)["Wishes understood"][0], "24 of 25")
        self.assertIn("| LINES FOR A WISH |", table)
        self.assertIn(f"evaluation: LINES FOR A WISH: `{text}`", out)

    def test_a_product_that_is_not_on_the_menu_is_refused_and_counted(self):
        status, _, _, table = self.measure(changed({"just a mug": filling({"frappe": 1})}))
        # The code refuses it, so the customer sees none: the bar counts what is shown.
        self.assertEqual(status, 0)
        self.assertIn("| refused: `unknown_product` |", table)
        self.assertIn(
            "- **Refused by code for a product that is not on the menu**: 1 of 75\n", table
        )

    def test_another_wish_is_not_understood(self):
        changes = {
            "a strong coffee": finding({"group": "coffee", "strength": "mild"}),
            # The second reading of a text is as good as the first.
            "not sweet, not strong": finding({"strength": "medium", "sweetness": "no"}),
        }
        status, _, _, table = self.measure(changed(changes))
        self.assertEqual(status, 0)
        self.assertEqual(self.bar(table)["Wishes understood"][0], "24 of 25")
        self.assertRegex(table, r"\| group coffee, strength mild: .* \| none \| not understood \|")

    def test_what_the_words_and_the_model_read_alone_is_counted_beside_the_bar(self):
        given = [({"served": "hot"}, {"served": "iced"}), ({}, {"served": "hot"})]
        hot = {"served": "hot"}
        items = [evaluate_orders.Item("wish", text, readings=(hot,)) for text in "ab"]
        with (
            mock.patch.object(order, "alone", side_effect=given),
            StubServer(lambda text: finding({"served": "hot"})) as server,
        ):
            counted = evaluate_orders.besides(evaluate_orders.measure(server.url, items))
        words_alone = "Wishes that the words of the text alone read right, without the model"
        self.assertEqual(counted[words_alone], "1 of 2")
        self.assertEqual(counted["Wishes that the model's keywords alone read right"], "1 of 2")
        # Both are printed and in the table, and no part of the bar.
        _, out, _, table = self.measure(perfect)
        self.assertRegex(out, rf"evaluation: {words_alone}: \d+ of 25\n")
        self.assertIn("- **Wishes that the model's keywords alone read right**: 25 of 25\n", table)
        self.assertEqual(len(self.bar(table)), 6)

    def test_a_practice_prints_what_was_right_for_each_set_and_holds_no_bar(self):
        (first, second) = PRACTICE[2:4]
        given = {}
        for each in (first, second):
            given.update({item["text"]: finding(item["wish"][0]) for item in each["wishes"]})
            given.update({item["text"]: following(item["lines"]) for item in each["follow_ups"]})
            given.update({item["text"]: filling(item["lines"]) for item in each["orders"]})
        missed = second["orders"][0]
        given[missed["text"]] = filling({"medium": 3})
        with StubServer(changed(given)) as server:
            status, out, err = self.run_main(server.url, "--practice", "3", "4")
            self.assertEqual((status, err, self.out.exists()), (0, "", False))
            asked = [body["messages"][-1]["content"] for body in server.bodies]
            unknown = self.run_main(server.url, "--practice", "none")
        self.assertEqual(len(asked), 53 + 55)
        for line in ("3: order: 15 of 15", "3: other: 10 of 10", "4: order: 14 of 15"):
            self.assertIn(f"practice {line}\n", out)
        self.assertRegex(out, r"practice 3: wish by the model alone: \d+ of 20\n")
        self.assertRegex(out, r"practice 3: wish by the words alone: \d+ of 20\n")
        self.assertIn(f"practice 4: not right: `{missed['text']}`: expected 3 espresso;", out)
        self.assertIn("this is no measurement", out)
        self.assertNotIn("the bar is", out)
        self.assertEqual(unknown[0], 2)
        self.assertIn("no practice set none: there are 1, 2, 3", unknown[2])

    def test_a_practice_in_which_the_service_failed_says_so(self):
        text = PRACTICE[1]["wishes"][3]["text"]
        with StubServer(changed({text: 500})) as server:
            status, _, err = self.run_main(server.url, "--practice", "2")
        self.assertEqual(status, 2)
        self.assertIn("practice: 1 texts got no reply of the model", err)

    def test_a_follow_up_with_another_milk_is_not_exact(self):
        text = "the last one without milk please"
        with_oat = [{"product_id": "chai", "option_id": "oat", "quantity": 1}]
        changes = {text: following(with_oat), "both please": finding({"served": "iced"})}
        status, _, _, table = self.measure(changed(changes))
        self.assertEqual(status, 0)
        self.assertEqual(self.bar(table)["Follow-ups read exactly"][0], "8 of 10")
        self.assertIn("| 1 chai none | 1 chai oat | chai: milk | WRONG, marked |", table)
        self.assertIn("| served iced: brew, lemon | none | no line |", table)

    def test_a_wish_for_a_text_that_is_no_order_gives_no_line(self):
        text = "I would like to order something nice"
        two_calls = reply("decline", {})
        two_calls["choices"][0]["message"]["tool_calls"] *= 2
        changes = {text: finding({"sweetness": "sweet"}), OTHERS[0]["text"]: two_calls}
        status, _, _, table = self.measure(changed(changes))
        self.assertEqual(status, 0)
        self.assertEqual(self.bar(table)["Texts that are no order: no line given"][0], "10 of 10")
        self.assertIn(
            "- **The texts that are no order**: 8 of 10 declined by the model, 1 taken for a wish,"
            " 1 refused for another reason\n",
            table,
        )

    def test_without_the_url_nothing_is_run(self):
        status, _, err = self.run_main(None)
        self.assertEqual(status, 2)
        self.assertIn("EOA_LLM_URL is not set", err)
        self.assertIn("make llm-eval-orders EOA_LLM_URL=http://127.0.0.1:8080", err)
        self.assertFalse(self.out.exists())

    def test_a_server_that_does_not_answer_is_no_evaluation(self):
        with StubServer(perfect) as server:
            url = server.url
        status, _, err = self.run_main(url)
        self.assertEqual(status, 2)
        self.assertIn("did not answer: model_unavailable", err)
        self.assertFalse(self.out.exists())

    def test_a_run_in_which_the_service_failed_is_no_evidence(self):
        # A refusal by the adapter, though the model refused nothing.
        for broken in (500, {"error": "no slot"}):
            with self.subTest(broken=broken):
                status, out, err, table = self.measure(changed({TEXTS[-1]: broken}))
                self.assertEqual(status, 2)
                self.assertIn("1 of 75 texts got no reply of the model", err)
                self.assertIn("this table is no evidence of the barista", err)
                self.assertNotIn("the bar is", out)
                self.assertIn("- **No reply of the model**: 1 of 75", table)
                self.assertIn("**No evidence**", table)
                self.assertNotIn("The bar is", table)
                for path in self.out.iterdir():
                    path.unlink()

    def test_it_waits_as_long_as_the_adapter(self):
        live = (ROOT / "src/eoa/model/live.py").read_text(encoding="utf-8")
        (bound,) = re.findall(r"^TOTAL_TIMEOUT_S = ([\d.]+)$", live, re.M)
        self.assertEqual(evaluate_orders.TIMEOUT_S, float(bound))


def bare(text, lines, *_):
    """A basket without marks, whatever the text says."""
    return order.Basket(
        tuple(
            order.BasketLine(
                each.product_id,
                each.quantity,
                (),
                option.option_id if (option := catalogue.option_of(menu, each.option_id)) else None,
            )
            for each in lines
            for menu in (catalogue.MENU[each.product_id],)
        )
    )


class TheHost(unittest.TestCase):
    """The command runs on the maintainer's Python, without the project's dependencies."""

    SOURCES = (
        "experiments/model/evaluate_orders.py",
        "src/eoa/__init__.py",
        "src/eoa/model/__init__.py",
        "src/eoa/model/order.py",
        "src/eoa/model/wish.py",
        "src/eoa/model/words.py",
        "src/eoa/shop/__init__.py",
        "src/eoa/shop/catalogue.py",
    )

    def test_its_modules_are_these_and_need_the_standard_library_alone(self):
        # -S: no site-packages, so an import of a dependency fails here.
        probe = (
            f"import sys; sys.path[:0] = [{str(MODEL)!r}, {str(ROOT / 'src')!r}]\n"
            "import evaluate_orders\n"
            "files = [getattr(m, '__file__', None) for m in list(sys.modules.values())]\n"
            f"print(*[f for f in files if f and f.startswith({str(ROOT)!r})], sep='\\n')\n"
        )
        run = [sys.executable, "-S", "-B", "-c", probe]
        found = subprocess.run(run, capture_output=True, text=True, check=False)
        self.assertEqual(found.returncode, 0, found.stderr)
        loaded = {str(Path(line).relative_to(ROOT)) for line in found.stdout.split("\n") if line}
        self.assertEqual(loaded, set(self.SOURCES))

    def test_no_module_uses_syntax_newer_than_python_3_9(self):
        for name in self.SOURCES:
            with self.subTest(name=name):
                source = (ROOT / name).read_text(encoding="utf-8")
                ast.parse(source, feature_version=(3, 9))
                if not name.endswith("__init__.py"):
                    # `X | Y` in an annotation is then never evaluated.
                    self.assertIn("from __future__ import annotations\n", source)


class TheCommand(unittest.TestCase):
    def make(self, target):
        run = ["make", "--no-print-directory", "-C", str(ROOT), *target]
        return subprocess.run(run, capture_output=True, text=True, check=True).stdout

    def test_the_target_runs_the_script_and_help_names_it(self):
        self.assertEqual(
            self.make(["-n", "llm-eval-orders"]).strip(),
            "python3 experiments/model/evaluate_orders.py",
        )
        self.assertRegex(self.make(["help"]), r"(?m)^  llm-eval-orders  \S.* 75 texts ")

    def test_no_ci_job_and_no_gate_runs_it(self):
        texts = [path.read_text(encoding="utf-8") for path in (ROOT / ".github").rglob("*.yml")]
        texts.append((ROOT / ".agents" / "config.json").read_text(encoding="utf-8"))
        self.assertGreater(len(texts), 1)
        for text in texts:
            self.assertNotIn("llm-eval-orders", text)


class TheGuide(unittest.TestCase):
    """docs/testing.md: the maintainer's steps can be pasted as they are."""

    def setUp(self):
        guide = (ROOT / "docs" / "testing.md").read_text(encoding="utf-8")
        self.guide = guide
        section = guide.split("### Measuring the Barista\n")[1].split("\n### ")[0]
        self.section = section
        self.blocks = re.findall(r"^```sh\n(.*?)^```$", section, re.M | re.S)

    def test_the_steps_start_the_same_image_on_the_same_port_and_remove_it(self):
        steps = "".join(self.blocks)
        wanted = (
            "make llm-image",
            "docker run -d --pull never --name eoa-llm-check -p 127.0.0.1:8080:8080",
            "http://127.0.0.1:8080/health",
            "make llm-eval-orders EOA_LLM_URL=http://127.0.0.1:8080",
            "docker rm -f eoa-llm-check",
            "experiments/model/results/orders-",
        )
        places = [steps.find(each) for each in wanted]
        self.assertNotIn(-1, places)
        self.assertEqual(places, sorted(places))
        payment = self.guide.split("### The maintainer's steps\n")[1]
        (start,) = re.findall(r"^docker run .*--name eoa-llm-check.*$", payment, re.M)
        self.assertIn(start, steps)

    def test_nothing_in_them_is_to_be_edited(self):
        self.assertGreaterEqual(len(self.blocks), 2)
        for block in self.blocks:
            with self.subTest(block=block):
                # An interactive zsh takes `# ...` for arguments and `<name>` for a redirection.
                self.assertNotRegex(block, r"(?m)(^|\s)#")
                self.assertNotRegex(block, r"<[^>\n]*>")
                if "$TAG" in block:
                    self.assertIn('TAG="$(git rev-parse --short=12 HEAD)"\n', block)
                parsed = subprocess.run(
                    ["sh", "-n"], input=block, capture_output=True, text=True, check=False
                )
                self.assertEqual((parsed.returncode, parsed.stderr), (0, ""))

    def test_the_record_and_the_guide_state_the_bar_as_the_command_applies_it(self):
        record = ADR.read_text(encoding="utf-8").partition("\n**Table 9, the bar.**\n")[2]
        rows = [line.split("|")[1:-1] for line in record.strip().split("\n\n")[0].splitlines()[2:]]
        self.assertEqual(
            [limit.strip() for _, _, limit in rows],
            ["27", "None: 0 allowed", "10", "80%", "80%", "None: 0 allowed"],
        )
        self.assertEqual((evaluate_orders.EXACT_MIN, evaluate_orders.NO_LINE_MIN), (27, 10))
        self.assertEqual(evaluate_orders.UNDERSTOOD_PERCENT, 80)
        for wanted in (
            "at least 27 of the 30 orders are read exactly",
            "none of them gives a wrong basket without a mark",
            "none of the 10 texts that are no order gives a line",
            "at least 80% of the wishes are understood",
            "at least 80% of the follow-ups are read exactly",
            "no product that is not on the menu, and no lines for a wish",
        ):
            self.assertIn(wanted, self.section)

    def test_the_record_holds_the_figures_of_the_three_measured_tables(self):
        record = ADR.read_text(encoding="utf-8")
        for start, commit, stamp, bar in (
            ("**The first round, 2026-12-29: the bar was not met.**", "b95a511", FIRST, "not met"),
            ("**The second round, 2026-12-29: the bar was not met,", "c7040c2", SECOND, "not met"),
            ("**The third round, 2026-12-31: the bar is met.**", "87480d4", THIRD, "met"),
        ):
            with self.subTest(start):
                said = record.partition(f"\n{start}")[2].partition("\n**")[0]
                (path,) = re.findall(r"`(experiments/model/results/orders-[^`]+\.md)`", said)
                self.assertTrue(path.endswith(f"-arm64-{stamp}.md"), path)
                self.assertIn(f"measured commit `{commit}`", said)
                table = (ROOT / path).read_text(encoding="utf-8")
                self.assertIn(f"\n**The bar is {bar}.**\n", table)
                row = r"^\| [^|]+ \| (\d+(?: of \d+)?) \| [^|]+ \| (?:NOT MET|met) \|$"
                found = re.findall(row, table, re.M)
                rows = [line.split(" | ")[1:] for line in said.split("\n\n")[1].splitlines()[2:]]
                self.assertEqual([row[0] for row in rows], found)
                self.assertEqual(
                    [row[1].rstrip(" |") for row in rows], ["27", "0", "10", "20", "8", "0"]
                )
                (prompt,) = re.findall(r"^- \*\*Prompt\*\*: (\d+) tokens", table, re.M)
                (median,) = re.findall(r"median ([\d.]+),", table)
                self.assertIn(f"The prompt had {prompt} tokens", said)
                self.assertIn(f"the median time of a text was {median} s", said)

    def test_the_record_names_every_text_that_a_round_missed(self):
        record = ADR.read_text(encoding="utf-8")
        for start, end, count in (
            ("**The second round, ", "**The decision, ", 7),
            ("**The third round, ", "### 10. ", 5),
        ):
            with self.subTest(start):
                said = record.partition(f"\n{start}")[2].partition(f"\n{end}")[0]
                (path,) = re.findall(r"`(experiments/model/results/orders-[^`]+\.md)`", said)
                table = (ROOT / path).read_text(encoding="utf-8")
                missed = [
                    (number, text)
                    for number, kind, text, verdict in re.findall(
                        r"^\| (\d+) \| ([^|]+) \| `([^|]+)`[^|]* \|.* \| ([^|]+) \| [\d.]+ \|$",
                        table,
                        re.M,
                    )
                    if kind in ("order", "wish", "follow-up")
                    and verdict not in ("exact", "understood")
                ]
                self.assertEqual(len(missed), count)
                self.assertEqual(re.findall(r"^\| (\d+) \| `([^`]+)` \|", said, re.M), missed)
                for alone in ("the words of the text alone", "the model's keywords alone"):
                    (right,) = re.findall(
                        rf"(?i)that {alone} read right.*\*\*: (\d+ of 25)$", table, re.M
                    )
                    self.assertRegex(said, rf"(?i){alone}[^.]* {right}")

    def test_the_guide_gives_each_later_round_as_its_table_does(self):
        for name, commit in (("**Round 2**", "c7040c2"), ("**Round 3**", "87480d4")):
            with self.subTest(name):
                said = self.section.partition(name)[2].partition("\n")[0]
                (path,) = re.findall(
                    rf"commit `{commit}` \(`(experiments/model/results/[^`]+)`\)", said
                )
                table = (ROOT / path).read_text(encoding="utf-8")
                for row, form in (
                    ("Orders read exactly", "{} of the {} orders exact"),
                    ("Wishes understood", "{} of {} wishes understood"),
                    ("Follow-ups read exactly", "{} of {} follow-ups exact"),
                ):
                    ((found, of),) = re.findall(rf"^\| {row} \| (\d+) of (\d+) \|", table, re.M)
                    self.assertIn(form.format(found, of), said)
        ((median, longest, total),) = re.findall(
            r"median ([\d.]+), .* most ([\d.]+), all (\d+)$", table, re.M
        )
        self.assertIn(f"**The time**: about {total} s", self.section)
        self.assertIn(f"a median of {median} s and at most {longest} s", self.section)
        self.assertIn("The recorded results of the café: the bar is met", self.section)

    def test_no_document_takes_an_order_that_code_read_for_the_model_s_own(self):
        # #297, AC5: the counts come from the table's own line and from its rows.
        (path,) = (MODEL / "results").glob(f"orders-*-{THIRD}.md")
        table = path.read_text(encoding="utf-8")
        ((exact, orders),) = re.findall(r"^\| Orders read exactly \| (\d+) of (\d+) ", table, re.M)
        rows = re.findall(
            r"^\| (\d+) \| ([^|]+) \| `([^`]+)`[^|]*\|[^|]*\|[^|]*\(read by code\) \| none \| ex",
            table,
            re.M,
        )
        (counted,) = re.findall(
            r"^- \*\*Orders and follow-ups read by code, [^*]*\*\*: (\d+) of 40$", table, re.M
        )
        self.assertEqual([kind for _, kind, _ in rows], ["order"] * int(counted))
        count, without = {2: "two"}[len(rows)], int(exact) - len(rows)
        record = ADR.read_text(encoding="utf-8").partition("\n**The third round, ")[2]
        record = record.partition("\n### 10. ")[0]
        for number, _, text in rows:
            self.assertIn(f"{number} (`{text}`)", record)
        report = (ROOT / "docs" / "report" / "report.md").read_text(encoding="utf-8")
        accuracy = report.partition("\n## Accuracy of the assistant\n")[2].partition("\n## ")[0]
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        table_of_the_guide = (ROOT / "docs" / "guide-traceability.md").read_text(encoding="utf-8")
        for name, said in (
            ("the ADR", record),
            ("the report", accuracy),
            ("README.md", readme.partition("\n### What the Barista Can")[2].partition("\n### ")[0]),
            ("the testing guide", self.section.partition("**Round 3**")[2].partition("\n")[0]),
            ("row R2", table_of_the_guide.partition("\n| R2 | ")[2].partition("\n")[0]),
        ):
            with self.subTest(name):
                self.assertRegex(said, rf"(?i)code read {count} of the {exact}\b")
                self.assertRegex(said, r"(?i)\b(?:known|knew) before")
                self.assertRegex(said, rf"(?i)without [^.]*\b{without}\b")
        limits = report.partition("\n# Limitations")[2]
        design = (ROOT / "docs" / "design" / "design.md").read_text(encoding="utf-8")
        for name, said in (("its limitations", limits), ("the design", design)):
            with self.subTest(name):
                self.assertRegex(
                    said, rf"{exact} of the {orders} orders[^.]*, {count} of them [^.]*our code"
                )

    def test_the_tiers_table_has_a_row_for_the_command(self):
        self.assertRegex(self.guide, r"(?m)^\| Barista evaluation, no gate \|.*make llm-eval-ord")


if __name__ == "__main__":
    unittest.main()
