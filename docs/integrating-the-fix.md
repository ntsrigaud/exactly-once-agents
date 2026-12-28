# Adding the Fix to Your Own Agent

This guide is for you if you have an agent built on LangGraph, with tools that pay, send or order something, and you do not want a crash or a lost reply to make it pay twice. You need to know LangGraph and nothing of this project.

## When an Agent Repeats a Call

A tool sends a payment. The service takes the money, but the agent never saves the answer: the connection broke, or the agent's process died. From the agent's side this looks the same as a payment that never happened. If the node runs again, it pays again.

LangGraph does not run a failed node again by itself. The second try comes from one of two places, both of them yours:

- **A retry policy** you set on the node (`retry_policy=`). When the call fails with an error the policy covers, LangGraph runs the whole node again, in the same process.
- **A restart.** The process died or the graph raised an error, and something (you, a supervisor, your platform) runs the same thread again. LangGraph then runs every node whose result it had not saved. With durability `exit`, a process that is killed has saved nothing, so every node runs again.

## Which Calls Need the Fix

- **They need it** when doing the call twice does harm: a payment, an email, an order, a booking, any request that creates something new.
- **They do not need it** when a second call changes nothing: reading, searching, or setting a value to what it already is.

## What the Fix Does

It has two halves, and one key that joins them. The key is made from the thread's id, the step, the node and the position of the call in the node. A node that runs again therefore sends the same key, and another step sends another one.

- **At the agent: the intent log and read-back.** Before each call, the agent writes "I am about to make this call" to a table in Postgres. After the answer, it adds the answer. When the node runs again and the answer is there, the agent uses it and calls nobody. When only the first note is there, it asks the service: "did you do the call with this key?"
- **At the service: the stored reply.** The service saves its reply together with the payment. When a key comes a second time, it sends the saved reply and does not pay again.

In our experiment, runs without the fix paid twice after a lost reply, in 30 runs of 30 under each setting. With either half, or with both, none of the runs did ([RESULTS.md](../RESULTS.md)). Use both if you can: the agent's half alone has a gap (Limits, below).

## The Example

The agent takes a deposit for a booking. All the code here is from [tests/integration/example_agent.py](../tests/integration/example_agent.py), which our tests run against a payment service that loses its first reply: the plain tool pays twice, the protected one pays once.

This repository is not a package you can install. Put its `src` directory on your `PYTHONPATH`, and install the versions listed under Limits.

```python
from collections.abc import Callable, Mapping
from typing import Any, TypedDict

import httpx
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from eoa.effects import Effectful, IntentStore, Switches
from eoa.runtime.postgres import ensure_intent_table, open_intents
from eoa.services.ledger import Effect
```

**The graph.** One node decides, and a later node pays. Keep them apart: the paying node must read its arguments from the saved state, so that it sends the same ones when it runs again. Here the retry policy covers lost connections.

```python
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
```

**The tool without the fix.** After a lost reply, the retry sends a second payment.

```python
def plain_pay(http: httpx.Client) -> Pay:
    def pay(booking_id: str, args: Mapping[str, Any]) -> int:
        reply = http.post("/effects", json={"run_id": booking_id, "args": dict(args)})
        reply.raise_for_status()
        return int(reply.json()["effect_id"])

    return pay
```

**The tool with the fix.** You write two functions: `send` makes the call with the key it is given, and `read_back` asks the service for what it did under a key. `Effectful` does the rest. Make one `Effectful` when the agent starts and use it for all its tools, since it counts the calls of a node.

```python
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
```

The three switches say what you have. Set `read_back` or `server_dedup` to `False` when your service does not offer it. Never set `server_dedup=True` for a service that does not recognise a repeated key: the agent would then send again and pay twice.

**Starting it.** Call `create_tables` once. `run` starts a booking or continues it: when the thread is known, it passes `None`, so LangGraph goes on from what it saved. Passing the input again to a known thread would run the graph at new steps, with new keys, and the fix would not see that the payment is the same one.

```python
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
```

**What the example still takes from our experiment:**

- `eoa.runtime.postgres`, which holds the intent log on Postgres, also loads our crash tests and our workload. They do nothing here. To avoid them, write your own store with the two methods of `IntentStore` (`src/eoa/effects/intents.py`).
- `send` and `read_back` must return our `Effect`, a row with six fields: `effect_id`, `tool`, `args_hash`, `idempotency_key`, `run_id` and `committed_at`. The id must be a whole number. If your service answers something else, build the `Effect` yourself; if its ids are text, `_stored_effect_id` in `src/eoa/effects/effectful.py` must be changed, as it refuses them.
- Our payment service does its half only for runs it was told to, through `PUT /runs/{run_id}/variants`. The test does that before it starts the agent. In a service of your own, leave it always on.

