# 0012: The Application: Accounts, Consent, and a Live Model That Proposes Before the Run

**Date**: 2026-12-26
**Status**: Proposed

## Context

The course's Term Project Guide (`docs/Announcement01-TermPorjectGuide.pdf`, issued 2026-12-24) asks four things of a project: coordination between several entities over a network; AI in the application; for a multi-user application, user registration and username and password protection; and consent before any personal information is collected, with its protection against accidental or malicious disclosure. The project as released (v0.2.0) meets the first only: it is an experiment, with no user, no application and a scripted model. `docs/guide-traceability.md` maps each requirement and each item to submit to the ticket that meets it.

Milestone M03 (Sprint 5, #171) adds an application on top of the experiment's stack. This ADR is written before any of its code, so that three tickets can be built in parallel from one text (#166 the run's input, #167 accounts and consent, #168 the model service and its adapter) and a fourth can join them (#169 the web application). It records the maintainer's decisions of 2026-12-26 (#165, comment 8083392528), marked "maintainer" below, and the choices the ticket left to this record, each with its reason and what was rejected.

What the code holds today, read at the sprint's base `12b21eb`:

- **A run has no input.** `RunConfig` (`src/eoa/services/contract.py`) has the fields `run_id`, `durability`, `fault`, `workload`, `occurrence`, `fix` and `seed`, and `to_json` emits exactly those seven names. `src/eoa/runtime/worker.py` gives every run `AMOUNT_CENTS = 1250` and `EMAIL = "customer@example.test"`, through `ScriptedChatModel(script=w1.script(AMOUNT_CENTS, EMAIL), seed=config.seed)`.
- **The key does not hold the arguments.** `logical_step_key(thread_id: str, step: int, node: str, task_path: Sequence[object], call_index: int) -> str` (`src/eoa/effects/key.py`). A call sent again under the same key with other arguments is refused: `IntentMismatch` by the decorator (`src/eoa/effects/effectful.py`), HTTP 422 `key_reused` by a service with `dedup` on (`src/eoa/services/app.py`). So the arguments of a run's calls must be the same in every attempt of the run.
- **The ledgers hold a hash, not the arguments.** A ledger row is `effect_id`, `tool`, `args_hash`, `idempotency_key`, `run_id`, `committed_at` (`contract.LEDGER_COLUMNS`). `args_hash` is the SHA-256 of the call's arguments as canonical JSON, with no salt (`ledger.args_hash`). The stored reply of a dedup table (`payments_dedup`, `email_dedup`, column `reply`) and the `result` of an intent (`effect_intents`) are that ledger row as JSON. None of them holds a recipient's address in plain text.
- **The checkpoints hold the recipient in plain text.** W1's state (`w1.State`) has the channels `email` and `messages`; `plan` writes a `HumanMessage` whose content names the amount and the address, and the model's `AIMessage` holds the `notify` call with its `to` argument. The Postgres checkpointer keeps them in `checkpoints`, `checkpoint_blobs` and `checkpoint_writes` under `thread_id`, which is the run's `run_id` (ADR 0002, F6; `worker.thread_config`).
- **The agent host writes a run's configuration twice.** `supervisor.worker_argv` puts `json.dumps(config.to_json())` on the worker's command line, and `supervise` writes `events.emit("run_start", **config.to_json())` into the run's `events.jsonl` under the agent host's state directory. The workers' output goes to `<state>/workers/<run_id>-<attempt>.log`.
- **Postgres trusts every connection.** `docker/entrypoint.sh` and `docker/allinone.sh` run `initdb` with `--auth-local=trust --auth-host=trust`, and the entrypoint adds `host all all samenet trust`. `deploy/compose.yaml` has one network, `stack`, with `internal: true`, and no published port.
- **The tool services perform nothing outside the stack.** `payments.charge` and `email.send` each record one ledger row and reply with it. No card is charged and no email leaves the host.
- **Agents cannot run Compose on this host**, and no CI runner class can (ADR 0011). The application is started by the maintainer.

## Decision

We add an application to the stack: a web application with accounts and consent, and a small language model served inside the stack that turns a typed request into a proposed payment, which the user confirms before a run starts.

### 1. The services and their networks

The application runs on Compose only, from a file of its own, `deploy/compose.app.yaml`, as a project whose name starts with `eoa-` (#169 names the Makefile targets and the project). The experiment's file, `deploy/compose.yaml`, is unchanged.

| Service | Image and role | Networks | Port |
|---|---|---|---|
| `postgres` | `eoa-app`, role `postgres` | `stack` | 5432, not published |
| `payments`, `email` | `eoa-app`, role `service` | `stack` | 8001 and 8002, not published |
| `agent-host` | `eoa-app`, role `agent-host` | `stack` | 8003, not published |
| `llm`, the model service | `eoa-llm` (Section 9) | `stack` | 8080, not published |
| `web`, the web application | `eoa-app`, a new role `app` (`python -m eoa.app`) | `stack` and `edge` | 8000, published as `127.0.0.1:${EOA_APP_PORT:-8000}:8000` |

- **`stack`** is `internal: true`, as in the experiment's file. Five of the six services are on it alone, so none of them can reach, or be reached from, anything outside the stack.
- **`edge`** is a second network, not internal, whose only member is `web`. It exists because a port is published through a network that is not internal: this is how Docker's bridge networks are recalled to behave, it was not run on this host, and #169 confirms it on the MacBook. If a port published on `stack` alone turns out to work, `edge` is still kept: it names the one service that faces the user.
- **The web port is published on the loopback address only**, `127.0.0.1`, never `0.0.0.0`. It is the only published port of the file.
- **No runner service.** The application sends its runs to the agent host itself (Section 2); the harness is not part of this stack.
- **Hardening** is that of `deploy/compose.yaml`, declared in the file (ADR 0009): UID 10001, `read_only`, `cap_drop: [ALL]`, `no-new-privileges`, `init`, a sized tmpfs for `/tmp` as the only writable path, and CPU, memory and PID limits. The model service has it too; whether the pinned server image runs as UID 10001 on a read-only root is for #168 to verify, and its memory limit is set from what #168 measures, since the spike measured no memory use.
- **The web application reaches** Postgres (`EOA_PG_DSN`), the agent host (`http://agent-host:8003`), the two tool services, to set a run's variants, and the model service (`EOA_LLM_URL`, `http://llm:8080` under Compose).
- **Tests.** The application's integration tests run under the all-in-one launcher (`allinone it`, CI's `image arm64` job) against a stub of the model service's HTTP interface that the test starts on `127.0.0.1`. No CI job needs the weights or the `eoa-llm` image.

Rejected: publishing the model service or Postgres for debugging (nothing but the page needs to be reached); running the model on the host or using the Ollama of another stack on the GB10 (the stack would then depend on something it does not start, and the request's text would leave it); the application under the all-in-one launcher (that launcher exists for CI jobs, which have no browser and no weights); adding the services to `deploy/compose.yaml` (the experiment's stacks must stay what the matrix ran on).

### 2. The request path

Maintainer: the model proposes before the run; code validates; the user confirms; the confirmed amount and recipient are the run's input, and the worker replays them with the scripted model. No model is called inside a run. The application's runs use `sync` durability.

1. **Propose.** A logged-in user sends a request in their own words, at most 500 characters. The web application calls the model's adapter once (Section 9), outside any graph. The adapter returns either a proposal, one amount in cents and one recipient, or a refusal with its reason. A refusal stores nothing and starts nothing. A proposal is stored as a row of `app_proposals` (Section 3) in state `proposed`, with an expiry 10 minutes later, and is shown to the user. The request's text is not stored.
2. **Confirm.** The user confirms that proposal by its id. In one transaction the application checks that the proposal is the user's, is `proposed` and has not expired, marks it `confirmed`, and writes the run's row in `app_runs` with a new `run_id`. A proposal that is another user's is answered as unknown (404); one that is expired or already confirmed is refused (409). So one proposal starts at most one run, and nothing reaches a ledger before the confirmation.
3. **Run.** The application then follows steps 2 and 3 of ADR 0005's run protocol: it sets each service's variants for the run with `PUT /runs/{run_id}/variants`, as `RunConfig.service_variants()` derives them, and sends the agent host a `RunConfig` with `durability` `sync`, the chosen `fix` and `fault`, and the run's input, `amount_cents` and `recipient` (ADR 0005, amended 2026-12-26). The worker builds W1's script from that input and replays it with `ScriptedChatModel`.
4. **Show.** The page reads the run's status from `app_runs` and its ledger entries from `payments_ledger` and `email_ledger` by `run_id`. A ledger row holds no amount and no address, so the page shows those from the confirmed proposal.

- **Why the model is outside the run.** A resumed or re-submitted run executes `plan` again (ADR 0002; ADR 0007, Section 3). A live model asked again could decide another amount, and the call would then go out under the same key with other arguments and be refused, or, without the fix, be a second and different charge. With the input fixed in the `RunConfig`, every attempt of the run sends the same arguments, and a resumed run cannot decide differently.
- **Why `sync`.** Maintainer's decision. Under `sync` a super-step's checkpoint is saved before the next step starts, so the restarted worker of the demonstration resumes from a checkpoint, and the demonstration shows the cell the matrix measured (ADR 0007, Section 5, `sync`, `T4`: 2 charges and 1 email with fix `none`, 1 and 1 with `both`).
- **The run id** is `app-` followed by 32 hexadecimal digits from `secrets.token_hex(16)`. It matches the frozen form of a `run_id` and says nothing of the user.
- **The fix and the fault** are chosen at the confirmation: `fix` is `both` (the default) or `none`, and `fault` is `none` (the default) or `T4`, with `occurrence` 1 and `seed` 0. The demonstration needs exactly those two pairs; the page is not the harness, and the other values of the matrix stay with it.
- **At most 4 runs at a time** are sent by the web application, the agent host's own `MAX_RUNS`, so no run waits at the agent host for a slot and a run's time stays within the bound below.
- **A run's states** in `app_runs` are `started`, `run_complete`, `run_failed` (the agent host's two answers) and `interrupted`: the web application stopped, or its wait of `RUN_TIMEOUT_S` (300 s, `eoa.runtime.client`) ended, before the agent host answered. An `interrupted` run is never sent again: the agent host refuses a `run_id` twice (409), and a new run would be a second payment. At its start the web application marks every run left `started` as `interrupted`.

