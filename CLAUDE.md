> This file is the Claude Code adapter. Under any other runtime, read only `AGENTS.md` and that runtime's adapter (Antigravity: `GEMINI.md`; Grok Build: `.grok/rules/grok-adapter.md`), and ignore the rest of this file.

@AGENTS.md

# Claude Code Adapter

The shared contract above (`AGENTS.md`) applies in full. This section covers only what is specific to Claude Code. Design rationale: `.agents/decisions/0004-runtime-adapter-layering.md`.

## Skills

- Claude Code loads skills from `.claude/skills/`, a **generated mirror** of `.agents/skills/`. Invoke a skill when its description matches the current step.
- Never edit `.claude/skills/` directly. Edit `.agents/skills/<name>/SKILL.md`, then run `scripts/sync-claude-skills.sh`. CI fails if the mirror drifts.

## Planning

- For changes touching 3 or more files, or architectural decisions, use Plan Mode to get approval. Then save the approved plan to `docs/tasks/<slug>.md` (format in the `agent-task-state` skill) and keep it current at each phase boundary: that file, not the conversation, is what survives `/compact` and new sessions.

## Reviews

- In the `delegated` and `prototype` delivery modes (template ADR 0008), the review a PR needs before `scripts/agent_merge.py` will merge it is a verdict posted by a `reviewer` subagent (`.claude/agents/reviewer.md`), started for a PR this session did not write. The comment ends with `REVIEW-VERDICT: APPROVE` or `REVIEW-VERDICT: CHANGES`, then `REVIEWED-HEAD: <head sha>` (`gh pr view <n> --json headRefOid`).
- Only agents in `review_agents` post a `REVIEW-VERDICT` line: the policy denies it to the main session and every other subagent, and the merge helper accepts only a verdict the policy hook recorded (template ADR 0014). A `MAINTAINER-VERDICT` line no longer counts and stays denied to every agent (template ADR 0063): without a recorded reviewer verdict, the maintainer merges the PR by hand.

## Watching Pull Requests

- Wait for review feedback with the foreground watch of `agent-delivery` Section 4 (`--timeout 170`, repeated on `timeout`); the reason is under Session lifecycle below.

## Hooks and Permissions (`.claude/settings.json`)

Each line says what a hook asks of you; how it works: `agent-delivery` Section 10 and the template ADR it cites.

- **PreToolUse (Bash)** runs `.agents/policy/adapter_claude.py`, the command policy of `AGENTS.md` Section 9:
  - A **deny** blocks the command. Do not rephrase, wrap, or split it to get around the deny, except once in the stated form its reason marks (Another repository, below). Explain the block and, if the action is still needed, ask the user to run it themselves (`! <command>`).
  - An **ask** shows the user a confirmation prompt: the human-in-the-loop gate of `AGENTS.md` Section 5.
  - A subagent in `read_only_agents` (the `reviewer` by default) runs only the command lines of the read-only allowlist (template ADR 0016), which `.claude/agents/reviewer.md`, Commands You May Run, states.
