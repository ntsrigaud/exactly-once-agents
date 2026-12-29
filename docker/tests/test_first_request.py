"""`experiments/model/first_request.py` (#190, AC5; #210, AC1): the first orders after a start.

It is run here against a stand-in for the application's API, an `http.server` on 127.0.0.1 that
refuses what the real one refuses. No test starts the stack: the run on a laptop, with the real
model, is the maintainer's (docs/testing.md, The First Request After a Start).

Standard library only, as the command is: `eoa.model.order` is loaded from `src/`.
"""

import contextlib
import io
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "experiments" / "model"
sys.path[:0] = [str(MODEL), str(ROOT / "src")]

import first_request  # noqa: E402

from eoa.model import order  # noqa: E402

REFUSED = {"refusal": "model_timeout", "reason": "A fixed sentence."}
# The barista's answer to a wish (ADR 0014, Section 6).
CHOICE = {
    "wish": {"strength": "strong"},
    "marks": [],
    "products": [{"product_id": "shot", "name": "Lantern Espresso", "reason": "Strong"}],
    "more": 1,
    "left_out": None,
}


def basket(lines):
    """The assistant's reply with these lines, `{product_id: quantity}`."""
    return {
        "lines": [
            {
                "product_id": product_id,
                "name": f"The {product_id}",
                "price_cents": 1000,
                "quantity": quantity,
                "line_cents": 1000 * quantity,
                "marks": [],
            }
            for product_id, quantity in lines.items()
        ]
    }


def right(text):
    """What the application answers to an order of the script that the model read rightly."""
    return basket(dict(first_request.ORDERS)[text])


class StandInApp:
    """The routes the script uses. `answers` gives the reply for an order's text; `lost` closes
    the connection of the assistant without a reply."""

    def __init__(self, answers=right, lost=False):
        app = self
        self.texts, self.accounts, self.deleted, self.others = [], {}, [], []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, body=None, cookie=None):
                data = b"" if body is None else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                if cookie:
                    self.send_header("Set-Cookie", f"{cookie}; HttpOnly; Path=/; SameSite=strict")
                self.end_headers()
                self.wfile.write(data)

            def signed_in(self):
                held = (self.headers.get("Cookie"), self.headers.get("X-EOA-CSRF"))
                return held == ("eoa_session=token", "forgery")

            def body(self):
                assert self.headers["Content-Type"] == "application/json"
                return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

            def do_GET(self):
                assert self.path == "/api/consent", self.path
                self.answer(200, {"version": "7", "text": "the text"})

            def do_POST(self):
                body = self.body()
                if self.path == "/api/register":
                    assert body["consent_version"] == "7"
                    app.accounts[body["username"]] = body["password"]
                    self.answer(201, {"status": "registered"})
                elif self.path == "/api/login":
                    self.answer(200, {"csrf": "forgery"}, "eoa_session=token")
                elif not self.signed_in():
                    self.answer(403, {"error": "forgery_check_failed"})
                elif self.path == "/api/assistant":
                    app.texts.append(body["text"])
                    if lost:
                        self.close_connection = True
                    else:
                        self.answer(200, answers(body["text"]))
                else:
                    app.others.append(self.path)
                    self.answer(404, {"error": "not_found"})

            def do_DELETE(self):
                known = self.body()["password"] in app.accounts.values()
                if self.path == "/api/account" and self.signed_in() and known:
                    app.deleted.append(self.path)
                    self.answer(204)
                else:
                    self.answer(401, {"error": "invalid_credentials"})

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


