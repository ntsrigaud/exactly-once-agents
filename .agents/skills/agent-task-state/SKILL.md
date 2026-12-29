---
name: agent-task-state
description: >-
  Plan, checkpoint, and resume multi-phase work. Use before any change touching 3 or more
  files or involving an architectural decision (draft a plan and get user approval first),
  when resuming a task in a new session or after context compaction, when a task has more
  than 3 phases, or when an approach keeps failing and needs a circuit breaker.
---

## Why This Skill Exists

Session context is disposable: it is compacted, truncated, or lost when a session ends. Decisions that exist only in conversation history get re-litigated, and agents that lose their place re-read the codebase from scratch. This skill keeps task state in one plain-markdown file on disk and bounds how work starts and ends.

---

## 1. The Task File

Every multi-phase task has exactly one state file:

```
docs/tasks/<task-slug>.md
```

`docs/tasks/` is gitignored. Never commit task files. Durable decisions graduate to an ADR (`docs/adr/`) or the glossary (`docs/CONTEXT.md`), which are committed.

### Format

```markdown
---
task: <human-readable task name>
branch: <git branch>
updated: <ISO 8601 timestamp>
status: planning | awaiting_approval | in_progress | blocked | complete
---

## Goal
<One paragraph: what done looks like, including the mechanical success criteria.>

## Plan
- [ ] Phase 1: <scope> — verify with: `<command>`
- [ ] Phase 2: <scope> — verify with: `<command>`

## Decisions
- <Decision> — <rationale> (user-approved on <date> | ADR NNNN)

## Key Discoveries
- `<path:line>`: <fact relevant to later phases>

## Files Modified
| File | Change |
|---|---|

## Evidence
- Phase 1: `<command>` → <exit code / summary line>

## Sessions
| Agent id | Role | Model | Ticket / PR | Worktree | Started | State |
|---|---|---|---|---|---|---|

## Open Questions / Blockers
- <question for the user>

## Next Steps
1. <next concrete action>
```

### The Sessions Table

A Lead that starts other sessions (`agent-delivery` Sections 7 to 9) keeps one row per session in its sprint task file, so a new session or a compacted context knows which are alive (template ADR 0040). `Agent id` is the id the runtime gives the session (its worktree is usually named after it); `Role` is implementer, reviewer, integrator, or verifier; `Model` is the tier the session was dispatched on and why, as its brief's `Model:` line gives it (`agent-delivery` Section 8; `default` when model routing is off); `Ticket / PR` is the ticket issue and, once open, its PR; `Worktree` is the worktree path; `Started` is when it was dispatched; `State` is one of `running` (dispatched, no report yet), `handed back` (its report arrived; it may still be listed by the runtime), or `stopped` (the Lead stopped it and removed its worktree, or the worktree is gone). Add the row at dispatch and update `State` at every hand-back and stop. `scripts/agents_clean.py` reads this table to report a stale lock on the worktree of a session recorded as `handed back` or `stopped`; it finds the columns by name, so a table started before the `Model` column still reads, but keep the header as shown.

### When to Update It

- After planning, and again after the user approves the plan.
- At every phase boundary, with that phase's verification evidence.
- Before committing (what will be committed and why).
- Whenever a decision is made or a blocker appears.
- When the context window is getting full, before it is compacted.

---

## 2. Bounded Planning (Approval Gate)

Before any change that touches **3 or more files** or makes an **architectural decision**:

1. Investigate just enough to plan. Do not start editing.
2. Write the `## Goal` and `## Plan` sections, with a verification command for every phase.
3. Set `status: awaiting_approval` and present the plan to the user. Use your runtime's plan-approval mode if it has one.
4. Do not modify files until the user approves. Record the approval under `## Decisions`.
5. If implementation reveals the plan is wrong, stop, update the plan, and get approval again rather than drifting silently.

Single-file fixes and changes the user has fully specified do not need a plan file.

---

## 3. Resumption Procedure

