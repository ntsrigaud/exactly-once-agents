# 0010: Project Board Sync as a Reconciler

**Date**: 2026-10-05
**Status**: Accepted (supersedes the event model of [0006](./0006-optional-project-board-sync.md); keeps its packaging and security model)
**Amended by**: [0017](./0017-unworked-tickets-return-to-backlog.md), [0018](./0018-refs-pr-keeps-ticket-integrated.md), [0019](./0019-zero-padded-milestone-numbers.md), [0031](./0031-bot-authors-skip-the-issue-reference.md), [0033](./0033-release-reaches-default-branch.md), [0043](./0043-hotfix-lane-into-main.md), [0060](./0060-board-sync-adopts-orphan-prs.md)
**Amended**: 2026-10-06 (issue #30): sprints of a prototype (`proto/<name>`) are integrated and closed too (the amendment below). 2026-10-17 (issue #109): issues in an open milestone outside any sprint are tracked, and a release closes its milestone's Integrated issues (the second amendment below). 2026-10-17 (issue #115): patch sprints, an issue for every PR, and milestones named version first (the third amendment below). 2026-10-17 (issues #126 and #139): milestones named `M<n> <Description> (vX.Y.Z)`, and the release issue, only with the maintainer's approval, as the last ticket of the sprint that closes the milestone (the fourth amendment below). 2026-11-09 (issue #616): the sync links tickets under their sprint (the next-to-last amendment below). 2026-11-09 (issue #551): the integration branch is configured, or the default branch (the last amendment below).

## Context

Template ADR 0006 shipped the optional Project Sync component as an event planner: each branch, pull request, or release event planned the status moves that event implied. In use, the board drifted while every run reported success:

- **Neo Sprint 13**: tickets #282, #270 and #294 stayed In progress after their PRs merged into the sprint branch. Most runs logged "No board changes", because a ticket that takes several PRs used `Refs #N`, or no keyword at all, and the planner read only closing keywords.
- **The lettered-sprint miss**: sprint branches such as `feat/sprint-2b-...` did not match the sprint pattern, so their events were ignored (fixed in #42). Fixing the pattern did not fix the board: nothing re-derived the statuses those events had missed.
- Any other missed or misread event (a run before `PROJECT_TOKEN` existed, a renamed branch) is never caught up, for the same reason.
- astro-foundation-core never got a `PROJECT_TOKEN` and wrote its own `scripts/board_status.py`. It derives each status from GitHub state, is idempotent, and runs from an agent session with the agent's `gh` login. This decision adopts that approach for the component.

## Decision

`project_sync.py` becomes a **reconciler**: every run reads the repository and the board, derives the Status each item should have, and changes only what differs.

1. **State, not events.** A pure function derives each status from sprint issues (label `sprint`), their sub-issues, the PRs that close or reference them, and the branches on the remote:
   - A ticket's PRs are those that name it with `Closes/Fixes/Resolves #N` or `Refs #N`, or whose head is the branch on its `**Ticket branch**:` line. Sprint PRs (head `feat/sprint-<N>[letter]-...`) list their tickets with closing keywords but are not ticket PRs. Sub-issues from another repository are skipped: tickets are keyed by number, and another repository's `#N` must never be moved or closed as this one's.
   - A closing PR names the ticket with a closing keyword, or comes from its ticket branch without saying `Refs #N`. A `Refs #N` PR is partial even from the ticket branch, so a ticket may reuse its branch for several PRs.
   - A ticket is In review if one of its PRs is open and not a draft; otherwise Integrated if a closing PR has merged; otherwise In progress if it has a draft PR, a merged `Refs` PR, or a pushed branch; otherwise Ready. Closed is Done, and the `proposed` label is Backlog.
   - A sprint whose PR into `dev` has merged is closed, its open tickets first. Sprints merged into a prototype base follow the amendment below.
   - Only sprints, their tickets, issues in open milestones (second amendment), and pull requests on the board are touched; other items keep their manual status. Open ones missing from the board are added.
2. **Batched reads.** Project items, PRs, branches, milestones, and releases are read in pages through GraphQL, with no per-item calls.
3. **Dry run by default.** The script prints one line per change and writes only with `--apply`. Locally both tokens come from `gh auth token`, which needs the `project` scope. The board is `github_project_number` in `.agents/config.json`; `--project` and `--owner` override it and the owner, for a repository without that key.
4. **The closing gate.** Only `--close-merged` closes issues and milestones, and only the workflow passes it. A local run prints the `gh issue close` commands instead, so closing from an agent session still goes through the command policy's confirmation.
5. **The workflow is a trigger.** `project-sync.yml` keeps its events, adds `edited` PRs, an hourly schedule, and manual dispatch, and runs the reconciler with `--apply --close-merged` in one concurrency group (`project-sync`).
6. **Security model unchanged** (template ADR 0006, decision 3): `pull_request_target` with a sparse checkout of `.github/scripts` and `.agents/config.json` from the default branch, `persist-credentials: false`, SHA-pinned actions, closing with `GITHUB_TOKEN`, and `PROJECT_TOKEN` only for the Projects API. Permissions add `pull-requests: read`, because PRs are now read through the API rather than from the event payload. Without `PROJECT_TOKEN` in the workflow the board is not changed (a warning is printed) and closing still works.

## Amended (2026-10-06): Prototype Branches

In `prototype` mode (template ADR 0008) sprint PRs target `proto/<name>`, and the prototype reaches `dev` in one PR whose head is `proto/<name>`, not a sprint branch. Before this amendment a sprint merged into a prototype stayed In review, and merging the prototype into `dev` closed nothing.

- **The sprint PR** is the one from the sprint branch into `dev` or into a `proto/<name>` branch: one merged into `dev` first, then one merged into a prototype, else an open one.
- **Open**: an open sprint PR into `proto/<name>` makes the sprint In review (a draft: In progress), as for `dev`.
- **Merged into the prototype**: the sprint is Integrated and stays open. Its tickets keep the ticket rules.
- **Prototype merged into `dev`**: once a PR from `proto/<name>` into `dev` has merged, every open sprint whose PR merged into that `proto/<name>` before that PR merged (or at the same time) is closed, its open tickets first, with a comment naming the earliest such PR, the one that carried the sprint into `dev`. A sprint merged into `proto/<name>` after its last merge into `dev` stays Integrated until the next one. Merge times are GitHub's `mergedAt`; when one needed to decide is missing, the sprint stays open and the run prints why. A sprint merged into another prototype is not touched. The closing gate (decision 4) is unchanged: only `--close-merged` closes; otherwise the shell-safe `gh issue close` commands are printed.
- **A prototype PR is not a ticket PR**: like a sprint PR, a PR whose head is `proto/<name>` may list sprints and tickets with closing keywords without moving them.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep the event planner and also read `Refs #N` | Fixes Neo Sprint 13 but not the next missed event; nothing would catch up. |
| A periodic reconciler next to the event planner | Two code paths that can disagree about the same item. |
| Projects' built-in workflows only | They cannot read sub-issues, sprint branches, or `Refs` PRs, and cannot close tickets after a merge into a non-default branch. |
| Let local `--apply` close issues | Closing a sprint ticket is a human-in-the-loop gate (`AGENTS.md` Section 5); a direct API call would bypass the command policy. |

## Consequences

**Positive**:
- The board converges on GitHub state: a missed or misread event is corrected by the next run (at the latest the hourly schedule), and rerunning changes nothing.
- Agents can check and fix the board from their session without a `PROJECT_TOKEN` secret.
- Multi-PR tickets are tracked: earlier PRs use `Refs #N`, the last uses `Closes #N`.

**Negative / Trade-offs**:
- Each run reads every sprint issue, PR, and branch: more API calls than one event, still a handful of paged queries.
- A manual status on a sprint or ticket is overwritten by the derived one on the next run.
- The scheduled run spends Actions minutes every hour.

## Validation

- `python3 -m unittest discover -s components/project-sync/tests` covers each status rule, the plan against a board, the closing gate, the entry point without `PROJECT_TOKEN`, and the GraphQL paging, all with fakes, and a prototype's lifecycle: open, merged into `proto/<name>`, `proto/<name>` merged into `dev`, the sprint closed; and the merge order: a sprint merged into `proto/<name>` after its merge into `dev` waits for the next one.
- A dry run against a real repository prints its drift; a second `--apply` run prints nothing.

## References

- [ADR 0006](./0006-optional-project-board-sync.md): the component's packaging and security model.
- [ADR 0008](./0008-delivery-modes.md): who merges and who closes.
- `agile-workflow` skill, Board Status Flow.
- Issues #45 (this change), #42 (lettered sprint branches), #30 (prototype bases, the amendment).
- astro-foundation-core `scripts/board_status.py` (downstream project), the source of this approach.

## Amendment: Work Outside a Sprint (2026-10-17, issue #109)

**Context.** Work done by the pressing-issue protocol (`git-orchestration` Section 4) is a PR from a `<type>/<slug>` branch into `dev`, for an issue that belongs to no sprint, such as a patch release. The reconciler never touched those issues, so they kept whatever status was set by hand, and a milestone's progress on the board did not show them. The template's own v3.6.1 patch (#107, PR #108) sat in Backlog with its PR in review.

**Decision.**
1. An issue in an open milestone that is neither a sprint nor a sprint's ticket is planned by the ticket rules: a draft or pushed work is In progress, an open closing PR In review, a closing PR merged into `dev` Integrated, closed Done, `proposed` Backlog; with no work yet it is Ready. It is added to the board when missing. Sprints and tickets in the milestone keep their own rules, and an issue in no milestone keeps its manual status.
2. A published release `vX.Y.Z` closes its milestone together with that milestone's Integrated issues (merged into `dev`, so shipped), with the comment `Completed: released in vX.Y.Z.` Tickets closed by their sprint in the same run do not count. While any other issue in the milestone is still open, the milestone stays open and the run names the issues.
3. Closing still needs `--close-merged` (the workflow); a local run prints the commands.

**Consequences.** A project plans work outside sprints by putting its issue in a milestone, and milestone progress on the board is complete. On `--update`, a project's hand-set statuses on such issues are replaced by derived ones. A milestone released with unfinished work stays open until that work is closed or moved, where before it was closed regardless.

## Amendment: Patch Sprints and Version-First Milestones (2026-10-17, issue #115)

**Context.** The board's Sprints view lists `sprint` issues grouped by milestone. Work planned as standalone milestone issues (the amendment above) never appears there, and neither does a PR without an issue; the template's v3.6.0 and v3.6.1 were invisible in that view. Milestones named `<description> (vX.Y.Z)` also sort by description rather than release.

**Decision.**
1. Every PR has its own issue under a sprint issue in its milestone; PR Hygiene fails a body that names no issue (`Closes #N` or `Refs #N`).
2. A release made without a sprint branch has a **patch sprint**: a `sprint` issue with no `**Sprint branch**:` line, whose tickets' PRs go into `dev`. Its Status follows its tickets: Integrated when every ticket is Integrated or Done, In progress once any ticket is past Ready, Ready with tickets, Backlog without.
3. A published release closes a patch sprint in its milestone after the sprint's Integrated tickets, even those outside the milestone, with the milestone's comment. A sprint with a branch is still closed only by its sprint PR.
4. Milestones are named `vX.Y.Z: <description>`. The reconciler reads the version at the start of the title, or as before at the end in parentheses. (Replaced by the fourth amendment below.)

**Consequences.** Every release, patch or sprint, appears in the Sprints view in version order. A sprint issue that lacked its branch line by mistake is now treated as a patch sprint. Projects whose PRs name no issue, including bot PRs, fail PR Hygiene until their bodies name one.

## Amendment: M-Numbered Milestones and Release Issues in Sprints (2026-10-17, issues #126 and #139)

**Context.** Two rules from template 3.6.1 and 3.7.0 did not hold up in use.

- The version-first name of the amendment above (`vX.Y.Z: <description>`) puts the version before what the milestone is about, and the title says nothing of how many milestones came before. A downstream project's convention reads better: `M<n> <Description> (vX.Y.Z)`, for example `M6 Extensions and 1.0 (v1.0.0)`.
- Issue #133 (PR #134) put the release issue of a sprint with a branch outside any sprint, because merging the sprint PR closes every open ticket. The maintainer wants each release issue under its sprint, as the sprint's last ticket, so the Sprints view shows the release with its sprint (release 3.7.0, #137, under Sprint 6, #125). Linked under the closed sprint after that merge, though, the release issue was a ticket of a closed sprint: the board sync marked it Integrated when the bump PR merged, but a published release closed neither it nor its milestone, which stayed open naming the issue.

**Decision.**
1. Milestones are named `M<n> <Description> (vX.Y.Z)`: `n` numbers milestones in release order, and the parentheses hold only the version of the release that closes the milestone. This replaces decision 4 of the amendment above. The reconciler names, in its output, each open milestone whose title does not match `^M\d+ .+ \(v\d+\.\d+\.\d+\)$`, as a warning: it is not a failure and changes nothing. A release still finds its milestone by the `(vX.Y.Z)` suffix, and the version-first form stays readable for projects that adopted it in template 3.6.1.
2. The release issue exists only when the maintainer approves releasing the milestone, and it is the last ticket of the sprint that closes the milestone (clarified by the maintainer on 2026-10-18: only with the maintainer's approval, in the sprint that closes the milestone). After a sprint with a branch, it is created and linked under the sprint once the sprint PR has merged. This replaces the rule of #133 that kept it outside a sprint.
3. A published release closes, with its milestone, the Integrated open tickets of closed sprints in that milestone (the release issue) whose work is in `dev`, with the release comment, before the milestone. Its work is in `dev` when a PR closing the ticket merged into `dev` (the version-bump PR), when the sprint PR merged into `dev`, or when the sprint PR merged into `proto/<name>` before that branch merged into `dev`. Any other open ticket of a closed sprint keeps the milestone open and is named: one not Integrated, or one of a sprint closed without reaching `dev` (abandoned with its sprint PR closed unmerged, or a prototype sprint closed by hand before its prototype merged). Closing keywords still act only in PRs into the default branch: the board sync marks the release issue Integrated when the version-bump PR merges into `dev`, and the published release closes it.

**Consequences.** Each release issue shows in the Sprints view under its sprint, and the release closes it with the milestone. Projects rename their open milestones to the `M<n>` form; until they do, every run names them, and releases still close them. A ticket left open in a closed sprint whose work reached `dev` (through a PR into `dev` naming it, or through its merged sprint or prototype) is now closed by the release of its milestone instead of keeping that milestone open. A ticket of a sprint that never reached `dev` reads Integrated once its PR merged into the sprint branch, but the release does not close it: it keeps the milestone open until the maintainer closes or moves it. A sprint PR that `dev` later reverted is not detected, for the release rule as for closing the sprint: the maintainer closes or moves such a ticket by hand.

## Amendment: The Board Sync Links Tickets Under Their Sprint (2026-11-09, issue #616)

**Context.** The sync read sub-issue links and never wrote them, so a ticket created by hand, or by a PR for work outside the sprint plan, stayed unparented until someone ran `scripts/sprint_issues.py`, and the board showed it under no sprint. The maintainer accepted issue #616 in the M18 triage (2026-11-09).

**Decision.**
1. Each open PR is resolved to its ticket: a closing keyword or `Refs #N` in the body, the `**Ticket branch**:` line of an issue, an earlier PR with the same head SHA, or `Replaces #N`.
2. With `--apply`, a ticket in an open milestone that has no parent is linked under that milestone's single open sprint issue, and the run prints each link. When two or more sprints are open, it names the candidates and writes nothing. A numbered ticket (`N.M`) goes only under the sprint with its own number, a `<type>/<slug>` ticket only under a patch sprint, and never the release issue, so a ticket that template ADR 0017 sent to the backlog is not relinked.
3. The run prints a `Duplicates:` section for tickets that look alike and creates nothing. The sync never creates an issue, and `scripts/sprint_issues.py` stays the manual path.

This extends decision 1 and the amendments above, which describe the sync as reading sub-issue links only. The original text is unchanged.

**Consequences.** A ticket appears under its sprint without a manual step, and the board's Sprints view is complete sooner. A run without `--apply` writes nothing, so it prints the links it would make. A milestone with several open sprints still needs a manual link, which is the safe choice when the right parent is ambiguous.

## Amendment: The Integration Branch Is Configured, or the Default Branch (2026-11-09, issue #551)

**Context.** The sync named `dev` as the only branch a sprint PR integrates into, and the workflow's PR trigger listed `dev` and `feat/sprint-*`. A repository with `main` and no `dev`, which merged its sprint PR straight into `main`, never had the sprint recognised: with the sprint branch deleted, the run moved the sprint back to Ready (`#7: In progress -> Ready`) and closed nothing, even with `--close-merged`. GitHub did not close the tickets either: their PRs target the sprint branch, so it ignores `Closes #N` there.

**Decision.**
1. Every rule above that names `dev` as the branch a sprint, ticket, or prototype PR integrates into reads the integration branch: `integration_branch` in `.agents/config.json`, `dev` when the key or the file is absent, or the key is `null` or empty. A value that is not a plain branch name (no space, quote, glob character, `..`, or leading `-`) stops the run with an error.
2. When the key is absent (or `null` or empty) and the repository has no `dev`, the default branch stands in for it, and the run says so. A key that names a branch the repository does not have stops the run with an error naming the key and the branch: a typo such as `devlop` must not switch the sync to one-branch mode, where the release PR from `dev` stops completing the release issue and a sprint PR into `main` closes its sprint. Where the integration branch is the default branch, whether by that fallback or by name (a repository whose default branch is `dev`), the sprint PR into the default branch both integrates and releases: it completes the release issue it names (`Refs #N` or a closing keyword), as the release PR from `dev` does under template ADR 0033, whose other rule is unchanged: a milestone still closes only once its release tag is on the default branch.
3. A merged sprint PR into any other branch, neither the integration branch nor `proto/<name>`, closes nothing: the sprint keeps its board status, and the run names the PR and the key to set. Only a ticket a merged PR resolves still closes with its sprint, and the others still return to the backlog (template ADR 0017).
4. A workflow trigger cannot read the config, so `scripts/install.sh` writes `integration_branch` into the PR trigger's `branches` filter on install and on every update, and its update reports the key as a new setting of projects with the sync, asked without a default: Enter, or a non-interactive update, stores `null`, which the sync and the filter read as absent, so an update never gives a repository without `dev` a branch it lacks. The fallback of point 2 is not in the filter: a repository without `dev` sets the key to its default branch, or the schedule catches the merge up.
5. The hotfix lane (template ADR 0043) keeps its back-merge into `dev`; a repository with one branch ships a patch through a patch sprint.

This replaces `dev` as the integration branch in decision 1 and the amendments above, which keep their text. Template ADR 0033 is amended to match.

**Consequences.** A repository without `dev` needs no configuration for the sync to close its sprints, and one with another integration branch sets one key, which must name an existing branch: a run with a missing one fails until it is fixed. A hand-run sync still closes nothing without `--close-merged`; the setup skill and the README say so. A sprint merged where the sync does not look stays where it was on the board instead of moving backwards.
