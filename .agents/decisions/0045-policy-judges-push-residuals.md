# 0045: The Command Policy Judges Helper-Path Pushes, Upstreams, and Contents Input

**Date**: 2026-10-31
**Status**: Accepted — Amends [0036](./0036-policy-judges-unnamed-push-destinations.md)
**Amended by**: [0046](./0046-remote-ref-delete-gate.md)

## Context

Template ADR 0036, Decision 4, left four push paths open, tracked in issue #440: a git command run by its helper path (`git-push`, `git-send-pack`, `$(git --exec-path)/git-push`), which the push rules did not read as `git push`; an upstream set by `git branch -u`, which `push.default=upstream` makes the destination of a push that names only the branch (`git push origin feat/x` goes to the branch's upstream); a contents API write whose JSON `--input` names a bot branch, which asked instead of being denied; and a lower-case `head`, which git may read as `HEAD` on a case-insensitive filesystem.

## Decision

Lead decision, 2026-10-31, within the maintainer-approved Sprint 28 scope (#492, #440).

1. **Helper paths.** A command word whose basename is `git-<subcommand>` is judged as `git <subcommand>`, for every subcommand: git runs the subcommand as that program, so the program run by its path does the same. The push, send-pack, tag, merge, staging, and configuration rules therefore judge `git-push`, `git-send-pack`, `git-tag`, `git-merge`, `git-add`, and `git-config` as they judge the `git` forms. A read-only agent's allowlist still denies the helper-path form.
2. **Upstreams are judged as push destinations.** Setting a branch's upstream is judged as a push to it: `git branch -u` and `--set-upstream-to` (abbreviated or attached), `--track`/`-t` on `git branch`, `git checkout`, and `git switch` (each word that is not an option counts, the start point among them), and `branch.<name>.merge` set by any form that sets a key. The value and, after its first `/`, the branch it names on a remote (`origin/main`, `refs/remotes/origin/main`) are judged: one naming dev or main asks, one naming a tag asks, and one naming a bot branch is denied. An upstream the policy cannot read asks. `git push -u` was already judged by its destination.
3. **push.default.** Setting `push.default` to `upstream` or `tracking` (any case), or to a value the policy cannot read, asks. Other values keep their decision.
4. **Contents input.** A contents API write whose JSON `--input` the policy reads and that has a `branch` value naming a bot branch (with or without `heads/` or `refs/heads/`) is denied as a bot push (template ADR 0031). An input the policy cannot read stays denied as a hidden post (template ADR 0014); any other input keeps the contents write ask.
5. **Lower-case head.** A destination that is `HEAD` in any case (`head`, `Head`) is judged like `HEAD`: without a colon it asks as an unnamed destination.
6. **Residual.** A start point without `--track` sets an upstream only when `branch.autoSetupMerge` does (by default, for a remote-tracking start point), which the policy does not see; judging every such start point would ask on documented forms such as the hotfix back-merge branch (`git switch -c chore/hotfix-<v>-into-dev origin/main`). Such an upstream reaches a push only with `push.default=upstream`, which Decision 3 asks for when an agent sets it; a value the maintainer set in their own configuration stays outside the hook.

The rest of template ADR 0036 stands; Decision 4 is replaced by this decision.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Rewrite only `git-push` and `git-send-pack` | The other helper-path commands passed the tag, merge, staging, and configuration rules the same way. |
| Ask on every upstream setting | Most upstreams name the agent's own branch; asking on them adds prompts with nothing to approve. |
| Judge start points without `--track` | Asks on the documented hotfix procedure; the risk needs `push.default=upstream`, which Decision 3 covers when an agent sets it. |
| Ask instead of deny for a bot branch in `--input` | Agents never push to a bot's branch (template ADR 0032); the other contents forms naming one are denied. |

## Consequences

**Positive**:
- The residual paths of template ADR 0036 Decision 4 are judged, and the helper-path form no longer passes the other git gates.

**Negative / Trade-offs**:
- `git branch -u origin/main` and `--track origin/main` ask, and a local upstream such as `feat/main` asks too, read as `main` on a remote `feat`, since the policy does not know which remotes exist.
- The asks for upstreams give the push rules' reasons ("Pushing to dev or main ..."), the destination the upstream would make a push reach.

## Validation

`.agents/policy/tests/test_policy.py` (`PushResidualsTest`): each form above and its decision for the main session and the implementer, the reviewer denied every form, forms that keep their decision, and the bot forms with the bot rule off. A differential run of every command string in the policy tests against the base policy changes only these forms.

## References

- [Template ADR 0036](./0036-policy-judges-unnamed-push-destinations.md), Decision 4.
- [Template ADR 0032](./0032-policy-denies-pushes-to-bot-branches.md), [template ADR 0031](./0031-bot-authors-skip-the-issue-reference.md).
- Issues #440, #492.
