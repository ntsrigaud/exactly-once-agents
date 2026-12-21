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

- Section 1, Gather project configuration: `references/1-gather-project-configuration.md`.
- Section 2, Write `.agents/config.json`: `references/2-write-agents-config.md`.
- Section 3, Create documentation structure: `references/3-documentation-structure.md`.
- Section 4, Create initial ADR: `references/4-initial-adr.md`.
- Section 5, Commit setup through a pull request: `references/5-setup-pull-request.md`.
- Section 6, Optional project board sync: `references/6-project-board-sync.md`.
- Section 7, Repository settings: `references/7-repository-settings.md`.
- Section 8, Project extensions: `references/8-project-extensions.md`.
- Section 9, Confirm setup complete: `references/9-confirm-setup-complete.md`.
- Section 10, Re-running setup (update mode): `references/10-update-mode.md`.
- Section 11, Optional sandbox network allowlist for write roles: `references/11-sandbox-network-allowlist.md`.