class FirstRequest(unittest.TestCase):
    def run_main(self, app):
        """(status, stdout, stderr) of the command against `app`."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                status = first_request.main(["--url", app.url])
            except SystemExit as stopped:
                status = stopped.code
        return status, out.getvalue(), err.getvalue()

    def test_two_orders_read_rightly_are_timed_and_end_with_0(self):
        with StandInApp() as app:
            status, out, err = self.run_main(app)
        self.assertEqual((status, err), (0, ""))
        first, second = out.splitlines()
        self.assertRegex(first, r"^first order: \d+\.\d s, right: 2 x The dark$")
        self.assertRegex(second, r"^second order: \d+\.\d s, right: 2 x The press, 2 x The grinder")
        self.assertEqual(app.texts, [text for text, _ in first_request.ORDERS])
        self.assertEqual(app.others, [], "no order is made, so nothing is charged")

    def test_the_two_orders_are_different_and_the_model_was_measured_to_read_them(self):
        (first, asked), (second, also_asked) = first_request.ORDERS
        self.assertNotEqual(first, second)
        self.assertNotEqual(asked, also_asked)
        fixture = json.loads((MODEL / "orders.json").read_text(encoding="utf-8"))
        known = {item["text"]: item["lines"] for item in fixture["orders"]}
        (table,) = (MODEL / "results").glob("orders-*-20261227T152805Z.md")
        measured = table.read_text(encoding="utf-8").splitlines()
        for text, lines in first_request.ORDERS:
            with self.subTest(text=text):
                self.assertEqual(known[text], lines)
                (row,) = [line for line in measured if f"| `{text}` |" in line]
                self.assertIn("| none | exact |", row)

    def test_the_applications_rules_take_a_right_reply_without_a_mark(self):
        for text, lines in first_request.ORDERS:
            with self.subTest(text=text):
                named = [(order.NAMES[key], count) for key, count in lines.items()]
                found = {"lines": [{"product": name, "qty": count} for name, count in named]}
                call = {"function": {"name": "fill_basket", "arguments": json.dumps(found)}}
                body = {"choices": [{"message": {"tool_calls": [call]}}]}
                decided = order.decide(text, body)
                self.assertIsInstance(decided, order.Basket)
                self.assertFalse(decided.marked)
                self.assertEqual({each.product_id: each.quantity for each in decided.lines}, lines)

    def test_the_account_is_made_up_and_deleted_and_its_password_is_not_printed(self):
        with StandInApp() as app:
            _, out, err = self.run_main(app)
        ((name, password),) = app.accounts.items()
        self.assertRegex(name, r"^demo-[0-9a-f]{8}$")
        self.assertNotIn(password, out + err)
        self.assertEqual(app.deleted, ["/api/account"])

    def test_an_order_that_is_refused_or_misread_ends_with_1_after_both(self):
        (first, lines), (second, _) = first_request.ORDERS
        for wrong, reply, said in (
            (first, REFUSED, "first order: "),
            (second, REFUSED, "second order: "),
            (first, CHOICE, "first order: "),
            (first, basket({**lines, "dark": 3}), "first order: "),
            (first, basket({**lines, "mug": 1}), "first order: "),
            (second, basket(lines), "second order: "),
        ):
            with (
                self.subTest(wrong=wrong, reply=reply),
                StandInApp(lambda text, w=wrong, r=reply: r if text == w else right(text)) as app,
            ):
                status, out, _ = self.run_main(app)
                self.assertEqual(status, 1)
                (line,) = [each for each in out.splitlines() if "NOT RIGHT" in each]
                self.assertTrue(line.startswith(said), line)
                self.assertEqual("refused, model_timeout" in line, reply is REFUSED)
                self.assertEqual("taken for a wish" in line, reply is CHOICE)
                self.assertEqual(len(app.texts), 2, "the other order is timed all the same")
                self.assertEqual(app.deleted, ["/api/account"])

    def test_without_an_answer_it_ends_with_2_and_still_deletes_the_account(self):
        with StandInApp(lost=True) as app:
            status, out, err = self.run_main(app)
        self.assertEqual((status, out), (2, ""))
        self.assertRegex(err, r"^first-request: .* did not answer POST /api/assistant")
        self.assertEqual(app.deleted, ["/api/account"])

    def test_a_reply_that_is_neither_a_refusal_nor_a_basket_ends_with_2(self):
        with StandInApp(lambda text: {"proposal_id": "p"}) as app:
            status, out, err = self.run_main(app)
        self.assertEqual((status, out), (2, ""))
        self.assertRegex(err, r"^first-request: .* sent a reply without 'lines'\n$")
        self.assertEqual(app.deleted, ["/api/account"])

    def test_without_an_application_it_ends_with_2(self):
        with StandInApp() as app:
            pass
        status, out, err = self.run_main(app)
        self.assertEqual((status, out), (2, ""))
        self.assertIn("did not answer GET /api/consent", err)


if __name__ == "__main__":
    unittest.main()
