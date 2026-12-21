# 0038: Backfilled Releases Take Normalised Titles and Default-Branch Notes

**Date**: 2026-10-29
**Status**: Accepted — Amends [0037](./0037-github-release-for-every-tag.md)
**Amended by**: [0039](./0039-release-title-and-summary-notes.md)

## Context

Template ADR 0037 gives every release tag a GitHub Release whose title is the tag message subject and whose notes are the tag's `## [<version>]` section of `CHANGELOG.md` at the tagged commit, and lets the maintainer backfill the Releases of earlier tags from their own sections. The maintainer approved a backfill of all 27 tags, v0.1.0 to v0.20.0 (#446). Two facts of those tags break the 0037 rule:

- **The tag subjects of v0.1.0 to v0.15.0 are not titles.** They were renumbered from 1.x to 3.x (#238), so each ends with `(formerly vX.Y.Z)`; the descriptions of v0.7.0 to v0.9.1 start in lower case; and v0.10.0 to v0.13.0 have no description at all (`Release v0.10.0 (formerly v3.3.0)`).
- **The changelog at those tags is not the notes.** At each tag up to v0.15.0, `CHANGELOG.md` still uses the pre-renumbering versions, so `scripts/release_notes.py <version>` finds no `## [<version>]` section there; at v0.15.1 and v0.16.0 the sections are hard-wrapped. `CHANGELOG.md` on the default branch has every section under its current version, in one-line paragraphs.

Rewriting the tags to fix their subjects is not an option: deleting and re-pushing a published tag breaks every clone and download that already holds it.

## Decision

Maintainer decision, 2026-10-29 (#446).

1. **The tags are never rewritten.** v0.1.0 to v0.20.0 keep their commits and messages; only their GitHub Releases are created.
2. **v0.1.0 to v0.15.0 take a normalised Release title**, `Release vX.Y.Z — <Description>`: the tag subject without ` (formerly vX.Y.Z)`, its description capitalised. v0.10.0 to v0.13.0 take the descriptions of their milestones: `M01 Sprint flow hardening`, `M02 Rules under rulesets`, `M03 Evidence for identity and feedback`, and `M04 Light job runners` give `Release v0.10.0 — Sprint flow hardening`, `Release v0.11.0 — Rules under rulesets`, `Release v0.12.0 — Evidence for identity and feedback`, and `Release v0.13.0 — Light job runners`. v0.15.1 to v0.20.0 take their tag subject, as 0037 says.
3. **Every backfilled Release takes its notes from `CHANGELOG.md` on the default branch**, `python3 scripts/release_notes.py <version> --ref origin/main`, not from the tag. Each note starts with the release date and, for v0.1.0 to v0.15.0, the original tag (`v1.0.0` for v0.1.0), as one line above the script's output.
4. **From v0.21.0 the rule of template ADR 0037 applies unchanged**: the title is the tag subject, and the notes come from `CHANGELOG.md` at the tag.

The rest of template ADR 0037 stands, including the oldest-first order and `--latest=false` on every backfilled Release but the newest.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Re-create the tags with clean messages | Deleting and re-pushing a published tag breaks clones and downloads that hold it. |
| Keep the tag subjects as Release titles | The titles would show `(formerly ...)`, lower-case descriptions, and four Releases with no description. |
| Notes from `CHANGELOG.md` at each tag | Up to v0.15.0 the section is under the old version and the script finds none; v0.15.1 and v0.16.0 would show hard line breaks. |
| Leave earlier tags without Releases | Users of those versions still see no notes, the problem 0037 addresses. |

## Consequences

**Positive**:
- Every tag from v0.1.0 has a Release with a readable title and notes.
- No published tag changes.

**Negative / Trade-offs**:
- For v0.1.0 to v0.15.0 the Release title differs from the tag subject, so `git tag -n` and the Release page read differently for those tags.
- The backfilled notes reflect the default branch's `CHANGELOG.md` at the time of the backfill, not the file at the tag.

## Validation

The skills state the exception where they state the 0037 rule (`git-orchestration` Section 6, Post-Merge Release Publishing). The command policy lets a Reviewer run `python3 scripts/release_notes.py <version> [--ref <commit-ish>] [--repo <owner/name>]` (`ReviewerReleaseNotesTest` in `.agents/policy/tests/test_policy.py`), so a review of the backfill can check the script's output with `--ref origin/main`.

## References

- [Template ADR 0037](./0037-github-release-for-every-tag.md).
- Issues #238, #437 and #446.
