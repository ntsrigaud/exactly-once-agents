# 0051: A Ticket PR Into a Sprint Branch May Change Safe Config Keys

**Date**: 2026-11-02
**Status**: Accepted — Amends [0008](./0008-delivery-modes.md)
**Amended by**: [0053](./0053-bound-project-setup-and-teardown.md)

## Context

Template ADR 0008 makes `scripts/agent_merge.py` refuse every PR that touches `protected_paths`, and `.agents/` is a required entry (`REQUIRED_PROTECTED_PATHS`). A sprint ticket that only adds a commit scope to `git_scopes`, names the release title, or tunes `ci_timeout_minutes` therefore stops a delegated sprint until the maintainer merges it, although the sprint's scope was already approved (#508).

Issue #508 proposed splitting `.agents/` into its sensitive parts and letting agents merge any `.agents/config.json` change that does not "escalate privileges". That reading of the file is not safe: many of its keys steer the command policy and the merge helper in every worktree cut from the sprint branch (`forbidden_patterns`, `review_agents`, `read_only_agents`, `protected_paths`, `shared_paths`, `verdict_provenance`, `delivery_mode`, `max_pr_lines`, `rulesets`, and others), and whether a change escalates is a judgment the helper cannot make.

Maintainer decision (M16 triage, 2026-11-02, recorded on #508): `.agents/` stays a required protected prefix and the granular split is declined; a ticket PR into a sprint branch may change `.agents/config.json` when its JSON diff touches only keys from a fixed safe list in the helper's code.

## Decision

1. **Scope.** Gate `protected` makes one exception, for a ticket PR into a sprint branch (the `ticket` route, which exists only in `delegated` and `prototype` mode). It never applies to a PR into `dev`, `main`, or `proto/<name>`, to a sprint changelog PR, or in `supervised` mode.
2. **One file.** The exception applies only when `.agents/config.json` is the PR's only protected path. Any other protected file, inside `.agents/` or not, refuses as before. A rename into or out of the file refuses, and so does a project's `protected_paths` entry that names the file itself (not only through `.agents/`): such a project keeps it maintainer-only.
3. **The diff.** The helper reads the file at the PR's merge base and at its head through the git trees and blobs APIs, by the blob's SHA, never through the contents API (which follows a symlink), and compares the parsed top-level keys: added, removed, or changed (values compared as canonical JSON, so `true` and `1` differ). Every changed key must be in `SAFE_CONFIG_KEYS`. The refusal names each key outside it. The head must contain the latest base (zero commits behind), whatever `max_behind_commits` allows: behind its base, the merged file is a three-way result, not the head file compared. The files the compare at the pinned head SHA reports must equal the PR's changed-file list, so a push between the two reads refuses.
4. **The safe list is code.** `SAFE_CONFIG_KEYS` is a constant in `scripts/agent_merge.py`, itself a protected path, so no PR can widen it without the maintainer. Each key shapes text or a CI timeout and no gate, role, or policy decision:
   - `git_scopes`: the commit scopes `scripts/pr_checks.py` accepts; a new scope labels commits and loosens no other check.
   - `release_title_name`: the project name in GitHub release titles.
   - `release_notes_max_bullets`, `release_notes_max_line_length`, `release_notes_max_lines`: the format limits of release notes, which the maintainer publishes.
   - `ci_timeout_minutes`: the Quality Gate's job timeout; a value too low fails the gate (fail closed), one too high only costs runner time.

   A changed safe key must also keep its check on. `git_scopes` stays a non-empty list of non-empty strings: removing it turns the scope check in `scripts/pr_checks.py` off. `ci_timeout_minutes` and the three release-note limits are positive whole numbers when present (`null` is no limit, and `0` or a non-integer is meaningless); removing one restores its default. `release_title_name` is `null` or a one-line string. The refusal names each key and the value it needs.
5. **Fail closed.** The PR is refused, naming the cause, when the merge base or either file cannot be read, a file is not valid JSON (including a duplicate key, `NaN`, or `Infinity`) or not a JSON object, or the file is missing at either side. At both the merge base and the head, `.agents` must be a tree entry (mode `040000`) and `config.json` in it a regular blob (mode `100644` or `100755`); a symlink (`120000`), a submodule, or any other mode refuses, so a PR cannot point the file at an unprotected one, even by a mode change alone.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Split `.agents/` into sensitive subpaths (#508's proposal) | `.agents/config.json` itself steers the policy and the helper; a split would let agents merge those keys. |
| Judge whether a config change "escalates privileges" | No mechanical rule decides it for every key; a missed case weakens a gate for every later worktree of the sprint. |
| Keep the safe list in `.agents/config.json` | A PR could widen the list in the same change it uses it. |
| Allow the exception into `proto/<name>` or `dev` | Those merges carry the whole sprint; the maintainer's review of config there stays. |

## Consequences

**Positive**:
- A sprint ticket that adds a commit scope or tunes the release or CI settings merges without stopping the sprint.
- Every key that steers a gate, a role, or the command policy stays maintainer-only, as template ADR 0008 states.

**Negative / Trade-offs**:
- A new harmless key needs a template change to join the list.
- The helper makes seven more GitHub reads for such a PR (a compare, and two trees and a blob at each side); any failure refuses it.
- A config ticket behind its base is rebased before the helper merges it, even where `max_behind_commits` lets other PRs merge behind.

## Validation

- `.agents/policy/tests/test_agent_merge.py`: a ticket PR changing only safe keys passes in `delegated` and `prototype` mode (dry run and merge); an unsafe key, a mixed diff, a `true`/`1` change, another protected file, a rename, a missing head file, a project entry naming the file, invalid or non-object JSON, a duplicate key, `NaN`, an unreadable merge base, a symlink or other non-regular entry at the head or the merge base (a mode change alone included), a safe key value that turns its check off, a head behind its base, and a file list that differs from the compare at the head each refuse, naming the cause; an executable regular file passes; `dev`, `main`, `supervised` mode, and a sprint PR into `proto/<name>` still refuse; the safe list is the fixed tuple above.
