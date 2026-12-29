---
description: The Lead's procedure under Claude Code; read before starting a role
---

# /lead: the Lead under Claude Code

The main session (the Lead) reads this file before it starts a role; no subagent loads it, so `CLAUDE.md`, which every subagent loads, keeps only what every session needs. The Lead's procedure (the dispatch, the wait for CI, the reviews, the merges, the cleanup, the Integrator) is `agent-delivery` Sections 7 to 9, 11 and 14; this file holds only what is specific to Claude Code.

## Reviews

- In the `delegated` and `prototype` delivery modes (template ADR 0008), the review a PR needs before `scripts/agent_merge.py` will merge it is a verdict posted by a `reviewer` subagent (`.claude/agents/reviewer.md`), started for a PR this session did not write. The comment ends with `REVIEW-VERDICT: APPROVE` or `REVIEW-VERDICT: CHANGES`, then `REVIEWED-HEAD: <head sha>` (`gh pr view <n> --json headRefOid`).
- Only agents in `review_agents` post a `REVIEW-VERDICT` line: the policy denies it to the main session and every other subagent, and the merge helper accepts only a verdict the policy hook recorded (template ADR 0014). Without a recorded reviewer verdict, the maintainer merges the PR by hand (`AGENTS.md` Section 5).

## Hooks and Permissions

- **PreToolUse (Edit|Write|NotebookEdit|MultiEdit)**, the file-tool hook (template ADR 0068): The main session is asked before it writes a settings or hook file (`.claude/settings.json`, `.claude/settings.local.json`, a runtime's hook file), a path with a `.git` component, or `.agents/state/`, and may write the main checkout's `.agents/policy/`, which is denied to subagents only.
- **ConfigChange** (template ADR 0068): a running session takes no hook or permission setting from a write to either settings file: a settings change applies only after a restart, and a new hook also needs approval in `/hooks`.
- **Agent records** (#584): the hooks record each deny, each ask, and each subagent's start and stops. `python3 scripts/agent_records.py --sprint <N>` summarises them; `"agent_records": false` in the config turns recording off.
- `permissions.ask` / `permissions.deny` in `.claude/settings.json` mirror the policy as a fallback: keep them consistent with `.agents/policy/policy.py`, the authority (a test enforces it). A rule a project removes on purpose goes in `permission_exemptions` (template ADR 0009).
- `"attribution": {"commit": "", "pr": ""}` turns off Claude Code's co-author trailer and PR attribution line (`AGENTS.md` Section 8). Do not re-enable it.

## Parallel Tickets in Worktrees (`agent-delivery` Section 7)

- **Roles**: the Lead starts each role with the Agent tool, in the background, from its definition `.claude/agents/<role>.md`: `implementer` (at most `max_parallel_implementers` at once), `reviewer`, and `integrator`.
- **Isolation**: all three declare `isolation: worktree`: each runs in its own `.claude/worktrees/agent-<id>`, named by the agent id the Agent tool returns. `"worktree": {"baseRef": "head"}` in `.claude/settings.json` makes those worktrees start from the Lead's current branch, the sprint branch. A worktree without changes is removed when its subagent finishes; the Lead runs `python3 scripts/agents_clean.py --apply` for the rest (sandbox on: the maintainer, `agent-delivery` Section 9, One cleanup path).
- **Session lifecycle** (`agent-delivery` Section 9, template ADR 0040): the Bash tool moves a command that runs past about 180 s to the background even with `timeout: 600000`, so each role runs its suites as its definition's Session Lifecycle says (Local gates in parts, `agent-delivery` Section 7) and repeats each Section 9 watcher in the foreground with `--timeout 170`, never with `run_in_background`. At each phase boundary the Lead stops with `TaskStop` (the agent id as `task_id`) each handed-back subagent `ListAgents` still lists. A report that arrives twice is a failed hand-back: record it, and act on it once.
- **Verifier**: when the main session runs a gate itself, `.claude/agents/verifier.md` can run it and return a short pass/fail summary, keeping long output out of the main context (optional, `AGENTS.md` Section 3).
- **Sessions per unit of work** (`agent-delivery` Section 8): a new Agent starts fresh from its definition, the brief, and the files the runtime loads for every session (`CLAUDE.md`, which imports `AGENTS.md`); no definition preloads a skill, so each role reads the skills its definition names. A resumed subagent keeps its history. Use `SendMessage` only for a short clarification within a unit, a new `Agent` for every other unit but a conflict-free rebase, which the Lead runs itself (exit 3 goes to an Implementer).
- **Model tiers** (`agent-delivery` Section 8, Match effort to the unit): the model of each tier is `model_routing.models.claude.<tier>` in `.agents/config.json`, the map's one home, and `python3 scripts/model_route.py --runtime claude` prints it on its `model:` line. A tier printed as `model: unmapped` (`frontier` in the template) has no model: a project that raises `max_tier` adds one to that config key. With `model_routing.enabled` true, pass the printed model as the Agent tool's per-call `model` parameter, which overrides the frontmatter `model`, and the printed `effort` as its `effort` parameter (omit a `default` one); this adapter is the instruction that allows it. With routing off too, the Lead may pass a smaller mapped model per call for a mechanical round (Routing off). The Agent tool takes no turn budget per call: the frontmatter `maxTurns` (implementer 200, reviewer 75, a runaway guard) stays the bound, so put a printed `turns:` in the brief.
- For a ticket too long for one subagent, start a separate session with `claude --worktree ticket-<N>.<M>` from the main checkout while it is on the sprint branch.
- In a worktree, `CLAUDE_PROJECT_DIR` still names the main checkout; the hooks read the worktree from their `cwd`. Permission approvals granted in a worktree are saved to the main checkout's `.claude/settings.local.json` and apply in every worktree.
