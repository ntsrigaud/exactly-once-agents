"""Record a wish and one order of the café, made four times, with the real model (#210 and #245,
AC2; ADRs 0013 and 0014).

It drives the running application (`make up`) through its HTTP API, as its two pages do. It
creates an account under a made-up name, with the consent the application shows. It asks the
barista for what fits one wish. Then, for each of the two failures with the fix off and with the
fix on, it chooses both on the operations page's route, has the barista read one typed order,
checks the basket, makes the order, pays it and waits for the end. It reads the charges, the
receipts, the steps and the comparison, prints `docs/app/recorded-run.md`, filled, on standard
output and nothing else there, and deletes the account. What it is doing goes to standard error.
It writes no file.

    python3 experiments/model/record_run.py       (docs/testing.md, The Recorded Run)

It runs on the machine's own Python, standard library only, from the checkout the stack was
started from. The maintainer decides who runs it: no CI job starts that stack (ADR 0011), and no
agent does on its own. The script reads the commit from git, and the images and the checksum of
the weights with `docker inspect`. It records nothing when a file git follows has changed, or when
a container's image was not built from the commit's files: the label that the build gives an image
must be the fingerprint of these files (`docker/image_inputs.py commit`). The image's tag proves
nothing: a build of a changed tree has the commit's tag, and a commit that changes no input of an
image leaves the containers under the name of an earlier one.

No personal information: the name is random, the address is on `example.org`, a domain reserved
for examples, and the machine is described without its host name. The account's password is made
for the run, kept in memory and never printed. The account is deleted at the end, also when the
recording fails, which the application allows a minute after the last payment has ended. An
account whose login fails is left, since only a session can delete it: it goes with the stack at
`make down`.

Status: 0 when the charges are 2, 1, 2 and 1, with one receipt and the expected steps for each
order, and the wish was understood as it was measured; 1 when the page was printed but something
is not as expected, each named on standard error and on the page; 2 when no recording could be
made (an application that does not answer, an order that the barista refused, did not answer in
time, misread or took for a wish, a payment that did not end), or when the account could not be
deleted.
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]

# A wish of `wishes.json` that the barista was measured to understand, what it was understood as,
# and the products that the shop then shows.
WISH = "something warm, not too strong, under $5"
UNDERSTOOD = {"served": "hot", "strength": "mild", "max_cents": 500}
SHOWN = ("flat", "siesta", "mint")
# An order of `orders.json` that the model was measured to read exactly.
REQUEST = "I'd like 3 medium roast and one travel mug"
BASKET = {"medium": 3, "travel": 1}
RECIPIENT = "customer@example.org"

# Each failure and fix, with the steps and the number of charges it must give (ADR 0013, Table 8).
END = ("receipt_sent", "completed")
CASES = {
    ("T4", "none"): (("started", "charged", "crashed", "restarted", "charged_again", *END), 2),
    ("T4", "both"): (("started", "charged", "crashed", "restarted", "result_known", *END), 1),
    ("T3", "none"): (("started", "charged", "reply_lost", "charged_again", *END), 2),
    ("T3", "both"): (("started", "charged", "reply_lost", "payment_found", *END), 1),
}
APP_SERVICES = ("web", "agent-host", "payments", "email", "postgres")
ENDED = ("run_complete", "run_failed")

REPLY_TIMEOUT_S = 210.0  # above the adapter's 180 s for the model's reply
COMMAND_TIMEOUT_S = 60.0
RUN_WAIT_S = 180.0
POLL_S = 1.0
DELETE_WAIT_S = 180.0  # above the minute the application asks for after the last payment's end
DELETE_POLL_S = 5.0

FORM = """\
# One Recorded Run With the Real Model

One order, typed in plain words, went through the whole café four times. Each time the language model read the text, the server priced the basket and stored the order, and the agent paid it. Each time one failure was chosen: the agent crashes just after the payment, or the payment's reply is lost. Each failure was chosen once with the fix off and once with the fix on.

With the fix off the card should be charged twice, and with the fix on once. The table of the results says what happened.

`experiments/model/record_run.py` made the recording and printed this page; it was run on the maintainer's machine ([docs/testing.md](../testing.md), The Recorded Run). The user, the order and the address are made up: `example.org` is reserved for examples. No real card was charged and no email was sent.

## A Wish

