# 0022: The Behind Cap Counts Merged PRs, Not Commits

**Date**: 2026-10-24
**Status**: Accepted — Amends [0007](./0007-verified-agent-merges.md), [0008](./0008-delivery-modes.md)
**Amended**: 2026-12-22 (issue #1244, ticket #1622): a passed merge check of `scripts/verify_merge.py` stands for the rebase of a PR refused only for the count (see the amendment below).

## Context

Template ADR 0007 made gate `current` of `scripts/agent_merge.py` require that a PR's head contains the latest base. The 2026-10-19 amendment of template ADR 0008 relaxed it on sprint bases: with `max_behind_commits` above 0, a ticket PR may merge while behind by at most that many commits, if no file changed on both sides since its merge base.

Projects keep single-file atomic commits (`AGENTS.md` Section 8), so one ticket PR lands 5 to 20 commits on its sprint branch. Neo (template 0.17.0, Sprint 27) set the cap to 20 and found that two merged tickets exceed it: every other open PR had to be rebased and run through the serial CI queue again (15 to 30 minutes each), even when the merged work changed other files and the overlap check already reported the sides disjoint (#304). A raw commit count measures commit style, not how much changed on the base.

## Decision

Gate `current` counts, against `max_behind_commits`, the **PRs merged into the base since the PR's merge base**, not the base's commits:

- It reads the commits of the same `compare/<merge base>...<base>` call that lists the base's changed files, and walks the base's first-parent line from its tip.
- A merge commit on that line counts as one, by its SHA. The `#N` of git's default subject, `Merge pull request #N`, only names it in messages: a subject is free text, so two merge commits naming the same number still count as two.
- Any other commit on that line belongs to a squash or rebase merge: the helper asks GitHub which PRs contain it (`commits/<sha>/pulls`, once per commit) and keeps those merged into this base. Each PR counts once, however many of its commits are on the line, and apart from the merge commits: a merge subject naming that PR never absorbs it. A commit that belongs to no such PR is a direct commit and counts as one.
- The base's commit list must be complete: more than GitHub's 250-commit compare page, a count that differs from `ahead_by`, or a list without a single tip refuses with "rebase first".
- Messages read "N merged PRs behind (cap M)" and list the PRs when there are at most five.

The key keeps its name, `max_behind_commits`; its meaning changes. Everything else stays: at 0 (the default) every behind PR rebases first, with the same message; a prototype base always rebases first; the overlap refusal (a file both sides change, rename old paths included, or a `shared_paths` entry) runs first and on every merge while behind, whatever the count; gate `tip` keeps its own count of merges since the last verified push (`max_unverified_merges`) and is unchanged.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep counting commits and tell projects to raise the cap | The right cap would depend on each ticket's commit count; a cap high enough for large tickets lets many small PRs pass unrebased. |
| Apply the cap only when the paths overlap | The overlap check already refuses then. The cap would never apply, and nothing would bound how much unverified base work a disjoint merge skips. |
| A new key, such as `max_behind_prs`, next to `max_behind_commits` | Two caps for the same risk, and every project would have to migrate its configuration; the old meaning has no use left. |
| Count only merge commits | Misses squash and rebase merges, and direct commits, which would then never count. |

## Consequences

**Positive**:
- A ticket's commit count no longer forces other tickets to rebase; the cap bounds the number of merged changes a PR has not been tested with.
- Repositories that merge with merge commits need no extra API call; squash and rebase merges cost one call per first-parent commit, bounded by the 250-commit compare page.

**Negative / Trade-offs**:
- A project that set `max_behind_commits` for commits now allows that many PRs, a looser bound; the Upgrading notes tell it to review the value.
- A merge commit with an edited subject cannot be named by number; it still counts as one PR and is listed by its SHA.

## Validation

- Tests with a fake `gh`: 25 base commits from one merged PR in other files merge with a cap of 20; the same commits touching a file the PR changes are refused; three merged PRs exceed a cap of 2; squash-merged and rebase-merged PRs count once each; two merge commits with the same subject number count as two, as do a merge commit and a squash commit for the same PR; a direct commit counts as one; a cap of 0 refuses as before.
- In a project with single-file commits, open ticket PRs stop needing a rebase after each disjoint merge.

## References

- [Template ADR 0007](./0007-verified-agent-merges.md): gate `current`.
- [Template ADR 0008](./0008-delivery-modes.md), amended 2026-10-19: merges while behind, `shared_paths`, and gate `tip`.
- Issue #304.

## Amendment: A Passed Merge Check Stands for the Rebase (2026-12-22, issue #1244)

A PR over the cap had to be rebased even when its paths were disjoint from the base's: the rebase gives it a new head, a new CI run, and often a new review. `scripts/verify_merge.py` (#1621) tests the PR's merge with the base's tip instead: it dispatches `ci.yml` on the default branch with the inputs `pr` and `merge_sha`, and the gate job checks out `refs/pull/<pr>/merge`, fails on another merge than `merge_sha`, and writes one notice, `Merge check of PR #<pr>: merge <merge> of head <head> into base <base>.`

Gate `current` now accepts such a run for a PR refused only for the count: the overlap refusal, `shared_paths`, the sprint-base rule and a `max_behind_commits` above 0 apply as before. It trusts the run's own record, never the script's word or exit code, since a resumed `--run` is not tied to the PR and the default branch is compared by SHA but dispatched by name:

- It reads the newest `MERGE_CHECK_WINDOW` (20) `workflow_dispatch` runs of `ci.yml`, newest first, skipping unfinished runs and every run whose name is not `Merge check of PR #<pr> at <merge_sha>` for this PR. `ci.yml`'s `run-name` sets that name from the inputs at dispatch, before any job runs, so code checked out by a run of another PR can never make it name this one. The first named run whose gate job's annotations name this PR at its current head decides; a newer failed, cancelled, or timed-out run of that head refuses even after an older pass.
- That job must carry exactly one merge check notice, of the merge the run's name gives: the PR's own tests run in that job and could write a second one, so two, one that does not parse, or one of another merge, refuse. The step that writes it runs right after the checkout, before any step runs a file of it, which could write `$GITHUB_PATH` or `$GITHUB_ENV` and so change what the step runs.
- The run must have succeeded; the merge commit it names must have the tested base and the head as its parents (`git/commits/<merge>`); the commit whose `ci.yml` ran (the run's `head_sha`) must have the tested base's `.github` tree and the same Quality Gate keys of `.agents/config.json`; and the tested base must be on the base branch, at most `max_behind_commits` merged PRs behind its tip, counted as above.
- A PR that changes `.github/` or `.agents/config.json` takes no merge check: the dispatched run would test neither change.

Any unreadable answer refuses. Without an accepted run, the refusal keeps "rebase first", and the dry run's `next:` line names `python3 scripts/verify_merge.py <pr>` when the run is missing, cut short, or its base is too old; a failed run, a doubtful record, or a PR the check cannot test names the rebase. Gate `tip` and the verdict on the current head still apply.

Validation: tests with a fake `gh` in `.agents/policy/tests/test_agent_merge.py` (`MergeCheckTest`): a passed check of the head with the tip, or with a base two PRs behind under a cap of 2, merges; no run, a run of another PR or head, a run named for another PR or merge, a failed run, a newer cancelled one, a base three PRs behind, a diverged base, a second notice, other merge parents, another `.github` tree or gate key, and an unreadable answer refuse.
