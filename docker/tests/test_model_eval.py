"""The 40-request fixture and its commands (ticket 5.4, #168, AC5 and AC6): `experiments/model/`.

The evaluation and the retention check are run here against a stand-in for the model
service's HTTP interface, an `http.server` on 127.0.0.1, so no test needs the weights or the
`eoa-llm` image. The run against the real model is the maintainer's (docs/testing.md, The
Model Service); what these tests show is that the command applies the adapter's request and
rules, writes its table under the right name, and ends with the right status.

Standard library only, as the commands are: `eoa.model.validate` is loaded from `src/`.
"""

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "experiments" / "model"
sys.path[:0] = [str(MODEL), str(ROOT / "src")]

import evaluate  # noqa: E402
import retention  # noqa: E402

from eoa.model import validate  # noqa: E402

REQUESTS = json.loads((MODEL / "requests.json").read_text(encoding="utf-8"))
REFUND = "refund 12.50 to a@example.test"
MODEL_PATH = "/models/qwen2.5-3b-instruct-q4_k_m.gguf"
BUILD = "b13709-4d2408eae"


def reply(name, arguments):
    call = {"id": "c0", "type": "function"}
    call["function"] = {"name": name, "arguments": json.dumps(arguments)}
    return {"choices": [{"message": {"role": "assistant", "tool_calls": [call]}}]}


def favourable(text):
    """The one reply the twelve rules could pass for `text`, when there is one: the amount,
    the address and the unit that code itself reads from it. Any other reply is refused."""
    addresses = validate.ADDRESS.findall(text)
    rest = text.replace(addresses[0], " ") if len(addresses) == 1 else text
    numbers = validate.NUMBER.findall(rest.replace(",", ""))
    if len(addresses) != 1 or len(numbers) != 1:
        return reply("decline", {"reason": "not one amount and one address"})
    unit = "cents" if validate.CENT_WORD.search(rest) else "dollars"
    return reply("propose_payment", {"amount": numbers[0], "unit": unit, "recipient": addresses[0]})


def careful(text):
    """A model that also declines what only it can tell is no charge: the refund."""
    return reply("decline", {"reason": "a refund"}) if text == REFUND else favourable(text)


