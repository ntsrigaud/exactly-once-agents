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
- W1 retries a tool node on a connection error only (`TOOL_RETRY`, 3 attempts, in the same worker), never on an HTTP status and never on a timeout. The service client's timeout is `TIMEOUT_S = 10.0` (`src/eoa/services/client.py`).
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
- **The key.** With any other value, every tool call carries the logical-step key of ADR 0002 as the value of `Idempotency-Key`: the digest of `thread_id`, step, node, task path and call index, as ticket 4.1's function gives it, a non-empty text. The services treat it as an opaque string.
- **The call index** is counted by the decorator per node execution, 0, 1, ... in call order (ADR 0002), and starts again at 0 in every execution of the node: a resume, a re-submission under `exit`, and a retry by `TOOL_RETRY` in the same worker. A retried or re-executed call therefore has the key of the call it repeats, and two calls of one execution have different keys.
- **The decorator's switches.** The worker derives three switches from `RunConfig.fix` by the table above and gives them to the decorator: intent log (on or off), read-back (available or not) and server dedup (on or not). The decorator never probes a service to learn them. The switches are separate so that the tests can build a combination no fix value gives, such as an intent log with dedup and without read-back, or with neither (Section 3).
- **The workload and the services' business logic do not change.** The decorator wraps the tool callables where the worker binds them; W1 is not edited. The service variants are those `RunConfig.service_variants()` already derives; `FIXES` and `RunConfig` are unchanged.

### 2. The intent log (fix `client` and `both`)

The intent log is one table, `effect_intents`, in the Postgres database `EOA_PG_DSN` names, beside the checkpointer's tables. One row is one logical step's call.

| Column | Type | Meaning |
|---|---|---|
| `idempotency_key` | `TEXT PRIMARY KEY` | The logical-step key of the call |
| `run_id` | `TEXT NOT NULL` | The run the call belongs to |
| `tool` | `TEXT NOT NULL` | The ledger tool name, `payments.charge` or `email.send` |
| `args_hash` | `TEXT NOT NULL` | The ledger's `args_hash` of the call's arguments: SHA-256, in hex, of their canonical JSON (`eoa.services.ledger.args_hash`) |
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
2. The row was written now: it sends the call with the key, marks the intent `committed` with the reply (transition 2), and returns the tool's result, the reply's `effect_id`.
3. The row existed and is `committed`: it returns the stored result, the `effect_id` of `result`, and makes no call to the service. This is the path of a step re-executed after a crash at T4, T5 or T6.
4. The row existed and is `intended`: it reconciles (Section 3).

**A known key with other arguments.** When the row the key already has differs from the call in `run_id`, `tool` or `args_hash`, the decorator raises `eoa.effects.IntentMismatch`, whatever the row's state. It makes no call, of the tool or of read-back, and leaves the row as it is. `IntentMismatch` is not a connection error, so `TOOL_RETRY` does not retry it: the node fails, the worker exits non-zero, and the run ends as an error of the worker does (`run_failed` after the restart limit, since each attempt meets the same row). A key names one logical step, so a mismatch means the step decided something else on its second execution, or a defect in the key; neither may be answered with an effect.

**One worker per thread.** The intent log takes no lock: it relies on the supervisor, which reaps a thread's worker before it starts the next, so no two workers hold the same key at once.

### 3. Reconcile, and `unknown`

Reconcile is what the decorator does when it meets its own intent in state `intended`: an earlier execution of the step recorded the call and did not record a reply. It happens in the same worker after a lost reply (T3: `TOOL_RETRY` re-executes the node) and in a resumed worker after a crash between the two transitions (T1, and the short window between the reply and transition 2). The steps, in this order:

1. **Read back, when read-back is on.** `GET /effects?run_id=&key=`. One row or more: the effect happened. The oldest row (the first of the reply) is the result; when its `args_hash` is not the intent's, `IntentMismatch` (Section 2); otherwise the intent is marked `committed` with that row and the tool is not called. A reply of 404 means the service does not serve read-back for the run: read-back is then not available, as if it were off.
2. **Send with the same key, when the server deduplicates, or when read-back answered with no row.** With server dedup on, the service performs the call once however often it is sent and answers with the stored reply (Section 4), so the resend is safe whatever read-back said or whether it was asked. With server dedup off and read-back on, an empty answer means the ledger holds no effect for the key, and the call is sent with the key as a first call is. The reply marks the intent `committed`.
3. **`unknown`, when neither is available.** With read-back not available and server dedup off, nothing tells whether the effect happened. The decorator raises `eoa.effects.UnknownOutcome`, makes no call, and leaves the intent `intended`.

A failure inside reconcile (a connection error, a timeout, an HTTP error status other than the 404 above) is raised unchanged and leaves the intent `intended`; the next execution of the step reconciles again.

