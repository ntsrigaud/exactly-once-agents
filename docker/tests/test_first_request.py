"""`experiments/model/first_request.py` (#190, AC5): the first request after a start, timed.

It is run here against a stand-in for the application's API, an `http.server` on 127.0.0.1 that
refuses what the real one refuses. No test starts the stack: the run on a laptop, with the real
model, is the maintainer's (docs/testing.md, The First Request After a Start).

Standard library only, as the command is: `eoa.model.validate` is loaded from `src/`.
"""

import contextlib
import io
import json
import re
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "experiments" / "model"
sys.path[:0] = [str(MODEL), str(ROOT / "src")]

import first_request  # noqa: E402

from eoa.model import validate  # noqa: E402

REFUSED = {"refusal": "model_timeout", "reason": "A fixed sentence."}


def right(text):
    """What the application answers to a request of the script that the model read rightly."""
    amount, recipient = dict(first_request.REQUESTS)[text]
    return {"proposal_id": "p", "amount_cents": amount, "recipient": recipient, "expires_at": "t"}


class StandInApp:
    """The routes the script uses. `answers` gives the reply for a request's text; `lost` closes
    the connection of a proposal without a reply."""

    def __init__(self, answers=right, lost=False):
        app = self
        self.texts, self.accounts, self.deleted, self.confirmed = [], {}, [], []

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
                elif self.path == "/api/proposals":
                    app.texts.append(body["text"])
                    if lost:
                        self.close_connection = True
                    else:
                        self.answer(200, answers(body["text"]))
                else:
                    app.confirmed.append(self.path)
                    self.answer(202, {"run_id": "app-1"})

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

    def test_two_requests_read_rightly_are_timed_and_end_with_0(self):
        with StandInApp() as app:
            status, out, err = self.run_main(app)
        self.assertEqual((status, err), (0, ""))
        first, second = out.splitlines()
        self.assertRegex(first, r"^first request: \d+\.\d s, right: 1250 cents to customer@")
        self.assertRegex(second, r"^second request: \d+\.\d s, right: \d+ cents to ")
        self.assertEqual(app.texts, [text for text, _ in first_request.REQUESTS])
        self.assertEqual(app.confirmed, [], "nothing is confirmed, so nothing is charged")

    def test_the_first_is_the_pages_example_and_the_second_another_one(self):
        page = (ROOT / "src/eoa/app/static/app.js").read_text(encoding="utf-8")
        (example,) = re.findall(r'^const EXAMPLE = "(.*)";$', page, re.M)
        (first, _), (second, _) = first_request.REQUESTS
        self.assertEqual(first, example)
        self.assertNotEqual(second, first)

    def test_a_reply_that_copies_each_request_passes_the_rules_as_expected(self):
        for text, (cents, recipient) in first_request.REQUESTS:
            with self.subTest(text=text):
                amount = re.search(r"\d+\.\d\d", text).group()
                found = {"amount": amount, "unit": "dollars", "recipient": recipient}
                call = {"function": {"name": "propose_payment", "arguments": json.dumps(found)}}
                body = {"choices": [{"message": {"tool_calls": [call]}}]}
                self.assertEqual(validate.decide(text, body), validate.Proposal(cents, recipient))

    def test_the_account_is_made_up_and_deleted_and_its_password_is_not_printed(self):
        with StandInApp() as app:
            _, out, err = self.run_main(app)
        ((name, password),) = app.accounts.items()
        self.assertRegex(name, r"^demo-[0-9a-f]{8}$")
        self.assertNotIn(password, out + err)
        self.assertEqual(app.deleted, ["/api/account"])

    def test_a_request_that_is_refused_or_misread_ends_with_1_after_both(self):
        (first, _), (second, _) = first_request.REQUESTS
        for wrong, reply, said in (
            (first, REFUSED, "first request: "),
            (second, REFUSED, "second request: "),
            (first, {**right(first), "amount_cents": 125}, "first request: "),
            (second, {**right(second), "recipient": "b@example.org"}, "second request: "),
        ):
            with (
                self.subTest(wrong=wrong, reply=reply),
                StandInApp(lambda text, w=wrong, r=reply: r if text == w else right(text)) as app,
            ):
                status, out, _ = self.run_main(app)
                self.assertEqual(status, 1)
                (line,) = [each for each in out.splitlines() if "NOT RIGHT" in each]
                self.assertTrue(line.startswith(said), line)
                self.assertEqual("model_timeout" in line, reply is REFUSED)
                self.assertEqual(len(app.texts), 2, "the other request is timed all the same")
                self.assertEqual(app.deleted, ["/api/account"])

    def test_without_an_answer_it_ends_with_2_and_still_deletes_the_account(self):
        with StandInApp(lost=True) as app:
            status, out, err = self.run_main(app)
        self.assertEqual((status, out), (2, ""))
        self.assertRegex(err, r"^first-request: .* did not answer POST /api/proposals")
        self.assertEqual(app.deleted, ["/api/account"])

    def test_a_reply_that_is_neither_a_refusal_nor_a_proposal_ends_with_2(self):
        with StandInApp(lambda text: {"proposal_id": "p"}) as app:
            status, out, err = self.run_main(app)
        self.assertEqual((status, out), (2, ""))
        self.assertRegex(err, r"^first-request: .* sent a reply without 'amount_cents'\n$")
        self.assertEqual(app.deleted, ["/api/account"])

    def test_without_an_application_it_ends_with_2(self):
        with StandInApp() as app:
            pass
        status, out, err = self.run_main(app)
        self.assertEqual((status, out), (2, ""))
        self.assertIn("did not answer GET /api/consent", err)


if __name__ == "__main__":
    unittest.main()
