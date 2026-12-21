---
name: agent-delivery
description: >-
  Run multi-agent delivery under the configured delivery mode: the Lead, Implementer, Reviewer,
  and Integrator roles, the reviewer loop, and waiting for human feedback on pull requests.
  Activate when delivery_mode is delegated or prototype and the user asks to implement, ship, or
  execute a plan or feature, when triaging the open issues or planning the next milestone, when
  starting or planning a sprint, when working as one of several agents on a sprint, when
  reviewing another agent's PR, and after opening any PR that a reviewer or the maintainer must
  review.
---

# Agent Delivery

This skill states how agents deliver a sprint under `.agents/config.json → "delivery_mode"`: who plans and who merges, what each role does, how a PR is reviewed and watched, how sessions start, hand back, and end, and where each rule has its one home. It is an index of its sections, as `AGENTS.md` Section 2 describes: "`agent-delivery` Section N" is the file under `references/` (relative to this skill's directory) whose name starts with `N-`.

## Sections

- Section 1, Read the Mode First: `references/1-read-the-mode-first.md`. Read before any delivery work: who plans and merges in each mode, the Lead's preflight before any implementation, the `agents-paused` stop, and bot PRs.
- Section 2, Roles: `references/2-roles.md`. Read when you take a role: what the Lead, Implementer, Reviewer, and Integrator do and never do, the project overlay per role, the sprint tip, the sprint changelog, the sprint acceptance review, and the hotfix lane.
- Section 3, The Reviewer Loop: `references/3-the-reviewer-loop.md`. Read when you start, run, or answer a review: the Lead's wait for CI, the verdict lines, findings and nits, and the review round cap.
- Section 4, Waiting for Human Feedback: `references/4-waiting-for-human-feedback.md`. Read after opening a PR that someone must review: the watcher, waiting for CI checks, checking release notes, and project review commands.
- Section 5, Flow per Mode: `references/5-flow-per-mode.md`. Read when planning or closing a sprint: the steps in `supervised`, `delegated`, and `prototype` mode, and a project without the sprint changelog PR.
- Section 6, Escalate Instead of Guessing: `references/6-escalate-instead-of-guessing.md`. Read when you are blocked or unsure: when to stop and ask the maintainer.
- Section 7, Running Tickets in Parallel (Worktrees): `references/7-running-tickets-in-parallel.md`. Read when running tickets in worktrees or a gate that may outlast the shell: one worktree per ticket, a stalled subagent, local gates in parts, a red sprint tip, and the Integrator's green tip.
- Section 8, Sessions per Unit of Work: `references/8-sessions-per-unit-of-work.md`. Read when starting, resuming, or reporting from a session: handoff briefs, fix rounds on a detached checkout, rebases, reviewed history rewrites, reviving a parked ticket, and the report contract.
- Section 9, Session Lifecycle: `references/9-session-lifecycle.md`. Read before running a gate or a wait, and before handing back: foreground gates, no kill by pattern, the hand-back, the Lead's Sessions table, and locks.
- Section 10, Rules and Their Enforcers: `references/10-rules-and-their-enforcers.md`. Read before you add, move, or drop a rule, or to learn what enforces one: each rule's one home and its enforcer, and the repeat check.