**Which fix value takes which path.** `client`: step 1, then step 2 only on an empty answer. `both`: step 1, then step 2 on an empty answer, where the service's dedup, not the empty answer, is what makes the resend safe. `server` has no intent log and no reconcile: the re-executed step sends its call with the same key and the service's stored reply does the work. An intent log with server dedup and without read-back is no fix value; the decorator supports it (step 2 alone) and ticket 4.3 tests it.

**What `client` rests on.** In step 2 without server dedup, "no row now" is taken as "no effect, now or later". That holds for every fault of the matrix: at T1 the request was never sent, and at T3 the service commits the row before it resets the connection. It does not hold for a request that is still in flight when read-back answers: a late commit, which is the cut fault L, or a worker killed between sending the request and reading the reply, which is no crash point. In those cases `client` alone can send a second call and `both` cannot, because the service then deduplicates by key. This is the measured difference between the two values that the report states; it is not closed by making `client` answer `unknown` on an empty read-back, because T1 would then never complete under `client`.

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
| `args_hash` | `TEXT NOT NULL` | The ledger's `args_hash` of that call's arguments |
| `effect_id` | `BIGINT NOT NULL` | The ledger row the call committed |
| `reply` | `TEXT NOT NULL` | The body of the first reply, as the UTF-8 JSON text the service serialised once |
| `completed_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | When the row was written |

`reply` is `TEXT`, not `JSONB`, because a duplicate gets the first reply's body byte for byte and `JSONB` does not keep the bytes.

**`in_flight` and `done`.** A key is `done` when its dedup row is committed: the effect is in the ledger and its reply is stored. A key is `in_flight` while a transaction holds its advisory lock and no dedup row for it is committed: a first call is being performed. `in_flight` is a lock, never a row: the table has no state column, and a service that dies while a key is `in_flight` leaves nothing behind, neither a ledger row nor a dedup row, and the lock goes with its connection.

**The transaction.** With `dedup` on for the call's run and a key in the header, `POST /effects` runs these steps on one connection, in one transaction at Postgres's default isolation, `READ COMMITTED`:

1. Validate the arguments as with `dedup` off: 422 for arguments the tool does not declare, before any transaction.
2. Take the key's lock: `pg_advisory_xact_lock(<id>)`, a transaction-level advisory lock, which Postgres releases when the transaction ends. `<id>` is the first 8 bytes of the SHA-256 of `<dedup table name>:<key>` in UTF-8, read as a signed big-endian 64-bit integer. Two keys with one id only wait for each other.
3. Read the key's dedup row, in a statement that starts after the lock is held, so that it sees the row of the transaction that held the lock before.
4. A row with the same `run_id` and `args_hash`: commit, writing nothing, and answer 200 with the stored `reply` as the body, `Content-Type: application/json`.
5. A row with another `run_id` or `args_hash`: roll back and answer 422 (below).
6. No row: insert the ledger row as with `dedup` off, serialise the reply once, insert the dedup row with that text, commit, and answer 200 with that text as the body. The JSON value is the one `dedup` off replies with for the same row.

The ledger row and the dedup row are written by one transaction: a failure between the two, or at the commit, rolls both back, so there is never a stored reply without its effect nor an effect without its stored reply. The primary key of the dedup table is a second guard: a first call that somehow ran beside another fails on it and its ledger row is rolled back with it.

**The bound of a waiting duplicate.** A call that finds its key `in_flight` waits for the lock for at most `DEDUP_WAIT_S = 5.0` seconds: the transaction sets `lock_timeout` to 5 s (`SET LOCAL`) before step 2. The bound is half the client's 10 s timeout, so a waiting duplicate always gets the service's answer and never its own client's timeout, and it is far above what a first call holds the lock for, two inserts. A call whose wait reaches the bound is rolled back, writes nothing, and is answered **409** with the body `{"detail": {"error": "in_flight"}}`, within the bound plus the time of the reply. A 409 says nothing was done for this request and the first call's outcome is not known yet; the same call with the same key may be sent again. W1 does not retry an HTTP status, so in the agent the node fails, the worker is restarted, and the re-executed step sends the call again or reconciles.

**A call without a key.** With `dedup` on for the run, a `POST /effects` without an `Idempotency-Key` header, or with an empty one, is answered **400** with the body `{"detail": {"error": "missing_key"}}` and records nothing. A service that deduplicates cannot protect a call it cannot name, and a `server` or `both` run whose agent sent no key must fail, not measure no fix as if it were one, which is the reason ADR 0005 gave for the 501.

**A known key with other arguments.** Step 5 answers **422** with the body `{"detail": {"error": "key_reused"}}` and writes nothing: no ledger row, and the dedup row is unchanged. The stored reply is not returned, since it answers another call. The `detail` of this 422 is an object with `error`; that of the arguments' 422 is the list of validation errors, as in v0.1.0.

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

### 6. T1, and L

T1 is the point inside the decorator after the intent row is committed and before the request is sent (Section 2, transition 1). It exists only where the intent log is on, `client` and `both`, and its expected outcome is one call and one ledger row: the resumed worker finds the intent `intended`, read-back answers with no row, and the call is sent with the key (Section 3). T1 stays out of the matrix, as ADR 0005 says: it is not in `contract.CRASH_POINTS` or `FAULTS`, it is no `RunConfig.fault`, and no cell of Section 5 has it. It is tested by `tests/integration/test_effects.py` (ticket 4.3, #15, AC5): a child process killed by SIGKILL at that point, then the step run again, under the reconcile path of `client` and of `both`.

L (`late_commit`) stays cut (ADR 0005; maintainer decision of 2026-12-21, #25). Nothing here adds it, and Section 3 states what its absence means for `client`.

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
| A waiting duplicate waits without bound, or as long as the client does | The client's 10 s timeout would end the wait first, and W1 does not retry a timeout; the call would fail without the service's answer. |
| 503 for the wait that timed out | The service is not unavailable: it answers that this key is being worked on. 409, 400 and 422 are the statuses the IETF draft of the `Idempotency-Key` header gives to a retry during processing, a missing key and a key reused with another payload. |
| A call without a key under `dedup` on is performed without dedup | A run whose agent forgot the key would measure no fix as if it were one; 400 makes it fail. |
| A known key with other arguments gets the stored reply (server), or overwrites the intent (client) | The caller would take the result of another call for its own, or perform a second, different effect under a key that names one step. |
| Let a deduplicated reply be selected by `lost_reply` | The retry counts the same row and would lose its reply again, until the retries run out: T3 would fail the run under `server` and `both` instead of testing the dedup. |
| Create the intent table from the worker, at its first use | Several workers start side by side on one agent host and would race on the DDL; the agent host already creates the checkpointer's schema once before any of them. |
| `hashtext` of the key as the advisory lock id | It is an internal function of Postgres with no promise across versions; a SHA-256 prefix computed by the service is the same everywhere and can be unit-tested without Postgres. |

## Consequences

**Positive**:
- Tickets 4.2 and 4.3 build against one contract: tables, states, statuses, the bound and the error names are fixed before either is written.
- With server dedup, one transaction and one lock per key make a second effect for a key impossible, whatever the client does and however often it sends.
- With the intent log, a step whose reply was recorded never calls the service again, and a step whose reply was lost asks the ledger before it sends.
- The `none` column, the `dedup` off path, the ledger, the run protocol and the verdict are untouched, so every result of v0.1.0 stays comparable.

**Negative / Trade-offs**:
- `client` alone is safe only when no earlier request for the key is still in flight at read-back (Section 3). The matrix has no such fault since L was cut, so the 72 cells cannot show the difference between `client` and `both`; the report states it instead.
- A run that reaches `unknown` spends its three restarts before it fails.
- The services now hold a transaction and a lock per keyed call under `dedup` on, and one more table each; the overhead is what Sprint 4c's benchmark measures.
- The dedup and intent tables grow by one row per keyed call and are never pruned; a run is short and the stack's database is not kept.
- The call index must start again at 0 on every execution of a node, a `TOOL_RETRY` retry included; a counter that survived a retry would give the retried call a new key and undo the fix at T3. Ticket 4.3's T3 test (#15, AC11) is what shows it.

**Assumptions, not verified from the code at this tip**:
- `lock_timeout` bounds the wait of `pg_advisory_xact_lock` and fails it with SQLSTATE `55P03`. It was not run here; ticket 4.2's test of the bound (#14, AC3) shows it. The decision is the bound and the 409; if `lock_timeout` does not bound that wait, the service polls `pg_try_advisory_xact_lock` within the same bound.
- Under `exit`, a step in a later super-step keeps its key across a re-submission. ADR 0002 observed it for the crashed node only (N3) and names the rest as not tested; the `exit` rows of the fix columns rest on it, W1's `charge` being in the second super-step.
- How the decorator recognises a new execution of a node in the same worker (a `TOOL_RETRY` retry) is left to ticket 4.3; ADR 0002 observed `node_attempt` across processes only.
- The key is a text that is valid as an HTTP header value. Ticket 4.1 (#13) was not merged at this tip.
- The values of the `none` column not asserted by a test (Section 5) are the changelog's record of one run per cell under each launcher.
- The statuses the IETF draft of the `Idempotency-Key` header names (Alternatives) are cited from memory; the draft was not re-read for this ADR. The decision is the three statuses, whatever the draft says.

## Validation

- Ticket 4.2 (#14): `tests/integration/test_dedup.py` on Postgres shows the stored reply byte for byte, one ledger row for 20 concurrent calls of one key, the 409 within the bound, the 400 and the 422, the T3 retry, and that the two rows commit together; the existing service tests pass unchanged with `dedup` off, apart from the tests of the 501 stub.
- Ticket 4.3 (#15): `tests/integration/test_effects.py` shows each reconcile path, `unknown`, T1 and T3; `tests/integration/test_duplicate_repro.py` keeps two charges per run with `none` and shows one charge and one email with `client`, `server` and `both`.
- Sprint 4c runs the 72 cells of Section 5 with 30 runs each on both architectures. A cell off this table is a finding against this ADR, not a change of expectation.