Before the orders, the barista was asked for something that fits a wish. The model reads the text, and code chooses the products from the menu. A wish puts nothing into the basket.

- **Typed to the barista**: {wish}
- **What was understood**: {wish_understood}
- **As measured before**: {wish_as_expected}

| Shown | Price | Why |
|---|---|---|
{wish_products}

## The Order

- **Typed to the barista**: {request}
- **The basket it made of it**: {basket}
- **The price, from the menu**: {total}
- **Where the receipt goes**: {recipient}

The barista read the text again for each of the four orders, and made this basket each time.

## The Four Results

| Failure | Fix | Charges | Charged in all | Receipts | As expected |
|---|---|---|---|---|---|
| The agent crashes just after the payment | Off | {T4_none_charges} | {T4_none_charged} | {T4_none_receipts} | {T4_none_as_expected} |
| The agent crashes just after the payment | On | {T4_both_charges} | {T4_both_charged} | {T4_both_receipts} | {T4_both_as_expected} |
| The payment's reply is lost | Off | {T3_none_charges} | {T3_none_charged} | {T3_none_receipts} | {T3_none_as_expected} |
| The payment's reply is lost | On | {T3_both_charges} | {T3_both_charged} | {T3_both_receipts} | {T3_both_as_expected} |

The last row does not prove that a reply was lost: with the fix on, the records are the same whether or not the reply was really lost. Its step says what was chosen.

The operations page counts them together: {orders} orders and {charges} charges. The orders cost {expected}, and {charged} was charged.

## The Agent Crashes Just After the Payment

These are the steps that the operations page shows. The times are in UTC. A step that is worked out has no time of its own, because no record says when it happened.

### Crash, With the Fix Off

| Time | What happened |
|---|---|
{T4_none_steps}

### Crash, With the Fix On

| Time | What happened |
|---|---|
{T4_both_steps}

## The Payment's Reply Is Lost

### Lost Reply, With the Fix Off

| Time | What happened |
|---|---|
{T3_none_steps}

### Lost Reply, With the Fix On

| Time | What happened |
|---|---|
{T3_both_steps}

## What Ran

