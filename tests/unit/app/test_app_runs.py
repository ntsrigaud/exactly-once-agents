"""The lookup and the ownership of runs (ticket 5.3, #167, AC4; ADR 0012, Sections 2 and 3).

A run is ended on the agent host's evidence, never on a timer, and a run belongs to one user:
every route that takes a run id reads it with the session's user, and answers another user's
exactly as an id that does not exist. The agent host is a stand-in (`app_fakes`).
"""

from __future__ import annotations

import dataclasses
import logging

import httpx
import pytest
from app_fakes import AgentHostEvents, Api, User

from eoa.app import runs
from eoa.app.store import MemoryStore
from eoa.runtime import client
from eoa.services import contract

START = '{"ts": "t", "run_id": "r", "event": "run_start"}\n'
RECIPIENT = "alice.receipt@example.test"


def end(status: str, restarts: object = 0) -> str:
    return f'{{"ts": "t", "run_id": "r", "event": "{status}", "restarts": {restarts}}}\n'


# --- The end event ----------------------------------------------------------------------------


def test_the_end_events_are_the_contract_s_last_two() -> None:
    assert runs.ENDED == ("run_complete", "run_failed") == contract.EVENTS[-2:]


@pytest.mark.parametrize("status", ["run_complete", "run_failed"])
def test_a_complete_line_with_an_end_event_ends_the_run_with_its_restarts(status: str) -> None:
    assert runs.end_of(START + end(status, 2)) == (status, 2)


@pytest.mark.parametrize(
    "events",
    [
        "",
        START,
        START + '{"ts": "t", "run_id": "r", "event": "crash"}\n',
        # The agent host is still writing the line: it is not complete.
        START + end("run_complete").rstrip("\n"),
        START + "not json\n",
        START + '["run_complete"]\n',
        START + '"run_complete"\n',
    ],
)
def test_events_without_a_complete_end_line_end_nothing(events: str) -> None:
    assert runs.end_of(events) is None


@pytest.mark.parametrize("restarts", ['"2"', "null", "true", "-1", "1.5"])
def test_restarts_that_are_no_count_are_written_as_none(restarts: str) -> None:
    assert runs.end_of(START + end("run_failed", restarts)) == ("run_failed", None)


def test_the_lookup_is_bounded_by_5_seconds() -> None:
    assert runs.LOOKUP_TIMEOUT_S == 5.0
    assert client.EVENTS_PATH == "/runs/{run_id}/events"


# --- The lookup -------------------------------------------------------------------------------


def started(store: MemoryStore, run_id: str = "app-1", status: str = "started") -> None:
    store.register("alice", "hash", "1")
    store.add_run(1, run_id, status=status)


@pytest.mark.parametrize("state", ["started", "interrupted"])
def test_the_lookup_writes_the_end_the_agent_host_shows(state: str) -> None:
    store, events = MemoryStore(), AgentHostEvents()
    started(store, status=state)
    events.ended("app-1", "run_failed", restarts=3)
    assert runs.look_up(store, events, "app-1") is True
    (run,) = store.runs(1)
    assert (run.status, run.restarts) == ("run_failed", 3)
    assert run.ended_at is not None


@pytest.mark.parametrize(
    "reply",
    [
        None,  # a 404: the agent host never saw the run, which is not evidence
        httpx.ReadTimeout("no answer within the bound"),
        httpx.ConnectError("no connection"),
        httpx.RemoteProtocolError("the connection broke"),
        START,
    ],
)
def test_any_other_outcome_of_the_lookup_leaves_the_row_as_it_is(
    reply: str | Exception | None,
) -> None:
    store, events = MemoryStore(), AgentHostEvents()
    started(store)
    if reply is not None:
        events.replies["app-1"] = reply
    assert runs.look_up(store, events, "app-1") is False
    (run,) = store.runs(1)
    assert (run.status, run.ended_at) == ("started", None)


def test_a_5xx_of_the_agent_host_is_not_evidence() -> None:
    store, events = MemoryStore(), AgentHostEvents()
    started(store)
    request = httpx.Request("GET", "http://agent-host:8003/runs/app-1/events")
    events.replies["app-1"] = httpx.HTTPStatusError(
        "500", request=request, response=httpx.Response(500, request=request)
    )
    assert runs.look_up(store, events, "app-1") is False
    assert store.not_ended() == ["app-1"]


