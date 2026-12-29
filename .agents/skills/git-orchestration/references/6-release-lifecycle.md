### 6. Release Lifecycle & Release Notes Orchestration

When preparing an initial release, minor feature milestone, or major release:

A milestone may hold several sprints, and a sprint does not imply a version bump: the release comes when the milestone is done. The release issue, `chore(<scope>): release <version>`, has its rule in `agile-workflow` Section 7, Release issue: when it is created, which sprint holds it, which PRs name it, and how it closes. The release PR from `dev` into `main` uses the headings of the full Section 5 template, like any other PR (maintainer decision of 2026-11-13, #701). Merge the release PR first, then push the tag on the verified commit: a tag the default branch does not contain closes no milestone (template ADR 0033). Tagging and publishing the release follow in Section 10, Post-Merge Release Publishing.

#### 1. Commit Log Extraction
Audit all commits between the previous tag and the current release branch:
```bash
# Determine previous tag (or initial commit if no previous tags exist)
PREV_TAG="$(git describe --tags --abbrev=0 2>/dev/null || git rev-list --max-parents=0 HEAD)"
git log --reverse "${PREV_TAG}..HEAD" --oneline
```

#### 2. Release Notes Draft Authoring
Write an uncommitted draft to `docs/drafts/releases/v<version>.md` (gitignored). Apply the no-hard-wrapping and no-title-in-body rules from Section 5: the release title is passed through `gh release create --title` and already appears on the release page, so the draft never repeats it as a heading. Follow this standard template:

```markdown
> - Release date: YYYY-MM-DD
> - Target tag: v<version>

## Highlights
- <High-level narrative of key capabilities, motivations, and major milestones>

## What's Changed
### Added
- **<Area>**: <Feature description>

### Changed / Improved
- **<Area>**: <Improvement description>

### Fixed
- **<Area>**: <Bug fix description>

### Security
- **<Area>**: <Security improvement or policy update>

## Upgrading Guide
<Breaking changes, configuration schema migrations, or deprecation notices if applicable>
```

#### 3. Changelog Synchronization
`CHANGELOG.md` follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/) and keeps an `## [Unreleased]` section at the top. Who writes an entry depends on the PR's base (template ADR 0011). Entries go under `## [Unreleased]` in Keep a Changelog groups (Added, Changed, Deprecated, Removed, Fixed, Security). Never defer entries to release time.

