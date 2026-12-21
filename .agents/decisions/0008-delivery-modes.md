# 0008: Delivery Modes (Supervised, Delegated, Prototype)

**Date**: 2026-09-29
**Status**: Accepted (supersedes the merge routes and the `agent_sprint_merge` key of template ADR 0007, and the `agent_ticket_merge` key of template ADR 0005)
**Amended by**: [0022](./0022-behind-cap-counts-merged-prs.md), [0025](./0025-installer-and-pr-checks-are-protected.md), [0040](./0040-agent-session-lifecycle.md), [0046](./0046-remote-ref-delete-gate.md), [0051](./0051-safe-config-keys-in-sprint-merges.md)

## Context

Template ADRs 0005 and 0007 grant merge authority through two independent switches: `agent_ticket_merge` (ticket → sprint) and `agent_sprint_merge` (sprint → `dev`). With both on, an agent identity delivers whole sprints into `dev`, and the maintainer's first look at the code comes at the release PR into `main`. Three problems followed:

- **No human checkpoint on `dev`.** Code that every later sprint builds on is integrated without the maintainer seeing it.
- **Switches name permissions, not a way of working.** Nothing ties the GitHub settings, the roles, or the feedback loop to them.
- **Agents do not wait for feedback.** Opening a PR ends their work on it.

Current practice treats autonomy as a design choice, separate from capability (Knight Institute, "Levels of Autonomy for AI Agents"). Platform defaults show the same pattern:
- the GitHub Copilot coding agent can neither approve nor merge its own PRs;
- GitHub Agentic Workflows route every write through validated outputs, and send changes to CI and to agent instructions to human review;
- Antigravity has users pick one review posture and raise or lower it as confidence grows.

## Decision

1. **One setting, `delivery_mode`**, in `.agents/config.json` replaces `agent_ticket_merge` and `agent_sprint_merge`. It declares how much of the delivery the maintainer supervises:

   | Mode | Human role | Agents merge | Human merges |
   |---|---|---|---|
   | `supervised` (default) | Writes tickets; reviews every PR | Nothing | Tickets → sprint, sprints → `dev`, `dev` → `main` |
   | `delegated` | Approves each sprint's scope; reviews each sprint PR | Tickets → sprint, after a reviewer agent approves the exact head | Sprints → `dev`, `dev` → `main` |
   | `prototype` | Gives a brief; reviews the finished prototype | Tickets → sprint, sprints → `proto/<name>` | `proto/<name>` → `dev`, `dev` → `main` |

   **In every mode**, only the maintainer merges into `dev` or `main`, tags, releases, or changes repository settings and secrets.
2. **`scripts/agent_merge.py` enforces the mode.** It refuses every merge in `supervised` mode, and every merge into `dev` or `main` in all modes. It keeps the gates of template ADR 0007 and adds three:
   - **pause**: while any open issue carries the label `agents-paused`, it refuses every merge. This is the maintainer's switch to stop agent merges without editing config.
   - **iterations**: when the PR has more `REVIEW-VERDICT: CHANGES` rounds than `max_review_iterations` (default 3), it refuses. The reviewer loop has not converged, so the maintainer decides.
   - **protected paths**: it refuses a PR that touches `protected_paths`, which by default are the agents' own rules and CI (`.github/`, `.agents/`, `.claude/`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `CODEOWNERS`, `scripts/agent_merge.py`). Agents must not approve changes to their own guardrails. Projects add their dependency manifests to the list.
3. **GitHub is the boundary.** Merge authority that matters is enforced by branch rulesets. The agent identity has the Write role, never admin. `main` and `dev` restrict updates to bypass actors (the repository admin), and so do sprint branches in `supervised` mode. The helper and the command policy catch mistakes; they are not a security boundary.
4. **Agents wait for review.** After opening a PR that a human reviews, agents keep watching it:
   - requested changes are fixed and every thread is answered;
   - a merge is the go for the next unit of work;
   - a close without merge stops the work and escalates.

## Amended (2026-10-06): No Workflow Permission for the Agent Identity

Decision 3 gives the agent identity the Write role. With the `workflow` scope (or the "Workflows" permission on a fine-grained token or GitHub App) as well, an agent can push a branch with a new or changed workflow, which runs any job, on self-hosted runners too, and can read the repository's secrets. `protected_paths` stops the merge of such a change, not its run on the pushed branch, and GitHub's approval settings for workflow runs cover only pull requests from forks.

- **Default**: the agent token has no workflow permission. CI changes come through maintainer PRs.
- **Exception**: the maintainer grants the permission for a milestone that needs CI work and removes it when the milestone ends.
- Deployment secrets live in environments with the maintainer as required reviewer. Self-hosted runners hold no secrets or long-lived credentials; on GitHub Enterprise Cloud they also sit in runner groups limited to selected workflows pinned to protected branches. Other plans cannot restrict runners by workflow, so no protected-branch claim is made there.

Setup Step 5c carries the procedure and the manual check that a push of a workflow change without the permission is rejected.

## Amended (2026-10-19): Merges While Behind a Sprint Branch

In delegated mode, each ticket merge moves the sprint branch, so gate `current` makes every other open ticket PR rebase, rerun CI, and get a new review, even when the PRs touch unrelated files. Neo (template 3.6.0, its ticket 21.1) relaxed this for its own Rust workspace; the template takes the rule over with project settings in place of Neo's manifests and crate directories.

