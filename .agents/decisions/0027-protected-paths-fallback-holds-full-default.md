# 0027: The Helper's Fallback Protects the Full Default, the Installer Requires Only the Core

**Date**: 2026-10-25
**Status**: Accepted — Amends [0025](./0025-installer-and-pr-checks-are-protected.md)

## Context

Template ADR 0025 (Decision 3) left the merge helper's fallback list, used when a config has no `protected_paths`, as the nine entries through `scripts/lib/`, and left to #343 whether it should hold the installer, its migrations, and `scripts/pr_checks.py` too. The installer reads that same list as the entries every project must hold (#229) and adds each one a project's list lacks, so one constant served two purposes: the fallback and the required entries. Adding the three new paths to it would force them into project lists their owners changed (#332).

## Decision

Maintainer decision, Sprint 19 triage (#343).

1. **Two constants.** `scripts/agent_merge.py` defines `REQUIRED_PROTECTED_PATHS`, the nine entries of the 0.18.0 default, and `DEFAULT_PROTECTED_PATHS`, which is those nine plus `scripts/install.sh`, `scripts/install_migrations.json`, and `scripts/pr_checks.py`: the template config's list.
2. **The installer** reads `REQUIRED_PROTECTED_PATHS` for the #229 step. A list the project changed still gains only the nine, and the installer names the three it lacks, as template ADR 0025 Decision 2 says.
3. **The fallback** is `DEFAULT_PROTECTED_PATHS`. A config with no `protected_paths` is no less protected than a fresh install.

The rest of template ADR 0025 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| One list with the three new entries, required of every project | Every edited project list would gain entries without its owner's choice. |
| Keep the nine-entry fallback | A config without the key would let an agent PR change the installer or the PR Hygiene script and merge without the maintainer. |
| Refuse a config with no `protected_paths` | It breaks projects that never set the key. |

## Consequences

**Positive**:
- The fallback and a fresh install protect the same files.
- The installer's required list, and with it every project's edited list, is unchanged.

**Negative / Trade-offs**:
- Upgrading: a project whose config has no `protected_paths` now needs the maintainer to merge PRs that change the three paths. An update writes the key with the full default, so this affects only a config the installer has not rewritten.
- Two constants must be kept in step with the template config; a test checks that the fallback equals its list.

## Validation

`.agents/policy/tests/test_agent_merge.py`: a config without `protected_paths` refuses a PR that changes the three paths, and the fallback equals the template config's list. `tests/test_install.py`: the installer reads `REQUIRED_PROTECTED_PATHS`, and a changed list gains only its nine entries.

## References

- [Template ADR 0025](./0025-installer-and-pr-checks-are-protected.md), Decision 3.
- Issues #229, #332, #343.
