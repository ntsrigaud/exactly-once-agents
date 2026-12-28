"""The measurement of the café's barista on typed texts (tickets 5c.1, #203, and 6c.2, #242, AC6).

It sends each text of `orders.json` (30 clear orders and 10 texts that are no order) and of
`wishes.json` (wishes, and follow-ups with the products that were shown before them) once to a
running model service, applies the application's own request, rules and marks (`eoa.model.order`),
and writes a table: whether each part of the bar is met, then for each text what was expected,
what came out, the marks and the seconds.

The bar is Table 9 of ADR 0014 (`bar`). The number that matters most is the wrong baskets without
a mark, since nothing asks the customer to check them: each is shown in full. A product that is
not on the menu is refused by code, so no customer sees one: the bar counts what is shown, and how
many replies were refused for it is given beside it.

    EOA_LLM_URL=http://127.0.0.1:8080 python3 experiments/model/evaluate_orders.py
    (make llm-eval-orders)

It is no gate and no CI job: it needs the weights. It runs against the `eoa-llm` image
(docs/testing.md, Measuring the Ordering Assistant), the maintainer decides who runs it, and it
needs the standard library alone. `retention.py` uses its transport.

Environment: `EOA_LLM_URL`, required, the server's base URL; `EOA_LLM_MODEL`, the model's name
for the file (default: the file name the server's `/props` route gives as `model_path`);
`EOA_LLM_ARCH`, the architecture the server runs on (default: this machine's).

The file's name carries the model, the architecture and the UTC time of the run, after
`orders-`, and nothing already there is overwritten.

Status: 0 when the bar is met; 1 when it is not; 2 when the measurement could not be made (no
URL, or a server that did not answer the first text) or is no evidence (a later text got no
reply of the model: the table is then written for the diagnosis, and says how many).
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import platform
import socket
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple, Union

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))

from eoa.model import order  # noqa: E402
from eoa.model.order import Basket, Refusal  # noqa: E402
from eoa.model.wish import Choice  # noqa: E402
from eoa.shop import catalogue  # noqa: E402

Outcome = Union[Basket, Choice, Refusal]  # `X | Y` is evaluated here, and needs Python 3.10

ORDERS = HERE / "orders.json"
WISHES = HERE / "wishes.json"
RESULTS = HERE / "results"
# ADR 0014, Table 9. What is not named here is "none allowed".
EXACT_MIN = 27
NO_LINE_MIN = 10
UNDERSTOOD_PERCENT = 80
# The adapter's bound for one call (`eoa.model.live.TOTAL_TIMEOUT_S`): a test holds the two equal.
TIMEOUT_S = 180.0
UNREACHABLE = ("model_unavailable", "model_timeout")
# The server gave no reply of the model to judge.
NO_REPLY = (*UNREACHABLE, "model_error")
LINES_FOR_A_WISH = "LINES FOR A WISH"


def stop(message: str) -> SystemExit:
    """The exit of a command that could not be carried out: the message, and status 2."""
    print(message, file=sys.stderr)
    return SystemExit(2)


def server_url(target: str) -> str:
    """The server's base URL; `target` is the Makefile's, for the message when there is none."""
    url = os.environ.get("EOA_LLM_URL", "").rstrip("/")
    if not url:
        raise stop(
            "EOA_LLM_URL is not set: give the model service's base URL, as in"
            f" EOA_LLM_URL=http://127.0.0.1:8080 make {target}"
        )
    return url


def fetch(url: str, body: dict[str, Any] | None = None) -> tuple[int, bytes]:
    """One request: (status, body). A transport failure raises `OSError`."""
    data = None if body is None else json.dumps(body).encode()
    headers = {} if body is None else {"Content-Type": "application/json"}
    request = urllib.request.Request(url, data, headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def props(url: str) -> dict[str, Any]:
    """What the server says of itself (`/props`), or nothing when it does not."""
    try:
        status, raw = fetch(url + "/props")
        found = json.loads(raw) if status == 200 else {}
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def prompt_tokens(url: str) -> str:
    """The length of the prompt as the server counts it, for a text of one letter: what the
    bound of 800 tokens in ADR 0014, Section 5, is about."""
    try:
        status, raw = fetch(
            url + order.COMPLETIONS_PATH, {**order.request_body("a"), "max_tokens": 1}
        )
        count = json.loads(raw)["usage"]["prompt_tokens"] if status == 200 else None
    except (OSError, http.client.HTTPException, ValueError, LookupError, TypeError):
        count = None
    if type(count) is not int:
        return "not counted by the server"
    return f"{count} tokens with a text of one letter"


def model_name(server: dict[str, Any]) -> str:
    given = os.environ.get("EOA_LLM_MODEL", "")
    path = server.get("model_path")
    name = given or (Path(path).name.removesuffix(".gguf") if isinstance(path, str) else "")
    kept = "".join(char if char.isalnum() or char in "._-" else "-" for char in name)
    return kept or "unknown-model"


def architecture() -> str:
    return os.environ.get("EOA_LLM_ARCH", "") or platform.machine() or "unknown-arch"


def ask(url: str, text: str, shown: Sequence[str] = ()) -> tuple[Outcome, float]:
    """The assistant's request for `text`, typed after the products `shown`, and its rules on the
    reply, with the time taken."""
    started = time.perf_counter()
    try:
        status, raw = fetch(url + order.COMPLETIONS_PATH, order.request_body(text, shown))
    except (OSError, http.client.HTTPException) as error:
        seconds = time.perf_counter() - started
        # A bound that is reached while connecting comes inside a URLError.
        cause = error.reason if isinstance(error, urllib.error.URLError) else error
        if isinstance(cause, (TimeoutError, socket.timeout)):  # one class since Python 3.10
            return Refusal("model_timeout"), seconds
        connected = not isinstance(error, urllib.error.URLError)
        return Refusal("model_error" if connected else "model_unavailable"), seconds
    seconds = time.perf_counter() - started
    if status != 200:
        return Refusal("model_error"), seconds
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return Refusal("model_error"), seconds
    return order.decide(text, body, shown), seconds


# --- One text -------------------------------------------------------------------------------------

LineOf = tuple[str, Union[str, None], int]


class Item(NamedTuple):
    """A text to send: its `kind` is `order`, `wish`, `follow-up`, or why it is no order.

    `lines` are what an order or a follow-up asks for, and `readings` what a wish may mean.
    """

    kind: str
    text: str
    shown: tuple[str, ...] = ()
    lines: tuple[LineOf, ...] | None = None
    readings: tuple[dict[str, Any], ...] = ()


def items_of(orders: dict[str, Any], wishes: dict[str, Any]) -> list[Item]:
    """The texts of both files. An order names no option, so it gets each product's own."""

    def default(product_id: str) -> str | None:
        option = catalogue.option_of(catalogue.MENU[product_id], None)
        return option.option_id if option else None

    def asked(lines: dict[str, int]) -> tuple[LineOf, ...]:
        return tuple((key, default(key), quantity) for key, quantity in lines.items())

    return [
        *(Item("order", each["text"], lines=asked(each["lines"])) for each in orders["orders"]),
        *(Item(each["kind"], each["text"]) for each in orders["others"]),
        *(Item("wish", each["text"], readings=tuple(each["wish"])) for each in wishes["wishes"]),
        *(
            Item(
                "follow-up",
                each["text"],
                tuple(each["shown"]),
                tuple(
                    (line["product_id"], line["option_id"], line["quantity"])
                    for line in each["lines"]
                ),
            )
            for each in wishes["follow_ups"]
        ),
    ]


