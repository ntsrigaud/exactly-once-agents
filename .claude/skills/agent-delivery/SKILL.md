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

- Section 1, Read the Mode First: `references/1-read-the-mode-first.md`. Read before any delivery work: who plans and merges, the preflight, `agents-paused`, bot PRs. Skip it in a role a brief started. 3 KB.
- Section 2, Roles: `references/2-roles.md`. Read when you take a role: what each role does and never does, a deny that stops the unit, file tools, the overlay. Never skip it. 8 KB.
- Section 3, The Reviewer Loop: `references/3-the-reviewer-loop.md`. Read when you start, run, or answer a review: CI first, the verdict tables, findings, the round cap. The Integrator reads only step 1's conditions for citing CI and skips the rest. 20 KB.
- Section 4, Waiting for Human Feedback: `references/4-waiting-for-human-feedback.md`. Read after opening a PR someone must review: the watcher, CI checks, review commands. Skip it before a PR. 8 KB.
- Section 5, Flow per Mode: `references/5-flow-per-mode.md`. Read when planning or closing a sprint: the steps per mode. The Implementer and the Reviewer never need it. 2 KB.
- Section 6, Escalate Instead of Guessing: `references/6-escalate-instead-of-guessing.md`. Read when blocked or unsure. Skip it otherwise. 1 KB.
- Section 7, Running Tickets in Parallel (Worktrees): `references/7-running-tickets-in-parallel.md`. Read as the Lead running tickets. Implementers and Reviewers read only local gates in parts and, on a ticket that owns a settings or hook file, Settings and hook tickets, and skip the rest. 14 KB.
- Section 8, Sessions per Unit of Work: `references/8-sessions-per-unit-of-work.md`. Read as the Lead writing a brief, and for detached rounds, fix rounds, rebases, rewrites, the PR body, and the report contract. A role its brief started skips the rest. 19 KB.
- Section 9, Session Lifecycle: `references/9-session-lifecycle.md`. Read before a long gate, a wait, or handing back: foreground gates, no kill, the hand-back. Other roles skip the Sessions table and locks. 17 KB.
- Section 10, Rules and Their Enforcers: `references/10-rules-and-their-enforcers.md`. Read before you add, move, or drop a rule. Skip it otherwise. 11 KB.
- Section 11, Merging Ticket PRs and the Sprint Tip: `references/11-merging-and-the-sprint-tip.md`. Read before merging a ticket PR or starting the Integrator. The Implementer and the Reviewer never need it. 9 KB.
- Section 12, Hook Notices and Records: `references/12-hook-notices-and-records.md`. Read with Section 10, or to learn what a hook tells or records. Skip it otherwise. 6 KB.
- Section 13, Session Rules and Their Enforcers: `references/13-session-rules-and-their-enforcers.md`. Read with Section 10 for a session rule. Skip it otherwise. 11 KB.
- Section 14, Closing a Sprint: `references/14-closing-a-sprint.md`. Read as the Integrator, and as the Lead before it starts the Integrator: the tip, the changelog, the acceptance review, the retrospective. Other roles skip it. 10 KB.
- Section 15, The Hotfix Lane: `references/15-the-hotfix-lane.md`. Read as the Lead when a hotfix runs and as its Implementer; the Integrator skips it, since the maintainer merges the catch-up PRs. 1 KB.
- Section 16, Example Verdicts: `references/16-example-verdicts.md`. Read as the Reviewer before a verdict; others skip it. 5 KB.