- **`max_behind_commits`** (default 0). Above 0, a PR into a **sprint branch** may be behind it by up to that many commits if the paths changed on the base since the PR's merge base are disjoint from the PR's, rename old paths included on both sides. At 0 nothing changes. A prototype base always needs a rebase: no push gate checks `proto/<name>`.
- **`shared_paths`** (default `.agents/config.json`, `Makefile`). If either side changes one of these, the PR must rebase. A project adds the files that affect all of its code, such as dependency manifests and lock files.
- **`merge_overlap_exempt`** (default `docs/`). Files under these prefixes may change on both sides.
- **Fail closed.** The PR must rebase when the base's changed-file list is empty or unreadable, or when it lists 300 files or more (GitHub's compare cap, so the list may be cut short).
- **Gate `tip`** applies only to a PR merged while behind, on a sprint base. The newest conclusive push-triggered Quality Gate (`ci.yml`) on the base must have passed, and at most **`max_unverified_merges`** (default 3) merge commits may have landed on the base since the commit that run checked. Cancelled, skipped, stale, and unfinished runs prove nothing. If none of the last 30 push runs is conclusive, the merge is refused.
- **An up-to-date PR skips gate `tip`.** Its own checks ran on the merged result, so a PR that fixes or reverts a red sprint tip can still merge (`agent-delivery` Section 7).
- **No review is skipped.** A PR merged while behind still needs a verdict for its current head, or for an earlier head with an identical patch (template ADR 0014). The relaxation saves only the rebase and the new review the rebase would cause.

The relaxation depends on the sprint ruleset not requiring branches to be up to date (`strict_required_status_checks_policy: false`, as in `.agents/rulesets/`). Otherwise GitHub reports the merge state as `BEHIND`, and gate `state` refuses the merge. The risk accepted is a semantic conflict between disjoint files. The push gate on the sprint tip catches it after the merge, and gate `tip` stops further merges while the tip is red or has too many unverified merges.

## Amended (2026-10-21): Plans Without Rulesets

A private repository on GitHub Free cannot read `GET /repos/{owner}/{repo}/rules/branches/<branch>` (HTTP 403, "Upgrade to GitHub Pro or make this repository public"). Gate `rules` of `scripts/agent_merge.py` refuses while in doubt, so every delegated merge was refused, and `scripts/governance_check.py` always exited 2 (issue #226).

- **`rulesets`** in `.agents/config.json`: `"available"` or `"unavailable"`. An absent key means `"available"`, and nothing changes. The installer keeps a configured value and sets no default.
- **`"unavailable"`** is the maintainer's acknowledgement that the plan has no rulesets. Gate `rules` passes as `not applicable: this plan has no rulesets (maintainer-acknowledged)` without calling the API; every other gate is unchanged. `governance_check.py` skips the branch-rules read and the `--agent` bypass probe, prints `KNOWN GAP rules: ...`, and still checks the merge methods.
- **Any other value** refuses: the merge helper at gate `rules`, the drift check with exit 2, and the installer before its first write, each with `unknown rulesets value`.
- **One reader**: `rulesets_available(config)` in `scripts/lib/branches.py`.

Decision 3 does not hold on such a plan: no server-side boundary exists, and the merge helper and the command policy are all that stand between an agent and the branches. The setting cannot be used to switch that check off from inside an agent PR: `.agents/` is in the default `protected_paths`, so gate `protected` refuses any PR that changes `.agents/config.json`, and only the maintainer merges it. The same holds for `scripts/lib/` and `scripts/agent_merge.py`, where the setting is read.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep the two switches and add a third for prototypes | Combinations such as sprint merges without ticket merges have no coherent process; one declared mode maps cleanly to rulesets, roles, and docs. |
| Keep agent merges into `dev` as an option | `dev` is the base of every later sprint; without a human checkpoint there, errors compound across sprints before anyone sees them. Prototype mode gives agents a full integration branch of their own instead. |
| GitHub-native approvals from a reviewer agent | With one agent identity, GitHub does not let it approve its own PR. A second identity (a GitHub App) is possible later; the verdict convention bound to the head works with one. |
| Let prototypes change CI and agent rules without review | A prototype that rewrites its own guardrails leaves nothing trustworthy to review at the end. |

## Consequences

**Positive**:
- The maintainer chooses a way of working, not individual permissions, and can move between modes as confidence grows.
- `dev` always has a human checkpoint; review effort scales with the mode (per ticket, per sprint, per prototype).
- Changes to agent rules and CI always reach a human.

**Negative / Trade-offs**:
- **Breaking:** the sprint → `dev` route is withdrawn. Projects that used `agent_sprint_merge` move to `delegated`, and the maintainer merges sprint PRs.
- In `supervised` mode, the maintainer merges every ticket PR.
- A restrict-updates ruleset makes the maintainer confirm a bypass on every merge into a protected branch.

## Validation

- The helper's tests refuse every route in `supervised` mode and merges into `dev` and `main` in every mode, and refuse a paused repository, too many change rounds, and protected paths.
- The installer migrates `agent_ticket_merge` / `agent_sprint_merge` to `delivery_mode` (`delegated` if either was on, otherwise `supervised`), removes the old keys, and never infers `prototype`.
- With `max_behind_commits` at 0 the helper's existing tests pass unchanged. A fake `gh` covers every branch of gates `current` and `tip` above 0, and `install.sh --update` adds the four keys with these defaults and keeps any value already configured.

## References

- [Template ADR 0005](./0005-opt-in-delivery-controls.md) and [template ADR 0007](./0007-verified-agent-merges.md): superseded in part.
- `AGENTS.md` Section 5; the `git-orchestration` and `agile-workflow` skills.
- Amendment (2026-10-21): issue #226; `scripts/lib/branches.py` (`rulesets_available`), `scripts/agent_merge.py` (gate `rules`), `scripts/governance_check.py`.
- Knight First Amendment Institute, "Levels of Autonomy for AI Agents" (arXiv 2506.12469).
- GitHub Docs, "Risks and mitigations for GitHub Copilot cloud agent"; GitHub Agentic Workflows, "Safe Outputs (Pull Requests)".
