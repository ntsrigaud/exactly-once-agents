"""What the web application keeps, and where (ADR 0012, Sections 3 and 5; ADR 0013, Section 4).

`Store` is the operations the routes need on the application's six tables, `app_users`,
`app_sessions`, `app_proposals`, `app_order_lines`, `app_runs` and `app_shop_settings`, and on
the eight tables that hold something of a run (`RUN_TABLES`), of which it only reads and deletes
rows. An order of the shop is a proposal that has lines.
`eoa.app.postgres.PostgresStore` is the application's store;
`MemoryStore` holds the same rows in memory for the unit tests, as `MemoryLedger` does for a
tool service. This module imports no psycopg, so it loads where libpq is absent.
"""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from eoa.effects.intents import INTENT_TABLE
from eoa.services.contract import LEDGER_TABLES, SERVICES, TOOLS
from eoa.services.dedup import DEDUP_TABLES

# A run's states in `app_runs` (ADR 0012, Section 2). A run is ended in the last two, and not
# ended, "in flight", in the first two.
NOT_ENDED = ("started", "interrupted")
ENDED = ("run_complete", "run_failed")
STATES = (*NOT_ENDED, *ENDED)

# How many runs of all users may be not ended at once: the agent host runs 4 (`EOA_AGENT_HOST_RUNS`,
# which the application's stack does not set). A confirmation above it is refused.
MAX_NOT_ENDED = 4

# The values of the settings, the default first (ADR 0013, Section 8): `both` is the fix on; `T4`
# is a crash of the agent just after the payment, `T3` a lost reply of the payment. The rest of
# the experiment's matrix is not offered.
Fix = Literal["both", "none"]
NextFault = Literal["none", "T3", "T4"]

# Why a confirmation is refused (`ConfirmRefusedError`), each also the code the route answers.
NOT_FOUND = "not_found"
NOT_CONFIRMABLE = "not_confirmable"
BUSY = "busy"

# The eight tables of the services, the intent log and the checkpointer, each with the column
# that names the run: what the deletion of an account removes for every run of the user.
RUN_TABLES: tuple[tuple[str, str], ...] = (
    *((LEDGER_TABLES[name], "run_id") for name in SERVICES),
    *((DEDUP_TABLES[name], "run_id") for name in SERVICES),
    (INTENT_TABLE, "run_id"),
    ("checkpoints", "thread_id"),
    ("checkpoint_blobs", "thread_id"),
    ("checkpoint_writes", "thread_id"),
)


@dataclass(frozen=True)
class Account:
    """What a login or a deletion verifies a password against, and the consent agreed to."""

    user_id: int
    password_hash: str
    consent_version: str


@dataclass(frozen=True)
class Session:
    """A session that is known and has not expired, with the user it names."""

    user_id: int
    username: str
    expires_at: datetime


@dataclass(frozen=True)
class Proposal:
    """What the user is shown and may confirm: read back from the row that was written."""

    proposal_id: str
    amount_cents: int
    recipient: str
    expires_at: datetime


@dataclass(frozen=True)
class ShopSettings:
    """The user's choices on the operations page (ADR 0013, Section 8); the default is what holds
    for a user who has no row."""

    fix: Fix = "both"
    next_fault: NextFault = "none"


@dataclass(frozen=True)
class Confirmed:
    """What the one run of a confirmed proposal is given: the proposal's amount and recipient,
    and the fix and the failure of the user's settings."""

    amount_cents: int
    recipient: str
    fix: Fix
    fault: NextFault


class ConfirmRefusedError(Exception):
    """A confirmation that changed nothing: `code` is `not_found`, `not_confirmable` or `busy`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Run:
    """One row of `app_runs`, with the amount and the recipient of its confirmed proposal.

    `proposal_id` tells the page which of its confirmations started the run, also when the
    confirmation's own answer was lost."""

    run_id: str
    status: str
    fix: str
    fault: str
    restarts: int | None
    started_at: datetime
    ended_at: datetime | None
    amount_cents: int
    recipient: str
    proposal_id: str


@dataclass(frozen=True)
class Entry:
    """One ledger row of a run, as the page shows it: no hash and no key."""

    service: str
    effect_id: int
    tool: str
    committed_at: datetime


@dataclass(frozen=True)
class OrderLine:
    """One line of an order, with the name and the price of one at the time it was made."""

    product_id: str
    name: str
    price_cents: int
    quantity: int

    @property
    def line_cents(self) -> int:
        return self.price_cents * self.quantity


