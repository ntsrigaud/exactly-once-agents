"""One run through the run protocol: the harness's part of ADR 0005, Section 4.

`run_one` takes a `RunConfig` and a running stack, under either launcher, and leaves the run
directory of ADR 0005, Section 5:

1. It creates the run directory and writes `config.json` (the `RunConfig`) and `versions.json`.
2. It sets each service's variants for the run, as `RunConfig.service_variants()` derives them.
3. It sends the `RunConfig` to the agent host, which replies once the run ended and every child
   is reaped, then copies the run's `events.jsonl` from the agent host: the file's content is
   the agent host's.
4. It writes the run's rows of both ledgers to `ledger.csv` and the agent's final state to
   `state.json`, and hands the run to the checker, which writes `verdict.json`.

The stack is a `Stack`: `eoa.harness.stack.LiveStack` on a running one, where every wait is
bounded. A step the stack fails, a reply that is not this run's end and a run the checker cannot
judge raise `HarnessError`, naming the run: the harness never writes a verdict from a guess. A
run that ended with `run_failed` is judged like any other (ADR 0008).

`versions` is the run's `versions.json`: the image's `/etc/eoa/versions.json` plus the launcher
(`EOA_LAUNCHER`), the host, its architecture and kernel, and the commit, `EOA_GIT_SHA`. The
image holds no git checkout, so the Makefile and CI set `EOA_GIT_SHA`; without it no run starts,
since a result that cannot be tied to a commit is no result. `EOA_IMAGE_ID`, when the launcher
sets it, is recorded as `image_id`. The command line adds `matrix_file` and `matrix_sha256`, the
matrix file a shard's runs came from and the SHA-256 of its bytes (`eoa.harness.__main__`).

This module imports no psycopg.
"""

from __future__ import annotations

import csv
import io
import json
import platform
import re
import socket
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from eoa.checker.verdict import write_verdict
from eoa.harness import HarnessError, StackError
from eoa.services import contract
from eoa.services.contract import RunConfig, Variants, Verdict
from eoa.services.ledger import Effect
from eoa.workloads import w1

# The image's versions, which its build wrote (docker/versions.py).
IMAGE_VERSIONS = Path("/etc/eoa/versions.json")
END_STATUSES = ("run_complete", "run_failed")
# The keys of W1's state that `state.json` holds: all but the conversation (ADR 0005, Section 5).
STATE_KEYS = tuple(key for key in w1.State.__annotations__ if key != "messages")

_GIT_SHA = re.compile(r"[0-9a-f]{7,40}")


class Stack(Protocol):
    """The running stack, as one run uses it; each method raises `StackError` when it fails."""

    def set_variants(self, service: str, run_id: str, variants: Variants) -> None:
        """Set the variants of `service` for the run (step 2)."""
        ...

    def run(self, config: RunConfig) -> Mapping[str, Any]:
        """Run `config` on the agent host; its reply, once every child is reaped (step 3)."""
        ...

    def events(self, run_id: str) -> str:
        """The run's `events.jsonl`, as the agent host wrote it (step 3)."""
        ...

    def ledger(self, run_id: str) -> Sequence[Effect]:
        """The run's rows of both ledgers, each ledger's oldest first (step 4)."""
        ...

    def state(self, run_id: str) -> Mapping[str, Any]:
        """The channel values of the latest checkpoint of thread `run_id`; `{}` without one."""
        ...


@dataclass(frozen=True)
class Result:
    """One run the harness made: its directory, how the agent host ended it, and its verdict."""

    config: RunConfig
    directory: Path
    status: str
    verdict: Verdict


