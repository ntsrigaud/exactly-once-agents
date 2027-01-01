## [Unreleased]

## [0.5.0] - 2027-01-01

### Highlights

v0.4.0 is the version that was handed in. This release adds what came after it: one folder for the report, links to the video, and a test of the package.

- The application, the fix and the experiment's results are those of v0.4.0. Documents, tests, the report's build and `scripts/bundle.sh` changed.
- `docs/submission/` holds the report that was handed in, as a PDF and as its source. The design documentation is a part of it.
- The README links to the report and to the video, https://youtu.be/pDyNkzvmQEY.
- The package of v0.4.0 was started and used on a ThinkPad X270 (x86_64) and on a MacBook. The README says what was seen and what was not tested.
- On the X270, one order with a crash cost $129.00 with the fix off and $64.50 with it on: the first payments of the café recorded on x86_64.

**Upgrading**: `scripts/bundle.sh` no longer takes `--design`. Leave it out, and give the one PDF, which holds the design too, with `--report`.

**Correction to the report**: the two orders in 8.3 and 16.4 s (its Section 8.2) ran on the faster of our two Linux laptops, not on the slower one.

### Added

- **Report**: `docs/submission/` holds the report that was handed in, as a PDF and as its source, with a README that gives the address of the video and the commands that start the application (#312)
- **README**: one sentence near the top links the demonstration video and the submission folder (#21)

### Changed

- **Report**: the design documentation is a part of the report, and `bash docs/submission/build.sh` builds the one PDF (#312)
- **Harness**: `scripts/bundle.sh` takes one PDF, the report, and leaves the committed copy of the report out of a bundle (#312)
- **Documentation**: `docs/guide-traceability.md` says what was handed in on 2026-12-31, and gives the barista's times on the ThinkPad X270 with their days (#21, #316)
- **Documentation**: `README.md`, `docs/testing.md` and `docs/guide-traceability.md` say what the test of the submitted package showed on 2026-12-31, and what was not tested; `docs/REPRODUCE.md` says that this test timed none of the experiment's commands (#22)

### Removed

- **Report**: the folders `docs/report/` and `docs/design/`, with the separate design document; `docs/submission/` replaces both (#312)
- **Harness**: the option `--design` of `scripts/bundle.sh`, which the script now refuses; give the one PDF with `--report` (#312)

### Corrections

- **Report**: Section 8.2 of the report that was handed in says "On the slower of our laptops, two orders took 8.3 and 16.4 s". Both were measured on the ThinkPad X270, on 2026-12-29. It is the faster of our two Linux laptops: the maintainer says that the other one is much slower. The report in `docs/submission/` stays as it was handed in (#316)

## [0.4.0] - 2026-12-31

### Highlights

The shop is now a café with a barista, a language model on your own machine, and the project can be handed in as one archive.

- Choose from 20 drinks, pastries, beans and gear, with the milk of your drink, undo, and the recorded steps of each order, in a narrow or a wide window.
- Tell the barista what you are in the mood for: code picks up to three products that fit, says why, and leaves adding them to you.
- Measured on a MacBook, it read 28 of 30 plain orders and 23 of 25 wishes right. Code read two of these orders, which the model had not.
- `make up` and `make restart` build only what changed, and a running shop keeps its accounts, orders and payments.
- `scripts/bundle.sh` builds the submission with test results and checksums; the report is complete, and design documentation describes the café.

**Upgrading**: an account of v0.3.0 that was kept cannot order; delete it, with its orders, and register again to agree to the new consent text.

**Not in this release**: a payment of the café tried on x86_64, where it started and read two orders.

### Added

- **Harness**: `scripts/bundle.sh` builds the submission with every item of the course guide and its checksums, and refuses one that lacks an item or holds a secret or model weights (#19)
- **Harness**: `scripts/bundle.sh` takes the student number from a file, refuses a PDF that does not show it and any other file that does, and never prints it (#20)
- **Harness**: `scripts/bundle.sh tests` runs the test suites and writes their results as files, each with its commit, date and machine (#19)
- **Harness**: `scripts/reproduce.sh app` starts the application from the unpacked archive with Docker alone, and `app stop` removes it with what it stored (#19)
- **Image**: the workflow `release-image.yml` pushes `eoa-app` for arm64 and x86_64 to GHCR, at a version's tag or when started by hand (#19)
- **README**: a section leads from the submitted archive to the application and the experiment on Linux, and `CITATION.cff` says how to cite the project (#19)
- **Report**: `docs/design/design.md` describes the design of the café, with two figures, and `bash docs/design/build.sh` builds its PDF in Docker (#249, #20)
- **Application**: the shop is a café with 20 drinks, pastries, beans and gear, and every order shows the milk of its drinks (#241)
- **Application**: a drink made with milk comes with whole, oat or no milk at one price; you choose it on the drink's card and can change it in the basket (#241, #269, #271)
- **Application**: a barista answers a wish with up to three products and their reasons, and reads orders and follow-ups; you can stop a slow answer (#242, #244)
- **Application**: the barista shows what it understood as labels to remove, asks each check beside its control, and offers what may come next; a wish alone adds nothing to the basket (#244, #270)
- **Application**: milk or caffeine refused in words the barista knows is left out of its offers until you remove the label; decaf, which has a little caffeine, is still offered (#242, #270)
- **Application**: the shop asks if you want to keep a product that you add from the menu or an earlier order and that has the milk or caffeine you refused (#272)
- **ADRs**: ADR 0014 (the café, its barista and the single press of Pay) is accepted, and ADR 0013 is amended for what it replaces and for the page's files (#241, #242, #269)
- **Application**: the basket is still there after a reload of the page, kept in the browser for that tab until the logout (#295)
- **Application**: after a reload in the middle of a payment, the shop still says how it ended, above all when the card was charged twice (#295)
- **Application**: "Keep it" beside "Take it out", and a typed "yes" or "no", answer the question about a product that has what you refused (#295)
- **Application**: the header leads to the barista's field from everywhere on the page, and "New talk" starts the talk again and leaves the basket, the orders and a payment as they are (#306)

### Changed

- **Governance**: the agentic template is updated from v0.36.1 to v0.38.0; the project's two Compose deny rules stay, since the template does not yet deny every form they do (#240)
- **Harness**: `scripts/reproduce.sh clean --images` also removes the image of the model service (#19)
- **Image**: only root can write the files under `/app` in `eoa-app`, whatever their modes on the host that built it (#19)
- **README**: the instructions for starting the application are for Linux only, on x86_64 or arm64; those for a Mac are removed (#19)
- **Developer Commands**: `make` lists 16 targets; `make up`, `restart` and `build` build only what changed, a running shop keeps its accounts, and a setting the shell exports is refused (#246)
- **Application**: the menu is cards to narrow by part, hot, iced or no caffeine (decaf too), and the page has undo, an order's recorded steps and "Again", in a narrow and a wide window (#243)
- **Application**: the café opens with one question above the menu; a visitor sees one form, with a short summary of what is stored and the full text below it (#269)
- **Application**: one press pays for just what the basket shows, and any difference asks for a second; the basket, its payment and the result share one sheet, and the orders have another (#271)
- **Experiments**: `make llm-eval-orders` sends 75 texts; on arm64, 28 of 30 orders (two read by code, not by the model), 23 of 25 wishes and 9 of 10 follow-ups were read right, and the bar is met (#242, #297)
- **Experiments**: `experiments/model/record_run.py` also records a wish, and the recorded run is the café's, on arm64, again with 2, 1, 2 and 1 charges (#245)
- **README**: the walk leads through the café, from a wish to both payment failures with the fix off and on; two later parts say how a wish is understood and what the barista cannot do (#245, #273)
- **Report**: the report is complete, with its introduction, the café, the limitations and the conclusion, and its PDF has the form of a paper, with an abstract (#20)
- **Application**: "See what happened" opens the very order on the operations page, step by step (#295)
- **Application**: after a stop or a long wait, the barista says that it may still be busy and that the menu works meanwhile (#295, #201)
- **Application**: an order or a charge of an earlier day shows its date beside its time (#295)
- **Application**: the talk with the barista has the height of the window and scrolls by itself, so its field stays in one place and the page does not grow or jump (#306)
- **Application**: the basket and the orders close with a click beside them, the page behind stays where it is, and the total and Pay stay in sight below the lines (#305)

### Fixed

- **Application**: the Siesta Decaf beans are described as decaffeinated, and no longer as "without caffeine" (#272)
- **Application**: the keyboard's focus is no longer lost after a login, a logout, the deletion of an account or a press that was refused (#272)
- **Harness**: `scripts/reproduce.sh` waits up to ten seconds for a container that Docker is still removing, instead of ending with an error at once (#19)
- **Application**: only what you name goes into the basket, a plain order is no longer refused because of the model's reply, and a greeting no longer leaves out caffeine (#299)
- **Application**: a line is marked for you to check when a sign in your text may change its quantity or its milk, as in "$2 croissants" (#299)
- **Application**: the question about a refused milk or caffeine stays until it is answered, and is not asked of a drink without milk (#295)
- **Application**: the notice of a payment whose answer was lost can be dismissed once the search has ended, and comes back when you leave its order (#295, #186)
- **Application**: the notice of a full basket goes with the next change, and today's prices are said where they can be seen (#295)
- **Application**: a wrong password at the deletion of an account is said to be that, and a heading shows no focus ring after a login (#295)
- **Developer Commands**: `make up`, `restart` and `build` no longer stop when Python writes its cache in the checkout at the same moment (#296, #281)
- **Developer Commands**: `make lock` without Docker's Buildx plugin stops before any build and names the plugin (#296)
- **Harness**: `scripts/bundle.sh` takes a video only as `.mp4`, `.mov`, `.m4v`, `.webm` or `.mkv`, and a refusal does not repeat its name (#296)
- **Application**: a drink that you ask for with its milk, such as "the first one with oat milk", is no longer marked to be checked (#306)

### Upgrading

- **Application**: an account of v0.3.0 whose database was kept can read its orders but not order: delete it, with its orders, and register again under the new consent text (#241)

## [0.3.0] - 2026-12-28

### Highlights

A coffee shop around the crash-tested payment agent: an assistant fills the basket, and a second page shows why a failure made a customer pay twice.

- With Docker, `make app-up` starts the shop on your own machine, and `make app-down` removes it with its data.
- A local language model turns what you type into a basket, code checks it against your words, and nothing is charged before you pay.
- The operations page sets the fix and the next failure, tells each payment step by step, and compares two orders side by side.
- Recorded with the real model on arm64: a crash, then a lost reply, each with the fix off and on, gave 2, 1, 2 and 1 charges.
- On an i5-6300U laptop, the assistant read six orders of six correctly, in 8 to 95 s each.
- `docs/integrating-the-fix.md` shows how to add the fix to another LangGraph agent, and which cases can still pay twice.
- The results of the matrix's 4,320 runs are in the repository; `scripts/reproduce.sh` checks their tables or runs the experiment again.

**Not in this release**: a sure answer on a busy disk or CPU: the assistant can give up after 180 s, uncharged, and again on a quick second try (#201).

### Added

- **Application**: `make app-up` starts the web application, six containers with one port on `127.0.0.1` (`EOA_APP_PORT`, default 8000) (#169)
- **Application**: `make app-up` first checks Docker (Engine 25 or later), CPUs, memory, the port and the rights to the password's directory, and says what to do (#189, #198)
- **Application**: `make app-down` removes the application with its data and its password, and the password's directory too when nothing else is in it (#169, #198)
- **Application**: a coffee shop: fill a basket by typing or by hand, check the order, pay, and see your orders and a card statement that marks a second charge (#205, #206)
- **Application**: an assistant turns a typed order into basket lines and marks what to check; prices come from the catalogue, never from the model (#203, #205, #206)
- **Application**: an operations page keeps two settings per user: the fix, on by default, and a failure for the next order, a crash after the charge or a lost reply (#207, #208)
- **Application**: the operations page tells each payment step by step, counts orders beside charges, and marks the first difference between two orders (#207, #208)
- **Application**: accounts with scrypt password hashes, 8-hour sessions, forgery and `Host` checks, recorded consent, and orders that only their owner can read (#167, #205)
- **Application**: deleting an account removes its data from every table; it is refused while a payment runs and for one minute after its end (#167)
- **Application**: when the answer to a payment is lost on its way to the page, the page says that it may have started and looks for it (#170, #206)
- **Application**: slow machines have time: the model is warmed up before the page is announced, an answer may take 180 s, and a service 600 s to become healthy (#190)
- **Model**: `eoa-llm`, a local model service (Qwen2.5-3B-Instruct, research and evaluation use only), built from pins by `make llm-image` (#168)
- **Experiments**: `make llm-eval-orders` sends 40 texts to the assistant; on arm64, 27 of 30 orders were exact, 3 refused, none wrong, and all 10 other texts refused (#203)
- **Experiments**: `make llm-retention` reports what the model service still serves of a past request; recorded on arm64 with an earlier prompt (#168)
- **Experiments**: `experiments/model/record_run.py` makes one order four times, both failures with the fix off and on, and writes the recorded run (#210)
- **Experiments**: `experiments/model/first_request.py` times the first two orders the assistant reads after a start, and charges nothing (#190, #210)
- **Runtime**: `RunConfig` takes an optional `amount_cents` and `recipient`, which every attempt charges and emails and `run_start` never carries; a run without them is unchanged (#166)
- **Docs**: `docs/guide-traceability.md` traces the course guide to files and tests, and `docs/app/recorded-run.md` records four orders with the real model (#165, #210)
- **Experiments**: `experiments/results/` holds the frozen results: a row for each of the matrix's 4,320 runs, the aggregates and the benchmark of both architectures, with a SHA-256 list (#18)
- **Experiments**: `RESULTS.md`, a heatmap per durability, a latency chart per architecture and a table of differences are drawn from the frozen results by script (#18, #217)
- **Harness**: `scripts/reproduce.sh` shows the duplicate charge and the fix on a Linux machine with Docker and Compose, and compares new runs with the published ones (#216)
- **Harness**: `scripts/reproduce.sh verify` recomputes the published tables from their runs, without a network, and names each cell that differs (#216)
- **Docs**: `docs/REPRODUCE.md` gives each command of `scripts/reproduce.sh` with its expected output, and its time where CI's runs or a calculation give one (#216)
- **Docs**: `docs/integrating-the-fix.md` shows how to add the fix to another LangGraph agent, with an example that runs as a test and the cases that can still pay twice (#209)
- **Report**: `docs/report/report.md` holds the report's sections on the experiment, and `bash docs/report/build.sh` builds its PDF in Docker (#217)
- **ADRs**: ADR 0012 (the application: accounts, consent, the local model, slow machines) is accepted; ADRs 0001, 0005, 0006, 0007 and 0009 are amended for it (#165, #170, #190)
- **ADRs**: ADR 0013 (the shop and its operations page) is accepted, and amended after its first use; ADRs 0012 and 0006 are amended for what it replaced (#204, #210, #211)

### Changed

- **Image**: the entrypoint gains its thirteenth role, `app`, and its `postgres` role asks for a password when `EOA_PG_PASSWORD` is set and not empty (#167, #169)
- **Image**: `eoa-app` also holds the frozen results and `scripts/reproduce.sh`, and its build takes the PostgreSQL repository from the arguments `PGDG_URI` and `PGDG_SUITE` (#216)
- **Make**: `make image` and the targets that build on it stop before the build, naming the Buildx plugin, when it is missing, and build with `DOCKER_BUILDKIT=1` (#170)
- **README**: Start the Application leads from a clean machine to a double charge and to the fix, with times, failures and what ran on arm64 and x86_64 (#191, #210)

### Fixed

- **Make**: a short network failure no longer ends the first build: a missing base image is pulled in up to 5 tries, and the download of the model's weights goes on in up to 10 (#188)

## [0.2.0] - 2026-12-26

### Highlights

The fix: keyed calls, a client intent log with reconcile and server dedup remove the duplicate charge in every cell with a fix, measured on both architectures.

- Under every fix value but `none`, each call to a tool service carries a logical-step idempotency key (ADR 0002).
- With `dedup` on, the services perform a keyed call once and answer its duplicates with the stored reply.
- Under `client` and `both`, an intent log records each call, and a call that meets its `intended` intent reconciles before it sends again.
- The `full` matrix, 72 cells of 30 runs, ran on arm64 and amd64: no failed run, and no cell with a fix shows a duplicate or a missing effect.
- `make bench` and the PR label `bench` measure the fix's per-call overhead: p50 and p99 of `payments.charge` under each fix value.

**Not in this release**: exactly-once under `client` alone. A request still in flight at read-back can be a second charge, which `both` prevents (ADR 0007).

### Added

- **ADRs**: ADR 0007 (fix protocol: keyed calls, intent log and reconcile, server dedup, the re-submission rule) is accepted and amends ADR 0005: `dedup` on no longer answers 501 (#111)
- **Effects**: `eoa.effects.key`, the logical-step idempotency key: a BLAKE2b digest of the five fields of ADR 0002, with a reader of those fields from a LangGraph node's config (#13)
- **Services**: with `dedup` on, a keyed call is performed once and its duplicates get the stored reply byte for byte; 400 without a key, 409 for a key in flight, 422 for a reused key (#14)
- **Effects**: the intent log (`effect_intents`, created at the agent host's start) and the `effectful` decorator: a key under every fix value but `none`, an intent under `client` and `both` (#15)
- **Effects**: reconcile of an `intended` intent (row read back, else resend with the key on no row or server dedup, else `UnknownOutcome`); one charge at T1 and T3 under `client` and `both` (#146)
- **Harness**: the canonical reproduction also runs under `client`, `server` and `both`: one charge and one email in 10 of 10 runs each (#146)
- **Harness**: a test shows the limit of fix `client` (ADR 0007): a request still in flight at read-back is a second charge, which `both` prevents (#146)
- **Harness**: `python -m eoa.harness.bench`, the entrypoint's `bench` role, times `payments.charge` under each fix value (5 repetitions of 200 calls) and writes `bench.csv` with p50 and p99 (#16)
- **Make**: `make bench` runs the benchmark on a Compose stack of its own and lands its four files in `experiments/bench/<prefix>/`; a prefix is used once (#16)
- **CI**: `bench.yml` runs the benchmark under all-in-one on the PR label `bench` (both architectures, at the PR's head) or a dispatch (one class) and uploads `bench-<commit>-<class>` (#16)
- **Experiments**: `experiments/matrix.yaml` defines `full`: every durability, fix value and fault, 72 cells x 30 runs, 2,160 runs in 10 shards of 216 (#17, #163)
- **Experiments**: `full` ran on arm64 and amd64 at `f36312e`: 72 cells of 30 runs, no failed run, and no cell with a fix shows a duplicate, a missing effect or a belief mismatch (#17, #124)

### Changed

- **Services**: `PUT /runs/{run_id}/variants` with `dedup` on answers 200, no longer 501, and each service creates its dedup table (`payments_dedup`, `email_dedup`) at its start (#14)
- **Runtime**: a restarted worker resumes when its thread holds a checkpoint and submits the input again when it holds none, whatever the durability and the fix value, `none` included (#15)
- **Runtime**: under `exit`, a run whose worker ended by an error now resumes at the failed node (under a fix, with the step's key; `none` sends no key); before, such a W1 run ended `run_failed` (#15)
- **Runtime**: the `resume` field of the `restart` and `worker_start` events of a restart comes from the supervisor's read of the checkpointer, and is `null` when that read fails (#15)
- **Gates**: the `unit` role runs `tests/property` and fails when that suite is missing (#13)
- **Experiments**: `smoke` gains `async/client/T4`, `async/server/T4` and `async/both/T4`, each expecting no duplicate and one restart: 8 cells x 3 runs, 24 runs on every PR (#17)
- **CI**: `matrix.yml` bounds a shard job at 90 minutes and the `cells.csv` job at 45, and keeps the image artifact two days (#163)
- **ADRs**: ADR 0009 is amended: `bench` is the entrypoint's twelfth role, under both launchers (#16)
- **ADRs**: ADRs 0007 and 0010 are amended to agree with the merged fix, and the ADR index gives every amended ADR one form, checked against each ADR's header (#152)
- **Config**: `review_commands` lists `make gate-unit` and `make coverage-threshold`, and the testing guide names the lines a Reviewer runs for each gate (#90)
- **Gates**: the `check` role lints and format-checks the Python under `docker/`, and mypy also checks `docker/hello.py` and `docker/versions.py`; the tests stay outside mypy (ADR 0010) (#87)
- **Image**: the build prints no `CopyIgnoredFile` warning, and a host gate fails with a message naming BuildKit when `docker buildx` is missing; `docs/testing.md` states the need (#88)
- **Docs**: `docs/testing.md` names the configured gates, the matrix targets and CI's two matrix entry points, pinned to the `Makefile` by a test; ADRs 0005, 0009 and 0011 amended to match (#96)
- **Runtime**: the agent host no longer holds its worker lock while a worker process starts, so two runs can start their workers at once; a stop still leaves no worker alive (#72)
- **Command policy**: the Compose exemption accepts `deploy/compose.yaml` only, no longer every `deploy/compose*.yaml`; ADR 0003 is amended (#89)
- **Runtime**: `resume` is `null` only when the checkpointer cannot be reached or read; any other error of the supervisor's read ends the run's request without a reply (#153)

### Fixed

- **Integration tier**: the tests of a 500 send the request that follows it on a new connection, so the server's close after the 500 no longer resets it (#160)
- **Checker**: a state effect id under 1 and a cell off the contract's axes end with status 2, a defect of the checker or the harness with 70, a root or file that cannot be written with 2 (#97)
- **Matrix runner**: a stopped `make matrix` takes its stack down, a tree inside another checkout takes no commit of it, and `matrix.yml` names an expired image artifact (#98)
- **Matrix runner**: `make matrix` refuses left networks, volumes, a stale lock and a non-numeric `COPY_TURN_WAIT` before a stack starts; CI fails on a negative image age or an empty verdict (#98)
- **All-in-one**: the launcher starts only what a role needs: nothing for `versions`, `check` and `unit`, Postgres alone for `hello`, the whole stack for the others (#73)
- **Harness**: a matrix reader defect ends 70, not 2; a root through a dead symlink, an unreadable run directory and an empty `verdict.json` left by a full disk each get their own reason (#117)
- **Runtime**: `Workers.stop` waits at most 5 s for worker starts in flight, reports the starts not ended on standard error, and a start that ends later kills its own worker (#132)
- **Runtime**: after a stop that gave up its wait, the agent host waits up to 4 s more for worker starts in flight and reports any left; Compose states its 10 s grace period (#137)
- **Command policy**: the project denies a Compose file on standard input, and a lifecycle command with a quoted option value that holds a space, or an option word in quotes (ADR 0003) (#138, #141)
- **CI**: a file that arrives short out of the CI working container is read again, at most 3 reads, with a warning in the job's summary, before the copy step fails (#154)

## [0.1.0] - 2026-12-23

### Highlights

The first release measures the problem: an agent that crashes between a payment and its checkpoint charges twice, and every run is judged against the ledgers.

- One pinned image, `eoa-app`, runs the whole stack under two launchers: Docker Compose (`make it`) and all-in-one, in a single container.
- Workload W1 pays, then notifies, through `payments` and `email` services that record every call in a Postgres ledger.
- A worker with crash points T2, T4, T5 and T6 and a supervisor that restarts it reproduce the duplicate charge: two charges after a crash at T4.
- `python -m eoa.checker` judges each run from its run directory and summarises each cell of a matrix with Wilson 95% intervals.
- `make matrix` and `make cell` run the `baseline` (18 cells of 30 runs) and `smoke` matrices; CI runs `smoke` on every PR and a matrix on the label `matrix`.

**Not in this release**: the fix. Calls carry no idempotency key and the services' `dedup` variant is a stub; both are planned for v0.2.0.

### Added

- **Image**: `eoa-app`, one pinned image (Python 3.12.16, Postgres 17.12, uv 0.14.0, `uv.lock`) that records its versions in `/etc/eoa/versions.json` (#5)
- **Compose**: `deploy/compose.yaml`, the reference stack, run with `make it-up`, `make it` (runs `tests/integration` against its Postgres) and `make it-down` (#5)
- **CI**: `eoa-ci.yml` runs the native tier on the three runner classes, builds the image on the two Linux classes, and runs the integration tier in the image on the GB10 (#5)
- **Runtime**: integration tests that pin LangGraph 1.3.4's node identity fields and crash-resume behaviour on Postgres; ADR 0002 names the fields the logical-step key reads (#6)
- **Harness**: the canonical reproduction: a crash at T4 without the fix leaves two charges per W1 run in 10 of 10 runs under both launchers, with a minimal payments service and W1 (#7)
- **CI**: a native tier runs ruff, strict mypy on `src/eoa`, and `tests/unit` and `tests/property` on all three runner classes with a pinned uv; a suite that collects no test fails (#57)
- **Make**: `make check` and `make unit` run the native tier's checks inside `eoa-app`, with no host tool (#57)
- **Harness**: workload W1 (`plan`, `charge`, `notify`, `done`) driven by a deterministic scripted chat model, with injected tools, its expected effects and a bounded retry on connection errors (#9)
- **Services**: `payments` and `email` record every call in a Postgres ledger, with per-run `readback` and `lost_reply` variants (`dedup` is a stub), under both launchers (#8)
- **Runtime**: a worker that dies by SIGKILL at crash points T2, T4, T5 and T6, and a supervisor that restarts it at most 3 times and resumes it per durability mode, recording `events.jsonl` (#10)
- **Runtime**: an agent host that runs W1 runs side by side under both launchers, serves each run's events, and kills and reaps its in-flight workers when it stops (#10)
- **Harness**: the W1 fault matrix, as charges/emails: none and T2 1/1; T3 and T4 2/1; T5 and T6 2/1 under `exit` and 1/1 under `async` and `sync`, under both launchers (#10)
- **ADRs**: ADR 0005 (frozen harness interfaces, amended with the agent host's API) and ADR 0006 (the scripted model is the MVP's only model) are accepted (#8, #9, #10)
- **Gates**: `make gate-lint` and `make gate-test` run the template's checks, then the `check` or `unit` role in a Dockerfile stage leaving no image; `make coverage` runs `unit` there (ADR 0010) (#77)
- **Gates**: the `check` role adds `ruff format --check` over `src` and `tests`; the `unit` role measures the line and branch coverage of `eoa` with pytest-cov and fails under 85% (#77)
- **Docs**: `docs/testing.md` names the test tiers, their commands and where a test goes: no load-time `psycopg` import outside two `postgres.py` modules, Postgres tests in `tests/integration` (#80)
- **Checker**: `python -m eoa.checker verdict <run_dir>` judges one run from its run directory and writes `verdict.json`: duplicates, missing effects, belief mismatch, restarts and times (#11)
- **Checker**: `aggregate` writes one row per cell with Wilson 95% intervals; `compare` lists the cells two aggregates differ on, with status 1; input that cannot be read or judged ends with 2 (#11)
- **Harness**: `python -m eoa.harness` makes each run through the run protocol of ADR 0005, with every wait bounded, and writes its run directory, `state.json` and `verdict.json` included (#11, #12)
- **Experiments**: `experiments/matrix.yaml`, carried by the image, defines `baseline` (18 cells x 30 runs, 8 shards) and `smoke` (5 cells x 3 runs, each cell with its expected verdict) (#12)
- **Make**: `make matrix MATRIX=<name> SHARD=i/n` and `make cell CELL=<durability>/<fix>/<fault>` run a shard or one cell on its own Compose stack, as the `matrix` role does under all-in-one (#12)
- **Harness**: a shard writes its aggregate beside its runs and ends with status 1 on a run off its cell's expectation or ended `run_failed`, 2 when it could not be run, 70 on a harness error (#12)
- **Harness**: every `versions.json` names the launcher, host, commit, image id and matrix file with its SHA-256; no run starts without `EOA_GIT_SHA` and `EOA_IMAGE_ID` (#12)
- **Make**: an execution's runs and aggregates land in `experiments/runs/<prefix>/`; a prefix is used once, and a shard that meets one of its names there moves nothing and ends with status 3 (#12)
- **CI**: eoa CI runs the `smoke` matrix in the `image arm64` job after the integration tier and uploads its runs and aggregate as `smoke-<sha>-arm64` (#75)
- **CI**: `matrix.yml` runs a matrix in shards on the PR label `matrix` or a dispatch and uploads each shard's runs and one `cells.csv`, named by matrix, commit and architecture (#75)
- **ADRs**: ADR 0008 (statistics), ADR 0010 (where the gates run) and ADR 0011 (Compose stays local) are accepted; ADR 0005 gains `state.json`, `versions.json` fields and the host layout (#11, #12)

### Changed

- **Harness**: the canonical reproduction runs W1 through the agent host and crash point T4, and still leaves two charges in 10 of 10 runs (#9, #10)
- **All-in-one**: `allinone.sh` starts both tool services and the agent host before every role (#8, #10)
- **Config**: `lint_command`, `test_command` and `coverage_command` are `make gate-lint`, `make gate-test` and `make coverage`; in GitHub Actions the project part names eoa CI's `native` job (#78)
- **Config**: `review_commands` holds `make docker-test`, so the read-only Reviewer may run it (#51, #78)
- **CI**: eoa CI also runs on every push to a `feat/sprint-*` branch, and a later push no longer cancels a push run; ADR 0011 keeps the Compose launcher (`make it`) a local run (#50, #54, #79)
- **Make**: `make it PYTEST_ARGS="<args>"` passes the arguments to pytest in the runner (#52)
- **ADRs**: ADR 0009 is amended: the developer override `deploy/compose.dev.yaml` is dropped, and every result comes from the built image (#80)
- **Make**: the image and stack targets read the commit from the checkout and refuse an `EOA_GIT_SHA`, or an `EOA_TAG` of the environment, that names another commit (#12)
- **Make**: `make it` and `make it-up` fail when a container of the stack does not run the image whose id the runner was given (#12)
- **Runtime**: `agent_host.serve` takes the worker command, as `AgentHost` does, and the agent host's SIGTERM stop is tested end to end (#71, #76)

### Fixed

- **Integration tier**: `make it` and `make it-down` fail on a failed stack or Docker command; the image's `it` role fails without `EOA_PG_DSN` or `tests/integration` instead of skipping (#41)
- **Harness**: the reproduction waits for its start checkpoint before the T4 crash, so its resume never fails with `EmptyInputError` under `async`; W1 no longer imports `typing_extensions` (#45)
- **Gates**: the `unit` role fails on a missing suite, naming it, unless declared not yet present; `make image-check` builds the image it checks; `langchain-core` is declared at 1.9.6 (#68, #69, #70)
- **Runtime**: the LangGraph facts test imports `TypedDict` from `typing`, not the undeclared `typing_extensions`, and checks its own imports and `noqa` reasons (#49, #74, #76)
- **CI**: the smoke step and `matrix.yml` compare the SHA-256 of results copied out of the CI container before extracting or uploading them, and check the runs against the shard's run list (#102)
