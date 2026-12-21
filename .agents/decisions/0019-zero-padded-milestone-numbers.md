# 0019: Zero-Padded Milestone Numbers

**Date**: 2026-10-21
**Status**: Accepted — Amends [0010](./0010-board-reconciler.md)
**Amended by**: [0035](./0035-release-tag-pattern-setting.md)
**Amended**: 2026-11-09 (issue #613): a hotfix milestone takes no `M<nn>`, so `nn` counts planned milestones only, and the board sync reads `Hotfix vX.Y.Z — <Summary>` (see the amendment below).

## Context

Template ADR 0010 (decision 1 of its amendment for issues #126 and #139) names milestones `M<n> <Description> (vX.Y.Z)`, where `n` numbers them in release order so that the board's Sprints view, grouped by milestone, lists releases in order. The reconciler warns on an open milestone whose title does not match `^M\d+ .+ \(v\d+\.\d+\.\d+\)$`.

That order does not hold past nine milestones. GitHub Projects orders the Milestone field and its groups by title, as text, when milestones have no due date, and the template sets none. On 2026-10-21, with ten milestones, the board of this repository listed M1, M10, M2, ... M9 (#271): `M10 Governance follow-ups (v0.17.0)` sorted second instead of last. `gh api .../milestones` listings sorted by title show the same order.

The version-first form that #126 replaced (`vX.Y.Z: <description>`) breaks the same way: as text, `v0.10.0` sorts before `v0.9.0`.

## Decision

1. Milestones are named `M<nn> <Description> (vX.Y.Z)`: the number is zero-padded to two digits (`M01` ... `M99`), so text order equals release order, for example `M10 Governance follow-ups (v0.17.0)` after `M09 Subscriber stability (v0.16.0)`. The description and the parentheses, which hold only the release version, are unchanged.
2. The reconciler's warning pattern becomes `^M\d{2,} .+ \(v\d+\.\d+\.\d+\)$`, replacing `^M\d+ .+ \(v\d+\.\d+\.\d+\)$` in 0010. Its warning names the expected form and, for a title that only lacks the padding (`M7 Review loop (v3.8.0)`), the padded title to rename it to.
3. The reconciler also warns when open milestones mix number widths (`M7` and `M10`, or `M99` and `M100`), which is what breaks the order.
4. Release matching is unchanged: a release still finds its milestone by the `(vX.Y.Z)` suffix (or the version-first prefix), so unpadded titles keep closing on release.
5. A project that reaches M100 renames its milestones to three digits once; the width warning names them until it does.

Each milestone is renamed with `gh api -X PATCH repos/<owner>/<repo>/milestones/<number> -f title='M01 <Description> (vX.Y.Z)'`; renaming closed milestones too keeps closed groups in order.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Due dates on milestones | Unknown when a milestone is created, and not every view or listing sorts by them. |
| Version first (`vX.Y.Z: <description>`) | Text order breaks at `v0.10`, and #126 already chose the `M` count first. |
| Zero-pad the version (`v0.010.0`) | Not a valid release tag, and the parentheses must name the tag a release closes. |
| Three-digit padding from the start (`M001`) | Longer titles for a case few projects reach; the width warning covers the rename when one does. |

## Consequences

**Positive**:
- Milestones sort in release order by title alone, on the board and in listings, up to M99.
- The warning says which title to rename to, so the rename is one command per milestone.

**Negative / Trade-offs**:
- Existing projects rename their milestones once, open and closed; until they do, every run warns about each open unpadded milestone and about mixed widths.
- A project past M99 renames every milestone again, to three digits.

## Validation

`components/project-sync/tests/test_project_sync.py` covers the padded pattern, the suggested title for a one-digit number, no suggestion for a title padding does not fix, the mixed-width warning (and none for equal widths), release matching of an unpadded title, and the warnings in a workflow run. `.agents/policy/tests/test_release_issue_rule.py` checks that the skills state the `M<nn>` form.

## Amendment: Hotfix Milestones Take No Number (2026-11-09, issue #613)

Decision 1 numbers milestones in release order, and template ADR 0043 decision 6 gave each hotfix a number of that sequence. Seen downstream, the hotfix v0.26.45.1 took `M07` after the planned `M06`, so the next planned release became `M08` and a number no longer told which planned release it is. The maintainer accepted the proposal of #613 in the M18 triage (addendum 4), 2026-11-09, together with the amendment of template ADR 0043 of the same date:

1. **`nn` counts planned milestones only** (amends decision 1). A hotfix milestone is titled `Hotfix vX.Y.Z+1 — <summary>` and takes no `M<nn>`, so the next planned milestone keeps the next number. GitHub Projects sorts it by title before the `M<nn>` milestones, which stay in release order among themselves.
2. **The board sync reads the hotfix form** (amends decisions 2 and 4). Its milestone name check accepts `Hotfix vX.Y.Z — <Summary>` beside `M<nn> — <Description> (vX.Y.Z)`, and names both forms in its warning; the width warning counts only `M<nn>` titles. Release matching reads the version after `Hotfix ` as it reads the `(vX.Y.Z)` suffix, so the hotfix's tag closes its milestone. A release version may have four parts (`v0.26.45.1`) in every form.

Validation: `components/project-sync/tests/test_project_sync.py` (`HotfixMilestoneNameTest`, `MilestoneNameTest`) and `.agents/policy/tests/test_release_issue_rule.py` (`HotfixMilestoneNumberRuleTest`).
