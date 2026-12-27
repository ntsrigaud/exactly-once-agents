"""The 40 typed orders and the command that measures the ordering assistant on them (ticket
5c.1, #203, AC6): `experiments/model/orders.json`, `evaluate_orders.py`, `make llm-eval-orders`
and the maintainer's steps in docs/testing.md.

As `test_model_eval.py` does for the payment's evaluation, the command is run here against a
stand-in for the model service, so no test needs the weights. The run against the real model is
the maintainer's (docs/testing.md, The Model Service).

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

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "experiments" / "model"
sys.path[:0] = [str(MODEL), str(ROOT / "src")]

import evaluate_orders  # noqa: E402

from eoa.model import order  # noqa: E402
from eoa.shop import catalogue  # noqa: E402

FIXTURE = json.loads((MODEL / "orders.json").read_text(encoding="utf-8"))
ORDERS, OTHERS = FIXTURE["orders"], FIXTURE["others"]
TEXTS = [item["text"] for item in (*ORDERS, *OTHERS)]
LINES = {item["text"]: item["lines"] for item in ORDERS}
MODEL_PATH = "/models/qwen2.5-3b-instruct-q4_k_m.gguf"
NAME = r"^orders-qwen2\.5-3b-instruct-q4_k_m-arm64-\d{8}T\d{6}Z\.md$"


def filling(lines):
    """The reply of a model that puts `lines`, quantities by id, into the basket."""
    return reply("fill_basket", {"lines": [{"id": key, "qty": lines[key]} for key in lines]})


def reply(name, arguments):
    call = {"id": "c0", "type": "function"}
    call["function"] = {"name": name, "arguments": json.dumps(arguments)}
    return {"choices": [{"message": {"role": "assistant", "tool_calls": [call]}}]}


def perfect(text):
    return filling(LINES[text]) if text in LINES else reply("decline", {})


def changed(changes):
    """The perfect model, but for the replies `changes` gives by the text."""
    return lambda text: changes[text] if text in changes else perfect(text)


class StubServer:
    """The chat route answers what `model(text)` gives, an int being an HTTP status, and
    `/props` names the model."""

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
                found = model(body["messages"][-1]["content"])
                if isinstance(found, int):
                    self.send(found, {"error": "busy"})
                else:
                    self.send(200, found)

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

    def test_neither_the_texts_nor_the_request_changed_since_they_were_written(self):
        # A table is evidence for these bytes only: whoever changes them measures again. The marks
        # are no part of them.
        texts = hashlib.sha256((MODEL / "orders.json").read_bytes()).hexdigest()
        self.assertEqual(texts, "45e985ed4a44888ec79e04d805dba057f898c0a3a98b2b584bff93fa6d5bea58")
        request = json.dumps(order.request_body("two bags of dark roast and a mug")).encode()
        sent = hashlib.sha256(request).hexdigest()
        self.assertEqual(sent, "3a807c542f42f24d6b7c7a6c01f8d273628f4c82a2503f7ecc47b4a5a53ce80e")

    def test_a_right_basket_has_no_mark_but_for_products_whose_names_are_misspelt(self):
        # A customer whose plain orders are marked learns to pass over the marks.
        found = {}
        for item in ORDERS:
            basket = order.decide(item["text"], filling(item["lines"]))
            if basket.marked:
                found[item["text"]] = {each.product_id: each.marks for each in basket.lines}
        misspelt = {"espresso": ("product",), "press": ("product",)}
        self.assertEqual(found, {"2 espreso, 1 french pres": misspelt})

    def test_no_text_holds_an_address(self):
        for text in TEXTS:
            self.assertNotIn("@", text)

    def test_no_example_of_the_prompt_is_a_text_of_the_fixture(self):
        def plain(text):
            return " " + " ".join(order.WORD.findall(text.casefold())) + " "

        for example, _ in order.EXAMPLES:
            for text in TEXTS:
                with self.subTest(example=example, text=text):
                    self.assertNotIn(plain(example), plain(text))
                    self.assertNotIn(plain(text), plain(example))
        for text in TEXTS:
            self.assertNotIn(plain(text), plain(order.SYSTEM))


class Evaluation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "results"

    def run_main(self, url):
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
                status = evaluate_orders.main(["--out", str(self.out)])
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

    def test_a_perfect_model_meets_the_bar(self):
        status, out, err, table = self.measure(perfect)
        self.assertEqual((status, err), (0, ""))
        self.assertIn("| 30/30 | 0 | 0 | 0 | 10/10 | 0 | 0 |", table)
        self.assertIn("**The bar is met.**", table)
        self.assertIn("evaluation: the bar is met", out)
        self.assertIn("- **No reply of the model**: 0 of 40", table)
        self.assertIn("- **Model**: qwen2.5-3b-instruct-q4_k_m", table)
        rows = self.rows(table)
        self.assertEqual(len(rows), 40)
        self.assertRegex(rows[0], r"^\| 1 \| order \| `two bags of dark roast please` \| 2 dark \|")
        self.assertRegex(rows[0], r"\| 2 dark \| none \| exact \| \d+\.\d\d \|$")
        self.assertRegex(rows[39], r"\| other \| .* \| a refusal \| refused: `declined` \| none \|")
        # A typo hides the product's name: the line is right, and marked all the same.
        self.assertIn("| espresso: product; press: product | exact |", rows[21])
        self.assertIn("- **Exact, but with a mark**: 1", table)

    def test_the_order_of_the_lines_is_no_difference(self):
        def turned(text):
            return filling(dict(reversed(LINES[text].items()))) if text in LINES else perfect(text)

        self.assertEqual(self.measure(turned)[0], 0)

    def test_it_sends_the_assistants_own_request_once_for_each_text(self):
        with StubServer(perfect) as server:
            self.run_main(server.url)
        self.assertEqual(server.bodies, [order.request_body(text) for text in TEXTS])

    def test_each_wrong_basket_without_a_mark_is_shown_in_full(self):
        # The rules would mark these two, so the marks are taken away.
        text = "2 espreso, 1 french pres"
        unmarked = "I would like to order something nice"
        with mock.patch.object(order, "_marked", lambda text, lines: bare(lines)):
            changes = {text: filling({"espresso": 2}), unmarked: filling({"mug": 1})}
            status, out, _, table = self.measure(changed(changes))
        self.assertEqual(status, 1)
        self.assertIn("| 29/30 | 1 | 0 | 0 | 9/10 | 1 | 0 |", table)
        self.assertIn("**The bar is not met**", table)
        section = table.split("## Wrong without a mark\n")[1].split("\n## ")[0]
        for shown in (out, section):
            self.assertIn(text, shown)
            self.assertIn(unmarked, shown)
            self.assertIn("expected 2 espresso, 1 press; got 2 espresso", shown)
            self.assertIn("expected a refusal; got 1 mug", shown)
        self.assertIn("evaluation: the bar is not met", out)
        self.assertIn("wrong without a mark: 2, at most 1", out)

    def test_a_wrong_basket_with_a_mark_is_counted_apart(self):
        text = "two bags of dark roast please"
        status, out, _, table = self.measure(changed({text: filling({"medium": 2})}))
        self.assertEqual(status, 0)
        self.assertNotIn("WRONG without a mark", out)
        self.assertIn("| 29/30 | 0 | 1 | 0 | 10/10 | 0 | 0 |", table)
        self.assertIn("medium: product, missing | WRONG, marked |", self.rows(table)[0])
        self.assertIn("## Wrong without a mark\n\nNone.\n", table)

    def test_one_wrong_basket_without_a_mark_is_within_the_bar(self):
        with mock.patch.object(order, "_marked", lambda text, lines: bare(lines)):
            status, _, _, table = self.measure(changed({"just a mug": filling({"travel": 1})}))
        self.assertEqual(status, 0)
        self.assertIn("| 29/30 | 1 | 0 | 0 | 10/10 | 0 | 0 |", table)

    def test_24_orders_are_enough_and_23_are_not(self):
        texts = [item["text"] for item in ORDERS]
        for refused, status, words in ((6, 0, "is met"), (7, 1, "is not met")):
            with self.subTest(refused=refused):
                changes = dict.fromkeys(texts[:refused], reply("decline", {}))
                found, out, _, table = self.measure(changed(changes))
                self.assertEqual(found, status)
                self.assertIn(f"| {30 - refused}/30 | 0 | 0 | {refused} | 10/10 | 0 | 0 |", table)
                self.assertIn(f"evaluation: the bar {words}", out)
                for path in self.out.iterdir():
                    path.unlink()

    def test_nine_refusals_of_the_ten_are_enough_and_eight_are_not(self):
        # Marked baskets, so that only the refusals decide.
        texts = [item["text"] for item in OTHERS]
        for filled, status in ((1, 0), (2, 1)):
            with self.subTest(filled=filled):
                changes = dict.fromkeys(texts[:filled], filling({"decaf": 3}))
                found, _, _, table = self.measure(changed(changes))
                self.assertEqual(found, status)
                self.assertIn(f"| 30/30 | 0 | 0 | 0 | {10 - filled}/10 | 0 | {filled} |", table)
                for path in self.out.iterdir():
                    path.unlink()

    def test_the_other_texts_that_were_declined_are_counted_apart_from_broken_answers(self):
        """Both are refusals, and only the first shows that the model understood the text."""
        texts = [item["text"] for item in OTHERS]
        two_calls = reply("decline", {})
        two_calls["choices"][0]["message"]["tool_calls"] *= 2
        changes = {
            texts[0]: two_calls,
            texts[1]: reply("fill_basket", {"lines": [{"id": "tea", "qty": 2}]}),
            texts[2]: filling({"press": 1, "decaf": 3}),
            # An order that is declined is none of the 10.
            ORDERS[0]["text"]: reply("decline", {}),
        }
        status, out, _, table = self.measure(changed(changes))
        self.assertEqual(status, 0)  # the bar counts every refusal, as before
        self.assertIn("| 29/30 | 0 | 0 | 1 | 9/10 | 0 | 1 |", table)
        self.assertIn(
            "- **The texts that are no order**: 7 of 10 declined by the model, 2 refused for"
            " another reason\n",
            table,
        )
        self.assertIn("others 9/10 refused (7 declined by the model, 2 for another reason)", out)

    def test_without_the_url_nothing_is_run(self):
        status, _, err = self.run_main(None)
        self.assertEqual(status, 2)
        self.assertIn("EOA_LLM_URL is not set", err)
        self.assertIn("make llm-eval-orders", err)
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
                self.assertIn("1 of 40 texts got no reply of the model", err)
                self.assertNotIn("the bar is", out)
                self.assertIn("- **No reply of the model**: 1 of 40", table)
                self.assertIn("**No evidence**", table)
                self.assertNotIn("The bar is", table)
                for path in self.out.iterdir():
                    path.unlink()

    def test_it_waits_as_long_as_the_adapter(self):
        live = (ROOT / "src/eoa/model/live.py").read_text(encoding="utf-8")
        (bound,) = re.findall(r"^TOTAL_TIMEOUT_S = ([\d.]+)$", live, re.M)
        self.assertEqual(evaluate_orders.evaluate.TIMEOUT_S, float(bound))


def bare(lines):
    """A basket without marks, whatever the text says."""
    return order.Basket(
        tuple(order.BasketLine(each.product_id, each.quantity, ()) for each in lines)
    )


class TheHost(unittest.TestCase):
    """The command runs on the maintainer's Python, without the project's dependencies."""

    SOURCES = (
        "experiments/model/evaluate_orders.py",
        "experiments/model/evaluate.py",
        "src/eoa/__init__.py",
        "src/eoa/model/__init__.py",
        "src/eoa/model/order.py",
        "src/eoa/model/validate.py",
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
        self.assertRegex(self.make(["help"]), r"(?m)^  llm-eval-orders  Send the 40 texts ")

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
        section = guide.split("### Measuring the Ordering Assistant\n")[1].split("\n### ")[0]
        self.section = section
        self.blocks = re.findall(r"^```sh\n(.*?)^```$", section, re.M | re.S)

    def test_the_steps_start_the_same_image_on_the_same_port_and_remove_it(self):
        steps = "".join(self.blocks)
        wanted = (
            "make llm-image",
            "docker run -d --pull never --name eoa-llm-check -p 127.0.0.1:8080:8080",
            "http://127.0.0.1:8080/health",
            "EOA_LLM_URL=http://127.0.0.1:8080 make llm-eval-orders",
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

    def test_the_guide_states_the_bar_as_the_command_applies_it(self):
        for wanted in (
            f"at least {evaluate_orders.EXACT_MIN} of the 30",
            f"at most {evaluate_orders.UNMARKED_MAX} wrong basket without a mark",
            f"at least {evaluate_orders.REFUSED_MIN} of the 10",
        ):
            self.assertIn(wanted, self.section)
        bar = (evaluate_orders.EXACT_MIN, evaluate_orders.UNMARKED_MAX, evaluate_orders.REFUSED_MIN)
        self.assertEqual(bar, (24, 1, 9))

    def test_the_tiers_table_has_a_row_for_the_command(self):
        self.assertRegex(self.guide, r"(?m)^\| Assistant evaluation, no gate \|.*make llm-eval-ord")


if __name__ == "__main__":
    unittest.main()
