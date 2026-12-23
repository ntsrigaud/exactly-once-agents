# Testing Guide

Where each test goes, the command that runs it, and the rules each tier sets. The decisions behind it are ADR 0009 (one image, two launchers) and ADR 0004 (the runner classes); the plan's Section 5.5 is the source of the tiers.

## The Tiers

| Tier | What runs | Local command | CI (`.github/workflows/eoa-ci.yml`) |
|---|---|---|---|
| Native | `make docker-test`, then ruff and mypy (the entrypoint's `check` role), then pytest on `tests/unit` and `tests/property` (its `unit` role) | `make docker-test`, `make check`, `make unit` | job `native` on `CI_RUNS_ON` (GB10), `AMD64_RUNS_ON` (x86_64 pair) and `MACOS_RUNS_ON` (MacBook), with no container: `make docker-test`, `bash docker/entrypoint.sh check`, `bash docker/entrypoint.sh unit` |
| Image | `eoa-app` builds from `uv.lock` and records `versions.json` | `make image`, `make image-check` | job `image` on `BUILD_RUNS_ON` (arm64) and `AMD64_RUNS_ON` (amd64), with `sudo buildah build --isolation chroot --storage-driver vfs` |
| Integration, Compose launcher | hello, then `pytest tests/integration` in the stack's runner service, against the stack's Postgres, services and agent host | `make it` (it-up, the run, then it-down whatever the outcome) | none: a Paddock job cannot run Compose (ADR 0009); run on the MacBook before a PR that touches `docker/`, `deploy/` or `harness/` |
| Integration, all-in-one launcher | `entrypoint.sh allinone it`: Postgres as a process of the container, then hello and `pytest tests/integration` | `make image-check` prints the image's `versions.json` (the `versions` role), then runs the all-in-one hello only | job `image arm64` (GB10), step "Integration tier in the all-in-one launcher with buildah run": `sudo buildah run --isolation chroot --user 10001:10001 ... allinone it` |

`make check` and `make unit` build the image from the working tree and run the same `check` and `unit` roles inside `eoa-app` (`docker run --rm --read-only --network none`), so no host needs uv, ruff, mypy or pytest. The native CI jobs run those roles on the runner instead, in the environment `uv sync --frozen` builds from `uv.lock`.

The host gates need BuildKit with the buildx plugin: `make gate-check` and `make gate-unit` (and so `make gate-lint`, `make gate-test` and `make coverage`) build a stage of `docker/Dockerfile` with `docker buildx build --output type=cacheonly --no-cache-filter`, and the stage runs its role with `RUN --network=none`, none of which the legacy builder knows. Each gate first runs `docker buildx version` and, when that fails, stops before any build with a message that names BuildKit and this guide. The gates are checked on the GB10 with Docker 29.2.1, buildx v0.31.1 and BuildKit v0.27.1 (`docker buildx inspect`), the lowest versions they were run with: nothing older was tried, and the Makefile checks that buildx is there, not its version. The targets that build `eoa-app:<commit>` use `docker build` and are outside this check, as are the CI jobs, which build with buildah.

The configured gates, `make lint` and `make test` (`lint_command` and `test_command` in `.agents/config.json`), still check the agent configuration and policy only; ADR 0010 (ticket 2b.1, #77) will set the configured gate commands for the project's own code.

## The Gates a Reviewer Runs

A Reviewer is a read-only agent: the command policy runs for it a configured gate only as its whole line, and an entry of `review_commands` in `.agents/config.json` only as the entry's words exactly (template ADR 0016; no entry here ends with `*`, so none takes an argument). On a PR where CI cannot be cited (one that changes `.github/` or a gate command), it runs the three configured gates with the lines below, each alone and in the foreground, and each stage once.

| Line | Allowed as | What it runs | Wall time on the GB10 |
|---|---|---|---|
| `make gate-lint` | `lint_command`, whole | `lint`, then ruff and mypy in the `gate-check` stage | 4 s |
| `python3 -m unittest discover -s .agents/policy/tests -p '<pattern>'`, once per pattern of `agent-delivery` Section 7 (Local gates in parts) | the allowlist's own `python3 -m unittest` | the `test` half of `make gate-test`: the policy suite | each part under 150 s by that section; not timed for this table |
| `make gate-unit` | `review_commands` | the other half of `make gate-test`, and the second stage of `make coverage`: pytest on `tests/unit` and `tests/property` with coverage, which fails below `fail_under` | 29 s |
| `make coverage-threshold` | `review_commands` | the first stage of `make coverage`: `fail_under` of `pyproject.toml` equals `coverage_threshold` | under 1 s |
| `make docker-test` | `review_commands` | the static checks of the native tier (no configured gate runs them) | 13 s |

The rules that follow:

- `make gate-test` is `test` then `gate-unit`, and `test` alone runs for minutes: a Reviewer never runs `make gate-test` whole, though the policy would allow the line. Its parts are the policy suite's patterns and `make gate-unit`.
- `make coverage` is `coverage-threshold` then `gate-unit`, and takes 30 s. After `make gate-unit` ran for the test gate, `make coverage-threshold` completes the coverage gate, and `make coverage` would run the unit stage a second time. `make coverage` whole is the line to run when the test gate is not run.
- A line is run as it is written. The policy denies a listed line with anything added: an argument (`make gate-unit EOA_TAG=mine`), a pipe (`make gate-unit | tail -n 5`), a redirection, or a second target. Two forms are allowed: the bare `time` keyword before any of these lines, and one `| tail -n N` or `| head -n N` after a configured gate (`make gate-lint`, `make coverage`), never after a `review_commands` entry.
- None of these lines leaves an image, a container or a stack. `gate-check` and `gate-unit` are stages of `docker/Dockerfile` built with `--output type=cacheonly` (ADR 0010): the run adds build cache and nothing else, which `docker system df` showed before and after the runs timed here (1658 images and 14 containers both times). The targets that build `eoa-app:<commit>` (`make image`, `make image-check`, `make check`, `make unit`, `make it-up`, `make it`, `make matrix`, `make cell`) and `make lock` are not a Reviewer's: no entry lists them. `make it` is `integration_test_command`, so the policy would run that one line; a Reviewer still does not run it, since it builds the image, and it stays the maintainer's step on the MacBook.
- The times were taken on 2026-12-23, each line run once and alone, with the image's base and dependency layers already in the build cache. After a change to `docker/Dockerfile`, `pyproject.toml` or `uv.lock`, the first gate stage rebuilds those layers and takes longer; that case was not timed. A line that would pass the foreground limit is reported as a gate not run, never moved to the background (`agent-delivery` Section 7).
- The policy hook reads `review_commands` from the main checkout, not from the PR's head: a PR that changes the list does not change what its own Reviewer may run. `.agents/policy/tests/test_project_review_commands.py` pins the list, that the policy allows each line, and that the lines cover `make gate-test` and `make coverage`.

## Native Tests Run Without libpq

The native tier installs the locked dependencies on the runner, and no runner has libpq. `psycopg` is installed without its binary extra (ADR 0009) and loads the image's `libpq5`, so on a native runner `import psycopg` fails with `ImportError: no pq wrapper available`. PR #59 failed CI in Sprint 2 on exactly that, when a unit test imported it.

The rules that follow:

- Unit and property tests (`tests/unit`, `tests/property`) run natively, without libpq: they never import `psycopg`, `langgraph.checkpoint.postgres`, or a module that imports either when it loads.
- In the package `src/eoa`, only two modules import `psycopg` at load time: `src/eoa/services/postgres.py` (the services' ledger) and `src/eoa/runtime/postgres.py` (the runtime's checkpointer, which also imports `langgraph.checkpoint.postgres`). Every other module of `src/eoa` imports them inside the function that needs Postgres, as `eoa.services.server`, `eoa.runtime.worker` and `eoa.runtime.agent_host` do. Code that runs only in the image is outside this rule: `docker/hello.py` imports `psycopg` at load time.
- Two unit tests guard this for `src/eoa/services` and `src/eoa/runtime` only, each by an import scan and by loading the modules of its `MODULES` list with `psycopg` made to fail: `tests/unit/services/test_no_libpq.py` for `eoa.services` and `tests/unit/runtime/test_runtime_no_libpq.py` for `eoa.runtime`. A new module of either package goes into its test's `MODULES` list. No test guards `src/eoa/model` or `src/eoa/workloads`, which import neither today: a module there that needs Postgres needs a guard test of its own.
- A test that needs Postgres, `psycopg` or the Postgres checkpointer belongs in `tests/integration`, which runs only in the image, under either launcher. The modules there that use `psycopg` or `langgraph.checkpoint.postgres` import them at load time, but only under `if HAVE_DEPS:` (`if HAVE_LANGGRAPH:` in `test_langgraph_facts.py` and `test_duplicate_repro.py`), a flag set from `importlib.util.find_spec`, so each module still loads on a host without them. Their tests skip when those dependencies are missing or `EOA_PG_DSN` is unset, and the entrypoint's `it` role refuses to run without `EOA_PG_DSN`, so the tier never passes by skipping everything. Both launchers export `EOA_PG_DSN`.

## Results Come From the Image

Every result comes from the built image: the native tier proves the code without containers, and the integration tier runs only in `eoa-app`. There is no developer override with a source mount: `deploy/compose.dev.yaml` is dropped (ADR 0009, amended by ticket 2b.4, #80). It would bind-mount the source, and ADR 0003 denies agents every bind mount on the command line (`docker-mount-source`), while a bind mount written in `deploy/compose*.yaml` is one the policy does not read (ADR 0003, Known limits); a run from the mounted tree would also test other bits than the image. After a change, rebuild the image (`make it`, `make check` and `make unit` do it) instead of mounting the tree.