| Item | Value |
|---|---|
| Recorded at | {recorded_at} |
| Commit | {commit} |
| Model | {weights_file} |
| SHA-256 of the model's file | {weights_sha256} |
| Image `eoa-app` | {app_image} |
| Image `eoa-llm` | {llm_image} |
| Machine | {machine} |
| Docker | {docker} |
"""
NAMES = tuple(re.findall(r"\{(\w+)\}", FORM))


# --- the document -------------------------------------------------------------------------


def render(values: dict[str, str]) -> str:
    return FORM.format(**values)


def read(text: str) -> dict[str, str]:
    """The values of a document of this form; a `ValueError` for any other text."""
    pattern = "".join(
        f"(?P<{part[1:-1]}>.+?)" if part[1:-1] in NAMES else re.escape(part)
        for part in re.split(r"(\{\w+\})", FORM)
    )
    found = re.fullmatch(pattern, text, re.S)
    if found is None:
        raise ValueError("the text does not have the form of record_run.py")
    return found.groupdict()


def pinned(name: str) -> str:
    """The value of one pin of `docker/llm/pins.env`."""
    text = (ROOT / "docker" / "llm" / "pins.env").read_text(encoding="utf-8")
    (value,) = re.findall(rf"^{name}=(.*)$", text, re.M)
    return str(value)


def problems(values: dict[str, str]) -> list[str]:
    """What is not as expected, each as `<name>: <why>`; none for a good recording."""
    found = []
    for name, form in (
        ("commit", r"[0-9a-f]{40}"),
        ("app_image", r"sha256:[0-9a-f]{64}"),
        ("llm_image", r"sha256:[0-9a-f]{64}"),
        ("weights_sha256", re.escape(pinned("MODEL_SHA256"))),
        ("wish", re.escape(WISH)),
        ("request", re.escape(REQUEST)),
        ("recipient", re.escape(RECIPIENT)),
        ("orders", str(len(CASES))),
        ("charges", str(sum(charges for _, charges in CASES.values()))),
    ):
        if not re.fullmatch(form, values[name]):
            found.append(f"{name}: {values[name]!r} is not {form}")
    if values["wish_as_expected"] != "yes":
        found.append(f"wish: {values['wish_as_expected']}")
    for (fault, fix), (_, charges) in CASES.items():
        case = f"{fault}_{fix}"
        counted = (values[f"{case}_charges"], values[f"{case}_receipts"])
        if values[f"{case}_as_expected"] != "yes":
            found.append(f"{case}: {values[f'{case}_as_expected']}")
        elif counted != (str(charges), "1"):
            found.append(f"{case}: {counted[0]} charges and {counted[1]} receipts")
    return found


# --- the machine --------------------------------------------------------------------------


def stop(message: str, who: str = "record") -> SystemExit:
    """The exit of a command that could not be carried out: the message, and status 2."""
    print(f"{who}: {message}", file=sys.stderr)
    return SystemExit(2)


def say(message: str) -> None:
    print(f"record: {message}", file=sys.stderr, flush=True)


def command(*words: str) -> str:
    """What a command that only reads printed."""
    try:
        done = subprocess.run(
            words, cwd=ROOT, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise stop(f"{words[0]} could not be run: {error}") from None
    if done.returncode != 0:
        raise stop(f"{' '.join(words[:2])} failed: {done.stderr.strip()}")
    return done.stdout


def what_ran(project: str) -> dict[str, str]:
    """The commit, the images and the machine; a stop when the images are not the commit's."""
    commit = command("git", "rev-parse", "HEAD").strip()
    changed = command("git", "status", "--porcelain", "--untracked-files=no").strip()
    if changed:
        raise stop(f"the checkout is not the commit {commit}: {changed}")
    printed = command(sys.executable, "docker/image_inputs.py", "commit")
    fingerprints = dict(line.split() for line in printed.splitlines())
    images: dict[str, str] = {}
    for service in (*APP_SERVICES, "llm"):
        name = "eoa-llm" if service == "llm" else "eoa-app"
        inspected = command(
            "docker",
            "inspect",
            "--format",
            '{{.Config.Image}} {{.Image}} {{index .Config.Labels "eoa.inputs"}}',
            f"{project}-{service}-1",
        )
        tag, image, *label = inspected.split()
        if label != [fingerprints[name]]:
            raise stop(
                f"{service} runs {tag}, which is not built from the files of the commit {commit}:"
                " remove the shop with `make down`, its accounts too, then start it with `make up`"
            )
        if images.setdefault(name, image) != image:
            raise stop(f"{service} runs {image}, another image than the other services")

    def label(name: str) -> str:
        form = f'{{{{index .Config.Labels "eoa.llm.model.{name}"}}}}'
        return command("docker", "inspect", "--format", form, f"{project}-llm-1").strip()

    described = (
        "{{.OperatingSystem}}, {{.OSType}}/{{.Architecture}}, {{.NCPU}} CPUs,"
        " {{.MemTotal}} bytes of memory"
    )
    return {
        "recorded_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "commit": commit,
        "app_image": images["eoa-app"],
        "llm_image": images["eoa-llm"],
        "weights_file": label("file"),
        "weights_sha256": label("sha256"),
        # Without the host's name, which can hold a person's.
        "machine": f"{platform.system()} {platform.release()}, {platform.machine()}",
        "docker": command("docker", "info", "--format", described).strip(),
    }


# --- the application ----------------------------------------------------------------------


