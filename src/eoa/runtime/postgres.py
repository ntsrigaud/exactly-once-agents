"""The runtime's Postgres: the checkpointer and the intent log (ADR 0007, Section 2).

The one runtime module that imports psycopg. psycopg needs libpq, which the native CI runners
lack, so the worker and the agent host import this module only when they reach Postgres
(`tests/unit/runtime/test_runtime_no_libpq.py`). The intent log's definition, its rows and its
in-memory store are in `eoa.effects.intents`, which loads without libpq; its SQL is here.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import Connection, sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from eoa.effects.intents import (
    INTENT_CHECK,
    INTENT_COLUMNS,
    INTENT_TABLE,
    Intent,
    IntentTransitionError,
)
from eoa.runtime.crashpoints import CrashPointSaver
from eoa.runtime.worker import holds_checkpoint

# The columns an `Intent` holds, in its fields' order.
_INTENT_FIELDS = sql.SQL("idempotency_key, run_id, tool, args_hash, state, result")


class PostgresCrashSaver(CrashPointSaver, PostgresSaver):
    """LangGraph's Postgres checkpointer with the crash points' hooks."""


def setup(dsn: str) -> None:
    """Create or migrate the checkpointer's tables: once, before any worker runs."""
    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.setup()


@contextmanager
def open_saver(dsn: str) -> Iterator[PostgresCrashSaver]:
    """The worker's checkpointer, on its own connection, as `PostgresSaver.from_conn_string`."""
    conn: Connection[DictRow]
    with Connection.connect(
        dsn, autocommit=True, prepare_threshold=0, row_factory=dict_row
    ) as conn:
        yield PostgresCrashSaver(conn)


def bounded_conninfo(dsn: str, *, connect_timeout_s: int, statement_timeout_s: float) -> str:
    """`dsn` with a bound on its connect and on each statement of its session.

    `connect_timeout` is libpq's, in whole seconds. `statement_timeout` is set by the
    connection's `options`, so the server keeps it and ends a statement that runs past it. An
    `options` of `dsn` itself is replaced: the runtime's Postgres is the launcher's, whose
    address carries none.
    """
    return make_conninfo(
        dsn,
        connect_timeout=connect_timeout_s,
        options=f"-c statement_timeout={round(statement_timeout_s * 1000)}",
    )


def thread_holds_checkpoint(
    dsn: str, run_id: str, *, connect_timeout_s: int, statement_timeout_s: float
) -> bool:
    """Whether the run's thread holds a checkpoint now: the supervisor's question at a restart.

    It is the worker's own test (`worker.holds_checkpoint`), asked of the worker's own kind of
    checkpointer, on a connection of its own that is closed before the next worker starts. The
    caller is the supervisor, between two workers, where nothing else bounds the wait: the
    connection has the two bounds of `bounded_conninfo`, and one that is reached raises
    `psycopg.OperationalError`.
    """
    bounded = bounded_conninfo(
        dsn, connect_timeout_s=connect_timeout_s, statement_timeout_s=statement_timeout_s
    )
    with open_saver(bounded) as saver:
        return holds_checkpoint(saver, run_id)


# --- the intent log ---------------------------------------------------------------------------


def intent_table_ddl() -> sql.Composed:
    """`CREATE TABLE IF NOT EXISTS effect_intents (...)`, as ADR 0007 (Section 2) states it."""
    columns = [
        sql.SQL("{} {}").format(sql.Identifier(name), sql.SQL(kind))
        for name, kind in INTENT_COLUMNS
    ]
    return sql.SQL("CREATE TABLE IF NOT EXISTS {} ({})").format(
        sql.Identifier(INTENT_TABLE), sql.SQL(", ").join([*columns, sql.SQL(INTENT_CHECK)])
    )


def ensure_intent_table(dsn: str) -> None:
    """Create the intent table when it does not exist: once, before any worker runs.

    The agent host calls it beside `setup`. A second call changes nothing, and a worker never
    creates or alters the table.
    """
    with Connection.connect(dsn, autocommit=True) as conn:
        conn.execute(intent_table_ddl())


class PostgresIntents:
    """The intent log on Postgres: each transition is one statement, committed on its own."""

    def __init__(self, conn: Connection[tuple[Any, ...]]) -> None:
        self._conn = conn
        table = sql.Identifier(INTENT_TABLE)
        # Transition 1, or nothing when the key has its row already.
        self._insert = sql.SQL(
            "INSERT INTO {} (idempotency_key, run_id, tool, args_hash, state)"
            " VALUES (%s, %s, %s, %s, 'intended')"
            " ON CONFLICT (idempotency_key) DO NOTHING RETURNING {}"
        ).format(table, _INTENT_FIELDS)
        self._select = sql.SQL("SELECT {} FROM {} WHERE idempotency_key = %s").format(
            _INTENT_FIELDS, table
        )
        # Transition 2: only an `intended` row is marked, so a committed row never changes.
        self._update = sql.SQL(
            "UPDATE {} SET state = 'committed', result = %s, committed_at = now()"
            " WHERE idempotency_key = %s AND state = 'intended'"
        ).format(table)

    def intend(self, key: str, run_id: str, tool: str, args_hash: str) -> tuple[Intent, bool]:
        written = self._conn.execute(self._insert, (key, run_id, tool, args_hash)).fetchone()
        if written is not None:
            return Intent(*written), True
        held = self._conn.execute(self._select, (key,)).fetchone()
        if held is None:
            raise RuntimeError(f"the intent log holds no row for key {key} after its insert")
        return Intent(*held), False

    def commit(self, key: str, result: Mapping[str, Any]) -> None:
        marked = self._conn.execute(self._update, (Jsonb(dict(result)), key)).rowcount
        if marked != 1:
            raise IntentTransitionError(
                f"the intent of key {key} cannot be committed: the log holds no intended row for it"
            )


@contextmanager
def open_intents(dsn: str) -> Iterator[PostgresIntents]:
    """The worker's intent log, on its own autocommit connection."""
    with Connection.connect(dsn, autocommit=True) as conn:
        yield PostgresIntents(conn)
