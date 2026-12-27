"""Time the first payment request after a start of the application (#190, AC5; ADR 0012, Section 11).

Run it right after `make app-up`, before anything else asks the application: it creates an
account under a made-up name, sends the page's example request, then a second and different one,
and prints for each the seconds until the reply and whether the proposal is what was asked. It
confirms nothing, so nothing is charged, and it deletes the account at the end.

    python3 experiments/model/first_request.py   (docs/testing.md, The First Request After a Start)

The second request shows whether the model service reuses what it read of the first: both share
all of the prompt but the user's text. It speaks HTTP to the page's address alone, so it needs
no Docker. Standard library only. The maintainer decides who starts the stack it is run against
(ADR 0011). The account's password is made for the run and never printed.

Status: 0 when both requests were read rightly; 1 when one was refused or misread, which its line
says; 2 when the application did not answer, or answered in a form that is not its own.

An account whose login fails is left, since only a session can delete it: it goes with the stack
at `make app-down`.
"""

from __future__ import annotations

import argparse
import sys
import time

from record_run import ASKED, REQUEST, App, stop

# Each request with what it asks for: the amount in cents and the recipient.
REQUESTS = (
    (REQUEST, ASKED),
    (
        "Bill the customer 8.75 dollars and email the receipt to second.customer@example.org",
        (875, "second.customer@example.org"),
    ),
)


def timed(app: App, text: str, asked: tuple[int, str]) -> tuple[bool, str]:
    """Send one request: whether the proposal is what was asked, and the line that says so."""
    started = time.monotonic()
    reply = app.call("POST", "/api/proposals", {"text": text})
    seconds = time.monotonic() - started
    if "refusal" in reply:
        right, got = False, f"refused, {reply['refusal']}"
    else:
        right = (reply["amount_cents"], reply["recipient"]) == asked
        got = f"{reply['amount_cents']} cents to {reply['recipient']}"
    return right, f"{seconds:.1f} s, {'right' if right else 'NOT RIGHT'}: {got}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="the application's address")
    options = parser.parse_args(argv)
    app = App(options.url, "first-request")
    password = app.sign_in()
    outcomes = []
    try:
        for which, (text, asked) in zip(("first", "second"), REQUESTS):
            right, line = timed(app, text, asked)
            outcomes.append(right)
            print(f"{which} request: {line}", flush=True)
    except KeyError as missing:
        raise stop(f"{app.url} sent a reply without {missing}", app.who) from None
    finally:
        app.call("DELETE", "/api/account", {"password": password})
    return 0 if all(outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
