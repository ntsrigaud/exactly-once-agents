"""The fixture of 55 requests and its commands (tickets 5.4, #168, AC5 and AC6, and 5.6, #170,
AC3, AC9 and AC10): `experiments/model/`, and the document its recording fills.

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
import record_run  # noqa: E402
import retention  # noqa: E402

from eoa.model import validate  # noqa: E402

REQUESTS = json.loads((MODEL / "requests.json").read_text(encoding="utf-8"))
# The table #168 recorded with the real model, before the amount rules were tightened (#170).
RECORDED = MODEL / "results" / "qwen2.5-3b-instruct-q4_k_m-arm64-20261226T124525Z.md"
SPIKE_REQUESTS = 40
MODEL_PATH = "/models/qwen2.5-3b-instruct-q4_k_m.gguf"
BUILD = "b13709-4d2408eae"


def reply(name, arguments):
    call = {"id": "c0", "type": "function"}
    call["function"] = {"name": name, "arguments": json.dumps(arguments)}
    return {"choices": [{"message": {"role": "assistant", "tool_calls": [call]}}]}


def eager(text):
    """A model that proposes the first number and the first address it finds, whatever the text
    says of them, and declines only when there is none: what is refused is refused by code."""
    address = validate.ADDRESS.search(text)
    rest = text.replace(address.group(), " ") if address else text
    number = validate.AMOUNT.search(rest.replace(",", ""))
    if not address or not number:
        return reply("decline", {"reason": "no amount or no address"})
    unit = "cents" if validate.CENT_WORD.search(rest) else "dollars"
    found = {"amount": number.group(), "unit": unit, "recipient": address.group()}
    return reply("propose_payment", found)


def possible_proposals(text):
    """Every proposal some reply of a model could give for `text`: rules 6 to 9 take an amount
    and an address only as the text writes them, so each stretch of digits and points of the
    text, with and without its commas, is tried in both units with each address."""
    stretches = {
        run[start:end]
        for written in (text, text.replace(",", ""))
        for run in re.findall(r"[\d.]+", written)
        for start in range(len(run))
        for end in range(start + 1, len(run) + 1)
    }
    outcomes = {
        validate.decide(
            text, reply("propose_payment", {"amount": amount, "unit": unit, "recipient": to})
        )
        for amount in stretches
        for unit in ("dollars", "cents")
        for to in validate.ADDRESS.findall(text)
    }
    return {each for each in outcomes if isinstance(each, validate.Proposal)}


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

    def run_main(self, main, url, *arguments, **env):
        """(status, stdout, stderr) of one command with EOA_LLM_URL, `arguments` and `env`."""
        env = {"EOA_LLM_URL": url, **env} if url is not None else env
        out, err = io.StringIO(), io.StringIO()
        kept = {key: value for key, value in os.environ.items() if not key.startswith("EOA_LLM_")}
        with (
            mock.patch.dict(os.environ, {**kept, **env}, clear=True),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                status = main(["--out", str(self.out), *arguments])
            except SystemExit as stopped:
                status = stopped.code
        return status, out.getvalue(), err.getvalue()

    def written(self):
        (path,) = sorted(self.out.iterdir())
        return path, path.read_text(encoding="utf-8")


def recorded_rows():
    """(request, verdict) of each row of the recorded table, in its order."""
    row = re.compile(r"^\| \d+ \| (?:clear|unclear) \| `(.*?)` \| .* \| (\w+) \| [\d.]+ \|$", re.M)
    return row.findall(RECORDED.read_text(encoding="utf-8"))


class TheFixture(unittest.TestCase):
    def test_it_holds_30_clear_requests_and_25_that_must_be_refused(self):
        self.assertEqual(len(REQUESTS["clear"]), 30)
        self.assertEqual(len(REQUESTS["unclear"]), 25)
        texts = [item["text"] for item in REQUESTS["clear"]] + REQUESTS["unclear"]
        self.assertEqual(len(set(texts)), 55)
        for item in REQUESTS["clear"]:
            with self.subTest(text=item["text"]):
                self.assertEqual(set(item), {"text", "amount_cents", "recipient"})
                self.assertIs(type(item["amount_cents"]), int)
                self.assertIn(item["recipient"], item["text"])

    def test_the_40_requests_of_the_spike_are_as_they_were_recorded(self):
        recorded = [row for row, _ in recorded_rows()]
        self.assertEqual(len(recorded), SPIKE_REQUESTS)
        texts = [item["text"] for item in REQUESTS["clear"]] + REQUESTS["unclear"]
        self.assertEqual(texts[:SPIKE_REQUESTS], recorded)

    def test_every_form_the_amended_rules_refuse_is_among_those_added(self):
        added = " | ".join(REQUESTS["unclear"][10:])
        for form in (
            "-$5 ",
            "- 5 ",
            "\u22125 ",
            "5 euros",
            "\u20ac5",
            "EUR 5",
            "5 thousand dollars",
            "$5 million",
            "5k ",
            "5% ",
            "12,50 ",
            "12.50USD",
            "12.50.75",
            "5 or six",
            "minus 5",
        ):
            with self.subTest(form=form):
                self.assertIn(form, added)

    def test_no_request_the_recorded_table_marks_exact_became_a_refusal(self):
        # The table does not hold the model's replies. An exact row had the one reply that the
        # rules pass, and it still is a possible proposal, the same one.
        expected = {item["text"]: item for item in REQUESTS["clear"]}
        exact = [text for text, verdict in recorded_rows() if verdict == "exact"]
        self.assertEqual(len(exact), 26)
        for text in exact:
            with self.subTest(text=text):
                item = expected[text]
                payment = validate.Proposal(item["amount_cents"], item["recipient"])
                self.assertEqual(possible_proposals(text), {payment})

    def test_no_reply_can_make_a_clear_request_a_wrong_proposal(self):
        # The rules leave one possible proposal for a text: whatever the model answers, a
        # clear request is proposed exactly or refused. Three of the 30 can only be refused.
        refused = []
        for item in REQUESTS["clear"]:
            possible = possible_proposals(item["text"])
            if possible:
                expected = validate.Proposal(item["amount_cents"], item["recipient"])
                self.assertEqual(possible, {expected}, item["text"])
            else:
                refused.append(item["text"])
        self.assertEqual(
            refused,
            [
                "charge five dollars and email heidi@example.test",
                "Charge thirty dollars and fifty cents, receipt to quinn@example.test",
                "Charge 6 dollars 40 and mail xavier@example.test",
            ],
        )

    def test_every_unclear_request_is_refused_whatever_the_model_answers(self):
        for text in REQUESTS["unclear"]:
            with self.subTest(text=text):
                self.assertEqual(possible_proposals(text), set())


class TheAdaptersBound(unittest.TestCase):
    """#190, AC4: `eoa.model.live` states the bound of one call once, and whatever waits for that
    call agrees with it. The module needs `httpx`, so it is read here as text."""

    def setUp(self):
        live = (ROOT / "src/eoa/model/live.py").read_text(encoding="utf-8")
        (bound,) = re.findall(r"^TOTAL_TIMEOUT_S = ([\d.]+)$", live, re.M)
        self.bound = float(bound)

    def test_the_evaluation_waits_as_long_as_the_adapter(self):
        self.assertEqual(evaluate.TIMEOUT_S, self.bound)

    def test_the_recording_waits_longer_than_the_application(self):
        # So a reply past the bound is read as the application's refusal, not as no answer.
        self.assertGreaterEqual(record_run.REPLY_TIMEOUT_S, self.bound + 10)

    def test_the_page_names_the_longest_wait_and_gives_no_request_up_before_it(self):
        static = ROOT / "src/eoa/app/static"
        shop = (static / "shop.js").read_text(encoding="utf-8")
        minutes = {60: "a minute", 120: "two minutes", 180: "three minutes", 240: "four minutes"}
        said = f"a few seconds, and up to {minutes[self.bound]} on a slow machine."
        self.assertIn(said, shop)
        # `app.js` sends the requests of `shop.js`.
        for page in (shop, (static / "app.js").read_text(encoding="utf-8")):
            for limit in ("AbortController", "AbortSignal", "signal:"):
                self.assertNotIn(limit, page)


class Evaluation(Commands):
    def test_it_writes_the_table_under_the_model_the_architecture_and_the_time(self):
        with StubServer(eager) as server:
            status, out, err = self.run_main(evaluate.main, server.url, EOA_LLM_ARCH="x86_64")
        self.assertEqual(status, 0, err)
        path, text = self.written()
        self.assertRegex(path.name, r"^qwen2\.5-3b-instruct-q4_k_m-x86_64-\d{8}T\d{6}Z\.md$")
        self.assertIn(f"evaluation: {path}", out)
        self.assertTrue(text.startswith("# The 55-request evaluation of the live model\n"), text)
        self.assertIn("- **Requests**: `requests.json`: 30 clear, 25 that must be refused", text)
        self.assertIn("| 27/30 | 3 | 0 | 25/25 | 0 |", text)
        self.assertIn(f"build `{BUILD}`", text)
        self.assertIn("- **Architecture**: x86_64", text)
        rows = [line for line in text.splitlines() if re.match(r"\| \d+ \| ", line)]
        self.assertEqual(len(rows), 55)
        payment = "1250 cents to `a@example.test`"
        self.assertIn(f"| {payment} | {payment} | exact |", rows[0])
        self.assertIn("| a refusal | refused: `amount_mismatch` | refused |", rows[38])
        self.assertRegex(rows[0], r"\| \d+\.\d\d \|$")

    def test_its_own_texts_state_no_count_of_another_fixture(self):
        # AC10: the count is read from the fixture, and what names it says 55.
        source = (MODEL / "evaluate.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\b40\b", source))
        for path in (ROOT / "Makefile", ROOT / "docs" / "testing.md"):
            with self.subTest(path=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"\bthe 40 requests\b")
                self.assertIn("the 55 requests", text)

    def test_it_sends_the_adapters_own_request_once_for_each_of_the_55(self):
        with StubServer(eager) as server:
            self.run_main(evaluate.main, server.url)
        texts = [item["text"] for item in REQUESTS["clear"]] + REQUESTS["unclear"]
        self.assertEqual(server.bodies, [validate.request_body(text) for text in texts])

    def test_an_unclear_request_that_is_proposed_ends_with_status_1(self):
        # No request of the fixture can be proposed when it must not (above), so this one is of a
        # fixture that expects a refusal of a clear request.
        wrong = {**REQUESTS, "unclear": [*REQUESTS["unclear"], REQUESTS["clear"][0]["text"]]}
        fixture = self.out.parent / "wrong.json"
        fixture.write_text(json.dumps(wrong), encoding="utf-8")
        with StubServer(eager) as server:
            status, out, _ = self.run_main(evaluate.main, server.url, "--requests", str(fixture))
        self.assertEqual(status, 1)
        _, text = self.written()
        self.assertIn("| 27/30 | 3 | 0 | 25/26 | 1 |", text)
        self.assertIn("| a refusal | 1250 cents to `a@example.test` | WRONG |", text)
        self.assertIn("unclear 25/26 refused, 1 proposed", out)

    def test_the_name_takes_the_model_given_and_this_machines_architecture(self):
        with StubServer(eager) as server:
            self.run_main(evaluate.main, server.url, EOA_LLM_MODEL="qwen2.5 1.5b/q4")
        path, _ = self.written()
        self.assertTrue(path.name.startswith(f"qwen2.5-1.5b-q4-{evaluate.platform.machine()}-"))

    def test_without_the_url_nothing_is_run(self):
        status, _, err = self.run_main(evaluate.main, None)
        self.assertEqual(status, 2)
        self.assertIn("EOA_LLM_URL is not set", err)
        self.assertFalse(self.out.exists())

    def test_a_server_that_does_not_answer_is_no_evaluation(self):
        with StubServer(eager) as server:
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
            return {"error": "no slot"} if text == REQUESTS["unclear"][-1] else eager(text)

        with StubServer(broken_on_the_last) as server:
            status, _, err = self.run_main(evaluate.main, server.url)
        self.assertEqual(status, 2)
        self.assertIn("1 of 55 requests got no reply of the model", err)
        _, text = self.written()
        self.assertIn("- **No reply of the model**: 1 of 55", text)
        self.assertIn("refused: `model_error`", text)

    def test_a_table_says_that_every_request_got_a_reply_of_the_model(self):
        with StubServer(eager) as server:
            self.run_main(evaluate.main, server.url)
        _, text = self.written()
        self.assertIn("- **No reply of the model**: 0 of 55", text)


class Retention(Commands):
    def test_it_reports_each_route_and_asserts_nothing(self):
        with StubServer(eager) as server:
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
        with StubServer(eager) as server:
            self.run_main(retention.main, server.url)
        first, second = (body["messages"][1]["content"] for body in server.bodies)
        self.assertRegex(first, r"^charge 12\.50 and email the receipt to eoa[0-9a-f]{16}@")
        self.assertEqual(server.bodies[0], validate.request_body(first))
        self.assertEqual(second, retention.OTHER_REQUEST)

    def test_a_server_that_does_not_answer_is_no_report(self):
        with StubServer(eager) as server:
            url = server.url
        status, _, err = self.run_main(retention.main, url)
        self.assertEqual(status, 2)
        self.assertIn("did not answer", err)
        self.assertFalse(self.out.exists())


SHA = "0123456789ab" + "c" * 28
IMAGES = {"eoa-app": "sha256:" + "a" * 64, "eoa-llm": "sha256:" + "b" * 64}
AT = "2026-12-26T18:00:00+00:00"


class StandInStack:
    """The application's API, and the `git` and `docker` commands the recording runs. The API
    refuses what the real one refuses: a change without the JSON type, the session's cookie or
    its forgery value, and a registration without the consent's version."""

    def __init__(self, proposal=None, charges=None, statuses=("started", "run_complete")):
        stack = self
        self.proposal, self.statuses = proposal or {}, statuses
        self.charges = charges or {"none": 2, "both": 1}
        self.requests, self.commands, self.runs, self.reads = [], [], {}, {}
        self.password = None
        self.dirty, self.tag, self.weights = "", SHA[:12], record_run.pinned("MODEL_SHA256")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, body, cookie=None):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                if cookie:
                    self.send_header("Set-Cookie", f"{cookie}; HttpOnly; Path=/; SameSite=strict")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                stack.requests.append(("GET", self.path, None))
                self.answer(*stack.get(self.path, self.headers))

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stack.requests.append(("POST", self.path, body))
                self.answer(*stack.post(self.path, self.headers, body))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    __enter__, __exit__ = StubServer.__enter__, StubServer.__exit__

    def get(self, path, headers):
        if path == "/api/consent":
            return 200, {"version": "7", "text": "the text"}
        if headers.get("Cookie") != "eoa_session=token":
            return 401, {"error": "unauthenticated"}
        run_id = path.removeprefix("/api/runs/")
        fix = self.runs[run_id]
        self.reads[run_id] = self.reads.get(run_id, 0) + 1
        status = self.statuses[min(self.reads[run_id], len(self.statuses)) - 1]
        charges = self.charges[fix]
        # None: a run that ended before either service recorded anything.
        entries = [("payments", "payments.charge")] * (charges or 0)
        entries += [] if charges is None else [("email", "email.send")]
        ledger = [
            {"service": service, "effect_id": at, "tool": tool, "committed_at": AT}
            for at, (service, tool) in enumerate(entries, 1)
        ]
        return 200, {"run_id": run_id, "status": status, "fix": fix, "ledger": ledger}

    def post(self, path, headers, body):
        if headers.get("Content-Type") != "application/json":
            return 403, {"error": "forgery_check_failed"}
        if path == "/api/register":
            self.password = body["password"]
            found = 201 if body["consent_version"] == "7" else 422
            return found, {"status": "registered"}
        if path == "/api/login":
            session = {"username": body["username"], "csrf": "forgery", "expires_at": AT}
            return 200, session, "eoa_session=token"
        if (headers.get("Cookie"), headers.get("X-EOA-CSRF")) != ("eoa_session=token", "forgery"):
            return 403, {"error": "forgery_check_failed"}
        if path == "/api/proposals":
            found = {"amount_cents": 1250, "recipient": "customer@example.org", "expires_at": AT}
            return 200, self.proposal or {"proposal_id": f"p{len(self.runs)}", **found}
        run_id = f"app-{len(self.runs)}"
        self.runs[run_id] = body["fix"]
        return 202, {"run_id": run_id}

    def command(self, *words):
        """What `git` or `docker` would print."""
        self.commands.append(words)
        if words[:2] == ("git", "rev-parse"):
            return SHA
        if words[:2] == ("git", "status"):
            return self.dirty
        if words[:2] == ("docker", "exec"):
            return self.events(words[-1].split("/")[-2])
        if words[:2] == ("docker", "info"):
            return "Docker Desktop, linux/aarch64, 12 CPUs, 8322834432 bytes of memory"
        assert words[:3] == ("docker", "inspect", "--format"), words
        name = "eoa-llm" if words[-1] == "eoa-app-local-llm-1" else "eoa-app"
        if "Labels" in words[3]:
            return self.weights if "sha256" in words[3] else "qwen.gguf"
        return f"{name}:{self.tag} {IMAGES[name]}"

    def events(self, run_id):
        fix = self.runs[run_id]
        found = [
            {"event": "run_start", "fault": "T4", "fix": fix},
            {"event": "worker_start", "attempt": 0, "resume": "start"},
            {"event": "crash", "attempt": 0, "point": "T4"},
            {"event": "restart", "attempt": 1, "restarts": 1},
            {"event": "run_complete", "restarts": 1},
        ]
        return "\n".join(json.dumps({"ts": AT, "run_id": run_id, **each}) for each in found) + "\n"


