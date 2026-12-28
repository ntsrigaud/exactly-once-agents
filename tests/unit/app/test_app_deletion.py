"""Deleting an account (ticket 5.3, #167, AC5; ADR 0012, Section 5).

`DELETE /api/account` removes the account with everything stored for its runs, and only when
every run of the user has been ended, on the agent host's evidence, for at least the quiet
period. No test waits a minute: the store's clock is moved, or `DELETE_QUIET_S` is set.

The store here is in memory; the transaction on Postgres, with the run lock and the search of
every table, is `tests/integration/test_app_accounts.py`.
"""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from app_fakes import Api, User

from eoa.app import web
from eoa.app.store import RUN_TABLES, OrderLine

ALICE_ADDRESS = "alice.receipt@example.test"
BOB_ADDRESS = "bob.receipt@example.test"
IN_FLIGHT = {"error": "run_in_flight"}


def delete(api: Api, user: User) -> httpx.Response:
    return api.request("DELETE", "/api/account", user=user, body={"password": user.password})


def with_an_ended_run(api: Api, name: str, address: str) -> User:
    """A user with one run, ended now, a row of it in each of the eight tables, and an order that
    was not confirmed, with its line."""
    user = api.user(name)
    run_id = f"app-{name}"
    line = OrderLine("mug", f"a mug of {address}", 1200, 1)
    assert api.store.make_order(api.user_id(user), f"order-{name}", [line], address, 600.0)
    api.store.add_run(api.user_id(user), run_id, recipient=address)
    api.store.end_run(run_id, "run_complete", 0)
    api.store.add_entry("payments", run_id)
    api.store.add_entry("email", run_id)
    for table, _ in RUN_TABLES:
        api.store.add_row(table, run_id, f"a row of {table} that holds {address}")
    return user


def stored(api: Api) -> str:
    """Everything the store holds, as text a test searches."""
    store = api.store
    orders = (store.proposals, store.order_lines)
    return repr((store.users, store.sessions, orders, store.run_rows, store.entries, store.rows))


def test_the_quiet_period_is_60_seconds() -> None:
    assert web.DELETE_QUIET_S == 60.0


def test_the_eight_tables_are_the_services_the_intent_log_s_and_the_checkpointer_s() -> None:
    assert RUN_TABLES == (
        ("payments_ledger", "run_id"),
        ("email_ledger", "run_id"),
        ("payments_dedup", "run_id"),
        ("email_dedup", "run_id"),
        ("effect_intents", "run_id"),
        ("checkpoints", "thread_id"),
        ("checkpoint_blobs", "thread_id"),
        ("checkpoint_writes", "thread_id"),
    )


def test_an_account_without_a_run_is_deleted_with_its_sessions_and_its_consent(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    reply = delete(api, alice)
    assert reply.status_code == 204
    assert reply.content == b""
    assert [held.username for held in api.store.users.values()] == ["bob"]
    assert len(api.store.sessions) == 1
    # The session is gone with the account, and the name is free again.
    assert api.request("GET", "/api/session", user=alice).status_code == 401
    assert api.request("GET", "/api/session", user=bob).status_code == 200
    assert api.register(User("alice")).status_code == 201


def test_after_the_deletion_no_table_holds_the_user_s_recipient_and_another_s_rows_are_whole(
    api: Api,
) -> None:
    alice = with_an_ended_run(api, "alice", ALICE_ADDRESS)
    bob = with_an_ended_run(api, "bob", BOB_ADDRESS)
    api.clock.advance(60)
    bob_before = {
        table: [row for row in rows if row[0] == "app-bob"]
        for table, rows in api.store.rows.items()
    }
    assert ALICE_ADDRESS in stored(api)

    assert delete(api, alice).status_code == 204

    assert ALICE_ADDRESS not in stored(api)
    assert "app-alice" not in stored(api)
    assert "alice" not in stored(api)
    # Bob's account, session, order, run, ledger entries and rows of the eight tables are whole.
    assert set(api.store.proposals) == set(api.store.order_lines) == {"order-bob"}
    assert api.store.rows == bob_before
    assert all(len(rows) == 1 for rows in api.store.rows.values())
    run = api.request("GET", "/api/runs/app-bob", user=bob).json()
    assert (run["recipient"], len(run["ledger"])) == (BOB_ADDRESS, 2)


@pytest.mark.parametrize("state", ["started", "interrupted"])
@pytest.mark.parametrize("age_s", [0, 3600, 30 * 24 * 3600])
def test_the_deletion_is_refused_while_a_run_is_not_ended_whatever_its_started_at(
    api: Api, state: str, age_s: int
) -> None:
    alice = api.user("alice")
    api.store.add_run(api.user_id(alice), "app-1", status=state)
    api.clock.advance(age_s)
    alice = User("alice")
    assert api.login(alice).status_code == 200
    reply = delete(api, alice)
    assert (reply.status_code, reply.json()) == (409, IN_FLIGHT)
    assert len(api.store.users) == 1
    assert api.store.not_ended() == ["app-1"]
    # The agent host answered 404 for the run: it was asked, and that is not evidence.
    assert api.events.asked == ["app-1"]


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ReadTimeout("no answer within the bound"),
        httpx.ConnectError("no connection"),
        httpx.RemoteProtocolError("the connection broke"),
    ],
)
def test_the_deletion_is_refused_when_the_agent_host_does_not_answer(
    api: Api, answer: Exception
) -> None:
    alice = api.user("alice")
    api.store.add_run(api.user_id(alice), "app-1", status="interrupted")
    api.events.replies["app-1"] = answer
    reply = delete(api, alice)
    assert (reply.status_code, reply.json()) == (409, IN_FLIGHT)
    assert len(api.store.users) == 1


