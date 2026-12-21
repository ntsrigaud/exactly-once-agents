# 0067: Implementers Push Each Green Slice Within a 200-Turn Budget

**Date**: 2026-11-27
**Status**: Proposed

## Context

The Claude Code `implementer` agent declared `maxTurns: 120`. In a downstream project, five of 13 ticket sessions stopped at that cap before opening their PR, two of them with nothing pushed (20 and 10 uncommitted files): the work existed only in the worktree and was recovered by resuming the session (#936). The brief already said "you have 120 turns, commit and push early"; the first commit came at turn 121. The transcripts counted 35 to 55 turns of exploration, 50 to 70 of implementation, and 40 to 75 for commits, gate parts and the PR: a full ticket needs about 160 to 200 turns.

Two rules made a capped session lose its work. The implementer steps put the commits, the push and the PR last, and `git-orchestration` Section 1's audit-then-commit protocol led to one batch of commits at the end. The agent sees no turn counter, so a reminder in the brief does not tell it when the end is near.

Separately, round 1 created the local ticket branch with `git switch -c` and kept it checked out in its worktree, while later rounds pushed from detached checkouts and could rewrite the branch. The local ref then went stale, no ancestor of the merged head, and `scripts/agents_clean.py` kept the worktree as "not merged" past the sprint's close (#937 item 5). The Lead's dispatch already pushes the ticket branch at the sprint tip (`scripts/sprint_sync.py --ticket`, #782), so round 1 needs no local branch.

## Decision

1. **Budget.** The implementer declares `maxTurns: 200`, and `scripts/model_route.py` gives the `implement` unit `max_turns: 200` in its defaults, so the router prints `turns: 200` when routing is on and the project's table names no other value.
2. **Push per green slice.** The Implementer commits each file once its red-green cycle passes, and pushes the ticket branch after each green slice; bisectability holds per green slice (a red test commit, then the commits that turn it green). `implementer.md` and `git-orchestration` Section 1 state it.
3. **Every round is detached.** Every Implementer round, round 1 included, works on `git switch --detach origin/<branch>` and pushes `git push origin HEAD:refs/heads/<branch>`; no step creates a local ticket branch. `scripts/rebase_ticket.py <branch>` rebases `origin/<branch>` in a temporary worktree when there is no local ref, as for a stale one an older round left, and pushes it with a lease on the remote SHA it read; a rebase that stops on a conflict is made by hand on the detached checkout and pushed with `--resolved`. A ticket worktree the Lead creates itself is detached at `origin/<branch>` too (`agent-delivery` Section 7).
4. **Finishing a capped session.** The Lead checks the worktree's status after every Implementer report. A session stopped at its cap with uncommitted or unpushed work is resumed once with a fixed checkpoint-then-finish message; a session with everything pushed is finished by a fresh session from the branch (`agent-delivery` Section 8).

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep 120 turns and stress "push early" in the brief | The downstream brief already said it; the agent cannot count its turns, and a ticket needs more than 120. |
| Remove the cap | `maxTurns` is the runaway guard; 200 covers the measured tickets with a small margin. |
| Push only once the PR is ready | A capped session then loses everything, as two of the five did. |
| Keep a local branch in round 1 only | Its ref goes stale after a detached fix round, and the janitor cannot judge the worktree (#937). |

## Consequences

**Positive**:
- A session stopped at its cap leaves its green slices on the remote; the next session starts from the branch.
- No worktree holds the ticket branch, so `agents_clean.py` judges the worktree by the remote head.

**Negative / Trade-offs**:
- A longer cap lets a runaway session spend more turns before it stops.
- More pushes per ticket; CI runs only on the PR, so this costs no extra runs before it exists.

## Validation

- `.agents/policy/tests/test_model_route.py`: the router prints `turns: 200` for `implement` from the defaults.
- `.agents/policy/tests/test_rebase_ticket.py`: with no local ref, the helper rebases `origin/<branch>` and pushes with a lease; a diverged local branch is still refused.
- `.agents/policy/tests/test_agent_definitions.py`: `maxTurns: 200`; the push-per-slice rule in `implementer.md` and `git-orchestration` Section 1; detached rounds, round 1 included; the capped-session rules in `agent-delivery` Section 8; this record in the index.

## References

- Issues #936 (items 2 to 4) and #937 (item 4); ticket #939.
- `.claude/agents/implementer.md`; `.agents/skills/git-orchestration/references/1-atomic-commit-principle.md`; `.agents/skills/agent-delivery/references/8-sessions-per-unit-of-work.md`; `scripts/model_route.py`.
