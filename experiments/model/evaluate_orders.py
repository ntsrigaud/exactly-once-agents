"""The measurement of the ordering assistant on 40 typed texts (ticket 5c.1, #203, AC6).

It sends each text of `orders.json` (30 clear orders and 10 texts that are no order) once to a
running model service, applies the application's own request, rules and marks (`eoa.model.order`),
and writes a table: for each text what was expected, what came out, the marks and the seconds,
then the totals and whether the bar is met. The bar: at least 24 of the 30 orders exactly right,
at most 1 wrong basket without a mark (a filled basket for one of the 10 counts as one), and at
least 9 of the 10 refused, for whatever reason: how many of them the model declined, and how many
only a rule refused, is given beside it. The number that matters most is the wrong baskets without
a mark, since nothing asks the customer to check them: each is shown in full.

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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))

from eoa.model import order  # noqa: E402
from eoa.model.order import Basket, Refusal  # noqa: E402

FIXTURE = HERE / "orders.json"
RESULTS = HERE / "results"
EXACT_MIN = 24
UNMARKED_MAX = 1
REFUSED_MIN = 9
# The adapter's bound for one call (`eoa.model.live.TOTAL_TIMEOUT_S`): a test holds the two equal.
TIMEOUT_S = 180.0
UNREACHABLE = ("model_unavailable", "model_timeout")
# The server gave no reply of the model to judge.
NO_REPLY = (*UNREACHABLE, "model_error")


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


def model_name(server: dict[str, Any]) -> str:
    given = os.environ.get("EOA_LLM_MODEL", "")
    path = server.get("model_path")
    name = given or (Path(path).name.removesuffix(".gguf") if isinstance(path, str) else "")
    kept = "".join(char if char.isalnum() or char in "._-" else "-" for char in name)
    return kept or "unknown-model"


def architecture() -> str:
    return os.environ.get("EOA_LLM_ARCH", "") or platform.machine() or "unknown-arch"


def ask(url: str, text: str) -> tuple[Basket | Refusal, float]:
    """The assistant's request for `text` and its rules on the reply, with the time taken."""
    started = time.perf_counter()
    try:
        status, raw = fetch(url + order.COMPLETIONS_PATH, order.request_body(text))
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
    return order.decide(text, body), seconds


def shown(lines: dict[str, int] | None) -> str:
    """Lines as the table gives them, or the refusal that is expected of a text that is no order."""
    if lines is None:
        return "a refusal"
    return ", ".join(f"{quantity} {product_id}" for product_id, quantity in lines.items())


def judged(item: dict[str, Any], outcome: Basket | Refusal, seconds: float) -> dict[str, Any]:
    """One row of the table: `item` is an order, with its lines, or a text that is none."""
    expected = item.get("lines")
    row = {"text": item["text"], "kind": item.get("kind", "order"), "seconds": seconds}
    row.update(is_order=expected is not None, expected=shown(expected), marks="none")
    row["no_reply"] = isinstance(outcome, Refusal) and outcome.code in NO_REPLY
    row["declined"] = isinstance(outcome, Refusal) and outcome.code == "declined"
    if isinstance(outcome, Refusal):
        return {**row, "got": f"refused: `{outcome.code}`", "verdict": "refused"}
    lines = {each.product_id: each.quantity for each in outcome.lines}
    if outcome.marked:
        row["marks"] = "; ".join(
            f"{each.product_id}: {', '.join(each.marks)}" for each in outcome.lines if each.marks
        )
    if lines == expected:
        verdict = "exact"
    else:
        verdict = "WRONG, marked" if outcome.marked else "WRONG"
    return {**row, "got": shown(lines), "verdict": verdict}


def measure(url: str, fixture: dict[str, Any]) -> list[dict[str, Any]]:
    """Every text sent once: the rows of the table."""
    rows: list[dict[str, Any]] = []
    for item in (*fixture["orders"], *fixture["others"]):
        outcome, seconds = ask(url, item["text"])
        if not rows and isinstance(outcome, Refusal) and outcome.code in UNREACHABLE:
            raise stop(f"the model service at {url} did not answer: {outcome.code}")
        rows.append(judged(item, outcome, seconds))
    return rows


