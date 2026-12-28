"""The operations data: the fix, the next failure and the comparison (ticket 5d.1, #207; ADR 0013,
Sections 5 and 8).

The settings are the user's own. A confirmation takes the fix and the failure from them, never
from its request, and sets the failure back in the same step, so one choice reaches one order.
The store here is in memory; the same on Postgres and on the real services is
`tests/integration/test_app_operations.py`. The timeline has its own module,
`test_app_timeline.py`.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from app_fakes import RECIPIENT, Api, User

from eoa.app import postgres

ROOT = Path(__file__).resolve().parents[3]
UNKNOWN = "0" * 32
SETTINGS = "/api/operations/settings"
COMPARISON = "/api/operations/comparison"
DEFAULT = {"fix": "both", "next_fault": "none"}


def answer(reply: httpx.Response) -> tuple[int, object]:
    return reply.status_code, reply.json()


def settings(api: Api, user: User) -> object:
    reply = api.request("GET", SETTINGS, user=user)
    assert reply.status_code == 200
    return reply.json()


# --- the settings (AC1) ---------------------------------------------------------------------------


def test_the_default_is_the_fix_on_and_no_failure_and_reading_it_stores_nothing(api: Api) -> None:
    alice = api.user("alice")
    assert settings(api, alice) == DEFAULT
    assert api.store.shop_settings == {}


@pytest.mark.parametrize("fix", ["both", "none"])
@pytest.mark.parametrize("next_fault", ["none", "T3", "T4"])
def test_a_choice_is_stored_for_its_user_alone(api: Api, fix: str, next_fault: str) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    chosen = {"fix": fix, "next_fault": next_fault}
    assert answer(api.choose(alice, **chosen)) == (200, chosen)
    assert settings(api, alice) == chosen
    assert settings(api, bob) == DEFAULT
    assert set(api.store.shop_settings) == {api.user_id(alice)}


def test_a_field_left_out_stays_as_it_is(api: Api) -> None:
    alice = api.user("alice")
    assert api.choose(alice, next_fault="T3").json() == {"fix": "both", "next_fault": "T3"}
    assert api.choose(alice, fix="none").json() == {"fix": "none", "next_fault": "T3"}
    assert api.choose(alice, next_fault="none").json() == {"fix": "none", "next_fault": "none"}
    # Every other field is ignored.
    assert api.choose(alice, fix="both", fault="T4").json() == DEFAULT


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (None, "invalid_request"),
        ([], "invalid_request"),
        ("fix", "invalid_request"),
        (7, "invalid_request"),
        ({}, "invalid_request"),
        ({"fault": "T4"}, "invalid_request"),
        ({"fix": "client"}, "invalid_fix"),
        ({"fix": None}, "invalid_fix"),
        ({"fix": True}, "invalid_fix"),
        ({"fix": ["both"]}, "invalid_fix"),
        ({"fix": "server", "next_fault": "T9"}, "invalid_fix"),
        ({"next_fault": "T2"}, "invalid_fault"),
        ({"next_fault": None}, "invalid_fault"),
        ({"next_fault": {}}, "invalid_fault"),
        # One field that is wrong keeps the other from being stored too.
        ({"fix": "both", "next_fault": "t3"}, "invalid_fault"),
    ],
)
def test_a_change_that_is_none_is_refused_with_its_code_and_stores_nothing(
    api: Api, body: Any, code: str
) -> None:
    alice = api.user("alice")
    kept = {"fix": "none", "next_fault": "T4"}
    assert api.choose(alice, **kept).status_code == 200
    headers = {"Content-Type": "application/json", **alice.headers()}
    api.client.cookies.clear()
    reply = api.client.patch(SETTINGS, content=json.dumps(body), headers=headers)
    assert answer(reply) == (422, {"error": code})
    assert settings(api, alice) == kept


def test_a_body_that_is_no_json_gives_invalid_request(api: Api) -> None:
    alice = api.user("alice")
    headers = {"Content-Type": "application/json", **alice.headers()}
    api.client.cookies.clear()
    reply = api.client.patch(SETTINGS, content='{"fix": ', headers=headers)
    assert answer(reply) == (422, {"error": "invalid_request"})


def test_an_account_of_an_earlier_consent_is_refused_first_and_reads_the_default(api: Api) -> None:
    older = api.older_account("alice", "1")
    for chosen in ({"fix": "none"}, {"fix": "wrong"}, {}):
        assert answer(api.choose(older, **chosen)) == (422, {"error": "consent_required"})
    assert api.store.shop_settings == {}
    assert settings(api, older) == DEFAULT


@pytest.mark.parametrize("deleted", ["before the consent is read", "before the write"])
def test_a_choice_for_an_account_deleted_meanwhile_is_answered_401(
    api: Api, monkeypatch: pytest.MonkeyPatch, deleted: str
) -> None:
    alice = api.user("alice")
    if deleted == "before the write":
        change, user_id = api.store.change_settings, api.user_id(alice)

        def deleted_first(*args: Any) -> Any:
            assert api.store.delete_account(user_id, 60.0) is True
            return change(*args)

        monkeypatch.setattr(api.store, "change_settings", deleted_first)
    else:
        monkeypatch.setattr(api.store, "account_of", lambda user_id: None)
    assert answer(api.choose(alice, fix="none")) == (401, {"error": "unauthenticated"})
    assert api.store.shop_settings == {}


def test_the_settings_go_with_their_account_and_another_s_stay(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    for user in (alice, bob):
        assert api.choose(user, fix="none").status_code == 200
    body = {"password": alice.password}
    assert api.request("DELETE", "/api/account", user=alice, body=body).status_code == 204
    assert settings(api, bob) == {"fix": "none", "next_fault": "none"}
    assert set(api.store.shop_settings) == {api.user_id(bob)}


# --- one choice reaches one order (AC2) -----------------------------------------------------------


@pytest.mark.parametrize("fix", ["both", "none"])
@pytest.mark.parametrize("fault", ["T3", "T4"])
def test_the_next_order_gets_the_failure_and_the_one_after_it_none(
    api: Api, fix: str, fault: str
) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    first, second, theirs = api.ordered(alice), api.ordered(alice), api.ordered(bob)
    api.choose(alice, fix=fix, next_fault=fault)
    # Another user's order is not affected, and does not use the choice up.
    assert api.confirm_order(bob, theirs).status_code == 202
    assert settings(api, alice) == {"fix": fix, "next_fault": fault}

    assert api.confirm_order(alice, first).status_code == 202
    assert settings(api, alice) == {"fix": fix, "next_fault": "none"}
    assert api.confirm_order(alice, second).status_code == 202

    given = [(config.fix, config.fault, config.durability) for config in api.started]
    assert given == [("both", "none", "sync"), (fix, fault, "sync"), (fix, "none", "sync")]
    stored = [(run.fix, run.fault) for run in api.store.runs(api.user_id(alice))]
    assert sorted(stored) == sorted([(fix, fault), (fix, "none")])
    assert [config.occurrence for config in api.started] == [1, 1, 1]


@pytest.mark.parametrize(
    "body", [{"fix": "none", "fault": "T4"}, {"fix": "wrong", "fault": 7, "next_fault": "T4"}, []]
)
def test_what_the_customer_s_page_sends_is_not_read(api: Api, body: Any) -> None:
    alice = api.user("alice")
    assert api.confirm_order(alice, api.ordered(alice), body).status_code == 202
    assert api.confirm(alice, api.proposal(alice), body).status_code == 202
    assert [(config.fix, config.fault) for config in api.started] == [("both", "none")] * 2
    assert settings(api, alice) == DEFAULT


def test_the_older_confirmation_takes_the_settings_too_and_uses_the_choice_up(api: Api) -> None:
    alice = api.user("alice")
    api.choose(alice, fix="none", next_fault="T3")
    assert api.confirm(alice, api.proposal(alice)).status_code == 202
    assert api.confirm_order(alice, api.ordered(alice)).status_code == 202
    given = [(config.fix, config.fault) for config in api.started]
    assert given == [("none", "T3"), ("none", "none")]


def test_a_first_choice_is_for_the_order_after_the_one_confirmed_without_any(api: Api) -> None:
    alice = api.user("alice")
    first, second = api.ordered(alice), api.ordered(alice)
    assert api.confirm_order(alice, first).status_code == 202
    # A confirmation writes no settings for a user who has none, here as on Postgres.
    assert api.store.shop_settings == {}
    api.choose(alice, next_fault="T4")
    assert settings(api, alice) == {"fix": "both", "next_fault": "T4"}
    assert api.confirm_order(alice, second).status_code == 202
    assert [config.fault for config in api.started] == ["none", "T4"]
    assert settings(api, alice) == DEFAULT


def test_a_confirmation_that_is_refused_keeps_the_choice(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    late, paid = api.ordered(alice), api.ordered(alice)
    assert api.confirm_order(alice, paid).status_code == 202
    chosen = {"fix": "none", "next_fault": "T3"}
    api.choose(alice, **chosen)
    for index in range(3):
        api.store.add_run(api.user_id(bob), f"app-held-{index}")
    assert api.confirm_order(alice, late).status_code == 503
    assert api.confirm_order(alice, paid).status_code == 409
    assert api.confirm_order(alice, UNKNOWN).status_code == 404
    api.clock.advance(600)
    assert api.confirm_order(alice, late).status_code == 409
    assert settings(api, alice) == chosen


def test_of_two_orders_confirmed_at_once_one_gets_the_failure(api: Api) -> None:
    alice = api.user("alice")
    order_ids = [api.ordered(alice) for _ in range(3)]
    api.choose(alice, next_fault="T4")

    def click(order_id: str) -> int:
        # A client of its own, with the same session: `TestClient` is not for threads.
        tab = Api.__new__(Api)
        tab.__dict__.update(api.__dict__)
        tab.client = type(api.client)(api.app, base_url=str(api.client.base_url))
        return tab.confirm_order(alice, order_id).status_code

    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(click, order_ids)) == [202] * 3
    assert sorted(config.fault for config in api.started) == ["T4", "none", "none"]


# --- the orders beside the charges (AC6) ----------------------------------------------------------

NOTHING = {"orders": 0, "charges": 0, "expected_cents": 0, "charged_cents": 0, "not_ended": 0}


def comparison(api: Api, user: User) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """The sums and the rows of the user's comparison."""
    reply = api.request("GET", COMPARISON, user=user)
    assert reply.status_code == 200
    shown = reply.json()
    assert list(shown) == [*NOTHING, "rows"]
    return shown, shown.pop("rows")