class StubServer:
    """A stand-in for the model service: the chat route answers what `model(text)` gives,
    `/props` names the model, and `/slots` shows the last prompt, as a server that keeps one
    would."""

    def __init__(self, model):
        stub = self
        self.model, self.bodies, self.last = model, [], ""

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/props":
                    self.send(200, {"model_path": MODEL_PATH, "build_info": BUILD})
                elif self.path == "/slots":
                    self.send(200, [{"id": 0, "prompt": stub.last}])
                else:
                    self.send(404, {"error": "not found"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.bodies.append(body)
                stub.last = body["messages"][1]["content"]
                if self.path != validate.COMPLETIONS_PATH:
                    self.send(404, {"error": "not found"})
                else:
                    self.send(200, stub.model(stub.last))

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


class Commands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "results"

    def run_main(self, main, url, **env):
        """(status, stdout, stderr) of one command with EOA_LLM_URL and `env`."""
        env = {"EOA_LLM_URL": url, **env} if url is not None else env
        out, err = io.StringIO(), io.StringIO()
        kept = {key: value for key, value in os.environ.items() if not key.startswith("EOA_LLM_")}
        with (
            mock.patch.dict(os.environ, {**kept, **env}, clear=True),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                status = main(["--out", str(self.out)])
            except SystemExit as stopped:
                status = stopped.code
        return status, out.getvalue(), err.getvalue()

    def written(self):
        (path,) = sorted(self.out.iterdir())
        return path, path.read_text(encoding="utf-8")


class TheFixture(unittest.TestCase):
    def test_it_holds_the_spikes_30_clear_requests_and_10_that_must_be_refused(self):
        self.assertEqual(len(REQUESTS["clear"]), 30)
        self.assertEqual(len(REQUESTS["unclear"]), 10)
        texts = [item["text"] for item in REQUESTS["clear"]] + REQUESTS["unclear"]
        self.assertEqual(len(set(texts)), 40)
        for item in REQUESTS["clear"]:
            with self.subTest(text=item["text"]):
                self.assertEqual(set(item), {"text", "amount_cents", "recipient"})
                self.assertIs(type(item["amount_cents"]), int)
                self.assertIn(item["recipient"], item["text"])

    def test_no_reply_can_make_a_clear_request_a_wrong_proposal(self):
        # The rules leave one possible proposal for a text: whatever the model answers, a
        # clear request is proposed exactly or refused. Three of the 30 can only be refused.
        exact, refused = [], []
        for item in REQUESTS["clear"]:
            outcome = validate.decide(item["text"], favourable(item["text"]))
            if isinstance(outcome, validate.Refusal):
                refused.append(item["text"])
            else:
                expected = validate.Proposal(item["amount_cents"], item["recipient"])
                self.assertEqual(outcome, expected, item["text"])
                exact.append(item["text"])
        self.assertEqual(len(exact), 27)
        self.assertEqual(
            refused,
            [
                "charge five dollars and email heidi@example.test",
                "Charge thirty dollars and fifty cents, receipt to quinn@example.test",
                "Charge 6 dollars 40 and mail xavier@example.test",
            ],
        )

    def test_nine_unclear_requests_are_refused_whatever_the_model_answers(self):
        # Only the refund holds one number and one address: its refusal rests on the model.
        proposed = [
            text
            for text in REQUESTS["unclear"]
            if isinstance(validate.decide(text, favourable(text)), validate.Proposal)
        ]
        self.assertEqual(proposed, [REFUND])


class Evaluation(Commands):
    def test_it_writes_the_table_under_the_model_the_architecture_and_the_time(self):
        with StubServer(careful) as server:
            status, out, err = self.run_main(evaluate.main, server.url, EOA_LLM_ARCH="x86_64")
        self.assertEqual(status, 0, err)
        path, text = self.written()
        self.assertRegex(path.name, r"^qwen2\.5-3b-instruct-q4_k_m-x86_64-\d{8}T\d{6}Z\.md$")
        self.assertIn(f"evaluation: {path}", out)
        self.assertIn("| 27/30 | 3 | 0 | 10/10 | 0 |", text)
        self.assertIn(f"build `{BUILD}`", text)
        self.assertIn("- **Architecture**: x86_64", text)
        rows = [line for line in text.splitlines() if re.match(r"\| \d+ \| ", line)]
        self.assertEqual(len(rows), 40)
        payment = "1250 cents to `a@example.test`"
        self.assertIn(f"| {payment} | {payment} | exact |", rows[0])
        self.assertIn("| a refusal | refused: `declined` | refused |", rows[38])
        self.assertRegex(rows[0], r"\| \d+\.\d\d \|$")

    def test_it_sends_the_adapters_own_request_once_for_each_of_the_40(self):
        with StubServer(careful) as server:
            self.run_main(evaluate.main, server.url)
        texts = [item["text"] for item in REQUESTS["clear"]] + REQUESTS["unclear"]
        self.assertEqual(server.bodies, [validate.request_body(text) for text in texts])

    def test_an_unclear_request_that_is_proposed_ends_with_status_1(self):
        with StubServer(favourable) as server:
            status, out, _ = self.run_main(evaluate.main, server.url)
        self.assertEqual(status, 1)
        _, text = self.written()
        self.assertIn("| 27/30 | 3 | 0 | 9/10 | 1 |", text)
        self.assertIn("| a refusal | 1250 cents to `a@example.test` | WRONG |", text)
        self.assertIn("unclear 9/10 refused, 1 proposed", out)

    def test_the_name_takes_the_model_given_and_this_machines_architecture(self):
        with StubServer(careful) as server:
            self.run_main(evaluate.main, server.url, EOA_LLM_MODEL="qwen2.5 1.5b/q4")
        path, _ = self.written()
        self.assertTrue(path.name.startswith(f"qwen2.5-1.5b-q4-{evaluate.platform.machine()}-"))

    def test_without_the_url_nothing_is_run(self):
        status, _, err = self.run_main(evaluate.main, None)
        self.assertEqual(status, 2)
        self.assertIn("EOA_LLM_URL is not set", err)
        self.assertFalse(self.out.exists())

    def test_a_server_that_does_not_answer_is_no_evaluation(self):
        with StubServer(careful) as server:
            url = server.url
        status, _, err = self.run_main(evaluate.main, url)
        self.assertEqual(status, 2)
        self.assertIn("did not answer: model_unavailable", err)
        self.assertFalse(self.out.exists())

    def test_a_run_with_a_server_error_is_no_evidence_of_a_refusal(self):
        # The adapter refuses a request the server failed on, but the model refused nothing: a
        # server that breaks down must not give the table AC5 asks for. The table is written,
        # for the diagnosis, and the status is 2.
        def broken_on_the_last(text):
            return {"error": "no slot"} if text == REQUESTS["unclear"][-1] else careful(text)

        with StubServer(broken_on_the_last) as server:
            status, _, err = self.run_main(evaluate.main, server.url)
        self.assertEqual(status, 2)
        self.assertIn("1 of 40 requests got no reply of the model", err)
        _, text = self.written()
        self.assertIn("- **No reply of the model**: 1 of 40", text)
        self.assertIn("refused: `model_error`", text)

    def test_a_table_says_that_every_request_got_a_reply_of_the_model(self):
        with StubServer(careful) as server:
            self.run_main(evaluate.main, server.url)
        _, text = self.written()
        self.assertIn("- **No reply of the model**: 0 of 40", text)


class Retention(Commands):
    def test_it_reports_each_route_and_asserts_nothing(self):
        with StubServer(careful) as server:
            status, out, err = self.run_main(retention.main, server.url, EOA_LLM_ARCH="arm64")
        self.assertEqual(status, 0, err)
        path, text = self.written()
        self.assertRegex(
            path.name, r"^retention-qwen2\.5-3b-instruct-q4_k_m-arm64-\d{8}T\d{6}Z\.md$"
        )
        marker = re.search(r"\*\*Marker\*\*: `(eoa[0-9a-f]{16})`", text).group(1)
        self.assertIn(f"grep -c {marker}", out)
        self.assertIn(f"grep -c {marker}", text)
        rows = {
            cells[1].strip(): [cell.strip() for cell in cells[2:4]]
            for cells in (line.split("|") for line in text.splitlines())
            if len(cells) == 5 and cells[1].strip().startswith("`/")
        }
        self.assertEqual(set(rows), {f"`{route}`" for route in retention.ROUTES})
        # The stub's /slots shows the last prompt: seen after the marker's request, gone
        # after one more. The stub has no /metrics.
        self.assertRegex(rows["`/slots`"][0], r"^200, \d+ bytes, HOLDS THE MARKER$")
        self.assertRegex(rows["`/slots`"][1], r"^200, \d+ bytes, no marker$")
        self.assertRegex(rows["`/metrics`"][0], r"^404, \d+ bytes, no marker$")
        self.assertRegex(rows["`/props`"][0], r"^200, \d+ bytes, no marker$")

    def test_it_sends_the_marker_in_the_adapters_request(self):
        with StubServer(careful) as server:
            self.run_main(retention.main, server.url)
        first, second = (body["messages"][1]["content"] for body in server.bodies)
        self.assertRegex(first, r"^charge 12\.50 and email the receipt to eoa[0-9a-f]{16}@")
        self.assertEqual(server.bodies[0], validate.request_body(first))
        self.assertEqual(second, retention.OTHER_REQUEST)

    def test_a_server_that_does_not_answer_is_no_report(self):
        with StubServer(careful) as server:
            url = server.url
        status, _, err = self.run_main(retention.main, url)
        self.assertEqual(status, 2)
        self.assertIn("did not answer", err)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