def versions(env: Mapping[str, str], image: Path = IMAGE_VERSIONS) -> dict[str, Any]:
    """The `versions.json` of the runs made here, now: the image's versions and where it runs."""
    git_sha = env.get("EOA_GIT_SHA") or ""
    if not _GIT_SHA.fullmatch(git_sha):
        raise HarnessError(
            "EOA_GIT_SHA must be set to the commit of the image, 7 to 40 hexadecimal digits,"
            f" not {git_sha!r}: the image holds no git checkout, so the Makefile and CI set it"
        )
    launcher = env.get("EOA_LAUNCHER")
    if not launcher:
        raise HarnessError("EOA_LAUNCHER must name the launcher: compose, or allinone")
    try:
        recorded = json.loads(image.read_bytes().decode("utf-8"))
    except (OSError, ValueError) as error:
        raise HarnessError(f"the image's versions {image} cannot be read: {error}") from error
    if not isinstance(recorded, dict):
        raise HarnessError(f"the image's versions {image} must hold one JSON object")
    found: dict[str, Any] = {
        **recorded,
        "launcher": launcher,
        "host": socket.gethostname(),
        "arch": platform.machine(),
        "kernel": platform.release(),
        "git_sha": git_sha,
    }
    image_id = env.get("EOA_IMAGE_ID")
    if image_id:
        found["image_id"] = image_id
    return found


def ledger_csv(effects: Sequence[Effect]) -> str:
    """`ledger.csv`: a header line of the ledger columns, then one line per row."""
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(contract.LEDGER_COLUMNS)
    for effect in effects:
        row = effect.to_json()
        writer.writerow(
            ["" if row[name] is None else row[name] for name in contract.LEDGER_COLUMNS]
        )
    return out.getvalue()


def final_state(values: Mapping[str, Any]) -> dict[str, Any]:
    """`state.json`: the keys of W1's state that `values` holds, without `messages`.

    A key is present only when the state holds it, never as a `null` (ADR 0005, Section 5).
    """
    return {key: values[key] for key in STATE_KEYS if values.get(key) is not None}


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    try:
        text = json.dumps(data, indent=2) + "\n"
    except (TypeError, ValueError) as error:
        raise HarnessError(f"{path} cannot be written: its content is not JSON: {error}") from error
    path.write_text(text, encoding="utf-8")


def _end_status(reply: object, run_id: str) -> str | None:
    """The status the agent host ended run `run_id` with; `None` for any other reply."""
    if not isinstance(reply, Mapping):
        return None
    status = reply.get("status")
    if status in END_STATUSES and reply.get("run_id") == run_id:
        return str(status)
    return None


def run_one(config: RunConfig, root: Path, stack: Stack, versions: Mapping[str, Any]) -> Result:
    """Make the run `config` on `stack`; its run directory is `contract.run_dir(root, run_id)`."""
    run_id = config.run_id
    directory = contract.run_dir(root, run_id)
    try:
        directory.mkdir(parents=True)
    except FileExistsError as error:
        raise HarnessError(
            f"the run directory {directory} exists already: a run id is run once, so a re-run"
            " takes a new prefix"
        ) from error
    # Step 1.
    _write_json(directory / "config.json", config.to_json())
    _write_json(directory / "versions.json", versions)
    try:
        # Step 2.
        for service, variants in config.service_variants().items():
            stack.set_variants(service, run_id, variants)
        # Step 3.
        reply = stack.run(config)
        status = _end_status(reply, run_id)
        if status is None:
            raise HarnessError(
                f"run {run_id}: the agent host replied {reply!r}, not the end of this run"
            )
        events = stack.events(run_id)
        # Step 4.
        effects = stack.ledger(run_id)
        state = stack.state(run_id)
    except StackError as error:
        raise HarnessError(f"run {run_id}: {error}") from error
    (directory / "events.jsonl").write_text(events, encoding="utf-8")
    (directory / "ledger.csv").write_text(ledger_csv(effects), encoding="utf-8")
    _write_json(directory / "state.json", final_state(state))
    try:
        verdict = write_verdict(directory)
    except (ValueError, OSError) as error:
        raise HarnessError(f"run {run_id}: the checker cannot judge it: {error}") from error
    return Result(config=config, directory=directory, status=status, verdict=verdict)
