# 0075: An Orphaned Timestamp Cache of the Checker's Own Tag Passes Check (c)

**Date**: 2026-12-23
**Status**: Accepted — Amends [0070](./0070-enforcement-without-shell-parsing.md) (2026-12-23, #1748, maintainer decision of 2026-12-23)

## Context

Template ADR 0070, decision 3 (c), treats every untracked file under the code directories (`.agents/policy/`, `.grok/hooks/`, `scripts/`) as a change "with one exception": a `__pycache__/<module>.<tag>.pyc` of the checker's own tag whose tracked `<module>.py` passed the hash check. Deleting a tracked Python file leaves its cache behind, with no source to pass. Python never imports such a file: it looks for a sourceless module only as `<module>.pyc` beside the sources, never in `__pycache__/` (PEP 3147). On 2026-12-23, seven caches left by the removed Cursor adapter (template ADR 0071) were findings that blocked every subagent stop until the maintainer deleted them (#1748).

The cache is not harmless forever: a pull, rebase or checkout that restores `<module>.py` makes Python consider it again. A timestamp header is compared with the restored source's mtime and size, and a checked-hash header with its hash, but Python loads an unchecked-hash `.pyc` without comparing it at all. Decision 3 (c) already says so for the first exception.

## Decision

A second exception: an untracked `__pycache__/<module>.<tag>[.opt-<n>].pyc` passes check (c) when `<module>.py` beside that `__pycache__/` does not exist, `<tag>` is the checker's own `sys.implementation.cache_tag`, and its 16-byte header has flags 0 (timestamp-based). Every other orphan stays a finding:

- an unchecked-hash orphan, which a restored source would load without checking;
- a checked-hash orphan, which needs no exemption to be cleaned, so none is given;
- an orphan of another tag, or one too short for a header, whose reading by a later interpreter the checker cannot judge.

A sourceless `<module>.pyc` outside `__pycache__/`, which Python imports, stays a finding, as does every cache whose source exists but did not pass.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep one exception; the maintainer deletes orphans by hand | Every deleted tracked module blocks every subagent stop until then (#1748). |
| Pass every orphan in `__pycache__/` (PR #1750 before review) | A restored source would load a planted unchecked-hash `.pyc` without checking it. |
| Delete orphaned caches in the checker | The check reads state and writes nothing (decision 3). |

## Consequences

**Positive**:
- Removing a tracked module no longer blocks subagent stops; the caches Python writes itself, which are timestamp-based by default, pass.

**Negative / Trade-offs**:
- When a restore brings back `<module>.py`, a planted timestamp orphan whose recorded mtime and size match the restored file loads until the next check, which then compares its code with the verified source and reports it: the window is one Lead command that both restores and imports the module.
- After a `python3` upgrade, orphans of the old tag stay findings, as 0070 already accepts for other caches.
- Template ADR 0074 is reserved for the `git fsck` amendment of ticket 99.1 (#1720), so 0074 is absent until that ticket lands.

## Validation

`.agents/policy/tests/test_integrity.py`, `CompiledCacheTest`: `test_cache_whose_source_does_not_exist_passes`, `test_orphaned_cache_of_another_tag_fails`, `test_orphaned_hash_based_cache_fails`, `test_orphaned_cache_too_short_for_a_header_fails` (PR #1750).

## References

- [template ADR 0070](./0070-enforcement-without-shell-parsing.md), [template ADR 0071](./0071-grok-build-one-interface.md).
- Issue #1748; PR #1750; PEP 3147, PEP 552.
