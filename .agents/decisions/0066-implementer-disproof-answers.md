# 0066: An Implementer May Answer a Finding With a Disproof

**Date**: 2026-11-22
**Status**: Accepted

## Context

`agent-delivery` Section 3 step 3 has the Implementer fix each Reviewer finding in new commits on a `CHANGES` round. When a finding is wrong, the author still pays for a fix round or an escalation even though a command on the PR head would show it. PStack's interrogation pattern (MIT, `pstack/skills/interrogate`) lets an author answer a finding with proof that the next reviewer judges first (#766).

The Reviewer already runs gates and targeted checks itself and does not trust the author's evidence (Section 3 step 1). A disproof must keep that rule: the Implementer's pasted output is never evidence; only the Reviewer's own run on the exact head counts.

Some findings must never be argued away: security defects, data-loss risks, and anything that touches `protected_paths` stay fix-or-escalate.

## Decision

1. **Disproof path.** On a `CHANGES` round, for a blocking finding that is not security, data-loss, or protected-path, the Implementer may answer with a **disproof** instead of a code change: the exact shell command and the output it produced on the PR head, posted in the reply to the verdict with the fix round's other answers per finding. A disproof round pushes no fix commits when every open finding is answered only with disproofs; it still updates `## Changelog` when behaviour changed in an earlier round.
2. **Reviewer judges first.** On re-review, the Reviewer reads each disproof in the reply before the delta. It re-runs the disproof command itself on the PR head it checked out. The pasted output is orientation only and is never evidence. When its output matches what the disproof claims, the Reviewer withdraws the finding. When the output differs, or the command fails, the finding stands and the round counts toward `max_review_iterations`.
3. **Exclusions.** Security, data-loss, and protected-path findings stay fix-or-escalate; the Implementer never answers them with a disproof.
4. **Round cap.** A `CHANGES` verdict after a disproof round, and a disproof that fails on re-run, each count toward `max_review_iterations` like any other `CHANGES` round (Section 3 step 4).

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Treat pasted output as evidence when CI is green | Breaks the Reviewer's rule to run checks itself and lets a wrong transcript pass. |
| Disproof without counting toward the cap | Lets a wrong Reviewer stall convergence indefinitely. |
| Allow disproof on security findings | A transcript cannot replace a code fix for exploitable or data-loss defects. |

## Consequences

**Positive**:
- A wrong finding can be cleared in one re-run instead of a blind fix round.
- The Reviewer's re-run keeps the evidence rule from step 1.

**Negative / Trade-offs**:
- The Reviewer spends turns on disproof commands before the delta.
- A disproof that almost matches still fails: the author must fix or escalate.

## Validation

- `.agents/policy/tests/test_agent_definitions.py`: Section 3, `implementer.md`, `reviewer.md`, Section 10, and this record state the path, exclusions, re-run rule, and round cap.
- Section 10 names the rule and enforcer (none, prose).

## References

- Issue #766; `.agents/skills/agent-delivery/references/3-the-reviewer-loop.md`; `.claude/agents/implementer.md`; `.claude/agents/reviewer.md`.