@dataclass(frozen=True)
class Order:
    """A proposal with its lines, and its run once it is confirmed.

    `state` is `proposed`, `expired` (not confirmed in time) or `confirmed`."""

    order_id: str
    state: str
    created_at: datetime
    expires_at: datetime
    total_cents: int
    recipient: str
    lines: tuple[OrderLine, ...]
    run: Run | None


@dataclass(frozen=True)
class Charge:
    """One row of the payments ledger that belongs to an order, with the order's total."""

    effect_id: int
    order_id: str
    amount_cents: int
    charged_at: datetime


class Store(Protocol):
    """The application's operations on its tables. Every value is a bound parameter."""

    def ensure(self) -> None:
        """Create the application's tables that do not exist."""
        ...

    def ready(self) -> bool:
        """Whether the store answers."""
        ...

    def register(self, username: str, password_hash: str, consent_version: str) -> bool:
        """Write the account with its consent; `False`, and nothing written, when the
        username is taken. It never raises for a taken username."""
        ...

    def account(self, username: str) -> Account | None: ...

    def account_of(self, user_id: int) -> Account | None: ...

    def open_session(self, user_id: int, token_hash: str, lifetime_s: float) -> datetime | None:
        """Delete the expired sessions, write this one, and return when it expires; `None`, and
        nothing written, when the account was deleted meanwhile."""
        ...

    def session(self, token_hash: str) -> Session | None:
        """The session of `token_hash`; `None` when it is unknown or has expired."""
        ...

    def close_session(self, token_hash: str) -> None: ...

    def propose(
        self,
        user_id: int,
        proposal_id: str,
        amount_cents: int,
        recipient: str,
        lifetime_s: float,
    ) -> Proposal | None:
        """Delete the user's expired proposals that no run was started from, write this one as
        `proposed`, and return it as the row holds it; `None`, and nothing written, when the
        account was deleted meanwhile."""
        ...

    def make_order(
        self,
        user_id: int,
        order_id: str,
        lines: Sequence[OrderLine],
        recipient: str,
        lifetime_s: float,
    ) -> Order | None:
        """As `propose`, for the total of `lines`, with the lines written in one step with the
        proposal: the order as it is stored, or `None`, and nothing written, when the account
        was deleted meanwhile. Expired orders are deleted with their lines, before that step."""
        ...

    def orders(self, user_id: int) -> list[Order]:
        """The user's proposals that have lines, oldest first, and no other user's."""
        ...

    def order(self, user_id: int, order_id: str) -> Order | None:
        """The order, when it is the user's and has lines; `None` otherwise."""
        ...

    def statement(self, user_id: int) -> list[Charge]:
        """The rows of the payments ledger for the runs of the user's orders, oldest first."""
        ...

    def settings(self, user_id: int) -> ShopSettings:
        """The user's settings, or the default when none are stored."""
        ...

    def change_settings(
        self, user_id: int, fix: Fix | None, next_fault: NextFault | None
    ) -> ShopSettings | None:
        """Store what is given, leave what is `None` as it is, and return the settings as they
        are stored; `None`, and nothing written, when the account was deleted meanwhile."""
        ...

    def confirm(
        self, user_id: int, proposal_id: str, run_id: str, *, order: bool = False
    ) -> Confirmed:
        """Mark the user's proposal `confirmed` and write its run as `started`, with the fix and
        the failure of the user's settings, and set that failure back to `none`, in one step
        that no other confirmation and no deletion can interleave with. Return what the run is
        given.

        A `ConfirmRefusedError`, and nothing written, when the proposal is unknown, another
        user's or, by `order`, an order where none is meant or the reverse (`not_found`), is not
        `proposed` any more or has expired (`not_confirmable`), or when `MAX_NOT_ENDED` runs of
        all users are not ended (`busy`).
        """
        ...

    def interrupt(self, run_id: str) -> bool:
        """Mark a run `interrupted` when it is `started`; `True` when this call wrote it."""
        ...

    def interrupt_started(self) -> int:
        """Mark every run that is `started` `interrupted`, as the application starts: the wait
        for its answer ended with the process before. How many it wrote."""
        ...

    def runs(self, user_id: int) -> list[Run]:
        """The user's runs, oldest first, and no other user's."""
        ...

    def run(self, user_id: int, run_id: str) -> Run | None:
        """The run, when it is the user's; `None` for another user's as for one unknown."""
        ...

    def ledger(self, run_id: str) -> list[Entry]:
        """The run's ledger entries, payments first, each service's oldest first.

        It takes no user: its caller has read the run with its user first (`run`)."""
        ...

    def charge_known_at(self, run_id: str) -> datetime | None:
        """When the intent of the run's charge was committed: from then on the agent's own
        record holds the payment's result. `None` when there is none or it is still `intended`.

        Of the user it is as `ledger`."""
        ...

    def not_ended(self, user_id: int | None = None) -> list[str]:
        """The ids of the runs that are `started` or `interrupted`: the user's, or with
        `None` those of every user."""
        ...

    def end_run(self, run_id: str, status: str, restarts: int | None) -> bool:
        """Write the run's end, `run_complete` or `run_failed`, with the time it is recorded.

        Only a run that is not ended is written, so of two writers the second changes
        nothing; `True` when this call wrote it. It takes no user: its callers hold the id of a
        run they started themselves, one `not_ended` named, or one read with its user.
        """
        ...

    def delete_account(self, user_id: int, quiet_s: float) -> bool:
        """Delete the account with everything stored for its runs, in one transaction.

        `False`, and nothing deleted, when a run of the user is not ended or ended less than
        `quiet_s` seconds ago.
        """
        ...


