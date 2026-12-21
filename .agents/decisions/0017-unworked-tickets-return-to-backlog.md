# 0017: Unworked Tickets Return to the Backlog When a Sprint Closes

**Date**: 2026-10-21
**Status**: Accepted — Amends [0010](./0010-board-reconciler.md)
**Amended by**: [0018](./0018-refs-pr-keeps-ticket-integrated.md)
**Amended**: 2026-11-09 (issue #616): the board sync's new link writes never relink a ticket moved to the backlog (the amendment below).

## Context

Template ADR 0010 has the board sync close a sprint whose PR merged into `dev`, "its open tickets first" (decision 1, and the prototype amendment), and its fourth amendment explains a rule by saying that "merging the sprint PR closes every open ticket". Two changes since then make those statements wrong:

- **#232 (template 0.16.0).** A sprint merge closed every open sub-issue, so a ticket nobody worked on was closed as completed and dropped off the backlog. Since #232 the sprint closes only the tickets it resolved: those a merged ticket PR into the sprint branch or `dev` closes (by a closing keyword, or from the ticket branch without `Refs #N`). A sprint or prototype PR that names a ticket lists it; it does not resolve it. Every other open ticket stayed open and the run named it (`#N stays open: no merged PR closes it`).
- **#262.** A ticket left open that way stayed linked to the closed sprint. The board kept it under a finished sprint with its old status (for example Ready), and the next sprint's planning had to find it by hand. #232 asked for it to be unlinked or moved to Backlog; that part was not done.

Unlinked, such a ticket is an issue in an open milestone outside any sprint. Under the second amendment of 0010 (#109) the sync gives that issue the ticket rules, so the next run would set it back to Ready, or to In progress when a `Refs #N` PR for it had merged or its branch still existed. Since the third amendment (#115) every PR's issue belongs under a sprint, so an issue in a milestone and in no sprint is not planned work: it is backlog.

## Decision

1. **A sprint closes only its resolved tickets** (#232). A resolved ticket is one a merged ticket PR into the sprint branch or `dev` closes; a sprint or prototype PR naming it does not resolve it. This replaces "its open tickets first" in 0010 (decision 1 and the prototype amendment) and "merging the sprint PR closes every open ticket" in its fourth amendment.
2. **Every other open ticket of the closing sprint returns to the backlog** (#262), even one with a merged `Refs #N` PR: its sub-issue link to the sprint is removed, it keeps its milestone, its board Status becomes Backlog (it is added to the board when missing), and the run names it: `#N moved to the backlog: no merged PR closes it`. Planning then picks it up like any other backlog item.
3. **Order and gate.** The moves come before the sprint closes, so a run that fails midway leaves the sprint open and the next run repeats the whole step. Like closing, they are written only with `--apply --close-merged` (the workflow); any other run prints the report line, the `gh api graphql` command that removes the link, and the status change.
4. **Backlog holds outside a sprint.** An issue in an open milestone that is neither a sprint nor a sprint's ticket is Backlog until a PR for it is open (In progress as a draft, else In review) or a PR closing it has merged (Integrated); closed is Done. A pushed branch or a merged `Refs #N` PR alone no longer takes it off the backlog. This replaces "a draft or pushed work is In progress ... with no work yet it is Ready" in decision 1 of 0010's second amendment; tickets in a sprint keep the ticket rules.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep the ticket open under the closed sprint and report it (#232 as shipped) | The board shows it under a finished sprint with a stale status, and planning must find it by hand. |
| Close it with the sprint (before #232) | Unworked work is marked completed and leaves the backlog. |
| Remove its milestone too | The milestone is the release the work is planned for; the maintainer chose to keep it. |
| Label it (`proposed`, or a new `backlog` label) so the next run keeps Backlog | `proposed` means scope awaiting the maintainer's approval, which this ticket already had; a new label is one more convention to keep in step by hand. The issue's place outside any sprint already says it is backlog. |
| Set Backlog only once, and let later runs apply the ticket rules | The next run would move it back to Ready or In progress, so the move would not hold. |

## Consequences

**Positive**:
- A closed sprint lists only the work it shipped, and the backlog holds every unworked ticket with its milestone, without manual triage.
- The board stays derived from GitHub state: the ticket's place outside any sprint is what keeps it in Backlog.

**Negative / Trade-offs**:
- An issue in a milestone and in no sprint that someone works on shows Backlog until its PR opens, where it used to show In progress from a pushed branch.
- The workflow token needs `issues: write` to remove the sub-issue link, which it already has for closing issues.
- A release issue linked under a sprint before the run that closes the sprint, with no merged PR yet, is moved to the backlog too; link it once the sprint is closed (`agile-workflow` Section 3).

## Validation

`components/project-sync/tests/test_project_sync.py` covers the plan (the move before the close, a ticket with only a merged `Refs #N` PR), the calls made with `--apply --close-merged` (the link removal and the Backlog status), the printed dry run, and a later run that keeps the moved ticket in Backlog.

## Amendment: The Board Sync Links Tickets Under Their Sprint (2026-11-09, issue #616)

**Context.** Decision 3 and the context above rest on the sync reading sub-issue links only: a ticket unlinked from a closed sprint stayed outside any sprint. Issue #616 makes the sync write links (the amendment of template ADR 0010 of the same date), which could relink the ticket it just moved.

**Decision.** The auto-parent step never relinks a ticket this decision sent to the backlog. A numbered ticket is linked only under the sprint with its own number, a `<type>/<slug>` ticket only under a patch sprint, and nothing is linked under the release issue, so a ticket left open under a closed sprint, with no open sprint of its number, stays in Backlog. Decision 4 is unchanged: an issue in no sprint is Backlog until a PR for it is open or merged.

**Consequences.** The backlog holds unworked tickets as before, and the sync's new link writes do not undo the move. A ticket the maintainer wants in a later sprint is linked by hand or with `scripts/sprint_issues.py`.
