"""Registration, consent, login and the session (ticket 5.3, #167, AC1, AC2 and AC3).

The routes of ADR 0012, Section 3, on a memory store: what is stored and when, the answers and
their status codes, and the session's life. The same routes on Postgres, served by the process,
are `tests/integration/test_app_accounts.py`.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from app_fakes import PASSWORD, Api, User, cookie_of

from eoa.app import consent, sessions
from eoa.app.passwords import Hasher

# --- AC1: consent -----------------------------------------------------------------------------


def test_the_consent_route_gives_the_version_and_the_text(api: Api) -> None:
    reply = api.request("GET", "/api/consent")
    assert reply.status_code == 200
    assert reply.json() == {"version": consent.VERSION, "text": consent.TEXT}


@pytest.mark.parametrize("version", [None, "", "0", "1", "2", "4", 3, True, ["3"]])
def test_nothing_is_stored_without_consent(api: Api, version: Any) -> None:
    reply = api.register(User("alice"), consent_version=version)
    assert (reply.status_code, reply.json()) == (422, {"error": "consent_required"})
    assert api.store.users == {}
    assert api.store.sessions == {}


def test_nothing_is_stored_without_the_consent_field(api: Api) -> None:
    body = {"username": "alice", "password": PASSWORD}
    reply = api.request("POST", "/api/register", body=body)
    assert (reply.status_code, reply.json()) == (422, {"error": "consent_required"})
    assert api.store.users == {}


def test_the_consent_check_comes_before_the_username_and_the_password(api: Api) -> None:
    # A taken username and an invalid one are both answered `consent_required` without it.
    assert api.register(User("alice")).status_code == 201
    for user in (User("alice"), User("A"), User("bob", password="short")):
        reply = api.register(user, consent_version="0")
        assert reply.json() == {"error": "consent_required"}
    assert len(api.store.users) == 1


def test_with_consent_the_account_is_stored_with_the_text_s_version_and_the_time(api: Api) -> None:
    reply = api.register(User("alice"))
    assert reply.status_code == 201
    (held,) = api.store.users.values()
    assert held.username == "alice"
    assert held.consent_version == consent.VERSION == "3"
    assert held.consented_at == api.clock.now


def test_an_account_of_version_1_logs_in_reads_and_deletes_and_orders_nothing(api: Api) -> None:
    """ADR 0013, Section 7: such an account is there when only the web container was replaced."""
    alice = api.older_account("alice", "1")
    api.store.add_run(api.user_id(alice), "app-old", status="run_complete", ended_at=api.clock.now)
    runs = api.request("GET", "/api/runs", user=alice).json()["runs"]
    assert [run["run_id"] for run in runs] == ["app-old"]
    assert api.request("GET", "/api/orders", user=alice).json() == {"orders": []}
    assert api.request("GET", "/api/statement", user=alice).status_code == 200
    asked = api.request("POST", "/api/assistant", user=alice, body={"text": "2 dark"})
    assert asked.json()["lines"][0]["quantity"] == 2

    refused = api.order(alice)
    assert (refused.status_code, refused.json()) == (422, {"error": "consent_required"})
    assert api.store.proposals == api.store.order_lines == {}

    api.clock.advance(60)
    body = {"password": alice.password}
    assert api.request("DELETE", "/api/account", user=alice, body=body).status_code == 204
    # The same name registers again, for the text of today.
    assert api.register(User("alice"), consent_version="1").status_code == 422
    assert api.register(User("alice")).status_code == 201


def test_an_account_of_version_2_reads_its_orders_and_stores_nothing_new(api: Api) -> None:
    """ADR 0014, Section 8: every account of v0.3.0 whose database is kept."""
    alice = api.older_account("alice", consent.VERSION)
    order_id = api.ordered(alice)
    user_id = api.user_id(alice)
    api.store.users[user_id] = replace(api.store.users[user_id], consent_version="2")

    listed = api.request("GET", "/api/orders", user=alice).json()["orders"]
    assert [each["order_id"] for each in listed] == [order_id]
    refused = (422, {"error": "consent_required"})
    latte = [{"product_id": "siesta", "option_id": "oat", "quantity": 1}]
    for reply in (api.order(alice), api.order(alice, latte), api.choose(alice, fix="none")):
        assert (reply.status_code, reply.json()) == refused
    assert set(api.store.proposals) == set(api.store.order_lines) == {order_id}
    assert api.store.shop_settings == {}


@pytest.mark.parametrize("body", [None, [], "text", 7, {"consent_version": consent.VERSION}])
def test_a_body_that_is_not_the_expected_object_stores_nothing(api: Api, body: Any) -> None:
    reply = api.request("POST", "/api/register", body=body)
    assert reply.status_code == 422
    assert reply.json()["error"] in ("consent_required", "invalid_username")
    assert api.store.users == {}


def test_a_body_that_is_not_json_is_answered_without_repeating_it(api: Api) -> None:
    api.client.cookies.clear()
    reply = api.client.post(
        "/api/register",
        content='{"username": "alice-in-a-broken-body"',
        headers={"Content-Type": "application/json"},
    )
    assert (reply.status_code, reply.json()) == (422, {"error": "invalid_request"})
    assert "alice-in-a-broken-body" not in reply.text


# --- AC2: the password ------------------------------------------------------------------------


def test_the_stored_password_is_a_hash_of_the_adr_s_form_with_a_salt_of_its_own() -> None:
    api = Api(hasher=Hasher())
    assert api.register(User("alice")).status_code == 201
    assert api.register(User("bob")).status_code == 201
    first, second = (held.password_hash for held in api.store.users.values())
    for stored in (first, second):
        name, n, r, p, salt, key = stored.split("$")
        assert (name, n, r, p) == ("scrypt", "32768", "8", "1")
        assert (len(salt), len(key)) == (24, 44)
        assert PASSWORD not in stored
    # The same password, two salts, two keys.
    assert first.split("$")[4:] != second.split("$")[4:]
    assert Hasher().verify(PASSWORD, first) is True


def test_the_application_hashes_with_the_adr_s_parameters_unless_given_others() -> None:
    api = Api(hasher=Hasher())
    hasher = api.app.state.eoa.hasher
    assert (hasher.n, hasher.r, hasher.p) == (32768, 8, 1)


def test_the_plain_password_is_in_no_stored_value(api: Api) -> None:
    user = api.user("alice")
    stored = repr((api.store.users, api.store.sessions, api.store.run_rows, api.store.rows))
    assert user.password not in stored


@pytest.mark.parametrize("name", ["ab", "Alice", "_alice", "alice@example.test", "a" * 33, 5])
def test_an_invalid_username_is_refused_by_field_and_rule_without_its_value(
    api: Api, name: Any
) -> None:
    body = {"username": name, "password": PASSWORD, "consent_version": consent.VERSION}
    reply = api.request("POST", "/api/register", body=body)
    assert (reply.status_code, reply.json()) == (422, {"error": "invalid_username"})
    assert api.store.users == {}


@pytest.mark.parametrize("password", ["short", "p" * 11, "p" * 129, None, 123456789012])
def test_an_invalid_password_is_refused_by_field_and_rule_without_its_value(
    api: Api, password: Any
) -> None:
    body = {"username": "alice", "password": password, "consent_version": consent.VERSION}
    reply = api.request("POST", "/api/register", body=body)
    assert (reply.status_code, reply.json()) == (422, {"error": "invalid_password"})
    assert api.store.users == {}


def test_a_taken_username_is_answered_409_without_the_name_and_writes_no_row(api: Api) -> None:
    assert api.register(User("alice")).status_code == 201
    before = dict(api.store.users)
    reply = api.register(User("alice", password="another long password"))
    assert (reply.status_code, reply.json()) == (409, {"error": "username_taken"})
    assert "alice" not in reply.text
    assert api.store.users == before


def test_a_wrong_password_and_an_unknown_username_get_one_answer(api: Api) -> None:
    api.user("alice")
    wrong = api.login(User("alice"), password="not the right password")
    unknown = api.login(User("nobody"))
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json() == {"error": "invalid_credentials"}
    assert wrong.headers.get("set-cookie") is None
    assert unknown.headers.get("set-cookie") is None
    assert sorted(wrong.headers) == sorted(unknown.headers)


@pytest.mark.parametrize(
    "body",
    [None, {}, {"username": "alice"}, {"username": ["alice"], "password": PASSWORD}, [1, 2]],
)
def test_a_login_body_without_the_two_strings_gets_the_same_answer(api: Api, body: Any) -> None:
    api.user("alice")
    reply = api.request("POST", "/api/login", body=body)
    assert (reply.status_code, reply.json()) == (401, {"error": "invalid_credentials"})


def test_an_unknown_username_costs_one_hash_as_a_wrong_password_does(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.user("alice")
    hasher = api.app.state.eoa.hasher
    verified: list[str | None] = []
    verify = hasher.verify

    def counted(password: str, stored: str | None) -> bool:
        verified.append(stored)
        return bool(verify(password, stored))

    monkeypatch.setattr(hasher, "verify", counted)
    api.login(User("alice"), password="not the right password")
    api.login(User("nobody"))
    assert len(verified) == 2
    assert verified[0] is not None and verified[1] is None


# --- AC3: the session -------------------------------------------------------------------------


def test_a_login_creates_a_session_whose_token_is_stored_only_as_a_hash(api: Api) -> None:
    user = User("alice")
    api.register(user)
    reply = api.login(user)
    assert reply.status_code == 200
    token = cookie_of(reply).value
    assert list(api.store.sessions) == [sessions.token_hash(token)]
    assert token not in repr(api.store.sessions)
    assert token not in reply.text
    expires = api.clock.now + timedelta(hours=8)
    assert reply.json() == {
        "username": "alice",
        "csrf": sessions.csrf_value(token),
        "expires_at": expires.isoformat(),
    }


def test_each_login_has_a_new_random_token(api: Api) -> None:
    user = User("alice")
    api.register(user)
    tokens = {cookie_of(api.login(user)).value for _ in range(5)}
    assert len(tokens) == 5
    assert all(len(token) >= 43 for token in tokens)


def test_a_login_whose_account_is_deleted_meanwhile_is_answered_as_an_unknown_username(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#169, AC10: the password was verified, and the account is gone before the session is
    written. The two schedules on Postgres are in `tests/integration/test_app.py`."""
    alice = User("alice")
    assert api.register(alice).status_code == 201
    open_session = api.store.open_session

    def deleted_first(user_id: int, token_hash: str, lifetime_s: float) -> Any:
        assert api.store.delete_account(user_id, 60.0) is True
        return open_session(user_id, token_hash, lifetime_s)

    monkeypatch.setattr(api.store, "open_session", deleted_first)
    reply = api.login(alice)
    assert (reply.status_code, reply.json()) == (401, {"error": "invalid_credentials"})
    assert "set-cookie" not in reply.headers
    assert api.store.sessions == {}


