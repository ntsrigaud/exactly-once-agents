# 0030: The Installer Compares Any Template Version With One Parser

**Date**: 2026-10-26
**Status**: Accepted — Amends [0029](./0029-kept-list-notice-names-only-new-defaults.md)

## Context

Template ADR 0029 (Decision 3) had the kept-list notice treat a `template_version` that is 1.x or later as unknown, and the new-settings report had its own copy of that rule. After a real 1.0.0 release, every project would be treated as unknown on every update and told about every setting and default entry again (#396). Two parsers also meant the two reports could disagree.

## Decision

Lead decision, Sprint 22 (#396), approved by the maintainer.

1. **One parser.** The new-settings report and the kept-list notice read the project's `template_version` with one parser, as semantic `MAJOR.MINOR.PATCH` numbers.
2. **Renumbered releases.** The numbers 1.0.0 to 3.8.0 written before the renumbering (#238) translate to their 0.x numbers through the `renumbered_versions` table in `scripts/install_migrations.json` while the template's own `VERSION` is below 1.0.0. Once it is 1.0.0 or later, they count as unknown, because a project on 2.2.1 may be on the old or on a real release.
3. **Unknown means all.** Only a version that is missing, unparsable, a placeholder, or "unversioned" (or one counted unknown by Decision 2) names every missing entry. This replaces the "not 0.x" clause of template ADR 0029, Decision 3.

The rest of template ADR 0029 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep treating 1.x and later as unknown | Misfires for every project after a real 1.0.0. |
| Always translate the old numbers | Reads a real 1.x release as a 0.x one. |

## Consequences

**Positive**:
- Versions compare the same way in both reports, before and after 1.0.0.

**Negative / Trade-offs**:
- A future stable release numbered like one of the old 1.0.0 to 3.8.0 releases collides with the table, and its projects get the full report on each update. For the maintainer: choose a stable number outside that range, or accept this.
- The table must stay in step with the CHANGELOG numbering table; a test pins them.

## Validation

`tests/test_install.py`: numeric ordering across 0.x and 1.x; each old number translates while the template is 0.x and is unknown from 1.0.0; unknown forms; the notice and the report read the same versions; the JSON table equals the CHANGELOG table.

## References

- [Template ADR 0029](./0029-kept-list-notice-names-only-new-defaults.md), Decision 3.
- Issue #396; renumbering #238.
