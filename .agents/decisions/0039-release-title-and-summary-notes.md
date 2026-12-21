# 0039: GitHub Releases Take a Project-Named Title and Short Summary Notes

**Date**: 2026-10-31
**Status**: Accepted — Amends [0037](./0037-github-release-for-every-tag.md), [0038](./0038-backfilled-release-titles-and-notes.md)
**Amended by**: [0042](./0042-highlights-first-group-and-ref-link.md)

## Context

Template ADR 0037 (decision 1) titles every GitHub Release with the tag message subject and gives it the whole `## [<version>]` section of `CHANGELOG.md` as notes. Template ADR 0038 backfills the Releases of v0.1.0 to v0.20.0 with normalised `Release vX.Y.Z — <Description>` titles and the full sections from the default branch, and keeps the 0037 rule from v0.21.0. Two maintainer requests changed both:

- **The title.** The tag subject is a planning artefact: in the `milestone-title` pattern (template ADR 0035) it is `M15 — Hotfix lane and release standards (v0.22.0)`, and the milestone number means nothing to a user reading a Release page, who needs the product name and the version. The maintainer adopted `<Project> — <Description> (vX.Y.Z)` in a downstream project (paddock ADR 0021, whose Releases v0.1.0 to v0.3.0 read `Paddock — Baseline and hardening (v0.1.0)`) and wants it as the one standard for every project built on the template (#465).
- **The notes.** A full changelog section is as long as its reasoning: the notes of v0.21.0 are about 19,000 characters and v0.20.0 about 16,000. A user opening the Release cannot tell at a glance what changed. Paddock's notes, rewritten as short summaries, went from 50 to 88 lines down to 10 to 15 (#457).

Both changes also apply to the 28 Releases already published, v0.1.0 to v0.21.0, whose tags stay as they are.

## Decision

Maintainer decisions, M15 triage, 2026-10-31 (#465, #457, #456).

1. **Every GitHub Release is titled `<Project> — <Description> (vX.Y.Z)`**, an em dash (U+2014) with one space on each side, so milestone `M15 — Hotfix lane and release standards (v0.22.0)` gives the Release title `Skills — Hotfix lane and release standards (v0.22.0)`. The version is the release's own: a patch release takes its parent milestone's description with its own version, and a pre-release names its version in full (`(v0.1.0-alpha)`). This amends template ADR 0037 decision 1 (the title is no longer the tag subject) and template ADR 0038 decisions 2 and 4. Milestones and tag messages keep the forms of template ADR 0035 and #456; only the Release title changes.
2. **`<Project>` is one setting, `.agents/config.json → release_title_name`.** The template sets `"Skills"`. When the key is missing or `null`, the name is the GitHub repository's name with its first letter capitalised, read from `--repo <owner/name>` or else from the `origin` remote, as `release_notes.py` reads the repository for its compare link; with neither, the script stops and asks for the setting or `--repo`. The installer adds the key through a migration (`null`, asked on an interactive update), keeps a project's value on update, and writes `null` on a fresh install, so the template's own name never reaches a project; `setup` asks for it.
3. **`scripts/release_notes.py <version> --title` prints the title, so the release procedure never hand-types it.** It reads the subject of the local annotated tag `v<version>` and accepts both forms of template ADR 0035, a milestone title (`M<nn> — <Description> (vX.Y.Z)`, or the older `M<nn> <Description> (vX.Y.Z)`) and a `release-dash` subject (`Release v<version> — <Description>`), replacing the leading `M<nn>` (or `Release v<version>`) with `<Project>`. `--milestone "<title>"` reads a milestone title instead, and `--description "<text>"` gives the description of a tag made before the pattern was strict. A source in neither form, a description that is empty, not one line, padded, dotted or naming a version, or a version that is not the release's (or, for a patch, its parent's) is refused with the reason, exit 1. The maintainer pastes the printed line into `gh release create v<version> --verify-tag --title "<title>" --notes-file <file>`: the command policy denies a `gh` text field that holds a substitution, so the title is a literal.
4. **Every Release carries short summary notes, never the full changelog section** (decision of #457, amending template ADR 0037 decision 1). The summary is committed as a `### Highlights` block at the top of the version's `## [<version>]` section, written and reviewed in the milestone-closing changelog PR; `release_notes.py` prints it, followed by the `**Full Changelog**` compare link, instead of the whole section. Its format and limits are #457's to set.
5. **The backfill also retitles and re-notes the 28 published Releases** (amending template ADR 0038). v0.1.0 to v0.21.0 take the title of decision 1, with the descriptions template ADR 0038 decision 2 normalised (`Skills — Sprint flow hardening (v0.10.0)`; `--description` for v0.1.0 to v0.15.0), and the summary notes of decision 4, read from the default branch as template ADR 0038 decision 3 says. Each backfilled note carries a single provenance line, the release date and, for v0.1.0 to v0.15.0, the original tag, above the short summary; that line counts within the summary's limits, so it stays short. One dedicated backfill PR may add a `### Highlights` block to each released section and change nothing else in them: an explicit, reviewed exception to the rule of #460 that a changelog PR edits only `[Unreleased]`. The maintainer then edits the 28 Releases with `gh release edit`. The tags are never rewritten (template ADR 0038 decision 1 stands).

The rest of template ADR 0037 and template ADR 0038 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep the tag subject as the Release title | The milestone number is a board detail; users need the product name and the version. |
| Read the title source from the GitHub milestone, looked up by its version | Needs the network and a token, and cannot backfill: v0.1.0 to v0.9.1 have no milestone, and a milestone can differ from the tag that was pushed (M07 `Review loop` against the v0.15.0 tag `Command policy hardening and delegated merges`). The tag subject is local, the text `release_tag.py` checked, and on every tag; `--milestone` remains for a title given by hand. |
| Rewrite the old tags so every subject parses | Deleting and re-pushing a published tag breaks every clone and download that holds it (template ADR 0038). |
| `project_name` or `project_prefix` capitalised as the default name | `project_name` is often a slug and still a placeholder in the template; the repository name is what users see on GitHub. |
| A title template setting (`"{project} — {description} ({version})"`) | One fixed form across every project is the point; a template string invites drift. |
| Summary notes from the gitignored release draft | Not reproducible, the reason template ADR 0037 rejected it; the `### Highlights` block is committed and reviewed. |

## Consequences

**Positive**:
- A Release page names the product, what the release is about, and its version, in every project built on the template.
- The title and the notes are printed from committed or tagged text, so any Release can be rebuilt.

**Negative / Trade-offs**:
- The Release title and the tag subject now differ for every release; `git tag -n` lists the milestone form.
- A tag made before the pattern was strict needs `--description`, given by hand from template ADR 0038.
- One more setting in `.agents/config.json`, and one released-section exception to the changelog rule, limited to the backfill PR.

## Validation

`tests/test_release_notes.py` (`TitleTest`, `TitleCommandTest`): dashed and undashed milestone titles, a `release-dash` subject, a pre-release version, a patch release under its parent milestone, a custom `release_title_name`, the repository-name default from `--repo` and from `origin`, the stop without either, `--description` for an old tag, and each refusal with its reason. `tests/test_install.py`: a fresh install writes `null`, an update keeps a project's name, and the migration is reported, asked, and validated. `ReviewerReleaseNotesTest` in `.agents/policy/tests/test_policy.py`: a read-only agent may add `--title` and one `--description <text>`, the only value that may be quoted. The notes of decision 4 and the backfill of decision 5 are validated by #457 and #468.

## References

- [Template ADR 0035](./0035-release-tag-pattern-setting.md), [template ADR 0037](./0037-github-release-for-every-tag.md), [template ADR 0038](./0038-backfilled-release-titles-and-notes.md).
- Issues #456, #457, #460, #465 and #468.
- Paddock ADR 0021 and its Releases: https://github.com/ntsrigaud/paddock/releases