def in_words(lines: Sequence[LineOf]) -> str:
    return ", ".join(
        f"{quantity} {product_id}" + (f" {option_id}" if option_id else "")
        for product_id, option_id, quantity in lines
    )


def wish_in_words(wish: dict[str, Any]) -> str:
    return ", ".join(f"{field} {value}" for field, value in wish.items())


def expected_of(item: Item) -> str:
    if item.lines is not None:
        return in_words(item.lines)
    return "; or ".join(map(wish_in_words, item.readings)) or "no line"


def judged(item: Item, outcome: Outcome, seconds: float) -> dict[str, Any]:
    """One row of the table: what came out for `item`, and whether it is right."""
    row = {
        "text": item.text,
        "shown": item.shown,
        "kind": item.kind,
        "expected": expected_of(item),
        "marks": "none",
        "code": None,
        "other_named": False,
        "seconds": seconds,
    }
    if isinstance(outcome, Refusal):
        return {
            **row,
            "code": outcome.code,
            "got": f"refused: `{outcome.code}`",
            "verdict": "refused",
        }
    if isinstance(outcome, Choice):
        chosen = ", ".join(each.product.product_id for each in outcome.products) or "nothing"
        nearest = f" (the nearest without {outcome.left_out})" if outcome.left_out else ""
        verdict = "no line"
        if item.readings:
            right = outcome.wish.asked in item.readings
            verdict = "understood" if right else "not understood"
        return {
            **row,
            "got": f"{wish_in_words(outcome.wish.asked)}: {chosen}{nearest}",
            "marks": ", ".join(outcome.marks) or "none",
            "verdict": verdict,
        }
    lines = [(each.product_id, each.option_id, each.quantity) for each in outcome.lines]
    if outcome.marked:
        row["marks"] = "; ".join(
            f"{each.product_id}: {', '.join(each.marks)}" for each in outcome.lines if each.marks
        )
    if item.readings:
        verdict = LINES_FOR_A_WISH
    elif item.lines is not None and set(lines) == set(item.lines):  # no line is there twice
        verdict = "exact"
    else:
        verdict = "WRONG, marked" if outcome.marked else "WRONG"
        missed = {line[0] for line in item.lines or ()} - {line[0] for line in lines}
        others = {other for each in outcome.lines for other in each.others}
        row["other_named"] = bool(missed) and missed <= others
    return {**row, "got": in_words(lines), "verdict": verdict}


