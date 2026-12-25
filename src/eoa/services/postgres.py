"""The ledger of a tool service on Postgres (ADR 0005): the one module that imports psycopg.

psycopg loads the image's libpq, which the native CI runners lack (ticket 2.4): every other
module of `eoa.services` loads without it, so the unit tests run there, and this module is
imported only when a service serves or an in-process helper writes the ledger. Its tests are
`tests/integration/test_services.py` and `tests/integration/test_dedup.py`, which run in the
image.

It also holds the SQL of server dedup (ADR 0007, Section 4): the service's dedup table, created
beside its ledger table, and `PostgresTransaction`, the one transaction in which a keyed call
takes its key's advisory lock and writes the ledger row and the dedup row. The steps that use
it are `eoa.services.dedup.perform`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg import sql

from eoa.services import dedup
from eoa.services.contract import LEDGER_COLUMNS, LEDGER_TABLES, TOOLS, check_run_id
from eoa.services.ledger import COLUMN_TYPES, Effect, LockTimeoutError, StoredReply, args_hash

CONNECT_TIMEOUT_S = 5


class PostgresLedger:
    """The ledger table of service `service` in the Postgres database `dsn` names."""

    def __init__(self, dsn: str, service: str) -> None:
        self.dsn = dsn
        self.tool = TOOLS[service]
        self.table = sql.Identifier(LEDGER_TABLES[service])
        self.dedup_table_name = dedup.DEDUP_TABLES[service]
        self.dedup_table = sql.Identifier(self.dedup_table_name)
        self._columns = sql.SQL(", ").join(sql.Identifier(name) for name in LEDGER_COLUMNS)
        self.insert_query = sql.SQL(
            "INSERT INTO {} (tool, args_hash, idempotency_key, run_id)"
            " VALUES (%s, %s, %s, %s) RETURNING {}"
        ).format(self.table, self._columns)
        self.count_query = sql.SQL("SELECT count(*) FROM {} WHERE run_id = %s").format(self.table)

    def _connect(self) -> psycopg.Connection[tuple[Any, ...]]:
        return psycopg.connect(self.dsn, autocommit=True, connect_timeout=CONNECT_TIMEOUT_S)

    def ensure(self) -> None:
        """Create the ledger table and the dedup table when they do not exist."""
        tables = ((self.table, COLUMN_TYPES), (self.dedup_table, dedup.COLUMN_TYPES))
        with self._connect() as conn:
            for table, types in tables:
                columns = sql.SQL(", ").join(
                    sql.SQL("{} {}").format(sql.Identifier(name), sql.SQL(kind))
                    for name, kind in types
                )
                conn.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} ({})").format(table, columns))

    def record(self, run_id: str, args: Mapping[str, Any], idempotency_key: str | None) -> Effect:
        check_run_id(run_id)
        with self._connect() as conn:
            row = conn.execute(
                self.insert_query, (self.tool, args_hash(args), idempotency_key, run_id)
            ).fetchone()
        if row is None:
            raise RuntimeError("the ledger INSERT returned no row")
        return Effect(*row)

    def effects(self, run_id: str, idempotency_key: str | None = None) -> list[Effect]:
        query = sql.SQL("SELECT {} FROM {} WHERE run_id = %s").format(self._columns, self.table)
        params: tuple[str, ...] = (run_id,)
        if idempotency_key is not None:
            query = query + sql.SQL(" AND idempotency_key = %s")
            params = (run_id, idempotency_key)
        with self._connect() as conn:
            rows = conn.execute(query + sql.SQL(" ORDER BY effect_id"), params).fetchall()
        return [Effect(*row) for row in rows]

    def count(self, run_id: str) -> int:
        with self._connect() as conn:
            row = conn.execute(self.count_query, (run_id,)).fetchone()
        if row is None:
            raise RuntimeError("the ledger count returned no row")
        return int(row[0])

    def ping(self) -> None:
        with self._connect() as conn:
            conn.execute("SELECT 1")

    @contextmanager
    def transaction(self, lock_wait_s: float) -> Iterator[PostgresTransaction]:
        """One connection and one transaction at Postgres's default isolation, READ COMMITTED.

        `lock_timeout` is set for the transaction alone (`SET LOCAL`), before anything takes a
        lock. The transaction commits when the block ends and rolls back when it raises; a
        failed commit is raised, so nothing is answered as done that Postgres did not confirm.
        """
        milliseconds = round(lock_wait_s * 1000)
        if milliseconds < 1:
            # Postgres reads a lock_timeout of 0 as no timeout at all.
            raise ValueError(f"lock_wait_s {lock_wait_s!r} must be at least one millisecond")
        conn = psycopg.connect(self.dsn, connect_timeout=CONNECT_TIMEOUT_S)
        try:
            conn.execute(sql.SQL("SET LOCAL lock_timeout = {}").format(sql.Literal(milliseconds)))
            try:
                yield PostgresTransaction(self, conn)
            except BaseException:
                conn.rollback()
                raise
            conn.commit()
        finally:
            conn.close()


class PostgresTransaction:
    """A transaction of a `PostgresLedger` on its one connection (ADR 0007, Section 4)."""

    def __init__(self, ledger: PostgresLedger, conn: psycopg.Connection[tuple[Any, ...]]) -> None:
        self.ledger = ledger
        self.conn = conn
        self._stored = sql.SQL(", ").join(sql.Identifier(name) for name in dedup.STORED_COLUMNS)

    def lock(self, idempotency_key: str) -> None:
        """Take the key's transaction-level advisory lock, released when the transaction ends."""
        key_id = dedup.lock_id(self.ledger.dedup_table_name, idempotency_key)
        try:
            self.conn.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (key_id,))
        except psycopg.errors.LockNotAvailable as error:
            # SQLSTATE 55P03: `lock_timeout` ended the wait. The transaction is aborted.
            raise LockTimeoutError(f"key {idempotency_key!r} is locked") from error

    def stored(self, idempotency_key: str) -> StoredReply | None:
        # A statement of its own, after the lock: it sees what the lock's last holder committed.
        query = sql.SQL("SELECT {} FROM {} WHERE idempotency_key = %s").format(
            self._stored, self.ledger.dedup_table
        )
        row = self.conn.execute(query, (idempotency_key,)).fetchone()
        return None if row is None else StoredReply(*row)

    def record(self, run_id: str, args: Mapping[str, Any], idempotency_key: str | None) -> Effect:
        check_run_id(run_id)
        row = self.conn.execute(
            self.ledger.insert_query, (self.ledger.tool, args_hash(args), idempotency_key, run_id)
        ).fetchone()
        if row is None:
            raise RuntimeError("the ledger INSERT returned no row")
        return Effect(*row)

    def store(self, reply: StoredReply) -> None:
        query = sql.SQL("INSERT INTO {} ({}) VALUES (%s, %s, %s, %s, %s)").format(
            self.ledger.dedup_table, self._stored
        )
        self.conn.execute(
            query,
            (reply.idempotency_key, reply.run_id, reply.args_hash, reply.effect_id, reply.reply),
        )

    def count(self, run_id: str) -> int:
        row = self.conn.execute(self.ledger.count_query, (run_id,)).fetchone()
        if row is None:
            raise RuntimeError("the ledger count returned no row")
        return int(row[0])
