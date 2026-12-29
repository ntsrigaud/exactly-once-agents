> This file is the Claude Code adapter. Under any other runtime, read only `AGENTS.md` and that runtime's adapter (Antigravity: `GEMINI.md`; Grok Build: `.grok/rules/grok-adapter.md`), and ignore the rest of this file.

@AGENTS.md

# Claude Code Adapter

The shared contract above (`AGENTS.md`) applies in full. This section covers only what is specific to Claude Code, for every session and subagent. Design rationale: `.agents/decisions/0004-runtime-adapter-layering.md`.

## Skills

- Claude Code loads skills from `.claude/skills/`, a **generated mirror** of `.agents/skills/`. Invoke a skill when its description matches the current step.
- Never edit `.claude/skills/` directly. Edit `.agents/skills/<name>/SKILL.md`, then run `scripts/sync-claude-skills.sh`. CI fails if the mirror drifts.

## Planning

- For changes touching 3 or more files, or architectural decisions, use Plan Mode to get approval. Then save the approved plan to `docs/tasks/<slug>.md` (format in the `agent-task-state` skill) and keep it current at each phase boundary: that file, not the conversation, is what survives `/compact` and new sessions.

## Watching Pull Requests

- Wait for review feedback with the foreground watch of `agent-delivery` Section 4 (`--timeout 170`, repeated on `timeout`): the Bash tool moves a command that runs past about 180 s to the background, even at its maximum timeout, 600000 ms.

## Hooks and Permissions (`.claude/settings.json`)

Each line says what a hook asks of you; how it works: `agent-delivery` Sections 10, 12 and 13 and the template ADR it cites.

- **PreToolUse (Bash)** runs `.agents/policy/adapter_claude.py`, the command policy of `AGENTS.md` Section 9:
  - A **deny** blocks the command. Do not rephrase, wrap, or split it to get around the deny, except once in the stated form its reason marks (Another repository, below). Explain the block and, if the action is still needed, ask the user to run it themselves (`! <command>`).
  - An **ask** shows the user a confirmation prompt: the human-in-the-loop gate of `AGENTS.md` Section 5.
  - A subagent in `read_only_agents` (the `reviewer` by default) runs only the command lines of the read-only allowlist (template ADR 0016), which `.claude/agents/reviewer.md`, Commands You May Run, states.
- **PreToolUse (Edit|Write|NotebookEdit|MultiEdit)**, the file-tool hook (template ADR 0068): an agent in `read_only_agents` writes no file, and no other subagent writes a settings or hook file (`.claude/settings.json`, `.claude/settings.local.json`, a runtime's hook file), a path with a `.git` component, `.agents/state/`, or the main checkout's `.agents/policy/`, by file tool or shell. A ticket that owns these files: `agent-delivery` Section 7, Settings and hook tickets.
- **UserPromptSubmit** (#716): when the context line `Delivery preflight: load agent-delivery Section 1 and agile-workflow Section 3 before acting.` is added to a prompt, follow it.
- **PostToolUse** runs `.agents/policy/turn_budget.py` (#952, #1251): a turn-budget warning, at each `turn_warnings` fraction of `maxTurns` (`true`: the defaults; two that round to one turn warn once), means commit and push your green work before the cap. An ignored-output notice names a gitignored file your worktree will lose: put what the Lead needs in your hand-back report or outside the repository (`agent-delivery` Section 9).
- **Another repository**: run git there with `git -C <absolute path>`, or from a session started in it, never `cd <dir> && git`. The native `cd`+`git` prompt, which guards against another directory's git hooks and stays on, and Claude Code's refusal of a compound `cd`/`git` command in a worktree, come from Claude Code, not the policy: a refusal that says how to rewrite the command may be rewritten that way, while a policy deny is never rewritten, except once in the stated form its reason marks (`agent-delivery` Section 2, A deny stops the unit; #937, #1229). An agent in its own worktree runs its commands there without `cd`, with absolute paths and plain `git`: its shell starts there.
- **Stop** and **SubagentStop** run `.agents/policy/gate_on_stop.py`: when the checkout you worked in has uncommitted changes, `lint_command` and `test_command` must pass before you finish (`stop_gate`). Fix a failure it reports, or report it to the user with the output; never claim success over a failing gate.
- On **SubagentStop** in an agent's own worktree, the same hook blocks the stop once, independently of `stop_gate`, while a process still runs in that worktree (the process guard, `.agents/policy/session_guard.py`, template ADR 0040) or while it holds ignored output the main checkout lacks (#581): end with nothing running, and hand that output back. The policy denies signal commands to every subagent (`AGENTS.md` Section 9).
- The **ConfigChange** hook (a settings write applies only after a restart), the agent records and the `permissions.ask` / `permissions.deny` mirror: `.claude/commands/lead.md`, Hooks and Permissions.
- **Agent identity** (`setup` Section 7, item 4): a subagent keeps this session's environment, so it runs its definition's identity check before its first write and stops on the maintainer's account.

## Commands and Subagents

| Command | Purpose |
|---|---|
| `/setup` | First-time project initialization (`setup` skill). |
| `/checkpoint` | Write or refresh `docs/tasks/<slug>.md` from the current session. |
| `/validate` | Run the repository validation gates and report evidence. |
| `/lead` | The Lead's procedure under Claude Code: reviews, the Lead's hooks, roles and worktrees. |

- Before it starts a role, the main session (the Lead) reads `.claude/commands/lead.md` (`/lead`), which no subagent needs.
- Claude Code enforces each role definition's `isolation: worktree` and `maxTurns` (the reviewer's: 75). `.claude/commands/lead.md` states how the Lead passes a role's model, effort and turn budget per call.
## Configuration Values

Skills write configured commands as `{{TEST_COMMAND}}`, `{{LINT_COMMAND}}`, and so on. Read the real values from `.agents/config.json` (`test_command`, `lint_command`, ...). If a value is still a `{{PLACEHOLDER}}`, the project has not been set up: run `/setup`.
