# 0041: One Release Standard for Every Project

**Date**: 2026-10-31
**Status**: Accepted — Amends [0035](./0035-release-tag-pattern-setting.md), [0037](./0037-github-release-for-every-tag.md)

## Context

Template ADR 0035 added `.agents/config.json → release_tag_pattern`, so a project could pick its release tag message: `"release-dash"`, the default and the 0.20.0 form `Release vX.Y.Z — <milestone description>`, or `"milestone-title"`, the milestone title verbatim, `M<nn> — <Description> (vX.Y.Z)`. Template ADR 0039 then gave every GitHub Release one title, `<Project> — <Description> (vX.Y.Z)`, for every project. The template's own milestones were renamed to the em dash form (#456), and its tags take the milestone title from v0.22.0.

Two tag message forms left the template with two documented procedures, a setting to explain in `setup`, the README and the skills, and a default that no longer matched what the template itself does. Reviewing PR #473, the maintainer decided that the template keeps one release standard for every project, not a choice of two (#456).

## Decision

Maintainer decision, recorded on #456 while reviewing PR #473, 2026-10-31.

1. **One standard.** Every milestone and every release tag message is `M<nn> — <Description> (vX.Y.Z)`, with an em dash (U+2014) and one space on each side; every GitHub Release title is `<Project> — <Description> (vX.Y.Z)` (template ADR 0039). So milestone `M15 — Hotfix lane and release standards (v0.22.0)` tags `v0.22.0` with exactly that string, and its Release is titled `Skills — Hotfix lane and release standards (v0.22.0)`. The milestone-title rules of template ADR 0035 decision 2 stand: a zero-padded number, a pre-release named in full, a patch release under its parent milestone's title.
2. **`release-dash` is retired, as a setting value and as the project default.** `scripts/release_tag.py` checks only the milestone-title form for new tags; a `Release vX.Y.Z — ...` message fails the check. This replaces decision 1 of template ADR 0035 and the `release-dash` half of its decision 2.
3. **The `release_tag_pattern` key is removed, not kept with one value.** Once `release_tag.py` checks one form, nothing reads the key: the policy's tag asks name the form as text, and the board sync and `release_notes.py` never read it. A setting with one allowed value asks a question with one answer, and a project that edits it gets either no effect or an error. So the template config, a fresh install, and the migrations table carry no such key, and `release_tag.py` takes no `--config`. `release_tag_check` stays: whether the release steps run the check is still the project's choice, off by default, and a fresh install writes `false` rather than the template's own `true`.
4. **An update migrates.** `scripts/install.sh --update` removes `release_tag_pattern` from a project's config. When it said `"release-dash"`, the update prints a notice that names the change (release tags now carry the milestone title in place of `Release vX.Y.Z — <description>`) and says that existing tags keep their messages; when it said `"milestone-title"`, a shorter notice says the key is gone and nothing changes. A config without the key is not reported. The migration is a removal step in the config writer, like the earlier retired keys, not a new migration type; the `choice` type of template ADR 0035 stays for later settings.
5. **Earlier tags keep their messages.** Pushed tags are never rewritten (template ADR 0038 decision 1). `scripts/release_notes.py --title` still reads both subjects, the milestone title and `Release vX.Y.Z — <Description>`, because the Release titles of the earlier tags, backfilled from v0.15.1 to v0.21.0 (#468), derive from them.

Template ADR 0037 decision 1 still says a Release title is "in the pattern `release_tag_pattern` picks". This ADR supersedes that mention: the key no longer exists, and the title form is the one in decision 1 above (as template ADR 0039 already set). The rest of template ADR 0037 stands.

The rest of template ADR 0035 stands: milestones are named with the em dash and the board sync still accepts the old form without it (decision 3).

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep `release_tag_pattern` with the single value `milestone-title` | Nothing would read it; a one-value setting is noise in every config and invites edits that do nothing. |
| Keep both patterns, with `milestone-title` as the default | Two procedures to document and check, for a choice the maintainer decided projects should not make. |
| Leave a project's `release-dash` value in place on update | Its tags would keep a form the check, the skills and the Release title no longer describe. |
| A new migration type for retired keys | One key; the config writer already removes retired keys, and a type with one user adds schema to validate. |

## Consequences

**Positive**:
- One tag message, one Release title and one procedure in every project; `setup` asks one question fewer.
- A project's milestones, tags and board read the same name, and its Releases read the product name.

**Negative / Trade-offs**:
- A project that kept `release-dash` changes its tag message on the next release after the update; the notice tells it so.
- In such a project, `git tag -n` lists earlier releases in the old form and later ones in the milestone form.

## Validation

`.agents/policy/tests/test_release_tag.py`: the milestone-title form is the only one, a `release-dash` message fails, the pattern constants and `--config` are gone, a config naming `release-dash` is not read, and the tag asks name only the milestone-title form. `tests/test_install.py`: a fresh install writes no `release_tag_pattern`, `release_tag_check: false` and `release_title_name: null`; an update from `release-dash` removes the key with the notice; an update from `milestone-title` removes it without that notice; a config without the key is not reported; the `choice` prompt is tested with a probe row. `tests/test_release_notes.py`: `--title` still reads both tag subject forms.

## References

- [Template ADR 0035](./0035-release-tag-pattern-setting.md), [template ADR 0038](./0038-backfilled-release-titles-and-notes.md), [template ADR 0039](./0039-release-title-and-summary-notes.md).
- Issues #419, #456, #465 and #468; PR #473.
