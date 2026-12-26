"""The application's store on Postgres (ADR 0012, Sections 3 and 5).

The four tables are created when the application starts, with `CREATE TABLE IF NOT EXISTS`, in
the stack's one database. Every value is a bound parameter, never part of a statement's text,
so a statement Postgres logs with an error holds no value; and no statement can fail a
constraint with a user's value in it: registration inserts with `ON CONFLICT (username) DO
NOTHING` and reads the row count (Section 6).

psycopg needs libpq, which the native CI runners lack: this module imports it when it opens a
connection, never when it loads, so the module loads there as every other of `eoa.app` does
(`tests/unit/test_eoa_no_libpq.py`). Its tests are `tests/integration/test_app_accounts.py`,
which run in the image.

A transaction here runs at Postgres's default isolation, READ COMMITTED, which nothing
changes: the deletion's read of the user's runs is a statement of its own after the run lock
is held, so it sees what the lock's last holder committed (Section 2, The run lock).
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from eoa.app.store import ENDED, RUN_TABLES, Account, Entry, Run, Session
from eoa.services.contract import LEDGER_TABLES, SERVICES

if TYPE_CHECKING:
    import psycopg

CONNECT_TIMEOUT_S = 5

# The run lock (ADR 0012, Section 2): one fixed key, in the two-integer form, whose key space
# is not that of the one-`bigint` locks the tool services take for a key.
RUN_LOCK = "SELECT pg_advisory_xact_lock(20261226, 1)"

TABLES: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS app_users ("
    "user_id BIGSERIAL PRIMARY KEY, "
    "username TEXT NOT NULL UNIQUE, "
    "password_hash TEXT NOT NULL, "
    "consent_version TEXT NOT NULL, "
    "consented_at TIMESTAMPTZ NOT NULL, "
    "created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE TABLE IF NOT EXISTS app_sessions ("
    "token_hash TEXT PRIMARY KEY, "
    "user_id BIGINT NOT NULL REFERENCES app_users ON DELETE CASCADE, "
    "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
    "expires_at TIMESTAMPTZ NOT NULL)",
    "CREATE TABLE IF NOT EXISTS app_proposals ("
    "proposal_id TEXT PRIMARY KEY, "
    "user_id BIGINT NOT NULL REFERENCES app_users ON DELETE CASCADE, "
    "amount_cents INTEGER NOT NULL, "
    "recipient TEXT NOT NULL, "
    "state TEXT NOT NULL CHECK (state IN ('proposed', 'confirmed')), "
    "created_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
    "expires_at TIMESTAMPTZ NOT NULL)",
    "CREATE TABLE IF NOT EXISTS app_runs ("
    "run_id TEXT PRIMARY KEY, "
    "user_id BIGINT NOT NULL REFERENCES app_users ON DELETE CASCADE, "
    "proposal_id TEXT NOT NULL UNIQUE REFERENCES app_proposals ON DELETE CASCADE, "
    "fix TEXT NOT NULL, "
    "fault TEXT NOT NULL, "
    "status TEXT NOT NULL"
    " CHECK (status IN ('started', 'run_complete', 'run_failed', 'interrupted')), "
    "restarts INTEGER NULL, "
    "started_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
    "ended_at TIMESTAMPTZ NULL)",
)

REGISTER = (
    "INSERT INTO app_users (username, password_hash, consent_version, consented_at)"
    " VALUES (%s, %s, %s, now()) ON CONFLICT (username) DO NOTHING"
)
ACCOUNT = "SELECT user_id, password_hash FROM app_users WHERE username = %s"
ACCOUNT_OF = "SELECT user_id, password_hash FROM app_users WHERE user_id = %s"
EXPIRE_SESSIONS = "DELETE FROM app_sessions WHERE expires_at <= now()"
OPEN_SESSION = (
    "INSERT INTO app_sessions (token_hash, user_id, expires_at)"
    " VALUES (%s, %s, now() + make_interval(secs => %s::double precision))"
    " RETURNING expires_at"
)
SESSION = (
    "SELECT s.user_id, u.username, s.expires_at FROM app_sessions s"
    " JOIN app_users u ON u.user_id = s.user_id"
    " WHERE s.token_hash = %s AND s.expires_at > now()"
)
CLOSE_SESSION = "DELETE FROM app_sessions WHERE token_hash = %s"
RUNS = (
    "SELECT r.run_id, r.status, r.fix, r.fault, r.restarts, r.started_at, r.ended_at,"
    " p.amount_cents, p.recipient FROM app_runs r"
    " JOIN app_proposals p ON p.proposal_id = r.proposal_id"
    " WHERE r.user_id = %s"
)
RUNS_ORDER = " ORDER BY r.started_at, r.run_id"
ONE_RUN = " AND r.run_id = %s"
NOT_ENDED_RUNS = "SELECT run_id FROM app_runs WHERE status IN ('started', 'interrupted')"
OF_USER = " AND user_id = %s"
NOT_ENDED_ORDER = " ORDER BY started_at, run_id"
# The end is written only to a run that is not ended, so of two writers the second changes
# nothing. `clock_timestamp()` is the time this statement runs, after the evidence was read.
END_RUN = (
    "UPDATE app_runs SET status = %s, restarts = %s, ended_at = clock_timestamp()"
    " WHERE run_id = %s AND status IN ('started', 'interrupted')"
)
# Each run of the user, and whether it may be deleted: ended, and for at least the quiet
# period. `now()` is the time the deletion's transaction started, before it waited for the
# run lock, so a run ended meanwhile is never taken as quiet.
DELETABLE = (
    "SELECT run_id, status IN ('run_complete', 'run_failed') AND ended_at IS NOT NULL"
    " AND ended_at <= now() - make_interval(secs => %s::double precision)"
    " FROM app_runs WHERE user_id = %s"
)
DELETE_USER = "DELETE FROM app_users WHERE user_id = %s"
TABLE_EXISTS = "SELECT to_regclass(%s::text) IS NOT NULL"


def _delete_rows(table: str, column: str) -> str:
    """The statement that deletes a set of runs' rows of `table`, a name of `RUN_TABLES`."""
    return f"DELETE FROM {table} WHERE {column} = ANY(%s::text[])"


