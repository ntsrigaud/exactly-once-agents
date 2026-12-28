"""What the application's logs hold (ticket 5.3, #167, AC6; ADR 0012, Section 6).

Every route of the ticket is called, in the cases of the tests of AC1 to AC5, with the logger
at its lowest level, and the captured output (the log records, standard output and standard
error) is searched for the username, the password, the session token, the forgery value and
the recipient's address. A second registration of a taken username is among the cases.

The same search over the output of the served process, on Postgres, with Postgres's own log,
is `tests/integration/test_app_accounts.py`.
"""

from __future__ import annotations

import logging
import re

import httpx
import pytest
from app_fakes import Api, User

from eoa.app import web

USERNAME = "alice-in-the-logs"
OTHER = "bob-in-the-logs"
PASSWORD = "the password of alice 7Q"
WRONG = "a wrong password of alice 9Z"
ADDRESS = "alice.receipt.logged@example.test"


def scenario(api: Api, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Call every route in every case; return the values the logs must not hold."""
    alice = User(USERNAME, PASSWORD)
    statuses = [
        api.request("GET", "/api/consent").status_code,
        api.register(alice, consent_version="0").status_code,
        api.register(alice).status_code,
        # The second registration of a taken username: no row, no unique violation.
        api.register(User(USERNAME, WRONG)).status_code,
        api.register(User("Not A Name " + USERNAME)).status_code,
        api.register(User(OTHER, "short " + PASSWORD[:5])).status_code,
        api.login(alice, password=WRONG).status_code,
        api.login(User("nobody-" + USERNAME)).status_code,
        api.login(alice).status_code,
    ]
    assert statuses == [200, 422, 201, 409, 422, 422, 401, 401, 200]
    bob = User(OTHER, PASSWORD + " of bob")
    assert api.register(bob).status_code == 201
    assert api.login(bob).status_code == 200
    secrets = [USERNAME, OTHER, PASSWORD, WRONG, ADDRESS, alice.token, alice.csrf, bob.token]

    api.store.add_run(api.user_id(alice), "app-logged-1", recipient=ADDRESS, status="interrupted")
    api.store.add_run(api.user_id(alice), "app-logged-2", recipient=ADDRESS)
    api.events.replies["app-logged-2"] = httpx.ConnectError(f"cannot reach {ADDRESS}")
    # A session without its forgery value: the logout is refused before any route.
    cookie_alone = {"Cookie": f"eoa_session={bob.token}"}
    statuses = [
        api.request("GET", "/api/session", user=alice).status_code,
        api.request("GET", "/api/runs", user=alice).status_code,
        api.request("GET", "/api/runs/app-logged-1", user=alice).status_code,
        api.request("GET", "/api/runs/app-logged-1", user=bob).status_code,
        api.request("GET", f"/api/runs/{ADDRESS}", user=alice).status_code,
        api.request("GET", f"/api/session?next={ADDRESS}", user=alice).status_code,
        api.request("DELETE", "/api/account", user=alice, body={"password": WRONG}).status_code,
        api.request("DELETE", "/api/account", user=alice, body={"password": PASSWORD}).status_code,
        api.request("POST", "/api/logout", headers=cookie_alone).status_code,
        api.request("GET", "/api/consent", headers={"Host": ADDRESS}).status_code,
    ]
    assert statuses == [200, 200, 200, 404, 404, 200, 401, 409, 403, 400]

    # A typed text, an order, its confirmation and the refusals (#169, #205).
    made = api.order(alice, recipient=ADDRESS)
    order_id = made.json()["order_id"]
    typed = [f"2 dark for {ADDRESS}", f"Refund the harpsichord to {ADDRESS}", f"{ADDRESS} \ud83d"]
    statuses = [
        *(
            api.request("POST", "/api/assistant", user=alice, body={"text": text}).status_code
            for text in typed
        ),
        made.status_code,
        api.confirm_order(bob, order_id).status_code,
        api.confirm_order(alice, ADDRESS).status_code,
        api.choose(alice, fix=ADDRESS).status_code,
        api.confirm_order(alice, order_id, {"fix": ADDRESS}).status_code,
        api.confirm_order(alice, order_id).status_code,
    ]
    assert statuses == [200, 200, 422, 201, 404, 404, 422, 202, 409]
    secrets += ["harpsichord", "Refund", "Lantern"]

    api.events.ended("app-logged-1")
    api.events.ended("app-logged-2", "run_failed")
    api.events.ended(api.started[0].run_id)
    monkeypatch.setattr(web, "DELETE_QUIET_S", 0.0)
    deleted = api.request("DELETE", "/api/account", user=alice, body={"password": PASSWORD})
    assert deleted.status_code == 204
    assert api.request("POST", "/api/logout", user=bob).status_code == 204
    assert api.request("GET", "/api/session", user=bob).status_code == 401
    return secrets


def test_the_captured_logs_hold_no_username_password_token_or_address(
    api: Api,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # `httpx2`, which Starlette's test client is built on, logs the URL of each request the test
    # sends, in this one process: that is the client's log, not the application's. The served
    # process is searched on its own. The root comes second: `at_level` sets the level of the
    # capturing handler too.
    with caplog.at_level(logging.WARNING, logger="httpx2"), caplog.at_level(logging.DEBUG):
        secrets = scenario(api, monkeypatch)
    captured = capsys.readouterr()
    output = caplog.text + captured.out + captured.err
    # The scenario did log: the search is not of an empty output.
    for line in ("register: an account was created", "login: user 1", "delete: user 1"):
        assert line in output
    assert "lookup: run app-logged-2 is not shown ended (ConnectError)" in output
    assert f"confirm: user 1 started run {api.started[0].run_id}" in output
    for secret in secrets:
        assert secret, "every searched value is a real one"
        writers = {record.name for record in caplog.records if secret in record.getMessage()}
        assert writers == set(), f"a searched value was written by the loggers {writers}"
        assert secret not in output


# Every line the application may write while a customer shops: a user by `user_id`, a run by
# `run_id`, a code, a time and an error's class. A quantity is one digit, which no search could
# tell from another number, so the lines themselves are held to these forms.
RUN = r"app-[0-9a-f]{32}"
SHOP_LINES = (
    r"register: an account was created",
    r"login: user \d+",
    r"assistant: user \d+ has a basket",
    r"assistant: user \d+ was refused, [a-z_]+",
    r"order [a-z_]+ seconds=\d+\.\d{3}",
    r"order: user \d+ has an order",
    rf"confirm: user \d+ started run {RUN}",
    rf"lookup: run {RUN} is not shown ended \(\w+\)",
    rf"lookup: run {RUN} ended, run_complete",
    r"delete: user \d+ was deleted with its data",
)


def test_no_log_line_of_the_shop_holds_a_product_a_quantity_a_total_or_a_text(
    api: Api, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """#205, AC9: from the registration to the deletion, with the refusals on the way."""
    text = "2 dark and 1 mug for the harpsichord player"
    with caplog.at_level(logging.WARNING, logger="httpx2"), caplog.at_level(logging.DEBUG):
        alice, bob = api.user(USERNAME), api.user(OTHER)
        for typed in (text, f"a latte for {ADDRESS}"):
            reply = api.request("POST", "/api/assistant", user=alice, body={"text": typed})
            assert reply.status_code == 200
        made = api.order(alice, recipient=ADDRESS)
        order_id = made.json()["order_id"]
        api.ordered(alice)
        statuses = [
            made.status_code,
            api.order(alice, [{"product_id": "latte", "quantity": 3}], ADDRESS).status_code,
            api.order(alice, recipient=f"{ADDRESS} {USERNAME}").status_code,
            api.confirm_order(bob, order_id).status_code,
            api.confirm_order(alice, ADDRESS).status_code,
            api.choose(alice, next_fault=ADDRESS).status_code,
            api.confirm_order(alice, order_id, {"fix": ADDRESS}).status_code,
            api.confirm_order(alice, order_id).status_code,
            api.request("GET", f"/api/orders/{order_id}", user=alice).status_code,
            api.request("GET", "/api/orders", user=alice).status_code,
            api.request("GET", "/api/statement", user=alice).status_code,
        ]
        assert statuses == [201, 422, 422, 404, 404, 422, 202, 409, 200, 200, 200]
        api.events.ended(api.started[0].run_id)
        body = {"password": alice.password}
        assert api.request("DELETE", "/api/account", user=alice, body=body).status_code == 409
        api.clock.advance(60)
        assert api.request("DELETE", "/api/account", user=alice, body=body).status_code == 204
    ours = [each.getMessage() for each in caplog.records if each.name.startswith("eoa")]
    assert len(ours) > 10
    form = re.compile("|".join(SHOP_LINES))
    assert [each for each in ours if not form.fullmatch(each)] == []
    captured = capsys.readouterr()
    output = caplog.text + captured.out + captured.err
    values = [USERNAME, OTHER, ADDRESS, text, "harpsichord", "latte", "dark", "mug", order_id]
    values += ["Lantern", "Hearth", "1450", "2900", "1200", "4100"]
    assert [value for value in values if re.search(rf"\b{re.escape(value)}\b", output)] == []


OPERATIONS_LINES = (
    *SHOP_LINES,
    r"settings: user \d+ changed them",
    r"events: run app-[0-9a-f]{32} has none to read \(\w+\)",
)


def test_no_log_line_of_the_operations_routes_holds_anything_of_an_order(
    api: Api, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """#207, AC8: the settings, the timeline and the comparison, with their refusals."""
    with caplog.at_level(logging.WARNING, logger="httpx2"), caplog.at_level(logging.DEBUG):
        alice, bob = api.user(USERNAME), api.user(OTHER)
        order_id = api.order(alice, recipient=ADDRESS).json()["order_id"]
        statuses = [
            api.choose(alice, fix="none", next_fault="T4").status_code,
            api.choose(alice, fix=ADDRESS).status_code,
            api.choose(alice, next_fault=USERNAME).status_code,
            api.request("GET", "/api/operations/settings", user=alice).status_code,
            api.confirm_order(bob, order_id).status_code,
            api.confirm_order(alice, order_id).status_code,
        ]
        assert statuses == [200, 422, 422, 200, 404, 202]
        (run,) = api.store.runs(api.user_id(alice))
        api.store.add_entry("payments", run.run_id)
        timeline = f"/api/operations/orders/{order_id}/timeline"
        # The agent host's own words, a line that is no event, and then the run's end.
        junk = f"{ADDRESS} {USERNAME}\n"
        for reply in (httpx.ConnectError(f"no route for {ADDRESS}"), junk):
            api.events.replies[run.run_id] = reply
            assert api.request("GET", timeline, user=alice).status_code == 200
        api.store.end_run(run.run_id, "run_complete", 1)
        for user, path, status in (
            (alice, timeline, 200),
            (bob, timeline, 404),
            (alice, f"/api/operations/orders/{ADDRESS}/timeline", 404),
            (alice, "/api/operations/comparison", 200),
        ):
            assert api.request("GET", path, user=user).status_code == status
    ours = [each.getMessage() for each in caplog.records if each.name.startswith("eoa")]
    assert any(each.startswith("settings: user") for each in ours)
    assert any(each.startswith("events: run") for each in ours)
    form = re.compile("|".join(OPERATIONS_LINES))
    assert [each for each in ours if not form.fullmatch(each)] == []
    captured = capsys.readouterr()
    output = caplog.text + captured.out + captured.err
    values = [USERNAME, OTHER, ADDRESS, order_id, "T4", "dark", "mug", "4100"]
    assert [value for value in values if re.search(rf"\b{re.escape(value)}\b", output)] == []


def test_the_second_registration_of_a_taken_username_writes_no_row_and_raises_nothing(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    assert api.register(User(USERNAME, PASSWORD)).status_code == 201
    before = dict(api.store.users)
    with caplog.at_level(logging.DEBUG):
        reply = api.register(User(USERNAME, WRONG))
    assert (reply.status_code, reply.json()) == (409, {"error": "username_taken"})
    assert api.store.users == before
    assert USERNAME not in caplog.text
    assert "unhandled" not in caplog.text


def test_a_log_line_names_a_user_by_user_id_and_a_run_by_run_id(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    alice = User(USERNAME, PASSWORD)
    api.register(alice)
    with caplog.at_level(logging.DEBUG):
        api.login(alice)
        api.store.add_run(api.user_id(alice), "app-named", recipient=ADDRESS)
        api.events.ended("app-named")
        api.request("GET", "/api/runs/app-named", user=alice)
    assert f"login: user {api.user_id(alice)}" in caplog.text
    assert "lookup: run app-named ended, run_complete" in caplog.text
    assert USERNAME not in caplog.text and ADDRESS not in caplog.text


def test_no_reply_repeats_a_value_the_request_sent_but_the_session_s_username(api: Api) -> None:
    alice = User(USERNAME, PASSWORD)
    replies = [
        api.register(alice, consent_version="0"),
        api.register(alice),
        api.register(alice),
        api.register(User("Not A Name " + USERNAME)),
        api.login(alice, password=WRONG),
        api.request("GET", f"/api/runs/{ADDRESS}"),
        api.request("GET", "/api/consent", headers={"Host": ADDRESS}),
        api.request("DELETE", "/api/account", body={"password": WRONG}),
    ]
    for reply in replies:
        for value in (USERNAME, PASSWORD, WRONG, ADDRESS):
            assert value not in reply.text
    login = api.login(alice)
    assert login.json()["username"] == USERNAME
    assert PASSWORD not in login.text and alice.token not in login.text
