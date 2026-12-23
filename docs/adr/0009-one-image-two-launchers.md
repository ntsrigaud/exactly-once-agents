# 0009: One Image, Two Launchers: Compose and All-in-One

**Date**: 2026-12-21
**Status**: Accepted — Amends [0003](./0003-docker-images-launchers-and-agent-exemption.md)
**Amended**: 2026-12-22 (ticket 2b.4, #80): the developer override `deploy/compose.dev.yaml` is dropped
**Amended**: 2026-12-24 (ticket 4a.8, #96): the entrypoint's roles and the launchers' uses since Sprint 3, the harness's matrices in CI's smoke matrix step and in `matrix.yml`, and on Compose stacks of their own (Decision)

## Context

ADR 0003 records the command-policy exemption for this project's Docker commands and leaves its other part, the image and its launchers, to ticket 1.1 (#5), as an amending ADR once 0003 was accepted. This ADR is that part. 0003's exemption stands unchanged.

The plan (Sections 4.1 and 5.3) asks for every result to come from one pinned image, run in two ways: as a Compose stack on a Docker host, and as one container in CI. The constraints:

- A Linux Paddock job runs in a fresh rootless Podman container with `sudo` and no Docker socket; it cannot start a container of its own and builds images only with `sudo buildah build --isolation chroot --storage-driver vfs` (paddock ADR 0037; ADR 0004). Whether `buildah run --isolation chroot` can then run the built image in a default job was unmeasured, so ticket 1.1 tries it as a spike.
- The development machine (the MacBook) runs Docker Desktop; agents run this project's Compose commands themselves through the exempt forms of ADR 0003.
- No host has `uv`, and agents install no host tool (maintainer answer of 2026-12-21: the container that runs the code installs it).
- The previous round of ticket 1.1 met the `docker-host-access` deny of ADR 0003 when it put `--security-opt no-new-privileges` on a `docker run` line. The maintainer decided on 2026-12-21 that hardening lives in `deploy/compose.yaml` only, where the reviewed file sets it and the command line does not need it.
- `langgraph-checkpoint-postgres` 3.3.0 replaced `orjson` with `meteorjson`, a fork of orjson 3.13.0 by Trail of Bits, which states support until 2027-05-31.

The maintainer accepted this decision on 2026-12-21 with the approving review of PR #42 (https://github.com/ntsrigaud/exactly-once-agents/pull/42#pullrequestreview-6442089336), after PR #39 merged with the approving review https://github.com/ntsrigaud/exactly-once-agents/pull/39#issuecomment-7914501377 and the maintainer's passing `make it` on the MacBook, which the maintainer ran and the Lead session recorded on the PR (https://github.com/ntsrigaud/exactly-once-agents/pull/39#issuecomment-7914569870).

## Decision

We build one image, `eoa-app`, and run it with two launchers.

- **The image** (`docker/Dockerfile`), multi-stage, tagged with the commit:
  - Base `python:3.12-slim` pinned by index digest (Python 3.12.16 on Debian trixie); Postgres 17 server and client from PGDG `trixie-pgdg` at `17.12-1.pgdg13+1`, with the PGDG key committed as `docker/pgdg-ACCC4CF8.asc` and copied into the image (the Paddock jobs' buildah, 1.33.7 on Ubuntu 24.04, rejects `ADD --checksum`: AC1's contingency; its sha256 and fingerprint `B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8` are checked by `docker/tests/test_dockerfile.py`) and no default cluster; `uv` 0.14.0 copied from its image by digest.
  - Python dependencies from `uv.lock` with `uv sync --frozen`: `langgraph` 1.3.4, `langgraph-checkpoint-postgres` 3.3.0 (with `meteorjson` 3.13.0), and `psycopg` without its binary extra, so it loads the image's `libpq5`.
  - `uv.lock` is resolved in the image's `lock` stage (`make lock`) and copied out, so no host needs `uv`.
  - `libpq5`, which PGDG serves at its newest major, is not pinned; the build writes its resolved version, with the other pins, to `/etc/eoa/versions.json`.
  - The image runs as UID 10001. Its entrypoint takes a role: `postgres`, `service`, `agent-host`, `runner`, `allinone`, `hello`, `it` or `versions` (amended 2026-12-24, below).
- **Compose, the reference topology** (`deploy/compose.yaml`): development, demonstration and reproduction run here, through `make it-up`, `make it` and `make it-down`, as project `eoa-it-<id>` (amended 2026-12-24, below).
  - Every service runs the local `eoa-app:<commit>` (`pull_policy: never`) as UID 10001 with `read_only: true`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `init: true`, a sized tmpfs for `/tmp` as its only writable path, and CPU, memory and PID limits, on one internal network with no published port. Hardening is declared in this file, never on a command line.
  - Postgres keeps its cluster on that tmpfs with `fsync` on. The runner's healthcheck is the hello-world run, so `up --wait` returns only once the runner reaches Postgres.
  - `make it-down` removes the stack with its volumes and fails while any container, network or volume of the project remains.
  - The tool services and the agent host join as services of the same shape when their code exists (tickets 1.3 and 2.x).
- **All-in-one, in Paddock jobs** (`docker/allinone.sh`): the stack's processes in one container. It starts Postgres as a process of the container, as the current user, in a fresh cluster under a temporary directory, runs the given role (default `hello`), and stops Postgres whatever the outcome. `.github/workflows/eoa-ci.yml` builds the image with buildah on the GB10 and on the x86_64 pair, and in the GB10 job runs `sudo buildah run --isolation chroot` on the built image with `/app/docker/entrypoint.sh allinone hello` (amended 2026-12-24, below).
- **The integration tier in CI**: the same GB10 job then runs `entrypoint.sh allinone it` with `sudo buildah run --isolation chroot --user 10001:10001`: the hello, then `pytest tests/integration`, with `EOA_PG_DSN` exported by `allinone.sh` for its own Postgres. It is CI's form of `make it`, since a Paddock job cannot run Compose. It was added after the maintainer's `make it` on the MacBook found what CI had not: the image lacked `docs/adr/` and the Compose runner had no `EOA_PG_DSN` (PR #39). The build context now admits `docs/adr/`, and both launchers set `EOA_PG_DSN`.
- **The spike's outcome**: `buildah run` works, so the fallback below is not taken. In `eoa-ci.yml` run 50801781123 on the PR of ticket 1.1 (head `899d78d`), the GB10 job (Paddock, Ubuntu 24.04.5 runner image, buildah 1.33.7) built the image with `--isolation chroot --storage-driver vfs` and ran `sudo buildah run --isolation chroot --user 10001:10001` on it with `allinone hello`, which printed `"hello": "postgres reached"`, `"launcher": "allinone-buildah-run"`, `"uid": 10001` and server `17.12 (Debian 17.12-1.pgdg13+1)`.
- **The fallback** (plan Section 5.3), kept for a runner image on which `buildah run` stops working: the job installs the same pinned Postgres packages and the same `uv.lock` into the job container itself and runs `allinone.sh` there. `versions.json` and the hello line's `launcher` field record which way each run went.
- **No developer override** (amended by ticket 2b.4, #80): the plan's `deploy/compose.dev.yaml` (Section 5.3: Postgres and the services published on `127.0.0.1`, the source mounted read-only) is dropped, and no ticket builds it. Mounting the source is a bind mount: ADR 0003 denies agents every bind mount on the command line (`docker-mount-source`), and a bind mount written in `deploy/compose*.yaml` is one the policy does not read (ADR 0003, Known limits), so the override would give agents a host-path mount of the tree that no command rule checks. Every result comes from the built image instead: the native tier runs without containers, the integration tier runs only in `eoa-app` under either launcher, and a change is tested by rebuilding the image (`make it`, `make check`, `make unit`), never by mounting the tree. `docs/testing.md` states the tiers and their commands.
- **`meteorjson`**: kept for `langgraph-checkpoint-postgres` 3.3.0 after the supply-chain check recorded on the PR of ticket 1.1. Its stated support ends on 2027-05-31; before then, ADR 0002 re-checks the pins and either follows the checkpointer to its next serializer or pins `langgraph-checkpoint-postgres` 3.2.0, which uses `orjson`.

**The roles and the matrix since Sprint 3** (amended 2026-12-24, ticket 4a.8, #96). The decision above stands: one image, two launchers. Its text names what existed at ticket 1.1, and three statements have since fallen behind the code, which this amendment brings up to date without changing the decision.

- **The roles.** The entrypoint (`docker/entrypoint.sh`) now takes eleven roles: the eight above, `check` and `unit` (the native tier, ticket 2.4; ADR 0010 says where they run) and `matrix` (the harness, `python -m eoa.harness matrix`, ticket 3.2, #12).
- **Compose.** Besides `make it-up`, `make it` and `make it-down` on project `eoa-it-<id>`, `make matrix` and `make cell` run one shard of a matrix of `experiments/matrix.yaml`, or one cell of it, in the runner of a stack of its own, project `eoa-mx-<id>-<i>of<n>`, which they remove whatever the outcome. Every Compose command of the Makefile names its project with `-p`, so the `name:` of `deploy/compose.yaml` is only what a command without `-p` would fall back to.
- **All-in-one in CI.** CI runs the harness under the all-in-one launcher, with `sudo buildah run --isolation chroot --user 10001:10001`, through two entry points. In `.github/workflows/eoa-ci.yml`, the GB10 `image` job's step "Smoke matrix in the all-in-one launcher with buildah run" runs `allinone matrix smoke` after the integration tier, on every run of the workflow, then copies the run directories and their aggregate out of the working container and uploads them as an artifact. `.github/workflows/matrix.yml` runs a matrix in shards on one image, on a `workflow_dispatch` (inputs `class`, `matrix` and `shards`) or when the label `matrix` is added to a pull request: job `build` builds the image and reads its id, one `shard` job per shard runs `allinone matrix <name> --shard i/n` in it, and job `cells` aggregates the runs of all shards into `cells.csv`. `docker/allinone.sh` also starts the tool services and the agent host beside Postgres, as the Compose stack does.
- **What is not claimed.** A dispatch of `matrix.yml` with `class` `amd64` runs the all-in-one launcher on the x86_64 pair. This record cites no such run, so the trade-off below, "proven on the GB10 only", stands until one is recorded.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Separate images per service | More pins to keep in step, and results could come from bits other than the ones CI ran. |
| Docker-in-Docker or a Docker socket in Paddock jobs | Paddock jobs have no Docker socket and cannot start containers (paddock ADRs 0035, 0037). |
| Run CI natively only, without the image | The integration tier would then test other bits than the reference stack; results come only from runs in the image (plan Section 4.1). |
| Hardening on the `docker run` line (`--security-opt`) | Denied by `docker-host-access` (ADR 0003); the maintainer chose Compose only on 2026-12-21. |
| Install `uv` on each host | Agents install no host tool; resolving in the image's `lock` stage needs only Docker. |
| Pin `langgraph-checkpoint-postgres` 3.2.0 now | 3.3.0 passed the supply-chain check, and it moved off `orjson`, which has unpatched critical vulnerabilities. |

## Consequences

**Positive**:
- Compose, all-in-one and every CI job run the same image, built from the same pins, and each run records them in `versions.json`.
- The Compose stack's hardening is in one reviewed file, which the command policy does not need to parse.
- A session leaves nothing behind: `make it-down` fails on any leftover of its project.

**Negative / Trade-offs**:
- The vfs storage driver makes each buildah build slow, worst on the dual-core laptops.
- `libpq5` moves with PGDG; a change shows only in `versions.json`.
- `meteorjson` is maintained by one organisation until 2027-05-31; the pins need a re-check before that date.
- The all-in-one route is proven on the GB10 only; the x86_64 pair builds the image but does not run it.

## Validation

- `make docker-test`: static checks of the Dockerfile pins, the lock, `versions.py`, the Compose file, the Makefile targets and `eoa-ci.yml`.
- `make it-up` then `make it-down` on a Docker host: every service healthy, then nothing of the project left (ticket 1.1, AC4).
- `eoa-ci.yml` on the PR of ticket 1.1: the image builds on both Linux classes, and the GB10 spike's hello line reaches Postgres, or the fallback runs.
- `eoa-ci.yml`, GB10 job, step "Integration tier in the all-in-one launcher with buildah run": red on PR #39's head `882773e` (run 50811595372, `1 failed, 11 skipped`), green after the fix (run 50812022133, `12 passed`).
- On the MacBook, the maintainer's amd64 build and `make it` (ticket 1.1, DoD).
