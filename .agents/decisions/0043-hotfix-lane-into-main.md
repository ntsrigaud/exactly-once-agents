# 0043: A Hotfix Lane Into `main` With an Immediate Back-Merge

**Date**: 2026-10-31
**Status**: Accepted — Amends [0003](./0003-hierarchical-branching-and-context-governance.md), [0010](./0010-board-reconciler.md)
**Amended by**: [0052](./0052-ci-publishes-the-release-on-the-merge.md)
**Amended**: 2026-11-09 (issue #612): the trigger of decision 1 is a check on the released tag, and PR Hygiene enforces it and the back-merge of decision 5 (see the amendment below).
**Amended**: 2026-11-09 (issue #613): a hotfix milestone takes no `M<nn>` (decision 6), a hotfix version may have four parts (decision 2), and the hotfix ticket carries the `Class of service` field (see the second amendment of that date below).
**Amended**: 2026-11-10 (issue #620): a hotfix is published by the pipeline of its tag, and PR Hygiene's `Pipeline Parity` row and the release dry run show the difference (see the amendment below).

## Context

The branch model of template ADR 0003 has one way into `main`: the release PR from `dev`. Every fix reaches `main` through `dev`, either in a sprint or by the pressing-issue protocol (`git-orchestration` Section 4, item 6), whose PR goes into `dev` under a patch sprint (template ADR 0010, amendment of 2026-10-17). So a production fix cannot ship without the unreleased, unverified sprint work that `dev` holds at the time.

The maintainer asked on 2026-10-29 (#441) for a lane that fixes production without a full sprint for one ticket. The review (`docs/research/hotfix-lane.md`, on the maintainer's machine) compared GitFlow's hotfix branches, trunk-based development's "branch for release", Semantic Versioning 2.0.0, Keep a Changelog 1.1.0, and Kanban's expedite class of service. They agree on three points: the release line gets only the fix; the fix must also reach the integration line at once, or the next release drops or regresses it; and expedite work has a WIP limit of one, with a review afterwards. The maintainer approved the lane with the decisions below.

## Decision

Maintainer decisions recorded on #441, 2026-10-31. They amend template ADR 0003 decision 1 (the branch model) and template ADR 0010 (the board rules).

1. **Trigger.** A hotfix is a production defect in the released version that cannot wait for the next milestone's release. The maintainer approves it as a hotfix; it is one ticket, and at most one hotfix is open at a time. An urgent fix that can ship with the next release keeps the pressing-issue protocol: a branch from `dev` and a PR into `dev`.
2. **Branch.** `hotfix/X.Y.Z+1-<slug>`, cut from the release tag `vX.Y.Z` on `main`, where `X.Y.Z+1` is the next patch version (`hotfix/0.22.1-notes-link` from `v0.22.0`). It is a fifth branch kind beside `main`, `dev`, sprint branches and ticket branches; it is not a ticket branch. The branch helpers learn the pattern in #442.
3. **PR into `main`.** The hotfix PR goes into `main` and carries, in single-file commits: the fix and its tests; the version bump; and the `## [X.Y.Z+1] - YYYY-MM-DD` section of `CHANGELOG.md`, below `## [Unreleased]`, opening with its `### Highlights` block, because every release's notes are its summary (template ADRs 0039 and 0042). The PR is the patch's release PR: its own entry (template ADR 0011 rule 3) and the release rename (rule 4) land in it together, so the section is written under its version directly. A Reviewer agent reviews it; only the maintainer merges it, as every PR into `main`.
4. **Release.** The maintainer tags the merge commit on `main` and publishes the GitHub Release. The tag message is the hotfix milestone's title (decision 6), verbatim; the Release title is `<Project> — Hotfix <summary> (vX.Y.Z+1)`, from that tag message (template ADRs 0039 and 0041). Agents give the commands and never run them.
5. **Back-merge, at once.** Right after the release, a PR from `main` into `dev` brings the fix, the bump and the `## [X.Y.Z+1]` section into `dev`, where `## [Unreleased]` stays above it. The maintainer merges it with a merge commit, so `dev` contains the tagged commit and the next release PR from `dev` neither conflicts with the fix nor drops it. Then every open sprint branch takes the fix from `dev` through a catch-up PR from `dev` into it, since the sprint-branch rulesets refuse the force push a rebase in place would need. `scripts/agent_merge.py` has no route for `dev` into a sprint branch, and hotfixes are rare and bring released code into a sprint, so the maintainer merges the catch-up PRs in every delivery mode. Each catch-up PR body carries `Refs #<back-merge issue>`, because PR Hygiene fails a body that names no issue. Each open ticket branch then rebases on its sprint branch with the rebase helper (`scripts/rebase_ticket.py`), and when the back-merge conflicts, its `chore/hotfix-X.Y.Z+1-into-dev` PR merges with a merge commit as well. The back-merge is not deferred to the next sprint.
6. **Milestone, label and view.** Each hotfix has its own milestone, `M<nn> — Hotfix <summary> (vX.Y.Z+1)`, numbered in release order like any other (template ADR 0019), which its tag closes. It holds one patch sprint (a `sprint` issue without a `**Sprint branch**:` line) with the hotfix ticket and the back-merge issue. The hotfix ticket carries the `hotfix` label, and the board has a saved "Hotfixes" view filtered on it, which lists every hotfix across releases. The board sync learns the hotfix PR and the back-merge PR in #443.
7. **Retrospective.** The next sprint review carries a note on each hotfix since the last one: why the defect escaped, and a follow-up ticket when the root cause needs one.

The rest of template ADRs 0003 and 0010 stands: agents never merge into `main` or `dev`, never push to them, and never tag or publish.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Fix through `dev` only (the pressing-issue protocol) | The fix ships only with the next `dev` → `main` release, together with every unreleased sprint change on `dev`. |
| A permanent "Hotfixes" milestone | A milestone that never closes breaks the rule that a release closes the milestone named for its version (template ADRs 0019 and 0033), and shows no progress. The `hotfix` label and the "Hotfixes" view give the grouped list instead. |
| Hotfixes in the next open milestone | Its tag `vX.Y.Z+1` would not match the milestone's version, so nothing would close the hotfix's issues on release without a special case in the sync. |
| Back-merge into `dev` at the next sprint, or only "if needed" | Until it lands, open sprints keep the defect, and a later release PR from `dev` conflicts with the fix or silently drops it where `dev` changed the same code. |
| Cherry-pick the fix from `dev` onto a release branch (trunk-based) | The fix would wait for a sprint PR into `dev` first, the delay the lane exists to remove. |

## Consequences

**Positive**:
- A production defect ships as a patch release without the unreleased work on `dev`.
- Every release, a hotfix included, has one milestone that its tag closes, one `CHANGELOG.md` section, and one Release with a summary.
- `dev` holds every released fix as soon as the hotfix is out, so the next release PR contains it.

**Negative / Trade-offs**:
- Milestone numbers include the hotfixes, so `M<nn>` counts releases, not planned feature milestones.
- The back-merge usually conflicts in `CHANGELOG.md`, where `dev`'s `## [Unreleased]` entries and `main`'s new section meet; the maintainer resolves it on a branch cut from `main`, never on `main` itself.
- Until #442 and #443 merge, the branch helpers and the board sync do not know the hotfix branch or the back-merge PR, so their checks may name them.

## Validation

`.agents/policy/tests/test_release_issue_rule.py` (`HotfixLaneRuleTest`) pins the key sentences of the lane in `git-orchestration`, `agile-workflow` and `agent-delivery`: the trigger and its limit of one, the branch from the tag, the PR into `main` merged only by the maintainer, the `## [X.Y.Z+1]` section with its Highlights block, the hotfix milestone and Release title, the immediate back-merge and the update of open sprints, and the pressing-issue protocol kept for fixes that can wait. The first hotfix release confirms the procedure end to end.

## Amendment: The Hotfix Trigger Is a Check (2026-11-09, issue #612)

Seen downstream on template 0.24.0: a release candidate on `dev` failed to build because of a `dev` commit, while the released tag on `main` was never broken. The fix still went through this lane, published a patch with no production fix in it, and changed on `main` four workflow lines that `dev` held in another form. The back-merge was not opened at once, and the next release PR from `dev` conflicted in six files, found only when the maintainer read it. Decision 1 named the trigger in a sentence, nothing asked whether the defect existed on the tag, and nothing stopped a `main` ahead of `dev` from reaching a release PR. The maintainer accepted the proposal of #612 in the M18 triage, 2026-11-09:

1. **The tag decides the lane** (amends decision 1). A defect found while verifying a release candidate is run on a checkout of the latest release tag `vX.Y.Z`. It reproduces on the tag: a production defect, the hotfix lane, once the maintainer approves it. It does not: only `dev` holds it, so the pressing-issue protocol (`git-orchestration` Section 4, item 6), a branch from `dev` and a PR into `dev` that the release PR carries with no extra version. Its ticket goes under the release milestone's patch sprint (the sprint issue holding the release issue when it has no sprint branch, else the milestone's branchless patch sprint), opened with one `gh issue create` and linked with `scripts/sprint_issues.py --apply`; it never opens a new sprint branch.
2. **The hotfix PR shows the defect on the tag** (amends decision 3). Its body has a `## Reproduces on vX.Y.Z` section, naming the release the hotfix patches (the version before the hotfix's own), with the command and its failing output on that tag in fenced blocks. PR Hygiene (`scripts/pr_checks.py`) fails a `hotfix/` PR whose body lacks the section, names another tag, or holds fewer than two lines inside closed fences (`Hotfix Reproduction` row). The check is mechanical and cannot run the command; the Reviewer runs it on a checkout of the tag, or reads the code it names there when its allowlist does not permit the command, and a defect absent from the tag is a blocking finding (`agent-delivery` Section 3).
3. **A missed back-merge fails the release PR early** (enforces decision 5). PR Hygiene fails a PR into `main` from any head but a `hotfix/` branch while `main` holds a non-merge commit the head lacks (`git log --no-merges <head>..<base>`, `Release Base` row); the message lists the commits and names the back-merge. Merge commits are not counted, because each release PR's own merge commit stays on `main` only. The check reads only the PR's base and head commits that the workflow's full-history checkout already has, so it needs no extra permission or API call.

Validation: `.agents/policy/tests/test_pr_checks.py` (`ReproductionSectionTest`, `HotfixReproductionTest`, `ReleaseBaseTest`) and `.agents/policy/tests/test_release_issue_rule.py` (`HotfixTriggerRuleTest`).

## Amendment: Hotfix Milestones Take No Number (2026-11-09, issue #613)

Seen downstream in a calendar-versioned project: the weekly release v0.26.46 held `M06`, and the hotfix v0.26.45.1 took `M07` under decision 6, so the next planned release, v0.26.47, would be `M08`, and a number no longer told which planned release it is. The price was listed under Consequences ("Milestone numbers include the hotfixes"). Planned scope and category are two axes: GitHub documents milestones as progress on a group of issues, and Projects v2 single-select fields as one category per item; Django, CPython and Kubernetes number a patch inside the line it patches, not on the counter of planned releases; calver.org appends a micro segment for an extra release in a period (`2026.9.11.1`). The maintainer accepted the proposal of #613 in the M18 triage (addendum 4), 2026-11-09:

1. **A hotfix milestone takes no number** (amends decision 6). It is titled `Hotfix vX.Y.Z+1 — <summary>`: the word `Hotfix`, the version with its `v`, an em dash with one space on each side, and a one-line summary with no trailing period. It consumes no `M<nn>`, so the next planned milestone keeps the next number, and `M<nn>` counts planned releases only. The title is the hotfix tag's message, as decision 4 says, and the Release title stays `<Project> — Hotfix <summary> (vX.Y.Z+1)`: `scripts/release_notes.py` reads `Hotfix <summary>` from the milestone, so the version is named once. The patch sprint is `Hotfix X.Y.Z+1: <summary>`, without the `(M<nn>)`. The tag still closes the milestone (template ADR 0033), so its progress view and the close-by-version rule of the board sync stay. A hotfix milestone named `M<nn> — Hotfix <summary> (vX.Y.Z+1)` before this amendment is still read and closed.
2. **Four-part versions** (amends decision 2). A project whose versions have four parts, such as calendar versioning (`v0.26.45`), takes the next micro segment for a hotfix instead of the next patch: `X.Y.Z.1` after `vX.Y.Z`, `X.Y.Z.(N+1)` after `vX.Y.Z.N` (`hotfix/0.26.45.1-<slug>`). The branch helpers (`scripts/lib/branches.py`), PR Hygiene's Hotfix Route and Hotfix Reproduction rows, `scripts/release_tag.py`, `scripts/release_notes.py`, `scripts/release_publish.py` and the board sync accept `X.Y.Z` and `X.Y.Z.N` wherever they read a release version for a milestone, a tag or a hotfix branch; the branch's form picks the scheme, and its version must follow the latest release tag in that form. A four-part version has no parent milestone: it names its own.
3. **Class of service** (amends decision 6). The hotfix ticket carries the `hotfix` label, as before, and the board's Projects v2 single-select field `Class of service` (`Standard`, `Expedite`) set to `Expedite`, so the Sprints view, the "Hotfixes" view and failure counts read a field, not milestone titles. The maintainer creates the field once, with the label and the view; the Lead sets it when it plans the hotfix (`git-orchestration` Section 4, Hotfix Lane step 1). The board sync creates and sets no field but Status: it would need the field's option ids, it would overwrite a value the maintainer set by hand, and the label already identifies the hotfix ticket to it. The "Hotfixes" view stays filtered on `label:hotfix`.

| Alternative | Reason Not Chosen |
|---|---|
| No milestone for a hotfix (the `hotfix` label, the `Class of service` field and the tag only) | Closest to the research, but it loses the per-hotfix progress view and the close-by-version rule, so the board sync would need a new way to close the hotfix's issues on release. |
| Keep `M<nn> — Hotfix <summary> (vX.Y.Z+1)` | The hotfix moves the counter of planned releases, the problem this amendment fixes. |
| `Hotfix <summary> (vX.Y.Z+1)`, the version last | Proposed in #613; the maintainer chose the version first, which reads as the release it is, and the Release title names the version once either way. |
| The board sync sets `Class of service = Expedite` | It would add a second field write to the sync, and fight a value set by hand; the Lead's plan step sets it once. |

Validation: `.agents/policy/tests/test_branches.py`, `.agents/policy/tests/test_pr_checks.py` (`HotfixRouteTest`, `ReproductionSectionTest`, `ReleaseBaseTest`), `.agents/policy/tests/test_release_tag.py` (`HotfixTitleTest`, `FourPartVersionTest`), `tests/test_release_notes.py`, `tests/test_release_publish.py`, `components/project-sync/tests/test_project_sync.py` (`HotfixMilestoneNameTest`), and `.agents/policy/tests/test_release_issue_rule.py` (`HotfixMilestoneNumberRuleTest`).

## Amendment: A Hotfix Is Published by the Pipeline of Its Tag (2026-11-10, issue #620)

Seen downstream on template 0.24.0: hotfix v0.26.45.1, cut from its release tag under decision 2, was published by the Release workflow and scripts as `main` held them at that tag, which lacked a title fix merged on `dev` four days earlier, so its Release came out with a bare `v0.26.45.1` title. A hotfix is published by the pipeline of its tag, not `dev`'s: PR Hygiene's `Pipeline Parity` row warns, never fails, on a `hotfix/` PR into `main` when `dev` changed a file in `.agents/config.json → release_pipeline_paths` (default: the Release workflow, the project's release hook, and the release scripts) since the base, naming the files and the commits, so the author ports what the hotfix needs into the hotfix PR or says in its body why not; the PR body carries the release dry run's tag message and Release title, which the Reviewer checks against the hotfix milestone (`git-orchestration` Section 4, Hotfix Lane step 3).

Validation: `.agents/policy/tests/test_pr_checks.py` (`PipelineParityTest`, `HotfixPipelineRuleTest`) and `tests/test_install_update.py` (the `release_pipeline_paths` migration).

## References

- [template ADR 0003](./0003-hierarchical-branching-and-context-governance.md), [template ADR 0010](./0010-board-reconciler.md), [template ADR 0011](./0011-sprint-changelog-ownership.md), [template ADR 0019](./0019-zero-padded-milestone-numbers.md), [template ADR 0033](./0033-release-reaches-default-branch.md), [template ADR 0039](./0039-release-title-and-summary-notes.md), [template ADR 0041](./0041-one-release-standard.md), [template ADR 0042](./0042-highlights-first-group-and-ref-link.md).
- Issue #441 (this decision), #442 (the branch helpers), #443 (the board sync).
- Vincent Driessen, "A successful Git branching model" (2010); Semantic Versioning 2.0.0; Keep a Changelog 1.1.0; David J. Anderson, "Kanban" (2010).
