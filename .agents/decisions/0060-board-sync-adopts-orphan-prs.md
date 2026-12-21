# 0060: The Board Sync Adopts Orphan PRs Behind a Switch and Names Each Ticket's PR

**Date**: 2026-11-09
**Status**: Accepted — Amends [0010](./0010-board-reconciler.md)

## Context

The amendment of 2026-11-09 to [template ADR 0010](./0010-board-reconciler.md) (issue #616) made the board sync link a ticket under its sprint and report duplicate candidates, and kept one rule from the original decision: "The sync never creates an issue". Two gaps remain, which the maintainer split from #616 into issue #619 by decision 4 of the M18 full triage (2026-11-09) and planned into Sprint 38 (triage addendum 5):

- A PR opened without a ticket, by a contributor or a hand-made fix, is an orphan: it resolves to no issue, so it appears on no card, and its work is missing from the sprint until someone writes the ticket by hand.
- A ticket's card shows its PR only through GitHub's linked-PR chip, which is empty when the PR names the ticket by its `**Ticket branch**:` line or by `Refs #N` rather than a closing keyword. Adding the PR to the board instead puts a second row on the board for one piece of work.

## Decision

1. **Orphan PR.** An open ticket PR (not a sprint, prototype, or catch-up PR, and not from `dev`, `main`, the integration branch, or the default branch) whose milestone is open, that resolves to no issue by the resolve chain of template ADR 0010, and whose number no ticket's marker `<!-- project-sync: adopted-pr <owner/repo>#<n> -->` names.
2. **Adoption is opt-in.** With `project_sync_adopt_orphan_prs` true in `.agents/config.json` (default `false`), the sync's write mode (`--apply`) gives each orphan exactly one ticket: it creates an issue with the marker, a `**Ticket branch**:` line naming the PR's head, the PR's title, and its milestone, links it under the milestone's single open sprint issue, and names it in a comment on the PR. Without `--apply` the run prints what it would create. With the switch off, the run names the orphan and creates nothing.
3. **One ticket per PR.** The plan skips a PR that a ticket's marker names or that resolves to a ticket by its branch line. Just before creating, the run reads the milestone's issues again through the REST API (not the search index) and creates nothing when one carries the marker or the PR's head on its branch line, so a run planned from an older snapshot does not duplicate a ticket another run created. The workflow's concurrency group already runs one sync at a time.
4. **Never adopted.** A PR that continues an earlier one (`Replaces #N`, or the same head SHA as an earlier PR) keeps that PR's ticket through the resolve chain; when that PR had none, the run names it and creates nothing. A fork's PR and a PR whose milestone has no or several open sprint issues are named and left alone. Adoption never closes, relabels, or relinks anything.
5. **The card names its PR.** `project_board.py` adds a `Pull request` text field to the board and the "Current sprint" view. The sync writes `#<n>` into a ticket's field where it differs: its open closing PR, else its newest merged closing PR, else a `Refs #N` PR. It never clears the field and never adds a PR to the board as an item of its own. A board without the field is named once per run.

This replaces the sentence "The sync never creates an issue" in decision 3 of the 2026-11-09 amendment of template ADR 0010 (issue #616), and the field rule of its hotfix paragraph ("no field but Status") gains `Pull request`. The rest of that ADR stands.

## Consequences

- A project that opts in sees every orphan PR as a ticket under the current sprint within one sync run, with a comment telling the author which ticket to name. The created ticket carries no acceptance criteria; the Lead completes it or closes it.
- A project that keeps the default sees each orphan in the run output and creates its tickets by hand, as before.
- Two runs that read the repository at the same instant can still both create a ticket; the fresh read narrows that window to the moment between the read and the write, and the next run's `Duplicates` section reports the second ticket by its branch line.
- Each ticket card names its PR without a second board row. A board set up before this change shows the field after `python3 .github/scripts/project_board.py --apply`.
- The workflow needs no new permission: `issues: write` covers creating the issue, the sub-issue link, and the comment on the PR.