When resuming in a new session or after compaction:
1. Read `docs/tasks/<task-slug>.md` **first**, before any source file.
2. Run `git status --short` and `git log --oneline -10` to reconcile the file with reality.
3. Resume from `## Next Steps`.
4. Read only files listed in `## Files Modified` or `## Key Discoveries` unless blocked.

---

## 4. Delegation (Optional)

If your runtime supports subagents, delegation is a tool for keeping noisy output (full test logs, broad searches) out of the main context. It is not a requirement. Delegate when a phase is self-contained and its output can be summarized; do the work inline otherwise.

When delegating:
- Give the subagent the task file path, the exact files in scope, one objective, and the expected output.
- Ask for a short summary (findings, files changed, verification result), not a transcript.
- The subagent records discoveries in the task file. Anything out of scope goes under `## Open Questions / Blockers` for the orchestrating agent to decide.
- Update the task file with the outcome before starting the next phase.

---

## 5. Evidence Over Confidence

A phase is complete only when its verification command has been **run in this session** and its output read (or cited, where the working tree state rule in `AGENTS.md` Section 3 allows):
- Tests: the configured `test_command` exits 0.
- Lint / types: the configured `lint_command` exits 0.
- Coverage: `coverage_command` meets `coverage_threshold`.
- Hygiene: `git status --short` shows only intended changes.

Record the command and result under `## Evidence`. "It should work" is not evidence. If a command cannot be run, say so explicitly and mark the phase unverified.

---

## 6. Anti-Loop Guardrails

### Retry Policy
When a command fails, read the error, find the root cause, and fix it before retrying. Never retry blindly.

### Two-Strike Circuit Breaker
If a self-initiated auxiliary command (verification script, scratch snippet, diagnostic tool) fails **twice**:
- Do not attempt a third variation.
- State: `CIRCUIT BREAKER: aborting <auxiliary path> after 2 failures.`
- Re-read the goal in the task file and continue with static analysis or the standard repository workflow (configured test/lint commands, `git status`).

If the core deliverable is blocked, write the blocker to the task file and ask the user.

### Sunk-Cost Breaker
If an approach has not converged after 2–3 iterations on the same problem, record the failed approaches and why they failed in the task file, then choose a different strategy (or start a fresh session/subagent from the task file) instead of continuing in the same context.

### Test the Premise
When the two-strike circuit breaker (`AGENTS.md` Section 4) or the sunk-cost breaker trips, the failed attempts may share an assumption that is false. Before you choose the next path, write down the premise they all relied on (a file layout, an API's behaviour, the environment, or your reading of the task) and check it directly: read the file, the signature, or the ticket again. If it is false, re-plan from what is true and record the correction under `## Key Discoveries`; if it holds, take the fallback the breaker names.

## 7. Splitting a Skill Section

A section of a split skill, a `references/<N>-<slug>.md` file, has a hard cap of 24,000 bytes and a split margin of 22,000 bytes, both in `.agents/policy/tests/test_skill_references.py`: a section over the margin fails, naming its size and this route (#1673). A section that was already over the margin when it came is held at its size in that test's `SPLIT_MARGIN_HELD` until it is split. Split a section when the next rule would take it over the margin, instead of trimming unrelated prose or moving a rule to a section the step does not load:

1. Choose whole paragraphs, list items, or tables that a step reads together, such as one procedure or the rules on one subject, so the new section has one purpose to be loaded for.
2. Append the new section to the skill's index as its next number, and keep the numbers and file names of the existing sections: only the pointers to the moved text change, and a later ticket that edits an existing section still finds its file. Name the file `references/<N>-<slug>.md`, open it with its numbered heading, and say in its index line when to read it.
3. Move the text unchanged: a split rewords and drops no rule. Change only a pointer inside the moved text that no longer resolves ("below", "item 6", or a section number for text that stayed behind), and leave one sentence where the text was that names the new section.
4. Search the shipped files, the tests, and the workflow comments for "`<skill>` Section <N>" and for the moved headings, and point each pointer to moved text at the new section. A test that reads the old file for a moved rule reads the new file.
5. The PR body maps each moved paragraph to its new home, and lists each file it changes outside the ticket's `**Owns**:` line under `## Outside Owns`.
