# /setup — Agent Orchestration Template Setup

Run this command once per repository after installing the template files via `scripts/install.sh`. It initializes your project's agent configuration, creates the domain glossary, and drafts the first Architectural Decision Record.

## Instructions for Claude

When this command is invoked, follow the setup procedure defined in `.agents/skills/setup/SKILL.md` exactly.

Key steps:
1. Read `.agents/skills/setup/SKILL.md` for the full interactive setup procedure.
2. Ask the user the configuration questions defined in Step 1 of the skill.
3. Write `.agents/config.json` with the gathered values.
4. Create `docs/CONTEXT.md` and the project's first ADR, `docs/adr/0001-agent-orchestration-design.md` (template decisions stay in `.agents/decisions/`).
5. Commit each file individually on `chore/agent-orchestration-setup` and open a PR into `main` (Step 5); after the maintainer merges it, create `dev` from `main`.
6. Propose the repository settings (Step 5c: the rulesets for the delivery mode and merge methods) and apply them only after the user confirms.
7. Confirm setup is complete and suggest next steps.

## Notes

- Local changes are all reversible edits. Repository settings (Step 5c) change GitHub and need the user's confirmation first.
- If `.agents/config.json` already exists (from `install.sh`), update only the fields the user wants to change; do not overwrite the entire file.
- The domain glossary (`docs/CONTEXT.md`) and ADRs (`docs/adr/`) are committed to version control — they are permanent project artifacts.
