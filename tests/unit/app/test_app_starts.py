"""Sending a confirmed run, and what its row says afterwards (ticket 5.5, #169, AC2 and AC8; ADR
0012, Section 2, steps 3 and A run's states).

A run is sent to the agent host once and never again. Its row is ended by the agent host's
answer, by the lookup, or because the run was never sent; every other outcome is `interrupted`.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from app_fakes import AgentHostEvents, Clock

from eoa.app import runs
from eoa.app.starts import Starter
from eoa.app.store import MemoryStore
from eoa.runtime.client import RUN_TIMEOUT_S
from eoa.services.contract import RunConfig, Variants

ADDRESS = "ada@example.org"
CONFIG = RunConfig(
    run_id="app-1",
    durability="sync",
    fault="T4",
    fix="both",
    amount_cents=1250,
    recipient=ADDRESS,
)
URL = "http://agent-host:8003/runs"


def answered(status: int, body: Any = None) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", URL)
    reply = httpx.Response(status, request=request, json=body or {"error": ADDRESS})
    return httpx.HTTPStatusError(f"{status} for {ADDRESS}", request=request, response=reply)


class AgentHost:
    """A stand-in for both peers: the services' variants and `POST /runs`, in the order asked."""

    def __init__(self, answer: Any = None, variants: Exception | None = None) -> None:
        ended = {"run_id": "app-1", "status": "run_complete", "restarts": 1}
        self.answer = ended if answer is None else answer
        self.variants = variants
        self.calls: list[tuple[str, Any]] = []

    def set_variants(self, config: RunConfig) -> None:
        self.calls.append(("variants", config.service_variants()))
        if self.variants is not None:
            raise self.variants

    def send(self, config: RunConfig) -> Any:
        self.calls.append(("run", config))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def store_with_the_run() -> MemoryStore:
    store = MemoryStore(Clock())
    store.register("alice", "hash", "1")
    store.add_run(1, "app-1", fault="T4")
    return store


def perform(host: AgentHost) -> tuple[str, int | None, bool]:
    """The row after the run was performed: its status, its restarts, and whether it is ended."""
    store = store_with_the_run()
    Starter(store, host.set_variants, host.send).perform(CONFIG)
    (run,) = store.runs(1)
    return run.status, run.restarts, run.ended_at is not None


# --- what is sent ------------------------------------------------------------------------------


def test_the_variants_are_set_before_the_run_is_sent_once_with_its_input() -> None:
    host = AgentHost()
    assert perform(host) == ("run_complete", 1, True)
    on = Variants(dedup="on", readback="on")
    assert host.calls == [("variants", {"payments": on, "email": on}), ("run", CONFIG)]
    sent = host.calls[1][1].to_json()
    assert (sent["amount_cents"], sent["recipient"]) == (1250, ADDRESS)
    assert sent["durability"] == "sync"


def test_the_wait_for_the_run_s_answer_is_the_run_s_and_the_lookup_s_is_its_own() -> None:
    assert RUN_TIMEOUT_S == 300.0
    assert runs.LOOKUP_TIMEOUT_S == 5.0


# --- case 1: the agent host answered -------------------------------------------------------------


def test_a_200_ends_the_run_with_its_status_and_its_restarts() -> None:
    failed = {"run_id": "app-1", "status": "run_failed", "restarts": 3}
    assert perform(AgentHost(failed)) == ("run_failed", 3, True)


def test_a_422_is_a_run_that_was_refused_before_a_worker_started() -> None:
    assert perform(AgentHost(answered(422))) == ("run_failed", None, True)


# --- case 3: the run was never sent ---------------------------------------------------------------


@pytest.mark.parametrize(
    "error", [httpx.ConnectError("refused"), httpx.ReadTimeout("late"), LookupError("no address")]
)
def test_a_run_whose_variants_could_not_be_set_is_not_sent_and_has_failed(error: Exception) -> None:
    host = AgentHost(variants=error)
    assert perform(host) == ("run_failed", None, True)
    assert [name for name, _ in host.calls] == ["variants"]


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.ConnectTimeout("late")])
def test_a_run_whose_connection_was_never_made_has_failed(error: Exception) -> None:
    host = AgentHost(error)
    assert perform(host) == ("run_failed", None, True)
    assert [name for name, _ in host.calls] == ["variants", "run"], "it is not sent again"


# --- everything else is interrupted, and ended by the agent host's events alone --------------------


OTHER_OUTCOMES = [
    httpx.ReadTimeout("the wait ended"),
    httpx.WriteTimeout("late"),
    httpx.ReadError("the connection broke"),
    httpx.RemoteProtocolError("closed"),
    answered(409),
    answered(404),
    answered(500),
    answered(503),
    RuntimeError("anything else"),
    {"run_id": "app-1", "status": "started", "restarts": 0},
    {"run_id": "app-2", "status": "run_complete", "restarts": 0},
    ["run_complete"],
]