def totals_of(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def count(is_order: bool, verdict: str) -> int:
        return sum(1 for row in rows if (row["is_order"], row["verdict"]) == (is_order, verdict))

    times = sorted(row["seconds"] for row in rows)
    totals = {
        "texts": len(rows),
        "orders": sum(1 for row in rows if row["is_order"]),
        "others": sum(1 for row in rows if not row["is_order"]),
        "exact": count(True, "exact"),
        "exact_marked": sum(
            1 for row in rows if row["verdict"] == "exact" and row["marks"] != "none"
        ),
        "wrong": count(True, "WRONG"),
        "wrong_marked": count(True, "WRONG, marked"),
        "refused": count(True, "refused"),
        "others_refused": count(False, "refused"),
        "others_declined": sum(1 for row in rows if row["declined"] and not row["is_order"]),
        "others_filled": count(False, "WRONG"),
        "others_filled_marked": count(False, "WRONG, marked"),
        "no_reply": sum(1 for row in rows if row["no_reply"]),
        "median_s": times[len(times) // 2],
        "p90_s": times[int(len(times) * 0.9)],
        "max_s": times[-1],
    }
    # A broken answer, or a product the shop lacks: a refusal too, but none the model decided on.
    totals["others_undeclined"] = totals["others_refused"] - totals["others_declined"]
    totals["unmarked"] = totals["wrong"] + totals["others_filled"]
    totals["met"] = (
        totals["exact"] >= EXACT_MIN
        and totals["unmarked"] <= UNMARKED_MAX
        and totals["others_refused"] >= REFUSED_MIN
    )
    return totals


def bar(totals: dict[str, Any]) -> str:
    """The three figures of the bar, each with its limit."""
    return (
        f"exactly right: {{exact}} of {{orders}}, at least {EXACT_MIN};"
        f" wrong without a mark: {{unmarked}}, at most {UNMARKED_MAX};"
        f" refused of the texts that are no order: {{others_refused}} of {{others}},"
        f" at least {REFUSED_MIN}"
    ).format(**totals)


def unmarked(rows: list[dict[str, Any]]) -> list[str]:
    """Each wrong basket without a mark, in full."""
    return [
        f"`{row['text']}`: expected {row['expected']}; got {row['got']}"
        for row in rows
        if row["verdict"] == "WRONG"
    ]


def table(rows: list[dict[str, Any]], totals: dict[str, Any], header: dict[str, str]) -> str:
    """The result as Markdown: what was run, the bar, the totals, then one row per text."""
    if totals["no_reply"]:
        verdict = "**No evidence**: a text got no reply of the model. The figures:"
    else:
        verdict = "**The bar is met.**" if totals["met"] else "**The bar is not met**:"
    lines = [f"# The ordering assistant on {totals['texts']} typed texts", ""]
    lines += [f"- **{key}**: {value}" for key, value in header.items()]
    lines += [
        "",
        f"{verdict} {bar(totals)}.",
        "",
        "| Orders: exact | Orders: wrong without a mark | Orders: wrong with a mark"
        " | Orders: refused | Others: refused | Others: filled without a mark"
        " | Others: filled with a mark | Median s | p90 s | Max s |",
        "|---|---|---|---|---|---|---|---|---|---|",
        "| {exact}/{orders} | {wrong} | {wrong_marked} | {refused} | {others_refused}/{others}"
        " | {others_filled} | {others_filled_marked} | {median_s:.2f} | {p90_s:.2f}"
        " | {max_s:.2f} |".format(**totals),
        "",
        "## Wrong without a mark",
        "",
        *([f"- {each}" for each in unmarked(rows)] or ["None."]),
        "",
        "## Every text",
        "",
        "| # | Kind | Text | Expected | Got, or the refusal's code | Marks | Verdict | Seconds |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for number, row in enumerate(rows, 1):
        text = row["text"].replace("|", "\\|")
        lines.append(
            f"| {number} | {row['kind']} | `{text}` | {row['expected']} | {row['got']}"
            f" | {row['marks']} | {row['verdict']} | {row['seconds']:.2f} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", type=Path, default=RESULTS, help="the directory of the table")
    options = parser.parse_args(argv)
    url = server_url("llm-eval-orders")
    server = props(url)
    rows = measure(url, json.loads(FIXTURE.read_text(encoding="utf-8")))
    totals = totals_of(rows)
    now = datetime.now(timezone.utc)
    header = {
        "Date": now.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "Model": model_name(server),
        "Architecture": architecture(),
        "Server": f"build `{server.get('build_info', 'not given by /props')}`",
        "Server's model path": f"`{server.get('model_path', 'not given by /props')}`",
        "Rules": "the request, the rules and the marks of `eoa.model.order`, one run",
        "Texts": f"`{FIXTURE.name}`: {totals['orders']} orders, {totals['others']} that are none",
        "No reply of the model": f"{totals['no_reply']} of {totals['texts']}",
        "Exact, but with a mark": str(totals["exact_marked"]),
        "The texts that are no order": (
            "{others_declined} of {others} declined by the model, {others_undeclined} refused for"
            " another reason".format(**totals)
        ),
    }
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    options.out.mkdir(parents=True, exist_ok=True)
    path = options.out / f"orders-{header['Model']}-{header['Architecture']}-{stamp}.md"
    with path.open("x", encoding="utf-8") as out:
        out.write(table(rows, totals, header))
    print(f"evaluation: {path}")
    print(
        "evaluation: orders {exact}/{orders} exact, {wrong} wrong without a mark, {wrong_marked}"
        " wrong with a mark, {refused} refused; others {others_refused}/{others} refused"
        " ({others_declined} declined by the model, {others_undeclined} for another reason),"
        " {others_filled} filled without a mark, {others_filled_marked} filled with a mark;"
        " median {median_s:.2f} s, max {max_s:.2f} s".format(**totals)
    )
    for each in unmarked(rows):
        print(f"evaluation: WRONG without a mark: {each}")
    if totals["no_reply"]:
        print(
            "evaluation: {no_reply} of {texts} texts got no reply of the model: this table is no"
            " evidence of the assistant".format(**totals),
            file=sys.stderr,
        )
        return 2
    print(f"evaluation: the bar is {'met' if totals['met'] else 'not met'}: {bar(totals)}")
    return 0 if totals["met"] else 1


if __name__ == "__main__":
    sys.exit(main())
