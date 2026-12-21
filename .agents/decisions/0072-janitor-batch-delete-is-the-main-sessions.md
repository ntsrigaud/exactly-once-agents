# 0072: The Janitor's Batch Delete Is the Main Session's

**Date**: 2026-12-16
**Status**: Accepted — Amends [0046](./0046-remote-ref-delete-gate.md)
**Amended by**: [0073](./0073-sprint-merge-confirms-its-branch-deletes.md)

## Context

Maintainer-approved on 2026-12-16 (#1317, AC14). Template ADR 0046 made every push that deletes a remote ref a human-in-the-loop gate: it asks the main session and every agent that may push, so a subagent's `git push --delete` asks, the hook seeing that one push and the prompt naming the one ref it deletes.

Merged ticket heads then piled up on origin under `remote_cleanup: sprint_batch`: the cleanup listing only printed one batched `git push origin --delete` line, which fails whole when one head is already gone and deletes a head that moved after the listing, and no step in the flow asked anyone to run it (#1317). PR #1474 added `scripts/agents_clean.py --remote --delete [--sprint <issue>]`, which judges the merged heads as `--remote` does and deletes each with its own push, leased on its judged sha. That script deletes a batch of remote refs from inside one process, where no hook sees each push, so the ask that template ADR 0046 gives a subagent's single push does not fit it.

## Decision

1. **The gate.** The command policy treats `agents_clean.py --remote --delete` as a remote ref delete: it asks the main session, so the confirmation prompt is the maintainer's approval of exactly that batch, and it denies the command to every subagent (the Implementer, the Integrator, the Reviewer, and any other). The `.claude/settings.json → permissions.ask` mirror lists its prefix forms. A script word or option the policy cannot read fails closed the same way, as the policy's reading of `agent_records.py --record-stop` does (#1131).
2. **Stricter than template ADR 0046 for a subagent.** A subagent's `git push --delete` still asks. The script is denied to a subagent because its prompt could not show the maintainer what each delete in the batch removes; only the main session, whose prompt the maintainer answers for the whole batch, runs it.
3. **Where it runs.** Under `sprint_batch`, the Lead runs `python3 scripts/agents_clean.py --remote --delete --sprint <sprint issue>` at the phase boundary after the maintainer merges the sprint PR (`agent-delivery` Section 7, item 6, and Section 9, One cleanup path), and `scripts/sprint_preflight.py` warns, naming that command, while merged heads of an earlier sprint remain on origin.

The rest of template ADR 0046 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Let a subagent's run of the script ask, as its `git push --delete` does | No hook sees each push inside the script, so the prompt cannot name what each delete removes. |
| Keep only the printed batched command | It fails whole on one head already gone, deletes a head that moved, and no step asks anyone to run it (#1317). |
| Record the change as an amendment section inside template ADR 0046 | `adr-management` Section 4 (Immutability): a change to an accepted decision is a new amending ADR. |

## Consequences

**Positive**:
- Merged ticket heads are deleted by one confirmed action that skips a head already gone and keeps a head that moved.
- The maintainer confirms each batch once, at the main session's prompt.

**Negative / Trade-offs**:
- Only the main session can run the delete: a Lead that runs as a subagent must hand it to the main session or the maintainer.

## Validation

`.agents/policy/tests/test_policy.py` (`AgentsCleanRemoteDeleteTest`) and `.agents/policy/tests/test_agents_clean.py` (the leased deletes), from PR #1474; `.agents/policy/tests/test_sprint_preflight.py` (the warning).

## References

- [template ADR 0046](./0046-remote-ref-delete-gate.md), [template ADR 0008](./0008-delivery-modes.md).
- Issue #1317; PRs #1474 and #1476.
