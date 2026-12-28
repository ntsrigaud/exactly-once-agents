"""The example of `docs/integrating-the-fix.md`: an agent that takes a deposit for a booking.

The guide shows this file's own lines (`tests/unit/test_integration_guide_text.py`), and
`test_integration_guide.py`, beside it, runs them on the real payments service and Postgres.
A change here is a change to the guide. Nothing of this project's workload is used.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, TypedDict

import httpx
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from eoa.effects import Effectful, IntentStore, Switches
from eoa.runtime.postgres import ensure_intent_table, open_intents
from eoa.services.ledger import Effect

DEPOSIT_CENTS_PER_NIGHT = 2500


class Booking(TypedDict, total=False):
    booking_id: str
    nights: int
    deposit_cents: int
    payment_id: int


# A tool that pays: it takes the booking's id and the arguments, and returns the payment's id.
Pay = Callable[[str, Mapping[str, Any]], int]

RETRY = RetryPolicy(
    max_attempts=3,
    initial_interval=0.05,
    retry_on=(httpx.NetworkError, httpx.RemoteProtocolError),
)


def build(pay: Pay, retry: RetryPolicy | None = RETRY) -> StateGraph[Booking]:
    def decide(state: Booking) -> Booking:  # your model's decision goes here
        return {"deposit_cents": state["nights"] * DEPOSIT_CENTS_PER_NIGHT}

    def deposit(state: Booking) -> Booking:
        return {"payment_id": pay(state["booking_id"], {"amount_cents": state["deposit_cents"]})}

    graph = StateGraph(Booking)
    graph.add_node("decide", decide)
    graph.add_node("deposit", deposit, retry_policy=retry)
    graph.add_edge(START, "decide")
    graph.add_edge("decide", "deposit")
    graph.add_edge("deposit", END)
    return graph


def plain_pay(http: httpx.Client) -> Pay:
    def pay(booking_id: str, args: Mapping[str, Any]) -> int:
        reply = http.post("/effects", json={"run_id": booking_id, "args": dict(args)})
        reply.raise_for_status()
        return int(reply.json()["effect_id"])

    return pay


def protected_pay(http: httpx.Client, intents: IntentStore) -> Pay:
    def send(booking_id: str, args: Mapping[str, Any], key: str) -> Effect:
        body = {"run_id": booking_id, "args": dict(args)}
        reply = http.post("/effects", json=body, headers={"Idempotency-Key": key})
        reply.raise_for_status()
        return Effect.from_json(reply.json())

    def read_back(booking_id: str, key: str) -> list[Effect]:
        reply = http.get("/effects", params={"run_id": booking_id, "key": key})
        reply.raise_for_status()
        return [Effect.from_json(row) for row in reply.json()["effects"]]

    effectful = Effectful(Switches(intent_log=True, read_back=True, server_dedup=True), intents)
    return effectful("payments.charge", read_back)(send)


def create_tables(dsn: str) -> None:
    with PostgresSaver.from_conn_string(dsn) as saver:
        saver.setup()
    ensure_intent_table(dsn)


def run(agent: StateGraph[Booking], saver: PostgresSaver, booking_id: str, nights: int) -> Booking:
    graph = agent.compile(checkpointer=saver)
    thread = {"configurable": {"thread_id": booking_id}}
    known = saver.get_tuple(thread) is not None
    graph.invoke(None if known else {"booking_id": booking_id, "nights": nights}, thread)
    return graph.get_state(thread).values


def take_deposit(dsn: str, service: str, booking_id: str, nights: int) -> Booking:
    with (
        httpx.Client(base_url=service, timeout=10.0) as http,
        PostgresSaver.from_conn_string(dsn) as saver,
        open_intents(dsn) as intents,
    ):
        return run(build(protected_pay(http, intents)), saver, booking_id, nights)
