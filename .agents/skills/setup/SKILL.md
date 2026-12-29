---
name: setup
description: >-
  First-time project initialization for this agent orchestration template.
  Run once per repository after installing the template. Configures all project-specific
  settings, creates initial documentation, and prepares the agent environment. Also activate to
  update the template in a project: its update mode reruns the installer with --update.
---

# Setup


## When to Activate

Activate this skill by running `/setup` in your agent session **once per repository**, immediately after copying the template files via `scripts/install.sh`.

---

## Setup Procedure

The agent must execute the following steps in sequence, asking the user for input at each configuration step before writing any files.

This skill is an index of its sections: "`setup` Section N" is the file under `references/` whose name starts with `N-`.

## Sections

- Section 1, Gather project configuration: `references/1-gather-project-configuration.md`. Read on a first setup; skip on an update. 9 KB.
- Section 2, Write `.agents/config.json`: `references/2-write-agents-config.md`. Read on a first setup; skip on an update. 1 KB.
- Section 3, Create documentation structure: `references/3-documentation-structure.md`. Read on a first setup; skip on an update. 1 KB.
- Section 4, Create initial ADR: `references/4-initial-adr.md`. Read on a first setup; skip on an update. 1 KB.
- Section 5, Commit setup through a pull request: `references/5-setup-pull-request.md`. Read on a first setup; skip on an update. 2 KB.
- Section 6, Optional project board sync: `references/6-project-board-sync.md`. Read when the project wants its board managed. Skip it otherwise. 9 KB.
- Section 7, Repository settings: `references/7-repository-settings.md`. Read when proposing rulesets or merge settings, or for the agent identity. Skip it otherwise. 12 KB.
- Section 8, Project extensions: `references/8-project-extensions.md`. Read before extending the policy, CI, or a role for a project. Skip it otherwise. 8 KB.
- Section 9, Confirm setup complete: `references/9-confirm-setup-complete.md`. Read at the end of a first setup. Skip it otherwise. 1 KB.
- Section 10, Re-running setup (update mode): `references/10-update-mode.md`. Read when updating the template in a project. Skip it on a first setup. 3 KB.
- Section 11, Optional sandbox network allowlist for write roles: `references/11-sandbox-network-allowlist.md`. Read when turning on the Claude Code sandbox. Skip it otherwise. 12 KB.
- Section 12, Runtime Sandboxes: `references/12-runtime-sandboxes.md`. Read when a runtime other than Claude Code needs a sandbox. Skip it otherwise. 5 KB.

