# 0007: Verified Agent Merges

**Date**: 2026-09-28
**Status**: Accepted (amended 2026-09-29: the command policy also asks on PR merges made through the GitHub API, not only `gh pr merge`, and on the ways around them: PR retargeting, ref and PR writes through the API, and pushes to `dev` or `main`. Superseded in part 2026-09-29 by [template ADR 0008](./0008-delivery-modes.md): `delivery_mode` decides the routes, and the sprint → `dev` route and `agent_sprint_merge` are withdrawn; the gates below stay)
**Amended by**: [0022](./0022-behind-cap-counts-merged-prs.md), [0024](./0024-pr-size-cap-counts-code-lines.md), [0070](./0070-enforcement-without-shell-parsing.md)

## Context

Template ADR 0005 let an agent merge a ticket PR into its sprint branch after CI and a recorded review (`agent_ticket_merge`). Two gaps stop longer autonomous delivery, as planned for ZCO-Control-Network, where several agents implement a full backlog on `dev`:

- **Sprint merges need the maintainer.** Every sprint PR into `dev` waits for a human, even when every ticket in it was reviewed and tested.
- **The conditions are prose.** The command policy asks for confirmation on every `gh pr merge`, so an unattended run stalls at each merge. Removing the prompt without a replacement would let an agent merge anything.

The policy sees only a command line: it cannot tell a ticket merge from a merge into `main`. Author and reviewer agents may also share one GitHub identity, so a GitHub approval cannot show independent review.

## Decision

1. **A verified merge helper**, `scripts/agent_merge.py <pr>`, is the only way agents merge. It reads the PR from GitHub and refuses unless every gate holds:
   - **route**: ticket → sprint (`agent_ticket_merge`) or sprint → `dev` (`agent_sprint_merge`); anything else is refused, `main` always
   - **state**: open, not a draft, merge state `CLEAN`
   - **checks**: every check run on the current head SHA completed and passed
   - **current**: the head contains the latest base branch
   - **review**: the newest `REVIEW-VERDICT:` on the PR is `APPROVE`, with `REVIEWED-HEAD:` equal to the current head SHA, so the review covers exactly the code being merged
   - **size**: a ticket PR stays within `max_pr_lines` production lines
   - **attribution**: no AI co-author trailer or "Generated with" line

   It then merges with `gh pr merge --merge --match-head-commit <sha>`, so GitHub rejects the merge if the branch moved after the gates ran, and it posts the gate report on the PR. `--dry-run` reports without merging.
2. **A new opt-in key, `agent_sprint_merge`** (default `false`), enables the sprint → `dev` route.
3. **The policy allows the helper and keeps `ask` on raw `gh pr merge`.** The helper's gates are stricter than a confirmation prompt.
4. **The security boundary is GitHub, not the helper.** An agent that can run arbitrary code can call the API directly. Projects that enable autonomous merges should:
   - give agents a **separate identity**, such as a machine user or GitHub App with the Write role and its own signing key;
   - **protect `main`** with a ruleset requiring an approving review from a code owner (`CODEOWNERS: * @<maintainer>`), with bypass only for the repository admin role.

   The agent identity can then merge into `dev` and sprint branches, but GitHub itself refuses its merges into `main`.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Relax the policy to allow `gh pr merge` | No conditions at all; an agent could merge into `main` or merge unreviewed code. |
| GitHub auto-merge on green checks | Checks only cover what CI runs; it cannot require a review of the exact head when author and reviewer share an identity. |
| GitHub merge queue | Not available for repositories owned by a user account; it also does not check review verdicts. |
| Required GitHub approvals on `dev` | GitHub does not let an identity approve its own PR; with one bot identity, approvals would need a second bot or a human. |

## Consequences

**Positive**:
- Agents can deliver whole sprints into `dev` unattended, and every merge leaves a gate report.
- A stale review (a push after approval) or a stale branch blocks the merge automatically.

**Negative / Trade-offs**:
- The review verdict is a convention, not a GitHub review; its independence rests on the process rule that authors never review their own PRs.
- The helper is not a security boundary; projects that skip the separate identity and `main` protection rely on the local policy alone.

## Validation

- The helper's tests refuse each gate individually, and refuse `main` even when every other gate passes.
- In a project with the recommended settings, a direct `gh pr merge` into `main` made with the agent identity is rejected by GitHub.

## References

- [Template ADR 0005](./0005-opt-in-delivery-controls.md): opt-in delivery controls.
- [Template ADR 0003](./0003-hierarchical-branching-and-context-governance.md): branch hierarchy.
- `AGENTS.md` Section 5; `git-orchestration` Section 4.
