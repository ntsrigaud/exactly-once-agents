"""Time the first two orders the assistant reads after a start (#190; #210, AC1; ADR 0013).

Run it right after `make down` and `make up`, before anything else asks the application: a model
service that was already running is not started again, and has read texts before. It creates an
account under a made-up name, has the assistant read two different orders, and prints for each
the seconds until the reply and whether the basket is what was typed. It makes no order, so
nothing is charged, and it deletes the account at the end.

    python3 experiments/model/first_request.py   (docs/testing.md, The First Request After a Start)

The second order shows whether the model service reuses what it read of the first: both share
all of the prompt but the user's text. It speaks HTTP to the page's address alone, so it needs
no Docker. Standard library only. The maintainer decides who starts the stack it is run against
(ADR 0011). The account's password is made for the run and never printed.

Status: 0 when both orders were read rightly; 1 when one was refused or misread, which its line
says; 2 when the application did not answer, or answered in a form that is not its own.

An account whose login fails is left, since only a session can delete it: it goes with the stack
at `make down`.
"""

from __future__ import annotations

import argparse
import sys
import time

from record_run import App, counted, in_words, stop

# Each text with the basket it asks for. Both are orders of `orders.json` that the model was
# measured to read exactly.
ORDERS = (
    ("two bags of dark roast please", {"dark": 2}),
    ("two french presses and two hand grinders", {"press": 2, "grinder": 2}),
)


def timed(app: App, text: str, asked: dict[str, int]) -> tuple[bool, str]:
    """Send one text: whether the basket is what was asked, and the line that says so."""
    started = time.monotonic()
    reply = app.call("POST", "/api/assistant", {"text": text})
    seconds = time.monotonic() - started
    if "refusal" in reply:
        right, got = False, f"refused, {reply['refusal']}"
    elif "wish" in reply:
        right, got = False, "taken for a wish"
    else:
        right, got = counted(reply["lines"]) == asked, in_words(reply["lines"])
    return right, f"{seconds:.1f} s, {'right' if right else 'NOT RIGHT'}: {got}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="the application's address")
    options = parser.parse_args(argv)
    app = App(options.url, "first-request")
    password = app.sign_in()
    outcomes = []
    try:
        for which, (text, asked) in zip(("first", "second"), ORDERS):
            right, line = timed(app, text, asked)
            outcomes.append(right)
            print(f"{which} order: {line}", flush=True)
    except KeyError as missing:
        raise stop(f"{app.url} sent a reply without {missing}", app.who) from None
    finally:
        app.delete_account(password)
    return 0 if all(outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
