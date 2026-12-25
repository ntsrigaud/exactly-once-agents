"""The effect ledger of a tool service (plan Section 4.2, ADR 0005): one row per effect.

A call that reaches a service is an effect, and the effect is a committed ledger row. Each
service has its own table (`contract.LEDGER_TABLES`) with the columns of
`contract.LEDGER_COLUMNS`. The ledger never deduplicates: every call is recorded, which is what
makes a duplicate countable. `eoa.services.postgres.PostgresLedger` is the service's ledger;
`MemoryLedger` holds the same rows in a list for the unit tests (plan Section 4.1, rule 3).
This module imports no psycopg, so it loads where libpq is absent (the native CI runners).

With `dedup` on (ADR 0007, Section 4) a service performs a keyed call in one `Transaction` of
its ledger: it holds the key's lock, and commits the ledger row and the stored reply of the key
together or not at all. The steps are `eoa.services.dedup.perform`; a call with `dedup` off
opens no transaction and uses `record` as before.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import threading
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, LiteralString, Protocol, Self

from eoa.services.contract import check_run_id

# The table definition, column by column, in the frozen order.
COLUMN_TYPES: tuple[tuple[str, LiteralString], ...] = (
    ("effect_id", "BIGSERIAL PRIMARY KEY"),
    ("tool", "TEXT NOT NULL"),
    ("args_hash", "TEXT NOT NULL"),
    ("idempotency_key", "TEXT NULL"),
    ("run_id", "TEXT NOT NULL"),
    ("committed_at", "TIMESTAMPTZ NOT NULL DEFAULT now()"),
)


def args_hash(args: Mapping[str, Any]) -> str:
    """The SHA-256 of the call's arguments as canonical JSON (sorted keys, no spaces, UTF-8)."""
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Effect:
    """One ledger row."""

    effect_id: int
    tool: str
    args_hash: str
    idempotency_key: str | None
    run_id: str
    committed_at: datetime

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["committed_at"] = self.committed_at.isoformat()
        return data

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Self:
        return cls(**{**data, "committed_at": datetime.fromisoformat(data["committed_at"])})


@dataclass(frozen=True)
class StoredReply:
    """One row of a service's dedup table (ADR 0007, Section 4): the first reply of a key.

    `reply` is the body of that reply, the UTF-8 JSON text the service serialised once, which
    every duplicate of the call gets byte for byte.
    """

    idempotency_key: str
    run_id: str
    args_hash: str
    effect_id: int
    reply: str


class LockTimeoutError(Exception):
    """The wait for a key's lock reached its bound: the key is still `in_flight`."""


class Transaction(Protocol):
    """One transaction of a ledger: what it writes is committed together, or not at all.

    The key's lock is held from `lock` to the end of the transaction, so a transaction that
    reads the stored reply of a key it locked sees what the holder before it committed.
    """

    def lock(self, idempotency_key: str) -> None:
        """Take the key's lock; `LockTimeoutError` when the wait reaches the bound."""
        ...

    def stored(self, idempotency_key: str) -> StoredReply | None:
        """The committed stored reply of the key, if it has one."""
        ...

    def record(self, run_id: str, args: Mapping[str, Any], idempotency_key: str | None) -> Effect:
        """Write one ledger row for this call, as `Ledger.record` does, and return it."""
        ...

    def store(self, reply: StoredReply) -> None:
        """Write the stored reply of a key that has none; an error when it has one."""
        ...

    def count(self, run_id: str) -> int:
        """The number of the run's rows, this transaction's own included."""
        ...


class Ledger(Protocol):
    """The operations a service performs on its ledger."""

    tool: str

    def transaction(self, lock_wait_s: float) -> AbstractContextManager[Transaction]:
        """Open a transaction whose lock waits are bounded by `lock_wait_s` seconds.

        It commits when the block ends and rolls back when the block raises; an error of the
        commit itself is raised, and then nothing is known to be written.
        """
        ...

    def record(self, run_id: str, args: Mapping[str, Any], idempotency_key: str | None) -> Effect:
        """Commit one row for this call and return it."""
        ...

    def effects(self, run_id: str, idempotency_key: str | None = None) -> list[Effect]:
        """The run's rows, oldest first; only those with `idempotency_key` when it is given."""
        ...

    def count(self, run_id: str) -> int:
        """The number of the run's rows."""
        ...

    def ping(self) -> None:
        """Raise when the ledger cannot be reached."""
        ...


