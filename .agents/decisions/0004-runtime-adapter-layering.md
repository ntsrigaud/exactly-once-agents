# 0004: Runtime Adapter Layering (Shared Core, Native Adapters)

**Date**: 2026-09-25
**Status**: Accepted
**Amended by**: [0058](./0058-neo-runtime-adapter.md), [0059](./0059-cursor-and-grok-build-runtime-adapters.md), [0061](./0061-cursor-parity-from-live-payloads.md)

## Context

The template supports two agent runtimes: Google Antigravity (AGY) and Anthropic Claude Code. A review (v1.1.0) found that the "shared" layer had drifted into being AGY-specific while the Claude layer was prose-only:

- `AGENTS.md` and several skills named AGY tools (`invoke_subagent`, `run_command`, `view_file`, `manage_subagents`) and AGY config paths (`~/.gemini/...`).
- `AGENTS.md`, `token-efficiency`, and ADR 0003 described harness internals (transcript tombstoning, 65% session folding, pre-flight token guards, tool-call clamping, subagent event buses) as agent instructions. A model running inside either runtime cannot execute these; compaction and subagent lifecycles are owned by the harness.
- `tool-guard.py` parsed only the AGY hook payload. No Claude hook was registered, so no policy was enforced in Claude Code. It failed open on errors, and for every command it did not block it returned `"allow"` with a `permissionOverrides` grant. AGY documents `"allow"` as "Automatically allows the tool execution", so the guard bypassed the user's own permission settings for all non-blocked commands.
- `CLAUDE.md` did not import `AGENTS.md`, and Claude Code does not load `AGENTS.md` on its own.
- Skills were routed by a hand-maintained table duplicated in three files, even though both runtimes discover `SKILL.md` frontmatter natively.
- The two-strike circuit breaker hook classified "auxiliary" commands by prefix, which has no reliable signal in either runtime, and kept shared mutable state in `.agents/memory/`.

## Decision

We separate a **runtime-neutral core** from **thin, native per-runtime adapters**.

1. **Shared core (no runtime names)**: `AGENTS.md`, `.agents/skills/*/SKILL.md`, `.agents/config.json`, and a pure policy engine `.agents/policy/policy.py` that maps a shell command to `allow | ask | deny` (plus reason). The engine parses compound commands (`;`, `&&`, `||`, `|`, `$(...)`, backticks, `sh -c`) so quoted text such as commit messages is not mistaken for a command. CI rejects AGY/Claude tool names in the shared layer.
2. **Decisions translate to each runtime's documented contract**:

   | Policy             | Claude Code (`PreToolUse`, `Bash`)           | Antigravity (`PreToolUse`, `run_command`)          |
   | ------------------ | -------------------------------------------- | -------------------------------------------------- |
   | allow (no opinion) | exit 0, no output: native permissions decide | `"ask"`: respects the user's Always Allow settings |
   | ask (HITL gate)    | `permissionDecision: "ask"`                  | `"force_ask"`                                      |
   | deny               | exit 2 + reason on stderr                    | `"deny"` + reason                                  |
   | adapter error      | exit 2 (fail closed)                         | `"deny"` (fail closed)                             |

   The hook never grants permission. Allowlisting belongs to each runtime's native settings.

