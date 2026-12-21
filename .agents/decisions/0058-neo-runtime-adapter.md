# 0058: Neo Is a Supported Runtime Through a Policy-Only Adapter

**Date**: 2026-11-09
**Status**: Accepted — Amends [0004](./0004-runtime-adapter-layering.md)

## Context

[Template ADR 0004](./0004-runtime-adapter-layering.md) separates a runtime-neutral core from thin native adapters, and names two runtimes: Antigravity and Claude Code. Neo, a local agentic coding appliance, already reads `AGENTS.md` and discovers `.agents/skills/`, and its own repository carries an adapter and a `.neo/config.toml` that run the shared command policy as a `pre_tool_use` hook. Each Neo project copied those files by hand, and a template update did not refresh them. The maintainer decided to ship the adapter in the template (triage of 2026-11-07, decision 3, issue #587).

Neo's hook contract differs from the other two runtimes in ways that limit what the template can enforce:

- A `pre_tool_use` hook receives `tool_name`, `tool_input` (`command`, optional `cwd` relative to the workspace) and `cwd` (the workspace). It answers `{"decision": "deny"|"ask", "reason": ...}` on stdout; no output with exit 0 is no opinion; a non-zero exit, a timeout, or malformed output denies. Only the shell tool `run_command` carries a command.
- The payload names no agent, so the policy cannot tell a subagent from the main session.
- The `stop` hook only observes (it carries `turns` and `token_usage`): it cannot block a stop.
- A project's hooks run only after the user approves that exact content with `neo trust`; `required = true` in the project's `[hooks]` table makes Neo deny every tool call until the hook loads.

## Decision

We add Neo as a third native adapter under the layering of template ADR 0004, for the command policy only.

1. **Adapter**: `.agents/policy/adapter_neo.py` is template-owned, like the other adapters. It judges only `run_command`, through the same `policy.load_config` and `policy.evaluate_in_time` call as the others, resolving directories against the call's `cwd` within the workspace. It maps the policy as follows, and never answers `allow`:

   | Policy             | Neo (`pre_tool_use`, `run_command`)                     |
   | ------------------ | ------------------------------------------------------- |
   | allow (no opinion) | exit 0, no output: Neo's own permission policy decides  |
   | ask (HITL gate)    | `{"decision": "ask", "reason": ...}`                    |
   | deny               | `{"decision": "deny", "reason": "Blocked by repository policy: ..."}` |
   | adapter error      | exit 2 with the reason on stderr: Neo denies (fail closed) |

   Each deny or ask is appended to the agent records after the answer, as in the other adapters, in the main checkout of the payload's workspace, never of the command's own `cwd`.
2. **Project hook file**: `.neo/config.toml` belongs to the project. `scripts/install.sh` writes the template's copy on an install or update only when the project has none (never through a link), and never overwrites it, because Neo hashes the file for the trust grant and a project may add its own settings to it. It sets `[hooks] required = true` and one `pre_tool_use` hook, `python3 .agents/policy/adapter_neo.py`.
3. **Stated gaps**: under Neo, every call is judged as the main session's, so `read_only_agents` is not enforced and no agent posts a `REVIEW-VERDICT` line through the hook; the stop gate and the process guard do not run; nothing is enforced before `neo trust`. `README.md` (Shared Policy, Native Enforcement) states them, and the adapter's docstring repeats them.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep the adapter in Neo's repository only | Every Neo project copies it by hand, and template updates never refresh it. |
| Reuse `adapter_claude.py` under Neo | It judges only a tool named `Bash`, and its answers follow Claude Code's contract. |
| Install `.neo/config.toml` as a template-owned file | Each update would rewrite it, invalidate the `neo trust` grant, and drop project settings. |
| Ship it without `required = true` | A hook that did not load (no grant, a stale grant) would be skipped with a notice, and the session would run without the policy. |
| Enforce `read_only_agents` from another signal | Neo's payload carries nothing that names the agent; guessing would let a mislabelled call through. |

## Consequences

**Positive**:

- A Neo project gets the template's command policy, and its updates, from the installer.
- The policy stays one engine: the Neo adapter adds no rules of its own.

**Negative / Trade-offs**:

- A Neo project has no read-only Reviewer, no stop gate, and no process guard: the agent runs those checks by the written rules alone.
- A fresh clone denies every tool call until the user runs `neo trust`, and again after each edit to `.neo/config.toml` or `adapter_neo.py`.
- The grant does not cover `policy.py` or `.agents/config.json`, which the adapter reads: changes to them are reviewed as code.

## Validation

- `.agents/policy/tests/test_adapter_neo.py` covers deny, ask, allow (no output), malformed input (non-zero exit), other tools (no opinion), the evaluation budget, the records path, a FIFO at the records path, and the shipped `.neo/config.toml`.
- `tests/test_shipped_files.py` covers the installer: the adapter is installed and hashed, the hook file is written when absent and kept when present, and never written through a link.
