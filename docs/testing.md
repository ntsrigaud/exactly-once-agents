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

The configured gates, `make lint` and `make test` (`lint_command` and `test_command` in `.agents/config.json`), still check the agent configuration and policy only; ADR 0010 (ticket 2b.1, #77) will set the configured gate commands for the project's own code.

## Native Tests Run Without libpq

The native tier installs the locked dependencies on the runner, and no runner has libpq. `psycopg` is installed without its binary extra (ADR 0009) and loads the image's `libpq5`, so on a native runner `import psycopg` fails with `ImportError: no pq wrapper available`. PR #59 failed CI in Sprint 2 on exactly that, when a unit test imported it.

The rules that follow:

- Unit and property tests (`tests/unit`, `tests/property`) run natively, without libpq: they never import `psycopg`, `langgraph.checkpoint.postgres`, or a module that imports either when it loads.
- In the package `src/eoa`, only two modules import `psycopg` at load time: `src/eoa/services/postgres.py` (the services' ledger) and `src/eoa/runtime/postgres.py` (the runtime's checkpointer, which also imports `langgraph.checkpoint.postgres`). Every other module of `src/eoa` imports them inside the function that needs Postgres, as `eoa.services.server`, `eoa.runtime.worker` and `eoa.runtime.agent_host` do. Code that runs only in the image is outside this rule: `docker/hello.py` imports `psycopg` at load time.
- Two unit tests guard this for `src/eoa/services` and `src/eoa/runtime` only, each by an import scan and by loading the modules of its `MODULES` list with `psycopg` made to fail: `tests/unit/services/test_no_libpq.py` for `eoa.services` and `tests/unit/runtime/test_runtime_no_libpq.py` for `eoa.runtime`. A new module of either package goes into its test's `MODULES` list. No test guards `src/eoa/model` or `src/eoa/workloads`, which import neither today: a module there that needs Postgres needs a guard test of its own.
- A test that needs Postgres, `psycopg` or the Postgres checkpointer belongs in `tests/integration`, which runs only in the image, under either launcher. The modules there that use `psycopg` or `langgraph.checkpoint.postgres` import them at load time, but only under `if HAVE_DEPS:` (`if HAVE_LANGGRAPH:` in `test_langgraph_facts.py` and `test_duplicate_repro.py`), a flag set from `importlib.util.find_spec`, so each module still loads on a host without them. Their tests skip when those dependencies are missing or `EOA_PG_DSN` is unset, and the entrypoint's `it` role refuses to run without `EOA_PG_DSN`, so the tier never passes by skipping everything. Both launchers export `EOA_PG_DSN`.

## Results Come From the Image

Every result comes from the built image: the native tier proves the code without containers, and the integration tier runs only in `eoa-app`. There is no developer override with a source mount: `deploy/compose.dev.yaml` is dropped (ADR 0009, amended by ticket 2b.4, #80). It would bind-mount the source, and ADR 0003 denies agents every bind mount on the command line (`docker-mount-source`), while a bind mount written in `deploy/compose*.yaml` is one the policy does not read (ADR 0003, Known limits); a run from the mounted tree would also test other bits than the image. After a change, rebuild the image (`make it`, `make check` and `make unit` do it) instead of mounting the tree.
