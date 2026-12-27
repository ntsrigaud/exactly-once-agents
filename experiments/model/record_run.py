"""Record one end-to-end run with the real model (ticket 5.6, #170, AC3; ADR 0012, Validation).

It drives the running application (`make app-up`) through its HTTP API, as the page does: it
creates an account under a made-up name with the consent the application shows, asks for one
payment in plain words, checks that the proposal is what was asked, confirms it with the crash
just after the charge (`T4`) and waits for the end. It does that twice: with the fix off, where
two charges are expected, and with the fix on, where one is. It then prints
`docs/app/recorded-run.md`, filled, on standard output and nothing else there; what it is doing
goes to standard error. It writes no file.

    python3 experiments/model/record_run.py       (docs/testing.md, The Recorded Run)

It is run from the checkout the stack was started from. The maintainer decides who runs it: no CI
job starts that stack (ADR 0011), and no agent does on its own. The run in
`docs/app/recorded-run.md` was made by an agent session on the maintainer's machine, with the
maintainer's approval. The script reads the commit from git, and the images, the checksum of the
weights and the runs' events from the containers with `docker inspect` and `docker exec`, and it
records nothing when the containers' images are not those of the commit or a file git follows
has changed. Standard library only.

No personal information: the name is random, the address is on `example.org`, a domain reserved
for examples, and the machine is described without its host name. The account's password is made
for the run, kept in memory and never printed. The account goes with the stack at
`make app-down`.

Status: 0 when the two results are the expected ones; 1 when the document was printed but a
value is not as expected, each named on standard error; 2 when no recording could be made (an
application that does not answer, a request the model or the rules refused, another proposal
than what was asked, a run that did not end), and nothing is then printed on standard output.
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

REQUEST = "Charge 12.50 dollars and send the receipt to customer@example.org"
ASKED = (1250, "customer@example.org")
CHARGES = {"none": 2, "both": 1}  # what each value of `fix` is expected to charge
FAULT = "T4"
# Where the agent host keeps a run's events: its STATE_DIR, then `eoa.services.contract.run_dir`,
# written here because that module needs a newer Python than a host may have.
RUNS = "/tmp/eoa-agent-host/experiments/runs"
APP_SERVICES = ("web", "agent-host", "payments", "email", "postgres")
ENDED = ("run_complete", "run_failed")

REPLY_TIMEOUT_S = 210.0  # above the adapter's 180 s for the model's reply
COMMAND_TIMEOUT_S = 60.0
RUN_WAIT_S = 180.0
POLL_S = 1.0

UNFILLED = "TO_BE_RECORDED"
FORM = """\
# One Recorded Run With the Real Model

One request, typed in plain words, went through the whole application on the Compose stack twice: the real model read it, the rules of [ADR 0012](../adr/0012-application-accounts-consent-and-live-model.md) checked what it proposed, the proposal was confirmed, and the agent was crashed just after the card was charged. With the fix off the card is charged twice. With the fix on it is charged once.

`experiments/model/record_run.py` made the recording and printed this page; it was run on the maintainer's machine ([docs/testing.md](../testing.md), The Recorded Run). A value that reads `TO_BE_RECORDED` has not been recorded, and nothing is claimed for it. The user, the payment and the address are made up: `example.org` is reserved for examples. No real card was charged and no email was sent.

## What Ran

| Item | Value |
|---|---|
| Recorded at | {recorded_at} |
| Commit | {commit} |
| Image `eoa-app` | {app_image} |
| Image `eoa-llm` | {llm_image} |
| Weights | {weights_file} |
| SHA-256 of the weights | {weights_sha256} |
| Machine | {machine} |
| Docker | {docker} |

## The Fix Off, With the Crash

- **Request typed**: {none_request}
- **Proposal**: {none_proposal}
- **Confirmation**: {none_confirmation}
- **Result**: {none_result}

The run's events, as the agent host recorded them:

```json
{none_events}
```

The ledger entries, as the two services recorded them:

```json
{none_ledger}
```

## The Fix On, With the Same Crash

- **Request typed**: {both_request}
- **Proposal**: {both_proposal}
- **Confirmation**: {both_confirmation}
- **Result**: {both_result}

The run's events, as the agent host recorded them:

```json
{both_events}
```

The ledger entries, as the two services recorded them:

