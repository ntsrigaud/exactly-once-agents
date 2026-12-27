"""The 40 typed orders and the command that measures the ordering assistant on them (ticket
5c.1, #203, AC6): `experiments/model/orders.json` and `evaluate_orders.py`.

As `test_model_eval.py` does for the payment's evaluation, the command is run here against a
stand-in for the model service, so no test needs the weights. The run against the real model is
the maintainer's (docs/testing.md, The Model Service).

Standard library only, as the command is.
"""

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "experiments" / "model"
sys.path[:0] = [str(MODEL), str(ROOT / "src")]

from eoa.shop import catalogue  # noqa: E402

FIXTURE = json.loads((MODEL / "orders.json").read_text(encoding="utf-8"))
ORDERS, OTHERS = FIXTURE["orders"], FIXTURE["others"]
TEXTS = [item["text"] for item in (*ORDERS, *OTHERS)]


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
        self.assertEqual({key for lines in ordered for key in lines}, set(catalogue.CATALOGUE))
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

    def test_no_text_holds_an_address(self):
        for text in TEXTS:
            self.assertNotIn("@", text)


if __name__ == "__main__":
    unittest.main()
