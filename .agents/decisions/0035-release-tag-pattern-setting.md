# 0035: A Release Tag Message Follows the Configured Pattern

**Date**: 2026-10-29
**Status**: Accepted — Amends [0019](./0019-zero-padded-milestone-numbers.md)
**Amended by**: [0037](./0037-github-release-for-every-tag.md), [0041](./0041-one-release-standard.md)

## Context

Template 0.20.0 (#400) fixed one release tag message, `Release v<version> — <milestone description>`: the title of the milestone the release closes, without its `M<nn>` number and its `(vX.Y.Z)` version. `scripts/release_tag.py` checks that form when `release_tag_check` is true, and the policy's tag asks name it.

A downstream project (ntsrigaud/Neo, template 0.20.0) decided otherwise on 2026-10-26: a release tag message is its milestone's title, verbatim. Its milestones are named `M<nn> — <Description> (vX.Y.Z)`, with an em dash after the number (`M06 — Reliable full-auto and delegation (v0.10.0)`), and tag `v0.10.0` carries exactly that string, so the board, the milestone list and `git tag -n` show one name. Under 0.20.0 such a project cannot turn on `release_tag_check` (#419).

Template ADR 0019 names milestones `M<nn> <Description> (vX.Y.Z)`, without the dash. The board sync's pattern happens to accept the dash form, but its documented form, its warning text and the skills name only the form without it.

## Decision

Maintainer decision, M14 triage, 2026-10-29 (#419).

1. **A project setting picks the tag message pattern.** `.agents/config.json → release_tag_pattern` takes `"release-dash"` or `"milestone-title"`. `"release-dash"`, the default, is the 0.20.0 form, unchanged; the template's own tags keep it, and a project that changes nothing on update keeps it too. With `"milestone-title"`, the tag message is the milestone title verbatim, `M<nn> — <Description> (vX.Y.Z)`: `M`, a number zero-padded to at least two digits, an em dash (U+2014) with one space on each side, a one-line description that does not end with a period, and the release version in parentheses. The same string is the GitHub Release title from 1.0.0. The installer adds the key with its default and reports it as a new setting of 0.21.0.
2. **One check, parameterised by the setting.** `scripts/release_tag.py <version> ["<message>"] [--milestone "<title>"]` reads `release_tag_pattern` and checks the message against it; its exit codes are unchanged (0 match, 1 no match or no annotated tag, 2 usage error, now also an unreadable config or an unknown value). Under `"milestone-title"`: with `--milestone`, the message must equal the title exactly; without it, the message must read `M<nn> — <Description> (v<version>)`; pre-release versions (`0.1.0-alpha`) are accepted, named in full in the title; and the title's version must be the tag's, except that a patch release takes its parent milestone's title, so the title may name an earlier patch of the same `MAJOR.MINOR` (`v0.21.0` for tag `v0.21.1`). The old milestone form without the dash is not a tag message under `"milestone-title"`.
3. **Milestones are named with the em dash; the old form stays accepted.** This amends decision 1 of template ADR 0019: a milestone is named `M<nn> — <Description> (vX.Y.Z)`, the zero-padding unchanged. The board sync documents this form in its warnings and accepts the earlier `M<nn> <Description> (vX.Y.Z)` without a warning, so projects rename at their own pace; its padded-title hint keeps the dash when the title has one. Its warning pattern (decision 2 of 0019) becomes `^M\d{2,} (?:— )?(?!—)\S(?:.*\S)? \(v\d+\.\d+\.\d+\)$`, which also names a dash with no description. Release matching (decision 4 of 0019) is unchanged.
4. **The rules name both patterns.** `git-orchestration` (Post-Merge Release Publishing) and the `agile-workflow` Definition of Done for Releases state both patterns and the setting that picks one; the policy's tag creation and tag push asks name both. Earlier tags stay as they are; retitling them is optional and maintainer-only.

The rest of template ADR 0019 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Replace `release-dash` with the milestone title for everyone | Every project, and the template's own tags, would change their tag message on update. |
| A milestone number prefix on `Release v<version>` (the first form of #419) | Still differs from the milestone's name, which is what the downstream project wants the tag to show. |
| A second script for the milestone-title check | Two code paths for one check; the setting selects the pattern inside one. |
| Require the dash form in the board sync at once | Warns on every open milestone of every project until it renames them all. |

## Consequences

**Positive**:
- A project can make its tags, milestones and board read the same name, and still use `release_tag_check`.
- No project changes anything on update: the default keeps 0.20.0's behaviour.

**Negative / Trade-offs**:
- Two documented tag message patterns, and the skills and policy name both.
- Two accepted milestone forms during the transition; the board sync does not tell a project which one to use.
- Under `milestone-title`, a patch release's tag repeats its parent milestone's version in its message (`v0.21.1` reads `... (v0.21.0)`).

## Validation

`.agents/policy/tests/test_release_tag.py`: both patterns, release-dash as the default and for a config without the key, a message equal to the title, a missing number, a one-digit number, a hyphen or an en dash instead of the em dash, a version other than the tag's, a trailing period, a newline, the old milestone form (accepted by the board sync, rejected for a tag), pre-release versions, a patch release with its parent's title, an unknown or unreadable setting (exit 2), and the tag asks naming both patterns. `components/project-sync/tests/test_project_sync.py`: the dash form and the old form accepted, the padded-title hint keeping the dash, a dash with no description warned. `tests/test_install.py`: the key's default, a configured value kept, the 0.21.0 new-setting report, a listed and an unlisted interactive answer, and a malformed `choice` migration row.

## References

- [Template ADR 0019](./0019-zero-padded-milestone-numbers.md).
- Issues #400 and #419.
