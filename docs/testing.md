# Testing Guide

Where each test goes, the command that runs it, and the rules each tier sets. The decisions behind it are ADR 0009 (one image, two launchers), ADR 0004 (the runner classes), ADR 0010 (where the gates run) and ADR 0011 (the Compose launcher stays local); the plan's Section 5.5 is the source of the tiers.

CI has run on GitHub-hosted runners since 2027-01-01 (ADR 0004, amended that day): Linux on arm64 and on x86_64, and macOS. Every time of a CI run in this guide is from before that day, when CI ran on self-hosted machines: the GB10 (arm64), a pair of x86_64 laptops and a MacBook.

## The Tiers

| Tier | What runs | Local command | CI (`.github/workflows/eoa-ci.yml`) |
|---|---|---|---|
| Native | `make docker-test`, then the entrypoint's `check` role (`ruff check` and `ruff format --check` over `src`, `tests` and `docker`, then mypy on `src/eoa`, `docker/hello.py`, `docker/image_inputs.py` and `docker/versions.py`, never on the tests; it fails when any of the three fails), then its `unit` role (pytest on `tests/unit` and `tests/property`, one run per suite, then the line and branch coverage of `eoa` over those runs, which fails under `fail_under` of `pyproject.toml`; both suites exist, so the role's `not_yet_present` line declares none and a missing suite fails it) | `make docker-test`, `make check`, `make unit` | job `native` on `CI_RUNS_ON` (arm64), `AMD64_RUNS_ON` (x86_64) and `MACOS_RUNS_ON` (macOS), with no container: `make docker-test`, `bash docker/entrypoint.sh check`, `bash docker/entrypoint.sh unit` |
| Image | `eoa-app` builds from `uv.lock` and records `versions.json` | `make image`, `make image-check` | job `image` on `BUILD_RUNS_ON` (arm64) and `AMD64_RUNS_ON` (amd64), with `sudo buildah build --isolation chroot --storage-driver vfs` |
| Integration, Compose launcher | hello, then `pytest tests/integration` in the stack's runner service, against the stack's Postgres, services and agent host | `make it` (it-up, the run, then it-down whatever the outcome) | none: no CI job runs Compose (ADR 0011); the maintainer runs it on the MacBook before a PR that touches `docker/`, `deploy/` or `harness/` merges |
| Integration, all-in-one launcher | `entrypoint.sh allinone it`: the whole stack as processes of the container, started in the order Postgres, the tool services (payments and email), the agent host; then hello and `pytest tests/integration`. The launcher starts only what a role needs (`docker/allinone.sh`): nothing for `versions`, `check` and `unit`, Postgres alone for `hello`, and the whole stack for every other role, `it` and `matrix` among them | `make image-check` prints the image's `versions.json` (the `versions` role), then runs the all-in-one hello only, which starts Postgres alone | job `image arm64`, step "Integration tier in the all-in-one launcher with buildah run": `sudo buildah run --isolation chroot --user 10001:10001 ... allinone it` |
| Matrix, Compose launcher | the harness (`python -m eoa.harness matrix`, the entrypoint's `matrix` role) in the runner of a stack of its own, `eoa-mx-<IT_ID>-<i>of<n>`: one shard of a matrix of `experiments/matrix.yaml`, or one cell of it. It prints each run's verdict, then the aggregate of what it ran; the run directories and the shard's aggregate land in `experiments/runs/<prefix>/`, and the stack is removed whatever the outcome | `make matrix` (`MATRIX=<name>`, default `baseline`; `SHARD=i/n`, default `1/1`; `RUN_PREFIX=<prefix>`, default the UTC time, used once), `make cell CELL=<durability>/<fix>/<fault>` | none (ADR 0011) |
| Matrix, all-in-one launcher | `entrypoint.sh allinone matrix <name> --shard i/n`: the whole stack's processes in one container, as for `it` in the row above, then the harness on the image's own `/app/experiments/matrix.yaml` | none: the local form is the Compose row above | two entry points (The Matrix in CI, below): the smoke matrix step of eoa CI on every run, and the matrix workflow on a dispatch or a label |
| Benchmark, Compose launcher | the benchmark of the fix's per-call overhead (`python -m eoa.harness.bench`, the entrypoint's `bench` role) in the runner of a stack of its own, `eoa-bench-<IT_ID>` (The Benchmark, below); its four files land in `experiments/bench/<prefix>/`, and the stack is removed whatever the outcome | `make bench` (`RUN_PREFIX=<prefix>`, default the UTC time, used once) | none (ADR 0011) |
| Benchmark, all-in-one launcher | `entrypoint.sh allinone bench`: the whole stack's processes in one container, as for `it`, then the same benchmark | none: the local form is the Compose row above | the bench workflow, on the label `bench` or a dispatch (The Benchmark, below); in eoa CI, the integration tier runs the `bench` role with small counts (`tests/integration/test_bench.py`) |
| Barista evaluation, no gate | the 75 typed texts of `experiments/model/orders.json` and `experiments/model/wishes.json` against the real model of a running `eoa-llm` (Measuring the Barista, below); its table lands in `experiments/model/results/` | `make llm-eval-orders` (`EOA_LLM_URL=<url>`) | none, so no CI job needs the weights or the image: `tests/unit/model/test_order.py`, `tests/unit/model/test_live_order.py` and `docker/tests/test_order_eval.py` use a stub |

`make check` and `make unit` build the image from the working tree and run the same `check` and `unit` roles inside `eoa-app` (`docker run --rm --read-only --network none`), so no host needs uv, ruff, mypy or pytest. The native CI jobs run those roles on the runner instead, in the environment `uv sync --frozen` builds from `uv.lock`.