@dataclass(frozen=True)
class _User:
    user_id: int
    username: str
    password_hash: str
    consent_version: str
    consented_at: datetime


@dataclass(frozen=True)
class _Proposal:
    user_id: int
    amount_cents: int
    recipient: str
    state: str
    created_at: datetime
    expires_at: datetime


def _now() -> datetime:
    return datetime.now(UTC)


class MemoryStore:
    """A store held in memory, for the unit tests.

    `clock` is its time, which a test moves. The rows are public, so a test reads what was
    stored and seeds what other parts write: `add_run`, `add_entry`, `add_intent`, `add_row`.
    """

    def __init__(self, clock: Callable[[], datetime] = _now) -> None:
        self.clock = clock
        self.users: dict[int, _User] = {}
        self.sessions: dict[str, tuple[int, datetime]] = {}
        self.proposals: dict[str, _Proposal] = {}
        self.order_lines: dict[str, tuple[OrderLine, ...]] = {}
        self.run_rows: dict[str, tuple[int, Run]] = {}
        self.shop_settings: dict[int, ShopSettings] = {}
        self.entries: list[tuple[str, Entry]] = []
        # When the intent of each run's charge was committed, for those that have one.
        self.intents: dict[str, datetime] = {}
        # The eight tables of `RUN_TABLES`: each row as the run it belongs to and its text.
        self.rows: dict[str, list[tuple[str, str]]] = {table: [] for table, _ in RUN_TABLES}
        self._ids = itertools.count(1)
        self._lock = threading.RLock()

    def ensure(self) -> None:
        return None

    def ready(self) -> bool:
        return True

    def register(self, username: str, password_hash: str, consent_version: str) -> bool:
        with self._lock:
            if any(user.username == username for user in self.users.values()):
                return False
            user_id = next(self._ids)
            self.users[user_id] = _User(
                user_id, username, password_hash, consent_version, self.clock()
            )
            return True

    def account(self, username: str) -> Account | None:
        with self._lock:
            for user in self.users.values():
                if user.username == username:
                    return self.account_of(user.user_id)
            return None

    def account_of(self, user_id: int) -> Account | None:
        with self._lock:
            user = self.users.get(user_id)
            if user is None:
                return None
            return Account(user.user_id, user.password_hash, user.consent_version)

    def open_session(self, user_id: int, token_hash: str, lifetime_s: float) -> datetime | None:
        with self._lock:
            if user_id not in self.users:
                return None
            now = self.clock()
            self.sessions = {
                key: (owner, expires)
                for key, (owner, expires) in self.sessions.items()
                if expires > now
            }
            expires_at = now + timedelta(seconds=lifetime_s)
            self.sessions[token_hash] = (user_id, expires_at)
            return expires_at

    def session(self, token_hash: str) -> Session | None:
        with self._lock:
            held = self.sessions.get(token_hash)
            if held is None or held[1] <= self.clock():
                return None
            return Session(held[0], self.users[held[0]].username, held[1])

    def close_session(self, token_hash: str) -> None:
        with self._lock:
            self.sessions.pop(token_hash, None)

    def propose(
        self,
        user_id: int,
        proposal_id: str,
        amount_cents: int,
        recipient: str,
        lifetime_s: float,
    ) -> Proposal | None:
        with self._lock:
            if user_id not in self.users:
                return None
            now = self.clock()
            self.proposals = {
                key: held
                for key, held in self.proposals.items()
                if held.user_id != user_id or held.state != "proposed" or held.expires_at > now
            }
            self._cascade()
            expires_at = now + timedelta(seconds=lifetime_s)
            self.proposals[proposal_id] = _Proposal(
                user_id, amount_cents, recipient, "proposed", now, expires_at
            )
            return Proposal(proposal_id, amount_cents, recipient, expires_at)

    def _cascade(self) -> None:
        """The lines go with their proposal, as by the foreign key."""
        self.order_lines = {
            key: lines for key, lines in self.order_lines.items() if key in self.proposals
        }

    def make_order(
        self,
        user_id: int,
        order_id: str,
        lines: Sequence[OrderLine],
        recipient: str,
        lifetime_s: float,
    ) -> Order | None:
        with self._lock:
            total = sum(line.line_cents for line in lines)
            if self.propose(user_id, order_id, total, recipient, lifetime_s) is None:
                return None
            self.order_lines[order_id] = tuple(lines)
            return self.order(user_id, order_id)

    def orders(self, user_id: int) -> list[Order]:
        with self._lock:
            now = self.clock()
            runs = {run.proposal_id: run for _, run in self.run_rows.values()}
            mine = [
                Order(
                    key,
                    "expired"
                    if held.state == "proposed" and held.expires_at <= now
                    else held.state,
                    held.created_at,
                    held.expires_at,
                    held.amount_cents,
                    held.recipient,
                    self.order_lines[key],
                    runs.get(key),
                )
                for key, held in self.proposals.items()
                if held.user_id == user_id and key in self.order_lines
            ]
        return sorted(mine, key=lambda order: (order.created_at, order.order_id))

    def order(self, user_id: int, order_id: str) -> Order | None:
        found = [order for order in self.orders(user_id) if order.order_id == order_id]
        return found[0] if found else None

    def statement(self, user_id: int) -> list[Charge]:
        with self._lock:
            paid = {order.run.run_id: order for order in self.orders(user_id) if order.run}
            charges = [
                Charge(
                    entry.effect_id,
                    paid[run_id].order_id,
                    paid[run_id].total_cents,
                    entry.committed_at,
                )
                for run_id, entry in self.entries
                if entry.service == "payments" and run_id in paid
            ]
        return sorted(charges, key=lambda charge: (charge.charged_at, charge.effect_id))

    def settings(self, user_id: int) -> ShopSettings:
        with self._lock:
            return self.shop_settings.get(user_id, ShopSettings())

    def change_settings(
        self, user_id: int, fix: Fix | None, next_fault: NextFault | None
    ) -> ShopSettings | None:
        with self._lock:
            if user_id not in self.users:
                return None
            held = self.settings(user_id)
            changed = ShopSettings(
                held.fix if fix is None else fix,
                held.next_fault if next_fault is None else next_fault,
            )
            self.shop_settings[user_id] = changed
            return changed

    def confirm(
        self, user_id: int, proposal_id: str, run_id: str, *, order: bool = False
    ) -> Confirmed:
        with self._lock:
            now = self.clock()
            held = self.proposals.get(proposal_id)
            if held is None or held.user_id != user_id:
                raise ConfirmRefusedError(NOT_FOUND)
            if (proposal_id in self.order_lines) is not order:
                raise ConfirmRefusedError(NOT_FOUND)
            if held.state != "proposed" or held.expires_at <= now:
                raise ConfirmRefusedError(NOT_CONFIRMABLE)
            if len(self.not_ended()) >= MAX_NOT_ENDED:
                raise ConfirmRefusedError(BUSY)
            self.proposals[proposal_id] = replace(held, state="confirmed")
            chosen = self.settings(user_id)
            if user_id in self.shop_settings:
                self.shop_settings[user_id] = replace(chosen, next_fault="none")
            run = Run(
                run_id,
                "started",
                chosen.fix,
                chosen.next_fault,
                restarts=None,
                started_at=now,
                ended_at=None,
                amount_cents=held.amount_cents,
                recipient=held.recipient,
                proposal_id=proposal_id,
            )
            self.run_rows[run_id] = (user_id, run)
            return Confirmed(held.amount_cents, held.recipient, chosen.fix, chosen.next_fault)

    def interrupt(self, run_id: str) -> bool:
        with self._lock:
            held = self.run_rows.get(run_id)
            if held is None or held[1].status != "started":
                return False
            self.run_rows[run_id] = (held[0], replace(held[1], status="interrupted"))
            return True

    def interrupt_started(self) -> int:
        with self._lock:
            return sum(self.interrupt(run_id) for run_id in self.not_ended())

    def runs(self, user_id: int) -> list[Run]:
        with self._lock:
            mine = [run for owner, run in self.run_rows.values() if owner == user_id]
        return sorted(mine, key=lambda run: (run.started_at, run.run_id))

    def run(self, user_id: int, run_id: str) -> Run | None:
        with self._lock:
            held = self.run_rows.get(run_id)
            return held[1] if held is not None and held[0] == user_id else None

    def ledger(self, run_id: str) -> list[Entry]:
        with self._lock:
            mine = [entry for owner, entry in self.entries if owner == run_id]
        return sorted(mine, key=lambda entry: (SERVICES.index(entry.service), entry.effect_id))

    def charge_known_at(self, run_id: str) -> datetime | None:
        with self._lock:
            return self.intents.get(run_id)

    def not_ended(self, user_id: int | None = None) -> list[str]:
        with self._lock:
            return [
                run.run_id
                for owner, run in self.run_rows.values()
                if run.status in NOT_ENDED and user_id in (None, owner)
            ]

    def end_run(self, run_id: str, status: str, restarts: int | None) -> bool:
        if status not in ENDED:
            raise ValueError(f"status {status!r} is not one of {ENDED}")
        with self._lock:
            held = self.run_rows.get(run_id)
            if held is None or held[1].status not in NOT_ENDED:
                return False
            ended = replace(held[1], status=status, restarts=restarts, ended_at=self.clock())
            self.run_rows[run_id] = (held[0], ended)
            return True

    def delete_account(self, user_id: int, quiet_s: float) -> bool:
        with self._lock:
            mine = [run for owner, run in self.run_rows.values() if owner == user_id]
            quiet_since = self.clock() - timedelta(seconds=quiet_s)
            for run in mine:
                if run.status not in ENDED or run.ended_at is None or run.ended_at > quiet_since:
                    return False
            gone = {run.run_id for run in mine}
            for table, kept in self.rows.items():
                self.rows[table] = [row for row in kept if row[0] not in gone]
            self.entries = [held for held in self.entries if held[0] not in gone]
            self.intents = {key: at for key, at in self.intents.items() if key not in gone}
            self.run_rows = {key: held for key, held in self.run_rows.items() if key not in gone}
            self.proposals = {
                key: held for key, held in self.proposals.items() if held.user_id != user_id
            }
            self._cascade()
            self.sessions = {key: held for key, held in self.sessions.items() if held[0] != user_id}
            self.shop_settings.pop(user_id, None)
            self.users.pop(user_id, None)
            return True

    # --- what a test seeds: a run without its proposal, and the rows a run's workers write -----

    def add_run(
        self,
        user_id: int,
        run_id: str,
        *,
        amount_cents: int = 1250,
        recipient: str = "customer@example.test",
        status: str = "started",
        fix: str = "both",
        fault: str = "none",
        ended_at: datetime | None = None,
    ) -> Run:
        """A confirmed proposal of the user and its run, in `status`."""
        if status not in STATES:
            raise ValueError(f"status {status!r} is not one of {STATES}")
        run = Run(
            run_id,
            status,
            fix,
            fault,
            restarts=None,
            started_at=self.clock(),
            ended_at=ended_at,
            amount_cents=amount_cents,
            recipient=recipient,
            proposal_id=f"proposal-of-{run_id}",
        )
        with self._lock:
            self.run_rows[run_id] = (user_id, run)
        return run

    def add_entry(self, service: str, run_id: str) -> Entry:
        """One ledger row of the run on `service`."""
        with self._lock:
            entry = Entry(service, next(self._ids), TOOLS[service], self.clock())
            self.entries.append((run_id, entry))
        return entry

    def add_intent(self, run_id: str) -> None:
        """The intent of the run's charge, committed now."""
        with self._lock:
            self.intents[run_id] = self.clock()

    def add_row(self, table: str, run_id: str, text: str) -> None:
        """One row of a table of `RUN_TABLES` that belongs to the run."""
        with self._lock:
            self.rows[table].append((run_id, text))
