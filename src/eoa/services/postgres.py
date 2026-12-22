"""The ledger of a tool service on Postgres (ADR 0005): the one module that imports psycopg.

psycopg loads the image's libpq, which the native CI runners lack (ticket 2.4): every other
module of `eoa.services` loads without it, so the unit tests run there, and this module is
imported only when a service serves or an in-process helper writes the ledger. Its tests are
`tests/integration/test_services.py`, which run in the image.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import psycopg
from psycopg import sql

from eoa.services.contract import LEDGER_COLUMNS, LEDGER_TABLES, TOOLS, check_run_id
from eoa.services.ledger import COLUMN_TYPES, Effect, args_hash

CONNECT_TIMEOUT_S = 5


class PostgresLedger:
    """The ledger table of service `service` in the Postgres database `dsn` names."""

    def __init__(self, dsn: str, service: str) -> None:
        self.dsn = dsn
        self.tool = TOOLS[service]
        self.table = sql.Identifier(LEDGER_TABLES[service])
        self._columns = sql.SQL(", ").join(sql.Identifier(name) for name in LEDGER_COLUMNS)

    def _connect(self) -> psycopg.Connection[tuple[Any, ...]]:
        return psycopg.connect(self.dsn, autocommit=True, connect_timeout=CONNECT_TIMEOUT_S)

    def ensure(self) -> None:
        """Create the table when it does not exist."""
        columns = sql.SQL(", ").join(
            sql.SQL("{} {}").format(sql.Identifier(name), sql.SQL(kind))
            for name, kind in COLUMN_TYPES)
        with self._connect() as conn:
            conn.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} ({})").format(self.table,
                                                                              columns))

    def record(self, run_id: str, args: Mapping[str, Any],
               idempotency_key: str | None) -> Effect:
        check_run_id(run_id)
        query = sql.SQL("INSERT INTO {} (tool, args_hash, idempotency_key, run_id)"
                        " VALUES (%s, %s, %s, %s) RETURNING {}").format(self.table,
                                                                        self._columns)
        with self._connect() as conn:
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
        with self._connect() as conn:
            rows = conn.execute(query + sql.SQL(" ORDER BY effect_id"), params).fetchall()
        return [Effect(*row) for row in rows]

    def count(self, run_id: str) -> int:
        query = sql.SQL("SELECT count(*) FROM {} WHERE run_id = %s").format(self.table)
        with self._connect() as conn:
            row = conn.execute(query, (run_id,)).fetchone()
        if row is None:
            raise RuntimeError("the ledger count returned no row")
        return int(row[0])

    def ping(self) -> None:
        with self._connect() as conn:
            conn.execute("SELECT 1")
