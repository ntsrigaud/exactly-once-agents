# 0064: Tickets Declare Structured Ownership, and Same-Wave Overlap Is Checked

**Date**: 2026-11-22
**Status**: Accepted
**Amended**: 2026-11-27 (issue #937, ticket #941): how dispatch judges a sibling "merged" (Decision 3 and the amendment below).
**Amended**: 2026-12-20 (issue #1579): when an Implementer changes a path outside its ticket's `**Owns**:` line, and the Lead, not the maintainer, decides each widening (see the amendment below).

## Context

Issue #819 asked for a decomposition protocol and a preflight check so tickets in the same wave declare disjoint file ownership. `agent-delivery` Section 7 step 1 sends the reader to `agile-workflow` Section 2 for ownership, but that section defines no `**Owns**:` line and no overlap rule. `scripts/sprint_preflight.py` reads wave capacity and phase totals from the sprint issue but never compares what each ticket owns.

In this repository during M22 the Lead checked overlaps by hand across 23 ticket PRs and saw 0 overlap conflicts. In a large downstream project (Astro, under Antigravity) a Lead bundled disjoint work (authentik blueprints versus gateway static entry) into one ticket and drafted a consumer ticket in the same wave as the fix it depends on. A maintainer decision on 2026-11-20 (#819) resolved the direction: a structured `**Owns**:` line is the ticket contract, same-wave disjointness is enforced mechanically at preflight and at dispatch, and granularity is a design choice recorded here before skills and scripts adopt it (Sprint 50 tickets #822, #823, #824).

## Decision

1. **The `**Owns**:` line.** Every open ticket issue carries exactly one well-formed `**Owns**:` line in its `## Plan note` section (under the sprint issue as a sub-issue). The line is a comma-separated list of backticked repository-relative paths. A path is a file, a directory with a trailing `/`, or a glob in the `pr_size_exclude` dialect (the same glob rules `scripts/agent_merge.py` uses for `max_pr_lines`). Each item may end with a scope in parentheses that names a part of a file when two tickets must touch the same path for unrelated reasons. Generated mirrors (`.claude/skills/`, `.cursor/agents/`, and any path the installer treats as a generated mirror) are never declared; the Lead edits the source under `.agents/skills/` or `.claude/agents/` instead.
2. **Overlap.** Two ownership items overlap when they name the same file, when one directory path contains the other's file or directory (prefix containment on normalized paths), or when a glob on one side matches a concrete path on the other under the `pr_size_exclude` matcher. Two tickets in the same wave fail the check when any pair of their items overlaps and neither item on that pair carries a scope, or when both tickets claim the same `shared_paths` entry from `.agents/config.json` or `CHANGELOG.md`. When both overlapping items carry a scope, the run continues and emits a warning naming the tickets and paths so the Lead can confirm the scopes are disjoint in fact.
3. **Preflight and dispatch.** `scripts/sprint_preflight.py` parses `**Owns**:` on every open ticket sub-issue of the sprint, validates the format, and runs the overlap rule within each wave. `python3 scripts/sprint_sync.py --ticket <n>` runs the same overlap check against every other open ticket of the sprint that is already started and not merged before it pushes the branch, so a late-started ticket cannot collide with work already in flight. A sibling counts as merged when its branch has a pull request into the sprint branch merged with the branch's current remote head as its final head (amendment of 2026-11-27).
4. **Decomposition.** When a ticket's owned paths are disjoint subsets that each justify their own PR, the Lead splits them into separate tickets whenever the split fills a free parallel slot in the current wave (a strong default, not an absolute rule: each ticket costs a review and a merge). A ticket that consumes another ticket's merged change is scheduled in a later wave and names the dependency on its `**Owns**:` line or in the `Wave` column with `(after #<ticket>)` beside the wave number.
5. **Not adopted from #819.** A fixed horizontal merge order (contract, then backend, then frontend, then workflow consumers) is declined: layering varies by project, and dependency order plus shared contracts in a dedicated ticket already cover the sound part. Failing overlap when two tickets merely share a parent directory is declined: in M22 that rule would have failed 11 of 17 harmless same-wave pairs that touched sibling paths under one directory without editing the same files.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Semantic theme tickets (one ticket per feature area) | Bundles disjoint subsystems, serializes parallel implementers, and hid the Astro authentik versus gateway case. |
| Parent-directory overlap only | Too coarse: 11/17 benign M22 same-wave pairs share a parent without file conflict. |
| No scope escape hatch | Would forbid legitimate shared files (for example one config key each ticket owns). |
| Hand-checked overlaps only | Protected this repository in M22 but not downstream projects or new Leads. |
| Fixed contract-to-consumer merge order | Horizontal layering does not generalize; wave order with `(after ...)` and consumer waves is enough. |

## Consequences

**Positive**:
- Every runtime reads the same machine-checkable ownership contract from the ticket issue before parallel implementers start.
- Same-wave tickets cannot silently collide on files, `shared_paths`, or `CHANGELOG.md`.
- Scoped overlap surfaces as a warning instead of blocking intentional sharing.
- Downstream projects get the same preflight protection as the template repository.

**Negative / Trade-offs**:
- Every ticket needs a maintained `**Owns**:` line; malformed lines block preflight.
- Splitting for parallelism adds PRs and reviews even when one agent could have done the work alone.
- Glob and directory semantics must stay aligned with `pr_size_exclude` matching in the merge helper.
- Skills and scripts do not enforce this until Sprint 50 tickets #823 and #824 land after this ADR is accepted.

## Validation

- #822: this ADR and the index row; PR Hygiene `ADR Links` passes with `**Status**: Proposed`.
- #823 (after acceptance): `scripts/sprint_preflight.py` and `scripts/sprint_sync.py` parse `**Owns**:`, enforce format and same-wave overlap, and unit tests cover pass, fail, scoped warn, `shared_paths`, and `CHANGELOG.md` cases.
- #824 (after acceptance and #764): `agile-workflow` Section 2 and Section 3 and `agent-delivery` Section 1 codify the line, decomposition, and the Lead's pre-sprint ownership audit; mirrors sync through `scripts/sync-claude-skills.sh`.
- Evidence retained: M22 manual audit (23 ticket PRs, 0 overlap conflicts); parent-directory simulation (11/17 false positives); Astro field report (bundled disjoint paths; consumer beside dependency).

## Amendment: A Sibling Merged at Its Remote Head Is Not Started (2026-11-27, issue #937)

Sprint 58 ticket #941 (#937 item 1): `scripts/sprint_sync.py --ticket` counted a sibling as started while its issue was open and its branch existed on `origin`, with no merge check. Ticket issues stay open until the sprint PR merges, and deleting a remote branch needs the maintainer (`AGENTS.md` Section 5), so each overlapping dispatch in a later wave waited for the maintainer to delete a merged branch (four waits in two sprints downstream). Decision 3 now says how "merged" is judged: an open sibling whose branch is on `origin` is not started when the REST pull request listing for that head branch shows a pull request into the checked-out sprint branch that is merged and whose final head SHA equals the branch's current remote head. It stays started when any pull request from that branch into the sprint branch is open, when the remote head is past the merged head (commits pushed after the merge are work in flight), when its pull requests were only closed or merged into another base, and when the checkout is not on a sprint branch. A failed `gh` call while reading or judging a sibling refuses the dispatch and names the sibling, as other failed reads do. Validation: `.agents/policy/tests/test_sprint_sync.py`, `test_a_sibling_merged_at_its_remote_head_does_not_block_dispatch`, `test_a_sibling_not_merged_at_its_remote_head_still_blocks_dispatch`, and `test_a_failed_pull_request_lookup_refuses_dispatch`.

## Amendment: Edits Outside Owns Follow One Rule, and the Lead Decides Each Widening (2026-12-20, issue #1579)

In Sprints 85 to 89, 11 tickets had their `**Owns**:` line widened after dispatch, each through an Implementer stop or a `CHANGES` review and a maintainer approval. The misses were of three kinds: a test or file that copies a changed value, another caller a criterion's "every" covers, and a doc that restates the changed rule. The Implementer's contract contradicted itself: one step said to stop on any path outside Owns, another let the PR leave Owns when its body said why, and `git-orchestration` Section 5 defined a `## Outside Owns` section that PR Hygiene accepts with a reason. Owns exists to keep same-wave tickets from colliding (Decision 2); a path no open ticket owns, outside `protected_paths` and not generated, carries no collision risk. On 2026-12-19 the maintainer delegated the widening and narrowing of Owns to the Lead.

The rule now has one home, step 4 of the Implementer's role definition: an Implementer changes a path outside its ticket's `**Owns**:` line only when four conditions hold (a direct consequence of the change, no other open ticket of the sprint owns it, in `protected_paths` only if the ticket already changes protected paths, and not generated, a settings file, or a hook file), lists each such path under `## Outside Owns` with its reason, and otherwise stops and reports. The Reviewer judges each reason against those conditions, and a path that fails one is a blocking finding. At review the Lead decides each widening without a maintainer approval: it widens the line and records it in the ticket's Plan note, naming the PR, or narrows the criterion and files a follow-up; the retrospective counts the widenings (`agile-workflow` Section 2, Edits outside Owns). Same-wave disjointness (Decisions 2 and 3) is unchanged. Validation: `.agents/policy/tests/test_agent_definitions.py`, `test_one_rule_for_edits_outside_owns`, and `.agents/policy/tests/test_pr_checks.py`, `test_section_5_states_the_outside_owns_section`, `test_section_10_names_the_warning_as_the_pr_time_enforcer_of_owns`, and `test_the_lead_decides_each_widening_of_owns`.