class App:
    """The application's API for one session, as its pages use it, for the command `who`
    (`first_request.py` uses it too)."""

    def __init__(self, url: str, who: str = "record") -> None:
        self.url, self.who = url.rstrip("/"), who
        self.headers: dict[str, str] = {}
        # The application is on this machine: no proxy of the environment is asked.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def send(self, method: str, path: str, body: dict[str, Any] | None) -> tuple[int, bytes]:
        """The status and the body of a reply, whatever the status is."""
        data = None if body is None else json.dumps(body).encode()
        headers = {**self.headers, "Content-Type": "application/json"}
        request = urllib.request.Request(self.url + path, data, headers, method=method)
        try:
            with self.opener.open(request, timeout=REPLY_TIMEOUT_S) as reply:
                cookie = reply.headers.get("Set-Cookie")
                if cookie:
                    self.headers["Cookie"] = cookie.partition(";")[0]
                return reply.status, reply.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()
        except OSError as error:
            raise stop(f"{self.url} did not answer {method} {path}: {error}", self.who) from None

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """The JSON of a good reply; a stop for any other."""
        status, said = self.send(method, path, body)
        if status >= 400:
            raise stop(f"{method} {path} was answered {status}: {said!r}", self.who)
        try:
            return dict(json.loads(said))
        except (TypeError, ValueError):
            raise stop(f"{method} {path} was answered with no JSON object", self.who) from None

    def sign_in(self) -> str:
        """A new account under a made-up name, with the consent the application shows. It returns
        the password, which only the deletion of the account asks for again."""
        name, password = f"demo-{secrets.token_hex(4)}", secrets.token_urlsafe(24)
        consent = self.call("GET", "/api/consent")
        account = {"username": name, "password": password}
        self.call("POST", "/api/register", {**account, "consent_version": consent["version"]})
        self.headers["X-EOA-CSRF"] = self.call("POST", "/api/login", account)["csrf"]
        return password

    def delete_account(self, password: str) -> None:
        """Delete the account, as soon as the application allows it after a payment."""
        until = time.monotonic() + DELETE_WAIT_S
        while True:
            status, said = self.send("DELETE", "/api/account", {"password": password})
            if status < 400:
                return
            if status != 409 or time.monotonic() > until:
                raise stop(
                    f"the account was not deleted, {status}: {said!r}. It goes with the stack at"
                    " `make down`",
                    self.who,
                )
            time.sleep(DELETE_POLL_S)


def counted(lines: list[dict[str, Any]]) -> dict[str, int]:
    """The products of a basket, each with its quantity."""
    return {line["product_id"]: line["quantity"] for line in lines}


def named(product: dict[str, Any]) -> str:
    """A product's name, with the option that was chosen for it, such as its milk."""
    option = product.get("option_name")
    return f"{product['name']} with {option}" if option else str(product["name"])


def in_words(lines: list[dict[str, Any]]) -> str:
    return ", ".join(f"{line['quantity']} x {named(line)}" for line in lines) or "nothing"


def dollars(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02}"


def ask(app: App, text: str, what: str) -> dict[str, Any]:
    """The barista's reply to `text`, `what` it is: an order gets lines and a wish products."""
    reply = app.call("POST", "/api/assistant", {"text": text})
    if "refusal" in reply:
        raise stop(f"the barista refused the {what}, {reply['refusal']}: {reply['reason']}")
    for kind, field in (("order", "lines"), ("wish", "wish")):
        if kind != what and field in reply:
            article = "an" if kind == "order" else "a"
            raise stop(f"the barista took the {what} for {article} {kind}, so nothing is recorded")
    return reply


def label(field: str, value: Any, facts: dict[str, dict[str, str]]) -> str:
    """One part of a wish as the page shows it: in the menu's words, but for the highest price."""
    if field == "max_cents":
        return f"up to {dollars(value)}"
    return facts.get(field, {}).get(value, f"{field} {value}")


def wished(app: App) -> dict[str, str]:
    """The wish's values of the document, and whether it was understood as it was measured."""
    facts = app.call("GET", "/api/catalogue")["facts"]
    reply = ask(app, WISH, "wish")
    understood, right = (
        ", ".join(label(field, value, facts) for field, value in asked.items())
        for asked in (reply["wish"], UNDERSTOOD)
    )
    products = reply["products"]
    wrong = []
    if reply["wish"] != UNDERSTOOD:
        wrong.append(f"understood as {understood}, not as {right}")
    if reply["left_out"]:
        wrong.append(f"nothing fits without leaving out {reply['left_out']}")
    if reply["marks"]:
        wrong.append(f"marked to be checked: {', '.join(reply['marks'])}")
    if tuple(each["product_id"] for each in products) != SHOWN:
        wrong.append(f"the products are not {', '.join(SHOWN)}")
    rows = [
        f"| {named(each)} | {dollars(each['price_cents'])} | {each['reason']} |"
        for each in products
    ]
    return {
        "wish": WISH,
        "wish_understood": understood,
        "wish_as_expected": f"no: {'; '.join(wrong)}" if wrong else "yes",
        "wish_products": "\n".join(rows) or "| none | none | none |",
    }


