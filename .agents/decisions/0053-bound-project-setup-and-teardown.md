# 0053: The Quality Gate Bounds the Project Setup and Teardown Steps

**Date**: 2026-11-05
**Status**: Accepted — Amends [0051](./0051-safe-config-keys-in-sprint-merges.md)

## Context

The Quality Gate calls a project's own `.github/actions/project-setup` and `project-teardown` (template ADR 0009). On a self-hosted runner, a hang inside a project's setup action held the single runner until the job timeout (`ci_timeout_minutes`, 60) while every other gate queued behind it (#537). A project cannot bound this itself: `runs.steps` of a composite action has no `timeout-minutes`.

A live test showed the bound works on the calling step: `timeout-minutes: 1` on a step that calls a composite action running `sleep 540` failed that step after 73 s, and the next `if: always()` step still ran (recorded on #537).

Maintainer decision (M17 triage, 2026-11-05, recorded on #537): one key, `ci_setup_timeout_minutes`, default 15, covering both the setup and the teardown step, added to `SAFE_CONFIG_KEYS` like `ci_timeout_minutes`. Template ADR 0051 lists the safe keys and its tests pin the list, so the addition amends it.

## Decision

1. **One key.** `.agents/config.json → ci_setup_timeout_minutes`, default 15. The `CI Settings` job reads it the way it reads `ci_timeout_minutes`, and the `Project setup` and `Project teardown` steps each set `timeout-minutes` from it, so each step has its own bound. The job timeout still applies over both.
2. **Safe key (amends decision 4 of template ADR 0051).** `ci_setup_timeout_minutes` joins `SAFE_CONFIG_KEYS`. A value too low fails the gate (fail closed), and one too high only costs runner time, as for `ci_timeout_minutes`. It is a positive whole number when present, and removing it restores its default.
3. **Installer.** `scripts/install.sh` writes the default when the key is absent, and `--update` reports it as new since 0.23.0 (`scripts/install_migrations.json`). An existing project needs no change, unless its setup legitimately takes longer than 15 minutes: it must raise the key.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Only `ci_timeout_minutes` | The job timeout is sized for the whole gate, so a hang in setup holds the runner that long. |
| A key per step | Teardown hangs the same way and rarely needs a bound of its own; one key is one thing to document and to raise. |
| A timeout inside each project's action | Composite steps cannot set `timeout-minutes`, and a bound each project must remember leaves the others unbounded. |

## Consequences

**Positive**:
- A hang in a project's setup or teardown action fails at the bound instead of holding the runner for the job timeout, and teardown still runs after a setup that timed out.

**Negative / Trade-offs**:
- A project whose setup legitimately runs longer than 15 minutes fails until it raises the key; the changelog's Upgrading line says so.

## Validation

- `.agents/policy/tests/test_ci_workflow.py`: the key, its default, and both steps; the `CI Settings` script run on a config gives an invalid value the handling of `ci_timeout_minutes`.
- `.agents/policy/tests/test_agent_merge.py`: the key merges in a ticket PR, and a value that is not a positive whole number refuses.
- `tests/test_shipped_files.py`, `tests/test_install_answers.py`, `tests/test_install_update.py`: the default on install, the report on update, and a configured value that survives it.