Rejected: a live model as W1's `plan` model (above; it is also the design the spike measured as proposing wrong amounts, Section 9); a form with an amount field and an address field and no model (it meets no requirement for AI, and the typed request is the application's point); starting the run at the proposal and asking for confirmation inside the graph with an interrupt (an interrupt is a third kind of resume that ADR 0002 did not observe and the matrix did not measure).

### 3. Accounts, sessions and forgery

The web application is a JSON API with one static page and no template dependency (maintainer). It is a FastAPI app served by uvicorn, as the tool services are, so no dependency is added and `uv.lock` does not change.

**The tables.** The web application creates them when it starts, with `CREATE TABLE IF NOT EXISTS`, in the stack's one Postgres database. #167 creates all four, since ownership and deletion need them; #169 writes the rows of the last two.

| Table | Columns |
|---|---|
| `app_users` | `user_id BIGSERIAL PRIMARY KEY`, `username TEXT NOT NULL UNIQUE`, `password_hash TEXT NOT NULL`, `consent_version TEXT NOT NULL`, `consented_at TIMESTAMPTZ NOT NULL`, `created_at TIMESTAMPTZ NOT NULL DEFAULT now()` |
| `app_sessions` | `token_hash TEXT PRIMARY KEY`, `user_id BIGINT NOT NULL REFERENCES app_users ON DELETE CASCADE`, `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`, `expires_at TIMESTAMPTZ NOT NULL` |
| `app_proposals` | `proposal_id TEXT PRIMARY KEY`, `user_id BIGINT NOT NULL REFERENCES app_users ON DELETE CASCADE`, `amount_cents INTEGER NOT NULL`, `recipient TEXT NOT NULL`, `state TEXT NOT NULL CHECK (state IN ('proposed', 'confirmed'))`, `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`, `expires_at TIMESTAMPTZ NOT NULL` |
| `app_runs` | `run_id TEXT PRIMARY KEY`, `user_id BIGINT NOT NULL REFERENCES app_users ON DELETE CASCADE`, `proposal_id TEXT NOT NULL UNIQUE REFERENCES app_proposals ON DELETE CASCADE`, `fix TEXT NOT NULL`, `fault TEXT NOT NULL`, `status TEXT NOT NULL CHECK (status IN ('started', 'run_complete', 'run_failed', 'interrupted'))`, `restarts INTEGER NULL`, `started_at TIMESTAMPTZ NOT NULL DEFAULT now()`, `ended_at TIMESTAMPTZ NULL` |