## What the Service Must Do

A service that does its half reads the key from the `Idempotency-Key` header and answers like this (ours is `src/eoa/services/dedup.py`):

| The request | The answer | What was done |
|---|---|---|
| A new key | 200 and the reply | The payment and the saved reply are written in one database transaction: both or neither |
| A known key, same arguments | 200 and the saved reply, byte for byte | Nothing |
| A known key, other arguments or another run | 422, `key_reused` | Nothing |
| A key whose first call is still running | 409, `in_flight`, after waiting 3 seconds | Nothing; send the same call with the same key later |
| No key | 400, `missing_key` | Nothing |
| Arguments that are not valid | 422 and the list of errors | Nothing |
| Any failure on the way | 500 | Both rows or none; the sender cannot tell which, and sends the same key again |

For read-back it also answers `GET /effects?run_id=...&key=...` with the payments made under the key, oldest first, or an empty list. The `args_hash` of each must be the one `eoa.services.ledger.args_hash` gives for the arguments that were sent, or the agent stops with `IntentMismatch`. A 404 means "I do not offer read-back".

The example retries lost connections only. A 409, a 500 or a timeout ends the run with an error, and the next start of the thread continues with the same key.

### With a Payment Provider

**We tried no real provider.** This part compares our service with what Stripe wrote on two pages, read on 2026-12-28: [Idempotent requests](https://docs.stripe.com/api/idempotent_requests) and [its page on low-level errors](https://docs.stripe.com/error-low-level).

- **The key fits.** Stripe takes it in the same header, `Idempotency-Key`, and in API v1 every `POST` accepts one, of at most 255 characters. Ours has 32. Stripe suggests a random key, or one derived from an object such as a shopping cart. Ours is derived, because a restarted agent must find it again.
- **No personal data.** Stripe asks you not to use an email address or a personal identifier as a key. Our key is a hash that includes the thread's id, so do not use an email address as a thread id either.
- **A key does not last for ever.** Stripe removes a v1 key automatically once it is at least 24 hours old, and then takes the same key for a new request; for API v2 it names a window of 30 days. Our service never removes one. If your agent can be restarted later than that, do not count on the provider's half.
- **A 500 is saved.** In API v1, Stripe saves the status and body of the first request once its work has begun, and a retry gets the same answer, a 500 included. It says to treat the result of a 500 as unknown. Our service saves successful replies only. So with Stripe, sending the key again after a 500 may only bring the 500 back, and you must find out in another way whether the payment was made.
- **A 409** can mean, as with ours, that a request with the same key is still running: wait, then send the same key and the same parameters. A new key could pay twice.
- **Other parameters under a known key** are an error for both. Ours is a 422; the two pages give no status for Stripe's.

If your provider has no way to look up a call by its key, use `Switches(intent_log=True, read_back=False, server_dedup=True)`: after a lost reply the agent sends the same key again and relies on the provider alone.

## Limits

- **Versions.** We measured with Python 3.12 and exactly these: `langgraph` 1.3.4, `langgraph-checkpoint` 4.4.1, `langgraph-checkpoint-postgres` 3.3.0, `langchain-core` 1.9.6, `httpx` 0.29.0, `psycopg` 3.3.10. The step and the path in the key are LangGraph's internal data and not a promised interface, so check again before you use another version.
- **One call per node.** Every run we measured makes one call each time a node runs. Two calls in one node get two keys, which a unit test shows, but only if the node makes them in the same order each time. We did not try the fix with subgraphs, `Send` or async nodes. Two calls of the same subgraph can get the same key.
- **The agent's half alone has a gap** (we call it `client`). The agent asks the service, hears "no payment", and sends again. If the first request was only slow and is carried out after that, there are two payments. This can happen after the agent's own timeout, or when it dies just after sending. Our tests produce it; the service's half closes it ([ADR 0007](./adr/0007-fix-protocol-intent-log-and-server-dedup.md), Section 7).
- **Our service forgets when it restarts.** It keeps in memory which runs it must protect. After a restart in the middle of a run it carries out a repeated call again, although the saved reply is still in its database (ADR 0007, Section 7). This is a limit of our test service; do not copy it.
- **Some effects cannot be read back**, such as an email handed to a mail server that knows no keys. With neither read-back nor a service that recognises the key, the agent stops with `UnknownOutcome` and does not send again: a person must look. The fix then prevents the second email, but it cannot finish the run.
- **The decision must stay the same.** If the node runs again with other arguments, the agent stops with `IntentMismatch` and sends nothing. With durability `exit`, a killed process loses the model's decision, and a model that then decides something else ends there.
- **One thread, one job, one process.** Use a new thread id for each piece of work, and never use an old one again after deleting its checkpoints: its keys would be known already. Run at most one process per thread at a time, since the intent log takes no lock.
