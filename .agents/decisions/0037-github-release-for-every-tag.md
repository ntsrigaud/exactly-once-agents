# 0037: Every Release Tag Gets a GitHub Release With Its Changelog Notes

**Date**: 2026-10-29
**Status**: Accepted — Amends [0035](./0035-release-tag-pattern-setting.md)
**Amended by**: [0038](./0038-backfilled-release-titles-and-notes.md), [0039](./0039-release-title-and-summary-notes.md), [0041](./0041-one-release-standard.md), [0052](./0052-ci-publishes-the-release-on-the-merge.md)

## Context

Until now the skills said that before 1.0.0 a release is the annotated `v<version>` tag alone, with no GitHub Release (`git-orchestration` Section 6, Post-Merge Release Publishing; the `agile-workflow` Definition of Done for Releases; the README's "Before 1.0.0"), and that from 1.0.0 the maintainer decides whether to publish one. Template ADR 0035 (decision 1) repeats it: the tag message "is the GitHub Release title from 1.0.0". No earlier ADR recorded the rule as a decision; it came with the renumbering to `0.x` (#238).

On GitHub, a tag without a release shows only its "Source code" downloads and its annotation as raw text. Release notes appear only on a GitHub Release. A user of a project built on the template cannot tell which version to choose: the template has 27 tags and no Release, a downstream project (paddock) 3 tags and none, and another (Neo) publishes its Releases by hand (#437). The notes already exist: every release renames `## [Unreleased]` in `CHANGELOG.md` to `## [<version>] - YYYY-MM-DD`. The skills also claimed that the tag message alone makes `git tag -n` and `git describe` read as a changelog, which `git describe` (a tag name and a commit count) does not.

## Decision

Maintainer decision, M14 triage, 2026-10-29 (#437).

1. **Every release tag gets a GitHub Release, from 0.21.0, before and after 1.0.0.** It is not marked pre-release, unless the version is one (`-rc.1`, `-alpha`). Its title is the tag message subject, in the pattern `release_tag_pattern` picks (template ADR 0035, whose decision 1 this amends: the title applies to every Release, not only from 1.0.0). Its notes are the `## [<version>]` section of `CHANGELOG.md` at the tagged commit, without its heading line, followed by `**Full Changelog**: https://github.com/<owner>/<repo>/compare/v<previous>...v<version>`, the previous release tag being the highest lower `vX.Y.Z` tag (a final release skips pre-release tags), or, with none, a link to the tag's commits.
2. **One stdlib script prints the notes.** `scripts/release_notes.py <version> [--ref <commit-ish>] [--repo <owner/name>]` reads `git show <ref>:CHANGELOG.md` (default ref: the tag), and fails with the reason when the ref, the file or the section is missing, the section is empty, or the version is `[Unreleased]`. It only reads.
3. **The order is fixed, and the maintainer runs it.** The release PR merges into the default branch; the tag is pushed on the verified commit (template ADR 0033); then the maintainer runs `gh release create v<version> --verify-tag --title "<tag subject>" --notes-file <file>` with the script's output. `--verify-tag` makes `gh` stop when the tag is not on the remote, instead of creating it on the default branch's tip. The command policy already asks before `gh release create`; agents give the commands and never run them.
4. **Earlier tags may be backfilled.** The maintainer may create the Releases of earlier tags from their own sections, oldest first, with `--latest=false` on all but the newest. The board sync needs no change: it counts a published release and a pushed tag by the same tag name, so a Release on a tag already counted changes nothing.

The rest of template ADR 0035 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep the tag alone until 1.0.0 | Users still see no notes on any tag, which is the problem. |
| `gh release create --generate-notes` | Lists PR titles, not the changelog the release PR already reviewed; ticket PR titles are not written for users. |
| `--notes-from-tag` (the tag message as notes) | The tag message is one line; putting the changelog in it duplicates `CHANGELOG.md` and makes the tag message, which `release_tag.py` checks, multi-line. |
| Notes from the uncommitted draft `docs/drafts/releases/v<version>.md` | Not reproducible: the draft is gitignored, so a backfill or a second maintainer cannot rebuild it. The committed section is. |
| A workflow that publishes the Release on tag push | Puts a release write in CI with a token; releases stay a maintainer gate (`AGENTS.md` Section 5). |

## Consequences

**Positive**:
- Every tag page shows what changed, with a link to the full diff.
- The notes come from a reviewed, committed file and can be regenerated for any tag.

**Negative / Trade-offs**:
- One more maintainer command per release.
- A changelog section written with hard line breaks (the template's before 0.17.0) shows them in its Release.
- Downstream projects need the script installed with the other release scripts; the installer installs `scripts/release_notes.py` with them.

## Validation

`tests/test_release_notes.py`: the first, a middle and the last section; a heading without a date and trailing link definitions; a missing, an exact-match and an empty section; `[Unreleased]` refused; the previous tag by number, pre-releases skipped for a final release; the compare link and, without a previous tag, the commits link; the repository from `origin` or `--repo`; the changelog read at the ref, not the working tree. `components/project-sync/tests/test_project_sync.py`: a Release on an already-counted tag leaves the releases and the plan unchanged.

## References

- [Template ADR 0033](./0033-release-reaches-default-branch.md), [template ADR 0035](./0035-release-tag-pattern-setting.md).
- Issues #238, #419 and #437.
- https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases
