"""The commands of `experiments/model/` beside the assistant's evaluation (tickets 5.4, #168, and
5d.4, #210): the retention check, the recording, and the document the recording fills.

The retention check is run here against a stand-in for the model service's HTTP interface, an
`http.server` on 127.0.0.1, so no test needs the weights or the `eoa-llm` image. The run against
the real model is the maintainer's (docs/testing.md, The Model Service); what these tests show is
that the command sends the assistant's request, writes its report under the right name, and ends
with the right status. The evaluation is `test_order_eval.py`.

Standard library only, as the commands are: `eoa.model.order` is loaded from `src/`.
"""

import ast
import contextlib
import hashlib
import io
import json
import os
import platform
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

import record_run  # noqa: E402
import retention  # noqa: E402

from eoa.model import order, wish  # noqa: E402
from eoa.shop import catalogue  # noqa: E402

MODEL_PATH = "/models/qwen2.5-3b-instruct-q4_k_m.gguf"
BUILD = "b13709-4d2408eae"
CALL = {"id": "c0", "type": "function", "function": {"name": "decline", "arguments": "{}"}}
DECLINED = {"choices": [{"message": {"role": "assistant", "tool_calls": [CALL]}}]}


class StubServer:
    """A stand-in for the model service: the chat route declines every text, `/props` names the
    model, and `/slots` shows the last prompt, as a server that keeps one would."""

    def __init__(self):
        stub = self
        self.bodies, self.last = [], ""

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
                if self.path != order.COMPLETIONS_PATH:
                    self.send(404, {"error": "not found"})
                else:
                    self.send(200, DECLINED)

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


class TheAdaptersBound(unittest.TestCase):
    """#190, AC4: `eoa.model.live` states the bound of one call once, and whatever waits for that
    call agrees with it. The module needs `httpx`, so it is read here as text."""

    def setUp(self):
        live = (ROOT / "src/eoa/model/live.py").read_text(encoding="utf-8")
        (bound,) = re.findall(r"^TOTAL_TIMEOUT_S = ([\d.]+)$", live, re.M)
        self.bound = float(bound)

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


class TheEarlierApplication(unittest.TestCase):
    """#211, AC3: the 55 requests went with the typed payment, and their tables stay."""

    def test_the_guide_says_whose_the_55_requests_are_and_where_to_find_them(self):
        guide = (ROOT / "docs" / "testing.md").read_text(encoding="utf-8")
        (said,) = [line for line in guide.splitlines() if "the 55 requests" in line]
        self.assertIn("the version before the shop", said)
        self.assertIn("`907c7cf3ef3a4669ea295bbb0e3918e0710243fa`", said)
        tables = re.findall(r"`(experiments/model/results/qwen[^`]+\.md)`", said)
        self.assertEqual(len(tables), 3)
        for table in tables:
            with self.subTest(table):
                self.assertTrue((ROOT / table).is_file())


