### 6. Release Lifecycle & Release Notes Orchestration

When preparing an initial release, minor feature milestone, or major release:

A milestone may hold several sprints, and a sprint does not imply a version bump: the release comes when the milestone is done. The release issue, `chore(<scope>): release <version>`, has its rule in `agile-workflow` Section 3, Release issue: when it is created, which sprint holds it, which PRs name it, and how it closes. The release PR from `dev` into `main` uses the headings of the full Section 5 template, like any other PR (maintainer decision of 2026-11-13, #701). Merge the release PR first, then push the tag on the verified commit: a tag the default branch does not contain closes no milestone (template ADR 0033).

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

**Release summary** (#457, template ADR 0039): a release's section opens with a `### Highlights` block, the short summary its GitHub Release carries instead of the whole section (Post-Merge Release Publishing, below). The Integrator writes it at the top of `## [Unreleased]` in the changelog PR of the sprint that closes the milestone, where it is reviewed; a release without such a sprint (a hotfix patch) adds it in its release PR. The rename at release (rule 4) keeps it at the top of the section. The block is the first `###` heading of its section: `scripts/release_notes.py` skips any prose before it, such as the intro of a section released before the block existed, and refuses a section whose first `###` heading is another group (template ADR 0042). Its form:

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
3. **A PR adds its own entry only when its changes have none yet**: a standalone fix straight into `dev` commits its entry under `## [Unreleased]` in its own `docs(changelog)` commit. A hotfix PR into `main` is also its patch's release PR, so its entry goes straight into its `## [X.Y.Z+1]` section, with the `### Highlights` block (Hotfix Lane, Section 4). A sprint PR gets its entries from the Integrator (rule 2). A `proto/<name>` → `dev` PR and the release PR `dev` → `main` add none: their changes already have entries, written by the sprint Integrators, and the release PR only renames `## [Unreleased]` (rule 4).
4. **At release**, after user review and approval of `docs/drafts/releases/v<version>.md`, rename `## [Unreleased]` to `## [<version>] - YYYY-MM-DD`, add a fresh empty `## [Unreleased]` above it, and bump the project's version file, if it has one (a root `VERSION`, a package manifest), in the same release PR. `.agents/config.json → template_version` records the template's version, not the project's: only a release of the template itself bumps it (template ADR 0049). The heading's date, and the "Release date" in the notes, are the day the version-bump PR is prepared; it is normal for the publish date to differ by a day.
5. Commit `CHANGELOG.md` atomically: `docs(changelog): release <version>`.

#### 4. Post-Merge Release Publishing (Mandatory Command Co-location)
Every release tag gets a GitHub Release, before and after 1.0.0 (template ADR 0037), in this order: the release PR is merged into `main` (the default branch); the annotated tag `v<version>` is pushed on the verified commit, now in its history (the pushed tag closes the milestone, Section 6, template ADR 0033); then the GitHub Release is created on that tag. Agents never run the tag and release commands: the command policy asks before `git tag`, `git push origin v<version>` and `gh release create`, and agents give the commands and never run them. Whenever presenting or updating release notes, ALWAYS provide the exact, copy-pasteable CLI commands.

**Who publishes** (template ADR 0052): `.agents/config.json → release_publishing` decides.

- **`ci`** (the template's own setting): the maintainer's merge into `main` is the release approval. The Release Publishing workflow (`.github/workflows/release.yml`) runs `scripts/release_publish.py` on the push: it takes the newest `## [X.Y.Z]` section of `CHANGELOG.md`, checks the version file where there is one (and `template_version` in the template itself), finds the one open milestone ending `(vX.Y.Z)`, checks its title with `release_tag.py`, builds the title and notes with `release_notes.py`, then creates and pushes the annotated tag on the merged commit with the milestone title as message and runs `gh release create --verify-tag` (`--prerelease` for a pre-release version). Every check runs before the first write and a refusal names its cause; a rerun of the workflow creates only what is missing. Before the release PR merges, the maintainer runs the dry run on the release branch, which prints the tag message, title and notes and writes nothing: `gh workflow run release.yml --ref <branch>` once the workflow is on the default branch, or `python3 scripts/release_publish.py --dry-run` in a checkout of that branch. Builds that ran on a tag push go in `.github/actions/project-release/action.yml`, run in the same job before the tag, because a tag created with `GITHUB_TOKEN` starts no other workflow. For the same reason the Release it creates starts no `release` event, so the project board sync, where installed, follows Release Publishing directly instead: its `workflow_run` trigger starts a sync run whenever a Release Publishing run on `main` completes, whatever its conclusion, which closes the release issue and milestone within minutes of the publish; the hourly schedule stays only as the catch-up (#1419). The steps below stay the fallback when a run is refused.
- **`manual`** (the default of an installed project): the maintainer runs the steps below after the merge. A project opts in by setting `ci`.

- **Release title**: `<Project> — <Description> (vX.Y.Z)`, an em dash (U+2014) with one space on each side (template ADR 0039): the milestone's description with the project name in place of its `M<nn>` number, so milestone `M15 — Hotfix lane and release standards (v0.22.0)` gives `Skills — Hotfix lane and release standards (v0.22.0)`. The version is the release's own (a patch release keeps its parent milestone's description, a hotfix release takes `Hotfix <summary>` from its own milestone, `Hotfix vX.Y.Z+1 — <summary>`, so the title names the version once, in its parentheses; a pre-release names its version in full). `<Project>` is `.agents/config.json → release_title_name`; missing or `null`, it is the GitHub repository's name with its first letter capitalised (`--repo`, else `origin`). `scripts/release_notes.py <version> --title` prints the title from the subject of the local annotated tag `v<version>`, the milestone title (Tag message, below), a `Release vX.Y.Z — <Description>` subject of an earlier tag, or the older `M<nn> <Description> (vX.Y.Z)`, or from `--milestone "<title>"`; a tag made before the pattern was strict takes `--description "<text>"`. A source in neither form, or naming another version, exits 1 with the reason; without `release_title_name` and without a GitHub `origin` or `--repo`, it exits 2. Paste the printed line into `--title` as a literal: the command policy denies a `gh` text field that holds a substitution. The tag message keeps the milestone title, so the tag and the Release read differently.
- **Release notes**: the release summary, never the whole section (template ADR 0039): the `### Highlights` block, the first `###` heading of the `## [<version>]` section of `CHANGELOG.md` at the tagged commit, without its heading line, followed by one line, `**Full Changelog**: https://github.com/<owner>/<repo>/compare/v<previous>...v<version> · [CHANGELOG.md](<the section in CHANGELOG.md at the ref read>)`. `scripts/release_notes.py <version> [--ref <ref>] [--repo <owner/name>]` prints them from `git show <ref>:CHANGELOG.md` (default ref: the tag `v<version>`; `--repo` defaults to the GitHub repository of `origin`; the ref is a branch or tag name, `HEAD`, or a sha, and a revision expression such as `HEAD~1`, `main^` or `@` exits 2, since it cannot name the link), and links the section at the same ref, without its remote prefix (`blob/main/` for `--ref origin/main`, template ADR 0042) and checks the block against the limits in Changelog Synchronization (`--config <path>` reads another config). The previous tag is the highest lower `vX.Y.Z` tag, a final release skipping pre-release tags; without one, the link lists the tag's commits. It exits 1 with the reason when the ref, `CHANGELOG.md`, the section or its `### Highlights` block is missing, or the block is not the section's first `###` heading, empty or over a limit, and 2 for `[Unreleased]`, a version that is not one, or a limit that is not `null` or a positive whole number; `--unreleased` reads the block of `## [Unreleased]` instead, before the rename, and exits 2 for a version already tagged. It only reads. The release notes draft (Release Notes Draft Authoring, above) is what the user reviews before it is transcribed into `CHANGELOG.md`; the Release takes the committed summary, so it can be rebuilt for any tag.
- **Pre-release**: a Release is not marked pre-release, unless its version is one (`v1.0.0-rc.1`, `v0.1.0-alpha`): then add `--prerelease`.
- **`--verify-tag`**: with it, `gh release create` stops when the tag `v<version>` is not on the remote, instead of creating the tag on the tip of the default branch. Always pass it: the Release goes on the tag pushed on the verified commit, never on a tag `gh` makes.

**Tag message**: every project uses one release standard (template ADR 0041): the tag message is the title of the milestone the release closes, verbatim, `M<nn> — <Description> (vX.Y.Z)`, so `git tag -n` lists each release with the milestone it closes; what changed is in `CHANGELOG.md` and the GitHub Release. The separator is an em dash (U+2014) with one space on each side, never a hyphen or an en dash, and the text is one line that ends without a period. For example, milestone `M15 — Hotfix lane and release standards (v0.22.0)` tags `v0.22.0` with exactly that string: `git tag -a v0.22.0 -m "M15 — Hotfix lane and release standards (v0.22.0)"` (or `git tag -s`), checked with `python3 scripts/release_tag.py 0.22.0 --milestone "<title>"`, and its Release is titled `Skills — Hotfix lane and release standards (v0.22.0)` by `python3 scripts/release_notes.py 0.22.0 --title`. The GitHub Release title is not the tag message: `release_notes.py --title` derives it from the tag message (Release title, above). The milestone title uses the em dash form; the earlier form without the dash is not a tag message. A pre-release (`v0.1.0-alpha`) closes a milestone that names it in full. A patch release takes its parent milestone's title: `v0.21.1` carries `M14 — Delivery robustness and downstream feedback (v0.21.0)`. A hotfix release closes its own milestone, so its tag message is that milestone's title, `Hotfix vX.Y.Z+1 — <summary>`, which takes no `M<nn>` (Hotfix Lane, Section 4; template ADR 0043, amendment of 2026-11-09, #613). A version may have four parts, `X.Y.Z.N`, in a calendar-versioned project; such a version has no parent milestone, so it names its own. The earlier `Release vX.Y.Z — <description>` form is retired for new tags; tags already pushed in it keep their messages and are never rewritten (template ADR 0038), and `release_notes.py --title` still reads them.

```bash
# 1. Ensure local main is synchronized with remote after PR merge
git checkout main && git pull origin main

# 2. Create the annotated release tag on main (git tag -s instead where the maintainer signs tags)
git tag -a v<version> -m "<milestone title>"   # e.g. "M15 — Hotfix lane and release standards (v0.22.0)"

# 3. When .agents/config.json → release_tag_check is true: check the tag message before the push
python3 scripts/release_tag.py <version> --milestone "<milestone title>"

# 4. Push the release tag to GitHub
git push origin v<version>

# 5. Print the Release title from the pushed tag's subject (exits 1 with the reason if it is not
#    in a form it reads), e.g. `Skills — Hotfix lane and release standards (v0.22.0)`
python3 scripts/release_notes.py <version> --title

# 6. Write the Release notes, the ### Highlights summary of the CHANGELOG.md section at the tag
#    (exits 1 if the section or its summary is missing or over the limits),
#    then publish the GitHub Release on the pushed tag with the title step 5 printed, pasted as a
#    literal; && stops an empty file from being published (add --prerelease for -rc or -alpha)
python3 scripts/release_notes.py <version> > docs/drafts/releases/v<version>-notes.md && \
gh release create v<version> --verify-tag \
  --title "<the title step 5 printed>" \
  --notes-file docs/drafts/releases/v<version>-notes.md
```

- **Release tag check**: `scripts/release_tag.py <version> ["<message>"] [--milestone "<title>"]` checks a message against `M<nn> — <Description> (v<version>)`, or a hotfix milestone's `Hotfix v<version> — <Summary>`, or, without a message, the subject of the local annotated tag `v<version>`. With `--milestone`, the message must equal the title exactly. The title's version must be the tag's or, for a patch release, its parent milestone's (an earlier patch of the same `MAJOR.MINOR`). It exits 1 with the reason when the message does not match, a `Release vX.Y.Z — ...` message included, and 2 on a usage error. It reads no config and only reads. `release_tag_check` (default `false`) decides whether step 3 belongs to the release; when it is false, the form still applies and the step is optional. If the check fails, delete the local tag (`git tag -d v<version>`) and create it again with the right message before pushing.
- **Earlier tags**: tags made before the pattern was strict stay as they are (in the template itself, v0.1.0 to v0.15.0 carry a `(formerly v<old>)` renumbering note, and v0.10.0 to v0.13.0 have no description); the check applies to new tags. In the template itself, the published tags v0.1.0 to v0.20.0 are never rewritten: deleting and re-pushing a tag breaks every clone and download that holds it, so their GitHub Releases carry the corrected title instead (template ADR 0038).
- **Releases of earlier tags**: a tag pushed before its section had a `### Highlights` block has no summary at the tag, so steps 5 and 6 cannot publish or refresh its Release as written. A dedicated backfill PR adds a `### Highlights` block to each such released section, after any intro prose and before its first `###` heading, and changes nothing else in them, the one exception to the rule that a changelog PR edits only `[Unreleased]` (template ADR 0039 decision 5). Once it reaches the default branch, the maintainer prints each note with `--ref origin/main` and creates or edits the Releases oldest first, passing `--latest=false` on every one but the newest so that GitHub keeps the newest release as Latest. The board sync counts a Release and a tag by the same tag name, so a backfilled or edited Release changes nothing on the board. In the template itself, the 28 published Releases v0.1.0 to v0.21.0 follow template ADRs 0038 and 0039 (#468):
  - **Notes**: each released section from `[0.1.0]` to `[0.21.0]` has a `### Highlights` block as its first `###` heading, the block's first line its provenance, the release date and, for v0.1.0 to v0.15.0, the original tag (`Released 2026-09-20. Originally tagged v1.0.0 before the 0.x renumbering.`), counted within the limits. The notes are read from the default branch, `python3 scripts/release_notes.py <version> --ref origin/main`: at the tags no section has the block, and up to v0.15.0 the changelog there still uses the pre-renumbering versions, so the notes link each section on `main`, where its anchor resolves (template ADR 0042). `tests/test_release_notes.py` checks every released section, so a later edit cannot break one.
  - **Titles**: `Skills — <Description> (vX.Y.Z)`, the Release title above (template ADR 0039). v0.1.0 to v0.15.0 take the normalised description of template ADR 0038: the tag subject without `Release vX.Y.Z — ` and ` (formerly vX.Y.Z)`, capitalised, and for v0.10.0 to v0.13.0, which have none, their milestone descriptions (`Sprint flow hardening`, `Rules under rulesets`, `Evidence for identity and feedback`, `Light job runners`, from M01 to M04), printed with `python3 scripts/release_notes.py <version> --title --description "<description>"`. From v0.15.1, `python3 scripts/release_notes.py <version> --title` prints the title from the tag subject.
  - **Commands**, oldest first, run by the maintainer with each printed title pasted as a literal: `python3 scripts/release_notes.py <version> --ref origin/main > docs/drafts/releases/v<version>-notes.md && gh release edit v<version> --title "<printed title>" --notes-file docs/drafts/releases/v<version>-notes.md --latest=false`, with `--latest` in place of `--latest=false` on v0.21.0, the newest. The tags are never rewritten.
  - **From v0.22.0** the notes come from `CHANGELOG.md` at the tag (step 6).

- **Never delete `dev` after the release PR.** Merging the `dev` → `main` PR offers GitHub's "Delete branch" button; do not use it. `dev` is persistent, and the `protected-branches` ruleset blocks its deletion.
- **Tag policy**: release tags are annotated (`git tag -a`). Where the maintainer signs tags, use `git tag -s` with the same message. Never create a lightweight release tag.
