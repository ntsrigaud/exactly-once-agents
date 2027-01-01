# 0004: Self-Hosted Runner Classes on Four Paddock Hosts

**Date**: 2026-12-18
**Status**: Accepted
**Amended**: 2027-01-01 (ticket 8.4, #23): the repository and its image are public, and CI runs on GitHub-hosted runners by the variables' values (Decision)

## Context

The experiment matrix takes hours per architecture, and every PR runs native, image-build and integration tiers on two CPU architectures. Hosted runners bill minutes for a private repository and offer no arm64 host of the kind the record needs. The maintainer runs Paddock (`ntsrigaud/paddock`), a self-hosted runner manager, on four machines that already serve other repositories. Paddock registers single-use (JIT) runners only for queued jobs, as one system user per subscription, and serves private repositories only (its contract C8).

A Linux Paddock job runs in a fresh rootless Podman container of the runner image: `sudo` inside, no Docker socket, no nested container; images build only with `sudo buildah build --isolation chroot --storage-driver vfs` (paddock ADR 0037). A macOS job runs as the subscription's hidden user, with the host's tools and no container.

The maintainer accepted this decision on 2026-12-21 with the approving review of PR #34 (https://github.com/ntsrigaud/exactly-once-agents/pull/34#pullrequestreview-6434130651).

## Decision

Every CI job of this repository runs on Paddock, through one repository variable per job class, read as `runs-on: ${{ fromJSON(vars.<VARIABLE>) }}`. No committed file names a machine.

| Variable | Label set | Host | Subscription | Limits per job |
|---|---|---|---|---|
| `CI_RUNS_ON`, `BUILD_RUNS_ON` | `["self-hosted","linux","arm64","eoa"]` | GB10 | `eoa`, 4 runners | 4 CPUs, 8 GiB |
| `CI_LIGHT_RUNS_ON` | `["self-hosted","linux","arm64","eoa-light"]` | GB10 | `eoa-light`, stateless, 2 runners | 2 CPUs, 4 GiB |
| `CHECKS_RUNS_ON` | `["self-hosted","linux","arm64","eoa-checks"]` | GB10 | `eoa-checks`, stateless, 1 runner | 2 CPUs, 4 GiB |
| `PROJECT_SYNC_RUNS_ON` | `["self-hosted","linux","arm64","eoa-sync"]` | GB10 | `eoa-sync`, stateless, 1 runner; no job that runs PR code uses this label | 2 CPUs, 4 GiB |
| `RELEASE_RUNS_ON` | `["self-hosted","linux","arm64","eoa-release"]` | GB10 | `eoa-release`, stateless, 1 runner | 2 CPUs, 4 GiB |
| `MACOS_RUNS_ON` | `["self-hosted","macos","arm64","eoa"]` | MacBook Air M3 | `eoa`, 1 runner | not enforced on macOS |
| `AMD64_RUNS_ON` | `["self-hosted","linux","x64","eoa-amd64"]` | Dell Inspiron 5566 and ThinkPad X270 | `eoa-amd64` on each, 1 runner | 2 CPUs, 4 GiB |

Hosts, as measured on 2026-12-18 (Paddock 0.7.0, commit `a5d9886de2d6`, on all four):

| Host | OS and kernel | CPUs | Memory | Free disk (job work directory) | Credential |
|---|---|---|---|---|---|
| GB10 (DGX Spark) | Linux 6.17.0-1029-nvidia, aarch64 | 20 | 121.7 GiB | 1.8 TB of 3.7 TB | `github-app` |
| MacBook Air M3 (2024) | macOS 27.2.1, arm64 | 8 | 16 GiB | 51 GiB on / (measured 2026-12-21) | `github-app` |
| Dell Inspiron 5566 | Ubuntu 26.04.1, Linux 7.0.0-48, x86_64 (i7-7500U) | 4 threads | 7.1 GiB | 138 GB of 288 GB | `gh-token` |
| ThinkPad X270 | Ubuntu 26.04.1, Linux 7.0.0-48, x86_64 (i5-6300U) | 4 threads | 7.1 GiB | 373 GB of 468 GB | `gh-token` |

**CI on GitHub-hosted runners** (amended 2027-01-01, ticket 8.4, #23; the plan's ticket 6.3). The repository and its image, `ghcr.io/ntsrigaud/eoa-app`, have been public since 2027-01-01. Paddock serves private repositories only, so the variables above now name GitHub-hosted runners, as this record foresaw: `"ubuntu-24.04-arm"` for `CI_RUNS_ON` and `BUILD_RUNS_ON`, `"macos-latest"` for `MACOS_RUNS_ON`, and `"ubuntu-latest"` for the five others. One value for all would have ended the arm64 and the Mac checks. eoa CI passed on `main` on these runners (run 53103569188), and so did all eleven jobs of the smoke workflow (Validation, below; run 53108288987). The project's subscriptions are removed from the four hosts, and the two tables above describe CI as it was until then. A pull request from an outside contributor needs the maintainer's approval before its workflows run. The whole history was searched for secrets on the same day, with gitleaks 8.30.1 on 2,734 commits, pull requests included: two hits, both false (#23). The recorded experiment ([RESULTS.md](../../RESULTS.md)) ran on the self-hosted classes of the tables.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| GitHub-hosted runners | Billed for a private repository; the matrix alone takes hours per architecture. They are used only after the repository turns public (ticket 6.3). |
| The GB10 alone | No x86_64 replication of the results. |
| A hosted fallback when a variable is unset | A silent fallback would spend billed minutes and hide a broken subscription; an unset variable fails its job instead. |
| Docker-in-Docker in jobs | Paddock jobs have no Docker socket and cannot start containers (paddock ADRs 0035, 0037); CI runs the image's processes in one container instead (ADR 0003). |

## Consequences

**Positive**:
- Every result is produced on known hardware, tied to a commit and an image digest.
- Two laptops share one label set, so either takes x86_64 jobs.

**Negative / Trade-offs**:
- The hosts are shared with other repositories' CI; full matrices are dispatched in the evening.
- Making the repository public disables every subscription (contract C8); ticket 6.3 switches the variables to `"ubuntu-latest"` in the same step (amended 2027-01-01, in Decision: to three values, not one).
- A new subscription's first runner-image pull is slow on the laptops (the Inspiron took six minutes on 2026-12-18).

## Validation

The smoke workflow `.github/workflows/runners-smoke.yml` (PR #2) ran green on every class on 2026-12-18. Run 50231419135 placed `AMD64_RUNS_ON` jobs on both laptops (two each), and each Linux job's cgroup limits matched its subscription. Re-run it after any host or subscription change.
