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

**What is a run that could not be made, and what is a defect.** `HarnessError` also covers a
run directory that cannot be created and a file of it that cannot be written (a root without
permission, a full disk): the `OSError` of each write, whether the harness writes the file,
and then names its path in the message, or the checker writes `verdict.json`, whose error names
the path only when the system's error carries one, which a write that fails once the file is
open (a full disk) does not. Of the checker's errors, only its
`InputError` (`eoa.checker.files`) is "a run the checker cannot judge". A `verdict.json` whose
write failed is removed, so the run directory of a run that was not made never holds one, not
even an empty one (#117): a `verdict.json` is what marks a result. Any other exception, a
`ValueError` of the checker's own logic included, and an `OSError` or `ValueError` of a call to
the stack, is passed on as it is: the command line ends with status 70 for it, never with 2.

`versions` is the run's `versions.json`: the image's `/etc/eoa/versions.json` plus the fields
of `VERSION_FIELDS`, which ADR 0005, Section 5 names: the launcher (`EOA_LAUNCHER`), the host,
its architecture and kernel, the commit (`git_sha`, from `EOA_GIT_SHA`) and the image's digest
(`image_id`, from `EOA_IMAGE_ID`). The image holds no git checkout and cannot know its own
digest, so whoever starts the harness sets both: the Makefile for Compose, the caller of
`docker/allinone.sh` otherwise. Without either no run starts: a result that cannot be tied to a
commit and to an image is no result. The digest is what ties a result to an image built from a
working tree with uncommitted changes, which the commit alone would misname. The command line
adds `matrix_file` and `matrix_sha256`, the matrix file a shard's runs came from and the SHA-256
of its bytes (`eoa.harness.__main__`).

A `Result` also says which tool's effect is duplicated (`duplicated`): the verdict counts the
duplicates of all tools together, and an expectation names the tool (`eoa.harness.shard`).

This module imports no psycopg.
"""

from __future__ import annotations

import collections
import csv
import io
import json
import os
import platform
import re
import socket
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from eoa.checker.files import InputError
from eoa.checker.verdict import WORKLOADS, write_verdict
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

# The fields of `versions.json` beyond the image's own, in the order of ADR 0005, Section 5:
# `versions` writes the first six, the command line the two of the matrix file.
VERSION_FIELDS = (
    "launcher",
    "host",
    "arch",
    "kernel",
    "git_sha",
    "image_id",
    "matrix_file",
    "matrix_sha256",
)

_GIT_SHA = re.compile(r"[0-9a-f]{7,40}")
# An image's id as `docker image inspect --format '{{.Id}}'` prints it.
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")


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
    """One run the harness made: its directory, how the agent host ended it, and its verdict.

    `duplicated` maps each ledger tool with more rows than the workload expects to the number of
    rows beyond it; its values add up to the verdict's `duplicates`.
    """

    config: RunConfig
    directory: Path
    status: str
    verdict: Verdict
    duplicated: Mapping[str, int]


def versions(env: Mapping[str, str], image: Path = IMAGE_VERSIONS) -> dict[str, Any]:
    """The `versions.json` of the runs made here, now: the image's versions and where it runs."""
    git_sha = env.get("EOA_GIT_SHA") or ""
    if not _GIT_SHA.fullmatch(git_sha):
        raise HarnessError(
            "EOA_GIT_SHA must be set to the commit of the image, 7 to 40 hexadecimal digits,"
            f" not {git_sha!r}: the image holds no git checkout, so the Makefile and CI set it"
        )
    image_id = env.get("EOA_IMAGE_ID") or ""
    if not _IMAGE_ID.fullmatch(image_id):
        raise HarnessError(
            "EOA_IMAGE_ID must be set to the id of the image, sha256: and 64 hexadecimal digits"
            f" as `docker image inspect --format '{{{{.Id}}}}'` prints it, not {image_id!r}: an"
            " image cannot know its own digest, so the Makefile and CI set it"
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
    return {
        **recorded,
        "launcher": launcher,
        "host": socket.gethostname(),
        "arch": platform.machine(),
        "kernel": platform.release(),
        "git_sha": git_sha,
        "image_id": image_id,
    }


def duplicated(workload: str, effects: Sequence[Effect]) -> dict[str, int]:
    """Per ledger tool, the rows of `effects` beyond what `workload` expects; none: left out."""
    expected = WORKLOADS[workload].expected
    rows = collections.Counter(effect.tool for effect in effects)
    return {
        tool: count - expected.get(tool, 0)
        for tool, count in rows.items()
        if count > expected.get(tool, 0)
    }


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


def _write_text(path: Path, text: str) -> None:
    """Write a file of a run directory; a write the system refuses is a run that was not made."""
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as error:
        raise HarnessError(f"{path} cannot be written: {error}") from error


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    try:
        text = json.dumps(data, indent=2) + "\n"
    except (TypeError, ValueError) as error:
        raise HarnessError(f"{path} cannot be written: its content is not JSON: {error}") from error
    _write_text(path, text)


def _without_a_verdict(directory: Path) -> str:
    """Leave no `verdict.json` in a run directory whose verdict was not written; what to add.

    A write that fails once the file is open (a disk that fills) leaves it empty or cut short,
    and a run directory that holds a `verdict.json` is a result (ADR 0005, Section 5): the
    host's copy of `make matrix` tells a result from an incomplete run by that file being
    there. The run directory is this run's own, made by `run_one`, so the file is its failed
    write and nothing else. `""` once none is there; when it cannot be removed either, the
    words that say it is no verdict, for the reason the operator reads.
    """
    path = directory / "verdict.json"
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        return f"; what the write left of {path} could not be removed ({error}): it is no verdict"
    return ""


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
        if not os.path.lexists(directory):
            # Nothing is at the run directory's name: `mkdir` met, in its path, a name that is
            # taken by no directory, which a symbolic link that leads nowhere is.
            raise HarnessError(
                f"the run directory {directory} cannot be created: {error}: what is at that"
                " name is no directory (a symbolic link that leads nowhere?)"
            ) from error
        raise HarnessError(
            f"the run directory {directory} exists already: a run id is run once, so a re-run"
            " takes a new prefix"
        ) from error
    except OSError as error:
        raise HarnessError(f"the run directory {directory} cannot be created: {error}") from error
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
    _write_text(directory / "events.jsonl", events)
    _write_text(directory / "ledger.csv", ledger_csv(effects))
    _write_json(directory / "state.json", final_state(state))
    try:
        verdict = write_verdict(directory)
    except InputError as error:
        # The checker's "this file is wrong", and nothing else: any other error of the checker
        # is a defect, which the command line reports as one (status 70).
        raise HarnessError(f"run {run_id}: the checker cannot judge it: {error}") from error
    except OSError as error:
        # The system's refusal: a file of the run directory the checker could not read, or
        # `verdict.json`, which it could not write. It names the path only when the system's
        # error carries one, which a write that fails once the file is open (a full disk) does
        # not (ADR 0008).
        raise HarnessError(
            f"run {run_id}: the checker cannot read the run directory or write its verdict:"
            f" {error}{_without_a_verdict(directory)}"
        ) from error
    # The checker judged the run, so it knows the workload; both counts are of the same rows.
    by_tool = duplicated(config.workload, effects)
    if sum(by_tool.values()) != verdict.duplicates:
        raise HarnessError(
            f"run {run_id}: the ledger rows show the duplicates {by_tool}, the checker's verdict"
            f" {verdict.duplicates}"
        )
    return Result(
        config=config, directory=directory, status=status, verdict=verdict, duplicated=by_tool
    )