**Entry style** (#457): an entry is one bullet on one line of at most 200 characters that says what changed for the user and ends with its issue numbers in parentheses (`(#457)`, `(#460, #465)`). It carries no rationale, no history of how the problem was found, and no list of test names: the reasoning belongs in the ADR or the issue, which the entry names (`template ADR 0039`) and does not copy. Upgrade and breaking steps keep their own bullets under `### Upgrading` (or `### Breaking`), each at most two lines of text. A section holds about 15 bullets, grouped as `### Added`, `### Changed`, `### Fixed` and `### Upgrading` (`Deprecated`, `Removed` and `Security` when a change needs them); entries that describe one change merge into one bullet.

**Runner variables** (#501): in the template repository, the `## Runner Variables` section of `README.md` is the stable list of the repository variables the template's workflows read, which downstream tools rely on. A change to that list (a variable added, renamed, removed, or moved to other jobs, or a changed fallback) is a breaking change for consumers: its entry goes under `### Upgrading` (and in the `**Upgrading**` line of the release's `### Highlights`) with the exact command, such as `gh variable set CI_RUNS_ON --repo <owner/repo> --body '"self-hosted"'` (for a removed variable, `gh variable delete <NAME> --repo <owner/repo>`), and the same PR moves the section's `**List version**` line to the release that carries it.

**Release summary** (#457, template ADR 0039): a release's section opens with a `### Highlights` block, the short summary its GitHub Release carries instead of the whole section (Post-Merge Release Publishing, Section 10). The Integrator writes it at the top of `## [Unreleased]` in the changelog PR of the sprint that closes the milestone, where it is reviewed; a release without such a sprint (a hotfix patch) adds it in its release PR. The rename at release (rule 4) keeps it at the top of the section. The block is the first `###` heading of its section: `scripts/release_notes.py` skips any prose before it, such as the intro of a section released before the block existed, and refuses a section whose first `###` heading is another group (template ADR 0042). Its form:

```markdown
### Highlights

<One line: what the release is about.>

- <A main change in user terms: a capability, a command, a behaviour, something removed.>

**Upgrading**: <only when the user must act: one line, or at most 3 bullets under it>

**Not in this release**: <optional: an expectation a user may have>
```

Each bullet names one main change in user terms, with no rationale, issue lists, ADR history or test names; aim for 5. `scripts/release_notes.py` checks the block against three `.agents/config.json` limits, where `null` is no limit: `release_notes_max_bullets` (default 7, every list item counted, the Upgrading bullets included), `release_notes_max_line_length` (default 160 characters on one line) and `release_notes_max_lines` (default 15 non-blank lines). Before the rename, `python3 scripts/release_notes.py <version> --ref HEAD --unreleased` prints the notes the Release will carry from the `[Unreleased]` block, or exits 1 with the reason. PR Hygiene runs the `--unreleased` check on a PR that changes `CHANGELOG.md`, as does `pr_checks.py --local` (#1463).

1. **Ticket PRs into a sprint branch** never edit `CHANGELOG.md`: parallel ticket PRs insert at the same line and conflict. Each ticket PR body carries a `## Changelog` section (Section 5 template) with its proposed entry, already in its group, or `None` when the ticket changes no behavior.
2. **Sprint PRs** (into `dev`, or into `proto/<name>` in `prototype` mode): the Integrator copies the `## Changelog` section of every ticket PR merged into the sprint branch under `## [Unreleased]` in the entry style, merging entries that share a group (and, in the sprint that closes the milestone, writes the `### Highlights` block), in one `docs(changelog)` commit on a `docs/sprint-<N>-changelog` branch cut from the sprint branch, and opens a PR from it into the sprint branch. The sprint-branch rulesets require pull requests, so nothing is pushed to the sprint branch directly; the changelog PR merges like a ticket PR in the delivery mode. Once it is merged, the Integrator opens the sprint PR. **A sprint branch that conflicts with its base** (#1418): every sprint PR edits `## [Unreleased]`, so a sprint branch cut before the previous sprint PR merged into the base conflicts with it, and its sprint PR would open `DIRTY`, with none of its pull_request checks run. Ticket PRs never edit `CHANGELOG.md` (rule 1), so the conflict usually appears only with the changelog commit: the Integrator finds it with `python3 scripts/sprint_integrate.py --conflicts --base origin/<base>` on its local `docs/sprint-<N>-changelog` commit, before it pushes that branch, and the sprint PR preflight runs the same check as the last guard. The one route, when either check reports a conflict: the Integrator stops and reports the files; the Lead asks the maintainer to merge the base into the sprint branch through a `chore/sprint-<N>-sync-<base>` PR into the sprint branch, on which the maintainer resolves the conflict, merged with a merge commit (never squashed or rebased), so the sprint branch holds the base and the sprint PR opens mergeable. No agent merges the base locally (the policy denies `git merge`), and an edit of the sprint side alone cannot resolve a three-way conflict. Once it is merged, the Integrator writes the changelog commit again on the synced sprint tip and reruns `--conflicts` before it pushes; a conflict the preflight finds after the changelog PR merged needs only the preflight again on the synced tip.
3. **A PR adds its own entry only when its changes have none yet**: a standalone fix straight into `dev` commits its entry under `## [Unreleased]` in its own `docs(changelog)` commit. A hotfix PR into `main` is also its patch's release PR, so its entry goes straight into its `## [X.Y.Z+1]` section, with the `### Highlights` block (Hotfix Lane, Section 9). A sprint PR gets its entries from the Integrator (rule 2). A `proto/<name>` → `dev` PR and the release PR `dev` → `main` add none: their changes already have entries, written by the sprint Integrators, and the release PR only renames `## [Unreleased]` (rule 4).
4. **At release**, after user review and approval of `docs/drafts/releases/v<version>.md`, rename `## [Unreleased]` to `## [<version>] - YYYY-MM-DD`, add a fresh empty `## [Unreleased]` above it, and bump the project's version file, if it has one (a root `VERSION`, a package manifest), in the same release PR. `.agents/config.json → template_version` records the template's version, not the project's: only a release of the template itself bumps it (template ADR 0049). The heading's date, and the "Release date" in the notes, are the day the version-bump PR is prepared; it is normal for the publish date to differ by a day.
5. Commit `CHANGELOG.md` atomically: `docs(changelog): release <version>`.