def test_of_two_writers_of_the_end_the_second_changes_nothing() -> None:
    store, events = MemoryStore(), AgentHostEvents()
    started(store)
    assert store.end_run("app-1", "run_complete", 0) is True
    (first,) = store.runs(1)
    events.ended("app-1", "run_failed", restarts=4)
    assert runs.look_up(store, events, "app-1") is False
    assert store.runs(1) == [first]


def test_the_end_is_one_of_the_two_ended_states() -> None:
    store = MemoryStore()
    started(store)
    with pytest.raises(ValueError, match="interrupted"):
        store.end_run("app-1", "interrupted", None)


def test_the_lookup_logs_the_run_and_the_error_s_class_never_its_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store, events = MemoryStore(), AgentHostEvents()
    started(store)
    events.replies["app-1"] = httpx.ConnectError("the message of the error")
    with caplog.at_level(logging.DEBUG):
        runs.look_up(store, events, "app-1")
    assert "app-1" in caplog.text and "ConnectError" in caplog.text
    assert "the message of the error" not in caplog.text


# --- AC4: ownership ---------------------------------------------------------------------------


def two_users(api: Api) -> tuple[User, User]:
    """Alice with one ended run and its ledger entries, and Bob with none."""
    alice, bob = api.user("alice"), api.user("bob")
    api.store.add_run(api.user_id(alice), "app-alice", amount_cents=1250, recipient=RECIPIENT)
    api.store.end_run("app-alice", "run_complete", 0)
    api.store.add_entry("payments", "app-alice")
    api.store.add_entry("email", "app-alice")
    return alice, bob


def test_a_user_reads_their_run_with_its_proposal_and_its_ledger_entries(api: Api) -> None:
    alice, _ = two_users(api)
    reply = api.request("GET", "/api/runs/app-alice", user=alice)
    assert reply.status_code == 200
    run = reply.json()
    assert (run["run_id"], run["status"], run["restarts"]) == ("app-alice", "run_complete", 0)
    assert (run["amount_cents"], run["recipient"]) == (1250, RECIPIENT)
    assert (run["fix"], run["fault"]) == ("both", "none")
    assert [entry["tool"] for entry in run["ledger"]] == ["payments.charge", "email.send"]
    assert all("args_hash" not in entry for entry in run["ledger"])
    listed = api.request("GET", "/api/runs", user=alice).json()["runs"]
    assert [item["run_id"] for item in listed] == ["app-alice"]
    assert listed[0]["recipient"] == RECIPIENT


def test_no_route_shows_a_user_another_s_run(api: Api) -> None:
    alice, bob = two_users(api)
    never = api.request("GET", "/api/runs/app-never-existed", user=bob)
    other = api.request("GET", "/api/runs/app-alice", user=bob)
    # Another user's run is answered exactly as an id that does not exist.
    assert (other.status_code, other.json()) == (404, {"error": "not_found"})
    assert (other.status_code, other.content) == (never.status_code, never.content)
    assert sorted(other.headers.items()) == sorted(never.headers.items())
    assert api.request("GET", "/api/runs", user=bob).json() == {"runs": []}
    assert RECIPIENT not in other.text
    # The owner still reads it.
    assert api.request("GET", "/api/runs/app-alice", user=alice).status_code == 200


def routes_with_a_run_id(api: Api) -> list[tuple[str, str]]:
    """Every route of the application whose path takes a run id, with each of its methods."""
    found = []
    for route in api.app.routes:
        path = getattr(route, "path", "")
        if "{run_id}" in path:
            found.extend((method, path) for method in sorted(getattr(route, "methods", [])))
    return found


def test_every_route_that_takes_a_run_id_answers_another_s_run_as_unknown(api: Api) -> None:
    alice, bob = two_users(api)
    routes = routes_with_a_run_id(api)
    assert ("GET", "/api/runs/{run_id}") in routes
    for method, path in routes:
        if method == "HEAD":
            continue
        other = api.request(method, path.format(run_id="app-alice"), user=bob)
        never = api.request(method, path.format(run_id="app-never-existed"), user=bob)
        assert other.status_code == never.status_code == 404, (method, path)
        assert other.content == never.content, (method, path)
    assert alice.token != bob.token


