# 0005: Opt-in Delivery Controls and an Honest Coverage Gate

**Date**: 2026-09-28
**Status**: Accepted (amended 2026-09-29: `agent_ticket_merge` is superseded by `delivery_mode`, [template ADR 0008](./0008-delivery-modes.md))
**Amended by**: [0024](./0024-pr-size-cap-counts-code-lines.md)

## Context

The downstream Neo project runs this template and recorded its delivery process in its own ADR 0011 after four days of agent-driven development without checks:

- 20 PRs were merged within a minute of opening, before CI could finish; 0 reviews were recorded; PRs were typically 500 to 2,600 lines, and the first release PR was 11,399 lines.
- `make coverage` printed "threshold met" without measuring coverage.

Neo then adopted: agent merges of ticket PRs into sprint branches (only after CI and a recorded review), signed commits, a PR size cap of about 400 production lines, and a coverage target that fails below the configured threshold. Reviews at ticket level then caught defects in every Sprint 1 ticket PR before they reached `dev`.

These controls are sound, but three of them are policy choices that depend on the adopter: how much merge authority an agent gets, whether every machine has a signing key, and how large a reviewable change is. The fourth is a template defect. The installer's coverage defaults did not follow `coverage_threshold`: TypeScript's `npx jest --coverage` enforced no threshold at all, and the Python and C++ defaults hard-coded 85 whatever threshold was entered. CI's coverage gate trusted the command's exit code, so a command that only printed coverage passed.

## Decision

We will ship three **opt-in** delivery controls as `.agents/config.json` keys, all off by default, and make the coverage gate honest by default.

1. **`agent_ticket_merge`** (default `false`). When true, an agent may merge a ticket PR into its sprint branch, but only after CI has passed on the PR's current head against the current sprint branch, and a code review is recorded on the PR with its findings addressed. If the sprint branch moved after CI ran, the agent rebases and lets CI run again first. Sprint PRs into `dev`, release PRs into `main`, tags, and releases stay with the maintainer.
2. **`require_signed_commits`** (default `false`). When true, every commit is signed, agents never pass `--no-gpg-sign`, and `git log --format=%G? <base>..HEAD` must show `G` for every commit before pushing. The enforcement that counts is GitHub's `required_signatures` branch ruleset on `main` and `dev`; setup recommends enabling it.
3. **`max_pr_lines`** (default `null`, no cap). When set, a ticket whose PR would change more production lines than this (tests excluded) is split, or its work lands behind a module that is not yet wired in.
4. **Honest coverage gate.** `coverage_command` must itself fail below `coverage_threshold`. The installer asks for the threshold first and builds the default command from it. CI warns when the configured command does not visibly reference the threshold.

Installer updates add missing keys with their defaults and keep existing values.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Controls on by default, as in Neo | Agent merge authority and mandatory signing are the maintainer's decisions; signing on by default blocks agent commits on machines without a key. |
| Enforce `max_pr_lines` in CI | Test paths differ per stack, so "production lines" cannot be counted portably; a wrong count would block good PRs. It stays a decomposition rule. |
| Fail CI when the coverage command does not reference the threshold | Some tools read the threshold from their own config (`.coveragerc`, `jest.config.js`); a hard failure would reject honest setups. It warns instead. |
| Teach the command policy to allow ticket merges | The policy sees only the command line (`gh pr merge 42`), not the PR's base branch, so it cannot tell a ticket merge from a merge into `dev`. |

## Consequences

**Positive**:
- Projects can adopt Neo's proven controls by changing config values, without editing skills.
- New installs get a coverage command that fails below the threshold on every supported stack.
- The defaults keep the human-in-the-loop gates of `AGENTS.md` Section 5 unchanged.

**Negative / Trade-offs**:
- With `agent_ticket_merge` on, `gh pr merge` still prompts through the command policy, so each ticket merge needs one confirmation click.
- `max_pr_lines` and the ticket-merge conditions depend on the agent following the skill; only signing has native GitHub enforcement.
- The coverage warning is heuristic: a command can mention the threshold and still not enforce it.

## Validation

- A fresh install and an update both leave the three keys present, with their defaults unless a project set them.
- A fresh Python install with threshold 70 produces a coverage command containing `--cov-fail-under=70`.
- CI warns for `make coverage` when the Makefile does not reference `coverage_threshold`.

## References

- Neo ADR 0011, "Delivery Process for Agent-Driven Development" (downstream project).
- [ADR 0003](./0003-hierarchical-branching-and-context-governance.md): sprint and ticket branching.
- `AGENTS.md` Section 5, `git-orchestration`, `agile-workflow`, and `quality-assessment` skills.