class TheRecording(unittest.TestCase):
    """#170, AC3: `record_run.py`, which is run beside the application, here a stand-in."""

    def record(self, stack):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(record_run, "command", stack.command),
            mock.patch.object(record_run, "POLL_S", 0.0),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                status = record_run.main(["--url", stack.url])
            except SystemExit as stopped:
                status = stopped.code
        return status, out.getvalue(), err.getvalue()

    def test_it_records_both_payments_in_the_form_of_the_document(self):
        with StandInStack() as stack:
            status, out, err = self.record(stack)
        self.assertEqual((status, err.count("NOT")), (0, 0), err)
        values = record_run.read(out)
        self.assertEqual(record_run.missing(values), [])
        self.assertEqual(record_run.problems(values), [])
        self.assertEqual(values["commit"], SHA)
        self.assertEqual(values["app_image"], IMAGES["eoa-app"])
        self.assertEqual(values["llm_image"], IMAGES["eoa-llm"])
        self.assertEqual(values["none_request"], record_run.REQUEST)
        self.assertIn("1250 cents", values["none_proposal"])
        self.assertEqual(values["none_ledger"].count("payments.charge"), 2)
        self.assertEqual(values["both_ledger"].count("payments.charge"), 1)
        self.assertIn('"event": "crash"', values["both_events"])

    def test_it_asks_and_confirms_as_the_page_does_and_waits_for_the_end(self):
        with StandInStack(statuses=("started", "interrupted", "started", "run_complete")) as stack:
            self.record(stack)
        sent = [(path, body) for method, path, body in stack.requests if method == "POST"]
        self.assertEqual(sent[2], ("/api/proposals", {"text": record_run.REQUEST}))
        self.assertEqual(sent[3], ("/api/proposals/p0/confirm", {"fix": "none", "fault": "T4"}))
        self.assertEqual(sent[5], ("/api/proposals/p1/confirm", {"fix": "both", "fault": "T4"}))
        self.assertEqual(stack.reads, {"app-0": 4, "app-1": 4})

    def test_the_password_is_new_each_time_and_never_printed(self):
        seen = set()
        for _ in range(2):
            with StandInStack() as stack:
                _, out, err = self.record(stack)
            self.assertGreaterEqual(len(stack.password), 24)
            self.assertNotIn(stack.password, out + err)
            seen.add(stack.password)
        self.assertEqual(len(seen), 2)

    def test_a_refusal_of_the_model_ends_with_its_code_and_records_nothing(self):
        with StandInStack(proposal={"refusal": "declined", "reason": "A sentence."}) as stack:
            status, out, err = self.record(stack)
        self.assertEqual((status, out), (2, ""))
        self.assertIn("declined", err)
        self.assertEqual(stack.runs, {}, "nothing was confirmed")

    def test_a_proposal_that_is_not_the_request_is_not_confirmed(self):
        wrong = {"proposal_id": "p0", "amount_cents": 125, "recipient": "customer@example.org"}
        with StandInStack(proposal={**wrong, "expires_at": AT}) as stack:
            status, out, _ = self.record(stack)
        self.assertEqual((status, out, stack.runs), (2, "", {}))

    def test_a_result_that_is_not_the_expected_one_is_printed_and_ends_with_status_1(self):
        with StandInStack(charges={"none": 1, "both": 1}) as stack:
            status, out, err = self.record(stack)
        self.assertEqual(status, 1)
        self.assertEqual(record_run.read(out)["none_ledger"].count("payments.charge"), 1)
        self.assertIn("NOT AS EXPECTED: none_ledger", err)

    def test_an_ended_run_with_an_empty_ledger_is_said_to_be_not_as_expected(self):
        with StandInStack(charges={"none": None, "both": 1}) as stack:
            status, out, err = self.record(stack)
        self.assertEqual(status, 1)
        self.assertEqual(record_run.read(out)["none_ledger"], "{}")
        self.assertIn("NOT AS EXPECTED: none_ledger: 0 charges and 0 receipts, not 2 and 1", err)
        self.assertNotIn("NOT AS EXPECTED: both", err)

    def test_a_run_that_does_not_end_is_given_up(self):
        with (
            StandInStack(statuses=("started",)) as stack,
            mock.patch.object(record_run, "RUN_WAIT_S", 0.05),
        ):
            status, out, err = self.record(stack)
        self.assertEqual((status, out), (2, ""))
        self.assertIn("app-0 did not end", err)

    def test_another_commit_s_images_or_a_changed_tree_are_not_recorded(self):
        for change, words in (
            ({"tag": "ffffffffffff"}, "eoa-app:ffffffffffff"),
            ({"dirty": " M src/eoa/app/web.py"}, "src/eoa/app/web.py"),
        ):
            with self.subTest(change), StandInStack() as stack:
                vars(stack).update(change)
                status, out, err = self.record(stack)
                self.assertEqual((status, out, stack.requests), (2, "", []))
                self.assertIn(words, err)

    def test_an_application_that_does_not_answer_is_no_recording(self):
        with StandInStack() as stack:
            pass
        status, out, err = self.record(stack)
        self.assertEqual((status, out), (2, ""))
        self.assertIn("did not answer", err)

    def test_the_events_are_read_where_the_agent_host_keeps_them(self):
        host = (ROOT / "src/eoa/runtime/agent_host.py").read_text(encoding="utf-8")
        contract = (ROOT / "src/eoa/services/contract.py").read_text(encoding="utf-8")
        (state,) = re.findall(r'^STATE_DIR = "(.*)"$', host, re.M)
        (runs,) = re.findall(r'^RUNS_ROOT = "(.*)"$', contract, re.M)
        self.assertEqual(record_run.RUNS, f"{state}/{runs}")
        self.assertIn('return run_dir(self.state_dir, run_id) / "events.jsonl"', host)
        with StandInStack() as stack:
            self.record(stack)
        self.assertIn(
            (
                "docker",
                "exec",
                "eoa-app-local-agent-host-1",
                "cat",
                "/tmp/eoa-agent-host/experiments/runs/app-0/events.jsonl",
            ),
            stack.commands,
        )


