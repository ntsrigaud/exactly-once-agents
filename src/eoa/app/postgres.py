"""The application's store on Postgres (ADR 0012, Sections 3 and 5; ADR 0013, Section 4).

The six tables are created when the application starts, with `CREATE TABLE IF NOT EXISTS`, in
the stack's one database, so a database of the version before gets those it lacks and keeps
its rows. Every value is a bound parameter, never part of a statement's text,
so a statement Postgres logs with an error holds no value; and no statement can fail a
constraint with a user's value in it: registration inserts with `ON CONFLICT (username) DO
NOTHING` and reads the row count (Section 6).

psycopg needs libpq, which the native CI runners lack: this module imports it when it opens a
connection, never when it loads, so the module loads there as every other of `eoa.app` does
(`tests/unit/test_eoa_no_libpq.py`). Its tests are `tests/integration/test_app_accounts.py`,
`tests/integration/test_app.py`, `tests/integration/test_app_orders.py` and
`tests/integration/test_app_operations.py`, which run in the image.

A transaction here runs at Postgres's default isolation, READ COMMITTED, which nothing
changes: the deletion's read of the user's runs, and the confirmation's reads of the proposal
and of the runs, are statements of their own after the run lock is held, so each sees what the
lock's last holder committed (Section 2, The run lock).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from eoa.app.store import (
    BUSY,
    ENDED,
    MAX_NOT_ENDED,
    NOT_CONFIRMABLE,
    NOT_FOUND,
    RUN_TABLES,
    Account,
    Charge,
    Confirmed,
    ConfirmRefusedError,
    Entry,
    Fix,
    NextFault,
    Order,
    OrderLine,
    Proposal,
    Run,
    Session,
    ShopSettings,
)
from eoa.effects.intents import COMMITTED, INTENT_TABLE
from eoa.services.contract import LEDGER_TABLES, SERVICES, TOOLS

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
    # ADR 0013, Table 4. `name` and `price_cents` are copies, made when the order is made.
    "CREATE TABLE IF NOT EXISTS app_order_lines ("
    "proposal_id TEXT NOT NULL REFERENCES app_proposals ON DELETE CASCADE, "
    "position INTEGER NOT NULL, "
    "product_id TEXT NOT NULL, "
    "name TEXT NOT NULL, "
    "price_cents INTEGER NOT NULL, "
    "quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 10), "
    "PRIMARY KEY (proposal_id, position))",
    "CREATE TABLE IF NOT EXISTS app_shop_settings ("
    "user_id BIGINT PRIMARY KEY REFERENCES app_users ON DELETE CASCADE, "
    "fix TEXT NOT NULL CHECK (fix IN ('both', 'none')), "
    "next_fault TEXT NOT NULL CHECK (next_fault IN ('none', 'T3', 'T4')))",
)

REGISTER = (
    "INSERT INTO app_users (username, password_hash, consent_version, consented_at)"
    " VALUES (%s, %s, %s, now()) ON CONFLICT (username) DO NOTHING"
)
ACCOUNT = "SELECT user_id, password_hash, consent_version FROM app_users WHERE username = %s"
ACCOUNT_OF = "SELECT user_id, password_hash, consent_version FROM app_users WHERE user_id = %s"
# A login and an account's deletion can meet (#169, AC10). Two things keep the login from
# failing: the expired sessions are deleted by a statement of its own transaction that passes
# over a row another transaction holds, so a login never waits while it holds a session's row;
# and a session is inserted from the user's row, locked as a foreign key locks it, so a user
# deleted meanwhile gives no row in place of a violation. `PROPOSE` is written the same way.
EXPIRE_SESSIONS = (
    "DELETE FROM app_sessions WHERE token_hash IN ("
    "SELECT token_hash FROM app_sessions WHERE expires_at <= now() FOR UPDATE SKIP LOCKED)"
)
OPEN_SESSION = (
    "INSERT INTO app_sessions (token_hash, user_id, expires_at)"
    " SELECT %s, user_id, now() + make_interval(secs => %s::double precision)"
    " FROM app_users WHERE user_id = %s FOR KEY SHARE"
    " RETURNING expires_at"
)
SESSION = (
    "SELECT s.user_id, u.username, s.expires_at FROM app_sessions s"
    " JOIN app_users u ON u.user_id = s.user_id"
    " WHERE s.token_hash = %s AND s.expires_at > now()"
)
CLOSE_SESSION = "DELETE FROM app_sessions WHERE token_hash = %s"
EXPIRE_PROPOSALS = (
    "DELETE FROM app_proposals WHERE proposal_id IN ("
    "SELECT proposal_id FROM app_proposals WHERE user_id = %s AND state = 'proposed'"
    " AND expires_at <= now() FOR UPDATE SKIP LOCKED)"
)
PROPOSE = (
    "INSERT INTO app_proposals (proposal_id, user_id, amount_cents, recipient, state, expires_at)"
    " SELECT %s, user_id, %s::integer, %s, 'proposed',"
    " now() + make_interval(secs => %s::double precision)"
    " FROM app_users WHERE user_id = %s FOR KEY SHARE"
    " RETURNING proposal_id, amount_cents, recipient, expires_at"
)
# An order is a proposal that has lines (ADR 0013, Section 3).
ADD_LINE = (
    "INSERT INTO app_order_lines"
    " (proposal_id, position, product_id, name, price_cents, quantity)"
    " VALUES (%s, %s, %s, %s, %s, %s)"
)
# A row for each line of the user's orders, with the order and its run beside it: one statement,
# so an order is never read without its lines. The join leaves out a proposal that has none.
ORDERS = (
    "SELECT p.proposal_id, CASE WHEN p.state = 'proposed' AND p.expires_at <= now()"
    " THEN 'expired' ELSE p.state END, p.created_at, p.expires_at, p.amount_cents, p.recipient,"
    " r.run_id, r.status, r.fix, r.fault, r.restarts, r.started_at, r.ended_at,"
    " l.product_id, l.name, l.price_cents, l.quantity"
    " FROM app_proposals p JOIN app_order_lines l ON l.proposal_id = p.proposal_id"
    " LEFT JOIN app_runs r ON r.proposal_id = p.proposal_id"
    " WHERE p.user_id = %s"
)
ONE_ORDER = " AND p.proposal_id = %s"
ORDERS_ORDER = " ORDER BY p.created_at, p.proposal_id, l.position"
# The card statement: the ledger holds no amount, and each charge of an order is of its total
# (ADR 0013, Section 6).
STATEMENT = (
    "SELECT g.effect_id, p.proposal_id, p.amount_cents, g.committed_at"
    f" FROM {LEDGER_TABLES['payments']} g JOIN app_runs r ON r.run_id = g.run_id"
    " JOIN app_proposals p ON p.proposal_id = r.proposal_id"
    " WHERE p.user_id = %s AND EXISTS"
    " (SELECT 1 FROM app_order_lines l WHERE l.proposal_id = p.proposal_id)"
    " ORDER BY g.committed_at, g.effect_id"
)
# The confirmation's statements, after the run lock: each reads what the lock's last holder
# committed. `clock_timestamp()` is the time the statement runs: the transaction's `now()` is
# from before the wait for the lock, and would take a proposal that expired in it. The last
# parameter says whether an order is meant or a proposal without lines: the other is unknown.
PROPOSAL = (
    "SELECT state = 'proposed' AND expires_at > clock_timestamp() FROM app_proposals p"
    " WHERE proposal_id = %s AND user_id = %s"
    " AND (EXISTS (SELECT 1 FROM app_order_lines l WHERE l.proposal_id = p.proposal_id))"
    " = %s::boolean FOR UPDATE"
)
COUNT_NOT_ENDED = "SELECT count(*) FROM app_runs WHERE status IN ('started', 'interrupted')"
CONFIRM_PROPOSAL = (
    "UPDATE app_proposals SET state = 'confirmed' WHERE proposal_id = %s AND state = 'proposed'"
    " RETURNING amount_cents, recipient"
)
START_RUN = (
    "INSERT INTO app_runs (run_id, user_id, proposal_id, fix, fault, status)"
    " VALUES (%s, %s, %s, %s, %s, 'started')"
)
# When the agent's own record held the result of the run's payment, for its timeline. A run has
# one charge step, so at most one such intent.
CHARGE_KNOWN_AT = (
    f"SELECT min(committed_at) FROM {INTENT_TABLE}"
    f" WHERE run_id = %s AND tool = %s AND state = '{COMMITTED}'"
)
# The settings of the operations page (ADR 0013, Sections 4 and 8). No row means the default. The
# first change inserts from the user's row, as `PROPOSE` does, so an account deleted meanwhile
# gives no row and no error; a field that is not given (NULL) keeps what is stored.
SETTINGS = "SELECT fix, next_fault FROM app_shop_settings WHERE user_id = %s"
CHANGE_SETTINGS = (
    "INSERT INTO app_shop_settings AS held (user_id, fix, next_fault)"
    " SELECT user_id, COALESCE(%s::text, 'both'), COALESCE(%s::text, 'none')"
    " FROM app_users WHERE user_id = %s FOR KEY SHARE"
    " ON CONFLICT (user_id) DO UPDATE SET fix = COALESCE(%s::text, held.fix),"
    " next_fault = COALESCE(%s::text, held.next_fault)"
    " RETURNING fix, next_fault"
)
# The confirmation's own. A row that is there is held to the end of its transaction, so a change
# waits and is for the next order. Without a row nothing is held: the order gets the default, and
# a first change can be committed before the transaction ends. That one is for the next order too,
# so `USE_FAULT` runs only after `TAKE_SETTINGS` found a row. Two confirmations never meet here:
# the second waits for the run lock, and then reads what was committed meanwhile.
TAKE_SETTINGS = SETTINGS + " FOR UPDATE"
USE_FAULT = "UPDATE app_shop_settings SET next_fault = 'none' WHERE user_id = %s"
INTERRUPT_STARTED = "UPDATE app_runs SET status = 'interrupted' WHERE status = 'started'"
INTERRUPT_RUN = INTERRUPT_STARTED + " AND run_id = %s"
RUNS = (
    "SELECT r.run_id, r.status, r.fix, r.fault, r.restarts, r.started_at, r.ended_at,"
    " p.amount_cents, p.recipient, r.proposal_id FROM app_runs r"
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


def _orders(rows: list[tuple[Any, ...]]) -> list[Order]:
    """The orders that the rows of `ORDERS` hold, in their order: a row is one line."""
    found: dict[str, Order] = {}
    for row in rows:
        order_id, state, created_at, expires_at, total, recipient = row[:6]
        run_id, status, fix, fault, restarts, started_at, ended_at = row[6:13]
        order = found.get(order_id)
        if order is None:
            run = None
            if run_id is not None:
                run = Run(
                    run_id,
                    status,
                    fix,
                    fault,
                    restarts,
                    started_at,
                    ended_at,
                    amount_cents=total,
                    recipient=recipient,
                    proposal_id=order_id,
                )
            order = Order(order_id, state, created_at, expires_at, total, recipient, (), run)
        found[order_id] = replace(order, lines=(*order.lines, OrderLine(*row[13:])))
    return list(found.values())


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

    def ready(self) -> bool:
        import psycopg

        try:
            with self._connect() as conn:
                conn.execute("SELECT 1")
        except psycopg.Error:
            return False
        return True

    def register(self, username: str, password_hash: str, consent_version: str) -> bool:
        with self._connect() as conn:
            written = conn.execute(REGISTER, (username, password_hash, consent_version)).rowcount
        return written == 1

    def _account(self, query: str, value: str | int) -> Account | None:
        with self._connect() as conn:
            row = conn.execute(query, (value,)).fetchone()
        return None if row is None else Account(int(row[0]), str(row[1]), str(row[2]))

    def account(self, username: str) -> Account | None:
        return self._account(ACCOUNT, username)

    def account_of(self, user_id: int) -> Account | None:
        return self._account(ACCOUNT_OF, user_id)

    def open_session(self, user_id: int, token_hash: str, lifetime_s: float) -> datetime | None:
        # Each statement is a transaction of its own (autocommit): see `EXPIRE_SESSIONS`.
        with self._connect() as conn:
            conn.execute(EXPIRE_SESSIONS)
            row = conn.execute(OPEN_SESSION, (token_hash, float(lifetime_s), user_id)).fetchone()
        if row is None:
            return None
        expires_at: datetime = row[0]
        return expires_at

    def session(self, token_hash: str) -> Session | None:
        with self._connect() as conn:
            row = conn.execute(SESSION, (token_hash,)).fetchone()
        return None if row is None else Session(int(row[0]), str(row[1]), row[2])

    def close_session(self, token_hash: str) -> None:
        with self._connect() as conn:
            conn.execute(CLOSE_SESSION, (token_hash,))

    def propose(
        self,
        user_id: int,
        proposal_id: str,
        amount_cents: int,
        recipient: str,
        lifetime_s: float,
    ) -> Proposal | None:
        values = (proposal_id, amount_cents, recipient, float(lifetime_s), user_id)
        with self._connect() as conn:
            conn.execute(EXPIRE_PROPOSALS, (user_id,))
            row = conn.execute(PROPOSE, values).fetchone()
        return None if row is None else Proposal(str(row[0]), int(row[1]), str(row[2]), row[3])

    def make_order(
        self,
        user_id: int,
        order_id: str,
        lines: Sequence[OrderLine],
        recipient: str,
        lifetime_s: float,
    ) -> Order | None:
        """The expired proposals go in a transaction of their own, committed before the one that
        writes the order and its lines. In one transaction, the new order could wait for the
        user's row, held by the deletion of the account, while it holds the expired ones that
        this deletion needs (ADR 0013, Section 4)."""
        total = sum(line.line_cents for line in lines)
        values = (order_id, total, recipient, float(lifetime_s), user_id)
        with self._connect() as conn:
            conn.execute(EXPIRE_PROPOSALS, (user_id,))
            with conn.transaction():
                if conn.execute(PROPOSE, values).fetchone() is None:
                    return None
                for position, line in enumerate(lines, start=1):
                    conn.execute(
                        ADD_LINE,
                        (
                            order_id,
                            position,
                            line.product_id,
                            line.name,
                            line.price_cents,
                            line.quantity,
                        ),
                    )
                # Read back, so that what is shown is what is stored.
                rows = conn.execute(ORDERS + ONE_ORDER + ORDERS_ORDER, (user_id, order_id))
                (order,) = _orders(rows.fetchall())
        return order

    def orders(self, user_id: int) -> list[Order]:
        with self._connect() as conn:
            return _orders(conn.execute(ORDERS + ORDERS_ORDER, (user_id,)).fetchall())

    def order(self, user_id: int, order_id: str) -> Order | None:
        query = ORDERS + ONE_ORDER + ORDERS_ORDER
        with self._connect() as conn:
            found = _orders(conn.execute(query, (user_id, order_id)).fetchall())
        return found[0] if found else None

    def statement(self, user_id: int) -> list[Charge]:
        with self._connect() as conn:
            if not _exists(conn, LEDGER_TABLES["payments"]):
                return []
            rows = conn.execute(STATEMENT, (user_id,)).fetchall()
        return [Charge(*row) for row in rows]

    def settings(self, user_id: int) -> ShopSettings:
        with self._connect() as conn:
            row = conn.execute(SETTINGS, (user_id,)).fetchone()
        return ShopSettings() if row is None else ShopSettings(*row)

    def change_settings(
        self, user_id: int, fix: Fix | None, next_fault: NextFault | None
    ) -> ShopSettings | None:
        values = (fix, next_fault, user_id, fix, next_fault)
        with self._connect() as conn:
            row = conn.execute(CHANGE_SETTINGS, values).fetchone()
        return None if row is None else ShopSettings(*row)

    def confirm(
        self, user_id: int, proposal_id: str, run_id: str, *, order: bool = False
    ) -> Confirmed:
        """One transaction under the run lock (ADR 0012, Section 2): the proposal is read, the
        runs that are not ended are counted, the user's settings are taken, and the proposal, its
        run and the failure that is used up are written together (ADR 0013, Section 8). A refusal
        leaves the block by its exception, which rolls the transaction back; and
        `app_runs.proposal_id` is unique, so not even a mistake here could start two runs."""
        with self._connect(autocommit=False) as conn:
            conn.execute(RUN_LOCK)
            row = conn.execute(PROPOSAL, (proposal_id, user_id, order)).fetchone()
            if row is None:
                raise ConfirmRefusedError(NOT_FOUND)
            if not row[0]:
                raise ConfirmRefusedError(NOT_CONFIRMABLE)
            counted = conn.execute(COUNT_NOT_ENDED).fetchone()
            if counted is None or int(counted[0]) >= MAX_NOT_ENDED:
                raise ConfirmRefusedError(BUSY)
            held = conn.execute(CONFIRM_PROPOSAL, (proposal_id,)).fetchone()
            if held is None:
                raise ConfirmRefusedError(NOT_CONFIRMABLE)
            found = conn.execute(TAKE_SETTINGS, (user_id,)).fetchone()
            chosen = ShopSettings() if found is None else ShopSettings(*found)
            conn.execute(START_RUN, (run_id, user_id, proposal_id, chosen.fix, chosen.next_fault))
            if found is not None:
                conn.execute(USE_FAULT, (user_id,))
        return Confirmed(int(held[0]), str(held[1]), chosen.fix, chosen.next_fault)

    def interrupt(self, run_id: str) -> bool:
        with self._connect() as conn:
            return conn.execute(INTERRUPT_RUN, (run_id,)).rowcount == 1

    def interrupt_started(self) -> int:
        with self._connect() as conn:
            return conn.execute(INTERRUPT_STARTED).rowcount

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

    def charge_known_at(self, run_id: str) -> datetime | None:
        with self._connect() as conn:
            if not _exists(conn, INTENT_TABLE):
                return None
            row = conn.execute(CHARGE_KNOWN_AT, (run_id, TOOLS["payments"])).fetchone()
        return None if row is None else row[0]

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
        eight tables, then the user's row, which removes the sessions, the proposals with their
        lines and the runs by cascade. Either all of it is deleted or none."""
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
