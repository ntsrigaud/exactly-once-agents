# 0028: The Installer Updates Every Earlier Default Protected Paths List

**Date**: 2026-10-25
**Status**: Accepted — Amends [0025](./0025-installer-and-pr-checks-are-protected.md), [0026](./0026-reviewer-base-check.md)

## Context

Template ADR 0025 (Decision 2) has `scripts/install.sh --update` add the template default's other entries only to a list that, after the #229 required step, holds exactly the required entries: the 9-entry default of 0.18.0. Any other list is kept, with a notice naming the entries it lacks. Installs from `dev` since #332 wrote a 12-entry default (the nine plus `scripts/install.sh`, `scripts/install_migrations.json`, and `scripts/pr_checks.py`), and #361 added `scripts/review_base.py` to the default (template ADR 0026, Decision 9). A project that never changed its 12-entry list would therefore be kept and told to add `scripts/review_base.py` by hand, which contradicts the installer's own comment and leaves every project on an intermediate default behind (found in the review of #361, #358).

## Decision

Maintainer decision, 2026-10-25 (fix before v0.19.0).

1. **Any earlier default.** `--update` treats a project list that, after the #229 required step, equals any earlier template default, in any order, as a default the project never changed, and adds the missing current default entries after its own. Any other list is kept as it is, with the notice of template ADR 0025, Decision 2.
2. **One place.** The earlier defaults are `EARLIER_DEFAULT_PROTECTED_PATHS` in `scripts/agent_merge.py`, next to `REQUIRED_PROTECTED_PATHS` and `DEFAULT_PROTECTED_PATHS`: a plain literal, oldest first, which the installer reads with `ast.literal_eval`. Every change to the default list appends the previous list there.

For a 12-entry default list, the consequence in template ADR 0026 that a project may need to add `scripts/review_base.py` by hand no longer holds. The rest of template ADRs 0025 and 0026 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep template ADR 0025's rule | A project on any intermediate default silently falls behind each later default, with a notice it did not cause. |
| Record the default's version in the config | A new config key and a migration for what the list itself already shows. |

## Consequences

**Positive**:
- A list the project never changed follows every later default.

**Negative / Trade-offs**:
- Upgrading: a project whose list equals an earlier default (the 9-entry 0.18.0 list or the 12-entry list from `dev`) gains the missing entries on its next update.
- Each change to the default must append the previous list; a test checks that the first entry is `REQUIRED_PROTECTED_PATHS` and that the last plus the new entries is the current default.

## Validation

`tests/test_install.py`: a 9-entry and a 12-entry default (in any order) gain the missing entries, a changed list is kept with the notice, and `--dry-run` shows the same outcome. `.agents/policy/tests/test_agent_merge.py` pins `EARLIER_DEFAULT_PROTECTED_PATHS`.

## References

- [Template ADR 0025](./0025-installer-and-pr-checks-are-protected.md), Decision 2; [0026](./0026-reviewer-base-check.md), Decision 9 and Consequences; [0027](./0027-protected-paths-fallback-holds-full-default.md).
- Issues #229, #332, #358, #361.