def test_another_s_run_is_not_looked_up_at_the_agent_host(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    api.store.add_run(api.user_id(alice), "app-alice")
    api.request("GET", "/api/runs/app-alice", user=bob)
    api.request("GET", "/api/runs", user=bob)
    assert api.events.asked == []


def test_a_user_cannot_act_on_another_s_run_by_deleting_their_own_account(api: Api) -> None:
    alice, bob = two_users(api)
    api.store.add_row("checkpoints", "app-alice", RECIPIENT)
    reply = api.request("DELETE", "/api/account", user=bob, body={"password": bob.password})
    assert reply.status_code == 204
    assert api.store.rows["checkpoints"] == [("app-alice", RECIPIENT)]
    assert api.request("GET", "/api/runs/app-alice", user=alice).status_code == 200


def test_a_run_id_that_is_no_run_id_is_unknown_and_not_repeated(api: Api) -> None:
    alice, _ = two_users(api)
    reply = api.request("GET", "/api/runs/..%2Fetc%20passwd", user=alice)
    assert (reply.status_code, reply.json()) == (404, {"error": "not_found"})
    assert "passwd" not in reply.text


@pytest.mark.parametrize("path", ["%00", "app-1%00", "-app", "a" * 65, "caf%C3%A9", "app%201"])
def test_an_id_that_no_run_can_have_is_unknown_without_asking_the_store(
    api: Api, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    # Postgres refuses a NUL in a value: asked with one, the store would fail, not find nothing.
    alice, _ = two_users(api)
    asked: list[str] = []

    def run(user_id: int, run_id: str) -> None:
        asked.append(run_id)

    monkeypatch.setattr(api.store, "run", run)
    reply = api.request("GET", f"/api/runs/{path}", user=alice)
    assert (reply.status_code, reply.json()) == (404, {"error": "not_found"})
    assert asked == []


# --- The lookup at each read of a run's status -------------------------------------------------


def test_a_run_another_writer_ends_during_the_lookup_is_shown_ended(api: Api) -> None:
    # The wait for the run's answer (ticket 5.5) and the lookup may both write the end.
    alice = api.user("alice")
    api.store.add_run(api.user_id(alice), "app-1")
    api.events.ended("app-1", "run_complete", restarts=1)
    answered = api.events.__call__

    def ended_meanwhile(run_id: str) -> str:
        assert api.store.end_run(run_id, "run_complete", 1) is True
        return answered(run_id)

    api.app.state.eoa = dataclasses.replace(api.app.state.eoa, events=ended_meanwhile)
    shown = api.request("GET", "/api/runs/app-1", user=alice).json()
    assert (shown["status"], shown["restarts"]) == ("run_complete", 1)


def test_reading_a_run_looks_it_up_and_shows_the_end_the_agent_host_holds(api: Api) -> None:
    alice = api.user("alice")
    api.store.add_run(api.user_id(alice), "app-1")
    first = api.request("GET", "/api/runs/app-1", user=alice).json()
    assert (first["status"], first["ended_at"]) == ("started", None)
    api.events.ended("app-1", "run_complete", restarts=1)
    second = api.request("GET", "/api/runs/app-1", user=alice).json()
    assert (second["status"], second["restarts"]) == ("run_complete", 1)
    assert second["ended_at"] == api.clock.now.isoformat()
    assert api.events.asked == ["app-1", "app-1"]
    # An ended run is not looked up again.
    api.request("GET", "/api/runs/app-1", user=alice)
    assert api.events.asked == ["app-1", "app-1"]


def test_listing_the_runs_looks_up_each_of_the_user_s_runs_that_is_not_ended(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    api.store.add_run(api.user_id(alice), "app-1")
    api.store.add_run(api.user_id(alice), "app-2", status="interrupted")
    api.store.add_run(api.user_id(alice), "app-3", status="run_failed")
    api.store.add_run(api.user_id(bob), "app-4")
    api.events.ended("app-2", "run_failed")
    listed = api.request("GET", "/api/runs", user=alice).json()["runs"]
    assert sorted(api.events.asked) == ["app-1", "app-2"]
    assert {run["run_id"]: run["status"] for run in listed} == {
        "app-1": "started",
        "app-2": "run_failed",
        "app-3": "run_failed",
    }


def test_the_runs_that_are_not_ended_are_named_for_one_user_or_for_all() -> None:
    store = MemoryStore()
    store.add_run(1, "app-1")
    store.add_run(2, "app-2", status="interrupted")
    store.add_run(2, "app-3", status="run_complete")
    assert store.not_ended(1) == ["app-1"]
    assert store.not_ended(2) == ["app-2"]
    assert store.not_ended() == ["app-1", "app-2"]
