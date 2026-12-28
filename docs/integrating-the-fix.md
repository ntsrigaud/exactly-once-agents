# Adding the Fix to Your Own Agent

How to keep a crash or a lost reply from making your LangGraph agent pay, send or order something twice.

**The steps:**

1. Decide in one node, save that step, and make one paying call in a later one.
2. Write `send` and, if the service can look up a key, `read_back`. Wrap them with `Effectful`, its switches set to what the service really does.
3. Create the tables once.
4. Let every error of the paying tool leave the node; never hand it to the model as text.
5. Give each job its own thread id, and start a known thread with `None`.
6. If the service forgets keys, check for old open calls before a restart.
7. Lose a reply on purpose in a test, and count the payments.

## When an Agent Repeats a Call

A tool sends a payment. The service takes the money, but the connection breaks or the process dies before the agent saves the answer. If it calls again, it pays again.

LangGraph does not run a failed node again by itself. The second try comes from your side:

- **A retry policy** you set on the node (`retry_policy=`). On an error the policy covers, LangGraph runs the whole node again, in the same process.
- **A restart.** The process died or the graph raised an error, and the same thread is run again. LangGraph then runs every node whose result it had not saved.
- **A pause or an old checkpoint.** A node that stopped at `interrupt()` runs again from its first line when you resume it, and a run from an older checkpoint repeats the nodes after it. We tested neither.
- **The model.** Your code catches the tool's error and gives it to the model as text, and the model calls the tool again. **The fix does not cover this:** the new call is at a later step, so it has a new key and can pay twice (`test_an_error_told_to_the_model_pays_twice_with_both_halves_on`). Calling again inside the node also takes a new key (`test_ac2_one_tool_called_twice_gets_two_indexes_and_a_call_that_raises_uses_its_own`). Let a failed or unknown outcome leave the node as an error: the retry policy or the next start then repeats the call with its old key.

## Which Calls Need the Fix

- **Those that do harm when made twice**: a payment, an email, an order.
- **Not those that change nothing the second time**: reading, searching, setting a value.

## What the Fix Does

It has two halves, joined by one key. The key is made from the thread's id, the step's number, the node's name, its path in the graph, and the position of the call in the node. A node that runs again at its step sends the same key; any other call sends another.

- **At the agent: the intent log and read-back.** Before each call, the agent writes its intent to a table in Postgres, and afterwards it adds the answer. When the node runs again, the agent uses that answer and calls nobody. If there is none, the call is open, and the agent asks the service: "did you do the call with this key?"
- **At the service: the stored reply.** The service saves its reply together with the payment. When a key comes a second time, it sends the saved reply and does not pay again.

In our experiment, 30 runs of 30 without the fix paid twice after a lost reply, under each setting. With either half, or both, none of the runs did; 0 of 30 does not exclude a rate of up to about 11 % ([RESULTS.md](../RESULTS.md)). Use both: the agent's half alone has a gap (Limits).

## The Example

The agent takes a deposit for a booking. The code is from [tests/integration/example_agent.py](../tests/integration/example_agent.py), which our tests run against a payment service that loses its first reply: the plain tool pays twice, the protected one pays once.

The repository is not an installable package: put its `src` on your `PYTHONPATH`, and install the versions under Limits. `psycopg` needs the system's `libpq`, or its own `binary` extra.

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

**The graph.** One node decides and a later node pays, so the paying node reads the same arguments from the saved state when it runs again.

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

**The tool without the fix.**

```python
def plain_pay(http: httpx.Client) -> Pay:
    def pay(booking_id: str, args: Mapping[str, Any]) -> int:
        reply = http.post("/effects", json={"run_id": booking_id, "args": dict(args)})
        reply.raise_for_status()
        return int(reply.json()["effect_id"])

    return pay
```

**The tool with the fix.** `send` makes the call with the key it is given, and `read_back` asks the service what it did under a key. Make one `Effectful` per process for all the tools: it counts the calls of a node.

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

Set `read_back` or `server_dedup` to `False` when your service does not offer it. Never set `server_dedup=True` for a service that does not recognise a repeated key: the agent could send again and pay twice.

**Starting it.** Call `create_tables` once. `run` starts a booking, or continues a known one by passing `None`. Passing the input again would run the graph at new steps, with new keys, and could pay twice. `run` leaves out `durability="sync"`, which is safe here: the steps are fixed, so a lost decision is made again at the same step, and a changed amount stops with `IntentMismatch`; an agent that chooses its steps needs it (Limits).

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

- `eoa.runtime.postgres` also loads our crash tests and workload. To avoid them, write your own store with the two methods of `IntentStore` (`src/eoa/effects/intents.py`).
- `send` and `read_back` must return our `Effect` (`src/eoa/services/ledger.py`): build it from what your service answers. Its `effect_id` must be a whole number: for text ids, change `_stored_effect_id` in `src/eoa/effects/effectful.py`.
- Our service does its half only for runs it was told to, through `PUT /runs/{run_id}/variants`, and forgets them when it restarts. In your own service, leave it on.

