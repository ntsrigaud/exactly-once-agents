"""The effect ledger of a tool service (plan Section 4.2, ADR 0005): one row per effect.

A call that reaches a service is an effect, and the effect is a committed ledger row. Each
service has its own table (`contract.LEDGER_TABLES`) with the columns of
`contract.LEDGER_COLUMNS`. The ledger never deduplicates: every call is recorded, which is what
makes a duplicate countable. `PostgresLedger` is the service's ledger; `MemoryLedger` holds the
same rows in a list for the unit tests (plan Section 4.1, rule 3).
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, LiteralString, Protocol, Self

import psycopg
from psycopg import sql

from eoa.services.contract import LEDGER_COLUMNS, LEDGER_TABLES, TOOLS, check_run_id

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


class Ledger(Protocol):
    """The operations a service performs on its ledger."""

    tool: str

    def record(self, run_id: str, args: Mapping[str, Any],
               idempotency_key: str | None) -> Effect:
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


class MemoryLedger:
    """A ledger held in memory, for the unit tests."""

    def __init__(self, tool: str) -> None:
        self.tool = tool
        self._rows: list[Effect] = []
        self._lock = threading.Lock()

    def record(self, run_id: str, args: Mapping[str, Any],
               idempotency_key: str | None) -> Effect:
        check_run_id(run_id)
        with self._lock:
            effect = Effect(effect_id=len(self._rows) + 1, tool=self.tool,
                            args_hash=args_hash(args), idempotency_key=idempotency_key,
                            run_id=run_id, committed_at=datetime.now(UTC))
            self._rows.append(effect)
        return effect

    def effects(self, run_id: str, idempotency_key: str | None = None) -> list[Effect]:
        with self._lock:
            return [row for row in self._rows if row.run_id == run_id
                    and (idempotency_key is None or row.idempotency_key == idempotency_key)]

    def count(self, run_id: str) -> int:
        return len(self.effects(run_id))

    def ping(self) -> None:
        return None


class PostgresLedger:
    """The ledger table of service `service` in the Postgres database `dsn` names."""

    def __init__(self, dsn: str, service: str) -> None:
        self.dsn = dsn
        self.tool = TOOLS[service]
        self.table = sql.Identifier(LEDGER_TABLES[service])
        self._columns = sql.SQL(", ").join(sql.Identifier(name) for name in LEDGER_COLUMNS)

    def ensure(self) -> None:
        """Create the table when it does not exist."""
        columns = sql.SQL(", ").join(
            sql.SQL("{} {}").format(sql.Identifier(name), sql.SQL(kind))
            for name, kind in COLUMN_TYPES)
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} ({})").format(self.table,
                                                                              columns))

    def record(self, run_id: str, args: Mapping[str, Any],
               idempotency_key: str | None) -> Effect:
        check_run_id(run_id)
        query = sql.SQL("INSERT INTO {} (tool, args_hash, idempotency_key, run_id)"
                        " VALUES (%s, %s, %s, %s) RETURNING {}").format(self.table,
                                                                        self._columns)
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            row = conn.execute(query, (self.tool, args_hash(args), idempotency_key,
                                       run_id)).fetchone()
        if row is None:
            raise RuntimeError("the ledger INSERT returned no row")
        return Effect(*row)

    def effects(self, run_id: str, idempotency_key: str | None = None) -> list[Effect]:
        query = sql.SQL("SELECT {} FROM {} WHERE run_id = %s").format(self._columns,
                                                                      self.table)
        params: tuple[str, ...] = (run_id,)
        if idempotency_key is not None:
            query = query + sql.SQL(" AND idempotency_key = %s")
            params = (run_id, idempotency_key)
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            rows = conn.execute(query + sql.SQL(" ORDER BY effect_id"), params).fetchall()
        return [Effect(*row) for row in rows]

    def count(self, run_id: str) -> int:
        query = sql.SQL("SELECT count(*) FROM {} WHERE run_id = %s").format(self.table)
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            row = conn.execute(query, (run_id,)).fetchone()
        if row is None:
            raise RuntimeError("the ledger count returned no row")
        return int(row[0])

    def ping(self) -> None:
        with psycopg.connect(self.dsn, autocommit=True, connect_timeout=5) as conn:
            conn.execute("SELECT 1")