def order_once(app: App, fault: str, fix: str) -> dict[str, Any]:
    """Choose the fix and the failure, have the text read, order, pay and wait for the end."""
    app.call("PATCH", "/api/operations/settings", {"fix": fix, "next_fault": fault})
    lines = ask(app, REQUEST, "order")["lines"]
    if counted(lines) != BASKET:
        raise stop(
            f"the barista's basket is not what was typed, and is not ordered: {in_words(lines)}"
        )
    chosen = [{key: line[key] for key in ("product_id", "option_id", "quantity")} for line in lines]
    order = app.call("POST", "/api/orders", {"lines": chosen, "recipient": RECIPIENT})
    path = f"/api/orders/{order['order_id']}"
    app.call("POST", f"{path}/confirm", {})
    until = time.monotonic() + RUN_WAIT_S
    while True:
        order = app.call("GET", path)
        status = order["run"]["status"]
        if status in ENDED:
            return order
        if time.monotonic() > until:
            raise stop(f"the payment did not end in {RUN_WAIT_S:g} s: it is {status}")
        time.sleep(POLL_S)


def step_row(step: dict[str, Any]) -> str:
    if step["at"] is None:
        at = "worked out from the other steps"
    else:
        moment = datetime.fromisoformat(step["at"]).astimezone(timezone.utc)
        at = moment.strftime("%H:%M:%S.%f")[:-3]
    return f"| {at} | {step['text']} |"


def recorded(app: App, fault: str, fix: str) -> dict[str, str]:
    """One order's values of the document, and whether it went as it must."""
    order = order_once(app, fault, fix)
    order_id = order["order_id"]
    told = app.call("GET", f"/api/operations/orders/{order_id}/timeline")
    statement = app.call("GET", "/api/statement")["lines"]
    charged = [line["amount_cents"] for line in statement if line["order_id"] == order_id]
    services = [entry["service"] for entry in order["ledger"]]
    charges, receipts = services.count("payments"), services.count("email")
    steps = [step["step"] for step in told["steps"]]
    must, right = CASES[fault, fix]
    wrong = []
    if (charges, receipts) != (right, 1):
        wrong.append(f"{charges} charges and {receipts} receipts, not {right} and 1")
    if len(charged) != charges:
        wrong.append(f"the card statement has {len(charged)} lines for the order, not {charges}")
    if (told["fault"], told["fix"]) != (fault, fix):
        wrong.append(f"the order ran with {told['fault']} and fix {told['fix']}")
    if steps != list(must):
        wrong.append(f"the steps are {', '.join(steps)}")
    wrong.extend(f"the steps have the note {note['code']}" for note in told["notes"])
    case = f"{fault}_{fix}"
    return {
        "request": REQUEST,
        "basket": in_words(order["lines"]),
        "total": dollars(order["total_cents"]),
        "recipient": order["recipient"],
        f"{case}_charges": str(charges),
        f"{case}_charged": dollars(sum(charged)),
        f"{case}_receipts": str(receipts),
        f"{case}_as_expected": f"no: {'; '.join(wrong)}" if wrong else "yes",
        f"{case}_steps": "\n".join(step_row(step) for step in told["steps"]) or "| none | none |",
    }


def together(app: App) -> dict[str, str]:
    """The operations page's count of the four orders."""
    compared = app.call("GET", "/api/operations/comparison")
    return {
        "orders": str(compared["orders"]),
        "charges": str(compared["charges"]),
        "expected": dollars(compared["expected_cents"]),
        "charged": dollars(compared["charged_cents"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="the application's address")
    parser.add_argument("--project", default="eoa-app-local", help="its Compose project")
    options = parser.parse_args(argv)
    say("reading the commit, the images and the machine")
    values = what_ran(options.project)
    app = App(options.url)
    password = app.sign_in()
    try:
        say("asking the barista for what fits a wish")
        values.update(wished(app))
        for fault, fix in CASES:
            say(f"ordering with the failure {fault} and the fix {'on' if fix == 'both' else 'off'}")
            values.update(recorded(app, fault, fix))
        values.update(together(app))
        print(render(values), end="", flush=True)
    except KeyError as lost:
        raise stop(f"{app.url} sent a reply without {lost}") from None
    finally:
        say("deleting the account, which is possible a minute after the last payment")
        app.delete_account(password)
    wrong = problems(values)
    for each in wrong:
        say(f"NOT AS EXPECTED: {each}")
    if not wrong:
        say("the wish is understood as it was measured")
        say("two charges with the fix off and one with it on, for both failures: as expected")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