3. **Claude adapter**: `CLAUDE.md` starts with `@AGENTS.md`. `.claude/settings.json` registers `PreToolUse` (policy) and `Stop` (quality gate: runs `lint_command` and `test_command` when the working tree is dirty). Skills are **copied** from `.agents/skills/` into `.claude/skills/` by `scripts/sync-claude-skills.sh` (run by the installer). CI enforces byte-for-byte parity.
4. **AGY adapter**: `.agents/hooks.json` → `.agents/policy/adapter_agy.py`. AGY-only rules (prefer native file tools over `cat`/`ls`/`sed`; no server-state mocking) live in the adapter, anchored to each command segment's first word so `git ls-files` is not blocked.
5. **Hook working directory (AGY)**: AGY's docs do not specify the hook cwd. Community reports and working examples show it is the directory containing `hooks.json` (`<repo>/.agents/`), unlike Claude Code, which runs hooks in the project cwd and exports `$CLAUDE_PROJECT_DIR`. We do not depend on either. Every AGY hook command anchors to the repository root with `git rev-parse --show-toplevel`, which resolves identically from the repo root, `.agents/`, any subdirectory, and linked worktrees. There is deliberately no `|| pwd` fallback: if git cannot resolve the root, the command fails rather than running a guessed path. Tests execute the hook command string from both candidate cwds.
6. **State**: one plain-markdown file per task at `docs/tasks/<slug>.md` (plan + checkpoint + decisions), gitignored. `.agents/memory/` is no longer written by the template.
7. **Circuit breaker**: enforced as a prose rule in `AGENTS.md` only. The hook implementation is removed.
8. **Harness specs** (tombstoning, token guards, folding thresholds, clamping, event buses) are removed from agent-facing instructions. The decisions in ADR 0003 §2–§5 are superseded.

## Alternatives Considered

| Alternative                                                          | Reason Not Chosen                                                                         |
| -------------------------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| Separate templates per runtime                                       | Duplicates ~90% runtime-neutral content (git, TDD, ADR, QA, CI); guarantees drift.        |
| Keep one guard that sniffs both payload formats                      | Couples both runtimes' contracts in one file; a change for one silently alters the other. |
| Slash commands instead of hooks for enforcement                      | Slash commands run only when the agent chooses; enforcement must be deterministic.        |
| Symlink `.claude/skills` → `.agents/skills`                          | Fragile on Windows and with archive tooling; copy + CI parity chosen.                     |
| `cd "$(git rev-parse --show-toplevel 2>/dev/null \|\| pwd)"` for AGY | The fallback guesses a path and swallows errors, which violates Strict Error Handling.    |
| AGY no-opinion = `"allow"` (v1.1 behavior)                           | Auto-approves every non-blocked command, bypassing user permissions.                      |

## Consequences

**Positive**:

- Claude Code sessions load the shared contract and enforce the same policy as AGY.
- Policy is unit-tested once and applied to both runtimes through small adapters.
- Hooks no longer widen permissions; failures block instead of passing.
- Shared instructions shrink, so there is less context cost and less invented compliance.

**Negative / Trade-offs**:

- Breaking for v1.x installs: `tool-guard.py`, `safe_recovery_prefixes`, and the `.agents/memory/*.state.md` convention are removed (major version bump to 2.0.0).
- Hooks require `python3` and `git` on `PATH`. In Claude Code, a missing interpreter (exit 127) fails open. `.claude/settings.json` therefore mirrors the HITL gates as native `permissions.ask` rules, and a test enforces that mirror.
- `.claude/skills/` must be re-synced after editing `.agents/skills/` (CI catches drift).

## Validation

- `python3 -m unittest discover -s .agents/policy/tests` passes in CI. It covers the policy table, both adapters' I/O contracts, fail-closed behavior, AGY cwd anchoring from repo root and `.agents/`, and settings/policy parity.
- `scripts/sync-claude-skills.sh --check` passes in CI for the template and for a fresh install.
- CI grep finds no runtime-specific tool names in `AGENTS.md` or `.agents/skills/`.

## References

- Antigravity hooks reference: https://antigravity.google/docs/hooks/
- Hook cwd report (AGY runs hooks from the `hooks.json` directory): https://github.com/m0m0i/gate-oriented-sdd/issues/143
- Where AGY looks for hooks: https://atamel.dev/posts/2026/07-16_where_agy_hooks/
- Claude Code hooks reference: https://code.claude.com/docs/en/hooks
- Claude Code skills: https://code.claude.com/docs/en/skills