- **PreToolUse (Edit|Write|NotebookEdit|MultiEdit)**, the file-tool hook (template ADR 0068): an agent in `read_only_agents` writes no file. The main session is asked before it writes a settings or hook file (`.claude/settings.json`, `.claude/settings.local.json`, a runtime's hook file), a path with a `.git` component, or `.agents/state/`, and may write the main checkout's `.agents/policy/`, which is denied to subagents only. No subagent outside `read_only_agents` writes any of these, by file tool or shell. A ticket that owns these files: `agent-delivery` Section 7, Settings and hook tickets.
- **ConfigChange** (template ADR 0068): a running session takes no hook or permission setting from a write to either settings file: a settings change applies only after a restart, and a new hook also needs approval in `/hooks`.
- **UserPromptSubmit** (#716): when the context line `Delivery preflight: load agent-delivery Section 1 and agile-workflow Section 3 before acting.` is added to a prompt, follow it.
- **PostToolUse** runs `.agents/policy/turn_budget.py` (#952, #1251): a turn-budget warning, at each `turn_warnings` fraction of `maxTurns` (`true`: the defaults; two that round to one turn warn once), means commit and push your green work before the cap. An ignored-output notice names a gitignored file your worktree will lose: put what the Lead needs in your hand-back report or outside the repository (`agent-delivery` Section 9).
- **Another repository**: run git there with `git -C <absolute path>`, or from a session started in it, never `cd <dir> && git`. The native `cd`+`git` prompt, which guards against another directory's git hooks and stays on, and Claude Code's refusal of a compound `cd`/`git` command in a worktree, come from Claude Code, not the policy: a refusal that says how to rewrite the command may be rewritten that way, while a policy deny is never rewritten, except once in the stated form its reason marks (`agent-delivery` Section 2, A deny stops the unit; #937, #1229). An agent in its own worktree runs its commands there without `cd`, with absolute paths and plain `git`: its shell starts there.
- **Stop** and **SubagentStop** run `.agents/policy/gate_on_stop.py`: when the checkout you worked in has uncommitted changes, `lint_command` and `test_command` must pass before you finish (`stop_gate`). Fix a failure it reports, or report it to the user with the output; never claim success over a failing gate.
- On **SubagentStop** in an agent's own worktree, the same hook blocks the stop once, independently of `stop_gate`, while a process still runs in that worktree (the process guard, `.agents/policy/session_guard.py`, template ADR 0040) or while it holds ignored output the main checkout lacks (#581): end with nothing running, and hand that output back. The policy denies signal commands (`kill`, `pkill`, `killall`, `skill`, `killall5`, also through privilege runners) to every subagent.
- **Agent records** (#584): the hooks record each deny, each ask, and each subagent's start and stops. `python3 scripts/agent_records.py --sprint <N>` summarises them; `"agent_records": false` in the config turns recording off.
- `permissions.ask` / `permissions.deny` in `.claude/settings.json` mirror the policy as a fallback: keep them consistent with `.agents/policy/policy.py`, the authority (a test enforces it). A rule a project removes on purpose goes in `permission_exemptions` (template ADR 0009).
- `"attribution": {"commit": "", "pr": ""}` turns off Claude Code's co-author trailer and PR attribution line (`AGENTS.md` Section 8). Do not re-enable it, and never add those lines by hand.

## Commands and Subagents

| Command | Purpose |
|---|---|
| `/setup` | First-time project initialization (`setup` skill). |
| `/checkpoint` | Write or refresh `docs/tasks/<slug>.md` from the current session. |
| `/validate` | Run the repository validation gates and report evidence. |

- `.claude/agents/verifier.md` runs gates and returns a short pass/fail summary, which keeps long test and lint output out of the main context. Using it is optional (`AGENTS.md` Section 3).

## Parallel Tickets in Worktrees (`agent-delivery` Section 7)

The Lead's procedure (the dispatch, the wait for CI, the reviews, the merges, the cleanup, the Integrator) is `agent-delivery` Sections 7 to 9.

- **Roles**: the Lead starts each role with the Agent tool, in the background, from its definition `.claude/agents/<role>.md`: `implementer` (at most `max_parallel_implementers` at once), `reviewer`, and `integrator`.
- **Isolation**: all three declare `isolation: worktree`: each runs in its own `.claude/worktrees/agent-<id>`, named by the agent id the Agent tool returns. `"worktree": {"baseRef": "head"}` in `.claude/settings.json` makes those worktrees start from the Lead's current branch, the sprint branch, not the default branch. A worktree without changes is removed when its subagent finishes; clean up the others with `python3 scripts/agents_clean.py --apply` (`agent-delivery` Section 9, One cleanup path).
- **Agent identity** (`setup` Section 7, item 4): a subagent keeps this session's environment, so it runs its definition's identity check before its first write and stops on the maintainer's account.
- **Session lifecycle** (`agent-delivery` Section 9, template ADR 0040): the Bash tool moves a command that runs past about 180 s to the background even with `timeout: 600000`, so a subagent runs a longer gate in parts (Local gates in parts, `agent-delivery` Section 7), repeats each watcher (`scripts/pr_wait.py`, `scripts/tip_status.py`, `scripts/agent_watch.py`) in the foreground with `--timeout 170`, and never uses `run_in_background`. At each phase boundary the Lead lists the running sessions with `ListAgents` and stops every handed-back subagent still listed with `TaskStop` (the agent id as `task_id`). A report that arrives twice for the same unit is a failed hand-back: record it, and do not act on it twice.
- **Sessions per unit of work** (`agent-delivery` Section 8): a new Agent starts fresh from its definition, the brief, CLAUDE.md, and its preloaded skills; a resumed subagent keeps its history. Use `SendMessage` only for a short clarification within a unit, a new `Agent` for every other unit but a conflict-free rebase, which the Lead runs itself (exit 3 goes to an Implementer).
- **Model tiers** (`agent-delivery` Section 8, Match effort to the unit): the model of each tier is `model_routing.models.claude.<tier>` in `.agents/config.json`, the map's one home, and `python3 scripts/model_route.py --runtime claude` prints it on its `model:` line. A tier printed as `model: unmapped` (`frontier` in the template) has no model: a project that raises `max_tier` adds one to that config key. With `model_routing.enabled` true, pass the printed model as the Agent tool's per-call `model` parameter, which overrides the frontmatter `model`, and the printed `effort` as its `effort` parameter (omit a `default` one); this adapter is the instruction that allows it. With routing off too, the Lead may pass a smaller mapped model per call for a mechanical round (Routing off). The Agent tool takes no turn budget per call: the frontmatter `maxTurns` (implementer 200, reviewer 60, a runaway guard) stays the bound, so put a printed `turns:` in the brief.
- For a ticket too long for one subagent, start a separate session with `claude --worktree ticket-<N>.<M>` from the main checkout while it is on the sprint branch.
- In a worktree, `CLAUDE_PROJECT_DIR` still names the main checkout; the hooks read the worktree from their `cwd`. Permission approvals granted in a worktree are saved to the main checkout's `.claude/settings.local.json` and apply in every worktree.

## Configuration Values

Skills write configured commands as `{{TEST_COMMAND}}`, `{{LINT_COMMAND}}`, and so on. Read the real values from `.agents/config.json` (`test_command`, `lint_command`, ...). If a value is still a `{{PLACEHOLDER}}`, the project has not been set up: run `/setup`.