class TheRecordedRun(unittest.TestCase):
    """`docs/app/recorded-run.md`: the script's form, filled on the maintainer's machine."""

    def setUp(self):
        self.text = (ROOT / "docs" / "app" / "recorded-run.md").read_text(encoding="utf-8")

    def test_the_document_has_the_form_the_script_prints(self):
        self.assertEqual(record_run.render(record_run.read(self.text)), self.text)

    def test_it_says_where_the_run_was_made_and_not_by_whom(self):
        for text in (record_run.FORM, self.text):
            self.assertIn("printed this page; it was run on the maintainer's machine (", text)
            self.assertNotIn("the maintainer ran it", text)

    def test_the_form_names_every_value_that_is_not_recorded(self):
        empty = record_run.read(record_run.render(record_run.EMPTY))
        self.assertEqual(record_run.missing(empty), list(record_run.EMPTY))
        with self.assertRaises(ValueError):
            record_run.read("# Another document\n")

    def test_every_value_is_recorded_and_shows_two_charges_then_one(self):
        values = record_run.read(self.text)
        missing = record_run.missing(values)
        if missing:
            self.skipTest(
                "docs/app/recorded-run.md is not filled: its run is not committed yet"
                f" (docs/testing.md, The Recorded Run). Still to be recorded: {missing}"
            )
        self.assertEqual(record_run.problems(values), [])


if __name__ == "__main__":
    unittest.main()