class MemoryTransaction:
    """A transaction of a `MemoryLedger`: its rows are staged, then committed together."""

    def __init__(self, ledger: MemoryLedger, lock_wait_s: float) -> None:
        self._ledger = ledger
        self._lock_wait_s = lock_wait_s
        self._held: dict[str, threading.Lock] = {}
        self.rows: list[Effect] = []
        self.replies: list[StoredReply] = []

    def lock(self, idempotency_key: str) -> None:
        if idempotency_key in self._held:
            return
        lock = self._ledger.key_lock(idempotency_key)
        if not lock.acquire(timeout=self._lock_wait_s):
            raise LockTimeoutError(f"key {idempotency_key!r} is locked by another transaction")
        self._held[idempotency_key] = lock

    def stored(self, idempotency_key: str) -> StoredReply | None:
        return self._ledger.stored(idempotency_key)

    def record(self, run_id: str, args: Mapping[str, Any], idempotency_key: str | None) -> Effect:
        effect = self._ledger.new_effect(run_id, args, idempotency_key)
        self.rows.append(effect)
        return effect

    def store(self, reply: StoredReply) -> None:
        staged = any(row.idempotency_key == reply.idempotency_key for row in self.replies)
        if staged or self._ledger.stored(reply.idempotency_key) is not None:
            raise ValueError(f"key {reply.idempotency_key!r} has a stored reply already")
        self.replies.append(reply)

    def count(self, run_id: str) -> int:
        return self._ledger.count(run_id) + sum(row.run_id == run_id for row in self.rows)

    def release(self) -> None:
        for lock in self._held.values():
            lock.release()
        self._held.clear()


class MemoryLedger:
    """A ledger held in memory, for the unit tests."""

    def __init__(self, tool: str) -> None:
        self.tool = tool
        self._rows: list[Effect] = []
        self._replies: dict[str, StoredReply] = {}
        self._key_locks: dict[str, threading.Lock] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def new_effect(
        self, run_id: str, args: Mapping[str, Any], idempotency_key: str | None
    ) -> Effect:
        """A row with the next effect id, not yet in the ledger; ids are never reused."""
        check_run_id(run_id)
        return Effect(
            effect_id=next(self._ids),
            tool=self.tool,
            args_hash=args_hash(args),
            idempotency_key=idempotency_key,
            run_id=run_id,
            committed_at=datetime.now(UTC),
        )

    def record(self, run_id: str, args: Mapping[str, Any], idempotency_key: str | None) -> Effect:
        with self._lock:
            effect = self.new_effect(run_id, args, idempotency_key)
            self._rows.append(effect)
        return effect

    def key_lock(self, idempotency_key: str) -> threading.Lock:
        """The lock of a key, which a transaction holds until it ends."""
        with self._lock:
            return self._key_locks.setdefault(idempotency_key, threading.Lock())

    def stored(self, idempotency_key: str) -> StoredReply | None:
        """The committed stored reply of a key, if it has one."""
        with self._lock:
            return self._replies.get(idempotency_key)

    def commit(self, transaction: MemoryTransaction) -> None:
        """Add the transaction's rows and stored replies, all of them or, on an error, none."""
        with self._lock:
            for reply in transaction.replies:
                if reply.idempotency_key in self._replies:
                    raise ValueError(f"key {reply.idempotency_key!r} has a stored reply already")
            self._rows.extend(transaction.rows)
            self._replies.update({reply.idempotency_key: reply for reply in transaction.replies})

    @contextmanager
    def transaction(self, lock_wait_s: float) -> Iterator[MemoryTransaction]:
        transaction = MemoryTransaction(self, lock_wait_s)
        try:
            yield transaction
            self.commit(transaction)
        finally:
            transaction.release()

    def effects(self, run_id: str, idempotency_key: str | None = None) -> list[Effect]:
        with self._lock:
            rows = [
                row
                for row in self._rows
                if row.run_id == run_id
                and (idempotency_key is None or row.idempotency_key == idempotency_key)
            ]
        return sorted(rows, key=lambda row: row.effect_id)

    def count(self, run_id: str) -> int:
        return len(self.effects(run_id))

    def ping(self) -> None:
        return None