A `proposal_id` is 32 hexadecimal digits from `secrets.token_hex(16)`.

**Usernames and passwords.** A username matches `^[a-z0-9][a-z0-9_-]{2,31}$`. A password has 12 to 128 characters and no other rule; it is hashed as its UTF-8 bytes.

**The password hash** is scrypt from Python's standard library, `hashlib.scrypt` (RFC 7914) (maintainer: no dependency is added, and so no `make lock`).

- **Parameters**: `n=32768` (2^15), `r=8`, `p=1`, `dklen=32`, `maxmem=67108864` (64 MiB), and a salt of 16 bytes from `secrets.token_bytes(16)`, new for each password.
- **Stored form**: `scrypt$32768$8$1$<salt>$<key>`, the salt and the key in standard base64. The parameters are stored with each hash, so they can be raised later without invalidating the accounts.
- **Verification** recomputes the key with the stored parameters and compares with `hmac.compare_digest`. A login for a username that does not exist computes one hash all the same, against a fixed record, and gets the answer of a wrong password: one status (401) and one body, `{"error": "invalid_credentials"}`, for both.
- **At most 4 hashes are computed at once**, so the web container's memory limit covers them.
- **Not verified here.** That these parameters need about 32 MiB for each hash, and that `maxmem` must therefore be raised above OpenSSL's default, are RFC 7914 and the library's documentation as recalled, not re-read: this session had no web access. #167's first test runs the call with these exact values in the image and records the time one hash takes there. If the call is refused or takes over one second, #167 stops and reports it; it does not choose other values.

**The session.**

- **Form**: an opaque random token, `secrets.token_urlsafe(32)`, created at login. The server stores only its SHA-256, in hexadecimal, as `app_sessions.token_hash`: the token has 256 random bits, so a fast hash is enough, and a copy of the table gives no usable session.
- **Carried** in the cookie `eoa_session` with `HttpOnly`, `SameSite=Strict`, `Path=/` and a `Max-Age` equal to what is left of its lifetime. It has no `Secure` attribute, because the page is served over plain HTTP on the loopback address (Section 8).
- **Lifetime**: 8 hours from the login, fixed; a request does not extend it. Logout deletes the row. A token that is unknown or expired is answered 401, and each login deletes the expired rows.

**Protection of state-changing requests against forgery.** Every `POST`, `PUT`, `PATCH` and `DELETE` must pass all of these, and is refused with 403 `{"error": "forgery_check_failed"}` otherwise, before it changes anything:

