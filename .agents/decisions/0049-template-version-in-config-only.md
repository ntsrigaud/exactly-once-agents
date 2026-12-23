# 0049: A Project Records the Template Version Only in `template_version`

**Date**: 2026-11-02
**Status**: Accepted
**Amended**: 2026-12-22 (issues #1614, #1456): the Validation's `UpdateReportTest` cases are in `tests/test_install_report.py` (see the amendment below).

## Context

`scripts/install.sh` copied the template repository's own root `VERSION` into every project (`TEMPLATE_FILES`) and recorded its hash in `.agents/template-manifest.json`, so the file was template-owned. The same version was also written to `.agents/config.json → template_version`: two copies of one fact, and nothing in the project's `VERSION` said it was the template's.

By common convention, and in most packaging tools, a root `VERSION` file is the version of the repository it sits in. The release steps followed that reading: `git-orchestration` Changelog rule 4 and the hotfix lane told a project to bump `VERSION` at release, and the `agile-workflow` release Definition of Done named `VERSION` with `template_version`. A project that followed them overwrote the template's version with its own: the manifest then reported the file as locally edited, the next update stopped on it, and the project's release tooling could read the template's version as the project's. ntsrigaud/paddock found it while releasing v0.4.0 (paddock#456, paddock#457): its `VERSION` held `0.21.0`, the template version (#511).

Maintainer decision (M16 triage, 2026-11-02, recorded on #511): as proposed in the issue.

## Decision

1. **One record in a project.** `.agents/config.json → template_version`, which the installer already writes, is the one record of the template version in a project. The installer no longer installs a root `VERSION`: it is not in `TEMPLATE_FILES`, and the manifest no longer lists it.
2. **The template keeps its own `VERSION`.** The template repository's root `VERSION` stays the single source of its version: the installer reads `${TEMPLATE_DIR}/VERSION`, and the template's CI checks that `VERSION`, its `template_version`, the installer, and `CHANGELOG.md` agree. A project's installed copy of the installer, which has no `scripts/install_migrations.json`, never reads the project's `VERSION`: it reports the `template_version` its install recorded (`--version`) and still stops an update with the command to run from a template checkout.
3. **Migration on update.** When an update finds a root `VERSION` in a project, it compares its content, whitespace removed, with the `template_version` the manifest recorded at the last install:
   - equal: an untouched template copy, which Step 3 removes and reports (`Removed VERSION: ...`);
   - any other content: the project's own file, left unchanged and reported (`Kept VERSION: ...`);
   - no manifest (installed before v0.18.0): nothing records the copy's version, so the file is left unchanged and the report says to delete it if it holds the template's version.

   `--dry-run` reports the same decision (`Would remove VERSION`, `Would keep VERSION`) and writes nothing. A fresh install leaves a project's existing `VERSION` alone and says nothing.
4. **Skills.** The release steps (`git-orchestration` hotfix lane and Changelog rule 4) and the `agile-workflow` release Definition of Done bump the project's version file, if it has one, and say that `template_version` is the template's version, bumped only by a release of the template itself. A project without a version file still has nothing to bump and opens no version-bump PR.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep the copy and rename it (`.agents/TEMPLATE_VERSION`) | A third record of the same fact; `template_version` already holds it and the installer already keeps it current. |
| Keep the copy and tell projects not to edit it | The convention that a root `VERSION` is the repository's own is stronger than a note; paddock's release tooling read it as such. |
| Remove every project `VERSION` on update | Deletes a file the project owns: one whose content differs from the recorded template version is the project's. |
| Compare with the manifest's recorded hash | The content check covers the same untouched copy and also states its reason in terms the maintainer can verify (the version it holds). |

## Consequences

**Positive**:
- A project's root `VERSION` means the project's version, and following the release steps never overwrites the template's.
- An update no longer stops on a `VERSION` the project bumped as a local edit of a template file.

**Negative / Trade-offs**:
- A project script that read `VERSION` as the template version must read `.agents/config.json → template_version`; the release notes carry this as an upgrade note.
- A project installed before v0.18.0, without a manifest, keeps its template copy until the maintainer deletes it.

## Validation

- `tests/test_install_update.py` (`UpdateReportTest`): a fresh install creates no `VERSION` and records `template_version`; the manifest lists no `VERSION`; an update removes an untouched copy and keeps a changed or empty one, saying which; the dry run reports both decisions and writes nothing. `UpdateSourceTest`: the installed copy reports the recorded template version over a project `VERSION` and stops an update as before.
- `.github/workflows/template-ci.yml`, Validate Installer Lifecycle: a fresh install writes no root `VERSION`.

## Amendment: The Validation Names the Test Files as They Are (2026-12-22, issues #1614, #1456)

Sprint 80 split the installer tests by subject (#1354, PR #1450): `UpdateReportTest` moved from `tests/test_install_update.py` to `tests/test_install_report.py`, while `UpdateSourceTest` stayed. The first Validation item reads with that path: `tests/test_install_report.py` (`UpdateReportTest`) holds the fresh-install, manifest, update, and dry-run cases, and `tests/test_install_update.py` (`UpdateSourceTest`) the installed copy's version. The decision is unchanged.
