## 1. Ticket Anatomy (Agent-Ready)

Every implementation task must be expressed as a ticket with three required fields:

### User Story
- `As a <role>,`
- `I want <capability>,`
- `so that <outcome / value>.`

The list and backticks above only keep the lines apart and the angle brackets visible in this file's view. Write the three lines as plain lines under the ticket's `## User Story` heading, without the list markers, the backticks or a code fence, and never joined into one line. The first line starts with `As a`, `As an` or `As the` and ends with a comma, the second starts with `I want` and ends with a comma, and the third starts with `so that`. They are one of the exceptions to the one-line paragraph rule (`AGENTS.md` Section 8; `git-orchestration` Section 5, No hard wrapping), and `scripts/sprint_preflight.py` fails an open ticket whose story has another shape (Section 3, step 6).

### Acceptance Criteria (Gherkin-style)
```
- **AC1** Given <precondition / system state>, When <action taken by user or system>, Then <expected observable outcome>.
- **AC2** (doc) Given <document>, Then it states <rule>.
```
Each item under the ticket's `## Acceptance Criteria` heading is a list item that starts with its id, `**AC<n>**`, where `<n>` is a positive integer without a leading zero and each id appears once in the ticket, followed by a space and the Given/When/Then text on the same line. A criterion that is documentation-only, shown by a quoted line instead of a test, carries the marker `(doc)` right after its id. Write the items outside a code fence (the block above only shows them); a checkbox before the id is allowed. Later checks match a PR's evidence and a review to the ticket by these ids: `scripts/lib/acceptance.py` reads them, and `scripts/sprint_preflight.py` fails an open ticket with an item without an id, a duplicated id, or no item (#1163). Each criterion maps to exactly one test case (see `tdd-discipline` skill), or, marked `(doc)`, to its quoted line. Each criterion names artifacts that exist (a file, command, or test), never one that does not. A ticket whose spec cites an external standard or protocol records, before implementation, a conformance check against the primary text of that standard, read from the source and not from memory.

### Definition of Done
A checklist of mechanically verifiable checks that must ALL pass before the ticket is closed:
- [ ] All acceptance criteria tests pass (`{{TEST_COMMAND}}` exits 0).
- [ ] Coverage threshold met (`{{COVERAGE_COMMAND}}`).
- [ ] No lint violations (`{{LINT_COMMAND}}`).
- [ ] `git status --short` is clean (no ephemeral files).
- [ ] PR description matches the committed changes.

### Definition of Done for Releases
When completing a milestone release or version candidate:
- [ ] Working tree is clean and all test/coverage gates pass.
- [ ] The project's version updated in the project's version file, if it has one (a root `VERSION`, a package manifest). Never bump `template_version` for a project release (`git-orchestration` Section 6, step 4). A project without a version file (its releases are tags only) has nothing to bump and needs no version-bump PR.
- [ ] Release notes draft authored under `docs/drafts/releases/v<version>.md`.
- [ ] Release notes reviewed by user and transcribed into `CHANGELOG.md`.
- [ ] `CHANGELOG.md` entries in the entry style (`git-orchestration` Section 6, Changelog Synchronization; #457): each a one-line bullet of at most 200 characters saying what changed for the user and ending with its issue numbers in parentheses, with no rationale, discovery history or test names (the ADR or issue holds the reasoning and is named, not copied); `Upgrading` or `Breaking` bullets of at most two lines; about 15 bullets, grouped as Added, Changed, Fixed, Upgrading.
- [ ] The version's section opens with its `### Highlights` block, the release summary written by the Integrator in the milestone-closing changelog PR (template ADR 0039), and `python3 scripts/release_notes.py <version> --ref HEAD` prints it in the release PR without an error: within `release_notes_max_bullets`, `release_notes_max_line_length` and `release_notes_max_lines` (defaults 7, 160, 15).
- [ ] Release PR merged into `main` (the default branch), naming the release issue (`Refs #<issue>`, or `Closes #<issue>`).
- [ ] Then, and only then, annotated tag `v<version>` created on `main`, by the Release Publishing workflow on the merge when `release_publishing` is `ci` (its dry run checked first, template ADR 0052), else by the maintainer, on the verified commit now in its history, with the milestone title verbatim as its message, `M<nn> — <Description> (vX.Y.Z)`, for example `M15 — Hotfix lane and release standards (v0.22.0)`; a patch release takes its parent milestone's title, a hotfix release its own milestone's (Definition of Done for a Hotfix Release, below), and earlier tags keep their messages (`git-orchestration` Section 10, Post-Merge Release Publishing; template ADR 0041; checked with `scripts/release_tag.py` when `release_tag_check` is true) and pushed to remote.
- [ ] Then GitHub Release created on that tag, before and after 1.0.0 (template ADR 0037), by the same workflow when `release_publishing` is `ci`, else by the maintainer (the command policy asks first): `python3 scripts/release_notes.py <version> --title` prints the title, then `python3 scripts/release_notes.py <version> > docs/drafts/releases/v<version>-notes.md && gh release create v<version> --verify-tag --title "<the printed title>" --notes-file docs/drafts/releases/v<version>-notes.md`. The title is `<Project> — <Description> (vX.Y.Z)`, from the tag message with `release_title_name` in place of the milestone number (template ADR 0039); the notes are the `### Highlights` summary of the `## [<version>]` section of `CHANGELOG.md` at the tag, never the whole section, then the `**Full Changelog**` line linking the compare view from the previous release tag and the section. `--verify-tag` stops `gh` from creating a missing tag. Not marked pre-release, unless the version is one (`-rc.1`, `-alpha`: add `--prerelease`).

A milestone closes when its release reaches the default branch, not when it is tagged (template ADR 0033): the order is the release PR merged into the default branch, then the tag pushed on the verified commit. A tag pushed elsewhere, for example on `dev`, closes nothing until the default branch contains its commit; the board sync names it (`Milestone '<title>': tagged vX.Y.Z but not yet on <default branch>`).

### Definition of Done for a Hotfix Release
A hotfix (Section 3, Hotfix lane; `git-orchestration` Section 9, Hotfix Lane; template ADR 0043) is done when:
- [ ] The maintainer approved it as a hotfix, and no other hotfix was open.
- [ ] The branch `hotfix/X.Y.Z+1-<slug>` was cut from the release tag `vX.Y.Z` on `main`.
- [ ] The hotfix PR into `main` holds the fix and its tests, the version bump, and the `## [X.Y.Z+1] - YYYY-MM-DD` section of `CHANGELOG.md` below `## [Unreleased]`, opening with its `### Highlights` block; `python3 scripts/release_notes.py X.Y.Z+1 --ref HEAD` prints the notes without an error.
- [ ] A Reviewer agent approved the PR's head, and only the maintainer merged it.
- [ ] The Release Publishing workflow (`release_publishing` is `ci`, template ADR 0052), or else the maintainer, pushed the annotated tag `vX.Y.Z+1` on `main` with the hotfix milestone's title as its message, `Hotfix vX.Y.Z+1 — <summary>`, and published the GitHub Release titled `<Project> — Hotfix <summary> (vX.Y.Z+1)` (template ADRs 0039 and 0041).
- [ ] The back-merge, a PR from `main` into `dev`, merged with a merge commit right after the release, and `## [Unreleased]` stays above `## [X.Y.Z+1]` on `dev`.
- [ ] Every open sprint branch took the fix from `dev`, and its open ticket branches rebased on it.
- [ ] The hotfix milestone, its patch sprint, the hotfix ticket and the back-merge issue are closed.
- [ ] The next sprint review carries a note on the hotfix (Section 5).

---
