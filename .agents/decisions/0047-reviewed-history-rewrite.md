# 0047: A Reviewed History Rewrite Keeps the Tree and the Base

**Date**: 2026-10-31
**Status**: Accepted

## Context

A ticket PR's commits are kept when it merges, so a commit that does not build breaks bisecting. A fix round can leave such commits behind: in Neo (Sprint 35, PR #1144) a struct gained a field and two intermediate commits no longer compiled. Repairing that needs a rewrite of the reviewed history: commits reordered, split, combined, or reworded, with the code unchanged. `scripts/rebase_ticket.py` could not push it: `--resolved` requires the same number of commits with the same subjects, and a plain force-push is what the helper exists to prevent (issue #463).

A rewrite also creates a head nobody reviewed. Template ADR 0014 lets an approval cover a later head only when both carry the identical patch against the base (`scripts/lib/patch_identity.py`), and the merge helper computes that from git objects. The question was whether a rewrite needs a new trusted record to carry the approval, and what the helper must check before it pushes one.

## Decision

Maintainer decision, 2026-10-31, on #463: accepted with a narrow rule. An approval carries over to a rewritten head only when its tree is byte-identical to the reviewed head's tree, its base (merge base with the sprint branch) is unchanged, every commit passes the signing, subject, and attribution checks, and the push leases the reviewed sha.

1. **The mode.** `scripts/rebase_ticket.py <branch> --rewrite --reviewed <reviewed-remote-sha>` pushes the commit the checkout is on (the ticket branch, or a detached HEAD) with `git push --force-with-lease=<branch>:<reviewed-remote-sha>`. It rebases nothing. It cannot be combined with `--resolved`, and `--rewrite` and `--reviewed` go together.
2. **What it refuses**, before pushing, naming the cause: a branch that is not a ticket branch (hotfix lane branches named as such, template ADR 0043); a checkout on another branch, with uncommitted changes to tracked files, or with an operation in progress; `origin/<branch>` that is not the reviewed sha after the fetch (the remote moved); a merge base with `origin/<sprint branch>` that differs from the reviewed head's; a tree that differs from the reviewed head's, with the differing paths listed; a commit since the merge base that fails a check of `scripts/pr_checks.py --local` read from the same config (subject longer than `commit_subject_max`, a scope that repeats its type or is not in `git_scopes`, an AI co-author trailer or "Generated with" line, an AI author or committer identity); and, when signatures are required (the rules, or the config under `"rulesets": "unavailable"`), any commit without a good signature. The checks reuse the helper's `--resolved` code (checkout, lease, signatures) and `scripts/pr_checks.py`'s functions, so there is one definition of each.
3. **No new record carries the approval.** A tree that is byte-identical on the same merge base gives a byte-identical diff against that base, so the same verbatim patch id: the identical-patch rule of template ADR 0014 already carries the approval to the rewritten head, recomputed by `scripts/agent_merge.py` at merge time from git objects. The helper writes nothing for the merge helper to trust, and `scripts/agent_merge.py` is unchanged. What a verdict covers is unchanged too: a change against the base, not a list of commits.
4. **What the merge helper checks at merge time.** The commits a rewrite creates are judged like any other PR commits: subjects and attribution by gate 10, signatures by the branch's rules when they require them, and the checks on the new head (gate 5). The base and lease conditions bind the helper's push; at merge time, a head whose patch differs from the approved one is refused whatever produced it.
5. **When to use it.** After a review, only to repair history (each commit builds, a clearer split, a reworded subject) without changing the code. Any code change is a fix round, reviewed again. A rebase onto a moved sprint branch is a separate run without `--rewrite`; rewrite first, then rebase.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| The helper writes a rewrite record that the merge helper trusts | A new record is one more file an agent running as the same OS user could forge, and it says nothing the merge helper cannot recompute from git. |
| The merge helper also requires a PR force-push event from the approved sha | It adds a GitHub timeline read to the review gate, and proves only that the approved head was once the PR's head, which says nothing about the code: an identical patch is the same code whatever the history. |
| Carry over only heads whose tree equals the approved head's | Narrower than the existing identical-patch rule, which already accepts a rebase onto a moved base; two rules would disagree on the same head. |
| Accept any rewrite with the same number of commits | That is `--resolved`; it refuses the reorders, splits, and combined commits this mode exists for. |

## Consequences

**Positive**:
- History a reviewer or the Lead wants repaired can be pushed without the maintainer, and the approval stands.
- No new trusted state: the carry-over is the identical-patch rule the merge helper already computes.

**Negative / Trade-offs**:
- An approval also carries to another head with the same tree on the same base that was never pushed to the PR, as it already did for an identical rebase: the verdict covers the change, and every commit of the merged head is still checked. A head with no merge base with the PR's base has no patch, and is refused.
- The rewritten commits are new, so their messages were not reviewed; the PR checks judge their form, not their accuracy. The Reviewer may still read them in the next round.
- Like template ADR 0014, this is tamper-evidence against mistakes, not a security boundary: a push that bypasses the helper is caught at merge time only when it changes the patch.

## Validation

`.agents/policy/tests/test_rebase_ticket.py` (the `--rewrite` tests): an identical-tree rewrite is pushed with a lease on the reviewed sha, from the ticket branch and from a detached checkout; refusals for a differing tree (paths named), a moved remote, a changed merge base, subject, scope, attribution, and identity failures, unsigned commits when required, a dirty checkout, branches that are not ticket branches, and the usage errors. `.agents/policy/tests/test_agent_merge.py`: an approval carries over to an identical-tree rewrite and to another head with the same tree and base, and does not carry over to a rewrite whose tree differs or to a root commit with the same tree.

## References

- [Template ADR 0014](./0014-verdict-provenance.md), amendment: approvals across identical rebases.
- [Template ADR 0043](./0043-hotfix-lane-into-main.md): hotfix lane branches are never rebased.
- Issues #463, #423 (`--resolved`), #492.
