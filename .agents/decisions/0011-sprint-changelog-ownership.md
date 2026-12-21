# 0011: The Integrator Owns Changelog Entries in Sprint PRs

**Date**: 2026-10-06
**Status**: Accepted
**Amended**: 2026-10-06 (issue #64): the Integrator lands the sprint's entries through a PR into the sprint branch instead of a commit pushed to it (rule 2 and the amendment below). **Amended**: 2026-10-21 (issue #227): `sprint_changelog_pr: false` switches the changelog PR off for projects that write `CHANGELOG.md` at release time (see the second amendment below).

## Context

`git-orchestration` Section 6 told every PR that changes behavior to add its own entry under `## [Unreleased]` in `CHANGELOG.md`. Every such PR inserts at the same place, directly below that heading, so two PRs opened from the same base conflict there:

- **#49 and #50** were both opened from base 9f7e522, and both added a subsection directly under `## [Unreleased]`. After #49 merged, #50 conflicted on `CHANGELOG.md`, needed a rebase, and, because a rebase gives a PR a new head, a fresh review verdict and a new CI run (template ADR
  0007) before it could merge.
- In the sprint model (`agent-delivery` Section 7) up to three Implementers open ticket PRs into one sprint branch at the same time. Under the old rule every pair of them would collide the same way, and each collision costs a rebase, a CI run, and a review round, on a file no ticket owns.

## Decision

1. **Ticket PRs into a sprint branch do not edit `CHANGELOG.md`.** Each carries its proposed entry, already in its Keep a Changelog group, in a `## Changelog` section of its PR body (`git-orchestration` Section 5 template), or `None` when no behavior changes.
2. **The Integrator writes the sprint's entries.** Before opening the sprint PR (into `dev`, or into `proto/<name>` in `prototype` mode), it collects the Changelog sections of the ticket PRs merged into the sprint branch and writes them under `## [Unreleased]` in one `docs(changelog)` commit. One writer per sprint means no conflict within the sprint, and the sprint PR is where the maintainer reads the sprint's changes as a whole. As amended, that commit reaches the sprint branch through its own PR (see "Amendment" below).
3. **A PR adds its own entry only when its changes have none yet.** A hotfix or a standalone fix straight into `dev` or `main` has no Integrator, so it commits its entry under `## [Unreleased]` itself. A sprint PR gets its entries from the Integrator. A `proto/<name>` → `dev` PR and the release PR `dev` → `main` add none: their changes already have entries, written by the sprint Integrators, and the release PR only renames `## [Unreleased]`.
4. **Release is unchanged.** At release `## [Unreleased]` is renamed to the version, and the version and changelog check in the template CI still requires an `## [Unreleased]` or `## [<version>]` heading.

## Amendment (2026-10-06): the Changelog Lands Through a PR

The original rule 2 had the Integrator commit the entries straight onto the sprint branch. The template's sprint-branch rulesets (`.agents/rulesets/sprint-branches.json` and `sprint-branches.supervised.json`) require pull requests on `feat/sprint-*`, so a project that applies them could not follow it without a ruleset bypass. Rule 2 now reads:

- The Integrator verifies the sprint tip with the gates, cuts `docs/sprint-<N>-changelog` from the sprint branch, writes the entries in one `docs(changelog)` commit there, and opens a PR into the sprint branch that lists the ticket PRs it covers.
- That PR merges like a ticket PR in the delivery mode: the maintainer merges it in `supervised` mode, the merge helper after a review verdict in `delegated` and `prototype` mode.
- After it merges, the Integrator opens the sprint PR. No step pushes to the sprint branch, `dev`, or `main` directly, and the Integrator merges nothing.

Where a runtime adapter defines agents, the Integrator gets its own definition, separate from the Implementer's. The other rules are unchanged. A ruleset bypass for the Integrator was not chosen: it would let an agent write to the sprint branch without a review or the Quality Gate.

## Amendment (2026-10-21, issue #227): a Switch for the Changelog PR

Some projects generate `CHANGELOG.md` at release time from the merged PRs with their own release step. For them the changelog PR duplicates that step and conflicts with it, and a project overlay (template ADR 0015) only adds rules, so it cannot drop a template step: each such project departed from the template by a maintainer decision repeated in every Integrator brief.

`.agents/config.json → "sprint_changelog_pr"` now takes `true` or `false`; an absent key means `true`, so rule 2 and the first amendment are unchanged by default.

- **`false`**: the Integrator skips the changelog PR and goes from the sprint verification to the acceptance review and the sprint PR. Rule 1 still holds: ticket PRs carry their entry in a `## Changelog` section of the body, and so does the sprint PR. Those sections are what the project's release step reads to write `CHANGELOG.md` at release time. Gate `route` of `scripts/agent_merge.py` refuses a `docs/sprint-<N>-changelog` PR, so a changelog PR opened by an Integrator that missed the switch does not merge.
- **Any other value** (a string such as `"false"`, a number, `null`): gate `route` refuses every PR, and `scripts/install.sh` stops before it changes a file. A switch that is not a boolean is read as neither value.
- The merge helper reads the switch from the same `.agents/config.json` as its other gates, never from the PR head, so a PR cannot turn the route on or off for itself.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep one entry per PR and rebase on conflict | The status quo: each conflict costs a rebase, a CI run, and a new review verdict, and parallel tickets make conflicts the normal case. |
| Per-PR changelog fragment files (one file per PR under a fragments directory, assembled into `CHANGELOG.md` at release, as towncrier or changesets do) | Removes conflicts too, but adds a directory convention, an assembly script, and a release step to the template and to every project, and `[Unreleased]` no longer shows what `dev` contains between releases. The sprint PR already gives one natural point to assemble the entries. |
| Append entries at the end of `[Unreleased]` instead of the top | Parallel appends still touch the same lines and conflict in git, and entries end up unordered by group. |
| Let the Lead write entries as each ticket PR merges | A push to the sprint branch after every merge moves its head and forces the open ticket PRs to rebase, which is the cost this decision removes. |

## Consequences

**Positive**:
- Ticket PRs in one sprint no longer conflict on `CHANGELOG.md`, so a merge does not force the other open ticket PRs into a rebase and a new review for that file.
- Each entry is still written by the ticket's author, in the PR the reviewer reads; the Integrator copies it, and can merge entries that touch the same area.

**Negative / Trade-offs**:
- Between a ticket's merge and the sprint PR, the sprint branch's `CHANGELOG.md` does not show the ticket; the merged ticket PR bodies are the record until then.
- The Integrator must collect every merged ticket PR; a missed one leaves an entry out. The sprint PR's ticket list is the checklist.

## Validation

- Two ticket PRs into one sprint branch that follow the skill change no line of `CHANGELOG.md`, and both bodies carry a Changelog section.
- The sprint PR into `dev` adds one entry per ticket under `## [Unreleased]`.
- The template CI's version and changelog check passes on both.

## References

- [ADR 0007](./0007-verified-agent-merges.md): a new head needs a new review verdict.
- [ADR 0008](./0008-delivery-modes.md): the Integrator and the sprint PR in each mode.
- `git-orchestration` skill, Sections 5 and 6; `agent-delivery` skill, Section 2.
- Issue #53 (this change); PRs #49 and #50 (the conflict).
- Issue #64 (the amendment: the changelog lands through a PR into the sprint branch).
- Issue #227 (the second amendment: `sprint_changelog_pr`); [ADR 0015](./0015-project-delivery-overlay.md).
