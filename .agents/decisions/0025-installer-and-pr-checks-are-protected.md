# 0025: The Installer and the PR Hygiene Script Are Protected by Default

**Date**: 2026-10-24
**Status**: Accepted — Amends [0008](./0008-delivery-modes.md), [0014](./0014-verdict-provenance.md)
**Amended by**: [0026](./0026-reviewer-base-check.md), [0027](./0027-protected-paths-fallback-holds-full-default.md), [0028](./0028-installer-updates-every-earlier-default.md), [0029](./0029-kept-list-notice-names-only-new-defaults.md)

## Context

Template ADR 0008 (Decision 2) has gate `protected` of `scripts/agent_merge.py` refuse an agent PR that touches `protected_paths`, by default the agents' own rules and CI. Template ADR 0014, in its section "Amendment: approvals across identical rebases" (item 5), added `scripts/lib/` to that default in three places: the helper's built-in list (`DEFAULT_PROTECTED_PATHS`), the template config, and the installer, which since #229 adds every entry of the helper's list that a project's list lacks.

Two scripts outside that list decide what the protected files hold and whether a PR follows the rules. `scripts/install.sh` writes `.agents/`, `.claude/`, `.github/`, and the contract files on every update, with `scripts/install_migrations.json` naming the config keys it adds; and the PR Hygiene job runs `scripts/pr_checks.py` on every pull request. An agent PR could change either and merge through the helper without the maintainer, and the next update or PR check would then do what the change says (#332, found in the reviews of Sprints 16 and 17). `scripts/governance_check.py` only reads and reports, and is run by hand.

## Decision

1. **The default list.** The template's default `protected_paths` also holds `scripts/install.sh`, `scripts/install_migrations.json`, and `scripts/pr_checks.py`. It does not hold `scripts/governance_check.py` (maintainer decision, Sprint 18 triage, 2026-10-24). A fresh install copies the template's `.agents/config.json`, so a new project starts with these entries. The `scripts/install_migrations.json` entry protects the file in the template repository itself: the installer reads that file from the template directory and does not copy it, so projects do not receive it and the entry has no effect there. `scripts/install.sh` and `scripts/pr_checks.py` are installed, so their entries apply in projects.
2. **Updates.** `scripts/install.sh --update` first adds the helper's required entries (#229, unchanged). It then adds the template default's other entries only to a list that, after that step, holds exactly the required entries in any order: the previous default, which the project never changed. Any other list is kept as it is, and the installer prints a notice naming the default entries it lacks, so the project adds them by hand.
3. **The helper's fallback.** `DEFAULT_PROTECTED_PATHS` in `scripts/agent_merge.py`, used when a config has no `protected_paths` and read by the installer as the required entries, stays the list through `scripts/lib/`. Whether it should hold the new entries too is tracked in #343.

The current default list is the `protected_paths` value in the template's `.agents/config.json`, shown in the README's configuration section; this ADR records why the three entries joined it, not the list itself. The rest of template ADR 0008 Decision 2 and of template ADR 0014 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Add the entries to every project's list on update, as the required entries are | A project that edited its list chose what it protects; the installer reports the gap instead of rewriting the list. |
| Add `scripts/governance_check.py` too | It reads the repository's rules and reports drift; nothing runs it on a merge or an update, so a change to it cannot change what agents may merge. |
| Add the entries to `DEFAULT_PROTECTED_PATHS` in this change | The installer reads that list as the entries every project must hold, so every edited project list would gain them without its owner's choice; #343 decides the fallback separately. |
| Protect all of `scripts/` | Many scripts are project-owned or changed by ordinary tickets; the maintainer would have to merge every such PR. |

## Consequences

**Positive**:
- An agent PR that changes the installer, its migrations, or the PR Hygiene script needs the maintainer's merge.
- A project that kept the default list gains the entries on its next update without editing its config.

**Negative / Trade-offs**:
- A project that edited its list must add the entries by hand, as it did `scripts/lib/`.
- Until #343 is resolved, a config without `protected_paths` falls back to the shorter list in the helper.

## Validation

`tests/test_install.py` (`DefaultProtectedPathsTest` and `RequiredProtectedPathsTest`): the template default holds the three entries and not `scripts/governance_check.py`; a fresh install writes the default; an update adds the entries to the previous default in any order; a list with an entry of the project's own, or missing one default entry, is kept on every update and the missing entries are named.

## References

- [Template ADR 0008](./0008-delivery-modes.md), Decision 2: gate `protected`.
- [Template ADR 0014](./0014-verdict-provenance.md), section "Amendment: approvals across identical rebases", item 5: where the default entries live.
- Issues #229, #332 and its Sprint 18 triage, #334, #343.
