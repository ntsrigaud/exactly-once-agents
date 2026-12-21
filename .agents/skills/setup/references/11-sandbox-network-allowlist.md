## 11. Optional Sandbox Network Allowlist for Write Roles

An opt-in step for Claude Code projects, offered after Section 2 and skipped unless the user asks for it. The Implementer and the Integrator hold no web tools (template ADR 0069), but their shell can still reach the network (`curl`, a package install, a script). Claude Code's Bash sandbox can limit that to an allowlist of domains. Ask the user whether to enable it and which domains the project's gates need, and write nothing on a no.

On a yes, add a `sandbox` block to `.claude/settings.local.json` (one maintainer's machine) or `.claude/settings.json` (the whole team). A subagent's file-tool write to those files is denied (template ADR 0068), so the setup session writes it after the user confirms, and the change takes effect in the next session. The keys follow https://code.claude.com/docs/en/sandboxing (read 2026-11-28; check the page again before writing them):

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

**What it does not cover**:

- It applies per session or project, never per subagent: the sandbox is configured as a `sandbox` block in a settings file (https://code.claude.com/docs/en/sandboxing), which every session that loads it takes, and template ADR 0069 records that it cannot be scoped to one subagent. So the allowlist also binds the Lead's and the Reviewer's shell commands in a session that loads it.
- It covers Bash commands and their child processes only (https://code.claude.com/docs/en/sandboxing). Built-in tools (Read, Edit, Write, WebFetch, WebSearch) follow permission rules instead, and `allowedDomains` does not limit WebFetch; any other process Claude Code starts, such as MCP servers, is not a Bash command and runs outside it. Keeping web tools out of write roles is still the tool lists' job.
- Commands matching `excludedCommands` run outside the sandbox (https://code.claude.com/docs/en/sandboxing): leave it empty, or list only commands that reach just the domains the gates need.
- It runs on macOS, Linux, and WSL2 (https://code.claude.com/docs/en/sandboxing). On native Windows, commands run unsandboxed, or fail with `failIfUnavailable`.
- `allowedDomains` lists domains (https://code.claude.com/docs/en/sandboxing), so an allowed domain is still a channel for untrusted input (`AGENTS.md` Section 4, Security and Trust): allowing `github.com` admits any issue, comment, or file an outsider can write there. The allowlist narrows what a write role can read; it does not make what it reads trusted.
- It is a Claude Code setting (https://code.claude.com/docs/en/sandboxing): the other runtimes' write roles keep their own network access.
