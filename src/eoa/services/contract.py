"""The frozen interfaces of ADR 0005: what every ticket after 2.1 builds on.

- The tool services: their names, the ledger tool names W1 counts (`TOOLS`), ledger tables and
  columns, ports, HTTP paths, and their per-run contract variants (`Variants`).
- The crash points and faults of plan Section 4.3, and the cell axes of plan Section 4.5.
- The run protocol: the harness sends a `RunConfig` to the agent host, after setting each
  service's variants for the run (`RunConfig.service_variants`).
- The run directory (`run_dir`, `RUN_DIR_FILES`) and its `events.jsonl` events.
- The verdict the checker writes (`Verdict`, plan Section 4.2).

They live in `eoa.services` because ticket 2.1 froze them; a change to any value is a change to
ADR 0005, and `tests/unit/services/test_contract.py` pins each one.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Self

# --- Tool services ---------------------------------------------------------------------------

SERVICES = ("payments", "email")
# The `tool` column of each service's ledger rows: W1 counts its effects by these names.
TOOLS: Mapping[str, str] = MappingProxyType({"payments": "payments.charge", "email": "email.send"})
LEDGER_TABLES: Mapping[str, str] = MappingProxyType(
    {"payments": "payments_ledger", "email": "email_ledger"}
)
LEDGER_COLUMNS = ("effect_id", "tool", "args_hash", "idempotency_key", "run_id", "committed_at")
SERVICE_PORTS: Mapping[str, int] = MappingProxyType({"payments": 8001, "email": 8002})

HEALTH_PATH = "/health"
EFFECTS_PATH = "/effects"
VARIANTS_PATH = "/runs/{run_id}/variants"
IDEMPOTENCY_HEADER = "Idempotency-Key"

# --- Crash points and cells ------------------------------------------------------------------

WORKER_CRASH_POINTS = ("T2", "T4", "T5", "T6")
SERVICE_CRASH_POINTS = ("T3",)
CRASH_POINTS = ("T2", "T3", "T4", "T5", "T6")
FAULTS = ("none", *CRASH_POINTS)
DURABILITIES = ("exit", "async", "sync")
FIXES = ("none", "client", "server", "both")
WORKLOADS = ("w1",)

# --- The run's input -------------------------------------------------------------------------

# The two optional fields of a `RunConfig` (ADR 0005, amended 2026-12-26): both or neither. The
# matrix gives no run an input; the application of ADR 0012 gives every run one.
RUN_INPUT_FIELDS = ("amount_cents", "recipient")
AMOUNT_CENTS_MAX = 1000000
RECIPIENT_MAX_CHARS = 254
# One email address, matched in full. `eoa.model.validate` states the same pattern and bound.
RECIPIENT_PATTERN = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"

# --- Run directory ---------------------------------------------------------------------------

RUNS_ROOT = "experiments/runs"
# `state.json` is the agent's final state, which the checker compares with the ledgers (ADR 0005,
# amended by ticket 3.1, #11).
RUN_DIR_FILES = (
    "config.json",
    "versions.json",
    "events.jsonl",
    "ledger.csv",
    "state.json",
    "verdict.json",
)
EVENT_FIELDS = ("ts", "run_id", "event")
EVENTS = ("run_start", "worker_start", "crash", "restart", "run_complete", "run_failed")

# --- Verdict ---------------------------------------------------------------------------------

VERDICT_FIELDS = ("duplicates", "missing", "belief_mismatch", "restarts", "recovery_ms", "run_ms")

_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def check_run_id(run_id: str) -> str:
    """`run_id` itself, when it is a plain directory name; a `ValueError` otherwise."""
    if not _RUN_ID.fullmatch(run_id):
        raise ValueError(f"run_id {run_id!r} must match {_RUN_ID.pattern}")
    return run_id


def run_dir(root: Path, run_id: str) -> Path:
    """The directory of one run under the repository (or archive) root `root`."""
    return root / RUNS_ROOT / check_run_id(run_id)


def _one_of(name: str, value: object, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        raise ValueError(f"{name} {value!r} is not one of {allowed}")


def _count(name: str, value: object, minimum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} {value!r} must be an integer of at least {minimum}")


_RECIPIENT = re.compile(RECIPIENT_PATTERN)


def _run_input(amount_cents: object, recipient: object) -> None:
    """Refuse a run input that is not both fields or neither, or a value outside its rule.

    A message names the field and the rule and never the value: the agent host returns it in
    its 422, and a recipient's address is personal information (ADR 0012, Section 6).
    """
    if amount_cents is None and recipient is None:
        return
    if amount_cents is None or recipient is None:
        raise ValueError(
            "RunConfig takes amount_cents and recipient together, or neither: one was given"
        )
    if (
        isinstance(amount_cents, bool)
        or not isinstance(amount_cents, int)
        or not 1 <= amount_cents <= AMOUNT_CENTS_MAX
    ):
        raise ValueError(
            f"amount_cents must be an integer from 1 to {AMOUNT_CENTS_MAX}, never a boolean"
        )
    if (
        not isinstance(recipient, str)
        or len(recipient) > RECIPIENT_MAX_CHARS
        or not _RECIPIENT.fullmatch(recipient)
    ):
        raise ValueError(
            f"recipient must be a string of at most {RECIPIENT_MAX_CHARS} characters that is"
            " one email address"
        )


def _known(cls: type, data: Mapping[str, Any]) -> None:
    names = {f.name for f in fields(cls)}
    extra = sorted(set(data) - names)
    if extra:
        raise ValueError(f"{cls.__name__} has no field {', '.join(extra)}")


@dataclass(frozen=True)
class Variants:
    """The contract variants of one service for one run (plan Section 4.2).

    `dedup`: `on` filters duplicates by idempotency key and answers them with the stored reply
    of the first call (the fix's server half, ADR 0007, Section 4; `eoa.services.dedup`).
    `readback`: `on` serves `GET /effects?run_id=&key=`. `fault`: `lost_reply` commits the
    run's `occurrence`-th effect on this service, then resets the connection before replying.
    """

    dedup: Literal["off", "on"] = "off"
    readback: Literal["off", "on"] = "off"
    fault: Literal["none", "lost_reply"] = "none"
    occurrence: int = 1

    def __post_init__(self) -> None:
        _one_of("dedup", self.dedup, ("off", "on"))
        _one_of("readback", self.readback, ("off", "on"))
        _one_of("fault", self.fault, ("none", "lost_reply"))
        _count("occurrence", self.occurrence, 1)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Self:
        _known(cls, data)
        return cls(**data)


@dataclass(frozen=True)
class RunConfig:
    """The run request the harness sends to the agent host: one run of one cell.

    `amount_cents` and `recipient` are the run's input (ADR 0005, amended 2026-12-26): both or
    neither, `None` when absent. A run of the matrix has none, and its JSON is then the seven
    names it always was; the application's runs have one, which `to_json` adds after them.
    """

    run_id: str
    durability: Literal["exit", "async", "sync"]
    fault: Literal["none", "T2", "T3", "T4", "T5", "T6"]
    workload: Literal["w1"] = "w1"
    occurrence: int = 1
    fix: Literal["none", "client", "server", "both"] = "none"
    seed: int = 0
    amount_cents: int | None = None
    recipient: str | None = None

    def __post_init__(self) -> None:
        check_run_id(self.run_id)
        _one_of("durability", self.durability, DURABILITIES)
        _one_of("fault", self.fault, FAULTS)
        _one_of("workload", self.workload, WORKLOADS)
        _one_of("fix", self.fix, FIXES)
        _count("occurrence", self.occurrence, 1)
        _count("seed", self.seed, 0)
        _run_input(self.amount_cents, self.recipient)

    def without_input(self) -> dict[str, Any]:
        """The seven fields a run always had, as JSON: what `run_start` carries."""
        data = asdict(self)
        return {
            name: data[name]
            for name in ("run_id", "workload", "durability", "fault", "occurrence", "fix", "seed")
        }

    def to_json(self) -> dict[str, Any]:
        data = self.without_input()
        if self.amount_cents is not None and self.recipient is not None:
            data.update(amount_cents=self.amount_cents, recipient=self.recipient)
        return data

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Self:
        _known(cls, data)
        return cls(**data)

    def service_variants(self) -> dict[str, Variants]:
        """Each service's variants for this run, which the harness sets before it starts.

        T3 loses the reply of the run's `occurrence`-th charge (plan Section 4.3); the fix
        turns on read-back (`client`), dedup (`server`) or both on every service (Section 4.5).
        """
        dedup: Literal["off", "on"] = "on" if self.fix in ("server", "both") else "off"
        readback: Literal["off", "on"] = "on" if self.fix in ("client", "both") else "off"
        variants = {name: Variants(dedup=dedup, readback=readback) for name in SERVICES}
        if self.fault == "T3":
            variants["payments"] = Variants(
                dedup=dedup, readback=readback, fault="lost_reply", occurrence=self.occurrence
            )
        return variants


@dataclass(frozen=True)
class Verdict:
    """The checker's verdict on one run, `verdict.json` (plan Section 4.2).

    `recovery_ms` is the time from the first crash to the run's completion, `None` for a run
    that did not crash; `run_ms` is the run's time from its start to its completion.
    """

    duplicates: int
    missing: int
    belief_mismatch: bool
    restarts: int
    recovery_ms: float | None
    run_ms: float

    def __post_init__(self) -> None:
        for name in ("duplicates", "missing", "restarts"):
            _count(name, getattr(self, name), 0)
        if not isinstance(self.belief_mismatch, bool):
            raise ValueError(f"belief_mismatch {self.belief_mismatch!r} must be a boolean")
        for name in ("recovery_ms", "run_ms"):
            value = getattr(self, name)
            if value is None and name == "recovery_ms":
                continue
            if (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or not math.isfinite(value)
                or value < 0
            ):
                raise ValueError(f"{name} {value!r} must be a finite time of at least 0 ms")

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        return {name: data[name] for name in VERDICT_FIELDS}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Self:
        _known(cls, data)
        absent = [name for name in VERDICT_FIELDS if name not in data]
        if absent:
            raise ValueError(f"Verdict lacks the field {', '.join(absent)}")
        return cls(**data)


def service_url(name: str, env: Mapping[str, str]) -> str:
    """The base URL of service `name`: `EOA_<NAME>_URL`, else its Compose service address.

    `docker/allinone.sh` exports the URLs of the services it starts; under Compose
    (`EOA_LAUNCHER=compose`) each service is reached by its service name on the stack network.
    """
    if name not in SERVICES:
        raise ValueError(f"no service {name!r}; the services are {SERVICES}")
    variable = f"EOA_{name.upper()}_URL"
    url = env.get(variable)
    if url:
        return url
    if env.get("EOA_LAUNCHER") == "compose":
        return f"http://{name}:{SERVICE_PORTS[name]}"
    raise LookupError(f"{variable} is unset and the launcher is not compose")