## What the Service Must Do

A service that does its half reads the key from the `Idempotency-Key` header and answers like this (ours is `src/eoa/services/dedup.py`):

| The request | The answer | What was done |
|---|---|---|
| A new key | 200 and the reply | The payment and the saved reply are written in one database transaction |
| A known key, same arguments | 200 and the saved reply, byte for byte | Nothing |
| A known key, other arguments or another run | 422, `key_reused` | Nothing |
| A key whose first call is still running | 409, `in_flight`, after waiting 3 seconds | Nothing; send the same call and key later |
| No key | 400, `missing_key` | Nothing |
| Arguments that are not valid | 422 and the list of errors | Nothing |
| Any failure on the way | 500 | Both rows or none; the sender cannot tell which, and sends the same key again |

For read-back it also answers `GET /effects?run_id=...&key=...` with the payments made under the key, oldest first, or an empty list. The `args_hash` of each must be the one `eoa.services.ledger.args_hash` gives for the arguments sent, or the agent stops with `IntentMismatch`. A 404 means "I do not offer read-back".

The example retries lost connections only. After a 409, a 500 or a timeout, the next start of the thread continues with the same key.

### With a Payment Provider

**We tried no real provider.** We compare our service with two pages of Stripe, read on 2026-12-28: [Idempotent requests](https://docs.stripe.com/api/idempotent_requests) and [its page on low-level errors](https://docs.stripe.com/error-low-level).

- **The key fits.** Stripe takes it in the same header, `Idempotency-Key`, and in API v1 every `POST` accepts one, of at most 255 characters. Ours has 32.
- **No personal data.** Stripe asks you not to use an email address or a personal identifier as a key. Our key is a hash that includes the thread's id, so do not use an email address as a thread id either.
- **A key does not last for ever.** Stripe removes a v1 key once it is at least 24 hours old, and then takes the same key for a new request; for API v2 it names a window of 30 days.
- **A 500 is saved.** In API v1, once the first request's work has begun, a retry gets its status and body, a 500 included. So each new start of the thread meets the same 500. Stripe says to treat its result as unknown; our advice is to look up the payment in another way. Our service saves successful replies only.
- **A 409** can mean, as with ours, that a request with the same key is still running.
- **Other parameters under a known key** are an error for both.

If your provider cannot look up a call by its key, use `Switches(intent_log=True, read_back=False, server_dedup=True)`. The agent then sends an open call again with the same key, **however old the call is.** If the provider has forgotten the key, that is a second payment (`test_an_open_call_is_sent_again_after_the_provider_forgot_its_key`). So before a restart:

1. In the table `effect_intents`, find the job's rows (`run_id`) with `state` `intended`, and compare `intended_at` with the time the provider keeps keys.
2. If one is too old, start with `server_dedup=False`: the agent stops with `UnknownOutcome`, which names the key, and sends nothing.
3. A person looks at the provider's records. If the payment was made, record it with `intents.commit(key, effect.to_json())` and start again (`test_without_server_dedup_an_open_call_stops_until_a_person_records_it`). If not, start with `server_dedup=True`, which sends it.

## Limits

- **Versions.** We measured with Python 3.12 and exactly these: `langgraph` 1.3.4, `langgraph-checkpoint` 4.4.1, `langgraph-checkpoint-postgres` 3.3.0, `langchain-core` 1.9.6, `httpx` 0.29.0, `psycopg` 3.3.10. The key uses internal data of LangGraph, so check again before you use another version.
- **One call per node** is what we measured. Two calls get two keys, but the node must make them in the same order. We did not try subgraphs, where two calls can share a key, `Send` or async nodes.
- **A changed graph.** After you rename the paying node, or add a step before it, an unfinished thread that starts again from its beginning gives the call a new key (`test_ac1_changing_any_one_field_changes_the_key`) and can pay twice. Let unfinished threads end on the old code.
- **The agent's half alone has a gap** (we call it `client`). After its own timeout, or a crash just after sending, the agent hears "no payment" and sends again, but the first request was only slow and is carried out later: two payments. The service's half closes it ([ADR 0007](./adr/0007-fix-protocol-intent-log-and-server-dedup.md), Section 7).
- **Some effects cannot be read back**, such as an email handed to a mail server that knows no keys. With `read_back` and `server_dedup` both off, the agent stops with `UnknownOutcome`, and a person must look.
- **The decision must be saved before the payment.** A killed process can lose the model's decision, always with durability `exit`, and the model then decides again. With other arguments at the same step, the agent stops with `IntentMismatch` and sends nothing. **At another step the call has a new key and can pay twice, with both halves on** (`test_a_lost_decision_made_again_at_another_step_pays_twice`). Use `durability="sync"`, which saves each step before the next one starts.
- **One thread, one job, one process.** Use a new thread id for each job, unique across every application and environment that shares the provider's account or the intent table: equal ids can give equal keys. Never use one again after deleting its checkpoints. Run one process per thread at a time: the intent log takes no lock.