def test_the_cookie_has_the_adr_s_attributes_and_no_secure(api: Api) -> None:
    user = User("alice")
    api.register(user)
    cookie = cookie_of(api.login(user))
    assert cookie.key == "eoa_session"
    assert cookie["httponly"] is True
    assert cookie["samesite"].lower() == "strict"
    assert cookie["path"] == "/"
    assert cookie["max-age"] == str(8 * 60 * 60)
    assert not cookie["secure"]
    assert not cookie["domain"]


def test_the_session_route_names_the_user_and_gives_the_forgery_value(api: Api) -> None:
    user = api.user("alice")
    reply = api.request("GET", "/api/session", user=user)
    assert reply.status_code == 200
    assert reply.json()["username"] == "alice"
    assert reply.json()["csrf"] == user.csrf == sessions.csrf_value(user.token)
    assert cookie_of(reply) is None


def test_a_session_expires_8_hours_after_the_login_and_a_request_does_not_extend_it(
    api: Api,
) -> None:
    user = api.user("alice")
    api.clock.advance(8 * 60 * 60 - 1)
    assert api.request("GET", "/api/session", user=user).status_code == 200
    api.clock.advance(1)
    reply = api.request("GET", "/api/session", user=user)
    assert (reply.status_code, reply.json()) == (401, {"error": "unauthenticated"})


