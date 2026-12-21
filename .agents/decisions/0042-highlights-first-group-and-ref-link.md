# 0042: The Highlights Block Is a Section's First Group, and Backfilled Notes Link the Ref They Read

**Date**: 2026-10-31
**Status**: Accepted — Amends [0039](./0039-release-title-and-summary-notes.md)

## Context

Decision 4 of template ADR 0039 puts the `### Highlights` block "at the top" of a version's `## [<version>]` section, and decision 5 lets the backfill PR add that block to each released section and change nothing else in them. `scripts/release_notes.py` required the block to be the first non-blank line of the section and ran it to the next `### ` heading.

The backfill (#468, PR #477) met three released sections, 0.3.0, 0.4.0 and 0.5.0, that open with an intro paragraph before their first group. A block placed above the intro would run into it: the 0.3.0 intro (175 characters) fails `release_notes_max_line_length`, and the 0.5.0 intro would be printed as part of the summary without any error. A block placed below the intro failed "not at the top". The first draft of the PR added an `### Overview` heading before each intro to end the block, which changes released text and so breaks template ADR 0039 decision 5.

The same review found that the `[CHANGELOG.md](...)` link of the backfilled notes pointed at `blob/v<version>/CHANGELOG.md#<anchor>`. At the tags v0.1.0 to v0.15.0 the headings still carry the pre-renumbering numbers, so the anchor of `## [0.3.0]` does not exist there and the link opens the top of the file. The notes themselves are read from the default branch (`--ref origin/main`, template ADR 0038 decision 3), where the anchor resolves.

## Decision

Maintainer decisions recorded on #468 after the review of PR #477, 2026-10-31. They amend template ADR 0039 decisions 4 and 5.

1. **The `### Highlights` block is the first `###` heading of a version's section; prose before it is skipped.** `release_notes.py` finds the section's first `### ` heading, requires it to be `### Highlights`, and prints the lines up to the next `### ` heading. Intro prose between the `## [<version>]` heading and the block is not part of the summary, so it is neither printed nor checked against the limits. A section whose first `###` heading is another group, or that has no block, fails with the reason (exit 1). New sections are unchanged: the Integrator still writes the block at the top of `## [Unreleased]`. For the backfill, a released section that opens with intro prose gains the block between its intro and its first group, so it still gains only the block, as template ADR 0039 decision 5 requires.
2. **The notes link the version's section at the ref they were built from.** With `--ref`, the link is `blob/<ref>/CHANGELOG.md#<anchor>`, the ref without its remote prefix (`main` for `origin/main`, also for `refs/remotes/origin/main`); without `--ref` it stays `blob/v<version>/CHANGELOG.md#<anchor>`, the tag the notes are read from. So the backfilled notes, built with `--ref origin/main`, open the section on `main`, where its heading carries the current number.

The rest of template ADR 0039 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep a neutral `### Overview` heading before each released intro | Changes released text, which template ADR 0039 decision 5 forbids for the backfill, and adds a heading no other section has. |
| Move the intro prose into the Highlights block | Rewrites released text, and the 0.3.0 intro is over the line limit. |
| Always link `blob/main/` for every release | A new release's notes are read at its tag; linking the tag keeps the notes and the link on the same text, and `main` may later differ from it. |
| Link the tag and accept the broken anchors of v0.1.0 to v0.15.0 | The links of v0.1.0 to v0.15.0 would open the top of a long file instead of the section it names. |

## Consequences

**Positive**:
- The backfill adds only `### Highlights` blocks to released sections; the diff of `CHANGELOG.md` is additions only.
- Every backfilled Release links a section that exists at the linked ref.

**Negative / Trade-offs**:
- The rule for where the block sits is "first `###` heading", not "first line", so a section may start with prose that the Release does not show.
- Notes built with `--ref` link a moving branch; a later edit of that section on `main` shows in the link but not in the published notes.

## Validation

`tests/test_release_notes.py`: intro prose before the block is skipped, including prose over the line limit; a block after another group is refused with the reason; a section of prose without a block is refused; the link uses `blob/main/` for `--ref origin/main`, `blob/HEAD/` for `--ref HEAD`, and `blob/v<version>/` without `--ref`; `link_ref` drops only a known remote's prefix. `RepositoryChangelogTest` checks every released section of this repository's `CHANGELOG.md`.

## References

- [template ADR 0038](./0038-backfilled-release-titles-and-notes.md), [template ADR 0039](./0039-release-title-and-summary-notes.md).
- Issue #468 and PR #477.
