# 0077: A Stated-Form Deny on a Compound Line Splits the Line

**Date**: 2026-12-24
**Status**: Accepted (2026-12-24, #1656, maintainer decisions of 2026-12-24: the rule, and its scope to compound lines during the review of PR #1797)

## Context

A deny of the command policy stops the unit (`agent-delivery` Section 2, A deny stops the unit, #1226), with one exception (#1229): when the reason ends with the stated-form note, the agent runs the command once in the form the reason names, such as the hidden `gh` body deny's `--body-file <literal absolute path>`. No template ADR recorded that exception; its home is Section 2, and the stop hook's deny-redo check (`gate_on_stop.py`, #1226, #1235) enforces it.

The exception said nothing about a compound line denied for one of its commands. On 2026-12-22, in Sprint 93 (PR #1655, ticket #1617), an Implementer's chained line of `grep`, `scripts/pr_checks.py`, `git push`, `gh pr edit 1655 --body-file <relative path>`, `git rev-parse` and `git ls-remote` was denied for its `gh` part. The agent ran the rest of the line, still chained, then the `gh pr edit` alone in the stated form. The stop hook recorded both as a `deny_redo` and blocked the stop: the check took a compound line's deny as never excused, so the permitted stated-form run and a breach looked the same in the records. In Sprint 99 an Implementer re-ran an allowed part of a denied compound line on its own, and the stop hook flagged it as a `deny_redo` too (#1721, PR #1768).

Issue #1656 named two rules: only the stated-form command may run, the rest of the line counting as denied; or the stated-form command plus each other part of the line as its own line.

## Decision

The maintainer chose the second rule (2026-12-24):

1. **What may run.** After a stated-form deny of one command of a compound line, the session may run that command once in exactly the stated form, and each other command of the line once, as a line of its own, in its exact words. The policy judges each of these lines again, so a part it denies never runs; a second deny stops the unit, as before. The hidden `gh` body reason says so when its line holds other commands, before the stated-form note.
2. **How the check tells the runs apart.** The deny-redo check splits the denied line with the policy's own split (`policy._commands`). The stated-form part is the line's one `gh` command that may post a text the policy cannot read, with no assignment or wrapper before it; the first later line that runs that `gh` command (`command_key`) is the stated-form run. Another part runs alone when a later line splits into exactly one command whose words, `git -C` directory, and leading assignments and wrappers equal those of one part of the denied line; each part counts once. Every other later line that re-runs the denied line (the same program, subcommand, and target, as the command route matches) is a `deny_redo`: the stated-form command a second time, a part still joined to another command, a part reworded, or the denied part reworded, before or after its form ran. A line with no such `gh` command, or more than one, excuses no run.
3. **The records.** The excused stated-form run is recorded as a `stated_form` record (`session_records.record_stated_form`), not as a `deny_redo`, and does not block the stop. The rule still holds only for the unit's only deny, of any tool: with a second deny, every run that re-runs a denied line counts.

4. **A single-command deny keeps the earlier rule.** The rule above covers compound lines only (maintainer decision of 2026-12-24, during the review of PR #1797). When the denied line is one `gh` command, its stated form runs once, and once that run ran, every later command is excused as before (#1229, the #1235 test that pins it stays): a later `gh pr comment` or `gh pr edit` on the same PR, such as a Reviewer's verdict post after an earlier hidden-body deny, is no `deny_redo`. That run is still recorded as `stated_form`. A file-tools form (#1321) keeps excusing the commands after it.

When another objection drops the stated-form note from the hidden `gh` body reason (#1229), the sentence of point 1 goes with it: without a form, the reason names no run.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Only the stated-form command runs; the rest of the line counts as denied | The rest of the line is often work the policy allows, such as a push of commits already made; the agent would stop the unit for commands nobody denied, and the deny reason's own "write the file in one command, then run gh in the next" invites the split anyway. |
| Excuse any later command after the stated-form run, as the single-command rule did | A rewording of the denied part, or the remainder still chained, would pass unseen; the records could not tell a breach from the permitted run. |
| Match the other parts by program, subcommand and target, not by their words | A reworded part would count as the part run alone, so a rewording of the denied part that shares a target with another part, such as a push of the same ref, would be excused. |
| Excuse each other part any number of times | The rule reads as the denied line split once; a part run again is a new command that a later deny-free session would run on its own merits, and counting it keeps the check simple to state. |

## Consequences

**Positive**:
- An agent reads from the deny reason exactly what may run next on a compound line, and the records tell a permitted stated-form run (`stated_form`) from a breach (`deny_redo`).
- A part of the line run alone in its words passes; the policy still judges it.

**Negative / Trade-offs**:
- After a compound line's stated-form run, a session that runs the same `gh` command again, such as a second edit of the same PR, gets a `deny_redo` and a blocked stop once; it reports the run to the Lead. A single-command deny does not (point 4), so the two cases differ.
- A part that needs a directory change (`cd <dir> && git ...`) cannot run alone in its exact words; the agent reports it instead of rewording it.
- `scripts/agent_records.py` counts `stated_form` records per role apart from the deny redos.

## Validation

`.agents/policy/tests/test_gate_on_stop_deny_redo.py` (the compound stated-form classes) pins the deny reason, the excused runs and their `stated_form` record, and each `deny_redo` of decision 2; its `CommandNoRedoTest` pins point 4, a Reviewer's later verdict post included; `.agents/policy/tests/test_session_records.py` pins the record writer, and `.agents/policy/tests/test_agent_records.py` the summary's count.

## References

- `agent-delivery` Section 2, A deny stops the unit (the rule's home).
- Issues #1226, #1229, #1235, #1321, #1656, #1721; PRs #1655, #1768.
- [template ADR 0014](./0014-verdict-provenance.md), whose hidden `gh` body deny names the stated form.
