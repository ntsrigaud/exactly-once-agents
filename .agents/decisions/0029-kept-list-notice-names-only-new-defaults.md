# 0029: The Kept-List Notice Names Only Defaults a Newer Release Added

**Date**: 2026-10-26
**Status**: Accepted — Amends [0025](./0025-installer-and-pr-checks-are-protected.md)
**Amended by**: [0030](./0030-installer-compares-any-template-version.md)

## Context

Template ADR 0025 (Decision 2) has `scripts/install.sh --update` keep a `protected_paths` list the project changed and print a notice naming the default entries it lacks. A project that left an entry out on purpose got the same notice on every later update (#383).

## Decision

Lead decision, Sprint 21 (#383), in the sprint scope the maintainer approved (#390).

1. **Only newer entries.** When an update keeps a changed list, the notice names only the missing default entries that a release newer than the project's `template_version` added. The installer reads that version before the update writes the new one.
2. **Where the release is recorded.** The `default_protected_paths` table in `scripts/install_migrations.json` lists the entries each release added to the default beyond `REQUIRED_PROTECTED_PATHS`. The file is template-side and not installed.
3. **Unknown means all.** A version that is missing, unparsable, a placeholder, or not 0.x (the installer treats 1.x and later as unknown), or an entry with no row, names every missing entry, as template ADR 0025 had it.

Template ADR 0028's rule is untouched: a list equal to an earlier default still gains the missing entries. The rest of template ADR 0025, Decision 2, stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| A version per list in `EARLIER_DEFAULT_PROTECTED_PATHS` | It would change the plain list of lists of template ADR 0028, Decision 2, and the 12-entry list maps to no release. |
| A project-side list of declined defaults | A new config key and a migration for what the project's own list already shows. |

## Consequences

**Positive**:
- A project is told about a default entry once, on the update that crosses the release adding it.

**Negative / Trade-offs**:
- Every change to the default list adds a row to the table. `tests/test_install.py` pins the table to the template config's default list, so a missing row fails the tests.

## Validation

`tests/test_install.py`: the table covers exactly the default entries beyond the required ones; an entry left out on purpose is named on one update only; a project on the adding release is not told; an unknown version names every missing entry.

## References

- [Template ADR 0025](./0025-installer-and-pr-checks-are-protected.md), Decision 2; [0028](./0028-installer-updates-every-earlier-default.md).
- Issue #383.
