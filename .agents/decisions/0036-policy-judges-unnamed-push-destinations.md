# 0036: The Command Policy Judges Pushes That Do Not Name Their Branch

**Date**: 2026-10-29
**Status**: Accepted — Amends [0032](./0032-policy-denies-pushes-to-bot-branches.md)
**Amended by**: [0045](./0045-policy-judges-push-residuals.md)

## Context

Template ADR 0032, Decision 5, left the paths that update a branch without naming it on the command line unjudged: `git send-pack`, Contents API writes, `remote.<name>.push` configuration, a destination in a variable, and a bare `git push`. They bypassed the tag ask, the dev/main ask, and the bot-branch deny, and were tracked in issue #410.

## Decision

Lead decision, 2026-10-29, within the maintainer-approved M14 scope (#410, triage 2026-10-29).

1. **Bare push asks.** A `git push` without a destination (`git push`, `git push origin`, `HEAD`, `-u origin HEAD`, `--branches`) asks. The adapter's view of the upstream is the state before the command runs, so it can be stale: `gh pr checkout 5 && git push` would still look harmless. The ask reason tells the agent to name the branch.
2. **Other unnamed paths ask, or deny when they can reach a bot branch.** `git send-pack`, Contents API writes (with or without a `branch` field: without one the write goes to the default branch), setting `remote.<name>.push` (its value is also judged as a refspec), and a destination from a variable or a command substitution ask. One that names a bot branch is denied.
3. **Globs.** A glob destination whose literal prefix can match a tag, dev, main, or a bot branch counts as naming it. A prefix glob or broad glob (`'refs/heads/*'`, `'*:*'`, `'heads/*'`, `'feat/*:d*'`) that can reach a bot branch is denied as a bot push, for every caller. This is consistent with template ADR 0032 Decision 2: the maintainer's own pushes do not pass through the hook.
4. **Residuals still open**, tracked in a follow-up issue: `git-push` and `git-send-pack` run by their helper path, `push.default=upstream` with an upstream set by `git branch -u`, and a Contents write whose JSON `--input` names a bot branch (it asks instead of being denied).

The rest of template ADR 0032 stands; Decision 5 is replaced by this decision.

## Consequences

**Positive**:
- The unnamed paths of template ADR 0032 Decision 5 are judged; the bare-push gap from issue #410 closes.

**Negative / Trade-offs**:
- More asks: a bare push prompts. Every documented push names its branch (`git push -u origin <branch>`, `git push origin HEAD:refs/heads/<branch>`), and `scripts/rebase_ticket.py` and `scripts/agent_merge.py` push from their own process, which the hook does not judge.
- A broad glob push is denied for agents; the maintainer runs it.

## Validation

`.agents/policy/tests/test_policy.py` (`UnnamedPushDestinationTest`): every form above and its decision for the main session, the implementer, and the reviewer.

## References

- [Template ADR 0032](./0032-policy-denies-pushes-to-bot-branches.md), Decisions 2 and 5.
- Issue #410.
