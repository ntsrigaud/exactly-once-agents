"""The guide's example on the real payments service and Postgres (ticket 6.4, #209, AC2).

`example_agent.py`, beside this file, is the agent of `docs/integrating-the-fix.md`: a small
LangGraph agent that takes a deposit for a booking, with nothing of this project's workload.
The payments service commits the first payment and then resets the connection (`lost_reply`), so
the agent never sees the reply. The second try comes from the retry policy of the example, or,
without one, from the same thread run again. Each test counts the payments in the ledger, and
notes every request the agent sent.

It skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` names the Postgres
database of the services.
"""

from __future__ import annotations

import importlib.util
import os
import uuid

import pytest

HAVE_DEPS = all(importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg"))

if HAVE_DEPS:
    import example_agent
    import httpx

    from eoa.services import contract, payments
    from eoa.services.client import ServiceClient
    from eoa.services.contract import Variants
    from eoa.services.ledger import Effect, args_hash

DSN_ENV = "EOA_PG_DSN"
NIGHTS = 3


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_DEPS:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    payments.ensure_ledger(url)
    example_agent.create_tables(url)
    return url


class Booking:
    """One booking whose first payment is committed and whose reply is lost."""

    def __init__(self, dsn: str, *, protect: bool) -> None:
        self.dsn, self.protect = dsn, protect
        self.booking_id = f"guide-{uuid.uuid4().hex[:12]}"
        self.url = contract.service_url("payments", os.environ)
        self.sent: list[str] = []
        # The services of the experiment are told per run what to do. The unprotected agent
        # meets a service that performs every call; the protected one, a service that keeps
        # its side of the fix.
        kept = "on" if protect else "off"
        wanted = Variants(dedup=kept, readback=kept, fault="lost_reply")
        with ServiceClient(self.url) as service:
            assert service.set_variants(self.booking_id, wanted) == wanted

    def run(self, *, retry: bool) -> example_agent.Booking:
        """One start of the agent, with connections of its own, as a new process has."""

        def note(request: httpx.Request) -> None:
            self.sent.append(request.method)

        with (
            httpx.Client(base_url=self.url, event_hooks={"request": [note]}) as http,
            example_agent.PostgresSaver.from_conn_string(self.dsn) as saver,
            example_agent.open_intents(self.dsn) as intents,
        ):
            if self.protect:
                pay = example_agent.protected_pay(http, intents)
            else:
                pay = example_agent.plain_pay(http)
            policy = example_agent.RETRY if retry else None
            agent = example_agent.build(pay, policy)
            return example_agent.run(agent, saver, self.booking_id, NIGHTS)

    def paid(self) -> list[Effect]:
        rows = payments.ledger(self.dsn).effects(self.booking_id)
        amount = {"amount_cents": NIGHTS * example_agent.DEPOSIT_CENTS_PER_NIGHT}
        assert {row.args_hash for row in rows} == {args_hash(amount)}
        return rows


def test_ac2_the_unprotected_tool_pays_twice_after_a_lost_reply(dsn: str) -> None:
    booking = Booking(dsn, protect=False)
    final = booking.run(retry=True)
    rows = booking.paid()
    assert len(rows) == 2
    assert booking.sent == ["POST", "POST"]
    # The agent knows of the second payment only.
    assert final["payment_id"] == rows[1].effect_id
    assert [row.idempotency_key for row in rows] == [None, None]


def test_ac2_the_protected_tool_pays_once_after_a_lost_reply(dsn: str) -> None:
    booking = Booking(dsn, protect=True)
    final = booking.run(retry=True)
    (row,) = booking.paid()
    # The second try asked the service what had become of the call, and sent no payment.
    assert booking.sent == ["POST", "GET"]
    assert final["payment_id"] == row.effect_id
    assert row.idempotency_key is not None


@pytest.mark.parametrize(("protect", "count"), [(False, 2), (True, 1)])
def test_ac2_without_a_retry_policy_the_second_try_is_the_next_start_of_the_thread(
    dsn: str, protect: bool, count: int
) -> None:
    booking = Booking(dsn, protect=protect)
    # LangGraph makes no second try by itself: the error leaves the graph after one payment.
    with pytest.raises((httpx.NetworkError, httpx.RemoteProtocolError)):
        booking.run(retry=False)
    assert booking.sent == ["POST"]
    assert len(booking.paid()) == 1
    final = booking.run(retry=False)
    rows = booking.paid()
    assert len(rows) == count
    assert booking.sent == ["POST", "GET" if protect else "POST"]
    assert final["payment_id"] == rows[-1].effect_id
    # A thread that is done runs nothing when it is started once more.
    assert booking.run(retry=False) == final
    assert len(booking.paid()) == count


def test_the_guide_s_whole_program_pays_once(dsn: str) -> None:
    booking = Booking(dsn, protect=True)
    final = example_agent.take_deposit(dsn, booking.url, booking.booking_id, NIGHTS)
    (row,) = booking.paid()
    assert final["payment_id"] == row.effect_id