def test_a_session_ends_at_logout(api: Api) -> None:
    user = api.user("alice")
    reply = api.request("POST", "/api/logout", user=user)
    assert reply.status_code == 204
    assert reply.content == b""
    assert cookie_of(reply)["max-age"] == "0"
    assert api.store.sessions == {}
    assert api.request("GET", "/api/session", user=user).status_code == 401


def test_a_logout_ends_that_session_and_no_other(api: Api) -> None:
    here, there = api.user("alice"), User("alice")
    assert api.login(there).status_code == 200
    assert api.request("POST", "/api/logout", user=here).status_code == 204
    assert api.request("GET", "/api/session", user=here).status_code == 401
    assert api.request("GET", "/api/session", user=there).status_code == 200


def test_a_logout_without_a_session_is_answered_204(api: Api) -> None:
    assert api.request("POST", "/api/logout").status_code == 204


@pytest.mark.parametrize("path", ["/api/session", "/api/runs", "/api/runs/app-0"])
def test_an_unknown_token_or_none_is_refused(api: Api, path: str) -> None:
    api.user("alice")
    none = api.request("GET", path)
    assert (none.status_code, none.json()) == (401, {"error": "unauthenticated"})
    stranger = User("alice")
    stranger.token = sessions.new_token()
    unknown = api.request("GET", path, user=stranger)
    assert (unknown.status_code, unknown.json()) == (401, {"error": "unauthenticated"})
    # The cookie of a session that is not known is removed, so a login can follow it.
    assert cookie_of(unknown)["max-age"] == "0"


def test_each_login_deletes_the_expired_sessions(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    api.clock.advance(8 * 60 * 60)
    assert len(api.store.sessions) == 2
    assert api.login(bob).status_code == 200
    assert list(api.store.sessions) == [sessions.token_hash(bob.token)]
    assert api.request("GET", "/api/session", user=alice).status_code == 401


def test_deleting_the_account_needs_a_session_and_the_password_again(api: Api) -> None:
    user = api.user("alice")
    none = api.request("DELETE", "/api/account", body={"password": user.password})
    assert (none.status_code, none.json()) == (401, {"error": "unauthenticated"})
    for body in ({"password": "not the right password"}, {}, {"password": 5}, None):
        wrong = api.request("DELETE", "/api/account", user=user, body=body)
        assert (wrong.status_code, wrong.json()) == (401, {"error": "invalid_credentials"})
    assert len(api.store.users) == 1
    assert api.request("GET", "/api/session", user=user).status_code == 200
