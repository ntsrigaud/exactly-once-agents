# 0018: An Open `Refs` PR Keeps a Ticket Integrated

**Date**: 2026-10-21
**Status**: Accepted — Amends [0010](./0010-board-reconciler.md), [0017](./0017-unworked-tickets-return-to-backlog.md)

## Context

Template ADR 0010 derives a ticket's Status from its PRs: those that name it with a closing keyword or `Refs #N`, and the PR from its ticket branch. Decision 1 orders the rules as "In review if one of its PRs is open and not a draft; otherwise Integrated if a closing PR has merged". An open `Refs #N` PR therefore wins over a merged closing PR.

0010 introduced `Refs #N` for the earlier PRs of a ticket that takes several, which open before the closing PR. Since then `Refs #N` is also used after a ticket's work has merged, by PRs that only mention it: the sprint changelog PR (template ADR 0011), a wording fix in a skill, a docs PR. On 2026-10-21, #232 was Integrated after #250 merged into the Sprint 13 branch; changelog PR #255 said `Refs #232`, and the next sync logged `#232: Integrated -> In review` (#263). The ticket returned to Integrated only after #255 merged, so the board showed finished work as under review for as long as an unrelated PR stayed open.

Template ADR 0017 (decision 4) gives an issue outside any sprint the same rules once a PR for it is open, so the same reversal happened there.

## Decision

A ticket's open PRs count by kind:

1. An open closing PR that is not a draft makes the ticket In review, even after another closing PR has merged: a follow-up that closes the ticket again reopens its work.
2. Otherwise a merged closing PR makes it Integrated. An open `Refs #N` PR, from any branch including the ticket branch, does not change that.
3. Otherwise an open `Refs #N` PR that is not a draft makes it In review, as before.

The other rules of 0010 decision 1 (In progress, Ready, Done, `proposed`) and of 0017 decision 4 (Backlog outside a sprint) are unchanged; 0017 reads its In review and Integrated from these rules.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep 0010's order (any open PR is In review) | A changelog or docs PR that mentions a finished ticket moves it back to In review on every sprint, which is the bug in #263. |
| Also keep Integrated for an open closing PR | A PR that says `Closes #N` after the ticket merged is a follow-up fix to its work, which the reviewer is looking at; the board should show it. |
| Ask authors to write `#N` without `Refs` in changelog PRs | One more convention to keep by hand, and the sync would still reverse the status whenever it is forgotten. |

## Consequences

**Positive**:
- An Integrated ticket stays Integrated while changelog, docs, or other `Refs #N` PRs that mention it are open.
- A follow-up PR that closes the ticket still shows it In review.

**Negative / Trade-offs**:
- A ticket that genuinely takes more work after its closing PR merged shows Integrated while that work's PRs say only `Refs #N`; a PR that reopens the work must say `Closes #N`.
- A release can close such a ticket together with its milestone while a `Refs #N` PR for it is still open; that PR keeps its own board item and status.

## Validation

`components/project-sync/tests/test_project_sync.py` covers an Integrated ticket with an open `Refs #N` PR (from another branch, from the ticket branch, and as a draft), the real case of a changelog PR producing no status change, an open closing follow-up putting the ticket back in review, a ticket with only an open `Refs #N` PR, and the same rules for an issue outside a sprint.
