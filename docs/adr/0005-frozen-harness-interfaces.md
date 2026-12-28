# 0005: Frozen Harness Interfaces: Ledger, Crash Points, Run Protocol, Run Directory, Verdict

**Date**: 2026-12-22
**Status**: Accepted
**Amended by**: [0007](./0007-fix-protocol-intent-log-and-server-dedup.md)
**Amended**: 2026-12-22 (ticket 2.3, #10): the agent host's events endpoint
**Amended**: 2026-12-22 (ticket 3.1, #11): the run directory gains `state.json`, the agent's final state (Section 5)
**Amended**: 2026-12-23 (ticket 3.2, #12): `versions.json` names its fields, with the image digest and the matrix file, and a host keeps each execution's run directories under its prefix (Section 5)
**Amended**: 2026-12-24 (ticket 4a.8, #96): what the caller of the all-in-one launcher copies out of a shard, and which CI jobs are that caller (Section 5)
**Amended**: 2026-12-24 (ticket 4.0, #111): ADR 0007 supersedes every statement that `dedup` on answers 501: with `dedup` on a service deduplicates calls by key (Section 2)
**Amended**: 2026-12-26 (ticket 5.1, #165): `RunConfig` gains the run's optional input, `amount_cents` and `recipient`, absent from the matrix and from its JSON (Section 4)

## Context

Plan Sections 4.2 and 4.3 describe the harness as parts built by different tickets: the tool services and their ledger (ticket 2.1, #8), W1 and its scripted model (ticket 2.2, #9), the worker, crash points, supervisor and agent host (ticket 2.3, #10), the checker (ticket 3.1, #11) and the matrix runner (ticket 3.2). Plan Section 6.5 assigns this ADR the interfaces they share: the ledger schema, the crash-point names, the run protocol, the run-directory layout and the verdict fields. Freezing them before the later tickets start lets those tickets run in parallel against one contract, and makes every result of the matrix comparable to every other.

Constraints this decision works within:

- W1 (ticket 2.2, PR #59) counts its effects by the ledger tool names `payments.charge` and `email.send` (its `CHARGE_EFFECT`, `EMAIL_EFFECT` and `EXPECTED_EFFECTS`), calls an injected `crashpoint(point, node)` at T2 and T4 inside each tool node, and retries a tool call that fails with a connection error, never a timeout.
- ADR 0002 fixes what T4 and T5 mean on the pinned LangGraph and how a crashed run resumes.
- ADR 0009 runs everything from one image under two launchers: the Compose stack and the all-in-one container of the Paddock jobs.
- The canonical reproduction (`tests/integration/test_duplicate_repro.py`) calls `eoa.services.payments.ensure_ledger`, `charge` and `charges` in process, and must keep passing unchanged (#8, AC5).
- The `late_commit(d)` fault (L) is cut: plan Section 10.2, cut 2, maintainer decision of 2026-12-21 (#25).

Everything below is code in `src/eoa/services/contract.py` (the constants and the `Variants`, `RunConfig` and `Verdict` types), `src/eoa/services/ledger.py`, `src/eoa/services/postgres.py` and `src/eoa/services/app.py`. Only `postgres.py` imports psycopg, which needs libpq: the native CI runners have none (ticket 2.4), so every other module loads there and the unit tests run on all three classes (`tests/unit/services/test_no_libpq.py`). `tests/unit/services/test_contract.py` pins each value and checks that this ADR names it, so the two cannot drift. The interfaces live in `eoa.services` because ticket 2.1 owns that package; a later ticket imports them from there.

The maintainer accepted this decision on 2026-12-22 with the approving review of PR #61 (https://github.com/ntsrigaud/exactly-once-agents/pull/61#pullrequestreview-6451283747).

## Decision

We freeze the following interfaces. Changing any of them is a new ADR that amends this one.

### 1. Tool services and the ledger

| Service | Ledger tool (`tool` column) | Ledger table | Port |
|---|---|---|---|
| `payments` | `payments.charge` | `payments_ledger` | `8001` |
| `email` | `email.send` | `email_ledger` | `8002` |

Each service records every call that reaches it as one row of its ledger table, with these columns in this order:

| Column | Type | Meaning |
|---|---|---|
| `effect_id` | `BIGSERIAL PRIMARY KEY` | The effect's id, which the service replies with |
| `tool` | `TEXT NOT NULL` | The ledger tool name above |
| `args_hash` | `TEXT NOT NULL` | SHA-256, in hex, of the call's arguments as canonical JSON: sorted keys, `,` and `:` separators, UTF-8 |
| `idempotency_key` | `TEXT NULL` | The call's `Idempotency-Key` header, `NULL` without one |
| `run_id` | `TEXT NOT NULL` | The run the call belongs to |
| `committed_at` | `TIMESTAMPTZ NOT NULL DEFAULT now()` | When the row was committed |

The ledger never deduplicates: a repeated call is a second row, which is what makes a duplicate countable. The arguments are those W1's tools declare: `payments.charge` takes `{"amount_cents": <integer of at least 1>}`, `email.send` takes `{"to": <non-empty string>, "subject": <string>, "body": <string>}`; anything else is refused with HTTP 422 and records nothing. A `run_id` is a plain directory name (`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`), since it also names the run directory.

Both tables live in the Postgres database `EOA_PG_DSN` names: the Compose stack's `postgres` service, or the all-in-one container's own server. Runs are told apart by `run_id`.

### 2. The service API

Each service is an HTTP app (FastAPI, served by uvicorn's h11 server on asyncio):

| Method and path | Body or query | Reply |
|---|---|---|
| `POST` `/effects` | `{"run_id": ..., "args": {...}}`, optional header `Idempotency-Key` | 200 with the committed row as JSON (`committed_at` in ISO 8601) |
| `GET` `/effects` | `?run_id=...&key=...` | With `readback` on for the run: 200 `{"effects": [<rows of the run with that key, oldest first>]}`; with it off: 404 |
| `PUT` `/runs/{run_id}/variants` | the variants below | 200 with the variants now set; 422 for a value outside its axis; 501 for `dedup` on (amended 2026-12-24, below: superseded by ADR 0007) |
| `GET` `/runs/{run_id}/variants` | | 200 with the run's variants |
| `GET` `/health` | | 200 `{"service", "tool", "status": "ok"}` when the ledger answers, 503 otherwise |

The contract variants (plan Section 4.2) are chosen per run, as service state the harness sets before the run; a run that was never set gets the defaults:

| Variant | Values (default first) | Behaviour |
|---|---|---|
| `dedup` | `off`, `on` | `off` records every call. `on` is the fix's server middleware (plan Section 4.4, Sprint 4): until it exists the service refuses it with 501, so no run measures a fix that is not there. (Amended 2026-12-24, below: superseded by ADR 0007.) |
| `readback` | `off`, `on` | `on` serves `GET /effects?run_id=&key=` for the run. |
| `fault` | `none`, `lost_reply` | `lost_reply` loses the reply of the run's `occurrence`-th call on this service (T3). |
| `occurrence` | `1`, `2`, ... | Which call `lost_reply` hits: the call whose row is the run's `occurrence`-th row in this ledger. |

**How `lost_reply` surfaces to the client.** The selected call is committed like any other; then, instead of replying, the service sets `SO_LINGER` to zero on the client's TCP connection and aborts it, which sends a TCP reset and no byte of a reply. The client sees a connection-level failure after the commit, never an HTTP status and never a timeout: with `eoa.services.client` (httpx) it is `httpx.ReadError` (`ECONNRESET`), observed on the pinned versions in `tests/unit/services/test_lost_reply.py`; a client that reads end-of-stream before the reset would see `httpx.RemoteProtocolError` instead. Both are among the connection errors W1 retries, so W1's retry sends the call again, the service records a second row, and the run shows the T3 duplicate. Only the selected call loses its reply, so the retry is answered and the run completes. ASGI does not expose the connection, so the service reaches it through the `send` callable of uvicorn's h11 server (`eoa.services.app.reset_connection`, uvicorn 0.58.0 and h11 0.16.0 in `uv.lock`); when that transport is not there, the app raises instead of replying, so the fault can never silently turn off, and the test above fails on an upgrade that moves it. The selection assumes that a run's calls reach a service one at a time, as W1 makes them (its tool nodes run in sequence, and a retry follows the failed call): the service records the row, then counts the run's rows, in two statements, so two concurrent calls of one run could both count past `occurrence` and the fault would hit neither. A workload that calls a service concurrently within one run needs the count taken in the same transaction as the insert first.

**`dedup` on deduplicates, and no longer answers 501** (amended 2026-12-24, ticket 4.0, #111). Four statements of this ADR say that a service refuses `dedup` on with 501 until the fix's server middleware exists: the `PUT /runs/{run_id}/variants` row of the API table and the `dedup` row of the variants table above, the row "`dedup` on as a no-op until Sprint 4" of Alternatives Considered, and the line of Validation that names the `dedup` stub. [ADR 0007](./0007-fix-protocol-intent-log-and-server-dedup.md) decides that middleware and supersedes all four: `PUT /runs/{run_id}/variants` answers 200 for `dedup` on, as for any other value of the axis, and nothing answers 501. What a service then does for a run with `dedup` on is ADR 0007, Section 4, and is no part of this ADR: its dedup table beside each ledger table, the replies of `POST` `/effects` (the stored reply for a call whose key is known, 400 without a key, 409 for a duplicate that waited past its bound, 422 for a known key with other arguments), and which call `lost_reply` selects, a call that wrote a ledger row, counted in the transaction that wrote it. The reason the 501 was chosen still holds and is kept by other means: a run cannot measure a fix that is not there, because the middleware now exists and a call without a key is refused under `dedup` on. Everything this ADR states for `dedup` off is unchanged, and so are the ledger tables and their columns, `GET` `/effects`, the variants' names, values and defaults, the faults, T1 and L (Section 3), the run protocol with `RunConfig.service_variants()`, the run directory and the verdict's six fields.

Service addresses: under Compose each service is `http://<service>:<port>` on the stack network; under all-in-one, `eoa.services.launch` starts both on `127.0.0.1` and exports `EOA_PAYMENTS_URL` and `EOA_EMAIL_URL` to the role it runs (`contract.service_url`). `python -m eoa.services.<service>` serves a service and `python -m eoa.services.<service> health` checks it, which the Compose healthcheck runs. The in-process functions `eoa.services.payments.ensure_ledger`, `charge` and `charges` (and `email.ensure_ledger`, `send` and `sends`) write the same tables without the HTTP hop.

### 3. Crash points and faults

The names of plan Section 4.3, with the behaviour ADR 0002 observed:

| Fault | Fires in | Where |
|---|---|---|
| `none` | | No fault |
| `T2` | Worker | After the model decided the call, before the request is sent: W1 calls `crashpoint("T2", node)` |
| `T3` | Service | After the commit, the reply is lost (`lost_reply` on payments, at the run's `occurrence`) |
| `T4` | Worker | After the reply arrived, before the node returns: W1 calls `crashpoint("T4", node)` |
| `T5` | Worker | After the node's pending writes are saved, before the super-step checkpoint (ticket 2.3 places it) |
| `T6` | Worker | After the super-step checkpoint (ticket 2.3 places it) |

Worker crash points are `T2`, `T4`, `T5` and `T6`, each called as `crashpoint(point, node)` and firing on the run's selected `occurrence`; the service crash point is `T3`. T1 exists only with the fix and is not a matrix fault; L (`late_commit`) is cut.

### 4. The run protocol

A run is one `RunConfig`, sent as JSON:

| Field | Values (default) |
|---|---|
| `run_id` | a plain directory name (required) |
| `workload` | `w1` (`w1`) |
| `durability` | `exit`, `async`, `sync` (required) |
| `fault` | `none`, `T2`, `T3`, `T4`, `T5`, `T6` (required) |
| `occurrence` | 1, 2, ... (1): which call or crossing of the point the fault hits |
| `fix` | `none`, `client`, `server`, `both` (`none`), the cell axes of plan Section 4.5 |
| `seed` | 0, 1, ... (0) |

(Amended 2026-12-26, below: two optional fields after these seven, the run's input.)

The harness runs a run in this order, every wait bounded:

1. It creates the run directory and writes `config.json` (the `RunConfig`) and `versions.json`.
2. It sets each service's variants for the run with `PUT /runs/{run_id}/variants`, as `RunConfig.service_variants()` derives them: `T3` gives payments `lost_reply` at the run's `occurrence`; `fix` `client` turns `readback` on and `server` turns `dedup` on, on both services (`both`: both).
3. It sends the `RunConfig` to the agent host, which runs the supervisor and worker for it (ticket 2.3), appends to `events.jsonl`, reaps every child, and only then replies with `{"run_id", "status", "restarts"}`, `status` being `run_complete` or `run_failed`.
4. It writes the run's rows of both ledgers to `ledger.csv` and hands the run to the checker, which writes `verdict.json`.

**The agent host's API** (amended 2026-12-22, ticket 2.3, #10). The agent host (`eoa.runtime.agent_host`, its client `eoa.runtime.client`) listens on port `8003`: under Compose it is `http://agent-host:8003` on the stack network; under all-in-one, `docker/allinone.sh` starts it on `127.0.0.1` beside the services and exports `EOA_AGENT_HOST_URL` to the role.

| Method and path | Body | Reply |
|---|---|---|
| `POST` `/runs` | the `RunConfig` | Step 3: once every child is reaped, 200 `{"run_id", "status", "restarts"}`; 409 for a `run_id` it ran already; 422 for an invalid request |
| `GET` `/runs/{run_id}/events` | | 200 with the run's `events.jsonl` as the agent host wrote it (`application/x-ndjson`); 404 for a run it never ran |
| `GET` `/health` | | 200 `{"service": "agent-host", "status": "ok", "services"}` when both tool services answer their health check from the agent host, 503 otherwise |

The agent host writes `events.jsonl` in its own run directory, under its state directory (`EOA_AGENT_HOST_DIR`). Under Compose the harness (the runner) and the agent host run in separate containers and share no file system, so after step 3 the harness reads the run's events from `GET /runs/{run_id}/events` and writes them as `events.jsonl` into the run directory it keeps; the file's content is the agent host's. The events endpoint is the only addition: the run request, its reply and the run directory's layout are unchanged.

**The run's input** (amended 2026-12-26, ticket 5.1, #165). A run had no input: the worker gives every run `AMOUNT_CENTS = 1250` and `EMAIL = "customer@example.test"` (`src/eoa/runtime/worker.py`). The application of [ADR 0012](./0012-application-accounts-consent-and-live-model.md) starts a run with the amount and the recipient its user confirmed, so `RunConfig` gains two optional fields, after `seed`:

| Field | Values (default) |
|---|---|
| `amount_cents` | an integer from 1 to 1000000, never a boolean (absent) |
| `recipient` | a string of at most 254 characters that matches `[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}` in full (absent) |

- **Both or neither.** A run has an input when both fields are given. A `RunConfig` with exactly one of them is refused, as is a value outside the table. Absent is `None` in the type.
- **Absent from the JSON when absent from the run.** `to_json` emits the seven names it emitted, in the order it emitted them, and then `amount_cents` and `recipient` only for a run that has an input. A `RunConfig` without an input is therefore the JSON it was, byte for byte, and so is every request body of the matrix, whose runs have none: a test pins those bodies. `from_json` reads the two names when they are there, and still refuses any name that is no field.
- **The message of a refusal names the field and the rule, never the value.** The agent host returns that message in its 422, and a recipient's address is personal information (ADR 0012, Section 6).
- **What the worker does with it.** For a run with an input, the thread's input (`amount_cents` and `email` of W1's state) and W1's script, `w1.script(amount_cents, recipient)`, take the input's values; for a run without one they take the two constants, as today. The model in the worker is `ScriptedChatModel` in both cases (ADR 0006, amended 2026-12-26). The supervisor gives every attempt of a run the same `RunConfig`, so every attempt sends the same arguments under the same keys, whatever the durability and the fix value; that matters because a key does not hold the arguments, and a call sent again under its key with other arguments is refused (`IntentMismatch` in the worker, 422 `key_reused` from a service; ADR 0007).
- **Where the input is written.** The `run_start` event of `events.jsonl` carries the seven fields it carried and never the input, so the agent host's run directory holds no recipient. The worker's command line carries the whole `RunConfig`, the input included, while the worker lives (ADR 0012, Section 8). `config.json` is the `RunConfig` as `to_json` gives it; the harness writes it, and gives no run an input.
- **What is unchanged.** The seven fields, their values and their defaults; the steps of the run protocol; `RunConfig.service_variants()`; the agent host's API and its replies; the service API, the ledgers, the run directory's files and the verdict's six fields.

### 5. The run directory

Each run has the directory `<run_id>/` under `experiments/runs` (`contract.run_dir`), where the harness writes it, under the root of its shard. A host that keeps the runs of several executions (`make matrix`, `make cell`) copies each execution's run directories and aggregates to `experiments/runs/<prefix>/`, the run directory being `experiments/runs/<prefix>/<run_id>/`, and a run directory without its `verdict.json` to `experiments/runs/<prefix>.incomplete/<run_id>/`; `python -m eoa.checker aggregate` is run over one `experiments/runs/<prefix>/` (amended 2026-12-23, below). Under the all-in-one launcher the caller is a CI job, which copies the shard's whole `experiments/runs` out of its working container and keeps no prefix directory of its own (amended 2026-12-24, below). The run directory holds:

| File | Written by | Content |
|---|---|---|
| `config.json` | harness | The `RunConfig` |
| `versions.json` | harness | The image's `/etc/eoa/versions.json` (`base_image`, `debian`, `python`, `uv`, `debian_packages`, `python_packages`) plus `launcher`, `host`, `arch`, `kernel`, `git_sha`, `image_id`, `matrix_file` and `matrix_sha256` (plan Section 4.5; amended 2026-12-23, below) |
| `events.jsonl` | agent host | One JSON object per line with at least `ts`, `run_id` and `event` |
| `ledger.csv` | harness | The run's rows of both ledgers, a header line of the ledger columns above |
| `state.json` | harness | The agent's final state: the JSON values of the final checkpoint of thread `run_id`, W1's `State` without `messages` |
| `verdict.json` | checker | The verdict below |

`ts` is an ISO 8601 UTC timestamp; `event` is one of `run_start`, `worker_start`, `crash`, `restart`, `run_complete`, `run_failed`.

**The final state** (amended 2026-12-22, ticket 3.1, #11). The verdict's `belief_mismatch` compares what the agent believes with the ledgers, and the run directory held no file with the agent's state. In step 4 of the run protocol, beside `ledger.csv` and before it hands the run to the checker, the harness (ticket 3.2, #12) reads the latest checkpoint of the thread `run_id` and writes its channel values as one JSON object to `state.json`, without `messages`: for W1 the keys `run_id`, `amount_cents`, `email`, `charge_id`, `email_id` and `done`, each present only when the state holds it. A thread with no checkpoint, such as a run that failed before its first super-step, gives `{}`. The checker reads `done` and the effect ids (`charge_id`, `email_id`) and nothing else; ADR 0008 defines `belief_mismatch` from them. `state.json` is the only addition: the other files, the events and the verdict fields are unchanged.

**The versions and the host's layout** (amended 2026-12-23, ticket 3.2, #12). `versions.json` ties a result to what produced it, and the row above named only part of what plan Section 4.5 lists. Its fields beyond the image's own are: `launcher` (`EOA_LAUNCHER`); `host`, `arch` and `kernel`, the host name, CPU architecture and kernel release where the harness ran; `git_sha`, the commit (`EOA_GIT_SHA`, 7 to 40 hexadecimal digits); `image_id`, the image's digest (`EOA_IMAGE_ID`, `sha256:` and 64 hexadecimal digits, as `docker image inspect --format '{{.Id}}'` prints it); and `matrix_file` and `matrix_sha256`, the absolute path of the matrix file the run's shard read and the SHA-256 of its bytes. The image holds no git checkout and cannot know its own digest, so the caller of the harness sets `EOA_GIT_SHA` and `EOA_IMAGE_ID`, and the harness starts no run without both: a result without a commit or an image digest cannot be made. `image_id` is what covers a build from a working tree with uncommitted changes, which `git_sha` alone would misname. On a host, a prefix is used once: it names one execution, shared by its shards, and nothing under it is ever overwritten. The results of an execution are its run directories under its prefix, `experiments/runs/<prefix>/<run_id>/`, with its aggregates beside them, so the runs of two executions are never aggregated as one. Under either launcher, only the run directories that hold a `verdict.json` are results: `make matrix` and `make cell` move a run directory a stopped shard left without one to `experiments/runs/<prefix>.incomplete/`, never among the results, and under all-in-one the caller collects only those that hold one (amended 2026-12-24, below). While it copies, a shard uses two sibling names that are no results: `experiments/runs/<prefix>.unplaced-<i>of<n>.*`, the fresh directory it unpacks its runs into, removed once all of them are moved, and `experiments/runs/<prefix>.lock`, the directory that holds the turn of one shard's look and moves. A name of the shard that is already under `<prefix>/` or `<prefix>.incomplete/` stops the copy: the recipe ends with status 3 whatever the harness's own status was, nothing of the shard is moved, and both copies stay whole, the earlier where it was and the shard's in its `.unplaced` directory. A shard whose aggregate is under the prefix already is refused with status 2 before its stack starts. Inside a shard's root the layout is unchanged, `experiments/runs/<run_id>/`, and so are the other files, the events and the verdict fields.

**What the all-in-one caller copies** (amended 2026-12-24, ticket 4a.8, #96). The paragraph above says that under all-in-one the caller collects only the run directories that hold a `verdict.json`. Since ticket 3b.1 (#102, PR #104) the callers copy more and tell the two kinds apart afterwards; what counts as a result has not changed. The callers are two CI jobs, which run one script: the step after "Smoke matrix in the all-in-one launcher with buildah run" in the GB10 `image` job of `.github/workflows/eoa-ci.yml`, and the `shard` job of `.github/workflows/matrix.yml`. Each archives the shard's whole `experiments/runs` inside the working container, a run directory without its `verdict.json` included, and uses the copy only when its SHA-256 on the runner is the one computed in the container. It then compares the run directories that hold a `verdict.json` with the runs the shard was to make (`python -m eoa.harness list`). A run the shard was not to make fails the step; so does, after a shard that succeeded, a listed run without its verdict or a missing aggregate. After a shard that failed, those are named in a warning and the copy is uploaded as it is, for the diagnosis. `python -m eoa.checker aggregate` ends with 2 on a run directory without a `verdict.json`, so the `cells` job of `matrix.yml` publishes no `cells.csv` over an execution that holds one; it publishes one only when the run directories of all shards are exactly the matrix's runs. A CI job keeps no `experiments/runs/<prefix>/` of its own: the prefix is in each run id and in the aggregate's name, and the artifact is the execution's copy. Inside a shard's root the layout, the files, the events and the verdict fields are unchanged.

### 6. The verdict

`verdict.json` holds these fields, in this order (plan Section 4.2; `contract.Verdict`):

| Field | Type | Meaning |
|---|---|---|
| `duplicates` | integer, at least 0 | Effects in the ledgers beyond the expected multiset |
| `missing` | integer, at least 0 | Expected effects absent from the ledgers |
| `belief_mismatch` | boolean | The final state says done but the ledgers disagree |
| `restarts` | integer, at least 0 | Worker restarts by the supervisor |
| `recovery_ms` | number, at least 0, or `null` | From the first crash to the run's completion; `null` for a run without a crash |
| `run_ms` | number, at least 0 | From the run's start to its completion |

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| One `ledger` table in a database of each service's own (plan Section 4.2's wording) | Two services would need two databases and two DSNs in every launcher, while the in-process helpers of the reproduction use one DSN. A table name per service keeps them apart in one database; per-run databases, if ticket 3.2 adds them, need no schema change. |
| `lost_reply` as an HTTP 5xx, or a reply held past the client's timeout | A 5xx is a reply: the client knows the call failed and W1 does not retry it. A timeout is `late_commit`'s shape, which is cut, and W1 retries no timeout. |
| `lost_reply` by closing the connection after the status line | The client would hold a partial reply. The reset sends nothing, the omission failure T3 models. |
| Variants from environment variables at service start | Each cell would need a service restart, which the long-lived Compose stack and the agents' Docker rules (ADR 0003) avoid. |
| Variants in a header of each call | The agent's tool client would then carry the fault; the harness sets it on the service, as a real service's behaviour is not chosen by its caller. |
| `dedup` on as a no-op until Sprint 4 | A `server` or `both` cell would then measure no fix as if it were one; refusing it with 501 makes such a run fail loudly. (Amended 2026-12-24, in Section 2: superseded by ADR 0007.) |
| The interfaces in `eoa.harness` or `eoa.runtime` | Ticket 2.1 owns only `eoa.services`; the later tickets import from it. |

## Consequences

**Positive**:
- Tickets 2.3, 3.1 and 3.2 build against named constants and types, each pinned by a test, rather than against prose.
- Every fault of the matrix has one name in code, in the run configuration and in the run directory.
- T3 behaves as plan Section 4.3 states: the effect is committed, the reply is lost, and the runtime's own retry makes the duplicate.

**Negative / Trade-offs**:
- `lost_reply` depends on uvicorn's h11 server exposing its transport through `send`; an upgrade of uvicorn must re-run `tests/unit/services/test_lost_reply.py` before the pin moves.
- Variants are process state of each service: a service restart forgets them, so the harness sets them before every run.
- The two ledgers share the stack's Postgres with the agent's checkpointer; a fault in Postgres is outside the matrix (plan Section 4.5, threats to validity).

## Validation

- `tests/unit/services/` (native tier, `make unit`): the frozen values, the ledger, the service API and its variants, `lost_reply` over a real socket, and the service processes and their all-in-one launcher.
- `tests/integration/test_services.py` (`make it`, and `allinone it` in the GB10 job): both services healthy under each launcher, one row per call in Postgres, `lost_reply`, read-back and the `dedup` stub against the running services (amended 2026-12-24, in Section 2: superseded by ADR 0007).
- `tests/integration/test_duplicate_repro.py` keeps passing unchanged: 2 charges in each of its 10 runs.
- Ticket 2.3 (#10, AC6) runs W1 under each fault through this protocol and leaves each run directory in this layout.
