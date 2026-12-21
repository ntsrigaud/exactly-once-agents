# 0032: The Command Policy Denies Agent Pushes to Bot Branches

**Date**: 2026-10-26
**Status**: Accepted — Amends [0031](./0031-bot-authors-skip-the-issue-reference.md)
**Amended by**: [0036](./0036-policy-judges-unnamed-push-destinations.md)

## Context

Template ADR 0031, Decision 3, says agents never merge or edit bot PRs, and its Residual risk calls that guidance, with a policy rule tracked in issue #404. An agent that pushes to a bot's branch changes a PR the maintainer handles as maintenance, and a force-push or delete can discard the bot's work.

## Decision

Lead decision, 2026-10-26, within the maintainer-approved Sprint 23 scope (#407).

1. **The command policy denies agent pushes to bot branches.** A `git push` that names a destination starting with a prefix in `.agents/config.json → bot_branch_prefixes` is denied: a push, a force-push, or a delete, with the destination written as `<prefix>...`, `heads/<prefix>...`, or `refs/heads/<prefix>...`, after a refspec's colon or as a refspec without one.
2. **Every caller.** Every command the hook sees comes from an agent, the main session included, so the rule denies every caller. The maintainer's own pushes do not pass through the hook.
3. **Not exemptable.** The rule is not in `EXEMPTABLE`: a project's `exempt` cannot lift it.
4. **Configuration.** The default is `["dependabot/", "renovate/"]`. A valid list replaces the default; `[]` turns the rule off. A malformed value fails closed to the defaults, keeping every valid entry of a list.
5. **Residual paths.** A push that does not name its branch on the command line is not judged: `git send-pack`, the Contents API with `branch=`, `remote.<name>.push` configuration, a destination in a variable, and a bare `git push` (for example after `gh pr checkout`). These are tracked in issue #410; the dev/main gate shares them.

The rest of template ADR 0031 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep the rule as guidance | An agent following a bot PR's text could still push to it. |
| Ask instead of deny | Agents never edit bot PRs, so there is nothing for the user to approve. |
| Judge bare pushes by the checkout's upstream | Needs the adapter to pass branch state; tracked in #410. |

## Consequences

**Positive**:
- An agent cannot push to, force, or delete a bot's branch through a push that names it.

**Negative / Trade-offs**:
- The paths in Decision 5 stay open until #410.
- A project branch that starts with a listed prefix cannot be pushed by an agent; the project changes `bot_branch_prefixes`, a protected file.

## Validation

`.agents/policy/tests/test_policy.py` (`BotBranchPushTest`): every push form, wrapper, and caller is denied naming template ADR 0031; other pushes keep their decision; configured, empty, and malformed lists; a project cannot exempt the rule; with the rule off, the policy decides as before. `tests/test_install.py`: the installer adds the default.

## References

- [Template ADR 0031](./0031-bot-authors-skip-the-issue-reference.md), Decision 3 and Residual risk.
- Issues #404, #407, #410.