@pytest.mark.parametrize("outcome", OTHER_OUTCOMES)
def test_any_other_outcome_is_interrupted_and_the_run_is_not_sent_again(outcome: Any) -> None:
    host = AgentHost(outcome)
    assert perform(host) == ("interrupted", None, False)
    assert [name for name, _ in host.calls] == ["variants", "run"]


def test_a_run_whose_wait_ended_is_ended_only_by_the_agent_host_s_events() -> None:
    store, events = store_with_the_run(), AgentHostEvents()
    host = AgentHost(httpx.ReadTimeout("the wait ended"))
    Starter(store, host.set_variants, host.send).perform(CONFIG)
    # No passing of time and no 404 ends it: it stays in flight.
    clock = store.clock
    assert isinstance(clock, Clock)
    clock.advance(30 * 24 * 3600)
    assert runs.look_up(store, events, "app-1") is False
    assert store.not_ended() == ["app-1"]
    events.ended("app-1", "run_complete", restarts=1)
    assert runs.look_up(store, events, "app-1") is True
    (run,) = store.runs(1)
    assert (run.status, run.restarts) == ("run_complete", 1)


def test_an_end_the_lookup_wrote_first_is_not_changed_by_the_wait() -> None:
    for outcome in (httpx.ReadTimeout("late"), {"run_id": "app-1", "status": "run_failed"}):
        store = store_with_the_run()
        assert store.end_run("app-1", "run_complete", 1) is True
        host = AgentHost(outcome)
        Starter(store, host.set_variants, host.send).perform(CONFIG)
        (run,) = store.runs(1)
        assert (run.status, run.restarts) == ("run_complete", 1)


def test_restarts_that_are_no_count_are_written_as_none() -> None:
    for restarts in ("2", True, -1, None):
        body = {"run_id": "app-1", "status": "run_complete", "restarts": restarts}
        assert perform(AgentHost(body)) == ("run_complete", None, True)


# --- at the start of the application ---------------------------------------------------------------


def test_at_the_start_every_run_left_started_becomes_interrupted() -> None:
    store = MemoryStore()
    for index, status in enumerate(("started", "interrupted", "run_complete", "run_failed")):
        store.add_run(index, f"app-{index}", status=status)
    assert store.interrupt_started() == 1
    assert [run.status for _, run in store.run_rows.values()] == [
        "interrupted",
        "interrupted",
        "run_complete",
        "run_failed",
    ]
    assert store.not_ended() == ["app-0", "app-1"]


# --- the thread ------------------------------------------------------------------------------------


def test_a_start_returns_at_once_and_the_run_goes_on_in_a_thread_that_holds_no_exit() -> None:
    store = store_with_the_run()
    release, seen = threading.Event(), []

    def send(config: RunConfig) -> dict[str, Any]:
        seen.append(threading.current_thread())
        assert release.wait(10)
        return {"run_id": config.run_id, "status": "run_complete", "restarts": 0}

    starter = Starter(store, lambda config: None, send)
    starter(CONFIG)
    assert store.runs(1)[0].status == "started"
    release.set()
    deadline = threading.Event()
    for _ in range(200):
        if store.not_ended() == []:
            break
        deadline.wait(0.05)
    assert store.runs(1)[0].status == "run_complete"
    # A process that stops does not wait 300 s for it.
    assert [thread.daemon for thread in seen] == [True]


def test_a_thread_that_cannot_start_is_a_run_that_was_never_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse)
    store, host = store_with_the_run(), AgentHost()
    Starter(store, host.set_variants, host.send)(CONFIG)
    assert host.calls == []
    assert store.runs(1)[0].status == "run_failed"


# --- the log ---------------------------------------------------------------------------------------


def test_the_log_names_the_run_and_the_error_s_class_and_nothing_of_the_input(
    caplog: pytest.LogCaptureFixture,
) -> None:
    hosts: list[Callable[[], AgentHost]] = [
        AgentHost,
        lambda: AgentHost(answered(422)),
        lambda: AgentHost(answered(500)),
        lambda: AgentHost(httpx.ReadError(ADDRESS)),
        lambda: AgentHost(variants=httpx.ConnectError(ADDRESS)),
    ]
    with caplog.at_level(logging.DEBUG):
        for host in hosts:
            perform(host())
    assert "run app-1" in caplog.text and "ReadError" in caplog.text
    assert ADDRESS not in caplog.text and "1250" not in caplog.text


def test_a_store_that_fails_is_logged_by_its_class_and_ends_the_thread_quietly(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, host = store_with_the_run(), AgentHost()

    def fails(*args: object) -> bool:
        raise ConnectionError(ADDRESS)

    monkeypatch.setattr(store, "end_run", fails)
    Starter(store, host.set_variants, host.send).perform(CONFIG)
    assert "ConnectionError" in caplog.text and ADDRESS not in caplog.text
    assert store.not_ended() == ["app-1"], "the lookup reads its end later"
