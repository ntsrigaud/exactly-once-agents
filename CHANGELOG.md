## [Unreleased]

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

### Changed

- **Harness**: the canonical reproduction runs W1 through the agent host and crash point T4, and still leaves two charges in 10 of 10 runs (#9, #10)
- **All-in-one**: `allinone.sh` starts both tool services and the agent host before every role (#8, #10)

### Fixed

- **Integration tier**: `make it` and `make it-down` fail on a failed stack or Docker command; the image's `it` role fails without `EOA_PG_DSN` or `tests/integration` instead of skipping (#41)
- **Harness**: the reproduction waits for its start checkpoint before the T4 crash, so its resume never fails with `EmptyInputError` under `async`; W1 no longer imports `typing_extensions` (#45)
