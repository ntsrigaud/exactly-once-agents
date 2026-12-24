# 0007: The Fix Protocol: Keyed Calls, an Intent Log with Reconcile, and Server Dedup with a Stored Reply

**Date**: 2026-12-24
**Status**: Proposed — Amends [0005](./0005-frozen-harness-interfaces.md)

## Context

Release v0.1.0 measures the problem: W1 charges twice after a lost reply (T3), after a crash at T4, and under `exit` after a crash at T5 or T6. The fix of v0.2.0 has two halves, a client half in the agent (ticket 4.3, #15) and a server half in the tool services (ticket 4.2, #14), and both rest on the logical-step key of ADR 0002 (ticket 4.1, #13). The two halves are written by different tickets, so their contract is decided once, here, before either is written (ticket 4.0, #111).

What the code holds at the tip this ADR was written on (`16a8390`, v0.1.0 plus the patch sprints):

- The fix axis exists and does one thing. `FIXES = ("none", "client", "server", "both")` (`src/eoa/services/contract.py`), and `RunConfig.service_variants()` turns `dedup` on for `server` and `both` and `readback` on for `client` and `both`, on both services. The worker, the workload and the checker never read `fix`.
- `dedup` on is a stub: `PUT /runs/{run_id}/variants` answers 501 for it (`src/eoa/services/app.py`, `put_variants`), which ADR 0005 froze, so a `server` or `both` run fails before the agent host is called.
- The key has a wire and no sender. `IDEMPOTENCY_HEADER = "Idempotency-Key"`; `POST /effects` stores the header in the ledger's `idempotency_key TEXT NULL`; `ServiceClient.call(run_id, args, key=None)` sends it when given, and `http_tools` (`src/eoa/runtime/worker.py`) never gives one. `GET /effects?run_id=&key=` reads the run's rows of a key back when `readback` is on and answers 404 when it is off; `ServiceClient.read_back` exists and nothing calls it.
- The services use no transaction: `PostgresLedger` opens an autocommit connection per statement, and `perform` records the row, then counts the run's rows for `lost_reply` in a second statement.
- One Postgres database, `EOA_PG_DSN`, holds both ledgers and the checkpointer. The checkpointer's tables are created once by `agent_host.serve`, which calls `eoa.runtime.postgres.setup(dsn)` before it serves any run; each service creates its ledger table at its start (`eoa.services.server`, `ledger.ensure()`).
- A thread has one worker at a time: the supervisor reaps a worker before it starts the next attempt, restarts at most `MAX_RESTARTS = 3` times on any non-zero exit, and then ends the run with `run_failed`, reason `restart limit` (`src/eoa/runtime/supervisor.py`).
- W1 retries a tool node on a connection error only (`TOOL_RETRY`, 3 attempts, in the same worker), never on an HTTP status and never on a timeout: `retry_on=is_connection_error`, and `CONNECTION_ERRORS` is `ConnectionError`, `httpx.NetworkError` and `httpx.RemoteProtocolError` (`src/eoa/workloads/w1.py`), none of which an `httpx` timeout is.
- The service client's timeout is `TIMEOUT_S = 10.0`, given as `httpx.Client(base_url=base_url, timeout=timeout_s)` (`src/eoa/services/client.py`): 10 s for each phase of a request, of which the one that matters here is the wait for the reply. A service connects to Postgres with `connect_timeout=CONNECT_TIMEOUT_S`, `CONNECT_TIMEOUT_S = 5` (`src/eoa/services/postgres.py`).
- A service hashes the arguments it validated, not the bytes it received: `args = args_model.model_validate(body.args).model_dump()`, then `ledger.record(body.run_id, args, key)`, which stores `args_hash(args)` (`src/eoa/services/app.py`, `ledger.py`). `ChargeArgs` and `SendArgs` are `ConfigDict(extra="forbid", strict=True)` with no default value.
- A service keeps each run's variants in memory only (`RunVariants`, `self._runs: dict[str, Variants] = {}`), and `get` answers the default, `Variants()`, for a run it does not know.
- The key exists since this ADR was first written: ticket 4.1 (#13) merged into the sprint branch (`e1aa523`). `eoa.effects.key.logical_step_key(thread_id, step, node, task_path, call_index)` returns `hashlib.blake2b(encoded, digest_size=DIGEST_SIZE).hexdigest()` with `DIGEST_SIZE = 16`: "the idempotency key of call `call_index` of one logical step: 32 hexadecimal digits".
- ADR 0005 cut the `late_commit` fault (L), says T1 "exists only with the fix and is not a matrix fault", and froze a verdict of six fields with no count of unknown outcomes.

ADR 0005 says of its interfaces: "Changing any of them is a new ADR that amends this one." This ADR changes one of them, what a service does with `dedup` on, and adds the client half, which ADR 0005 does not cover.

## Decision

We will implement the fix as the protocol below. Everything ADR 0005 states for a run with fix `none`, and for a service with `dedup` off, stands unchanged.

### 1. What each fix value turns on

| `fix` | `Idempotency-Key` header | Intent log | On re-execution of a step | Services: `dedup` | Services: `readback` |
|---|---|---|---|---|---|
| `none` | not sent | off | the call is made again, as in v0.1.0 | `off` | `off` |
| `client` | sent | on | reconcile (Section 3): read back by key; send with the key only when the ledger holds no row for it | `off` | `on` |
| `server` | sent | off | the call is sent again with the same key, and the service answers with its stored reply (Section 4) | `on` | `off` |
| `both` | sent | on | reconcile (Section 3): read back by key; when the ledger holds no row for it, resend with the key, which the service deduplicates | `on` | `on` |

- **`none` is v0.1.0.** With fix `none` the worker binds W1's tools exactly as `http_tools` does in v0.1.0: no decorator, no key, no `Idempotency-Key` header on the wire, the ledger's `idempotency_key` is `NULL`, and the worker neither reads nor writes the intent table. The services' variants are the defaults.
- **The key.** With any other value, every tool call carries the logical-step key of ADR 0002 as the value of `Idempotency-Key`: exactly what `eoa.effects.key.logical_step_key(thread_id, step, node, task_path, call_index)` returns, the BLAKE2b digest on 16 bytes of the five fields' encoding, written as 32 characters of `0-9a-f`. The decorator sends that text as it is, with no prefix and no encoding: 32 ASCII hexadecimal digits are a valid HTTP header value. Every column that holds a key is `TEXT` (the ledger's `idempotency_key`, which ADR 0005 froze, and the `idempotency_key` of Sections 2 and 4), and holds those 32 characters. The services treat the key as an opaque string: they neither parse it nor check its length, so the server half works for any non-empty key, such as the ones ticket 4.2's tests send.
- **The call index** is counted by the decorator per node execution, 0, 1, ... in call order (ADR 0002), and starts again at 0 in every execution of the node: a resume, a re-submission under `exit`, and a retry by `TOOL_RETRY` in the same worker. A retried or re-executed call therefore has the key of the call it repeats, and two calls of one execution have different keys. The contract ticket 4.3 meets is below.
- **The decorator's switches.** The worker derives three switches from `RunConfig.fix` by the table above and gives them to the decorator: intent log (on or off), read-back (available or not) and server dedup (on or not). The decorator never probes a service to learn them. The switches are separate so that the tests can build a combination no fix value gives, such as an intent log with dedup and without read-back, or with neither (Section 3).
- **The workload and the services' business logic do not change.** The decorator wraps the tool callables where the worker binds them; W1 is not edited. The service variants are those `RunConfig.service_variants()` already derives; `FIXES` and `RunConfig` are unchanged.

**The call index: the contract ticket 4.3 meets.** The behaviour is decided here; how the decorator observes the start of an execution is ticket 4.3's design.

- **One node execution** is one call of a node's function by LangGraph for one task. There are three ways one starts, and each starts a new one: the first attempt of the task in a worker; each further attempt `TOOL_RETRY` makes in the same worker after a connection error (`max_attempts=3`); and the attempt a restarted worker makes for the same step, by `invoke(None, config)` under `async` and `sync` or by re-submission under `exit`.
- **Its start** is the moment LangGraph calls the node's function, before the node's first statement. Nothing counted in an earlier execution carries over: the count of an execution is 0 at its start, whatever the earlier one did and however it ended (a return, an error, a SIGKILL).
- **The count.** The i-th call the node makes through the decorator in one execution has index i - 1. The count is one per node execution and is shared by all the decorated tools, so a node that calls two different tools gets 0 then 1, as a node that calls one tool twice does. A call takes its index when it enters the decorator, before the intent is read or written and whatever path the call then takes (a first send, a stored result, reconcile, an error), so a call that raises has used its index.
- **On a `TOOL_RETRY` retry of a call**, the retried execution starts at 0, so the call that failed at index i is made again at index i, with the same four other fields and therefore the same key, as long as the node makes the same calls in the same order up to it. W1's tool nodes make one call each ("Each tool node makes exactly one tool call per execution", `w1.py`), at index 0 in every execution.
- **Where the count lives.** In the worker's memory, for the time of the execution. It is never stored, never sent, and never derived from the intent log, the ledger or a checkpoint: a count read from a store would go on from the crashed execution's value, and the re-executed call would get a new key.
- **What the count does not cover.** Two tasks that share thread, step, node and path (two calls of one subgraph, the limit ADR 0002 names) would give the same keys to their calls of the same index. W1 has no such tasks; the decorator does not handle the case and does not claim to.
- **What the tests show** (#15, AC8 and AC11). AC8, with an in-memory store: an execution that makes two calls gets indexes 0 and 1 and two different keys, and a second execution of the same node gets 0 and 1 and the same two keys. One test of ticket 4.3 also covers a real retry: a node with `retry_policy=TOOL_RETRY` in a compiled graph whose call fails once with a connection error, where the retried call's key equals the failed call's. A retry simulated by resetting the count by hand does not show it, because the retry is LangGraph's and the decorator wraps the tool, not the node.
- **What is not verified at this tip**: which value a wrapped tool can read that changes between two attempts of `TOOL_RETRY` in one process. ADR 0002 observed `node_attempt` across processes only ("`node_attempt` restarts at 1 in a new process"). If ticket 4.3 finds nothing a wrapped tool can observe, that is a finding against this ADR, reported before the decorator merges; the behaviour above is not weakened to fit a mechanism.

### 2. The intent log (fix `client` and `both`)

The intent log is one table, `effect_intents`, in the Postgres database `EOA_PG_DSN` names, beside the checkpointer's tables. One row is one logical step's call.

| Column | Type | Meaning |
|---|---|---|
| `idempotency_key` | `TEXT PRIMARY KEY` | The logical-step key of the call |
| `run_id` | `TEXT NOT NULL` | The run the call belongs to |
| `tool` | `TEXT NOT NULL` | The ledger tool name, `payments.charge` or `email.send` |
| `args_hash` | `TEXT NOT NULL` | `eoa.services.ledger.args_hash` of the call's arguments as the client sends them: SHA-256 of their canonical JSON, 64 hexadecimal digits (What `args_hash` is, below) |
| `state` | `TEXT NOT NULL CHECK (state IN ('intended', 'committed'))` | Below |
| `result` | `JSONB NULL` | `NULL` while `intended`; once `committed`, the service's reply: the committed ledger row as a JSON object with the six ledger columns |
| `intended_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | When the intent was written |
| `committed_at` | `TIMESTAMPTZ NULL` | When the intent was marked `committed`; `NULL` while `intended` |

The table also carries `CHECK ((state = 'committed') = (result IS NOT NULL))`.

**Who creates it.** `agent_host.serve` creates the table once, before it serves any run and therefore before any worker runs, in the same place and the same way as the checkpointer's schema: a function of `eoa.runtime.postgres` called beside `setup(dsn)`, which runs `CREATE TABLE IF NOT EXISTS`. A second start changes nothing. A worker never creates or alters the table. The table is created whatever the fix values of the runs to come; a `none` or `server` run leaves it untouched.

**The states.** `intended`: the agent has decided the call and recorded it, and does not know whether the service performed it. `committed`: the agent holds the service's reply for the call, in `result`. `unknown` (Section 3) is an outcome of reconcile, never a stored state: such a row stays `intended`.

**The transitions.** There are two, and no other: a row is never deleted, and a `committed` row never changes.

1. No row to `intended`: `INSERT ... ON CONFLICT (idempotency_key) DO NOTHING`, committed on its own before the request is sent. T1 (Section 6) is the point right after this commit.
2. `intended` to `committed`: `UPDATE ... SET state = 'committed', result = ..., committed_at = now() WHERE idempotency_key = ... AND state = 'intended'`, committed after the reply arrived, or after reconcile obtained the effect, and before the decorator returns to the node.

**What the decorator does for a call**, with the intent log on:

1. It computes the key and writes the intent (transition 1), or finds the row the key already has.
2. The row was written now: it calls the `after_intent` hook when it was given one (Section 6; the worker gives none), sends the call with the key, marks the intent `committed` with the reply (transition 2), and returns the tool's result, the reply's `effect_id`.
3. The row existed and is `committed`: it returns the stored result, the `effect_id` of `result`, and makes no call to the service. This is the path of a step re-executed after a crash at T4, T5 or T6.
4. The row existed and is `intended`: it reconciles (Section 3).

**A send that fails.** When a send, of step 2 or of reconcile, ends without a reply the decorator can use, the decorator raises the error unchanged, makes no transition, and the intent stays `intended`. That covers a connection error, which `TOOL_RETRY` answers by executing the node again in the same worker, where the call meets its intent and reconciles; the client's own timeout, `httpx.ReadTimeout` after `TIMEOUT_S` (Section 3, What `client` rests on); and an HTTP error status, `httpx.HTTPStatusError` from `reply.raise_for_status()`, whichever it is (the 409, 500, 400 and 422 of Section 4). `TOOL_RETRY` retries neither a timeout nor a status: the node fails, the worker exits non-zero, the supervisor restarts it, and the re-executed step reconciles. An intent is never marked `committed` without a reply or a row read back. Under `server` there is no intent: the same errors are raised unchanged, and the re-executed step sends the call again with the same key.

**What `args_hash` is, on each side.** Both sides use one function, `eoa.services.ledger.args_hash`, "the SHA-256 of the call's arguments as canonical JSON (sorted keys, no spaces, UTF-8)": `json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`, encoded in UTF-8, hashed with SHA-256 and written as 64 hexadecimal digits. They apply it to different values:

- **The client** hashes the arguments as it sends them on the wire: the mapping the decorated tool gives to `ServiceClient.call` as `args`, which becomes the value of `"args"` in the request body (for W1, `{"amount_cents": amount_cents}` and `{"to": to, "subject": subject, "body": body}`). It hashes that mapping, not the bytes of the request, and neither the run id nor the key, which have their own columns. It stores the hash in `effect_intents.args_hash`.
- **The server** hashes the arguments it validated, `args_model.model_validate(body.args).model_dump()`, as v0.1.0 does, and stores that hash in the ledger's `args_hash` and, under `dedup` on, in the dedup row's `args_hash` (Section 4).
- **Each comparison stays on one side, but one.** The decorator compares the intent's hash with the hash of the call it is asked to make: both the client's. The service compares the dedup row's hash with the hash of the request it received (Section 4, step 5): both the server's own stored form. Only read-back (Section 3, step 1) compares the client's hash with the server's.
- **What read-back's comparison rests on.** The two hashes are equal when a service's model dumps, value for value, the arguments it validated. That holds for both tools: `ChargeArgs` and `SendArgs` are `ConfigDict(extra="forbid", strict=True)`, declare no default, and their fields are an `int` and three `str`, which JSON carries unchanged. A later tool whose model adds a default, coerces or normalises a value breaks it, and its read-back would raise `IntentMismatch` for a correct call: a failure without a call, never a second effect. Such a tool changes this section first. A unit test can pin the equality for W1's two tools: `args_hash` of the mapping sent equals `args_hash` of the model's dump of it.

**A known key with other arguments.** When the row the key already has differs from the call in `run_id`, `tool` or `args_hash`, the decorator raises `eoa.effects.IntentMismatch`, whatever the row's state. It makes no call, of the tool or of read-back, and leaves the row as it is. `IntentMismatch` is not a connection error, so `TOOL_RETRY` does not retry it: the node fails, the worker exits non-zero, and the run ends as an error of the worker does (`run_failed` after the restart limit, since each attempt meets the same row). A key names one logical step, so a mismatch means the step decided something else on its second execution, or a defect in the key; neither may be answered with an effect.

**One worker per thread.** The intent log takes no lock: it relies on the supervisor, which reaps a thread's worker before it starts the next, so no two workers hold the same key at once.

### 3. Reconcile, and `unknown`

Reconcile is what the decorator does when it meets its own intent in state `intended`: an earlier execution of the step recorded the call and did not record a reply. It happens in the same worker after a lost reply (T3: `TOOL_RETRY` re-executes the node) and in a resumed worker after a crash between the two transitions (T1, and the short window between the reply and transition 2). The steps, in this order:

1. **Read back, when read-back is on.** `GET /effects?run_id=&key=`. One row or more: the effect happened. The oldest row (the first of the reply) is the result; when its `args_hash` is not the intent's, `IntentMismatch` (Section 2); otherwise the intent is marked `committed` with that row and the tool is not called. A reply of 404 means the service does not serve read-back for the run: read-back is then not available, as if it were off.
2. **Send with the same key, when the server deduplicates, or when read-back answered with no row.** With server dedup on, the service performs the call once however often it is sent and answers with the stored reply (Section 4), so the resend is safe whatever read-back said or whether it was asked. With server dedup off and read-back on, an empty answer means the ledger holds no effect for the key, and the call is sent with the key as a first call is. The reply marks the intent `committed`.
3. **`unknown`, when neither is available.** With read-back not available and server dedup off, nothing tells whether the effect happened. The decorator raises `eoa.effects.UnknownOutcome`, makes no call, and leaves the intent `intended`.

A failure inside reconcile (a connection error, a timeout, an HTTP error status other than the 404 above) is raised unchanged and leaves the intent `intended`; the next execution of the step reconciles again.

**Which fix value takes which path.** `client`: step 1, then step 2 only on an empty answer. `both`: step 1, then step 2 on an empty answer, where the service's dedup, not the empty answer, is what makes the resend safe. `server` has no intent log and no reconcile: the re-executed step sends its call with the same key and the service's stored reply does the work. An intent log with server dedup and without read-back is no fix value; the decorator supports it (step 2 alone) and ticket 4.3 tests it.

**What `client` rests on.** In step 2 without server dedup, "no row now" is taken as "no effect, now or later". That holds for every fault of the matrix: at T1 the request was never sent, and at T3 the service commits the row before it resets the connection. It does not hold for a request that is still in flight when read-back answers. Three cases have that shape: a late commit, which is the cut fault L; a worker killed between sending the request and reading the reply, which is no crash point; and the client's own timeout, below. In those cases `client` alone can send a second call and `both` cannot, because the service then deduplicates by key. This is the measured difference between the two values that the report states; it is not closed by making `client` answer `unknown` on an empty read-back, because T1 would then never complete under `client`.

**The client's own timeout, under `client`.** The tool call's timeout can end the call while the request is still running at the service. What then happens, step by step:

1. The decorator wrote the intent and sent the request, and no reply came within `TIMEOUT_S`, 10 s: `ServiceClient.call` raises `httpx.ReadTimeout`. The service knows nothing of it: with `dedup` off, `perform` commits the row when the `INSERT` of `ledger.record` runs on its autocommit connection, whether or not the client still waits.
2. The decorator raises the timeout unchanged and the intent stays `intended` (Section 2, A send that fails). A timeout is not one of `CONNECTION_ERRORS`, so `TOOL_RETRY` makes no second attempt in this worker: the node fails, the worker exits non-zero, and the supervisor restarts it.
3. The resumed worker executes the step again, meets the intent `intended`, and reconciles: it reads back by key.
4. The first request has committed by then: read-back returns its row, the intent is marked `committed`, and no call is made. One effect.
5. The first request failed for good: read-back returns no row, the call is sent with the key, and its reply marks the intent `committed`. One effect.
6. The first request is still in flight: read-back returns no row, exactly as in 5, and the call is sent. With `dedup` off the service records every call, so when the first request commits later the ledger holds two rows with one key: **a second effect**. Read-back did come back empty while the first request committed afterwards, and nothing the client can read tells 5 from 6.

The same holds in one worker for a connection that breaks, for another reason than `lost_reply`, while its request is still running: `TOOL_RETRY` executes the node again after `initial_interval=0.05` s, and the retried call reads back with no row.

**Whether a cell of the matrix can reach it.** No fault of the matrix does: `FAULTS` is `none`, T2, T3, T4, T5 and T6, none of which delays a service; the worker crash points kill the worker before the request (T2) or after its reply (T4, T5, T6), and T3 resets the connection after the commit. A request slower than 10 s needs a service or a Postgres that its environment stalled, such as an overloaded runner. That is not the fault of any cell, and nothing in a `client` cell excludes it by construction: a run it hit would hold 2/1 under `client`, with `httpx.ReadTimeout` in the worker's log and a restart the cell's fault does not explain. Sprint 4c reads such a run by those two marks, as this limit and not as a defect of the decorator, and reports it (Section 7).

**Which fix value closes it.** `both`, and `server`: the resend carries the key and the service performs a key once (Section 4). When the first request holds the key's lock, the resend waits and gets the stored reply, or a 409 after the bound; when the first request has not taken the lock yet, the resend performs the call, and the first request, once it holds the lock, finds the dedup row and writes nothing. `client` cannot close it alone: no wait before read-back is long enough for a stalled service.

**Which cells can reach `unknown`.** None of the 72 cells of Section 5. `unknown` needs an intent log with neither read-back nor server dedup, and the intent log is on only under `client` and `both`, which both turn read-back on. It is reached only by a decorator built with those switches directly, which is how ticket 4.3 tests it, and by a `client` run whose service answers 404 to read-back because it was restarted and forgot the run's variants (ADR 0005, Consequences), which no fault of the matrix does.

**What a run that reaches `unknown` ends as.** `UnknownOutcome` is not a connection error, so `TOOL_RETRY` does not retry it: the node fails and the worker exits non-zero, with the error and the key in its log. The supervisor, unchanged, restarts it; each attempt meets the same `intended` row, makes no call and fails the same way; after `MAX_RESTARTS` the run ends with `run_failed`, reason `restart limit`, and 3 restarts. The run is then judged like any failed run (ADR 0008): its effects are whatever the ledgers hold, at most one per key, the step's effect is `missing` when the service never performed it, the effects of the steps after it are `missing`, and `belief_mismatch` is false because the state never says done. No call the agent cannot prove safe is made, in any attempt.

**The verdict gains no field.** `VERDICT_FIELDS` and the aggregate's columns stay as ADR 0005 and ADR 0008 froze them. No cell of the matrix can reach `unknown`, so a count of it would be 0 in every run, at the cost of a change to two frozen interfaces, to `compare`, and to every `verdict.json` already made. A run that does reach it is not hidden: it ends `run_failed`, which the aggregate counts in `failed_runs` and which fails its shard with status 1, and the worker's log names the error. A later fix value or workload that makes `unknown` reachable in a cell adds the field in its own ADR.

### 4. The server side (`dedup` on)

`PUT /runs/{run_id}/variants` accepts `dedup` `on` and answers 200 with the variants now set, as for any other value. The 501 of ADR 0005 is gone.

**The table.** Each service has a dedup table beside its ledger table, in the database `EOA_PG_DSN` names: `payments_dedup` and `email_dedup`. The service creates it at its start, where it creates its ledger table, with `CREATE TABLE IF NOT EXISTS`, whatever the variants of the runs to come. The ledger tables, their columns and their lack of a unique constraint are unchanged.

| Column | Type | Meaning |
|---|---|---|
| `idempotency_key` | `TEXT PRIMARY KEY` | The call's `Idempotency-Key` |
| `run_id` | `TEXT NOT NULL` | The `run_id` of the first call with the key |
| `args_hash` | `TEXT NOT NULL` | The ledger's `args_hash` of that call's arguments: the hash of the arguments the service validated (Section 2, What `args_hash` is) |
| `effect_id` | `BIGINT NOT NULL` | The ledger row the call committed |
| `reply` | `TEXT NOT NULL` | The body of the first reply, as the UTF-8 JSON text the service serialised once |
| `completed_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | When the row was written |

`reply` is `TEXT`, not `JSONB`, because a duplicate gets the first reply's body byte for byte and `JSONB` does not keep the bytes.

**`in_flight` and `done`.** A key is `done` when its dedup row is committed: the effect is in the ledger and its reply is stored. A key is `in_flight` while a transaction holds its advisory lock and no dedup row for it is committed: a first call is being performed. `in_flight` is a lock, never a row: the table has no state column, and a service that dies while a key is `in_flight` leaves nothing behind, neither a ledger row nor a dedup row, and the lock goes with its connection.

**The transaction.** With `dedup` on for the call's run and a key in the header, `POST /effects` runs these steps, steps 2 to 6 on one connection, in one transaction at Postgres's default isolation, `READ COMMITTED` (a call without a key is answered between steps 1 and 2: The order of the answers, below):

1. Validate the arguments as with `dedup` off: 422 for arguments the tool does not declare, before any transaction.
2. Take the key's lock: `pg_advisory_xact_lock(<id>)`, a transaction-level advisory lock, which Postgres releases when the transaction ends. `<id>` is the first 8 bytes of the SHA-256 of `<dedup table name>:<key>` in UTF-8, read as a signed big-endian 64-bit integer. Two keys with one id only wait for each other.
3. Read the key's dedup row, in a statement that starts after the lock is held, so that it sees the row of the transaction that held the lock before.
4. A row with the same `run_id` and `args_hash`: commit, writing nothing, and answer 200 with the stored `reply` as the body, `Content-Type: application/json`.
5. A row with another `run_id` or `args_hash`: roll back and answer 422 (below).
6. No row: insert the ledger row as with `dedup` off, serialise the reply once, insert the dedup row with that text, commit, and answer 200 with that text as the body. The JSON value is the one `dedup` off replies with for the same row.

The ledger row and the dedup row are written by one transaction: a failure between the two, or at the commit, rolls both back, so there is never a stored reply without its effect nor an effect without its stored reply. The primary key of the dedup table is a second guard: a first call that somehow ran beside another fails on it and its ledger row is rolled back with it.

**Any other failure of the transaction.** Whatever fails between the connect and the commit, other than the lock's wait reaching its bound, is answered **500**: the connect itself, the ledger insert, the dedup insert or its primary key, a connection that drops, the commit. It is the answer the framework gives to an uncaught error of the endpoint, as in v0.1.0; the service does not catch the error to answer something else and does not retry inside the request, and the body is no part of the contract: a client reads the status only. What a 500 leaves behind:

- **Nothing partial.** The two rows are one transaction. A failure before the commit rolls both back, and Postgres aborts the transaction of a connection that drops: no ledger row, no dedup row, and the key is not `done`.
- **One case the service cannot tell.** A connection lost while the commit is being acknowledged leaves the transaction committed whole or not at all, never one row without the other, and the service answers 500 either way. A 500 therefore says: the sender does not know this request's outcome, and the key is either `done` or untouched.
- **`lost_reply` does not apply.** The connection is reset only after the commit succeeded (below); a call whose transaction failed is answered 500, not reset.
- **What the client does.** `reply.raise_for_status()` raises `httpx.HTTPStatusError`, which `TOOL_RETRY` does not retry. The decorator raises it unchanged and, under `both`, leaves the intent `intended` (Section 2, A send that fails); the node fails, the worker exits non-zero, and the supervisor restarts it. The re-executed step sends the call again with the same key (`server`) or reconciles (`both`): it gets the stored reply when the transaction had committed, and is performed as a first call when it had not. A failure that lasts ends the run `run_failed` after `MAX_RESTARTS`, with at most one effect for the key. No path gives a second effect, and no fault of the matrix produces a 500.
- **Under `client`** `dedup` is off and there is no transaction: an error of `ledger.record` is a 500 as in v0.1.0. The request is over when the 500 arrives, so the read-back of the re-executed step sees what it left: its row, and no call is made, or no row, and the call is sent.

**The bound of a waiting duplicate.** A call that finds its key `in_flight` waits for the lock for at most `DEDUP_WAIT_S = 3.0` seconds: the transaction sets `lock_timeout` to 3 s (`SET LOCAL`) before step 2. A call whose wait reaches the bound is rolled back, writes nothing, and is answered **409** with the body `{"detail": {"error": "in_flight"}}`, within the bound plus the time of the reply. A 409 says nothing was done for this request and the first call's outcome is not known yet; the same call with the same key may be sent again. W1 does not retry an HTTP status, so in the agent the node fails, the worker is restarted, and the re-executed step sends the call again or reconciles.

**The timeout budget.** The bound is 3 s so that a waiting duplicate gets its 409 before its own client gives up. The client waits `TIMEOUT_S = 10.0` s for the reply. Before it answers, the service can spend at most `CONNECT_TIMEOUT_S = 5` s opening the transaction's one connection to Postgres, then at most `DEDUP_WAIT_S = 3.0` s waiting for the lock: 5 + 3 = 8 s. That leaves a margin of 10 - 8 = 2 s for the rest of the path, each part of which takes milliseconds: reading and validating the request, `SET LOCAL`, the rollback, writing the 409, and the network between two containers of one host. A bound of 5 s gives 5 + 5 = 10 s, the client's timeout exactly and no margin, so a duplicate behind a slow connect could get its own `ReadTimeout` instead of the 409. 3 s is still far above what a first call holds the lock for: the connection is open before the lock is taken, so the lock is held for one read, two inserts, the count of `lost_reply` and the commit. `TIMEOUT_S` and `CONNECT_TIMEOUT_S` keep their v0.1.0 values, which the `none` column and the `dedup` off path run with; ticket 4.2 adds `DEDUP_WAIT_S` only, and a unit test can pin `CONNECT_TIMEOUT_S + DEDUP_WAIT_S + 2 <= TIMEOUT_S`. The margin is for the answer the agent gets, not for safety: a duplicate whose client gave up still runs at the service under the key's lock, and performs the call only when no dedup row exists, so the key has one effect at most whatever the timing.

**A call without a key.** With `dedup` on for the run, a `POST /effects` without an `Idempotency-Key` header, or with an empty one, is answered **400** with the body `{"detail": {"error": "missing_key"}}` and records nothing. A service that deduplicates cannot protect a call it cannot name, and a `server` or `both` run whose agent sent no key must fail, not measure no fix as if it were one, which is the reason ADR 0005 gave for the 501.

**A known key with other arguments.** Step 5 answers **422** with the body `{"detail": {"error": "key_reused"}}` and writes nothing: no ledger row, and the dedup row is unchanged. The stored reply is not returned, since it answers another call. The `detail` of this 422 is an object with `error`; that of the arguments' 422 is the list of validation errors, as in v0.1.0.

**The order of the answers.** When more than one answer applies to a `POST /effects` under `dedup` on, the service gives the first of this list, the same for both services:

1. **422, the request's shape**: a body that is not `{"run_id": ..., "args": {...}}` with a plain run id (`EffectRequest`), with the list of validation errors as `detail`, as in v0.1.0. The framework answers before the endpoint runs.
2. **422, the arguments**: arguments the tool does not declare (step 1 of the transaction's list), with the list of validation errors as `detail`, as in v0.1.0.
3. **400 `missing_key`**: no `Idempotency-Key` header, or an empty one.
4. **409 `in_flight`**: the wait for the key's lock reached its bound.
5. **422 `key_reused`**: the key's dedup row has another `run_id` or `args_hash`.
6. **200**: the stored reply, or the reply of the call just performed.

A 500 (Any other failure, above) is no part of the order: it comes from whichever step failed.

Each answer needs only what the answers before it established, and they go from what costs nothing to what needs the transaction: 1 and 2 read no state, 3 reads the run's variants in memory, 4 and 5 need the connection and the lock. The reasons, pair by pair:

- **1 before all**: until the body is read the run is not known, so neither are its variants.
- **2 before 3**: it is the order of `perform` today, which validates the arguments in its first statement and reads the run's variants after it (`variants = runs.get(body.run_id)`). An invalid request therefore gets the same 422, with the same body, with `dedup` on or off and with or without a key, and the hash that 5 compares needs validated arguments.
- **3 before 4**: a call without a key has no lock to take, and opens no transaction.
- **4 before 5**: the dedup row says something only to a reader that holds the lock. Read before the lock, it misses the row of a first call still in flight. So a duplicate with other arguments that waits past the bound gets the 409, and gets the 422 when it is sent again once the first call is done: a 409 does not say that the arguments agree.

**With `dedup` off** the service does what v0.1.0 does, statement by statement: no lock, no transaction, no read of the dedup table, a key stored when given and never required, one row per call.

**With the `lost_reply` fault (T3).** The fault still hits the call whose row is the run's `occurrence`-th row in this ledger (ADR 0005). With `dedup` on, that count is taken inside the transaction, after the insert of step 6, and only a call that inserted a row can be selected. The transaction commits, ledger row and dedup row together, and only then is the connection reset, so the key is `done` when the client sees the failure. A call answered from the stored reply (step 4) inserted no row and is never selected: the retry of the lost call, which W1 sends with the same key, gets the stored reply, and the run holds one row. Without that rule the retry would count the same one row, equal `occurrence` again, and lose its reply too.

**With read-back.** `readback` and `dedup` are independent variants, and `both` turns both on. `GET /effects?run_id=&key=` reads the ledger only, as in v0.1.0, takes no lock and never reads the dedup table; with `dedup` on it returns at most one row for a key. It may therefore answer with no row while the key is `in_flight`; the agent then resends with the key (Section 3, step 2) and waits on the key's lock like any duplicate.

### 5. The expected outcome of every cell

Charges/emails in the ledgers per run of W1, whose expected effects are one charge and one email. 3 durabilities × 4 fix values × 6 faults: 72 cells.

| Durability | Fault | `none` | `client` | `server` | `both` |
|---|---|---|---|---|---|
| `exit` | `none` | 1/1 | 1/1 | 1/1 | 1/1 |
| `exit` | `T2` | 1/1 | 1/1 | 1/1 | 1/1 |
| `exit` | `T3` | 2/1 | 1/1 | 1/1 | 1/1 |
| `exit` | `T4` | 2/1 | 1/1 | 1/1 | 1/1 |
| `exit` | `T5` | 2/1 | 1/1 | 1/1 | 1/1 |
| `exit` | `T6` | 2/1 | 1/1 | 1/1 | 1/1 |
| `async` | `none` | 1/1 | 1/1 | 1/1 | 1/1 |
| `async` | `T2` | 1/1 | 1/1 | 1/1 | 1/1 |
| `async` | `T3` | 2/1 | 1/1 | 1/1 | 1/1 |
| `async` | `T4` | 2/1 | 1/1 | 1/1 | 1/1 |
| `async` | `T5` | 1/1 | 1/1 | 1/1 | 1/1 |
| `async` | `T6` | 1/1 | 1/1 | 1/1 | 1/1 |
| `sync` | `none` | 1/1 | 1/1 | 1/1 | 1/1 |
| `sync` | `T2` | 1/1 | 1/1 | 1/1 | 1/1 |
| `sync` | `T3` | 2/1 | 1/1 | 1/1 | 1/1 |
| `sync` | `T4` | 2/1 | 1/1 | 1/1 | 1/1 |
| `sync` | `T5` | 1/1 | 1/1 | 1/1 | 1/1 |
| `sync` | `T6` | 1/1 | 1/1 | 1/1 | 1/1 |

**The `none` column is the baseline of v0.1.0**, and this ADR changes none of it. Its 18 values are the W1 fault matrix recorded in `CHANGELOG.md` under `[0.1.0]`: "none and T2 1/1; T3 and T4 2/1; T5 and T6 2/1 under `exit` and 1/1 under `async` and `sync`, under both launchers (#10)", one run per cell under each launcher. What the repository asserts on every run of the integration tier:

- `tests/integration/test_w1_faults.py` (`ESTABLISHED`): no fault, 1/1 under each durability; T4, two charges under each durability, the emails not asserted; T5 and T6, 2/1 under `exit` and 1/1 under `async` and `sync`. Its T2 and T3 counts are "printed, not asserted".
- `tests/integration/test_duplicate_repro.py`: two charges in each of 10 runs under `async` at T4.
- The `smoke` matrix of `experiments/matrix.yaml`, 3 runs per cell: `sync/none/none` and `async/none/T5` without a duplicate or a missing effect, and `sync/none/T4`, `exit/none/T5` and `async/none/T3` with one duplicate charge and no missing effect.

So the changelog's record is the only source in the repository for seven of the 18 cells: T2 under each durability, T3 under `exit` and under `sync`, and, for their email count, T4 under `exit` and under `async`. The `baseline` matrix (18 cells of 30 runs) is defined in `experiments/matrix.yaml` with no expectation, "the matrix is the measurement", and no result of it is in the repository; this table does not rest on it. Sprint 4c measures all 72 cells with 30 runs each.

**Every cell with a fix is 1/1**, and its run ends `run_complete` with `duplicates` 0, `missing` 0 and `belief_mismatch` false: the state's `charge_id` and `email_id` are the ids of the one row each ledger holds, because a re-executed step gets the first call's reply (from the intent log, from read-back or from the stored reply) and not a new row's. The fix removes the duplicate, not the crash: a cell's crash and restart are those of its `none` cell. Why, per fault:

- `none`, and `T5` and `T6` under `async` and `sync`: no step is executed twice.
- `T2`: the crash is before the tool is called, so before the intent and before the request; the re-executed step makes the first call.
- `T3`: the retry in the same worker carries the same key. `client` and `both` find the intent `intended`, read the committed row back and make no second call; `server` resends and gets the stored reply.
- `T4`, and `T5` and `T6` under `exit`: the reply arrived before the crash. `client` and `both` find the intent `committed` and return the stored result without calling the service; `server` resends and gets the stored reply.

**The `exit` rows of the three fix columns are predicted.** Under `exit` a crash leaves no checkpoint, and the restarted worker submits the input again on the same thread (`resume_mode`: `"resubmit" if config.durability == "exit"`), so the graph runs again from `plan`. The 1/1 of T4, T5 and T6 in those rows, nine cells, holds only when the step executed again computes the key of its first execution: the same thread id, step, node, path and call index. ADR 0002 observed that for the crashed node of its probe (N3: "Under `exit` this holds for the re-submission too"), and ticket 4.1's criteria test the key's stability under `async` and `sync` only. Ticket 4.3 tests it: #15, AC13 runs a crash at T4, at T5 and at T6 under `exit` with `client`, `server` and `both`, expects one charge and one email in every run, shows that the key of the re-executed step is the same in both executions, and asserts the `none` case of each fault beside it as the baseline. Until that test passes those nine cells are a prediction, and a failure of it is a finding against this ADR. The other `exit` cells of the fix columns do not rest on a re-submission's key: `none` has no second execution, T2 crashes before the first call, and T3 is retried in the same worker.

### 6. T1, and L

T1 is the point inside the decorator after the intent row is committed and before the request is sent (Section 2, transition 1). It exists only where the intent log is on, `client` and `both`, and its expected outcome is one call and one ledger row: the resumed worker finds the intent `intended`, read-back answers with no row, and the call is sent with the key (Section 3). T1 stays out of the matrix, as ADR 0005 says: it is not in `contract.CRASH_POINTS` or `FAULTS`, it is no `RunConfig.fault`, and no cell of Section 5 has it. It is tested by `tests/integration/test_effects.py` (ticket 4.3, #15, AC5): a child process killed by SIGKILL at that point, then the step run again, under the reconcile path of `client` and of `both`.

**The test seam.** The decorator takes an optional hook, `after_intent`, `None` by default, and calls it with the call's key at T1 exactly (Section 2, What the decorator does, step 2): for a call whose intent row was written now, after transition 1 is committed and before the request is sent. It is not called on the other paths, a stored result or reconcile, so a step executed again never crosses it. The hook is to the decorator what the `crashpoint` parameter is to W1 (`build(model, tools, crashpoint=None)`), through which T2 and T4 are reached: an optional callable that does nothing unless a caller gives one. The function of `eoa.runtime.worker` that binds the tools for a run takes the hook as an optional argument and hands it to the decorator; the worker's `main` gives none, so no run of the matrix can die at T1, and `contract.CRASH_POINTS`, `FAULTS` and `RunConfig` do not change. No file of the workloads changes.

How the test of #15, AC5 reaches it:

1. Attempt 0 runs in a child process that the test starts itself, since `python -m eoa.runtime.worker` gives no hook. The child calls `worker.run(config, 0, saver, tools)` with the tools bound by the worker's own function and `after_intent` set to a callable that calls `eoa.runtime.crashpoints.crash("T1", "charge", 1)`, which does what it does at T2 to T6: "report the crossing on stdout as one JSON line, then SIGKILL this process".
2. The test asserts the child died by SIGKILL and reported T1, as `tests/integration/test_crashpoints.py` does for the other points (`assert died.returncode == -signal.SIGKILL`), and reads what is durable: the intent row is `intended`, and the payments ledger holds no row for the run.
3. Attempt 1 is the unchanged worker, `python -m eoa.runtime.worker <run config> 1`, under `client` and under `both`: the ledgers hold one charge and one email, and the intent is `committed`.

The test runs under `sync`, and may add `exit`. Under `async` the checkpoint `charge` starts from may not be saved when the child dies (ADR 0002, N1), which `Placement` waits out for T2 and T4 and the hook does not; a T1 test under `async` would hang on that race.

L (`late_commit`) stays cut (ADR 0005; maintainer decision of 2026-12-21, #25). Nothing here adds it, and Section 3 states what its absence means for `client`.

### 7. Limits

What the protocol does not cover. Each is outside the matrix: no fault of `FAULTS` produces it.

- **A request still in flight, under `client`.** An empty read-back is taken as "no effect", which is wrong while an earlier request for the key can still commit: after the client's own timeout, after a connection that broke for another reason than `lost_reply`, after a worker killed between the send and the reply, and with the cut fault L (Section 3, What `client` rests on, and the three paragraphs after it). `client` can then write a second row. `both` and `server` close it: the service performs a key once. An environment that stalls a service or Postgres past 10 s could produce it in a `client` cell of a matrix run without any fault of the cell; Section 3 says how such a run is recognised.
- **A service restart forgets a run's variants.** A service holds each run's variants in memory (`RunVariants`) and answers the default, `dedup` `off` and `readback` `off`, for a run it does not know. After a restart in the middle of a run, the service therefore records a keyed call as with `dedup` off, one row per call, although its dedup table still holds the key, and answers 404 to read-back. The decorator's switches come from `RunConfig` and do not change. Under `server` the re-executed step sends again, and under `both` reconcile gets the 404, takes read-back as not available and resends because dedup is on for it (Section 3, steps 1 and 2): in both, the restarted service writes a second row for a call it had already performed. Under `client` the 404 leads to `unknown` (Section 3) and no call is made. No fault of the matrix restarts a service, and the harness sets the variants once before the run. It would be closed by variants that outlive the service's process, or by a service that refuses a call for a run whose variants it does not hold; this ADR designs neither, and a matrix that gains a service-restart fault decides it in its own ADR.
- **Two tasks that share thread, step, node and path** get the same keys (Section 1, What the count does not cover; ADR 0002). W1 has none.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| On an empty read-back without server dedup (`client`), report `unknown` and never send | It can never send a second call, but T1 would never complete under `client`: the first send and the resend are the same act for the agent. The remaining risk needs a request still in flight, which no fault of the matrix produces, and `both` removes it. |
| Under `both`, resend with the key at once and skip read-back | Safe too, since the service deduplicates. Read-back first costs one read, answers from the ledger, the record the checker judges, and keeps one reconcile order for `client` and `both`. |
| Store `unknown` as a third state of the intent | The row would need a way back to `intended` when read-back or dedup becomes available again. Leaving it `intended` lets a later attempt reconcile it with no extra transition. |
| End an `unknown` run at once, with its own worker exit status and its own `run_failed` reason | It needs a change to the supervisor and to the events' reasons, for an outcome no cell of the matrix reaches. The restarts make no call, so they cost time only. |
| Add an `unknown` count to the verdict | It would be 0 in every run of every cell, and changes `VERDICT_FIELDS`, the aggregate, `compare` and every verdict already written (Section 3). |
| An `in_flight` row committed first, then updated to `done` | A service that dies in between leaves the key `in_flight` for ever, and any rule that takes such a key over after a delay can perform the effect twice. A lock held by the transaction that writes both rows cannot be left behind. |
| A unique constraint on the ledger's `idempotency_key` instead of a dedup table | It changes the frozen ledger, breaks the `dedup` off path that must keep recording every call, and stores no reply to give the duplicate. |
| `reply` as `JSONB`, or rebuilt from the ledger row at each duplicate | Neither guarantees the first reply's bytes. |
| A waiting duplicate waits without bound, or as long as the client does | The client's 10 s timeout would end the wait first, and W1 does not retry a timeout; the call would fail without the service's answer. The bound is 3 s (Section 4, The timeout budget). |
| 503 for the wait that timed out | The service is not unavailable: it answers that this key is being worked on. 409, 400 and 422 are the statuses the IETF draft of the `Idempotency-Key` header gives to a retry during processing, a missing key and a key reused with another payload. |
| A call without a key under `dedup` on is performed without dedup | A run whose agent forgot the key would measure no fix as if it were one; 400 makes it fail. |
| A known key with other arguments gets the stored reply (server), or overwrites the intent (client) | The caller would take the result of another call for its own, or perform a second, different effect under a key that names one step. |
| Let a deduplicated reply be selected by `lost_reply` | The retry counts the same row and would lose its reply again, until the retries run out: T3 would fail the run under `server` and `both` instead of testing the dedup. |
| Create the intent table from the worker, at its first use | Several workers start side by side on one agent host and would race on the DDL; the agent host already creates the checkpointer's schema once before any of them. |
| `hashtext` of the key as the advisory lock id | It is an internal function of Postgres with no promise across versions; a SHA-256 prefix computed by the service is the same everywhere and can be unit-tested without Postgres. |
| Under `client`, wait before read-back after a timeout, long enough for the first request to end | No wait is long enough for a stalled service, so the second effect stays possible and every reconcile pays the wait. `both` closes the case with the key (Section 3). |
| Keep `DEDUP_WAIT_S` at 5 s | 5 s of connect plus 5 s of wait is the client's 10 s exactly: a waiting duplicate behind a slow connect gets its own timeout instead of the 409 (Section 4, The timeout budget). |
| Keep the 5 s bound and raise the client's timeout, or lower `CONNECT_TIMEOUT_S` | Both are v0.1.0 values that the `none` column and the `dedup` off path run with; changing them moves the baseline to make room for the fix. The bound is the one new value. |
| Answer 400 for a missing key before the arguments are validated | The same invalid request would get 422 with `dedup` off and 400 with it on, and `perform` would read the variants before it validates. Validation first keeps one answer for an invalid request (Section 4, The order of the answers). |
| Read the dedup row before taking the lock, to answer 422 `key_reused` without waiting | Before the lock the row of a first call still in flight is not visible: the check would pass, wait, and have to be made again under the lock. One read, under the lock, is the only one that can be trusted. |
| Catch a failed transaction and answer 503 or 409, or retry it inside the request | A 409 says nothing was done, which a lost commit acknowledgement cannot promise, and a retry inside the request can outlast the client's timeout. 500 with "the key is `done` or untouched" is what the service knows, and the resend with the key settles it. |
| Hash the bytes of the request body, on both sides | The service does not keep them: it hashes the validated arguments, and the frozen ledger's `args_hash` is that hash. The bytes also depend on the client's JSON encoder, which a canonical form does not. |
| Make the service hash the arguments as received, or drop the comparison at read-back | The first changes what the ledger's `args_hash` is on the `dedup` off path; the second removes a check that costs nothing for the two tools, whose models dump what they validate. A tool whose model normalises fails closed and amends Section 2. |
| Reach T1 by adding it to `contract.FAULTS`, or by an environment variable the worker reads | T1 would become a `RunConfig.fault` and a matrix fault, which ADR 0005 says it is not, or a switch in the worker that a run could set by accident. An optional hook that only a test gives is how W1's `crashpoint` already works. |
| Store the call index, or derive it from the intent rows of the step | A stored count goes on from the crashed execution's value, so the re-executed call gets a new key; counting intent rows gives 1 to the retried first call. The index is the call's position in its execution and nothing else. |
| Count the call index per worker, or per thread, step and node without a restart on retry | A `TOOL_RETRY` retry would give the retried call index 1 and a new key, which undoes the fix at T3. |

## Consequences

**Positive**:
- Tickets 4.2 and 4.3 build against one contract: tables, states, statuses, the bound and the error names are fixed before either is written.
- With server dedup, one transaction and one lock per key make a second effect for a key impossible, whatever the client does and however often it sends, as long as the service holds the run's variants (Section 7).
- With the intent log, a step whose reply was recorded never calls the service again, and a step whose reply was lost asks the ledger before it sends.
- The `none` column, the `dedup` off path, the ledger, the run protocol and the verdict are untouched, so every result of v0.1.0 stays comparable.

**Negative / Trade-offs**:
- `client` alone is safe only when no earlier request for the key is still in flight at read-back (Section 3). The matrix has no such fault since L was cut, so the 72 cells cannot show the difference between `client` and `both`; the report states it instead. The client's own timeout is such a case: a service stalled past 10 s by its environment could give a `client` cell a second charge with no fault of the cell (Sections 3 and 7).
- A service that restarts in the middle of a run forgets the run's variants, and `server` and `both` can then write a second row (Section 7). No fault of the matrix restarts a service.
- A waiting duplicate is answered after 3 s, not 5 s: a first call that holds its key's lock longer than that fails its duplicates with 409, and their workers are restarted.
- A run that reaches `unknown` spends its three restarts before it fails.
- The services now hold a transaction and a lock per keyed call under `dedup` on, and one more table each; the overhead is what Sprint 4c's benchmark measures.
- The dedup and intent tables grow by one row per keyed call and are never pruned; a run is short and the stack's database is not kept.
- The call index must start again at 0 on every execution of a node, a `TOOL_RETRY` retry included; a counter that survived a retry would give the retried call a new key and undo the fix at T3. Ticket 4.3's T3 test (#15, AC11) is what shows it.

**Assumptions, not verified from the code at this tip**:
- `lock_timeout` bounds the wait of `pg_advisory_xact_lock` and fails it with SQLSTATE `55P03`. It was not run here; ticket 4.2's test of the bound (#14, AC3) shows it. The decision is the bound and the 409; if `lock_timeout` does not bound that wait, the service polls `pg_try_advisory_xact_lock` within the same bound.
- Under `exit`, a step in a later super-step keeps its key across a re-submission. ADR 0002 observed it for the crashed node only (N3) and names the rest as not tested; the `exit` rows of the fix columns rest on it, W1's `charge` being in the second super-step. Ticket 4.3 tests it (#15, AC13; Section 5).
- Something a wrapped tool can read changes between two attempts of `TOOL_RETRY` in one process, so that the decorator can start the call index again (Section 1, the contract). ADR 0002 observed `node_attempt` across processes only, and LangGraph's retry was not read for this ADR. The behaviour is decided; the mechanism is ticket 4.3's, and finding none is a finding against this ADR.
- An `httpx` read timeout is `httpx.ReadTimeout`, which is neither an `httpx.NetworkError` nor an `httpx.RemoteProtocolError`, and `timeout=10.0` gives each phase of a request 10 s. This is `httpx`'s documented behaviour, cited from memory and not run here; `tests/unit/services/test_lost_reply.py` asserts only that a lost reply is not an `httpx.TimeoutException`.
- An uncaught error of an endpoint is answered 500 by the framework, and psycopg's `connect_timeout` bounds the connect of a DSN that names one host. Neither was run here; ticket 4.2's tests of the failed transaction (#14, AC7) and of the bound (AC3) show them.
- The values of the `none` column not asserted by a test (Section 5) are the changelog's record of one run per cell under each launcher.
- The statuses the IETF draft of the `Idempotency-Key` header names (Alternatives) are cited from memory; the draft was not re-read for this ADR. The decision is the three statuses, whatever the draft says.

## Validation

- Ticket 4.2 (#14): `tests/integration/test_dedup.py` on Postgres shows the stored reply byte for byte, one ledger row for 20 concurrent calls of one key, the 409 within the bound, the 400 and the 422, the T3 retry, and that the two rows commit together; the existing service tests pass unchanged with `dedup` off, apart from the tests of the 501 stub.
- Ticket 4.3 (#15): `tests/integration/test_effects.py` shows each reconcile path, `unknown`, T1 through the `after_intent` hook (Section 6) and T3; `tests/integration/test_duplicate_repro.py` keeps two charges per run with `none` and shows one charge and one email with `client`, `server` and `both`, under `async` at T4 and, for AC13, under `exit` at T4, T5 and T6 with the key shown equal in both executions; its unit tests show the call index's contract (Section 1).
- Sprint 4c runs the 72 cells of Section 5 with 30 runs each on both architectures. A cell off this table is a finding against this ADR, not a change of expectation.