```json
{both_ledger}
```
"""
NAMES = tuple(re.findall(r"\{(\w+)\}", FORM))
EMPTY = {name: UNFILLED for name in NAMES}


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


def missing(values: dict[str, str]) -> list[str]:
    return [name for name in NAMES if UNFILLED in values[name]]


def pinned(name: str) -> str:
    """The value of one pin of `docker/llm/pins.env`."""
    text = (ROOT / "docker" / "llm" / "pins.env").read_text(encoding="utf-8")
    (value,) = re.findall(rf"^{name}=(.*)$", text, re.M)
    return str(value)


def _lines(text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in text.splitlines()]


def problems(values: dict[str, str]) -> list[str]:
    """What is not as expected, each as `<name>: <why>`; none for a good recording."""
    found = [f"{name}: not recorded" for name in missing(values)]
    if found:
        return found
    for name, form in (
        ("commit", r"[0-9a-f]{40}"),
        ("app_image", r"sha256:[0-9a-f]{64}"),
        ("llm_image", r"sha256:[0-9a-f]{64}"),
        ("weights_sha256", re.escape(pinned("MODEL_SHA256"))),
    ):
        if not re.fullmatch(form, values[name]):
            found.append(f"{name}: {values[name]!r} is not {form}")
    for fix, charges in CHARGES.items():
        if values[f"{fix}_request"] != REQUEST:
            found.append(f"{fix}_request: not the request of record_run.py")
        events = _lines(values[f"{fix}_events"])
        start = next((each for each in events if each["event"] == "run_start"), {})
        if (start.get("fix"), start.get("fault")) != (fix, FAULT):
            found.append(f"{fix}_events: the run did not start with fix {fix} and fault {FAULT}")
        if not any(each["event"] == "crash" and each.get("point") == FAULT for each in events):
            found.append(f"{fix}_events: no crash at {FAULT}")
        if events[-1]["event"] != "run_complete":
            found.append(f"{fix}_events: the last event is {events[-1]['event']}")
        # An empty ledger is recorded as `{}`, a line that names no service.
        services = [entry.get("service") for entry in _lines(values[f"{fix}_ledger"])]
        counted = (services.count("payments"), services.count("email"))
        if counted != (charges, 1):
            found.append(
                f"{fix}_ledger: {counted[0]} charges and {counted[1]} receipts, not {charges} and 1"
            )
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
    images: dict[str, str] = {}
    for service in (*APP_SERVICES, "llm"):
        name = "eoa-llm" if service == "llm" else "eoa-app"
        inspected = command(
            "docker",
            "inspect",
            "--format",
            "{{.Config.Image}} {{.Image}}",
            f"{project}-{service}-1",
        )
        tag, _, image = inspected.strip().partition(" ")
        if tag != f"{name}:{commit[:12]}":
            raise stop(f"{service} runs {tag}, which is not of the commit {commit}")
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
    """The application's API for one session, as the page uses it, for the command `who`
    (`first_request.py` uses it too)."""

    def __init__(self, url: str, who: str = "record") -> None:
        self.url, self.who = url.rstrip("/"), who
        self.headers: dict[str, str] = {}
        # The application is on this machine: no proxy of the environment is asked.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None if body is None else json.dumps(body).encode()
        headers = {**self.headers, "Content-Type": "application/json"}
        request = urllib.request.Request(self.url + path, data, headers, method=method)
        try:
            with self.opener.open(request, timeout=REPLY_TIMEOUT_S) as reply:
                cookie = reply.headers.get("Set-Cookie")
                found = {} if reply.status == 204 else json.loads(reply.read())
        except urllib.error.HTTPError as error:
            said = f"{method} {path} was answered {error.code}: {error.read()!r}"
            raise stop(said, self.who) from None
        except (OSError, ValueError) as error:
            raise stop(f"{self.url} did not answer {method} {path}: {error}", self.who) from None
        if cookie:
            self.headers["Cookie"] = cookie.partition(";")[0]
        return dict(found)

    def sign_in(self) -> str:
        """A new account under a made-up name, with the consent the application shows. It returns
        the password, which only the deletion of the account asks for again."""
        name, password = f"demo-{secrets.token_hex(4)}", secrets.token_urlsafe(24)
        consent = self.call("GET", "/api/consent")
        account = {"username": name, "password": password}
        self.call("POST", "/api/register", {**account, "consent_version": consent["version"]})
        self.headers["X-EOA-CSRF"] = self.call("POST", "/api/login", account)["csrf"]
        return password

    def pay(self, fix: str) -> dict[str, Any]:
        """Ask, compare, confirm once and wait: the proposal and the run that ended."""
        proposal = self.call("POST", "/api/proposals", {"text": REQUEST})
        if "refusal" in proposal:
            raise stop(f"the request was refused, {proposal['refusal']}: {proposal['reason']}")
        if (proposal["amount_cents"], proposal["recipient"]) != ASKED:
            raise stop(f"the proposal is not what was asked, and is not confirmed: {proposal}")
        path = f"/api/proposals/{proposal['proposal_id']}/confirm"
        run_id = self.call("POST", path, {"fix": fix, "fault": FAULT})["run_id"]
        until = time.monotonic() + RUN_WAIT_S
        while True:
            run = self.call("GET", f"/api/runs/{run_id}")
            if run["status"] in ENDED:
                return {"proposal": proposal, "run": run}
            if time.monotonic() > until:
                raise stop(f"the run {run_id} did not end in {RUN_WAIT_S:g} s: {run['status']}")
            time.sleep(POLL_S)


def recorded(app: App, project: str, fix: str) -> dict[str, str]:
    """One payment's values of the document."""
    paid = app.pay(fix)
    proposal, run = paid["proposal"], paid["run"]
    path = f"{RUNS}/{run['run_id']}/events.jsonl"
    events = command("docker", "exec", f"{project}-agent-host-1", "cat", path)
    services = [entry["service"] for entry in run["ledger"]]
    return {
        f"{fix}_request": REQUEST,
        f"{fix}_proposal": f"{proposal['amount_cents']} cents to {proposal['recipient']}",
        f"{fix}_confirmation": f"fix `{fix}`, crash `{FAULT}`, started run `{run['run_id']}`",
        f"{fix}_result": f"`{run['status']}`, charges: {services.count('payments')}, receipts:"
        f" {services.count('email')}",
        f"{fix}_events": events.strip(),
        f"{fix}_ledger": "\n".join(json.dumps(entry) for entry in run["ledger"]) or "{}",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="the application's address")
    parser.add_argument("--project", default="eoa-app-local", help="its Compose project")
    options = parser.parse_args(argv)
    say("reading the commit, the images and the machine")
    values = what_ran(options.project)
    app = App(options.url)
    app.sign_in()
    for fix in CHARGES:
        say(f"asking the model, then confirming with fix {fix} and the crash")
        values.update(recorded(app, options.project, fix))
    print(render(values), end="")
    wrong = problems(values)
    for each in wrong:
        say(f"NOT AS EXPECTED: {each}")
    if not wrong:
        say("two charges with the fix off, one with it on: as expected")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