A target takes its settings from the command line, as in `make matrix SHARD=3/8`. One that the shell exports is refused with status 2, before anything runs (#246): the table at the top of the Makefile, `USES_<setting>`, says which target reads which.

The host gates need BuildKit with the buildx plugin: `make gate-check` and `make gate-unit` (and so `make gate-lint`, `make gate-test` and `make coverage`) build a stage of `docker/Dockerfile` with `docker buildx build --output type=cacheonly --no-cache-filter`, and the stage runs its role with `RUN --network=none`, none of which the legacy builder knows. Each gate first runs `docker buildx version` and, when that fails, stops before any build with a message that names BuildKit and this guide. The gates are checked on the GB10 with Docker 29.2.1, buildx v0.31.1 and BuildKit v0.27.1 (`docker buildx inspect`), the lowest versions they were run with: nothing older was tried, and the Makefile checks that buildx is there, not its version. The targets that build `eoa-app:<commit>` and `make llm-image` make the same check before they build, with a message that names the README, then pull the base images that are not there yet (The Application, below, Its downloads), and then run `docker build` with `DOCKER_BUILDKIT=1`, so that BuildKit is used whatever the shell exports. `make lock` and the CI jobs, which build with buildah, are outside this check.

## The Matrix in CI

No CI job runs `make matrix` or `make cell` (ADR 0011): CI runs the harness under the all-in-one launcher, inside the built image with `sudo buildah run --isolation chroot --user 10001:10001`, through two entry points.

- **The smoke matrix step of eoa CI** (`.github/workflows/eoa-ci.yml`, job `image arm64`, on every pull request and every push run of the workflow): after the integration tier, the step "Smoke matrix in the all-in-one launcher with buildah run" runs `allinone matrix smoke`, the `smoke` matrix of the image's `experiments/matrix.yaml`, whose cells each carry an expectation: 8 cells of 3 runs, 24 runs. Five cells have no fix and expect what v0.1.0 measured, a duplicate charge in three of them (`sync/none/T4`, `exit/none/T5`, `async/none/T3`). Three have a fix, one for each fix value, `async/client/T4`, `async/server/T4` and `async/both/T4`: the crash at T4 that duplicates the charge without a fix must leave one charge and one email, no belief mismatch and one restart, as ADR 0007, Section 5, states for every cell with a fix, so every run of the workflow proves each fix value end to end. The step is bounded by its `timeout-minutes`, 4; `docker/tests/test_workflow.py` keeps the matrix's runs within half of that at 4 s a run, more than twice the slowest run measured on the GB10. The harness ends with 1 on a run off its cell's expectation or ended `run_failed`, with 2 when the shard could not be run and with 70 on an error of its own, and each fails the step. Whatever the outcome, the next step copies the run directories and the aggregate out of the working container, proves the copy by its SHA-256, and uploads them as the artifact `smoke-<commit>-arm64`.
- **The matrix workflow** (`.github/workflows/matrix.yml`) runs a matrix in shards on one image and has two ways in: `workflow_dispatch`, with the inputs `class` (`arm64`, the default, or `amd64`), `matrix` (a matrix of `experiments/matrix.yaml`, default `baseline`) and `shards` (the shard count; empty takes the one the matrix file gives), at the tip of the branch it is dispatched from; and the label `matrix` added to a pull request, which runs `baseline` on the `arm64` class at that PR's head, while any other label starts a run whose jobs are all skipped.
  - Job `build` builds `eoa-app` with buildah, reads its id and, in it, the matrix, and hands the image to the other jobs as an artifact kept two days (`IMAGE_RETENTION_DAYS`); a `shard` or `cells` job that starts later than that fails by design, naming the expiry, and all jobs are then re-run.
  - One `shard` job per shard runs `allinone matrix <name> --shard i/n` in that image, then copies its run directories and its aggregate out the same proven way and uploads them, also after a failed shard.
  - Job `cells` (named `cells.csv` among the checks) runs `python -m eoa.checker aggregate` over the run directories of all shards and publishes `cells.csv` only when they are exactly the matrix's runs, each with its `verdict.json`, and the rows match the matrix's cells and runs per cell.
  - **The bounds** (`timeout-minutes`): `build` 30 minutes, a `shard` job 90, `cells` 45. The last two are the slowest job on the `amd64` class with a quarter added, rounded up to a quarter of an hour, and `docker/tests/test_workflow.py` holds that rule against the shard counts of `experiments/matrix.yaml`. The slowest shard job is 67.4 minutes: 30.4 before its first run (the slowest seen of each step, of which the image download is 25.6), 36 for the 216 runs of a shard of `full` at 10 s a run, and 1 for the copy and the upload. The slowest `cells` job is 32.4 minutes: the same 30.4 and 2 for the run directories.
  - **The `full` matrix** (72 cells of 30 runs, 2,160 runs) runs in 10 shards of 216 runs. A shard takes every tenth run and a cell is 30 runs in a row, so each shard holds 3 runs of every cell, and so every durability, fix value and fault equally; a lost shard takes 3 of the 30 runs of each cell. Its expected time, from the times measured without a fix (3.44 s a run and 20.4 minutes before the first run on `amd64`, 1.97 s and 3.9 minutes on `arm64`):

    | Class | A shard job, expected | A shard job, slowest | The whole run, expected | The whole run, slowest |
    |---|---|---|---|---|
    | `amd64`, taken as two jobs at once | 34 min | 67.4 min | 3.4 h | 6.7 h |
    | `amd64`, one runner of the pair out | 34 min | 67.4 min | 6.2 h | 12.3 h |
    | `arm64`, two to four jobs at once | 12 min | 22.9 min | about 1 h | 2.5 h with two at once |

    The whole run counts `build` and `cells` and no wait for a free runner. That the `amd64` class runs two jobs at once is the count of the self-hosted machines it had (ADR 0004), not a measurement of a matrix run; no run with a fix was timed on that class, which is why 10 s a run stands for the slowest. With one `amd64` runner out and every job at its slowest the run ends 11.8 hours after the image was made, inside the first of the two days the image is kept, so a re-run of the failed jobs can start the day after; a re-run started more than a day after the image may meet the expiry.

**A short copy is read again.** Every file that leaves a working container in these three workflows (the archive of the run directories and the run list in eoa CI's copy step and in each `shard` job, the run list of the whole matrix and `cells.csv` in the `cells` job, and the archive of the benchmark's directory in the bench workflow, The Benchmark, below) leaves through one shell function, `checked_out`: the SHA-256 of the file is computed in the container, its bytes arrive on the runner on the standard output of `buildah run ... cat`, and the file is used only when its SHA-256 on the runner is the same. A short copy is a file that arrives with another SHA-256 while the file in the container is intact: in eoa CI run 51725093959 the archive arrived whole and no byte of the run list did (#154). Its cause is not established, so the steps bound its cost and keep it visible; they do not remove it.

- A short copy is never used. The step reads the file again, at most 3 reads in all (the constant `COPY_READS` of `checked_out`), and prints for each read the digest in the container, the digest on the runner and the bytes that arrived.
- A file that is whole at its second or third read is used, and the step says so in two places: a `::warning::` annotation on the job, and a line in the job's summary (`GITHUB_STEP_SUMMARY`), each naming the file and the read at which it was whole (`short copy of <file> out of the container: read again, whole at read 2 of 3`). The summary of a run is where to count short copies.
- When all 3 reads are short, the step fails with `incomplete copy: <file> is sha256 ... in the container and sha256 ... on the runner, where <n> bytes arrived: it is not used`, and nothing is extracted or published.
- Only the bytes of the file are read again. A digest that cannot be read in the container (`sha256sum` printed no SHA-256) fails the step at once, since another read of the file cannot repair it, and so does a `buildah run` that ends with an error.

`docker/tests/test_workflow.py` runs the steps' own scripts against a stand-in for `sudo buildah run` that gives a file short once and then whole, short at every read, and whole at once.

## The Benchmark

The benchmark measures what the fix of ADR 0007 costs per call (ticket 4c.1, #16): the time of one `payments.charge` call, with no fault, under each fix value `none`, `client`, `server` and `both`. It is no test of the tiers above: it asserts no time, and fails only when its measurement is not one.

- **What is timed.** A call goes through the path the worker uses: the tools `eoa.runtime.worker.bind_tools` returns for the fix value, the plain HTTP call under `none` and the Effectful decorator around it under the three others, with the Postgres intent log under `client` and `both`; the services are given the variants a run of that fix value gives them. Each call is the one call of one node execution of a compiled graph on the Postgres checkpointer, at durability `sync`, so each has a logical step key of its own. The clock (`time.perf_counter_ns`) surrounds the tool call alone: the checkpoint the graph writes after the node is outside it. Inside the timed interval is the bound tool's call and nothing else: all that the tool does for its fix value, so the decorator's key and its statements on the intent log where the fix value has them, the HTTP request, and the service's whole handling of it, with dedup where the fix value turns it on. Outside it, under every fix value: the rest of the node, the building of the graph and the checkpoint writes, the opening of the two service clients, of the checkpointer and of the intent log, the `PUT` that sets the variants, and the read of the ledger after the calls.
- **The counts.** 5 repetitions of 200 calls for each fix value, 4000 calls in all; each repetition is one thread, so one run id in the ledger. After each repetition the benchmark reads the ledger and ends with status 1 unless it holds one charge per timed call, each with its own key (under `none` no key is sent, so each row's key is empty).
- **The order.** A block is one repetition of one fix value, 200 calls. The blocks are interleaved by repetition: repetition r runs the four fix values, in their order rotated left by r, before repetition r + 1 starts. So a drift over the benchmark (a cache that warms, tables that grow, another job on the machine) falls on every fix value, not on those a fixed order would run last and where it would read as the fix's cost. With 5 repetitions: repetition 0 `none`, `client`, `server`, `both`; repetition 1 `client`, `server`, `both`, `none`; repetition 2 `server`, `both`, `none`, `client`; repetition 3 `both`, `none`, `client`, `server`; repetition 4 as repetition 0. So over the 5 repetitions each fix value has one of the four positions twice and each of the three others once: `none` is first twice and `both` is last twice, which only a multiple of four repetitions would even out. The order is deterministic, and the one that was run is in `method.json` (`order`, the fix values of each repetition as run) and on the line `bench order:` of the output. What the order does not even out: the ledger and the checkpoint tables grow with every block, but a service's dedup table grows only under `server` and `both`, and the intent log only under `client` and `both`, so a later block of those fix values meets a larger table of its own, and that growth is in their rows. `times.csv` keeps the repetition and the call of every time, so a drift can be read there.
- **How H2 is read.** `bench.csv` has no overhead column. The overhead of a fix value is its `p50_ms` minus the `p50_ms` of `none` on the same architecture: a difference of two medians, each over the 1000 pooled calls of its fix value, not a median of paired differences, since no call under one fix value is paired with a call under another. The first timed call of each repetition is in the sample, 5 of the 1000: the variants' `PUT` went through the same client before it, so it is that client's first `POST`, not its first request, and under `client` and `both` it sends the first statement on the intent log's connection. Leaving those 5 out would move either percentile by at most 5 places in the sorted times. That is little for p50, the 500th of them. But p99 is the 11th slowest of the 1000 times, so only 10 calls are slower, and up to 5 of those can be first calls: p99 is the one to read with them in mind. The `arch` column holds the machine name (`aarch64`, `x86_64`), while the workflow's class and its artifact's name say `arm64`, `amd64`.
- **The output**, under `experiments/bench/<prefix>/`: `bench.csv` (one row per fix value and architecture: `count`, `p50_ms`, `p99_ms`), `times.csv` (every per-call time, in milliseconds, with its fix value, repetition and call number), `method.json` (the percentile method, nearest rank, with the counts and the durability) and `versions.json` (the fields a run's has: the commit, the image id, the architecture, the host and the launcher). `bench.csv` is written last, so a directory that holds one holds a whole benchmark, and a call that fails leaves none. A prefix is used once.
- **`make bench`** runs it on the host's Compose stack, by the rules of `make matrix`: a stack of its own, the commit of the checkout, a prefix whose directory exists refused with status 2 before a stack starts, a project that already has containers, networks or volumes refused with status 3, and status 129, 130 or 143 after a signal. Nothing is copied to the host after a benchmark that failed. No CI job runs it (ADR 0011).
- **The bench workflow** (`.github/workflows/bench.yml`) runs it in CI and has two ways in, as the matrix workflow has. Adding the label `bench` to a pull request runs it on both classes (`arm64` and `amd64`), one job per class, at that PR's head, while any other label starts a run whose one job is skipped. A dispatch, with one input, `class` (`arm64`, the default, or `amd64`), runs it on that class at the tip of the branch it is dispatched from; GitHub dispatches a workflow only when its file is on the default branch, which this one reaches with the release, so until then the label is the one way to start it. Each class's job checks that its runner's architecture is the class's, builds `eoa-app` with buildah as the matrix workflow does, runs `allinone bench` with the full counts inside the image, copies the benchmark's directory out of the working container through `checked_out` (A short copy is read again, above) and uploads it as the artifact `bench-<commit>-<architecture>`, whose commit is the PR's head on a label run, not the merge commit. One label run gives the two architectures' rows, as does one dispatch per class.

The times of two architectures, or of the two launchers, are not one sample: each `bench.csv` names its architecture in every row, and its `versions.json` names the launcher and the host.

## The Configured Gates

The gates `.agents/config.json` names, which the agents and the template's Quality Gate run (ADR 0010):

| Key | Command | What it runs on a host |
|---|---|---|
| `lint_command` | `make gate-lint` | `make lint` (the agent configuration, the policy sources and the skill mirror), then `make gate-check`: the `check` role in the `gate-check` stage of `docker/Dockerfile` |
| `test_command` | `make gate-test` | `make test` (the policy suite), then `make gate-unit`: the `unit` role, coverage included, in the `gate-unit` stage |
| `coverage_command` | `make coverage` | `make coverage-threshold` (`fail_under` of `pyproject.toml` equals `coverage_threshold`), then `make gate-unit`, which fails under it |
| `integration_test_command` | `make it` | the integration tier under the Compose launcher (The Tiers): it builds the image and starts a stack, and is the maintainer's step on the MacBook (ADR 0011) |

`make lint` and `make test` alone are the template's checks of the agent configuration and policy; the configured gates run them first and add the project's own lint, type check, tests and coverage. On a host that part is a gate stage built with a cache-only output from the working tree, so it leaves no image. In GitHub Actions (`GITHUB_ACTIONS=true`) the Quality Gate's runner has no Docker and no locked environment: there the project's part prints a notice that names eoa CI's `native` job, which runs the same two roles on the three runner classes, and only that part passes without running.

`make docker-test` is no configured gate. It is the static part of the native tier: the `native` job runs it, and a Reviewer runs it as an entry of `review_commands` (next section).

## The Gates a Reviewer Runs

A Reviewer is a read-only agent: the command policy runs for it a configured gate only as its whole line, and an entry of `review_commands` in `.agents/config.json` only as the entry's words exactly (template ADR 0016; no entry here ends with `*`, so none takes an argument). On a PR where CI cannot be cited (one that changes `.github/` or a gate command), it runs the three configured gates with the lines below, each alone and in the foreground, and each stage once.

| Line | Allowed as | What it runs | Wall time on the GB10 |
|---|---|---|---|
| `make gate-lint` | `lint_command`, whole | `lint`, then ruff and mypy in the `gate-check` stage | 4 s |
| `python3 -m unittest discover -s .agents/policy/tests -p '<pattern>'`, once per pattern of `agent-delivery` Section 7 (Local gates in parts) | the allowlist's own `python3 -m unittest` | the `test` half of `make gate-test`: the policy suite | each part under 150 s by that section; not timed for this table |
| `make gate-unit` | `review_commands` | the other half of `make gate-test`, and the second stage of `make coverage`: pytest on `tests/unit` and `tests/property` with coverage, which fails below `fail_under` | 29 s |
| `make coverage-threshold` | `review_commands` | the first stage of `make coverage`: `fail_under` of `pyproject.toml` equals `coverage_threshold` | under 1 s |
| `make docker-test` | `review_commands` | the static checks of the native tier (no configured gate runs them), its test files side by side (`scripts/run_tests.py`) | 84 s |

The rules that follow:

- `make gate-test` is `test` then `gate-unit`, and `test` alone runs for minutes: a Reviewer never runs `make gate-test` whole, though the policy would allow the line. Its parts are the policy suite's patterns and `make gate-unit`.
- `make coverage` is `coverage-threshold` then `gate-unit`, and takes 30 s. After `make gate-unit` ran for the test gate, `make coverage-threshold` completes the coverage gate, and `make coverage` would run the unit stage a second time. `make coverage` whole is the line to run when the test gate is not run.
- A line is run as it is written. The policy denies a listed line with anything added: an argument (`make gate-unit EOA_TAG=mine`), a pipe (`make gate-unit | tail -n 5`), a redirection, or a second target. Two forms are allowed: the bare `time` keyword before any of these lines, and one `| tail -n N` or `| head -n N` after a configured gate (`make gate-lint`, `make coverage`), never after a `review_commands` entry.
- None of these lines leaves an image, a container or a stack. `gate-check` and `gate-unit` are stages of `docker/Dockerfile` built with `--output type=cacheonly` (ADR 0010): the run adds build cache and nothing else, which `docker system df` showed before and after the runs timed here (1658 images and 14 containers both times). The targets that build `eoa-app:<commit>` (`make image`, `make image-check`, `make check`, `make unit`, `make it-up`, `make it`, `make matrix`, `make cell`, `make bench`) and `make lock` are not a Reviewer's: no entry lists them. `make it` is `integration_test_command`, so the policy would run that one line; a Reviewer still does not run it, since it builds the image, and it stays the maintainer's step on the MacBook.
- The times were taken on 2026-12-23, each line run once and alone, with the image's base and dependency layers already in the build cache. After a change to `docker/Dockerfile`, `pyproject.toml` or `uv.lock`, the first gate stage rebuilds those layers and takes longer; that case was not timed. A line that would pass the foreground limit is reported as a gate not run, never moved to the background (`agent-delivery` Section 7).
- The policy hook reads `review_commands` from the main checkout, not from the PR's head: a PR that changes the list does not change what its own Reviewer may run. `.agents/policy/tests/test_project_review_commands.py` pins the list, that the policy allows each line, and that the lines cover `make gate-test` and `make coverage`.

## Native Tests Run Without libpq

The native tier installs the locked dependencies on the runner, and no runner has libpq. `psycopg` is installed without its binary extra (ADR 0009) and loads the image's `libpq5`, so on a native runner `import psycopg` fails with `ImportError: no pq wrapper available`. PR #59 failed CI in Sprint 2 on exactly that, when a unit test imported it.

The rules that follow:

- Unit and property tests (`tests/unit`, `tests/property`) run natively, without libpq: they never import `psycopg`, `langgraph.checkpoint.postgres`, or a module that imports either when it loads.
- In the package `src/eoa`, only two modules import `psycopg` at load time: `src/eoa/services/postgres.py` (the services' ledger) and `src/eoa/runtime/postgres.py` (the runtime's checkpointer, which also imports `langgraph.checkpoint.postgres`). Every other module of `src/eoa` imports them inside the function that needs Postgres, as `eoa.services.server`, `eoa.runtime.worker` and `eoa.runtime.agent_host` do. Code that runs only in the image is outside this rule: `docker/hello.py` imports `psycopg` at load time.
- One unit test guards this for the whole package: `tests/unit/test_eoa_no_libpq.py` walks every module under `src/eoa`, in whatever package, so a new module or a new package is checked with no list to edit. It checks each module twice, since each check misses what the other sees: a scan of the imports a module makes when it loads, which follows the modules of the package it imports and names the chain to the import, and a load of each module (the `__main__` modules apart, since importing one runs its command) in a fresh interpreter where `psycopg`, `psycopg_pool` and `langgraph.checkpoint.postgres` fail to import, as on a native runner. Only the two `postgres.py` modules above may import them at load. The guards written before it for one package each (`tests/unit/services/test_no_libpq.py`, `tests/unit/runtime/test_runtime_no_libpq.py`, `tests/unit/harness/test_harness_no_libpq.py`, `tests/unit/checker/test_checker_no_libpq.py`) stay beside it; a new module needs no entry in their `MODULES` lists to be covered by this rule.
- Every test file of `tests/unit` has a unique basename across the whole suite, whatever its directory: `tests/unit/services/test_no_libpq.py` and `tests/unit/runtime/test_runtime_no_libpq.py`, never two `test_no_libpq.py`. The suite has no `__init__.py` and pytest runs in its default import mode, so a test module is imported under its basename alone: pytest refuses a second module of one basename at collection, and the whole unit run stops. The same holds within `tests/property`, which is its own run. `conftest.py` is outside the rule: pytest loads one per directory. `docker/tests/test_testing_guide.py` checks the basenames in `make docker-test`.
- A test that needs Postgres, `psycopg` or the Postgres checkpointer belongs in `tests/integration`, which runs only in the image, under either launcher. The modules there that use `psycopg` or `langgraph.checkpoint.postgres` import them at load time, but only under `if HAVE_DEPS:` (`if HAVE_LANGGRAPH:` in `test_langgraph_facts.py` and `test_duplicate_repro.py`), a flag set from `importlib.util.find_spec`, so each module still loads on a host without them. Their tests skip when those dependencies are missing or `EOA_PG_DSN` is unset, and the entrypoint's `it` role refuses to run without `EOA_PG_DSN`, so the tier never passes by skipping everything. Both launchers export `EOA_PG_DSN`.

## Results Come From the Image

Every result comes from the built image: the native tier proves the code without containers, and the integration tier runs only in `eoa-app`. There is no developer override with a source mount: `deploy/compose.dev.yaml` is dropped (ADR 0009, amended by ticket 2b.4, #80). It would bind-mount the source, and ADR 0003 denies agents every bind mount on the command line (`docker-mount-source`), while a bind mount written in `deploy/compose*.yaml` is one the policy does not read (ADR 0003, Known limits); a run from the mounted tree would also test other bits than the image. After a change, rebuild the image (`make it`, `make check` and `make unit` do it) instead of mounting the tree.

## The Submission and the Released Image

Two scripts and a workflow make and start the submitted archive (#19). `make docker-test` runs them against stand-ins for Docker, buildah and the PDF tools. Two of the three have also been run for real, for v0.4.0 on 2026-12-31: the workflow, started by hand, pushed the images, and `scripts/bundle.sh` built the archive from the tag. The third, `sh scripts/reproduce.sh app`, has not been run on a real machine, as far as is known (Where the Application Has Run, below).

- **`scripts/bundle.sh`**: `sh scripts/bundle.sh <tag>`, with the options its head explains, builds the archive. `sh scripts/bundle.sh tests` runs `make gate-unit`, `make it` and `make docker-test` at a clean commit and writes what each printed to a file, with the commit, the date and the machine. Its tests: `docker/tests/test_bundle_script.py`.
- **`sh scripts/reproduce.sh app`** starts the application from the archive, without Git, make or python3, as the same Compose project as `make up`, with the same password file and image names, so each finds what the other made; `app stop` removes it. `make up` keeps a running Postgres and its accounts whichever of the two started it. `app` has no such rule: Compose replaces Postgres, and the accounts are gone, when it was started from another image than this commit's present one, for example after a commit or a build. Its tests: `docker/tests/test_reproduce_script.py`.
- **`.github/workflows/release-image.yml`** builds `eoa-app` for arm64 and x86_64 and pushes both with their manifest list, on a version's tag or a dispatch, never on a pull request. Its tests: `docker/tests/test_release_image.py`.

## The Model Service

`eoa-llm` is the application's model service (ADR 0012, Section 9): llama.cpp's server with one file of weights, built from `docker/llm/`. It is not part of any tier above. The tests of the adapter (`tests/unit/model/`) and of the commands (`docker/tests/test_order_eval.py`, `docker/tests/test_model_eval.py`) use a stub of its HTTP interface; the image itself is built and tried on the maintainer's machines, since it needs the network at build time: no CI job builds it, and no agent does on its own. The maintainer decides who does.

- **The pins** are in one file, `docker/llm/pins.env`. Each is recorded there with its source (#168, the comment of 2026-12-26). The server's digest is a multi-architecture index, so it is the same for arm64 and x86_64. The weights' SHA-256 and size are the publisher's, about 2.1 GB: the build downloads the file from the pinned snapshot and fails unless both match. Nothing is downloaded at run time. Should a pin be changed to a value not known yet, it is written `TO_BE_RECORDED`, and `make llm-image` then stops before any docker command, naming the pin and what gives its value; `make llm-pins` makes the same check for both architectures and builds nothing.
- **The server's licence** is the MIT License (`MIT`), "Copyright (c) 2023-2026 The ggml authors": the [`LICENSE` of llama.cpp](https://github.com/ggml-org/llama.cpp/blob/4d2408eae/LICENSE) at the pinned build's commit.
- **The model's licence** is the "Qwen RESEARCH LICENSE AGREEMENT", release date September 19, 2024 (`LicenseRef-Qwen-Research`): the [`LICENSE` of the pinned snapshot](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/blob/7dabda4d13d513e3e842b20f0d435c732f172cbe/LICENSE). Its Section 2a grants use, copying, modification and distribution "FOR NON-COMMERCIAL PURPOSES ONLY", and its Section 1i defines non-commercial as "for research or evaluation purposes only": whoever builds or runs `eoa-llm` is bound by that. Its Section 3 allows redistribution only when the recipient gets a copy of the agreement, modified files say that they were modified, and a "Notice" text file carries: "Qwen is licensed under the Qwen RESEARCH LICENSE AGREEMENT, Copyright (c) Alibaba Cloud. All Rights Reserved."
- **The weights are not redistributed.** The `eoa-llm` image holds them, so it is never pushed to a registry nor exported, and no weights go into the course's submission bundle: whoever receives the bundle builds the image from its pins, and the build downloads the weights from their publisher. The image's labels name both licences. The fallback model of ADR 0012, Qwen2.5-1.5B-Instruct, is `apache-2.0` by its model card.
- **The server's flags and its health route** were read in llama.cpp's source at the pinned build's commit: every flag of the Dockerfile's `CMD` exists there, and the health route is `GET /health`. `--cache-ram 0` disables the prompt cache in RAM. One limit remains: `--cache-prompt` stays enabled by default, so a slot may keep its last prompt, with what the customer typed, in the server's memory after its answer, and reuse it. The application puts no address in the prompt: the address of the receipt has a field of its own, which the model never gets. The text of the order is sent as the customer typed it. What the memory holds ends with the container, and nothing earlier is claimed.
- **The earlier evaluation**: the 55 requests and their recorded tables belong to the version before the shop, in which a user typed one payment. Its prompt and its twelve rules are in ADR 0012 (Sections 9 and 10, replaced by Section 12). The last commit that held the requests (`experiments/model/requests.json`), the rules and the command that made the tables (`experiments/model/evaluate.py`) is `907c7cf3ef3a4669ea295bbb0e3918e0710243fa`. The tables stay as they were recorded, and say nothing of the barista: `experiments/model/results/qwen2.5-3b-instruct-q4_k_m-arm64-20261226T170715Z.md` and `experiments/model/results/qwen2.5-3b-instruct-q4_k_m-x86_64-20261226T174733Z.md` hold all 55, and `experiments/model/results/qwen2.5-3b-instruct-q4_k_m-arm64-20261226T124525Z.md` the first 40, with the rules as they were before ticket 5.6.
- **The retention check**, `make llm-retention`, sends an order that holds a random marker, with the barista's own request, and reports which of the server's routes show the marker afterwards. It is an observation: what the server keeps in its memory cannot be read this way, and is not claimed.

### Measuring the Barista

The café's barista turns a typed order into basket lines and a wish into products of the menu (`src/eoa/model/order.py`, `src/eoa/model/words.py` and `src/eoa/model/wish.py`, #203 and #242). `make llm-eval-orders` sends 75 texts once each, with the application's own request, rules and marks: 30 clear orders and 10 texts that are no order, from `experiments/model/orders.json`, then 25 wishes and 10 follow-ups, which name products that were just shown, from `experiments/model/wishes.json`. The texts were written before the prompt and are not changed to suit the model, and no example in the prompt is one of them.

- **The bar** is Table 9 of ADR 0014: at least 27 of the 30 orders are read exactly; none of them gives a wrong basket without a mark; none of the 10 texts that are no order gives a line; at least 80% of the wishes are understood; at least 80% of the follow-ups are read exactly; and there is no product that is not on the menu, and no lines for a wish. A mark asks the customer to check a line, so a wrong basket without one is the number that matters most: the table and the output show each in full.
- **What is counted beside it**, in no part of the bar: how many wishes the words of the text alone would read right without the model, and how many the model's keywords alone; orders read exactly but with a mark; wrong baskets with a mark, and how many of them name the expected product as the other meaning of its word; what became of the 10 texts that are no order; replies that code refused for a product the menu does not have; and the seconds.
- **The output**: one line for each part of the bar, `met` or `NOT MET`, then whether the bar is met, and a new table for each run, `orders-`, the model, the architecture and the UTC time, in `experiments/model/results/`. The table also gives the length of the prompt as the server counts it: ADR 0014 allows 800 tokens. The script ends with 0 when the bar is met, with 1 when it is not, and with 2 when it could not be made or a text got no reply of the model, which is no evidence. `make` itself ends with 2 for either and prints the script's status. It is no gate.
- **The time**: about 192 s for the 75 texts in the café's third measurement, with a median of 2.08 s and at most 9.30 s for a text, on a MacBook (arm64). The computer was busy with other work, at a system load of about 10, so these times are approximate.
- **The recorded results of the café: the bar is met in the third round.** Two rounds were measured on 2026-12-29 and one on 2026-12-31, each in one run on a MacBook (arm64). ADR 0014, Section 9, has the figures, each text that the second and the third round missed, and the decision between them.
  - **Round 1**, commit `b95a511` (`experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261229T011352Z.md`): 26 of the 30 orders exact, 1 of 25 wishes understood, and 7 of 10 follow-ups exact.
  - **Round 2**, commit `c7040c2` (`experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261229T051018Z.md`): 26 of the 30 orders exact, one below the bar. Every other part is met: no wrong basket without a mark, 10 of the 10 other texts without a line, 23 of 25 wishes understood, 9 of 10 follow-ups exact, and nothing that is not on the menu.
  - **After round 2 the maintainer accepted the barista with 26 of 30** ([#242](https://github.com/ntsrigaud/exactly-once-agents/issues/242#issuecomment-8175151245)). The bar stayed at 27. A third round was made only because the rules changed later (#284 and #299).
  - **Round 3**, commit `87480d4` (`experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261231T030420Z.md`): 28 of the 30 orders exact, 23 of 25 wishes understood, 9 of 10 follow-ups exact, 10 of the 10 other texts without a line, no wrong basket without a mark, and nothing that is not on the menu. Code read two of the 28 orders, 10 and 21, because the model's reply did not fit them. It was known before the measurement that the rule of #299 helps with these two. Without them it would be 26, so 28 is not the model's own figure.
- **To try the prompt or the rules**, `python3 experiments/model/evaluate_orders.py --practice` sends the texts of `experiments/model/practice.json` instead, or with the names of some sets after it, those sets alone. It prints for each set what came out right and every text that did not, holds no bar and writes no file. Its figures are no measurement: the prompt or the rules were changed after the replies to its seven sets were read; after the seventh, only the rules for spellings, kinds of milk and one mark. Do not change them after a measurement for one of its texts.
- **The recorded result of v0.3.0**, whose bar was 24 of the 30 orders, at most 1 wrong basket without a mark and 9 of the 10 other texts refused: that bar is met at commit `99157bd` (`experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261227T152805Z.md`), in one run on one arm64 laptop: 27 of the 30 orders exact, no wrong basket, and 10 of the 10 other texts refused. The median time is 1.59 s and the longest 8.95 s, for the first text. The known weakness is that the model declined 3 clear orders: "4 mugs", "Please send me the hand grinder." and "We are out of coffee. Could you add two ground coffee and one decaf to my basket?". A customer it declines gets no basket from it; the shop also lets a customer add products by hand.

The maintainer runs it on a machine with Docker, `python3`, `curl` and a network, from the top of a clean checkout of the commit to measure; a detached one is enough. Port 8080 of the loopback address must be free. Paste the three blocks one after the other into one shell (zsh or bash): nothing in them is to be edited. They measure as step 3 of the maintainer's steps below does, without the other checks, and use the same image, container's name and port, so the two are not run at the same time.

**First, build** the model service. With the weights already in Docker's build cache nothing is downloaded.

```sh
make llm-image
```

**Then measure**, with the server published on the loopback address for the evaluation only. `curl` waits for the model at most 180 s. The container is removed at the end, whatever came out.

```sh
TAG="$(git rev-parse --short=12 HEAD)"
docker run -d --pull never --name eoa-llm-check -p 127.0.0.1:8080:8080 --cpus 4 --read-only --tmpfs /tmp --cap-drop ALL "eoa-llm:$TAG" &&
curl -fsS --max-time 5 --retry 60 --retry-delay 2 --retry-max-time 180 --retry-all-errors http://127.0.0.1:8080/health &&
make llm-eval-orders EOA_LLM_URL=http://127.0.0.1:8080
docker rm -f eoa-llm-check
```

**Last, print** the commit and the table.

```sh
git rev-parse HEAD
git status --short experiments/model/results/
tail -n +1 experiments/model/results/orders-*.md
```

**Recording it.** Paste the output of the three blocks on the pull request. The table is committed to its branch under its own name, unchanged, whether the bar is met or not: by an agent from the pasted output, or by the maintainer with `git add` of the file.

### The maintainer's steps

On a machine with Docker, `python3`, `curl` and a network, from the top of a clean checkout of the commit to try; a detached one is enough. Paste the blocks one after the other, in this order, into one shell (zsh or bash): nothing in them is to be edited. Port 8080 of the loopback address must be free. Every `docker run` takes the image step 1 built from this commit, and pulls none.

**Step 1: build** the model service, then `eoa-app`, whose Python asks the health route in step 2, and print the labels, which name the two licences and every pin. The first build downloads the weights, about 2.1 GB, and stops when their checksum or size is not the pinned one.

```sh
make llm-image && make image
TAG="$(git rev-parse --short=12 HEAD)"
docker image inspect --format '{{.Architecture}} {{json .Config.Labels}}' "eoa-llm:$TAG"
```

**Step 2: start it on an internal network**, as UID 10001 on a read-only root with no GPU, and ask its health route from another container of that network. The question is asked at most 60 times, 2 s apart, while the model loads: it prints `200` and the reply's body, or ends with the last error. The server's log follows, then the container and the network are removed.

```sh
TAG="$(git rev-parse --short=12 HEAD)"
docker network create --internal eoa-llm-net
docker run -d --pull never --name eoa-llm-internal --network eoa-llm-net --cpus 4 --read-only --tmpfs /tmp --cap-drop ALL "eoa-llm:$TAG" &&
docker run --rm --pull never --network eoa-llm-net --entrypoint python "eoa-app:$TAG" -c '
import sys, time, urllib.request
last = None
for attempt in range(60):
    try:
        reply = urllib.request.urlopen("http://eoa-llm-internal:8080/health", timeout=5)
        print(reply.status, reply.read().decode())
        sys.exit(0)
    except OSError as error:
        last = error
        time.sleep(2)
sys.exit(f"no healthy answer in 60 attempts: {last}")
'
docker logs eoa-llm-internal
docker rm -f eoa-llm-internal
docker network rm eoa-llm-net
```

**Step 3: measure the barista**, with the server published on the loopback address for the evaluation only. `curl` waits for the model at most 180 s. The last line says whether the bar is met (Measuring the Barista, above), and `docker stats` gives the memory the Compose file's limit is set from (#169).

```sh
TAG="$(git rev-parse --short=12 HEAD)"
docker run -d --pull never --name eoa-llm-check -p 127.0.0.1:8080:8080 --cpus 4 --read-only --tmpfs /tmp --cap-drop ALL "eoa-llm:$TAG" &&
curl -fsS --max-time 5 --retry 60 --retry-delay 2 --retry-max-time 180 --retry-all-errors http://127.0.0.1:8080/health &&
make llm-eval-orders EOA_LLM_URL=http://127.0.0.1:8080
docker stats --no-stream eoa-llm-check
```

**Step 4: run the retention check** on the same container, then search its log for the marker the check sent, and remove the container. The two numbers printed last are the lines of the log and those that hold the marker.

```sh
REPORT="$(make llm-retention EOA_LLM_URL=http://127.0.0.1:8080)"
printf '%s\n' "$REPORT"
MARKER="$(printf '%s\n' "$REPORT" | grep -o 'eoa[0-9a-f]\{16\}' | tail -n 1)"
docker logs eoa-llm-check 2>&1 | wc -l
[ -n "$MARKER" ] && docker logs eoa-llm-check 2>&1 | grep -c "$MARKER"
docker rm -f eoa-llm-check
```

**Step 5: print the two result files**, each under its name:

```sh
git rev-parse HEAD
git status --short experiments/model/results/
tail -n +1 experiments/model/results/*.md
```

**Recording them.** Paste the output of the five steps on the pull request, in a code fence of four backticks, since the retention report holds one of three. The two files are the evaluation's table, `orders-qwen2.5-3b-instruct-q4_k_m-`, the architecture and the UTC time, and the retention report, the same name with `retention-` in place of `orders-`, both `.md` in `experiments/model/results/`. They are committed to the pull request's branch under those names, unchanged, one per commit: by an agent from the pasted output, or by the maintainer with `git add` of each file. A run on the other architecture adds its own two files; their names say which.

## The Application

The web application (ADR 0012, #169) is `eoa-app` in its role `app`, `python -m eoa.app`: a café and its operations page (ADRs 0013 and 0014), and their API. The customer fills a basket, by hand or with the barista, the server prices it, and paying the order starts one run of the agent. It runs in a stack of its own, `deploy/compose.app.yaml`, beside Postgres, the two tool services, the agent host and `eoa-llm`.

- **Start it** with `make up`: it checks the machine, builds `eoa-app` and `eoa-llm` when they are not up to date, starts the stack as project `eoa-app-<IT_ID>` (`eoa-app-local` by default) and waits until each service is healthy. The 900 s it gives Compose bound each wait, of one service for those it depends on and of the command for all of them, and not the whole start, which can take longer. The first start can take several minutes on a slow disk: on a busy laptop with a hard disk the model was loaded only 258 s after its container's start. `web` is healthy once the model has been warmed up, which took 20 to 34 s on a laptop at the README's minimum and has a bound of 150 s (ADR 0012, Section 11). The page is at `http://127.0.0.1:8000`, or at the port `EOA_APP_PORT` names. The port is published on the loopback address alone, and no other service publishes one.
- **When it builds** (#246): an image is up to date when its label `eoa.inputs` is the fingerprint of the tree, a SHA-256 of its Dockerfile, its build arguments and every file its `COPY` instructions take, with content and mode, committed or not. A document that no image holds, a commit alone, or a file's time changes nothing; an ADR does, since `eoa-app` holds them for its tests, and so does `docker/llm/`, which is in both images. `docker/image_inputs.py` computes it and prints for each image that it is up to date, or why it is built. `make build` does this alone. The images of `make image` and of the experiment's targets carry no label, so the first `make build` after one of them builds again, from Docker's cache.
- **A start or a restart while the shop runs** (#246): the accounts, orders and payments are in the memory of Postgres, so neither replaces it. `make up` replaces the application's services when their image has changed, and the model service when its own has. `make restart` builds `eoa-app` alone and always replaces the application's four services (`payments`, `email`, `agent-host` and `web`), keeps the port, and touches neither the model service, even when its files have changed, nor Postgres; it refuses when one of those two does not run. A Postgres that is paused still holds the accounts: both stop, and say how to let it go on. One that has stopped has lost them, since its data is on the container's tmpfs and no volume keeps it: `make up` says so and starts it empty. A run of the agent that is cut off by either stays "busy" (below). A new table, and a column that the application adds itself, reach a running shop when `web` starts again, as the milk of an order line does (`src/eoa/app/postgres.py`; ADR 0014, Section 3). Any other change of the database's tables, or a change of Postgres in `deploy/compose.app.yaml`, does not: `make down`, then `make up`, which removes the accounts.
- **Its settings are given with the command**, as in `make up EOA_APP_PORT=9000`: the shop's targets refuse `IT_ID`, `EOA_APP_PORT`, `APP_SECRETS`, `PULL_TRIES` and `PULL_WAIT` from the environment, and `make logs` also `SERVICE`, so that a value a shell still exports cannot change what they do (#246).
- **What it checks before it pulls or builds** (#189): the Compose and Buildx plugins, that `EOA_APP_PORT` is a port, that Docker answers this user, that its Engine is version 25 or later (the health checks need it), that Docker has 4 CPUs or more (the limit of `eoa-llm` is 4, and Docker refuses a limit above what the machine has), that this user has the rights to the password's directory and file, which an earlier start with `sudo` takes away (#198), and that the port is free or already this stack's. It stops at the first one that fails, with one message. Less than 8 GB of memory is one warning, and the start goes on. `docker/machine.sh` asks all but the plugins. The CPUs and the memory are those Docker reports: with Docker Desktop, those of its virtual machine.
- **Its downloads** (#188): before each build, `docker/pull.sh` pulls the base images that its Dockerfile names by digest and that are not there yet, with at most 5 tries, 10 s apart. The build of `eoa-llm` then downloads the weights with `docker/llm/fetch.py`, in at most 10 tries, each of which asks for the part of the file that is still missing. When all tries fail, the command ends and can be run again: the finished steps of the build are kept, and a download of the weights that broke off starts from the beginning.
- **Stop it** with `make down`: it removes the containers, the networks and the volumes, fails while anything of the project remains, then removes the password's file, and its directory too when nothing else is in it (#198). When something else is, such as the password of another `IT_ID`, it keeps the directory and says why. Without the rights to the directory it fails after the stack is removed, and prints the command with `sudo` that removes the password. Every account, payment and ledger row is on the containers' tmpfs, so all of them go with the stack. The two images stay.
- **The password of its Postgres** is made at the first start from `/dev/urandom` and written to `.eoa-app/eoa-app-<IT_ID>.env`, which its owner alone can read. The directory holds a `.gitignore` of `*`, so git never sees it. It is never printed. A second `make up` keeps it.
- **When it does not start**, `make up` leaves the stack for its logs and prints the command that reads them. The likely causes: too little memory, or a machine so busy, its disk above all, that a service is not healthy within its start period of 600 s and the three checks after it. Stop what keeps the machine busy, run `make down`, then `make up`.
- **When every confirmation is answered "busy"**, 4 runs are not shown ended. A run whose agent host was stopped alone stays so for the life of the stack (ADR 0012, Section 8): `make down`, then `make up`, is the one remedy.
- **No CI job starts this stack (ADR 0011), and no agent does on its own**: the maintainer decides who runs it. What the tests check without the stack: `docker/tests/test_app_compose.py` reads the Compose file, `docker/tests/test_app_make.py` runs the shop's targets against a stand-in `docker` that keeps images and containers, `docker/tests/test_image_inputs.py` changes each kind of input, and `docker/tests/test_app_page_script.py` runs the scripts of both pages on a stand-in for the browser, where `node` is installed. `tests/unit/app/` tests the routes on a store in memory. `tests/integration/test_app.py`, `test_app_accounts.py`, `test_app_orders.py` and `test_app_operations.py` run the application as a process beside the real services, Postgres and agent host, with a stub of the model's HTTP interface, under both launchers of the integration tier.
- **Its memory**: the integration tier measures the process at rest and under 4 logins at once, and prints both as a warning of the test run. On the GB10 (arm64, eoa CI run 51953658582) it was 92 MiB at rest and 219 MiB at its peak. The Compose limit is 512 MiB.

### The Recorded Run

[docs/app/recorded-run.md](./app/recorded-run.md) holds one wish and one order of the café, the order made four times with the real model: the crash just after the payment and the lost reply, each with the fix off and with it on. It was recorded on 2026-12-29 at `6bd2c96` on the Mac (arm64). The wish was understood as in the measurement, and the charges were the expected 2, 1, 2 and 1. The page of version 0.3.0, the same order at `44287e6` with the same charges, is in the commit `ff01f91`.

**What it covers.** The script uses the application's HTTP API and not its page, so the run speaks for the program behind the page: `src/eoa/app/orders.py`, `src/eoa/app/operations.py`, `src/eoa/app/timeline.py`, `src/eoa/model/`, `src/eoa/runtime/`, `src/eoa/effects/`, `src/eoa/services/`, `src/eoa/workloads/`, `deploy/compose.app.yaml` and `docker/llm/`. When #273 was written, on 2026-12-30, one file of them had changed since `6bd2c96`, `src/eoa/model/order.py` (#284): its new rules count only for a text that is typed after products were shown, and the script sends none. What the model is asked had not changed, and neither had the script. Two more files of the application had: `src/eoa/app/web.py` serves the page's new files, with the same routes under `/api/`, and `src/eoa/shop/catalogue.py` describes the decaf beans in other words, with the same prices. So the recording stays, and no new one was made.

**What it does not cover.** The page, `src/eoa/app/static/`, which was made anew after it, and a text that is typed after products were shown: how such a text is read was changed later (#284 and #299), and the barista was measured again after that, on 2026-12-31 (Measuring the Barista, above). Since #299 code also reads a plain order that the model did not; in that measurement the model read the recorded order itself. The new page was tried by hand: on 2026-12-30 the maintainer made the four cases on the MacBook (arm64) with the real model, at `336578a`, with 2, 1, 2 and 1 charges of $4.60 each ([#283](https://github.com/ntsrigaud/exactly-once-agents/pull/283)). After #284 and the last changes of the page (#272), the maintainer followed the README's steps 4 to 6 of pull request #291 there, with the application at `f022c2a`, again with 2, 1, 2 and 1 charges for the four cases (Checking the Shop by Hand, below). Neither is a recorded run: they have no page of their own.

`experiments/model/record_run.py` makes the recording on the maintainer's machine. It needs Docker, git and `python3`, a checkout of the commit to record (a detached one is enough) with no change to a file git follows, and port 8000 of the loopback address free. It records only when the image of each container was built from this commit's files: it compares the image's label `eoa.inputs` with the fingerprint of the files, and refuses a file that an image takes and git does not have. The label is trusted, so change no file while the images are built. When the shop already runs from an earlier commit and `eoa-app` has changed since, `make up` leaves Postgres on the older image, and the script says so and stops: run `make down`, then `make up`. The script does not look at `deploy/compose.app.yaml`: after a change of that file, also run `make down`, then `make up`, before you record.

```sh
make up && python3 experiments/model/record_run.py > /tmp/recorded-run.md
```

The page goes to a file outside the checkout, since the script refuses a checkout with changes. What the script is doing stays on the terminal. It uses the application's HTTP API as the two pages do:

1. It creates an account under a random name, with the consent the application shows.
2. It asks the barista for "something warm, not too strong, under $5", and keeps what was understood and which products were shown. Nothing goes into the basket.
3. For each of the four cases it chooses the fix and the failure, has the barista read "I'd like 3 medium roast and one travel mug", checks the basket, pays the order and waits for its end, at most 180 s.
4. It prints the whole page: the wish, the order, the charges and receipts, the steps of each order, the commit, the two images' ids, the weights' checksum, and the machine without its host name.
5. It deletes the account, which the application allows about a minute after the last payment. The password is never printed.

It ends with 0 when the charges are 2, 1, 2 and 1, with the expected steps and one receipt each, and the wish was understood as in the measurement. It ends with 1 when it made the page but something is not as expected, which it names, and with 2 when it could not record, or could not delete the account: it says why. It also ends with 2 when the barista declines the order or takes it for a wish, and then nothing is recorded.

**Recording it.** After a 0, copy the file over the page, unchanged, and commit it. The test compares the page with the script's form and checks its values:

```sh
cp /tmp/recorded-run.md docs/app/recorded-run.md
python3 -m unittest discover -s docker/tests -p test_model_eval.py
make down
```

### The First Request After a Start

`experiments/model/first_request.py` times the first two orders the barista reads after a start (#190, #210; ADR 0012, Section 11). It creates an account under a random name, sends "two bags of dark roast please" and then "two french presses and two hand grinders", prints for each the seconds it took and whether the basket is what was typed, and deletes the account. It makes no order, so nothing is charged. `docker/tests/test_first_request.py` runs it against a stand-in for the application; with the real model it is the maintainer's to run, right after a start. `make down` comes first, since `make up` leaves a model service that runs as it is, with what it has read already; it removes the accounts:

```sh
make down && make up && python3 experiments/model/first_request.py
```

**Five fresh starts on a Linux laptop.** Stop the CI runners and whatever else keeps the CPU busy. From the top of a checkout of the commit to measure, build and start once and stop again, so that no build or download is in the times:

```sh
git rev-parse HEAD
sudo make up && sudo make down
```

Then paste this into bash. Each round starts new containers, so the model service has read no prompt before the warm-up:

```sh
for start in 1 2 3 4 5; do
  echo "== start $start"
  time sudo make up
  python3 experiments/model/first_request.py
  echo "status $?"
  sudo docker logs eoa-app-local-web-1 2>&1 | grep 'warm-up'
  sudo docker logs eoa-app-local-llm-1 2>&1 | grep -E 'print_timing|cancel'
  vmstat 10 3
  sudo make down
done
```

`sudo` is needed where Docker is asked, so for `make up`, `make down` and `docker logs`, and not at all for a user who may use Docker without it: use it for all of them or for none, since the password's file belongs to whoever made the start. `first_request.py` speaks HTTP to `http://127.0.0.1:8000` alone and `vmstat` reads the CPU's load, so neither needs it.

**Reading it.** Paste the whole output on the pull request.

- `real` is the time of the start, and the line `warm-up <outcome> seconds=<time>` the part the warm-up took. `done` is the good outcome. `model_timeout` says that 150 s were not enough, and `model_error` that the model service answered with an error or broke the connection off; the application starts all the same.
- The script's status is 0 when both orders were read rightly, 1 when one was refused or misread, which its line says, and 2 when the application did not answer, or answered in a form that is not its own.
- In the log of the model service, the `prompt eval time` lines give the tokens the model read for each request: the whole prompt for the warm-up, and few for the two orders after it when the shared part of the prompt was reused. The second order is a different one to show that.
- `vmstat` prints the load without a request: `id` is the idle share of the CPU. Its first line is the average since the machine started, so read the other two.

**The café on a laptop**, on 2026-12-29 at `686a93f` on a ThinkPad X270 (i5-6300U, x86_64, 7.6 GB of memory for Docker, the laptop that is called the i5-6300U below): one start, whose six services were healthy after 83.6 s, with the weights in the build cache. The first order took 8.3 s and the second 16.4 s, both read correctly ([#242](https://github.com/ntsrigaud/exactly-once-agents/issues/242#issuecomment-8176113882)).

**Two slow answers on the same laptop**, on 2026-12-31 with v0.4.0 (#22), typed on the page and not sent by the script; how long the application had been running was not recorded. Both orders were read correctly, and each answer took about two and a half minutes: the page's clock showed 2 min 30 s for the first, and the second ended after 2 min 18 s, not measured more exactly. The limit of 180 s was not reached. A CI job for x86_64 was running at that time on one of the maintainer's laptops, and which one was not checked, so the cause is not known.

**The shop of version 0.3.0 on a laptop**, on 2026-12-28 at `44287e6` on the i5-6300U: three runs of the script in one start of the application, which took 100.7 s with the images' layers in the build cache. All six orders were read correctly, each within the bound of 180 s.

| Run | First order | Second order |
|---|---|---|
| 1, right after the start | 94.5 s | 73.4 s |
| 2 | 81.3 s | 45.0 s |
| 3, with `vmstat` beside it | 25.2 s | 8.4 s |

The shared part of the prompt was reused, and the time of run 1 went into writing the answers, at 0.33 and 0.62 tokens per second. In run 3 memory was not the cause; during its slow order 7 to 9 tasks wanted the 4 hardware threads, and during the quick one 4. Likely, not proven: the model service uses all 4 threads, so another busy program slows its answers far more than its own share. Which program it was is not known, and runs 1 and 2 were not measured this way.

**The two results that follow are of the version before the shop**, whose prompt was another one and whose script sent two payment requests.

**Five starts**, on 2026-12-27 at `a02c5df` on the i5-6300U: both requests were read correctly in five starts out of five. The first took 9.1, 9.2, 11.6, 39.4 and 116.6 s. The table is in ADR 0012, Section 11.

**A cold start from a hard disk**, the same day at `68f8fa6` on the i7-7500U, with the file cache dropped just before and both builds from their cache: `make up` took 209 s as a whole. The model was loaded in 51.4 s, the warm-up took 26.9 s, and the two requests took 9.4 s and 7.0 s, both read correctly on the first try. This start did not need the longer limits of #190: no start has yet taken longer than the old ones and succeeded.

### Checking the Shop by Hand

The README's walk (Start the Application, steps 4 to 6) makes one order without a failure and then the four orders of this check. The check alone is these four orders on one new account, with the shop in one tab and the Operations page in another. Order the same product each time, so that two orders can be compared: **Again**, beside an order under **Orders**, puts it into the basket once more.

| Order | The fix | The failure | The shop says | The step that shows why, on the Operations page |
|---|---|---|---|---|
| 1 | Fix off | The agent crashes just after the payment | You paid twice | "The card was charged again for the same order." |
| 2 | Fix on | The agent crashes just after the payment | Paid | "The agent found the result of the payment in its own record and did not pay again." |
| 3 | Fix off | The payment's reply is lost | You paid twice | "The card was charged again for the same order." |
| 4 | Fix on | The payment's reply is lost | Paid | "The agent asked the payment service, found the earlier payment and did not pay again." |

Then look at these:

- **The statement in the shop** marks the second charge of orders 1 and 3 as "charged again for the same order".
- **The counts on the Operations page** say 4 orders and 6 charges.
- **The comparison** of orders 1 and 2 has its first difference at step 5, and that of orders 3 and 4 at step 4.
- **The time that names an order** is the same on both pages.
- **After an order with a failure**, the choice is back on No failure, and the fix stays as it was.
- **Delete my account** works from about a minute after the last payment.

**The README's walk, followed on 2026-12-30.** The maintainer went through all of steps 4 to 6 of pull request #291, with the application at `f022c2a`, on the MacBook Air (arm64) with the real model. The barista understood both texts, and the four orders of the mug had 2, 1, 2 and 1 charges. Not all of it was done by hand: a script filled in the form for the account, chose the settings on the Operations page and placed the two orders with the lost reply. The rest was done by hand, with the mouse. On the same machine and commit, `make it` ended with 316 passed and 3 skipped in 571.79 s.

### Where the Application Has Run

The runs of the whole application that the README rests on; none is in CI. Both laptops have 2 cores with 4 threads and run Ubuntu 26.04.1. The records of the runs, the times and the sizes are in the comments of #190, #242 and #245 and of the pull requests #195, #196, #197, #199, #225, #234, #235 and #259, and in the text of the pull requests #283 and #291. Those of the package that was handed in are in the text of #22 and of the pull request that closes it.

**The café** has taken payments on the Mac, with both failures, and on the X270 with the crash:

| Machine | Commit | What happened |
|---|---|---|
| Mac, arm64, Docker Desktop | `87480d4` | The barista was measured again, the third round (Measuring the Barista, above) |
| Mac, arm64, Docker Desktop | `c7040c2` | The barista was measured (Measuring the Barista, above) |
| Mac, arm64, Docker Desktop | `6bd2c96` | With both images built, `make up` had the web service healthy after 45.9 s |
| Mac, arm64, Docker Desktop | `6bd2c96` | The recorded run: a wish that was understood, then 2, 1, 2 and 1 charges |
| Mac, arm64, Docker Desktop | `336578a` | The new page with the real model, by hand on 2026-12-30: the four orders of the check above gave 2, 1, 2 and 1 charges |
| Mac, arm64, Docker Desktop | `f022c2a` | The README's steps 4 to 6 of pull request #291 on the new page, on 2026-12-30, partly with a script (Checking the Shop by Hand, above): both texts were understood, and the four orders of the mug gave 2, 1, 2 and 1 charges |
| Mac, arm64, Docker Desktop | `6bd2c96` | The steps 4 to 6 that the README had then, on the page before the new one, on 2026-12-29: nothing differed from the text. The three typed texts were read right, the wish in about 3.6 s. 3 orders and 4 charges: the orders cost $60.50, and $72.50 was charged. The two orders with the crash took 1.9 s (fix off) and 3.5 s (fix on) |
| ThinkPad X270 (i5-6300U), x86_64, 7.6 GB for Docker | `686a93f` | The application started in 83.6 s, and two orders of two were read correctly (The First Request After a Start, above). No payment was made in that start |
| ThinkPad X270 (i5-6300U), x86_64 | `ac98dc9` | The package that was handed in, v0.4.0 without image files, on 2026-12-31. The maintainer started it there and reported that it passed. It was then used in Chrome on the MacBook, through an SSH tunnel; the page's scripts and its style sheet had the SHA-256 of those of v0.4.0. The same order of $64.50, 3 Orchard Medium Roast and 1 Comet Travel Mug, was typed to the barista and paid twice, each time with the crash just after the payment. Fix off, at 23:17 Taipei time: "You paid twice", $129.00. Fix on, at 23:21: "Paid", charged once, $64.50. The Operations page said the same: 2 orders and 3 charges, $193.50 paid for $129.00. Each payment ended about 4 to 5 s after **Pay**, and the browser's console showed no error. Both orders were read correctly, in about two and a half minutes each (The First Request After a Start, above) |
| Mac, arm64, Docker Desktop | `ac98dc9` | The same package, v0.4.0, on 2026-12-31, started with `make up EOA_GIT_SHA=$(cat COMMIT)`. Four orders were paid in Chrome. The crash, on an order of $64.50: $129.00 with the fix off, $64.50 with it on. The lost reply, on an order of $3.50: $7.00 with the fix off, $3.50 with it on |

**Two of the experiment's commands from that package.** On 2027-01-01 the maintainer ran `sh scripts/reproduce.sh load` and then `demo` on the ThinkPad X270, in the folder unpacked from the archive (#23). The package has no image files, so `load` pulled `ghcr.io/ntsrigaud/eoa-app@sha256:1e80c8c39a6c76ff41637d8556d12a205ac900eb06941b5221009b9df597e70b`, and ended with `load: eoa-app:ac98dc91a406 is here`. `demo` started the stack's five containers, which Docker showed healthy after 27.4 to 33.8 s, and made its two runs. Without the fix there were two charges, both without a key, and one email; with it one charge and one email, each with a key. Its last line was `demo: as expected: 2 charges without the fix, 1 with it`. The whole time of either command was not measured, and the files of the runs are not in the repository.

**Not tested with the package that was handed in**: a lost reply on x86_64; a machine with a fresh Docker Engine and a new user; the experiment's commands `check`, `smoke` and `verify`; any of its commands without the network; and, as far as is known, `sh scripts/reproduce.sh app` on a real machine. Of the start on the X270 it was not recorded which command was used, how long it took, and whether the images and the model were there from before.

**The shop of version 0.3.0** has taken payments on the Mac only. On x86_64 it has started and its model has read orders:

| Machine | Commit | What happened |
|---|---|---|
| Mac, arm64, Docker Desktop | `fb560e1` | A typed order was read in 4.4 s. Three payments took 1.8, 2.5 and 2.4 s: one without a failure, one with the crash and the fix off, charged twice, and one with the crash and the fix on, charged once |
| Mac, arm64, Docker Desktop | `f863fa8` | The four orders of the check above: 2, 1, 2 and 1 charges. The orders cost $77.00, and $130.00 was charged |
| Mac, arm64, Docker Desktop | `44287e6` | The recorded run of that version, which the café's has replaced: 2, 1, 2 and 1 charges |
| Mac, arm64, Docker Desktop | `0e35727` | The commands of #246: with both images built, `make up` had the six services healthy after 42.4 s. A second `make up` without a change took 3.2 s, and after `make restart` the web service was healthy in 12.1 s ([#259](https://github.com/ntsrigaud/exactly-once-agents/pull/259#issuecomment-8177868251)) |
| Mac, arm64, Docker Desktop | `44287e6` | The README's steps 4 to 6 of that version, as written: 3 orders and 4 charges. The orders cost $65.00, and $77.00 was charged. The typed order was read in 4.4 s, and the two payments with the crash took 1.8 s (fix off) and 1.7 s (fix on) |
| i5-6300U, x86_64, 7.1 GiB | `44287e6` | The application started, and six orders of six were read correctly, in 8.4 to 94.5 s (The First Request After a Start, above). No payment was made there |

**The version before the shop**, in which a user typed one payment:

| Machine | Commit | What happened |
|---|---|---|
| Mac, arm64, Docker Desktop | `10111e1` | The recorded run of that version, which the shop's has replaced: two charges with the fix off, one with it on |
| i5-6300U, x86_64, 7.1 GiB | `5669c1c` | The first request after the start timed out at 60 s, the limit then. Sent again, it was read correctly and charged once. The crash demonstration charged as expected. In an earlier start, with CI jobs seen running, 6 tries of 6 timed out |
| i7-7500U, x86_64, 7.2 GiB, a hard disk | `5669c1c` | The first request timed out at 60 s. Sent again, it was read correctly and charged once. The crash demonstration charged as expected |
| i5-6300U | `a02c5df` | Five starts, 44 to 57 s each with the images built; the first request was read correctly on the first try in all five, in 9.1 to 116.6 s |
| i7-7500U | `a02c5df` | The start failed: the disk was busy, and the model was loaded only after 258 s. The limits are longer since |
| i7-7500U | `68f8fa6` | A start of 209 s with the file cache dropped; the first request was read correctly in 9.4 s |
| i5-6300U | `71e766b` | The first request was read correctly in 15.2 s |
| i7-7500U | `5eab2da` | The walk through the README, on a laptop busy with CI jobs: a first start of 65 min 42 s (below), then three requests of three timed out at 180 s. With the CI runners paused, the next three were read in 57.7, 6.0 and 6.2 s, and the crash demonstration charged as expected |

- **The download of the weights** took 518 s on the Mac (`34425c9`) and 1877 s on the i5-6300U (`71e766b`).
- **The images** take 1.01 GB (`eoa-app`) and 5.41 GB (`eoa-llm`): the disk usage that `docker image ls` gives on the i5-6300U at `71e766b`, recorded in a comment on #197.
- **The time of a first start** was 65 min 42 s on the i7-7500U at `5eab2da`, with the project's images, their base images and the whole build cache removed before. The build of `eoa-app` took 7 min 0 s of it, that of `eoa-llm`, mostly the download of the weights, 42 min 15 s, and the rest, about 16 min, was the pull of the model server's base image, the start and the warm-up. The laptop ran CI jobs meanwhile, so this is no idle machine's time. A start the same morning at `5669c1c` took 34 min 49 s, but not from an empty build cache. No first start on an idle machine was timed.
- **The disk space of a first start** was 11.03 GB, by the used space of the file system before and after the 65 min start, with what the CI jobs wrote in it. Docker's own figure for its images grew by 11.32 GB. The 15 GB of the README add a margin.
- **The three timeouts** at `5eab2da` very likely came from the disk: after the third, a CI job was reading 291 MB in 10 s from it, against 11 MB for the model's server. For the first two this is inferred. The second request never started: the model service was still busy with the first, which it released 4 and a half minutes after its cancel. So a request sent again at once can time out too (#201).

### What only a real start shows

The maintainer makes these checks on a machine with Docker, from the top of a checkout, once `make up` has ended: that the services become healthy on the real images, that the health checks slow down once the services are healthy, that the real model reads a request, that a port is published through `edge`, that Compose refuses an empty password, and that a container's tmpfs ends with its stop. The third block must end with an error that names `EOA_PG_PASSWORD`, and the last command of the fourth with "No such file or directory". The fourth stops the agent host, so make it last, before `make down`.

```sh
curl -fsS http://127.0.0.1:8000/health
```

```sh
docker ps --filter label=com.docker.compose.project=eoa-app-local --format '{{.Names}} {{.Status}} {{.Ports}}'
```

```sh
EOA_TAG=none EOA_PG_PASSWORD= docker compose -f deploy/compose.app.yaml config --quiet
```

```sh
docker exec eoa-app-local-agent-host-1 touch /tmp/marker
docker restart eoa-app-local-agent-host-1
docker exec eoa-app-local-agent-host-1 ls /tmp/marker
```
