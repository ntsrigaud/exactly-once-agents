# 0062: The Merge Helper Logs `queued` and `unknown` Outcomes

**Date**: 2026-11-19
**Status**: Accepted — Amends [0014](./0014-verdict-provenance.md)

## Context

Decision 4 of the amendment of 2026-10-17 to [template ADR 0014](./0014-verdict-provenance.md) gave the decision log of `scripts/agent_merge.py` four values: `merged`, `refused`, `dry-run`, and `error`. Issue #759 (merged in #780) made the helper read the PR back after `gh pr merge`, because GitHub can answer before the PR shows merged, or after only queueing it. That read-back has outcomes the four values do not name: a PR still open with auto-merge on, and a PR in a state the helper cannot call merged. Without a name, a Lead reading a run that did not print `MERGED` cannot tell whether to wait, to look, or to merge again.

## Decision

1. **Two more log values.** Decision 4 of that amendment gains two values for `decision`, written by a real run after `gh pr merge` succeeds and after the bounded read-back (`MERGE_READS` reads, `MERGE_WAIT_SECONDS` apart: 3 reads, 5 s apart):
   - `queued`: the last read shows the PR still `OPEN` with auto-merge on (`autoMergeRequest` set).
   - `unknown`: any other state the read-back finds: `OPEN` without auto-merge (the helper's detail says "in a merge queue, or not merged yet", because `gh pr view` cannot show a merge-queue entry), `MERGED` at a head other than the checked one, `CLOSED`, or a read that fails.

   A read of `MERGED` at the checked head still logs `merged`. A read of `MERGED` at another head, or of `CLOSED`, ends the reads at once, since neither changes.
2. **Output and exit code.** A run that ends `queued` or `unknown` prints `QUEUED  merge: PR #<n> at <sha12>: <detail>; read `gh pr view <n>` before acting on it as merged` (`UNKNOWN` in its place for the other value) and exits 1. It posts no audit comment and prints no `MERGED` line. Only `merged` posts the audit comment and exits 0.
3. **Written only after the read-back.** Nothing is logged between `gh pr merge` and the read-back, so a run that dies there logs nothing and claims nothing; the next run reads the state, and gate `state` refuses a merged PR.
4. **A late merge gets no audit comment.** A PR that merges only after the read-back ends its run as `queued` or `unknown`, so the helper posts no audit comment for it. The Lead posts nothing by hand. A later dry run (`python3 scripts/agent_merge.py <n> --dry-run`) reports the PR as already merged: `REFUSED state: the pull request is not open (MERGED)`, then `next: nothing: the PR is already merged`.
5. **What an agent does.** After `queued`, GitHub merges the PR when its conditions hold: the Lead waits, then reads the PR again with `gh pr view <n>`. After `unknown`, the Lead reads `gh pr view <n>` and acts on the state shown. `agent-delivery` Section 7 step 5 says so. Neither value is a refused gate, and neither means the merge failed.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Log `merged` whenever `gh pr merge` exits 0 | GitHub can answer before the PR shows merged, or queue it; a `merged` line over an open PR would let the Lead act on a merge that did not happen. |
| Poll until the PR merges | The wait has no bound under a merge queue or a pending auto-merge, and a run must end within the Lead's foreground limits. |
| Post the audit comment later, from a second helper run | The comment states the gates that passed at the merge; a second run would judge a PR that no longer passes gate `state`. |
| Reuse `error` or `refused` for these outcomes | Both mean nothing was merged, which these runs do not know. |

## Consequences

**Positive**:
- A run that does not print `MERGED` says whether the PR is queued or in a state the helper cannot call merged, and the log keeps the line.
- No audit comment claims a merge GitHub has not shown at the checked head.

**Negative / Trade-offs**:
- A merge that lands after the read-back has no audit comment on the PR; the decision log and the merge commit remain the record.
- The Lead reads the PR state by hand after `queued` or `unknown`.

## Validation

The tests of `scripts/agent_merge.py` cover the read-back outcomes (#759). A Lead whose run ends `QUEUED` or `UNKNOWN` follows `agent-delivery` Section 7 step 5.