def left(api: Api, user: User, charges: int, status: str | None, *lines: tuple[str, int]) -> str:
    """A confirmed order as its run left it, with `status` as its end: the order's id."""
    order_id = api.ordered(user, *lines)
    reply = api.confirm_order(user, order_id)
    assert reply.status_code == 202
    for _ in range(charges):
        api.clock.advance(1)
        api.store.add_entry("payments", reply.json()["run_id"])
    # A receipt is no charge.
    api.store.add_entry("email", reply.json()["run_id"])
    if status is not None:
        api.events.ended(reply.json()["run_id"], status)
    return order_id


def test_a_user_without_a_confirmed_order_has_nothing_to_compare(api: Api) -> None:
    alice = api.user("alice")
    api.ordered(alice)
    assert comparison(api, alice) == (NOTHING, [])


def test_each_order_whose_charges_are_not_exactly_one_is_named(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    api.choose(alice, fix="none", next_fault="T3")
    twice = left(api, alice, 2, "run_complete")
    # The same products again: two payments, and no error.
    again = left(api, alice, 1, "run_complete")
    never = left(api, alice, 0, "run_failed", ("mug", 1))
    api.ordered(alice)
    left(api, bob, 3, "run_complete")

    sums, rows = comparison(api, alice)
    assert sums == {
        "orders": 3,
        "charges": 3,
        "expected_cents": 2 * 4100 + 1200,
        "charged_cents": 3 * 4100,
        "not_ended": 0,
    }
    assert rows[0] == {
        "order_id": twice,
        "started_at": "2026-12-26T12:00:00+00:00",
        "status": "run_complete",
        "fix": "none",
        "fault": "T3",
        "total_cents": 4100,
        "charges": 2,
        "over_cents": 4100,
        "as_expected": False,
    }
    found = [(row["order_id"], row["charges"], row["over_cents"]) for row in rows]
    assert found == [(twice, 2, 4100), (again, 1, 0), (never, 0, -1200)]
    assert [row["as_expected"] for row in rows] == [False, True, False]


@pytest.mark.parametrize("charges", [0, 1, 2])
def test_a_run_that_is_not_ended_is_counted_apart_and_in_no_sum(api: Api, charges: int) -> None:
    alice = api.user("alice")
    going = left(api, alice, charges, None)
    api.clock.advance(1)
    ended = left(api, alice, 1, "run_complete", ("mug", 1))
    sums, rows = comparison(api, alice)
    assert sums == {
        "orders": 1,
        "charges": 1,
        "expected_cents": 1200,
        "charged_cents": 1200,
        "not_ended": 1,
    }
    assert [row["order_id"] for row in rows] == [going, ended]
    assert (rows[0]["status"], rows[0]["charges"]) == ("started", charges)
    assert (rows[0]["as_expected"], rows[0]["over_cents"]) == (None, None)


def test_the_rows_are_in_the_order_the_orders_were_confirmed(api: Api) -> None:
    alice = api.user("alice")
    first, second = api.ordered(alice), api.ordered(alice)
    for order_id in (second, first):
        api.clock.advance(1)
        assert api.confirm_order(alice, order_id).status_code == 202
    _, rows = comparison(api, alice)
    assert [row["order_id"] for row in rows] == [second, first]


def test_the_comparison_shows_no_run_id_and_no_address(api: Api) -> None:
    alice = api.user("alice")
    left(api, alice, 1, "run_complete")
    text = api.request("GET", COMPARISON, user=alice).text
    (run,) = api.store.runs(api.user_id(alice))
    for hidden in (run.run_id, RECIPIENT, "hash", "key", "pid", "effect"):
        assert hidden not in text


# --- the session (AC7) ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", SETTINGS),
        ("PATCH", SETTINGS),
        ("GET", COMPARISON),
        ("GET", f"/api/operations/orders/{UNKNOWN}/timeline"),
    ],
)
def test_without_a_session_every_route_answers_401(api: Api, method: str, path: str) -> None:
    reply = api.request(method, path, body={"fix": "none"})
    assert answer(reply) == (401, {"error": "unauthenticated"})
    assert api.store.shop_settings == {}


# --- the statements on Postgres -------------------------------------------------------------------


def test_the_table_of_the_settings_is_adr_0013_s() -> None:
    adr = (ROOT / "docs" / "adr" / "0013-the-shop.md").read_text(encoding="utf-8")
    (row,) = [each for each in adr.splitlines() if each.startswith("| `app_shop_settings` | #207")]
    columns = row.split(" | ")[2].removesuffix(" |").replace("`", "")
    assert f"CREATE TABLE IF NOT EXISTS app_shop_settings ({columns})" in postgres.TABLES


def test_every_statement_on_the_settings_is_bound_to_its_user() -> None:
    held = (postgres.SETTINGS, postgres.TAKE_SETTINGS, postgres.CHANGE_SETTINGS, postgres.USE_FAULT)
    for statement in held:
        assert "user_id = %s" in statement
    assert postgres.TAKE_SETTINGS.endswith("FOR UPDATE")