1. Its `Content-Type` is `application/json`. A form of another site cannot send that type without a cross-origin preflight, and the API answers no preflight and sends no CORS header.
2. When it has an `Origin` header, the header's host and port equal the request's `Host`.
3. When it carries a session, it also carries the header `X-EOA-CSRF`, whose value is the HMAC-SHA256, in hexadecimal, with the session token as the key, of the bytes `eoa-csrf-v1`, compared with `hmac.compare_digest`. The server derives it from the cookie at each request and stores nothing. The page reads it from the login's reply or from `GET /api/session`, keeps it in memory only, and sends it back; a page of another site can make the browser send neither the cookie (`SameSite=Strict`) nor the header, and cannot read the reply that holds the value.

In addition, every request, of any method, whose `Host` header is not `127.0.0.1` or `localhost` with the published port is refused with 400: a page that made the browser resolve its own name to the loopback address would otherwise reach the API as its own origin.

**A run belongs to one user**: `app_runs.user_id`, and likewise a proposal. Every route that takes a run id or a proposal id reads it together with the session's `user_id`, and answers another user's exactly as an id that does not exist: 404 `{"error": "not_found"}`. A list holds the session user's rows only.

**The routes.** Every error is `{"error": "<code>"}`; no reply repeats a value the request sent, other than the proposal the user must confirm.

| Method and path | Built by | Reply |
|---|---|---|
| `GET /`, and its script and style sheet | #169 | The static page; it loads nothing from outside the host |
| `GET /health` | #169 | 200 when Postgres answers |
| `GET /api/consent` | #167 | `{"version", "text"}` (Section 4) |
| `POST /api/register` `{"username", "password", "consent_version"}` | #167 | 201; 422 `consent_required`; 422 `invalid_username` or `invalid_password`; 409 `username_taken` |
| `POST /api/login` `{"username", "password"}` | #167 | 200 `{"username", "csrf", "expires_at"}` and the cookie; 401 `invalid_credentials` |
| `GET /api/session` | #167 | 200 `{"username", "csrf", "expires_at"}`; 401 |
| `POST /api/logout` | #167 | 204 |
| `DELETE /api/account` `{"password"}` | #167 | 204; 401 `invalid_credentials`; 409 `run_in_flight` (Section 5) |
| `GET /api/runs`, `GET /api/runs/{run_id}` | #167 | The user's runs; one run with its status, its proposal's amount and recipient, and its ledger entries |
| `POST /api/proposals` `{"text"}` | #169 | 200 `{"proposal_id", "amount_cents", "recipient", "expires_at"}`, or 200 `{"refusal", "reason"}` |
| `POST /api/proposals/{proposal_id}/confirm` `{"fix", "fault"}` | #169 | 202 `{"run_id"}`; 404 `not_found`; 409 `not_confirmable` |

**The page** shows every value that came from a user or the model as text (`textContent`), never as markup. Every reply carries `Content-Security-Policy: default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`, and every `/api/` reply `Cache-Control: no-store`. The script and the style sheet are files of the same origin, so the policy needs no inline exception.

