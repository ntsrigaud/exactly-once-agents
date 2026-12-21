# 0065: Antigravity Reviewer Parity Through Launch-Bound Roles

**Date**: 2026-11-22
**Status**: Accepted — Amends [0063](./0063-recorded-reviewer-roles.md)

## Context

Issue #821 and the maintainer decision of 2026-11-20 asked whether Antigravity (AGY) can meet the same launch-bound reviewer standard as Cursor in [template ADR 0063](./0063-recorded-reviewer-roles.md) before any AGY binding code ships. A downstream project had patched `adapter_agy.py` with a forgeable prompt prefix and a `/tmp` marker; that patch was reverted. The template still ships AGY with no role binding and `verdict_provenance: false` on an Antigravity-only install.

Ticket #828 ran live checks on 2026-11-22 under AGY CLI `1.5.14` in a scratch repository. Redacted fixtures live in `.agents/policy/tests/fixtures/agy/` (`hook_env.json`, `payloads.json`; see the README there).

## Decision

Adopt the **same route as template ADR 0063 decision 3–5 for Cursor**, adapted to AGY, unless a later live check falsifies the facts below.

1. **Environment inheritance (Q1).** `SessionStart`, `PreToolUse` on `run_command`, and `Stop` hook processes inherit the environment of the `agy` process that started the session [T1]. There is no separate shell-only hook; command policy stays on `PreToolUse` / `run_command` as today.
2. **No in-session marker forgery (Q2).** Within one print session, `export`, a command-prefix assignment, and a sourced `.env` did not change what later hooks saw [T2]. A file-tool rewrite of `.agents/hooks.json` in the same session did not change markers on the remaining `run_command` hooks [T6]; reload in a long interactive session is **unconfirmed**.
3. **Nested processes (Q3).** A Lead print session that started a nested `agy --print` with role markers in the shell prefix kept separate markers: the Lead's hooks saw no role; the nested session's hooks saw the inner role and inherited `LEAD_MARKER` [T3-lead, T3-inner]. Hook ancestry included two `agy` process names [T3-inner].
4. **Headless print mode (Q4).** `agy --print`, `--print-timeout`, and `--dangerously-skip-permissions` ran without the IDE. Payload `cwd` is the workspace root; hook commands run with cwd under `.agents/` (template ADR 0004). `PreToolUse` payloads carry no agent or subagent identity field [payloads.json `preToolUse_run_command_main`].
5. **How a Lead waits (Q5).** A completed print turn exits 0. When `--print-timeout` fired while a background `run_command` was still running, the CLI printed `AGY_ERROR` with `reason: print_timeout` and still exited 0. A launcher must treat timeout from output or a supervisor that polls, not from exit code alone (contrast `cursor-agent` wait semantics in template ADR 0063).
6. **AGY launcher (ticket 51.4, not in this PR).** Extend `scripts/agent_launch.py` with `--runtime agy`, starting detached `agy --print …` with `AGENT_ROLE`, `AGENT_LAUNCH_ID`, and `AGENTS_HOOK_ROOT`, worktrees under `.agents/worktrees/<id>`, and the same launch record contract as Cursor. Wire `adapter_agy.py` to bind on launch record plus live launcher ancestor through `/proc`, mirror `adapter_cursor.py`, and record verdicts with `runtime: "antigravity"`. Ship `.agents/hooks.json` entries that run the adapter through `"${AGENTS_HOOK_ROOT:-.}/.agents/policy/adapter_agy.py"` once variable expansion is confirmed on a real main-checkout path [T7 unconfirmed in the scratch path used for redaction].
7. **`invoke_subagent` (unconfirmed).** A print run that asked for `invoke_subagent` timed out before subagent hook behaviour was captured. Until a live run logs it, binding assumes **process-per-role** (nested `agy`), not in-process subagents.

Trust root: like Cursor, `.agents/hooks.json` is part of `protected_paths`; a session that is not read-only can still rewrite it with file tools before the next session [T2b].

## Threat Model (against template ADR 0063)

| Route | AGY with launch binding |
|---|---|
| Agent changes its own role within the session | Not observed [T2, T6] |
| `AGENT_ROLE=reviewer agy --print …` without a launch record | Same forgery class as Cursor; policy denies direct agent `agy` starts (to add in 51.4) |
| Prompt-prefix or `/tmp` marker | Rejected; not in template adapter |
| Payload names the reviewer | No field in captured payloads |
| Hook command sets a fake marker (`env ROLE_MARKER=…` in `hooks.json`) | Possible before the next session [T2b]; blocked by `protected_paths` on merge, not within session |
| `invoke_subagent` shares the Lead environment | Unconfirmed |

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Drop AGY reviewer parity (cancel 51.4) | Live checks support the same environment inheritance and nested-process separation Cursor needed |
| Bind on prompt prefix or `/tmp` marker | Forgeable; maintainer decision on #821 |
| Claude Code reviewer only | Stays the fallback; not parity |
| `invoke_subagent` without a separate process | Not evidenced in #828; process-per-role matches Cursor's route |

## Consequences

**Positive**: AGY projects with `verdict_provenance: true` can reach recorded reviewer verdicts without Claude Code, aligned with #821.

**Negative**: Launcher must handle `print_timeout` with exit code 0; more `/proc` ancestry logic in `adapter_agy.py`; each AGY CLI update should re-run the fixture capture.

## Validation

Ticket **51.4** (when scoped):

- `agent_launch.py start --runtime agy` for the Reviewer, with `wait` / `status` / `stop`.
- Bound Reviewer: `REVIEW-VERDICT` recorded with `runtime: "antigravity"`; unbound post denied.
- Policy denies agent shell writes to `.agents/hooks.json` and nested launch from a role.
- `agent_merge.py --dry-run` accepts a recorded AGY verdict.
- Re-run `hook_env.json` capture when `agy --version` changes.

Unconfirmed before 51.4 ships: `invoke_subagent` hook environment; `AGENTS_HOOK_ROOT` expansion on a real main-checkout path; interactive-session `hooks.json` reload; long-running `run_command` with `WaitMsBeforeAsync` under a bounded `wait`.