def _ledger_rows(table: str) -> str:
    """The statement that reads a run's rows of the ledger `table`, a name of the contract."""
    columns = "effect_id, tool, committed_at"
    return f"SELECT {columns} FROM {table} WHERE run_id = %s ORDER BY effect_id"


def _exists(conn: psycopg.Connection[tuple[Any, ...]], table: str) -> bool:
    """Whether `table` exists: a service that never started has not created its tables."""
    row = conn.execute(TABLE_EXISTS, (table,)).fetchone()
    return row is not None and bool(row[0])


class PostgresStore:
    """The application's tables in the Postgres database `dsn` names (`eoa.app.store.Store`)."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def _connect(self, *, autocommit: bool = True) -> psycopg.Connection[tuple[Any, ...]]:
        import psycopg

        return psycopg.connect(self.dsn, autocommit=autocommit, connect_timeout=CONNECT_TIMEOUT_S)

    def ensure(self) -> None:
        with self._connect() as conn:
            for statement in TABLES:
                conn.execute(statement)

    def register(self, username: str, password_hash: str, consent_version: str) -> bool:
        with self._connect() as conn:
            written = conn.execute(REGISTER, (username, password_hash, consent_version)).rowcount
        return written == 1

    def _account(self, query: str, value: str | int) -> Account | None:
        with self._connect() as conn:
            row = conn.execute(query, (value,)).fetchone()
        return None if row is None else Account(int(row[0]), str(row[1]))

    def account(self, username: str) -> Account | None:
        return self._account(ACCOUNT, username)

    def account_of(self, user_id: int) -> Account | None:
        return self._account(ACCOUNT_OF, user_id)

    def open_session(self, user_id: int, token_hash: str, lifetime_s: float) -> datetime:
        with self._connect(autocommit=False) as conn:
            conn.execute(EXPIRE_SESSIONS)
            row = conn.execute(OPEN_SESSION, (token_hash, user_id, float(lifetime_s))).fetchone()
        if row is None:
            raise RuntimeError("the session INSERT returned no row")
        expires_at: datetime = row[0]
        return expires_at

    def session(self, token_hash: str) -> Session | None:
        with self._connect() as conn:
            row = conn.execute(SESSION, (token_hash,)).fetchone()
        return None if row is None else Session(int(row[0]), str(row[1]), row[2])

    def close_session(self, token_hash: str) -> None:
        with self._connect() as conn:
            conn.execute(CLOSE_SESSION, (token_hash,))

    def runs(self, user_id: int) -> list[Run]:
        with self._connect() as conn:
            rows = conn.execute(RUNS + RUNS_ORDER, (user_id,)).fetchall()
        return [Run(*row) for row in rows]

    def run(self, user_id: int, run_id: str) -> Run | None:
        with self._connect() as conn:
            row = conn.execute(RUNS + ONE_RUN, (user_id, run_id)).fetchone()
        return None if row is None else Run(*row)

    def ledger(self, run_id: str) -> list[Entry]:
        entries: list[Entry] = []
        with self._connect() as conn:
            for service in SERVICES:
                table = LEDGER_TABLES[service]
                if not _exists(conn, table):
                    continue
                rows = conn.execute(_ledger_rows(table), (run_id,)).fetchall()
                entries.extend(Entry(service, int(row[0]), str(row[1]), row[2]) for row in rows)
        return entries

    def not_ended(self, user_id: int | None = None) -> list[str]:
        query = NOT_ENDED_RUNS + NOT_ENDED_ORDER
        params: tuple[int, ...] = ()
        if user_id is not None:
            query = NOT_ENDED_RUNS + OF_USER + NOT_ENDED_ORDER
            params = (user_id,)
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [str(row[0]) for row in rows]

    def end_run(self, run_id: str, status: str, restarts: int | None) -> bool:
        if status not in ENDED:
            raise ValueError(f"status {status!r} is not one of {ENDED}")
        with self._connect() as conn:
            written = conn.execute(END_RUN, (status, restarts, run_id)).rowcount
        return written == 1

    def delete_account(self, user_id: int, quiet_s: float) -> bool:
        """One transaction: the run lock, the refusal, the rows of the user's runs in the
        eight tables, then the user's row, which removes the sessions, the proposals and the
        runs by cascade. Either all of it is deleted or none."""
        with self._connect(autocommit=False) as conn:
            conn.execute(RUN_LOCK)
            runs = conn.execute(DELETABLE, (float(quiet_s), user_id)).fetchall()
            if not all(deletable for _, deletable in runs):
                conn.rollback()
                return False
            run_ids = [str(run_id) for run_id, _ in runs]
            if run_ids:
                # Every statement is bound to the user's own run ids, each an ended run.
                for table, column in RUN_TABLES:
                    if _exists(conn, table):
                        conn.execute(_delete_rows(table, column), (run_ids,))
            conn.execute(DELETE_USER, (user_id,))
        return True
