## [Unreleased]

### Added

- **Image**: `eoa-app`, one pinned image (Python 3.12.16, Postgres 17.12, uv 0.14.0, `uv.lock`) that records its versions in `/etc/eoa/versions.json` (#5)
- **Compose**: `deploy/compose.yaml`, the reference stack, run with `make it-up`, `make it` (runs `tests/integration` against its Postgres) and `make it-down` (#5)
- **CI**: `eoa-ci.yml` runs the native tier on the three runner classes, builds the image on the two Linux classes, and runs the integration tier in the image on the GB10 (#5)
- **Runtime**: integration tests that pin LangGraph 1.3.4's node identity fields and crash-resume behaviour on Postgres; ADR 0002 names the fields the logical-step key reads (#6)
- **Harness**: the canonical reproduction: a crash at T4 without the fix leaves two charges per W1 run in 10 of 10 runs under both launchers, with a minimal payments service and W1 (#7)

### Fixed

- **Integration tier**: `make it` and `make it-down` fail on a failed stack or Docker command; the image's `it` role fails without `EOA_PG_DSN` or `tests/integration` instead of skipping (#41)
- **Harness**: the reproduction waits for its start checkpoint before the T4 crash, so its resume never fails with `EmptyInputError` under `async`; W1 no longer imports `typing_extensions` (#45)
