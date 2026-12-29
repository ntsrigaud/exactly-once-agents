# 0076: The Template Ships the Claude Code Sandbox Block Switched Off

**Date**: 2026-12-24
**Status**: Accepted — Amends [0070](./0070-enforcement-without-shell-parsing.md) (2026-12-24, #1721, maintainer decision of 2026-12-24)

## Context

Template ADR 0070, decision 2 (layer A), has the template turn the Claude Code sandbox on in `.claude/settings.json`, with `failIfUnavailable: true`, `allowUnsandboxedCommands: false` and the `denyWrite` entries it names, and says the step ships only after open questions 2, 4, 6 and 9 are answered live, the ticket stopping for the maintainer if the protection breaks the Lead's git work. Ticket 99.2 (#1721, PR #1768) wrote that block and ran the Lead's delivery steps under it in headless Claude Code sessions on 2026-12-24:

- `git worktree add --detach .claude/worktrees/probe-add HEAD` from the main checkout exits 128 with `fatal: could not create directory of '.git/worktrees/probe-add': Read-only file system` (PR #1768 comment 8002101579). Every step that creates, unlocks or removes a worktree from a sandboxed session fails with it: the base worktree of `scripts/review_base.py` (every Reviewer), `scripts/rebase_ticket.py` (the Lead's conflict-free rebases), the role launcher's `start`, and the cleanup; `git worktree unlock`, which writes to the same folder, is inferred to fail too (not yet run, #1774).
- `python3 scripts/agents_clean.py --apply` and `git worktree remove` fail on `.git/worktrees/`, a protected path that `sandbox.filesystem.allowWrite` does not reopen (comment 8000277125). The first `--apply` run, from a worktree, exited 1 with nothing left half-removed (comment 7999453713); a later run from the main checkout deleted the worktree directories under `.claude/worktrees/` but not their `.git/worktrees/<name>` entries, leaving them half-removed (comment 8000703590).
- The Lead's `git pull --ff-only` fails partway when the update touches the generated skill mirror under `.claude/skills/`, which the sandbox keeps read-only: `error: unable to unlink old '.claude/skills/setup/SKILL.md': Read-only file system`. HEAD stays where it was, but the files already written leave the main checkout half-updated (seen on the #1767 merge, #1774).
- Inside the sandbox `git status` lists 18 mount points that are not on disk as untracked entries (comment 8001589652).

What works under the block: a worktree session's own `git add` and `git commit`, fetch, `git fsck`, a dry-run push, and `gh` (comments 7999453713 and 8001589652). Issue #1774 (M33) collects the failures and the work to make each delivery step run under the block, or move it outside Claude Code by a written rule.

## Decision

Decision 2's Claude Code bullet changes in one point: the template ships the sandbox block with `"enabled": false` until #1774 makes the delivery steps work under it. Every other key of the block stays as decision 2 names it (`failIfUnavailable: true`, `allowUnsandboxedCommands: false`, the `denyWrite` entries, the GitHub hosts of `network.allowedDomains`, no `allowWrite` key, `allowNestedUserNamespaces` unset), and the settings test pins `enabled` to exactly `false` together with them. A maintainer may turn the block on by setting that one key to `true`, having read the list of what breaks with it on (`setup` Section 11). The cleanup rule depends on the switch: with the block off, the Lead runs `agents_clean.py --apply` from the main checkout as before; with it on, the maintainer runs it outside Claude Code, never in a sandboxed session (`agent-delivery` Section 9, One cleanup path). #1774 turns the block on and amends this record.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Ship the block on, as decision 2 says | Every Reviewer's base worktree, the Lead's rebases and role starts, the cleanup and a pull that touches `.claude/` fail inside Claude Code; the delivery procedure stops. |
| Leave the block out until #1774 | A maintainer who wants the protection now would have to write the block by hand; the reviewed block, its test and the installer's settings merge would wait for no gain. |
| Run the failing steps through `excludedCommands` | An excluded command runs unsandboxed for every role, the subagents included (template ADR 0070, Alternatives; open question 12). |
| Move every failing step to the maintainer now | It is the work of #1774, which must first show each step under the block live; doing it here would change the Lead's and the Reviewer's procedures without that evidence. |

## Consequences

**Positive**:
- The delivery procedure keeps running inside Claude Code, as before the sandbox ticket.
- The block is ready and tested: a maintainer can opt in with one key, knowing what breaks, and #1774 turns it on once the steps work.

**Negative / Trade-offs**:
- Layer A is absent under Claude Code by default: a subagent's Bash is not kept from the shared `hooks/` and `config`, the hook files or the verdict record. Detection, template ADR 0070 decision 3 (checks (a) to (d) before each command, at a subagent's stop and in the merge gate), remains the protection. The residual decision 3 states for runtimes without layer A, a rollback together with a planted hook or program key that the Lead's pull runs, applies to Claude Code too until the block is on.
- A maintainer who turns the block on takes over the cleanup run and meets the failures listed in `setup` Section 11 until #1774 lands.

## Validation

`.agents/policy/tests/test_claude_sandbox_settings.py` pins the block with `enabled` exactly `false` and every other key as reviewed. #1774's live check under the block, recorded in `docs/enforcement-live-checks.md`, shows each worktree step and each Lead sync that touches `.claude/` working or moved outside Claude Code, before the block is turned on.

## References

- [template ADR 0070](./0070-enforcement-without-shell-parsing.md), decisions 2 and 3.
- Issues #1721, #1774; PR #1768 comments 7999453713, 8000277125, 8000703590, 8001589652, 8002101579.
