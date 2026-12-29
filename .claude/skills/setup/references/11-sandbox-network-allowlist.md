## 11. Optional Sandbox Network Allowlist for Write Roles

An opt-in step for Claude Code projects, offered after Section 2 and skipped unless the user asks for it. The Implementer and the Integrator hold no web tools (template ADR 0069), but their shell can still reach the network (`curl`, a package install, a script). Claude Code's Bash sandbox can limit that to an allowlist of domains. The template's `.claude/settings.json` already carries a sandbox block with the GitHub hosts only, switched off (The Template's Sandbox, below), so this step adds the domains the project's gates need, which apply once the block is on. Ask the user which domains those are, and write nothing on a no.

On a yes, add them to `network.allowedDomains` in the `sandbox` block of `.claude/settings.json`, never in `.claude/settings.local.json`, which may hold no `sandbox` key (template ADR 0070, check (c)). A subagent's file-tool write to that file is denied (template ADR 0068), so the setup session writes it after the user confirms, and the change takes effect in the next session. The keys follow https://code.claude.com/docs/en/sandboxing (read 2026-11-28; check the page again before writing them):

```json
{
  "sandbox": {
    "enabled": true,
    "failIfUnavailable": true,
    "allowUnsandboxedCommands": false,
    "network": {
      "allowedDomains": ["github.com", "api.github.com", "*.githubusercontent.com"]
    }
  }
}
```

Add the package registries and services the gates reach. `failIfUnavailable` makes a command fail instead of running unsandboxed when the sandbox cannot start, and `allowUnsandboxedCommands: false` refuses a command's request to run outside it. Before relying on it, run the gates, a `git push --dry-run`, and a `gh pr list` in a new session.

### The Template's Sandbox

The template's `.claude/settings.json` ships the sandbox block of template ADR 0070 (decision 2, layer A) switched off: `sandbox.enabled: false` (template ADR 0076), with `failIfUnavailable: true`, `allowUnsandboxedCommands: false`, no `excludedCommands`, and `allowNestedUserNamespaces` unset, which `.agents/policy/tests/test_claude_sandbox_settings.py` pins. It stays off until #1774 makes the delivery steps work under it, since a sandboxed session cannot yet run the steps that create, unlock or remove a worktree (What Breaks With It On, below). Until then the integrity checks of template ADR 0070, decision 3, are the protection: they detect a change before each command, at a subagent's stop and before each agent merge, and prevent nothing.

**Turning it on** is one key: set `"enabled": true` inside the `sandbox` block of `.claude/settings.json`, from a terminal or the setup session (a subagent's write to that file is denied, template ADR 0068), and restart Claude Code. Read What Breaks With It On first. The block then binds every Claude Code session, the Lead's and every subagent's. What it protects, from every Bash command and its child processes:

- **By default**: `.git/config` and `.git/hooks/`, `.git/config.worktree` and `.git/worktrees/` (so the cleanup runs outside Claude Code, The Worktrees Directory, below), and the `.claude` settings files (https://code.claude.com/docs/en/sandboxing). Live check Q9 (`docs/enforcement-live-checks.md`) saw the git config, `config.worktree` and `.git/worktrees/` refused in a scratch repository. That a session in a linked worktree cannot write the main repository's config and hooks either is template ADR 0070's reading (decision 2); no live run has shown it. Only the working directory and `$TMPDIR` are writable, so the user-level git config is out of reach too (Q3).
- **Through `filesystem.denyWrite`**: the main checkout's `.agents/hooks.json`, `.grok/hooks/`, `.neo/config.toml`, and the verdict record `.git/agents/verdicts.jsonl`, which only the PreToolUse hook writes, from outside the sandbox. A denied directory covers everything beneath it; a denied file covers its own path only (Q6), so the launch record and the merge decision log beside the verdict record stay writable. The entries take the `./` form, relative to the project root; check after a change that a subagent's shell write to `.agents/hooks.json` in the main checkout is refused.
- **Not protected**: `.agents/state/`, `.agents/policy/`, and `scripts/` stay writable, because the Lead's scripts and its `git pull` write them; template ADR 0070's state checks detect a change there instead. `denyWrite` does not bind the Edit and Write tools (Q5): template ADR 0068's file-tool judge holds them.

Its network allows only the GitHub hosts git and `gh` need: `github.com`, `api.github.com`, `*.githubusercontent.com`, `codeload.github.com`, and `uploads.github.com` (Q2). Since `.git/config` is read-only, `git push -u` cannot save an upstream: push with an explicit ref (`git-orchestration` Section 5) and set an upstream, if wanted, from a terminal outside Claude Code.

A settings change, the template's or the project's, applies only to a session started after it lands (template ADR 0068): restart Claude Code, and check the sandbox in the new session before relying on it. A command run outside the sandbox has none of this protection: that is any command when the sandbox is off or cannot start without `failIfUnavailable`, a command a user approves to rerun outside it when a project sets `allowUnsandboxedCommands` to `true`, and a command that matches `excludedCommands`. An update keeps a project's own `sandbox` values and names each one that differs from the template's.

**What it does not cover**:

- It applies per session or project, never per subagent: the sandbox is configured as a `sandbox` block in a settings file (https://code.claude.com/docs/en/sandboxing), which every session that loads it takes, and template ADR 0069 records that it cannot be scoped to one subagent. So the allowlist also binds the Lead's and the Reviewer's shell commands in a session that loads it.
- It covers Bash commands and their child processes only (https://code.claude.com/docs/en/sandboxing). Built-in tools (Read, Edit, Write, WebFetch, WebSearch) follow permission rules instead, and `allowedDomains` does not limit WebFetch; any other process Claude Code starts, such as MCP servers, is not a Bash command and runs outside it. Keeping web tools out of write roles is still the tool lists' job.
- Commands matching `excludedCommands` run outside the sandbox (https://code.claude.com/docs/en/sandboxing): leave it empty, or list only commands that reach just the domains the gates need.
- It runs on macOS, Linux, and WSL2 (https://code.claude.com/docs/en/sandboxing). On native Windows, commands run unsandboxed, or fail with `failIfUnavailable`.
- `allowedDomains` lists domains (https://code.claude.com/docs/en/sandboxing), so an allowed domain is still a channel for untrusted input (`AGENTS.md` Section 4, Security and Trust): allowing `github.com` admits any issue, comment, or file an outsider can write there. The allowlist narrows what a write role can read; it does not make what it reads trusted.
- It is a Claude Code setting (https://code.claude.com/docs/en/sandboxing): the other runtimes' write roles keep their own network access.

### What Breaks With It On

The live checks of 2026-12-24 on #1768, collected in #1774, found these delivery steps failing inside a sandboxed Claude Code session:

| Step | What fails |
|---|---|
| Creating a worktree | `git worktree add` exits 128 with `fatal: could not create directory of '.git/worktrees/<name>': Read-only file system`, so `scripts/review_base.py` (every Reviewer's base worktree), `scripts/rebase_ticket.py` (the Lead's conflict-free rebases), and the role launcher's `start` fail. `git worktree unlock` writes to the same read-only folder, so it is inferred to fail too; no run has shown it yet (#1774 records the live check). Claude Code's own subagent worktrees are made by the harness, not by a sandboxed command, and were not tested. |
| Removing a worktree | `git worktree remove` and `python3 scripts/agents_clean.py --apply` fail on `.git/worktrees/`, and the cleanup half-removes (The Worktrees Directory, below). |
| The Lead's pull | `git pull --ff-only` fails partway when the update touches the generated skill mirror under `.claude/skills/`, which the sandbox keeps read-only (`error: unable to unlink old '.claude/skills/setup/SKILL.md': Read-only file system`). HEAD stays, but the files already written leave the main checkout half-updated until it is restored from a terminal outside Claude Code; `scripts/sprint_sync.py` likely fails the same way. |
| `git status` | It lists entries that are not on disk (Untracked Entries That Are Not on Disk, below). |

What works with it on: a worktree session's own `git add` and `git commit`, `git fetch`, `git fsck`, a dry-run push, and `gh`.

### The Worktrees Directory

Under the sandbox `.git/worktrees/` is read-only, so `git worktree remove` cannot delete an ended worktree's entry there (live check Q9; the Lead's AC2 run on #1768). Never run `python3 scripts/agents_clean.py --apply` in a sandboxed Claude Code session: it does not just fail, it half-removes. Run from the main checkout on 2026-12-24, it deleted the worktree directories under `.claude/worktrees/`, which are writable under the working directory, but not their `.git/worktrees/<name>` entries, and left three half-removed worktrees ("its directory is missing; `git worktree prune` clears it") until a run outside the sandbox cleared them. `sandbox.filesystem.allowWrite` cannot open it: `.git/worktrees/` is one of the sandbox's protected paths, which stay read-only inside the working directory and which `allowWrite` does not reopen (https://code.claude.com/docs/en/sandbox-reference#protected-paths). The Lead's live check of 2026-12-24 on #1768 confirmed it: with `allowWrite: ["./.git/worktrees"]` in the project settings, `git worktree remove` still failed with `Read-only file system`. The template's block sets no `allowWrite` key, which the test above pins.

So with the block on, no Claude Code session runs `--apply`: who runs it in each case, from where, and how the Lead asks for it is `agent-delivery` Section 9, One cleanup path (template ADR 0076). The script's dry run, without `--apply`, still works under the sandbox and shows what the run will remove.

**Not `excludedCommands`**: an exemption matches a command line, not the file it runs, so a subagent that edits its own copy of `scripts/agents_clean.py` could run that copy outside the sandbox under the same line.

**A missed run** costs no merge, since no merge depends on it: the ended worktrees stay on disk, and `scripts/sprint_preflight.py`, which `scripts/sprint_sync.py` runs before each dispatch, refuses the next dispatch while `agents_clean.py --check` finds leftovers, naming each with the command that clears it.

### Untracked Entries That Are Not on Disk

Inside a sandboxed session, `git status` lists untracked entries that do not exist on disk: the sandbox's mount points for the paths it protects, at the session's root. The Lead's check of 2026-12-24 on #1768 found 18, the same in the main checkout and in a worktree (among them `.bashrc`, `.gitconfig`, `.gitmodules`, `.mcp.json`, `.claude/hooks`, `.idea` and `.vscode`); outside the sandbox `git status` is clean. So a script run inside a sandboxed session that counts untracked files sees a dirty tree. `scripts/agents_clean.py` counts them for each agent or launcher worktree it judges (`git status --porcelain`), but not for the main checkout or the current checkout, which it never judges as dirty, and no run has shown the entries in a worktree other than the session's own root. `scripts/sprint_sync.py` and `scripts/rebase_ticket.py` read tracked files only (`--untracked-files=no`), and `scripts/review_base.py` reads no status. The stop hook runs outside the sandbox, and the merge gate scans only the code directories, where none of these entries is.