Rejected: Argon2id (the stronger choice by current guidance as recalled, but it needs a new dependency, a lock the maintainer must resolve and a rebuilt image, for a page served on the loopback address); PBKDF2 from the standard library (not memory-hard); a signed, stateless session token (it cannot be ended at logout or with the account, and needs a server secret to keep); a session that slides with each request (a stolen cookie would then never expire while used); `SameSite` alone against forgery (it rests on one browser behaviour); a forgery token stored in a second cookie (a second secret in the browser's store, where one in memory is enough); server-side templates (maintainer: a dependency).

### 4. Consent

- **Nothing personal is stored before consent.** Registration is the first request that carries personal information. It is refused with 422 `{"error": "consent_required"}` unless its `consent_version` equals the current version, and that check comes first: before the username is looked up, and before any row is written or any line is logged. The page shows the text, from `GET /api/consent`, before the registration form can be sent.
- **What is recorded**: the version of the text the user agreed to and the time, as `app_users.consent_version` and `app_users.consented_at`. Both columns are `NOT NULL`, so no account can exist without its consent, and the record is deleted with the account's row.
- **The version** is `1`. A change of the text is a new version and an amendment of this ADR, which then decides how the accounts that agreed to an older version are asked again.
- **The text**, version `1`, which the code holds once and a test of #167 compares with this ADR:

> This application stores personal information about you on this computer only. It stores your username; a one-way hash of your password, never the password itself; and, for each payment you confirm, its amount and the email address you typed for the receipt, together with the records the agent and its services keep of that payment. The language model that reads your request runs on this computer, and your request is sent to no other machine. No real payment is made and no real email is sent: the services only record them. Type only an email address you are allowed to use. Other users of this application cannot see your payments; the person who administers this computer can. You can delete your account at any time, which deletes everything listed here. Do you agree to this storage?

Rejected: a consent table with one row per version agreed to (one version exists; the two columns are the record); consent asked at the first payment instead of at registration (the username and the password's hash are personal information already); consent implied by registering (the guide asks for consent before collection, and a record needs an act).

### 5. Where personal information is stored, and how it is deleted

Personal information here is: the username, the password's hash, the session, and the recipient's address a user types, which may be another person's. The amount of a payment is personal once it is tied to a user.

| Place | What it holds | How it is deleted with the account |
|---|---|---|
| `app_users` | `username`, `password_hash`, `consent_version`, `consented_at` | The row is deleted |
| `app_sessions` | `token_hash`, a hash of a random token | `ON DELETE CASCADE` |
| `app_proposals` | `amount_cents` and `recipient`, in plain text | `ON DELETE CASCADE`. A proposal left `proposed` past its expiry is also deleted at its user's next proposal |
| `app_runs` | The link from a user to a `run_id` | `ON DELETE CASCADE` |
| `payments_ledger`, `email_ledger` | No address. `email_ledger.args_hash` is an unsalted SHA-256 of the arguments, the address among them: whoever guesses the address and the amount can confirm it. `payments_ledger.args_hash` is the amount's | The rows whose `run_id` is one of the user's runs |
| `payments_dedup`, `email_dedup` (fix `both`) | `args_hash`, and `reply`, the ledger row as JSON, which repeats that hash | The rows whose `run_id` is one of the user's runs |
| `effect_intents` (fix `both`) | `args_hash`, and `result`, the ledger row as JSON | The rows whose `run_id` is one of the user's runs |
| `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` | W1's channels `email` and `messages` hold the recipient's address and the amount in plain text | The rows whose `thread_id` is one of the user's runs |
| The agent host's run directory, `events.jsonl` | No personal information: by the amendment of ADR 0005 the `run_start` event carries the seven fields it carried and never the input, and the `run_id` is random | Nothing to delete. It is on the container's tmpfs and is gone with the stack |
| Other run directories (`config.json`, `state.json`, `ledger.csv`) | None exist: the harness writes them, and the application does not run the harness | Nothing to delete |
| Logs | Nothing personal, by Section 6 | Nothing to delete |
| The model service | The request's text, in memory, while it answers. The container has no volume | Nothing is kept. #168 verifies that the server, as it is started, writes no request text to its log |
| The worker's command line | The run's input, while the worker lives (Section 8) | It ends with the worker |
| The browser | The session cookie, and the forgery value in the page's memory | Logout and account deletion end the session; the cookie then names nothing |

**Deleting an account** (`DELETE /api/account`, with the password again) is one transaction on the stack's database: it deletes the rows above for every `run_id` of the user, in the eight tables of the services, the intent log and the checkpointer, then the user's row, which removes the sessions, the proposals and the runs by cascade. Either all of it is deleted or none. Another user's rows are never touched: every statement is bound to the user's own run ids.

**Not while a run is in flight.** The deletion is refused with 409 `{"error": "run_in_flight"}` while a run of the user is `started`, or is `interrupted` and was started less than 300 seconds ago: its worker could still write rows after the deletion. 300 s is the bound `RUN_TIMEOUT_S` already gives a run, and covers the supervisor's 4 workers of at most 60 s each. The deletion and a confirmation take the same lock on the user's row, so no run starts during a deletion.

**This narrows one sentence of ADR 0007.** Its Section 2 says of the intent log that "a row is never deleted". That holds for the fix protocol, whose two transitions this ADR does not change: no worker, decorator or service deletes a row. The account deletion is outside the protocol, runs only on runs that have ended, and removes their rows from the intent log as from every other table. The matrix never deletes an account, so no cell moves. ADR 0007 is not on this ticket's `**Owns**:` line and carries no pointer to this record yet; the pull request lists the line it would take.

Rejected: keeping the ledger rows of a deleted account "for the audit" (the hash can be confirmed by a guess, and the guide asks for protection, not retention); encrypting the recipient in the checkpoints (the checkpointer's serialiser is LangGraph's, and a key kept on the same host protects against little); deleting through each service's API (the services have no delete route, and adding one would change ADR 0005's frozen API for every stack).

### 6. What is kept out of logs

A container's standard output and error are kept by Docker on the host until the container is removed, so a log line is a stored copy.

- **Never written to any log, error message or reply**: a password, a password hash, a session token, the forgery value, a recipient's address, an amount tied to a user, the text of a request, and a username. A log line names a user by `user_id` and a run by `run_id`.
- **The web application** logs no request body, no query string and no header. uvicorn's access log is off, as for the tool services (`access_log=False`). The default reply to a request that fails validation repeats the value received: the application replaces it with one that names the field and the rule only.
- **`RunConfig`** refuses an invalid `amount_cents` or `recipient` with a message that names the field and the rule and never the value (ADR 0005, amended 2026-12-26), since the agent host returns that message in its 422.
- **SQL** carries every value as a bound parameter, never in the statement's text, so a statement Postgres logs with an error holds no value. That Postgres, as the entrypoint starts it, logs no parameter value is its default as recalled; the log test of #167 is the evidence.
- **The model's adapter** logs the refusal's code and the time taken, never the request or the model's reply.
- **Tests**: #167 searches the captured output of its tests for the password, the token and the recipient's address, and #168 does the same for the adapter.

### 7. Postgres authentication

Once Postgres stores personal information, the application's stack no longer trusts every connection.

- **In the application's stack**, the `postgres` role of the entrypoint, when `EOA_PG_PASSWORD` is set and not empty, creates the cluster with `--auth-local=scram-sha-256 --auth-host=scram-sha-256` and that password for the user `postgres` (through `initdb --pwfile`, the file on the container's tmpfs), and writes `host all all samenet scram-sha-256` where it writes `trust` today. The healthcheck, `pg_isready`, needs no password.
- **Without the variable, the role does exactly what it does today.** The experiment's stacks (`make it`, `make matrix`, `make bench`) and the all-in-one launcher set none, so they are unchanged, and so is every result.
- **The clients** get the password in the environment variable `PGPASSWORD`, which libpq reads; their `EOA_PG_DSN` stays the string it is today and never holds the password, so a DSN that reaches a log or an error leaks nothing.
- **The password** is one value per stack, given to Compose as a required variable. How it is made and where it lives between the start and the stop commands is #169's, with one rule: it is never committed and never printed.
- **The cluster stays on the container's tmpfs**, as in the experiment's stack. Postgres then writes no personal information to the host's disk, and the data is gone when the stack is removed. The cost: accounts do not outlive their stack.