class Retention(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "results"

    def check(self, url, **env):
        """(status, stdout, stderr) of the command with EOA_LLM_URL set to `url`, and `env`."""
        env = {"EOA_LLM_URL": url, **env} if url is not None else env
        out, err = io.StringIO(), io.StringIO()
        kept = {key: value for key, value in os.environ.items() if not key.startswith("EOA_LLM_")}
        with (
            mock.patch.dict(os.environ, {**kept, **env}, clear=True),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                status = retention.main(["--out", str(self.out)])
            except SystemExit as stopped:
                status = stopped.code
        return status, out.getvalue(), err.getvalue()

    def test_it_reports_each_route_and_asserts_nothing(self):
        with StubServer() as server:
            status, out, err = self.check(server.url, EOA_LLM_ARCH="arm64")
        self.assertEqual(status, 0, err)
        (path,) = self.out.iterdir()
        text = path.read_text(encoding="utf-8")
        self.assertIn(f"build `{BUILD}`", text)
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

    def test_it_sends_the_marker_in_the_assistants_request(self):
        with StubServer() as server:
            self.check(server.url)
        first, second = (body["messages"][1]["content"] for body in server.bodies)
        self.assertRegex(first, r"^two bags of dark roast for eoa[0-9a-f]{16}$")
        self.assertEqual(server.bodies, [order.request_body(first), order.request_body(second)])
        self.assertEqual(second, retention.OTHER_REQUEST)

    def test_the_name_takes_the_model_given_and_this_machines_architecture(self):
        with StubServer() as server:
            self.check(server.url, EOA_LLM_MODEL="qwen2.5 1.5b/q4")
        (path,) = self.out.iterdir()
        self.assertTrue(
            path.name.startswith(f"retention-qwen2.5-1.5b-q4-{platform.machine()}-"), path.name
        )

    def test_without_the_url_nothing_is_run(self):
        status, _, err = self.check(None)
        self.assertEqual(status, 2)
        self.assertIn("EOA_LLM_URL is not set", err)
        self.assertIn("make llm-retention", err)
        self.assertFalse(self.out.exists())

    def test_a_server_that_does_not_answer_is_no_report(self):
        with StubServer() as server:
            url = server.url
        status, _, err = self.check(url)
        self.assertEqual(status, 2)
        self.assertIn("did not answer: model_unavailable", err)
        self.assertFalse(self.out.exists())


SHA = "0123456789ab" + "c" * 28
IMAGES = {"eoa-app": "sha256:" + "a" * 64, "eoa-llm": "sha256:" + "b" * 64}
AT = "2026-12-26T18:00:00+00:00"
NO_TIME = "worked out from the other steps"
# The barista's reply to the recorded order: three bags and a mug, $64.50.
GOOD = {
    "lines": [
        {
            "product_id": product_id,
            "option_id": None,
            "option_name": None,
            "name": name,
            "price_cents": price,
            "quantity": quantity,
            "line_cents": price * quantity,
            "marks": [],
        }
        for product_id, name, price, quantity in (
            ("medium", "Orchard Medium Roast", 1350, 3),
            ("travel", "Comet Travel Mug", 2400, 1),
        )
    ]
}
TOTAL = 6450


def choice(**asked):
    """The barista's reply to a wish that was understood so: what the shop's own rules choose."""
    chosen = wish.choose(wish.Wish(**asked))
    products = [
        {
            "product_id": each.product.product_id,
            "name": each.product.name,
            "price_cents": each.product.price_cents,
            "option_id": each.option.option_id if each.option else None,
            "option_name": each.option.name if each.option else None,
            "reason": each.reason,
        }
        for each in chosen.products
    ]
    found = {"wish": chosen.wish.asked, "marks": [], "products": products}
    return {**found, "more": chosen.more, "left_out": chosen.left_out}


WISH = "something warm, not too strong, under $5"
WARM = {"served": "hot", "strength": "mild", "max_cents": 500}

CASES = (("T4", "none"), ("T4", "both"), ("T3", "none"), ("T3", "both"))


def table_8():
    """The steps of each failure and fix, and its charges, as ADR 0013 states them."""
    adr = (ROOT / "docs" / "adr" / "0013-the-shop.md").read_text(encoding="utf-8")
    table = adr.partition("**Table 8,")[2].partition("**Table 9,")[0]
    rows = re.findall(r"^\| `(T\d)` \| `(\w+)` \| (.+?) \| (\d) \| 1 \| \d \|$", table, re.M)
    return {
        (fault, fix): (re.findall(r"`(\w+)`", steps), int(charges))
        for fault, fix, steps, charges in rows
    }


def texts():
    """The sentence of each step. `eoa.app` needs a newer Python than a host may have, so the
    module is read and not imported."""
    module = ast.parse((ROOT / "src/eoa/app/timeline.py").read_text(encoding="utf-8"))
    (found,) = (
        each.value
        for each in module.body
        if isinstance(each, ast.Assign) and each.targets[0].id == "TEXTS"
    )
    return ast.literal_eval(found)


SOURCES = {"started": "run", "charged": "ledger", "charged_again": "ledger"}
CONCLUDED = ("reply_lost", "result_known", "payment_found")


class StandInStack:
    """The shop's API, and the `git` and `docker` commands the recording runs. The API refuses
    what the real one refuses: a change without the JSON type, the session's cookie or its forgery
    value, a registration without the consent's version, and a deletion too soon after a run.

    `answer` replaces the barista's reply to the order and `suggestion` the one to the wish,
    `stories` the steps and the charges of a case, `receipts` the number of them, and `refusals`
    says how often a deletion is refused first."""

    def __init__(
        self,
        answer=None,
        suggestion=None,
        stories=None,
        statuses=("started", "run_complete"),
        receipts=1,
        refusals=1,
        notes=(),
    ):
        stack = self
        self.reply, self.statuses, self.receipts = answer, statuses, receipts
        self.suggestion = suggestion or choice(**WARM)
        self.stories = {**table_8(), **(stories or {})}
        self.refusals, self.notes = refusals, list(notes)
        self.settings = {"fix": "both", "next_fault": "none"}
        self.requests, self.commands, self.orders, self.reads = [], [], {}, {}
        self.password, self.deleted = None, False
        self.dirty, self.tag, self.weights = "", SHA[:12], record_run.pinned("MODEL_SHA256")
        # The label of a container's image, by service, where it is not that of the files here.
        self.labels = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, body, cookie=None):
                data = b"" if status == 204 else json.dumps(body).encode()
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

            def change(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stack.requests.append((self.command, self.path, body))
                self.answer(*stack.change(self.command, self.path, self.headers, body))

            def do_POST(self):
                self.change()

            def do_PATCH(self):
                self.change()

            def do_DELETE(self):
                self.change()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    __enter__, __exit__ = StubServer.__enter__, StubServer.__exit__

    def get(self, path, headers):
        if path == "/api/consent":
            return 200, {"version": "7", "text": "the text"}
        if path == "/api/catalogue":
            facts = {fact: dict(words) for fact, words in catalogue.FACTS.items()}
            return 200, {"groups": [], "facts": facts, "products": []}
        if headers.get("Cookie") != "eoa_session=token":
            return 401, {"error": "unauthenticated"}
        if path == "/api/statement":
            lines = [
                {"effect_id": 1, "order_id": each, "amount_cents": TOTAL, "charged_at": AT}
                for each in self.orders
                for _ in range(self.charges(each))
            ]
            return 200, {"lines": lines, "total_cents": TOTAL * len(lines)}
        if path == "/api/operations/comparison":
            charges = sum(self.charges(each) for each in self.orders)
            return 200, {
                "orders": len(self.orders),
                "charges": charges,
                "expected_cents": TOTAL * len(self.orders),
                "charged_cents": TOTAL * charges,
                "not_ended": 0,
                "rows": [],
            }
        order_id = path.split("/")[-2 if path.endswith("/timeline") else -1]
        if path.endswith("/timeline"):
            return 200, self.timeline(order_id)
        self.reads[order_id] = self.reads.get(order_id, 0) + 1
        return 200, self.order(order_id)

    def charges(self, order_id):
        return self.stories[self.orders[order_id]][1]

    def order(self, order_id):
        read = self.reads.get(order_id, 0)
        status = self.statuses[min(max(read, 1), len(self.statuses)) - 1]
        entries = [("payments", "payments.charge")] * self.charges(order_id)
        entries += [("email", "email.send")] * self.receipts
        ledger = [
            {"service": service, "effect_id": at, "tool": tool, "committed_at": AT}
            for at, (service, tool) in enumerate(entries, 1)
        ]
        return {
            "order_id": order_id,
            "state": "confirmed",
            "created_at": AT,
            "total_cents": TOTAL,
            "recipient": record_run.RECIPIENT,
            "lines": GOOD["lines"],
            "run": {"run_id": f"app-{order_id}", "status": status, "started_at": AT},
            "ledger": ledger,
        }

    def timeline(self, order_id):
        fault, fix = self.orders[order_id]
        steps = [
            {
                "step": step,
                "source": SOURCES.get(step, "events"),
                "at": None if step in CONCLUDED else AT,
                "text": texts()[step],
            }
            for step in self.stories[(fault, fix)][0]
        ]
        found = {"order_id": order_id, "status": "run_complete", "fix": fix, "fault": fault}
        notes = [{"code": each, "text": f"The note {each}."} for each in self.notes]
        return {**found, "restarts": 0, "steps": steps, "notes": notes}

    def change(self, method, path, headers, body):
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
        if (method, path) == ("DELETE", "/api/account"):
            if body["password"] != self.password:
                return 401, {"error": "invalid_credentials"}
            if self.refusals:
                self.refusals -= 1
                return 409, {"error": "run_in_flight"}
            self.deleted = True
            return 204, None
        if (method, path) == ("PATCH", "/api/operations/settings"):
            self.settings.update(body)
            return 200, self.settings
        if path == "/api/assistant":
            return 200, self.suggestion if body == {"text": WISH} else self.reply or GOOD
        if path == "/api/orders":
            order_id = f"o{len(self.orders)}"
            # Not confirmed yet: what the next failure is, is read at the confirmation.
            self.orders[order_id] = (self.settings["next_fault"], self.settings["fix"])
            return 201, {**self.order(order_id), "run": None, "state": "proposed"}
        assert path.endswith("/confirm"), path
        order_id = path.split("/")[-2]
        self.orders[order_id] = (self.settings["next_fault"], self.settings["fix"])
        self.settings["next_fault"] = "none"
        return 202, {"run_id": f"app-{order_id}"}

    def command(self, *words):
        """What `git`, `docker` or docker/image_inputs.py would print."""
        self.commands.append(words)
        if words == (sys.executable, "docker/image_inputs.py", "commit"):
            return "eoa-app print-of-eoa-app\neoa-llm print-of-eoa-llm\n"
        if words[:2] == ("git", "rev-parse"):
            return SHA
        if words[:2] == ("git", "status"):
            return self.dirty
        if words[:2] == ("docker", "info"):
            return "Docker Desktop, linux/aarch64, 12 CPUs, 8322834432 bytes of memory"
        assert words[:3] == ("docker", "inspect", "--format"), words
        name = "eoa-llm" if words[-1] == "eoa-app-local-llm-1" else "eoa-app"
        if "eoa.llm.model" in words[3]:
            return self.weights if "sha256" in words[3] else "qwen.gguf"
        assert words[3].endswith('{{index .Config.Labels "eoa.inputs"}}'), words
        service = words[-1].removeprefix("eoa-app-local-").removesuffix("-1")
        label = self.labels.get(service, f"print-of-{name}")
        return f"{name}:{self.tag} {IMAGES[name]} {label}\n"


class TheRecording(unittest.TestCase):
    """#210, AC2: `record_run.py`, which is run beside the application, here a stand-in."""

    def record(self, stack):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(record_run, "command", stack.command),
            mock.patch.object(record_run, "POLL_S", 0.0),
            mock.patch.object(record_run, "DELETE_POLL_S", 0.0),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                status = record_run.main(["--url", stack.url])
            except SystemExit as stopped:
                status = stopped.code
        return status, out.getvalue(), err.getvalue()

    def test_it_records_the_four_orders_in_the_form_of_the_document(self):
        with StandInStack() as stack:
            status, out, err = self.record(stack)
        self.assertEqual((status, err.count("NOT")), (0, 0), err)
        values = record_run.read(out)
        self.assertEqual(record_run.problems(values), [])
        self.assertEqual(values["commit"], SHA)
        self.assertEqual(values["app_image"], IMAGES["eoa-app"])
        self.assertEqual(values["llm_image"], IMAGES["eoa-llm"])
        self.assertEqual(values["request"], record_run.REQUEST)
        self.assertEqual(values["basket"], "3 x Orchard Medium Roast, 1 x Comet Travel Mug")
        self.assertEqual(values["total"], "$64.50")
        self.assertEqual([values[f"{fault}_{fix}_charges"] for fault, fix in CASES], list("2121"))
        self.assertEqual([values[f"{fault}_{fix}_receipts"] for fault, fix in CASES], list("1111"))
        self.assertEqual(values["T4_none_charged"], "$129.00")
        self.assertEqual((values["orders"], values["charges"]), ("4", "6"))
        self.assertEqual((values["expected"], values["charged"]), ("$258.00", "$387.00"))

    def test_it_records_a_wish_with_what_was_understood_and_shown(self):
        # #245, AC2: in the words of the menu, with the reasons that the shop gave.
        with StandInStack() as stack:
            _, out, _ = self.record(stack)
        values = record_run.read(out)
        self.assertEqual(values["wish"], WISH)
        self.assertEqual(values["wish_understood"], "hot, mild, up to $5.00")
        self.assertEqual(
            values["wish_products"].splitlines(),
            [
                "| Harbour Flat White with whole milk | $4.60 | Hot, mild, within $5.00 |",
                "| Siesta Decaf Latte with whole milk | $4.70 | Hot, mild, within $5.00 |",
                "| Garden Mint Tea | $3.50 | Hot, mild, within $5.00 |",
            ],
        )
        self.assertEqual(values["wish_as_expected"], "yes")

    def test_the_wish_is_one_the_barista_was_measured_to_understand(self):
        (table,) = (MODEL / "results").glob("orders-*-20261229T051018Z.md")
        rows = table.read_text(encoding="utf-8").splitlines()
        (row,) = [line for line in rows if f"| `{record_run.WISH}` |" in line]
        self.assertIn(": flat, siesta, mint | none | understood |", row)
        self.assertEqual(record_run.UNDERSTOOD, WARM)
        shown = [each["product_id"] for each in choice(**WARM)["products"]]
        self.assertEqual(list(record_run.SHOWN), shown)

    def test_a_wish_that_is_understood_otherwise_is_printed_and_ends_with_status_1(self):
        for suggestion, said in (
            (choice(served="hot"), "understood as hot, not as hot, mild, up to $5.00"),
            (choice(served="iced", max_cents=300), "nothing fits without leaving out served"),
            ({**choice(**WARM), "marks": ["price"]}, "marked to be checked: price"),
        ):
            with self.subTest(said), StandInStack(suggestion=suggestion) as stack:
                status, out, err = self.record(stack)
                self.assertEqual(status, 1, err)
                self.assertIn("NOT AS EXPECTED: wish: no: ", err)
                self.assertIn(said, record_run.read(out)["wish_as_expected"])

    def test_an_order_taken_for_a_wish_or_a_wish_for_an_order_is_said_and_records_nothing(self):
        for change, said in (
            ({"answer": choice(served="hot")}, "the barista took the order for a wish"),
            ({"suggestion": GOOD}, "the barista took the wish for an order"),
            (
                {"suggestion": {"refusal": "declined", "reason": "A fixed sentence."}},
                "the barista refused the wish, declined: A fixed sentence.",
            ),
        ):
            with self.subTest(said), StandInStack(**change) as stack:
                status, out, err = self.record(stack)
                self.assertEqual((status, out, stack.orders), (2, "", {}))
                self.assertIn(said, err)
                self.assertTrue(stack.deleted)

    def test_the_page_tells_the_story_of_each_order_with_its_times(self):
        with StandInStack() as stack:
            _, out, _ = self.record(stack)
        values, said = record_run.read(out), texts()
        for case, (steps, _) in table_8().items():
            rows = values["_".join(case) + "_steps"].splitlines()
            self.assertEqual(
                rows,
                [
                    f"| {NO_TIME if step in CONCLUDED else '18:00:00.000'} | {said[step]} |"
                    for step in steps
                ],
            )

    def test_the_page_does_not_claim_that_the_reply_was_lost_with_the_fix_on(self):
        # ADR 0013, Section 8: that case rests on the choice alone, so no result proves it.
        with StandInStack() as stack:
            _, out, _ = self.record(stack)
        results = out.partition("## The Four Results")[2].partition("\n## ")[0]
        self.assertIn("the records are the same whether or not the reply was really lost", results)
        self.assertNotIn("one failure was made on purpose", out)

    def test_the_steps_it_expects_are_those_of_the_record(self):
        self.assertEqual(
            {case: (list(steps), charges) for case, (steps, charges) in record_run.CASES.items()},
            table_8(),
        )
        self.assertEqual(tuple(record_run.CASES), CASES)

    def test_the_order_it_types_is_one_the_model_was_measured_to_read(self):
        fixture = json.loads((MODEL / "orders.json").read_text(encoding="utf-8"))
        self.assertIn({"text": record_run.REQUEST, "lines": record_run.BASKET}, fixture["orders"])
        (table,) = (MODEL / "results").glob("orders-*-20261229T051018Z.md")
        rows = table.read_text(encoding="utf-8").splitlines()
        (row,) = [line for line in rows if f"| `{record_run.REQUEST}` |" in line]
        self.assertIn("| none | exact |", row)

    def test_it_orders_and_pays_as_the_pages_do_and_waits_for_the_end(self):
        with StandInStack(statuses=("started", "interrupted", "started", "run_complete")) as stack:
            status, _, err = self.record(stack)
        self.assertEqual(status, 0, err)
        sent = [each for each in stack.requests if each[0] != "GET"][2:]
        lines = [
            {"product_id": "medium", "option_id": None, "quantity": 3},
            {"product_id": "travel", "option_id": None, "quantity": 1},
        ]
        expected = [("POST", "/api/assistant", {"text": WISH})]
        for at, (fault, fix) in enumerate(CASES):
            expected += [
                ("PATCH", "/api/operations/settings", {"fix": fix, "next_fault": fault}),
                ("POST", "/api/assistant", {"text": record_run.REQUEST}),
                ("POST", "/api/orders", {"lines": lines, "recipient": "customer@example.org"}),
                ("POST", f"/api/orders/o{at}/confirm", {}),
            ]
        self.assertEqual(sent[: len(expected)], expected)
        self.assertEqual(stack.reads, {f"o{at}": 4 for at in range(4)})

    def test_the_account_is_deleted_once_the_quiet_minute_is_over(self):
        with StandInStack(refusals=3) as stack:
            status, _, err = self.record(stack)
        self.assertEqual((status, stack.deleted), (0, True), err)
        deletions = [each for each in stack.requests if each[0] == "DELETE"]
        self.assertEqual(deletions, [("DELETE", "/api/account", {"password": stack.password})] * 4)

    def test_an_account_that_cannot_be_deleted_is_said_and_fails_the_run(self):
        with (
            StandInStack(refusals=10_000) as stack,
            mock.patch.object(record_run, "DELETE_WAIT_S", 0.05),
        ):
            status, out, err = self.record(stack)
        self.assertEqual(status, 2)
        self.assertIn("the account was not deleted", err)
        self.assertIn("make down", err)
        self.assertEqual(record_run.problems(record_run.read(out)), [], "the page is not lost")

    def test_the_page_holds_no_address_but_the_made_up_one_and_no_name_of_an_account(self):
        with StandInStack() as stack:
            _, out, err = self.record(stack)
        self.assertEqual(set(re.findall(r"[\w.]+@[\w.]+\w", out)), {"customer@example.org"})
        ((_, _, account),) = [each for each in stack.requests if each[1] == "/api/register"]
        for secret in (account["username"], "eoa_session", "forgery"):
            self.assertNotIn(secret, out + err)

    def test_the_password_is_new_each_time_and_never_printed(self):
        seen = set()
        for _ in range(2):
            with StandInStack() as stack:
                _, out, err = self.record(stack)
            self.assertGreaterEqual(len(stack.password), 24)
            self.assertNotIn(stack.password, out + err)
            seen.add(stack.password)
        self.assertEqual(len(seen), 2)

    def test_a_refusal_or_a_time_out_of_the_model_is_said_and_records_nothing(self):
        for code in ("declined", "model_timeout"):
            answer = {"refusal": code, "reason": "A fixed sentence."}
            with self.subTest(code), StandInStack(answer=answer) as stack:
                status, out, err = self.record(stack)
                self.assertEqual((status, out), (2, ""))
                self.assertIn(f"the barista refused the order, {code}: A fixed sentence.", err)
                self.assertEqual(stack.orders, {}, "nothing was ordered")
                self.assertTrue(stack.deleted)

    def test_a_basket_that_is_not_what_was_typed_is_not_ordered(self):
        medium, travel = GOOD["lines"]
        for lines in ([medium], [{**medium, "quantity": 2}, travel], []):
            with self.subTest(lines=lines), StandInStack(answer={"lines": lines}) as stack:
                status, out, err = self.record(stack)
                self.assertEqual((status, out, stack.orders), (2, "", {}))
                self.assertIn("the barista's basket is not what was typed", err)
                self.assertTrue(stack.deleted)

    def test_a_result_that_is_not_the_expected_one_is_printed_and_ends_with_status_1(self):
        right = table_8()
        once = [step for step in right["T4", "none"][0] if step != "charged_again"]
        for change, case, said in (
            ({"stories": {("T4", "none"): (once, 1)}}, "T4_none", "1 charges and 1 receipts"),
            ({"stories": {("T3", "both"): right["T3", "none"]}}, "T3_both", "2 charges and 1 rec"),
            ({"receipts": 0}, "T4_both", "1 charges and 0 receipts, not 1 and 1"),
            # The right numbers of an order in which the chosen failure never happened.
            (
                {"stories": {("T4", "both"): (["started", "charged", "receipt_sent"], 1)}},
                "T4_both",
                "the steps are started, charged, receipt_sent",
            ),
            ({"notes": ["failure_not_seen"]}, "T3_none", "note failure_not_seen"),
        ):
            with self.subTest(change), StandInStack(**change) as stack:
                status, out, err = self.record(stack)
                self.assertEqual(status, 1)
                self.assertRegex(err, rf"NOT AS EXPECTED: {case}: .*{said}")
                self.assertIn(said, record_run.read(out)[f"{case}_as_expected"])
                self.assertTrue(stack.deleted)

    def test_a_run_that_does_not_end_is_given_up(self):
        with (
            StandInStack(statuses=("started",)) as stack,
            mock.patch.object(record_run, "RUN_WAIT_S", 0.05),
        ):
            status, out, err = self.record(stack)
        self.assertEqual((status, out), (2, ""))
        self.assertIn("the payment did not end in 0.05 s: it is started", err)
        self.assertTrue(stack.deleted)

    def test_a_reply_without_what_it_should_hold_is_no_recording(self):
        with StandInStack(answer={"proposal_id": "p"}) as stack:
            status, out, err = self.record(stack)
        self.assertEqual((status, out, stack.deleted), (2, "", True))
        self.assertIn("sent a reply without 'lines'", err)

    def test_another_commit_s_images_or_a_changed_tree_are_not_recorded(self):
        for change, words in (
            # Also under this commit's name, which a build of a changed tree has too (#246).
            ({"labels": {"web": "other"}}, "web runs eoa-app:0123456789ab, which is not built"),
            ({"labels": {"postgres": "other"}}, "`make down`, its accounts too, then start it"),
            ({"labels": {"llm": "other"}}, "llm runs eoa-llm:0123456789ab, which is not built"),
            ({"labels": {"web": ""}}, "web runs eoa-app:0123456789ab, which is not built"),
            ({"dirty": " M src/eoa/app/web.py"}, "src/eoa/app/web.py"),
        ):
            with self.subTest(change), StandInStack() as stack:
                vars(stack).update(change)
                status, out, err = self.record(stack)
                self.assertEqual((status, out, stack.requests), (2, "", []))
                self.assertIn(words, err)

    def test_images_of_the_commit_s_files_are_recorded_whatever_commit_they_are_named_for(self):
        # A commit that changes no input of an image leaves the shop's containers as they are.
        with StandInStack() as stack:
            stack.tag = "ffffffffffff"
            status, out, err = self.record(stack)
        self.assertEqual(status, 0, err)
        self.assertEqual(record_run.read(out)["commit"], SHA)

    def test_an_application_that_does_not_answer_is_no_recording(self):
        with StandInStack() as stack:
            pass
        status, out, err = self.record(stack)
        self.assertEqual((status, out), (2, ""))
        self.assertIn("did not answer", err)


# The page of version 0.3.0, recorded before the script asked for a wish, by its SHA-256. The
# maintainer's recording of the café replaces it (#245).
PAGE_OF_0_3_0 = "fb96d01f38b28f29ce58358c9973e5fee59867ecb3d42830b857a11cc53b35e7"


class TheRecordedRun(unittest.TestCase):
    """`docs/app/recorded-run.md`: the page the script printed on the maintainer's machine."""

    def setUp(self):
        self.text = (ROOT / "docs" / "app" / "recorded-run.md").read_text(encoding="utf-8")

    def test_it_says_where_the_run_was_made_and_not_by_whom(self):
        for text in (record_run.FORM, self.text):
            self.assertIn("printed this page; it was run on the maintainer's machine (", text)
            self.assertNotIn("the maintainer ran it", text)

    def test_another_document_is_not_read_as_a_recording(self):
        with self.assertRaises(ValueError):
            record_run.read("# Another document\n")

    def test_the_run_of_the_shop_has_the_scripts_form_and_the_expected_charges(self):
        if hashlib.sha256(self.text.encode()).hexdigest() == PAGE_OF_0_3_0:
            self.skipTest("the page is still the one of version 0.3.0, unchanged")
        values = record_run.read(self.text)
        self.assertEqual(record_run.render(values), self.text)
        self.assertEqual(record_run.problems(values), [])


if __name__ == "__main__":
    unittest.main()