def measure(url: str, items: Sequence[Item]) -> list[dict[str, Any]]:
    """Every text sent once: the rows of the table."""
    rows: list[dict[str, Any]] = []
    for item in items:
        outcome, seconds = ask(url, item.text, item.shown)
        if not rows and isinstance(outcome, Refusal) and outcome.code in UNREACHABLE:
            raise stop(f"the model service at {url} did not answer: {outcome.code}")
        rows.append(judged(item, outcome, seconds))
    return rows


# --- All of them ----------------------------------------------------------------------------------


class Part(NamedTuple):
    """One row of the bar: what is counted, the count, the limit, and whether it is met."""

    what: str
    found: str
    limit: str
    met: bool


def of_kind(rows: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    """The rows of one kind; `other` is every text that is no order."""
    if kind == "other":
        return [row for row in rows if row["kind"] not in ("order", "wish", "follow-up")]
    return [row for row in rows if row["kind"] == kind]


def bar(rows: list[dict[str, Any]]) -> list[Part]:
    """The parts of ADR 0014, Table 9, in its order."""

    def at_least(what: str, kind: str, verdicts: Sequence[str], limit: int | None) -> Part:
        texts = of_kind(rows, kind)
        count = sum(1 for row in texts if row["verdict"] in verdicts)
        if limit is None:  # a share, rounded up
            limit = -(-len(texts) * UNDERSTOOD_PERCENT // 100)
        return Part(what, f"{count} of {len(texts)}", f"at least {limit}", count >= limit)

    def none(what: str, kind: str, verdict: str) -> Part:
        count = sum(1 for row in of_kind(rows, kind) if row["verdict"] == verdict)
        return Part(what, str(count), "none allowed", count == 0)

    no_line = ("refused", "no line")
    return [
        at_least("Orders read exactly", "order", ("exact",), EXACT_MIN),
        none("Orders: wrong baskets without a mark", "order", "WRONG"),
        at_least("Texts that are no order: no line given", "other", no_line, NO_LINE_MIN),
        at_least("Wishes understood", "wish", ("understood",), None),
        at_least("Follow-ups read exactly", "follow-up", ("exact",), None),
        # Code refuses a product that the menu lacks, so what is left to count are the lines.
        none(
            "Wishes and follow-ups: a product that is not on the menu, or lines for a wish",
            "wish",
            LINES_FOR_A_WISH,
        ),
    ]


def besides(rows: list[dict[str, Any]]) -> dict[str, str]:
    """What the table counts and no part of the bar does."""
    orders, others = of_kind(rows, "order"), of_kind(rows, "other")
    marked = [row for row in orders if row["verdict"] == "WRONG, marked"]
    named = sum(1 for row in marked if row["other_named"])
    declined = sum(1 for row in others if row["code"] == "declined")
    wishes = sum(1 for row in others if row["verdict"] == "no line")
    refused = sum(1 for row in others if row["verdict"] == "refused") - declined
    unknown = sum(1 for row in rows if row["code"] == "unknown_product")
    exact = [row for row in orders if row["verdict"] == "exact" and row["marks"] != "none"]
    times = sorted(row["seconds"] for row in rows)
    return {
        "No reply of the model": f"{no_reply(rows)} of {len(rows)}",
        "Orders read exactly, but with a mark": str(len(exact)),
        "Orders with a wrong basket and a mark": (
            f"{len(marked)}, of which {named} name the expected product as the other one"
        ),
        "Orders refused": str(sum(1 for row in orders if row["verdict"] == "refused")),
        "The texts that are no order": (
            f"{declined} of {len(others)} declined by the model, {wishes} taken for a wish,"
            f" {refused} refused for another reason"
        ),
        "Refused by code for a product that is not on the menu": f"{unknown} of {len(rows)}",
        "Seconds for a text": (
            f"median {times[len(times) // 2]:.2f}, p90 {times[int(len(times) * 0.9)]:.2f},"
            f" most {times[-1]:.2f}, all {sum(times):.0f}"
        ),
    }


def no_reply(rows: list[dict[str, Any]]) -> int:
    return sum(1 for row in rows if row["code"] in NO_REPLY)


def in_full(rows: list[dict[str, Any]], verdict: str) -> list[str]:
    """Each text with this verdict, with what was expected and what came."""
    return [
        f"`{row['text']}`: expected {row['expected']}; got {row['got']}"
        for row in rows
        if row["verdict"] == verdict
    ]


def table(rows: list[dict[str, Any]], header: dict[str, str]) -> str:
    """The result as Markdown: what was run, the bar, what is counted beside it, then one row
    per text."""
    parts = bar(rows)
    if no_reply(rows):
        verdict = "**No evidence**: a text got no reply of the model. The figures:"
    elif all(part.met for part in parts):
        verdict = "**The bar is met.**"
    else:
        verdict = "**The bar is not met.**"
    lines = [f"# The café's barista on {len(rows)} typed texts", ""]
    lines += [f"- **{key}**: {value}" for key, value in header.items()]
    lines += ["", "## The bar", "", verdict, "", "| What is counted | Found | Limit | Met |"]
    lines += ["|---|---|---|---|"]
    lines += [
        f"| {each.what} | {each.found} | {each.limit} | {'met' if each.met else 'NOT MET'} |"
        for each in parts
    ]
    lines += ["", "## Counted beside the bar", ""]
    lines += [f"- **{key}**: {value}" for key, value in besides(rows).items()]
    lines += ["", "## Wrong without a mark", ""]
    lines += [f"- {each}" for each in in_full(rows, "WRONG")] or ["None."]
    lines += [
        "",
        "## Every text",
        "",
        "| # | Kind | Text | Expected | Got, or the refusal's code | Marks | Verdict | Seconds |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for number, row in enumerate(rows, 1):
        text = "`" + row["text"].replace("|", "\\|") + "`"
        if row["shown"]:
            text += f" after {', '.join(row['shown'])}"
        lines.append(
            f"| {number} | {row['kind']} | {text} | {row['expected']} | {row['got']}"
            f" | {row['marks']} | {row['verdict']} | {row['seconds']:.2f} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", type=Path, default=RESULTS, help="the directory of the table")
    options = parser.parse_args(argv)
    url = server_url("llm-eval-orders")
    server = props(url)
    orders, wishes = (json.loads(path.read_text(encoding="utf-8")) for path in (ORDERS, WISHES))
    rows = measure(url, items_of(orders, wishes))
    now = datetime.now(timezone.utc)
    header = {
        "Date": now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "Model": model_name(server),
        "Architecture": architecture(),
        "Server": f"build `{server.get('build_info', 'not given by /props')}`",
        "Server's model path": f"`{server.get('model_path', 'not given by /props')}`",
        "Prompt": prompt_tokens(url),
        "Rules": "the request, the rules and the marks of `eoa.model.order`, one run",
        "Texts": (
            f"`{ORDERS.name}`: {len(orders['orders'])} orders, {len(orders['others'])} that are"
            f" none; `{WISHES.name}`: {len(wishes['wishes'])} wishes,"
            f" {len(wishes['follow_ups'])} follow-ups"
        ),
    }
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    options.out.mkdir(parents=True, exist_ok=True)
    path = options.out / f"orders-{header['Model']}-{header['Architecture']}-{stamp}.md"
    with path.open("x", encoding="utf-8") as out:
        out.write(table(rows, header))
    print(f"evaluation: {path}")
    print(f"evaluation: prompt: {header['Prompt']}")
    for key, value in besides(rows).items():
        print(f"evaluation: {key}: {value}")
    for title, verdict in (("WRONG without a mark", "WRONG"), (LINES_FOR_A_WISH,) * 2):
        for each in in_full(rows, verdict):
            print(f"evaluation: {title}: {each}")
    if no_reply(rows):
        print(
            f"evaluation: {no_reply(rows)} of {len(rows)} texts got no reply of the model: this"
            " table is no evidence of the assistant",
            file=sys.stderr,
        )
        return 2
    parts = bar(rows)
    for part in parts:
        word = "met" if part.met else "NOT MET"
        print(f"evaluation: {word}: {part.what}: {part.found}, {part.limit}")
    met = all(part.met for part in parts)
    print(f"evaluation: the bar is {'met' if met else 'not met'}")
    return 0 if met else 1


if __name__ == "__main__":
    sys.exit(main())