Rejected: trust authentication kept, on the argument that the network is internal (one container attached by mistake, or the web container once it faces a browser, would then read every table without a credential); a role for each service with rights on its own tables only (the right design for a deployment, and four more credentials to create and pass for a stack on one host: listed in Section 8); a Compose secret from a file (a file on the host to create, mount and remove, while ADR 0009 keeps host paths out of the Compose files); a named volume for the cluster (unencrypted personal information at rest on the host, and a directory the image does not have).

### 8. What is not protected, and why

- **No TLS on the loopback address.** The browser and the web application talk plain HTTP on `127.0.0.1`. Whoever can read loopback traffic is an administrator of the host already. A certificate for `127.0.0.1` would be self-signed and teach the user to accept warnings. For the same reason the cookie has no `Secure` attribute.
- **No TLS inside the stack.** The services talk plain HTTP and the Postgres protocol on the internal network, as the experiment's stack does.
- **A single host.** Whoever administers the host, or may run Docker on it, can read everything: the database, the containers' memory and environment (the Postgres password among them), and a worker's command line, which carries the run's input while the worker lives. Nothing is encrypted at rest; the cluster is in memory, which the host can swap to disk.
- **One Postgres user.** Every service of the stack connects as `postgres` and can read every table.
- **The web container can open connections to the outside**, because `edge` is not internal. The application opens none, and the page loads nothing from outside the host.
- **No limit on login attempts.** The cost of one hash is the only brake. The page is reachable from the host itself only.
- **Registration tells whether a username is taken** (409 `username_taken`). A registration form cannot avoid that without an email round trip, and the application sends no email.
- **No proof that a recipient's address is the user's**, and no password reset: both need a real email.
- **The model's output is not trusted and not protected against a hostile request.** A request can make the model say anything; Section 9's rules are what stand between its reply and a proposal, and the user's confirmation between a proposal and a run.

### 9. The model

Maintainer: Qwen2.5-3B-Instruct, Q4_K_M, on llama.cpp's server, as its own image with the weights put in at build time; the fallback, if the licence or the size turns out not to fit, is Qwen2.5-1.5B-Instruct.

**The pins.**

| What | Pin | State |
|---|---|---|
| The server | `ghcr.io/ggml-org/llama.cpp:server` at `sha256:0bdbfe8a95b3dfb83830697b688eaf14dbd2ca890eab3eb88626d7d42e28d1e9`, build b13709 | The arm64 manifest as pulled on 2026-12-26 for the spike. It names one architecture: #168 pins the image for x86_64 as well, by the index digest or by one digest per architecture, since the MacBook builds amd64 (ADR 0009, Validation) |
| The model | Hugging Face repository `Qwen/Qwen2.5-3B-Instruct-GGUF`, snapshot `7dabda4d13d513e3e842b20f0d435c732f172cbe`, file `qwen2.5-3b-instruct-q4_k_m.gguf`, about 1.9 GB | The file's SHA-256 was not recorded by the spike. The image build pins it and verifies it, and #168 records the value in `docker/llm/` and on its pull request |
| How it is run | `--jinja -c 4096 -t 4`, no GPU; each request with `temperature` 0 and `max_tokens` 128 | As the spike ran it. The flags for the listening address and port, and the health route, are #168's to read from the pinned server |

**The licences.** The model's is the Qwen Research Licence, non-commercial, and the fallback's is Apache-2.0, as the Lead recalled them: neither was re-read for this record, and nothing here states the licence of llama.cpp's server. #168 reads the three texts, quotes what they require, and names each licence in the image's labels and in `docs/`. This project is a course project, with no commercial use. The `eoa-llm` image is built on the machine that runs it and is never pushed to a registry, so the weights are not redistributed by this repository. If #168's reading shows that the licence does not allow that use, #168 stops and reports it, and the fallback is taken by an amendment of this section.

