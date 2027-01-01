# 0011: The Compose Launcher Stays Local: No Runner Class Can Run Docker Compose

**Date**: 2026-12-22
**Status**: Accepted
**Amended**: 2026-12-24 (ticket 4a.8, #96): what CI covers now includes the smoke matrix step of eoa CI and `matrix.yml`, and `make matrix` and `make cell` are Compose runs that stay local (Decision)
**Amended**: 2027-01-01 (ticket 8.4, #23): CI runs on GitHub-hosted runners, whose Linux images have Docker and Compose, so the reason in the title holds for the Paddock classes only; the decision stays (Decision)

## Context

ADR 0009 runs one image, `eoa-app`, with two launchers: Compose (`deploy/compose.yaml`, through `make it-up`, `make it` and `make it-down`), the reference topology for development, demonstration and the grader's reproduction (plan Section 5.7), and all-in-one (`docker/allinone.sh`), the stack's processes in one container, which `.github/workflows/eoa-ci.yml` runs in the GB10 `image` job with `sudo buildah run --isolation chroot`. No CI job runs the Compose launcher: its evidence is the maintainer's `make it` on the MacBook, which the Definition of Done requires for a change to `docker/`, `deploy/` or `harness/` (plan Section 9). Issue #50 asks whether that gap can close, and ticket 2b.3 (#79, AC2) asks for a CI job if any runner class can run Docker Compose, or this record if none can.

The runner classes are those of ADR 0004, every one on Paddock, with no GitHub-hosted fallback:

- **The Linux classes** (`CI_RUNS_ON`, `BUILD_RUNS_ON`, `CI_LIGHT_RUNS_ON`, `CHECKS_RUNS_ON`, `PROJECT_SYNC_RUNS_ON`, `RELEASE_RUNS_ON` on the GB10; `AMD64_RUNS_ON` on the Inspiron and the X270). A job runs in a fresh rootless Podman container with `sudo` inside, no Docker socket and no nested container; images build only with `sudo buildah build --isolation chroot --storage-driver vfs` (ADR 0004; plan Section 5.2). Paddock ADR 0037 gives a default job no added capability, and paddock ADR 0035 (Decision, section 1, "Running an image") states that a nested `podman run`, "a second container with its own PID namespace, ports or volumes", is not offered: it needs a nested user namespace and a fresh `/proc` that Podman's default masks block. On the nested user namespace, paddock ADR 0035 measured only the host setting, `kernel.apparmor_restrict_unprivileged_userns` at 1 on the GB10 (its source S12), with which Ubuntu restricts user namespaces to confined processes; that a job is therefore refused one is, in its own words, "our reading", which its Sprint 30 kit checks. `buildah run --isolation chroot` runs the image's commands in the job's own namespaces instead. Compose needs a container engine that starts one container per service on a network of its own, so neither `docker compose` nor a Podman equivalent can run in such a job.
- **The macOS class** (`MACOS_RUNS_ON`, the MacBook). A job runs as the subscription's hidden user (`paddock-<slug>`, paddock ADR 0013), with the host's tools, no container and no access to Docker Desktop (plan Section 5.2). Docker Desktop runs as the maintainer, and its socket is root-equivalent on its engine; Paddock's process model holds no root-equivalent socket for a job (paddock ADR 0035, Context, citing its ADR 0004), and this project denies its own agents the Docker socket (ADR 0003, rule `docker-socket`). Handing it to the runner user would let any PR's code drive the development machine's engine and every container on it. The MacBook is also the development machine: its subscription runs one job at a time, and its job is the native tier only, a few minutes long (plan Section 5.1), while Docker Desktop is not always running.
- **GitHub-hosted runners** are not used while this repository is private (ADR 0004, Alternatives: billed minutes); a runner variable switches to `"ubuntu-latest"` only when ticket 6.3 makes the repository public. Whether that image ships Docker Engine and Compose is a premise this record does not source: ticket 6.3 checks it against GitHub's runner-images documentation when the runner variables switch.

## Decision

We will not run the Compose launcher in CI. No runner class of ADR 0004 can run Docker Compose, so the Compose launcher stays a local run, and the GB10 all-in-one job stays CI's form of the integration tier.

- **Who runs `make it`, and when.**
  - The maintainer, on the MacBook with Docker Desktop, for every PR that changes `docker/`, `deploy/` or `harness/`, before it merges (the Definition of Done, plan Section 9; plan Section 5.5, tier Compose), and at each release. The result is recorded on the PR as a comment, as on PR #39 (ADR 0009, Context).
  - The maintainer, in the clean-room check of M03 (ticket 6.2): on the X270, as a new user without repository access and with a fresh Docker Engine, the `v1.0.0` bundle's `scripts/reproduce.sh` runs `check`, `load`, `demo`, `smoke` and `verify` on the Compose project `eoa-grader` (plan Section 5.7), the topology the grader reproduces with, on Linux.
  - An agent session may also run `make it` on a Docker host, through the exempt forms of ADR 0003; such a run is extra evidence and does not replace the maintainer's run that the Definition of Done requires.
- **What CI covers instead.** In every pull request and every push run of eoa CI (to `dev`, `main` and the sprint branches), the GB10 `image` job builds `eoa-app` with buildah and runs, inside it, as UID 10001, the all-in-one hello and then the entrypoint's `it` role (`pytest /app/tests/integration`) against the all-in-one Postgres (ADR 0009). That is the same image, the same integration suite and the same Postgres version as `make it`, on arm64 (amended 2026-12-24, below).
- **What only the Compose run covers.** The topology itself: one container per service on an internal network with no published port, the healthcheck ordering of `up --wait`, the hardening declared in `deploy/compose.yaml` (`read_only: true`, `cap_drop: [ALL]`, `no-new-privileges`, the sized tmpfs, the CPU, memory and PID limits), `make it-down`'s check that nothing of the project remains, Docker Desktop's engine, and, through the maintainer's amd64 build on the MacBook, an amd64 run of the image (the x86_64 pair builds it in CI but does not run it, ADR 0009).
- **No job pretends to run Compose.** `docker/tests/test_workflow.py` (`test_no_job_runs_compose`) fails when a step of `eoa-ci.yml` runs `docker compose`, `podman compose` or a `make it` target, so a CI job that runs Compose comes with an amendment of this ADR (amended 2026-12-24, below).

**The matrix, in CI and on Compose** (amended 2026-12-24, ticket 4a.8, #96). The decision stands: no runner class can run Docker Compose, and the Compose launcher stays local. Since tickets 3.2 and 3.3 (#12, #75) three statements above name less than the code does, and this amendment brings them up to date.

- **What CI covers instead** is more than the hello and the `it` role. In eoa CI the same GB10 `image` job then runs the step "Smoke matrix in the all-in-one launcher with buildah run": `allinone matrix smoke`, the harness on the image's `smoke` matrix, whose run directories and aggregate are uploaded as an artifact. `.github/workflows/matrix.yml` runs a whole matrix under the all-in-one launcher, in shards, on a `workflow_dispatch` (inputs `class`, `matrix` and `shards`) or when the label `matrix` is added to a pull request. Both run the image with `sudo buildah run --isolation chroot`, never with Compose.
- **What only a Compose run covers** now includes the harness on the Compose topology. `make matrix` and `make cell` start a stack of their own, `eoa-mx-<id>-<i>of<n>`, with `docker compose`: they are local runs on a Docker host, like `make it`, and no CI job runs them. Who runs `make it`, and when, is unchanged.
- **The pin is narrower than the rule.** `test_no_job_runs_compose` reads the steps of `eoa-ci.yml` and refuses `docker compose`, `podman compose` and the `make it` targets. It does not read `matrix.yml`, and it does not name `make matrix` or `make cell`: for those, that no job runs Compose holds by review until a test pins it.

**On GitHub-hosted runners** (amended 2027-01-01, ticket 8.4, #23; the plan's ticket 6.3). The repository has been public since 2027-01-01, and the runner variables name GitHub-hosted runners (ADR 0004, amended). The premise that the Context left open is checked: GitHub's runner-images documentation lists Docker Server 28.0.4 and Docker Compose 2.38.2 for Ubuntu 24.04, on x86_64 and on arm64, and Docker Server 29.4.2 and Docker Compose 5.1.3 for Ubuntu 26.04, which `"ubuntu-latest"` was on that day (run 53108288987). So the reason in this record's title holds for the Paddock classes only. The decision stays. No CI job runs Compose, `make it` stays the maintainer's local run, and a job that runs Compose would still need an amendment of this ADR; whether the stack runs on these images was not tried. The clean-room check named above was replaced by the maintainer's test of the submitted package (#22).

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| A Linux Paddock job with Docker-in-Docker or a Docker socket | Paddock jobs have no Docker socket and cannot start a container (paddock ADRs 0035, 0037; ADR 0004, Alternatives). |
| Nested rootless Podman with `podman compose` in a Linux job | Paddock does not offer a nested container: it needs a nested user namespace, which Ubuntu refuses by default, and a device, an unmasked `/proc` and a host-wide sysctl for every job (paddock ADR 0035, Alternatives). A change to the hosts' Paddock setup is the maintainer's, for every repository on them. |
| A macOS job given Docker Desktop's socket | The socket is root-equivalent on the development machine's engine; Paddock gives a job none, and ADR 0003 denies it to agents. PR code would reach every container on the MacBook. |
| A GitHub-hosted runner for a Compose job now | Billed while the repository is private, and ADR 0004 keeps every job on Paddock until ticket 6.3. |
| A self-hosted runner outside Paddock with a Docker Engine (the X270) | A second runner manager on a shared host, a root-equivalent socket for PR code, and Docker Engine's firewall changes beside Paddock's jobs; plan Section 5.8 installs Docker Engine on the X270 for the clean-room check only and stops it afterwards. |

## Consequences

**Positive**:
- CI states what it runs: the all-in-one integration tier, on every PR and every sprint tip, and no job claims to run Compose.
- The Compose topology keeps a named owner and a fixed moment: the maintainer's `make it` before a `docker/`, `deploy/` or `harness/` change merges, and the clean-room check before submission.

**Negative / Trade-offs**:
- A change that breaks only the Compose topology (a healthcheck, a hardening option, a limit, a service's environment) passes CI and is caught only by the maintainer's run, as PR #39's missing `EOA_PG_DSN` was (ADR 0009).
- That run is manual, so it depends on the maintainer's time and on Docker Desktop running on the MacBook; a PR that changes `docker/`, `deploy/` or `harness/` waits for it.
- The all-in-one integration tier runs on arm64 only; amd64 runs come from the maintainer's MacBook build and the clean-room check on the X270.

## Validation

- `docker/tests/test_workflow.py`: `test_no_job_runs_compose` (no step of `eoa-ci.yml` runs Compose) and `test_the_integration_tier_runs_in_allinone_on_the_gb10` (the all-in-one `it` role runs in the GB10 job), both in `make docker-test`.
- Each PR that changes `docker/`, `deploy/` or `harness/` carries the maintainer's `make it` result in a comment before it merges.
- Revisit when a runner class gains a container engine that can start containers (a Paddock change), or at ticket 6.3, when the runner variables switch to `"ubuntu-latest"`: if GitHub's runner-images documentation then shows Docker Engine and Compose on that image, a Compose job is possible from then on, and an amending ADR records it (amended 2027-01-01, in Decision: the documentation shows both, and no such job was added).
