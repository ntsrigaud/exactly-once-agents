# 0071: Grok Build Is the One Interface; Cursor Support Is Removed

**Date**: 2026-12-14
**Status**: Accepted — Amends [0059](./0059-cursor-and-grok-build-runtime-adapters.md), [0061](./0061-cursor-parity-from-live-payloads.md) (2026-12-15, #1392 AC6, maintainer-approved 2026-12-14)

## Context

Template ADRs 0059 and 0061 describe Cursor and Grok Build as two runtimes with two adapters (`adapter_cursor.py`, `adapter_grok.py`), two hook files (`.cursor/hooks.json`, `.grok/hooks/policy.json`), and two sets of fixtures. The evidence below shows that both are one CLI. The maintainer decided on 2026-12-13: "cleanup all related support for Cursor to only support the new Grok Build runtime entirely". This record states that decision and what it rests on. Sprint 79d (#1394) carries out the removal; nothing here says it is done.

### Evidence

The facts come from the maintainer's host on 2026-12-13 and 2026-12-14, `grok 2.0.15 (public 1.0.106)`, and from the user guide installed with the CLI (`~/.grok/docs/user-guide/`, cited as G/<chapter>:<line>). The guide and the captures are data; the lines quoted here were re-read on 2026-12-14.

- `cursor-agent` on the host is a symlink to `~/.grok/bin/agent-host`, the Grok Build agent host, since 2026-12-11. `grok models` prints "You are logged in with cursor.com." The Cursor hooks documentation redirects to docs.grok.com (template ADR 0070 cites the same redirect for the sandbox pages). No Cursor IDE is installed, and no Cursor fixture was ever taken from the IDE.
- `scripts/agent_launch.py` has `DEFAULT_RUNTIME = "cursor"` and starts `cursor-agent -p --trust --force --output-format stream-json`: a launched role already runs on Grok Build under the Cursor name. `grok --help` lists neither `--force` nor `--trust` (2026-12-13).
- A live capture of 2026-12-13 (kept outside the repository, redacted): an entry written straight under `preToolUse` in `.cursor/hooks.json` runs only with `[features] cursor_hook_entries` on and only for the shell tool, while a Grok-format matcher group sees every tool. The guide says so: "They run only while `[features] cursor_hook_entries` is on. It is off by default" (G/10-hooks.md:177). The load report of the same day names the three `.cursor/hooks.json` entries as hooks that "won't run".
- Captures of Sprint 79b under `.agents/policy/tests/fixtures/grok/` (`payloads.json`, `subagent_payloads.json`, `hook-ancestry.json`, each with a section in its `README.md`) show the Grok-format payloads, the subagent and stop payloads of 2026-12-14, and that the process that starts `grok -p` is an ancestor of its hook process. The one Cursor-format `preToolUse` payload of the 2026-12-13 run was left out of the fixtures.
- `grok inspect --json` in this repository (2026-12-13) loaded `CLAUDE.md` and `AGENTS.md` as instructions and `.cursor/rules/cursor-adapter.mdc` (vendor cursor, enabled); hooks from `.claude/settings.json` and `.grok/hooks`; the project agents `reviewer`, `verifier`, `integrator`, `researcher`, and `implementer` all from `.claude/agents/*.md`, not from `.cursor/agents/` or `.grok/agents/`; 54 skills, each project skill once from `.agents/skills/`.

## Decision

1. **Grok Build is the one interface of that CLI.** The Cursor IDE and `cursor-agent` as a separate runtime are no longer supported, because they are unsupported by the template and unverified: nothing here was ever checked against the IDE. Template ADRs 0059 and 0061 are amended: the Cursor adapter, hook file, rule, agent mirror, and fixtures are to be removed, and the Grok Build adapter is the only one for this CLI. Claude Code, Antigravity, and Neo stay as they are.
2. **What Grok Build loads from a project**, which the template relies on instead of a second set of files:
   - `AGENTS.md` and `CLAUDE.md` as instructions: "Grok loads every matching file in a directory, so a folder that contains both `AGENTS.md` and `CLAUDE.md` contributes both" (G/12-project-rules.md:26). A Grok session therefore reads the Claude Code adapter text too.
   - `.grok/rules/*.md` as rules: "`<dir>/.grok/rules/` | Always scanned" (G/12-project-rules.md:34).
   - `.cursor/rules/` by default: "`<dir>/.cursor/rules/` | Cursor compatibility (configurable)" (G/12-project-rules.md:36), and "Every cell defaults to `true`" (G/05-configuration.md:392). A `*.mdc` rule with `alwaysApply: true` loads in every session (G/12-project-rules.md:44).
   - Hooks from `.grok/hooks/*.json` and from `.claude/settings.json` (and `settings.local.json`), both requiring trust (G/10-hooks.md:71-72). A headless run counts only the folder as trusted for the user's own hooks, so project hooks need `--trust` (G/10-hooks.md:86).
   - Agent definitions from `.claude/agents/` and `.grok/agents/`: the guide documents `.grok/agents/` ("`.md` files in `.grok/agents/` or `~/.grok/agents/`", G/16-subagents.md:17), and the live load of 2026-12-13 read the five project agents from `.claude/agents/*.md`, with their Claude frontmatter. The guide does not name `.claude/agents/`; that part rests on the capture.
   - Skills once from `.agents/skills/`: Grok looks in `.grok/`, `.agents/`, `.claude/`, and `.cursor/` and "deduplicates skills by name" (G/08-skills.md:17, :34), so no second skill tree is needed.
3. **What stays on purpose.**
   - `.cursor/` stays in `protected_paths`, after the Cursor files are gone, because Grok reads `.cursor/rules/`, `skills/`, `commands/`, `hooks.json`, and `mcp.json` by default (G/05-configuration.md:395-400): a file written there changes a Grok session's instructions or hooks.
   - Agent records with `runtime: cursor` stay readable: `agent_records.py` keeps reading old rows, and a new launch records the Grok runtime.
4. **What the rest of M28 removes**, as planned and not yet done (Sprint 79d, #1394): the Cursor adapter, hook file, rule, generated agents mirror, fixtures, and tests, the Cursor branches of `gate_on_stop.py`, `policy.py`, `adapter_grok.py`, the launcher, the installer, CI, and the documents; an installer update removing the template's own unchanged `.cursor/` files with a notice. Sprint 79c (#1234) first adds the Grok launch route, role definitions, and `.grok/rules/grok-adapter.md`, so nothing is deleted before its replacement exists.

## Alternatives Considered

- **Keep both adapters.** Rejected: both name one CLI, the Cursor hook entries run for one tool only and are off by default, and a second adapter judges the same call a second time or not at all.
- **Keep Cursor support for IDE users of installed projects.** Rejected: no Cursor IDE evidence exists on the maintainer's host, so the support would be unverifiable. Whether an installed project gets a deprecation notice first is the installer ticket's concern.
- **Remove `.cursor/` from `protected_paths` with the Cursor files.** Rejected: Grok loads that directory by default (decision 3).

## Consequences

- A project has one adapter to keep right for this CLI, and no fixture claims a Cursor origin it never had.
- A leftover `.cursor/rules/cursor-adapter.mdc` in an installed project still loads under Grok until an update deletes it, which is why the installer ticket names it.
- The PR that accepts this record (#1392) adds `[0071](./0071-grok-build-one-interface.md)` to the `**Amended by**:` line of template ADRs 0059 and 0061 (adr-management Section 3); their rows of the index follow it. Their text stays as written: this record amends them.

## Validation

- `.agents/decisions/README.md` lists 0071, and the accepting PR adds 0071 to the `**Amended by**:` line of `.agents/decisions/0059-cursor-and-grok-build-runtime-adapters.md` and `.agents/decisions/0061-cursor-parity-from-live-payloads.md`.
- Sprint 79d's tickets (#1390, #1391, #1392) check each removal against this record.
