# 0033: A Milestone Closes When Its Release Reaches the Default Branch

**Date**: 2026-10-29
**Status**: Accepted — Amends [0010](./0010-board-reconciler.md)
**Amended**: 2026-11-09 (issue #551): with one long-lived branch, the sprint PR into the default branch is the release PR (the amendment below).

## Context

Template ADR 0010 (amendments of 2026-10-17, issues #109, #126 and #139) has the board sync close an open milestone `M<nn> <Description> (vX.Y.Z)` as soon as a published release or a pushed tag `vX.Y.Z` exists, and close with it the release issue once the version-bump PR into `dev` (`Closes #<issue>`) has marked it Integrated. A downstream project (ntsrigaud/paddock, template 0.20.0) showed two gaps:

- **A tag off the default branch closed the milestone.** The project releases 0.x milestones as signed tags and pushed `v0.2.0` on a `dev` commit while `main`, the default branch, still held the baseline from before the first milestone. The sync would have closed the milestone with none of its work on `main` (#421). Nothing checked where the tagged commit was.
- **A release without a bump PR left its issue open.** The project has no version file to bump, so its release PR went from `dev` to `main` with `Refs #<release issue>` and no PR into `dev` named the issue. The release issue stayed In progress, which kept the milestone open after the tag, until the maintainer closed it by hand (#424).

A milestone tracks a release, and a release is the increment delivered on the default branch.

## Decision

Maintainer decision, M14 triage, 2026-10-29 (#421, #424).

1. **A release counts only on the default branch.** A pushed `vX.Y.Z` tag, or a published release, counts as the release of its milestone only when its commit is reachable from the repository's default branch: the REST comparison `GET /repos/{owner}/{repo}/compare/{default branch}...refs/tags/{tag}` reports `behind` or `identical`; the tag is named in full, so a branch of the same name is not compared instead. The sync reads the default branch (`defaultBranchRef`) and compares only the tags that an open milestone names, one read per release, retried on a transient failure like every other read. A tag not yet on the default branch closes no milestone and no issue; the run prints `Milestone '<title>': tagged vX.Y.Z but not yet on <default branch>`. A failed comparison, or one without a status, stops the run with an error: it never closes on a guess, nor silently skips.
2. **The release PR completes the release issue.** Once a milestone's release counts (rule 1), the milestone's release issue (the open issue whose `**Ticket branch**:` line is `chore/release-X.Y.Z` for the milestone's version, a `v` before the version accepted) is Integrated and closes with the milestone under `--close-merged` when the merged release PR from the integration branch (`dev`) into the default branch names it (`Refs #<issue>` or a closing keyword), with or without a version-bump PR into `dev`. A merged PR into the default branch from any other head, such as a hotfix, completes no issue this way, and neither does the release PR for any other issue it names: `Refs #<issue>` there may be partial work. A bump PR into `dev` with `Closes #<issue>` still marks the release issue Integrated as before.
3. **The skills state the order.** `agile-workflow` (Definition of Done for Releases, milestones, the release issue) and `git-orchestration` (the release issue) say that a milestone closes when its release reaches the default branch; that the release PR is merged first and the tag is then pushed on the verified commit, now in the default branch's history; and that a project without a version file needs no bump PR.

The rest of template ADR 0010 and its amendments stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep counting any `vX.Y.Z` tag as the release | Closes a milestone whose work is not on the default branch, as in paddock's `v0.2.0` on `dev`. |
| Always require a version-bump PR into `dev` naming the release issue | Bookkeeping for projects without a version file: a PR made only to carry `Closes #<issue>`. |
| Check reachability with the GraphQL `Ref.compare` | Equivalent, but the REST comparison resolves annotated and signed tags to their commit without extra fields, and its status values are documented. |

## Consequences

**Positive**:
- A closed milestone means its release is on the default branch.
- Projects that release by tag only, without a version file, need no extra PR and no hand closing.

**Negative / Trade-offs**:
- A tag on `dev` in 0.x no longer closes the milestone: such a project closes it after its release PR into the default branch merges (the next sync run then does it).
- One extra API call per release tag named by an open milestone, plus one for the default branch, on every run while such a milestone is open.
- Only the release PR from the integration branch completes an issue this way, and only the release issue, identified by its `chore/release-X.Y.Z` branch line: a release issue without that line, or another issue the release PR names, stays open and keeps the milestone open until a closing PR or the maintainer completes it; the run names it.

## Validation

`components/project-sync/tests/test_project_sync.py`: a tag on the default branch (`behind`, `identical`) closes the milestone; a tag not reachable (`ahead`, `diverged`) keeps it open and prints the line; only open milestones' tags are compared, with an idempotent read; a failed or statusless comparison is a `SyncError`; a release issue with only the `Refs` release PR from `dev` into the default branch is Integrated and closes once the release counts, and not before; a `Closes` bump PR into `dev` still completes it; a `Refs` PR into another branch does not; a `Refs` hotfix PR from another head into the default branch leaves its issue and the milestone open; the release PR does not complete an issue without the milestone's release branch line; the comparison names the tag as `refs/tags/vX.Y.Z`.

## References

- [Template ADR 0010](./0010-board-reconciler.md), amendments of 2026-10-17 (issues #109, #126 and #139).
- Issues #421 and #424; paddock #145 and PR #147.

## Amendment: One Long-Lived Branch (2026-11-09, issue #551)

**Context.** Rule 2 names the release PR from the integration branch (`dev`) into the default branch. Template ADR 0010, amended the same day, lets a repository without `dev` integrate sprints into its default branch. There the release PR of rule 2 cannot exist: its head and base would be the same branch.

**Decision.** Where the integration branch is the default branch, a merged sprint PR into the default branch is the release PR of rule 2: it completes the milestone's release issue when it names it (`Refs #<issue>` or a closing keyword). A merged PR into the default branch from any other head still completes no issue this way. Rule 1 is unchanged: the milestone closes only once its release tag is reachable from the default branch, so a sprint merge alone never closes a milestone.

**Consequences.** A repository with one branch closes its release issue and milestone without a release PR that cannot exist. A repository with `dev` behaves as before.
