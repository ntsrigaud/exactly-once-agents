# 0068: File-Tool Writes Are Judged by the Command Policy

**Date**: 2026-11-28
**Status**: Accepted (2026-12-15, #1392 AC4, maintainer-approved scope: its code is merged, `policy.evaluate_file_write`, the file-tool and `ConfigChange` entries of `.claude/settings.json`)
**Amended by**: [0070](./0070-enforcement-without-shell-parsing.md)

## Context

The only PreToolUse matcher in `.claude/settings.json` was `"Bash"`, so Claude Code's file tools (Edit, Write, NotebookEdit) never reached the command policy. A subagent could write `.git/hooks/*`, `.git/config`, the records under `.agents/state/`, or the hook and permission settings with a file tool where the same write through the shell is denied or would be (#946, found by the M25 orchestration review). File tools are what template ADR 0063 names as the supported way for a role to write text that names `scripts/agent_launch.py`, so they cannot simply be refused: they need a judge of their own, one that reads a path and a tool, not a shell line.

The settings themselves are a second path around the policy: a session that changes `.claude/settings.json` or `.claude/settings.local.json` can drop the hook or widen its permissions. Claude Code documents a `ConfigChange` hook event (https://code.claude.com/docs/en/hooks): it fires "when a configuration file changes during a session", its matcher is the source (`user_settings`, `project_settings`, `local_settings`, `policy_settings`, `skills`), its input carries `source` and an optional `file_path`, and exit code 2 or `{"decision": "block"}` keeps the change from taking effect (except for `policy_settings`). Its input carries no `agent_type`, and changes the session makes through `/permissions` or "Yes, and don't ask again" take effect without the hook.

## Decision

1. **A separate entry point.** `policy.evaluate_file_write(tool, path, config, agent)` judges one file-tool write. It normalizes the path lexically and reuses the git-directory component check of the launch-start rule (`_launch_git_component`), so `.git` in any case is caught. The shell judge (`evaluate`) and the launch-start rule are unchanged.
2. **What it decides.** An agent in `read_only_agents` may write no file (deny). Any other subagent may not write a protected target (deny): a path with a `.git` component, `.agents/state/`, `.claude/settings.json`, `.claude/settings.local.json`, `.agents/hooks.json`, `.cursor/hooks.json`, or `.grok/hooks/`. The main session is asked before writing a protected target (ask), and every other write has no objection, so the runtime's own permission settings decide. Writing text that names the launcher into an ordinary file is allowed.
3. **The Claude adapter.** `.claude/settings.json` adds a PreToolUse entry with the matcher `Edit|Write|NotebookEdit` that runs `adapter_claude.py file-tools`. The argument only gives the entry a command of its own: `scripts/install.sh` merges a template hook into a project's settings only when its command is new, so an installed project receives it on `--update`. The adapter judges the path as given and the path its symlinks resolve to, and keeps the stricter decision. An unreadable payload, a call without a string path, a policy that cannot be imported, or an error in the judge exits 2 (fail closed), as for Bash. A payload carrying `cursor_version` is left to Cursor's native hooks (template ADR 0061).
4. **ConfigChange.** A `ConfigChange` entry with the matcher `project_settings|local_settings` runs the same adapter, which blocks the change with exit 2. A running session therefore never takes a new hook or permission setting from a file write; the maintainer reviews the change and restarts the session. `user_settings`, `policy_settings`, and `skills` pass (the skills mirror is regenerated in sessions by `scripts/sync-claude-skills.sh`).

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Add the file tools to the Bash entry's matcher (`Bash\|Edit\|Write\|NotebookEdit`) | The installer would not merge the changed matcher into a project that already has the Bash entry, so installed projects would stay unprotected. |
| Build a shell line from the file-tool call and pass it to `evaluate` | The shell judge reads redirections and program names; a synthesized line would be judged by rules written for other inputs, and text that names the launcher would be denied, against template ADR 0063. |
| Deny the main session's protected writes too | Editing `.claude/settings.json` is a maintainer task in the main session; an ask keeps the human in the loop without blocking it. |
| Block only hook and permission keys in a ConfigChange | The event carries the file, not the change, and keeping a baseline to diff against adds state the hook would have to trust. |

## Consequences

**Positive**:
- A write the policy refuses to a subagent cannot be made with Edit, Write, or NotebookEdit instead, and a reviewer subagent can no longer change any file.
- A file write to the project or local settings does not change a running session's hooks or permissions.

**Negative / Trade-offs**:
- A ticket that owns `.claude/settings.json` or a hooks file cannot be finished by a subagent with file tools; the Lead or the maintainer makes that edit.
- A ConfigChange carries no `agent_type`, so the block also holds a maintainer's own edit to those files until the session restarts, and it holds permission rules another session saves to the shared `.claude/settings.local.json`.
- Only Claude Code is covered: Cursor, Antigravity, and Grok Build file tools keep their adapters' current scope.

## Validation

- `.agents/policy/tests/test_adapters.py` (`ClaudeFileToolTest`, `ClaudeConfigChangeTest`): the settings entries; denies for each protected target and tool, through `..` and through a symlink; the read-only agent; ordinary writes, including text naming the launcher; the main session's ask; fail-closed input and judge errors; the Cursor payload; the ConfigChange sources.

## References

- Issue #946 (ticket 60.1); template ADRs 0013, 0040, 0061, 0063.
- `.agents/policy/policy.py` (`evaluate_file_write`); `.agents/policy/adapter_claude.py`; `.claude/settings.json`; `scripts/install.sh` (settings merge).
