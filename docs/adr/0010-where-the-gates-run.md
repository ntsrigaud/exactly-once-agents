# 0010: Where the Gates Run: the Host Through eoa-app, CI Through uv, Never a Silent Skip

**Date**: 2026-12-22
**Status**: Accepted
**Amended**: 2026-12-23 (ticket 4a.4, #87): the `check` role also covers the Python under `docker/`, and mypy leaves the tests out for a measured reason (Decision)

## Context

Plan Sections 6.3 and 6.4 set the gates of every ticket: `ruff check`, `ruff format --check` and mypy as the lint gate, pytest on the unit and property tests as the test gate, and the coverage of `eoa` failing under 85% (`coverage_threshold` in `.agents/config.json`). Setup (ticket 0.2) deferred them until `pyproject.toml` existed, and they were never switched: `make lint` and `make test`, the configured `lint_command` and `test_command`, checked only the template's agent configuration and policy, `coverage_command` was empty, no coverage tool was locked, and `ruff format --check` ran nowhere. Only eoa CI's `native` job checked the project's code (ticket 2.4).

Three places run the gates, and each can run something different:

- **The GB10 host**, where the agents and the stop gate run `lint_command` and `test_command`. It has Docker but no `uv`, and agents install no host tool, so the locked environment exists there only inside the `eoa-app` image (ADR 0009), which `make check` and `make unit` already used.
- **The `native` job of `.github/workflows/eoa-ci.yml`**, on the three runner classes (`CI_RUNS_ON`, `AMD64_RUNS_ON`, `MACOS_RUNS_ON`; ADR 0004). It installs a pinned `uv`, Python 3.12 and `uv.lock` with `uv sync --frozen`, then runs `make docker-test`, `bash docker/entrypoint.sh check` and `bash docker/entrypoint.sh unit` with no container.
- **The template's Quality Gate** (`.github/workflows/ci.yml`, job `quality-gate`), which runs `lint_command`, `test_command` and `coverage_command` on a Paddock runner with Python 3.11 or later, `make` and `git`, but with no Docker and none of the locked dependencies. It warns when a `make` coverage command's Makefile never names `coverage_threshold`.

Unit tests run natively without libpq: only `src/eoa/services/postgres.py` and `src/eoa/runtime/postgres.py` import psycopg, and `tests/unit/services/test_no_libpq.py` and `tests/unit/runtime/test_runtime_no_libpq.py` require that no other module does, so the unit tests never import those two.

## Decision

We will keep one definition of each project check, the roles of `docker/entrypoint.sh`, run it inside `eoa-app` on a host and through `uv` in eoa CI, and have the configured commands name the eoa CI job that runs a check wherever they cannot run it, never pass it in silence.

- **The roles are the checks.** `check` runs `ruff check`, `ruff format --check` and mypy (strict, on `src/eoa`) over `src` and `tests` (amended 2026-12-23, below), each run whatever the others return, so a file `ruff check` accepts but ruff would reformat fails the role; the files of `src` and `tests` were formatted with the locked ruff (0.17.8) in the same change, so the format check passes on the tree it starts on. `unit` runs pytest once per expected suite (`tests/unit`, `tests/property`), then the coverage report. Both read their configuration from `pyproject.toml`, so the image and the native job run the same checks with the same settings.
- **Coverage is part of `unit`.** pytest-cov (a dev dependency, locked in `uv.lock`) measures the lines and branches of `eoa` (`[tool.coverage.run] source = ["eoa"]`, `branch = true`) over every suite the role runs, into one data file under `TMPDIR` that the role removes at exit (`/app` is read-only in the image). `coverage report` then fails when the total is under `fail_under = 85`, compared at two decimals (`precision = 2`), so 84.6% fails instead of rounding to 85. Because the `unit` role enforces it, the native job enforces the threshold with no workflow change.
- **85% is the threshold, and `coverage_threshold` stays its one home.** `pyproject.toml`'s `fail_under` must equal it: `docker/tests/test_entrypoint.py` checks it in `make docker-test`, and `make coverage` checks it first wherever it runs. Changing the threshold is the maintainer's decision.
- **Two files are left out of the measurement**, each with its reason in `pyproject.toml`: `src/eoa/services/postgres.py` and `src/eoa/runtime/postgres.py`, the only modules that import psycopg, which the native unit tests must not import; `tests/integration` exercises both against Postgres in `make it` and the GB10 all-in-one job. No other file is omitted. At this decision, `dev` (f3da046) measures 85.09% with these two omitted, and 81.26% with nothing omitted.
- **A missing suite fails.** `unit` fails, naming the suite, when `tests/unit` or `tests/property` is missing, unless the suite is listed in `not_yet_present`, one line of the role. `tests/property` is listed until a ticket adds it; the role fails while a listed suite exists, so the ticket that adds it removes the line (#68).
- **The configured commands** are three `make` targets, which ticket 2b.2 sets in `.agents/config.json` (table below). The template's checks (`make lint`, `make test`) run everywhere, unchanged; only the project's part switches on `GITHUB_ACTIONS`, the variable GitHub sets in every job. On a host the image's environment is built from the checkout first, so the result is the tree's, and a host without Docker fails the gate rather than skipping it.
- **The host gates leave no image.** On a host the project's part runs each role as a RUN step of its own stage of `docker/Dockerfile`, `gate-check` or `gate-unit`, built on `project`, the stage the image itself is built on, so the role runs in the same locked environment, as UID 10001 and without network (`RUN --network=none`). `make gate-check` and `make gate-unit` build that stage with `docker buildx build --output type=cacheonly`, which creates no image, tagged or untagged; `--no-cache-filter` reruns the stage every time, so the build log (`--progress=plain`) shows the role's results, and a failing role fails the build and so the gate. Building `eoa-app:<commit>` instead left one image per gated commit, and a rerun on a dirty tree left the previous one untagged: agents may be denied `docker image rm`, and destructive image commands are the maintainer's (ADR 0003), so nothing would remove them. The gate stages come before `app`, which stays the last stage and so the default target: `make image` and the buildah job of eoa CI never run them. Only the layer cache grows, which the Docker daemon's own cache limits govern. `make check` and `make unit` still build `eoa-app:<commit>` and run the role in it, for a human who wants the image.

| Key | Command | On a host (no `GITHUB_ACTIONS`) | In GitHub Actions (`GITHUB_ACTIONS=true`) |
|---|---|---|---|
| `lint_command` | `make gate-lint` | `make lint`, then `make gate-check` (the `check` role in the `gate-check` stage, built from the tree, no image) | `make lint`, then a `::notice::` that names eoa CI job `native` and `bash docker/entrypoint.sh check` |
| `test_command` | `make gate-test` | `make test` (the policy tests), then `make gate-unit` (the `unit` role, coverage included, in the `gate-unit` stage, no image) | `make test`, then a notice that names job `native` and `bash docker/entrypoint.sh unit` |
| `coverage_command` | `make coverage` | `coverage-threshold` (`fail_under` equals `coverage_threshold`), then `make gate-unit` | `coverage-threshold`, then the notice of `gate-test` |

- **A gate that cannot run in one place is enforced in another, and says so.** In the Quality Gate, the project's lint, tests and coverage are not run (no Docker, no locked environment); each configured command prints a notice naming the job that runs them, and only that part exits 0. The `native` job runs the same roles on all three runner classes for every pull request and for every push to `dev` and `main`; its result is a check of the pull request beside the Quality Gate's. eoa CI on sprint-branch pushes is ticket 2b.3's (#79).
- **Smaller follow-ups of the same targets.** `make image-check` builds the image it checks (#70), and `make it PYTEST_ARGS="<args>"` passes the arguments to pytest in the runner, while `make it` alone runs as before (#52). `langchain-core`, which the code imports, is declared at the version `uv.lock` already resolved, 1.9.6 (#69).

**What the `check` role covers** (amended 2026-12-23, ticket 4a.4, #87). The decision above ran ruff over `src` and `tests` and mypy on `src/eoa`, so the Python under `docker/` passed every gate unchecked: the launcher helpers `docker/hello.py` and `docker/versions.py`, and the suites of `docker/tests/`. `ruff check` and `ruff format --check` now run over `src`, `tests` and `docker`; the files of `docker/tests/` were formatted with the locked ruff (0.17.8) and the nine findings of `ruff check` fixed in the same change, with no per-file ignore, so both pass on the tree they start on. mypy, still strict, now checks `src/eoa`, `docker/hello.py` and `docker/versions.py`, the `files` of `pyproject.toml`, and `docker/tests/test_entrypoint.py` fails when a Python file directly under `docker/` is missing from that list. The tests stay outside mypy, both `tests/` and `docker/tests/`, for what the locked mypy (2.5.0) measured on this change's tree. On `docker/tests/` it reports 1223 errors in 9 files: these unittest suites carry no annotations (531 `no-untyped-call`, 395 `no-untyped-def`, and 278 `attr-defined` on attributes that `setUp` and `setUpClass` set), so passing means annotating every test and helper of the nine files. On `tests/` it stops at its first error, `Duplicate module named "conftest"`, since three directories without an `__init__.py` each hold a `conftest.py`; with `--explicit-package-bases` it gets through and reports 51 errors in 16 of 39 files, among them 20 `arg-type` and 6 `dict-item`, in files this ticket does not own. Type-checking `tests/` therefore needs that option and those 51 fixes, a ticket of its own; `docker/tests/` stays untyped until its annotations are judged worth their cost. ruff checks both trees meanwhile.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Plan Section 6.3's `uv run ruff ...` and `uv run pytest ...` as the configured commands | The GB10 host has no `uv`, agents install no host tool, and the Quality Gate runner has no locked environment: the commands would fail on both. |
| Install `uv` and `uv.lock` in the Quality Gate | The workflow is template-owned (`.github/` is protected and refreshed by updates); the `native` job already does exactly this on all three classes, so a second install would duplicate it on one class. |
| Run the project's checks in the image in the Quality Gate | The Quality Gate's Paddock container has no Docker socket (ADR 0004; images build there only with `sudo buildah`), and building the image is the `image` job's role. |
| Run the host gates in `eoa-app:<commit>` (`make check`, `make unit`) | Each gated commit left an image, and each dirty-tree rerun an untagged one; agents may be denied `docker image rm` and may not prune (ADR 0003), so they would pile up until the maintainer removed them. A cache-only build of a gate stage runs the same roles in the same environment and leaves no image. |
| Remove the image at the end of each gate run | The removal is the very command agents may be denied, and a gate that fails or is stopped midway would still leave the image. |
| Switch on `docker info` rather than `GITHUB_ACTIONS` | A host whose Docker daemon is down would then skip the checks without failing. The variable says where the command runs, and a host without Docker should fail. |
| Make `make lint` and `make test` the project gates | They are the template's starter targets, which the template's updates and its Quality Gate (`AGENT_POLICY_TESTS_RAN`, `AGENT_POLICY_TESTS_SKIPPED`) know; separate targets keep them intact and quick, and make the project's part visible. |
| Let pytest-cov enforce `--cov-fail-under` in each run | Each suite would have to reach 85% alone; the total over both suites is what the plan measures. |

## Consequences

**Positive:**
- "The gates pass" on the GB10 now means the code under review was linted, type-checked, tested and measured, in the locked environment of the image built from that tree.
- One definition of each check: a change to a role or to `pyproject.toml` changes the host gates and the native job together.
- No gate passes silently: the Quality Gate's notices name the job that enforces what it did not run, and a missing suite or a stale `not_yet_present` line fails.

**Negative:**
- The host gates build the image's environment first: seconds with the layer cache, minutes after a dependency change. They leave no image, but they add to the build cache, which the Docker daemon's garbage collection bounds.
- The gate stages cannot drop capabilities or mount the root filesystem read-only as `docker run` did; they keep UID 10001 and no network, and the roles write only under `TMPDIR`.
- The Quality Gate's `test_command` and `coverage_command` no longer show project failures on their own: a reviewer reads the `native` job for them.
- Coverage of `dev` (85.09%) is barely over the threshold, so a change that adds untested code fails until it adds tests.

**Neutral:**
- A ticket that adds `tests/property` also removes it from `not_yet_present` in `docker/entrypoint.sh`.

## Validation

- `docker/tests/test_makefile.py` runs `gate-lint`, `gate-test` and `coverage` against a stub `docker`, with and without `GITHUB_ACTIONS=true`: on a host each makes exactly one call, the cache-only build of its gate stage, with no tag, load, push or image output, and fails when that build fails; `docker/tests/test_make.py` shows that both gate targets keep the template's checks. `docker/tests/test_dockerfile.py` pins the gate stages: on `project`, as UID 10001, `RUN --network=none` of the role, before `app`, which stays the last stage.
- On the GB10 host at ticket 2b.1's fix round, `docker images eoa-app` and the count of untagged images were the same before and after `make gate-lint`, `make gate-test` and `make coverage`, and a planted unformatted, failing test failed both `make gate-check` and `make gate-unit`.
- `docker/tests/test_entrypoint.py` runs the `check` role against stubs (`ruff check`, `ruff format --check`, then mypy, each failure failing the role) and, where ruff is installed, against the real ruff: an unformatted test file fails the role after `ruff check` passes. It runs the `unit` role against stubs and, where pytest-cov is installed (the native job), against the real pytest under the project's `pyproject.toml`: a branch left untaken fails at 83.33%, and coverage adds up across suites.
- Revisit when `tests/property` lands, when the threshold changes, or when the Quality Gate can run Docker or the locked environment.