def test_one_run_not_ended_refuses_the_deletion_though_the_others_are_quiet(api: Api) -> None:
    alice = with_an_ended_run(api, "alice", ALICE_ADDRESS)
    api.clock.advance(3600)
    alice = User("alice")
    assert api.login(alice).status_code == 200
    api.store.add_run(api.user_id(alice), "app-2", status="interrupted")
    assert delete(api, alice).status_code == 409
    assert ALICE_ADDRESS in stored(api)


def test_once_the_events_hold_the_end_the_deletion_is_still_refused_for_60_seconds(
    api: Api,
) -> None:
    alice = api.user("alice")
    api.store.add_run(api.user_id(alice), "app-1", status="interrupted")
    assert delete(api, alice).status_code == 409
    # The agent host now shows the run ended: the deletion's lookup writes the end.
    api.events.ended("app-1", "run_complete")
    reply = delete(api, alice)
    assert (reply.status_code, reply.json()) == (409, IN_FLIGHT)
    (run,) = api.store.runs(api.user_id(alice))
    assert (run.status, run.ended_at) == ("run_complete", api.clock.now)
    api.clock.advance(59)
    assert delete(api, alice).status_code == 409
    assert len(api.store.users) == 1


def test_the_deletion_is_accepted_once_the_run_has_been_ended_for_60_seconds(api: Api) -> None:
    alice = with_an_ended_run(api, "alice", ALICE_ADDRESS)
    api.clock.advance(59)
    assert delete(api, alice).status_code == 409
    api.clock.advance(1)
    reply = delete(api, alice)
    assert reply.status_code == 204
    assert api.store.users == {}
    assert ALICE_ADDRESS not in stored(api)


def test_the_quiet_period_is_the_constant_which_a_test_sets(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = with_an_ended_run(api, "alice", ALICE_ADDRESS)
    assert delete(api, alice).status_code == 409
    monkeypatch.setattr(web, "DELETE_QUIET_S", 0.0)
    assert delete(api, alice).status_code == 204


def test_a_run_ended_without_its_time_refuses_the_deletion(api: Api) -> None:
    alice = api.user("alice")
    api.store.add_run(api.user_id(alice), "app-1", status="run_failed", ended_at=None)
    api.clock.advance(3600)
    alice = User("alice")
    assert api.login(alice).status_code == 200
    assert delete(api, alice).status_code == 409


def test_every_run_of_the_user_is_quiet_or_the_deletion_is_refused(api: Api) -> None:
    alice = with_an_ended_run(api, "alice", ALICE_ADDRESS)
    api.clock.advance(120)
    ten_seconds_ago = api.clock.now - timedelta(seconds=10)
    api.store.add_run(
        api.user_id(alice), "app-late", status="run_complete", ended_at=ten_seconds_ago
    )
    assert delete(api, alice).status_code == 409
    api.clock.advance(50)
    assert delete(api, alice).status_code == 204


def test_a_refused_deletion_deletes_nothing_and_keeps_the_session(api: Api) -> None:
    alice = with_an_ended_run(api, "alice", ALICE_ADDRESS)
    before = stored(api)
    reply = delete(api, alice)
    assert reply.status_code == 409
    assert stored(api) == before
    assert reply.headers.get("set-cookie") is None
    assert api.request("GET", "/api/session", user=alice).status_code == 200


def test_another_user_s_run_in_flight_does_not_refuse_the_deletion(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    api.store.add_run(api.user_id(bob), "app-bob")
    assert delete(api, alice).status_code == 204
    # Only the user's own runs are looked up.
    assert api.events.asked == []
    assert api.store.not_ended() == ["app-bob"]