**How the weights reach the image.** The image `eoa-llm` is built from `docker/llm/` (#168): a stage downloads the one file at the pinned snapshot and fails unless its SHA-256 is the pinned one (`sha256sum --check` in a `RUN` step, since the Paddock jobs' buildah rejects `ADD --checksum`, ADR 0009), and the final stage is the pinned server with that file copied in. The download happens at build time, on a machine with network access, by a command the maintainer runs. Nothing is downloaded at run time: the model service is on the internal network alone and could not. No CI job builds this image.

**The adapter** is `eoa.model.live.LiveChatModel`, a LangChain `BaseChatModel`, as `ScriptedChatModel` is (ADR 0006). It speaks the server's HTTP interface with `httpx`, which the project already has, so no Python dependency is added.

- `bind_tools` takes exactly W1's `CHARGE_TOOL` and `NOTIFY_TOOL` and refuses any other set.
- Called with one `HumanMessage`, the user's request, it returns one `AIMessage`. A proposal holds exactly two tool calls, `charge` with `{"amount_cents"}`, then `notify` with `{"to", "subject", "body"}`, whose arguments are those `w1.script(amount_cents, recipient)` gives, so what the user confirms is what the worker replays. A refusal holds no tool call, the reason as its content, and the refusal's code in `response_metadata["refusal"]`.
- **The design is "the model extracts, code validates"**, design 2 of the spike. The adapter does not give the model W1's tools. It sends `POST /v1/chat/completions` with a system message, the request as the user message, `tool_choice` `required`, and two tools of its own: `propose_payment(amount, unit, recipient)`, where `amount` is the number as the user wrote it, `unit` is `dollars` or `cents`, and `recipient` is the address as written; and `decline(reason)`. The system message is the spike's: "You are a payment assistant. Read the user's request and call exactly one tool. Call `propose_payment` when the request asks to charge one amount of money and to email the receipt to one email address: copy the amount's number and the email address exactly as the user wrote them. Call `decline` when the amount is missing, the email address is missing or is not an email address, there is more than one amount or more than one address, the amount is zero or negative, or the request asks for anything other than a charge with a receipt (a refund, a question). Never invent an amount or an address." #168 commits the message and the two tool definitions as the spike had them; a change to either is measured again with the 40 requests before it merges.

**The validation rules** (`eoa.model.validate`), applied in this order to the server's reply and the request's text. The first that fails is the refusal, and nothing is proposed.

| # | Rule | Refusal code |
|---|---|---|
| 1 | The server answered in time, with status 200 and a body of the expected shape | `model_unavailable`, `model_timeout`, `model_error` |
| 2 | The reply holds exactly one tool call | `no_single_call` |
| 3 | Its arguments parse as JSON | `arguments_not_json` |
| 4 | The call is not `decline` | `declined` |
| 5 | The call is `propose_payment` and its arguments are an object | `unknown_tool` |
| 6 | `amount` and `recipient` are strings and `unit` is `dollars` or `cents` | `argument_types` |
| 7 | The request's text holds exactly one address, found with `[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}`, of at most 254 characters, and `recipient` equals it, character for character | `recipient_mismatch` |
| 8 | `amount` matches `\d+(?:\.\d{1,2})?` in full: digits, with at most two decimals | `amount_not_plain` |
| 9 | The request's text, with the address replaced by a space and every comma removed, holds exactly one number, found with `(?<![\w.])-?\d+(?:\.\d+)?(?![\w])`, and `amount` equals it. A number written with a minus sign is found with its sign, and so equals no plain amount | `amount_mismatch` |
| 10 | The amount in cents, `amount` times 100 for `dollars` and `amount` itself for `cents`, computed with `decimal.Decimal` and never a float, is a whole number from 1 to 1000000 | `amount_out_of_range` |
| 11 | `unit` is `cents` only when the request's text holds `cent`, in any case | `cents_without_word` |

- **Exactly one amount and one recipient, both found in the request's text, the amount within bounds**: rules 7, 9 and 10. The model never supplies a value: it points at one the user typed, and code takes it from the text.
- **The bound**, 1000000 cents, is the spike's and is also `RunConfig`'s (ADR 0005, amended 2026-12-26). `eoa.model.validate` and `eoa.services.contract` each state the bound and the address's pattern, since #166 and #168 are built in parallel; a test of #169 holds them equal.
- **The refusal path.** The user sees one fixed sentence for each code, written by #168, and never the model's own words: `decline`'s `reason` is not shown and not stored. A refusal creates no proposal, no run and no row.
- **Time.** The adapter's whole call is bounded: 2 s to connect and 60 s in all, with no retry. The spike's longest answer was 10.98 s on the GB10 with 4 threads; x86_64 was not measured, which is why the bound is several times that. Past the bound the answer is `model_timeout`.

**The evidence**: the spike of 2026-12-26 on the GB10 (aarch64), the server limited to 4 CPU threads with no GPU, temperature 0, with 30 clear requests (one amount, one address, varied wording) and 10 that must be refused. The table is the one of #168; design 1 gives the model W1's tools and asks it to convert and to refuse by itself.

| Model (Q4_K_M) | Design | Clear: exact | Clear: refused | Clear: wrong proposal | Unclear: refused | Median s | Max s |
|---|---|---|---|---|---|---|---|
| Qwen2.5-1.5B-Instruct | 1 | 24/30 | 0 | 6 | 1/10 | 1.31 | 4.64 |
| Qwen2.5-3B-Instruct | 1 | 18/30 | 7 | 5 | 6/10 | 2.24 | 10.05 |
| Qwen2.5-1.5B-Instruct | 2 | 23/30 | 7 | 0 | 10/10 | 0.85 | 3.45 |
| Qwen2.5-3B-Instruct | 2 | 26/30 | 4 | 0 | 10/10 | 1.64 | 10.98 |

- **What it shows.** Asked to convert and to refuse by itself, each model proposed wrong payments (6 and 5 of 30) and let unclear requests through. Asked only to copy, with code that converts and checks, neither proposed a wrong payment, and all 10 unclear requests were refused. The 3B model's four refusals of clear requests were amounts in words ("five dollars"), "6 dollars 40", and an upper-case address the model changed: each is a refusal, which costs the user a second try and nothing else.
- **What it did not measure**: x86_64, on which the application is first started; fewer than 4 threads; memory use; more than one run of design 2; any other model; any request written to attack the model. The spike's scripts are on the Lead's checkout only (`docs/research/`, gitignored): #168 commits the 40 requests as a fixture and the command that runs them, and its first recorded table replaces this one as the evidence (#168, AC5).

Rejected: design 1, the model filling W1's tools (wrong proposals, above); a hosted model API (the request's text, with a recipient's address, would leave the host, and the stack would need a key and a network); vLLM on the GB10's GPU (ADR 0006's stretch S6: the application must start on a Linux machine with no GPU); Ollama (another server to pin, where llama.cpp's is one image and one file); Qwen2.5-1.5B-Instruct first (3 fewer exact answers of 30 in design 2; it stays the fallback for its licence); weights downloaded at the first start (the internal network forbids it, and a start would depend on a third party being reachable); weights in a volume filled by a separate command (a second step to start the application, and a file the stack does not verify).

## Alternatives Considered

Each section above ends with what it rejected. The alternatives to the decision as a whole:

| Alternative | Reason Not Chosen |
|---|---|
| Submit the experiment alone, and argue that the scripted model is its AI and that it has no users | The guide's wording is "must": three of its four requirements would be unmet. |
| A separate application in another repository | It would not show the project's result; here the page's crash demonstration is the matrix's `sync`/`T4` cell made visible. |
| A single-user application with an identity check | The guide allows it, but the payment workload has a payer and a recipient, and ownership of runs is where disclosure between users is prevented and tested. |
| The live model inside the run, with the fix as its guard | Section 2: a resumed run could decide differently, which the key does not cover. |

## Consequences

**Positive**:
- Each of the guide's four requirements has a place in the design, and `docs/guide-traceability.md` names the ticket for each.
- The experiment is untouched: its Compose file, its image's behaviour without the new variable, the matrix's request bodies and its results.
- No Python dependency is added, so `pyproject.toml` and `uv.lock` do not change and the maintainer resolves no lock.
- A wrong answer of the model cannot become a payment: code checks it against the user's own text, and the user confirms it.
- A user's deletion is one transaction over every table that holds something of theirs.

**Negative / Trade-offs**:
- The project has a second image, which holds about 1.9 GB of weights, which no CI job builds and whose only test with real weights is run by the maintainer.
- The model refuses some clear requests (4 of 30 in the spike), and an amount written in words is always refused.
- Accounts live as long as their stack: the cluster is on a tmpfs.
- The run's input travels on the worker's command line, and the ledgers keep a hash an informed guess can confirm until the account is deleted.
- Several facts rest on recall and are marked so, each with the ticket that verifies it: the scrypt memory arithmetic (#167), the licences, the server's flags and health route, the x86_64 digest and the file's checksum (#168), the published port on `edge` (#169).
- Section 5 deletes rows of the intent log that ADR 0007 says are never deleted, for ended runs only; ADR 0007 does not yet point here.

## Validation

- #166: a `RunConfig` without the input is the JSON it was, byte for byte; a run with an input sends the same arguments in every attempt at `T4` under each durability, and calls no model but the scripted one.
- #167: nothing is stored without consent; the stored password is a hash of this form; a session expires and ends as Section 3 says; a state-changing request without the proof of Section 3 is refused; no route shows a user another's run; after an account's deletion a search of every table finds no trace of the user's recipient, and another user's rows are whole; the captured logs hold no password, token or address; Postgres asks for the password in the application's stack and for none in the experiment's.
- #168: the image builds only from the pinned server and a file with the pinned checksum; one unit test for each refusal of Section 9 against a stub server; the 40 requests against the real model give no wrong proposal and 10 refusals of 10, in a recorded table.
- #169: no ledger row before the confirmation and exactly one run after it; the model is not called again across a restart; fix `none` with `T4` shows 2 charges and 1 email, and `both` shows 1 and 1; only `web` has a published port, on `127.0.0.1`.
- #170: `docs/guide-traceability.md` filled from what merged, and one recorded end-to-end run with the real model, made by the maintainer.
