# 0074: The Lead Runs `git fsck` After Its Pull, Before Any Merge Helper

**Date**: 2026-12-23
**Status**: Accepted — Amends [0070](./0070-enforcement-without-shell-parsing.md) (2026-12-23, #1720, maintainer decision of 2026-12-23)

## Context

Template ADR 0070, decision 3, has the Lead run `git --no-replace-objects pull --ff-only origin <sprint-branch>` as its own command immediately before each agent merge, so that the merge helper which runs is E's. Its open question 16 asked whether an object forged in the shared object store, which every worktree's subagent can write, under the name of one of E's objects reaches the files that pull writes; if so, check (c) and the merge gate were to read E from a fresh clone and the record be amended.

The live check (ticket 97.5, #1715; `docs/enforcement-live-checks.md`, question 16), run by the maintainer in scratch repositories, answered yes. A loose object planted in the Lead's clone under the name of a blob the next fetch brings, with the content `FORGED`, was trusted: `git fetch` and `git --no-replace-objects pull --ff-only` exited 0, and the working-tree file and `git cat-file -p HEAD:<file>` both read `FORGED`. Only `git fsck --no-dangling` reported it, as a `hash-path mismatch` (and a `missing blob`). A full `git fsck --no-dangling` on this repository (25,755 packed and 4,972 loose objects) took 1.94 s. Check (c) still finds the file, since it hashes the file and compares it with the tree entry's name, but only after the pull has written it, and a forged helper can run before any check. Only the loose-object variant was tested, not a rewritten pack entry.

## Decision

Right after its pull, and before any helper runs, the Lead runs `git fsck --no-dangling` in the main checkout as its own command, and stops on any error it prints or a non-zero exit: it merges nothing and reports the output to the maintainer, who inspects the object store. The step sits beside the pull in `agent-delivery` Section 11, for the same reason: it is the Lead's own command, not code a subagent can replace. The rest of decision 3 stands; check (c) is not moved to a fresh clone.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Read E's tree and blobs for check (c) and the merge gate from a fresh clone (open question 16's proposal) | The forged content is already in the files the pull wrote, so a forged helper runs before a check reads any clone; and every merge would pay a clone. |
| Run `git fsck` inside `scripts/agent_merge.py` or `scripts/sprint_sync.py` | Both are checkout code the pull writes: a forged object can replace the script that was to find it. |
| Accept the forged object as decision 5's residual | Detection costs about 2 s per merge, and the maintainer chose it (decision of 2026-12-23). |

## Consequences

**Positive**:
- A forged loose object under the name of an object the pull brings is reported before any helper written by that pull runs.

**Negative / Trade-offs**:
- Each merge takes about 2 s more, growing with the object store.
- Like the pull, the step rests on the Lead's loaded instructions: a Lead that skips it is decision 5's residual, and nothing mechanical checks that it ran.
- A rewritten pack entry is untested: whether `git fsck` reports it is not known.

## Validation

`agent-delivery` Section 11 states the step after the pull. A later live check of the pack-entry variant would confirm or bound it, as question 16's row in `docs/enforcement-live-checks.md` records.

## References

- [template ADR 0070](./0070-enforcement-without-shell-parsing.md), decision 3 and open question 16.
- Issues #1715 and #1720; `docs/enforcement-live-checks.md`, question 16.
