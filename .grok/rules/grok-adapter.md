# Grok Build Adapter

`AGENTS.md` and the skills it names apply in full. This rule covers only what is specific to Grok Build, which loads it whole in every session (G/12-project-rules.md:34, :48; G is the user guide installed with the CLI, `~/.grok/docs/user-guide/`, grok 2.0.15). Grok also loads `CLAUDE.md` (G/12-project-rules.md:21): below its first line that file is the Claude Code adapter, so under Grok Build ignore that part and its Claude Code tools (the Agent tool, `SendMessage`, `TaskStop`, `ListAgents`, `run_in_background`, `.claude/worktrees/`). While `compat.cursor.rules` is on (G/26-config-reference.md:143), Grok also loads the rules under `.cursor/rules/` (G/12-project-rules.md:36, :44): the template ships none since Cursor support was removed (template ADR 0071), so a rule left there is the project's own, and this rule is the adapter under Grok Build.

## Hooks

- `.grok/hooks/policy.json` runs `.agents/policy/adapter_grok.py` on each shell and file tool call: the shared command policy judges it. On a deny, never rephrase, wrap, or split the command, except once in the stated form its reason marks (`agent-delivery` Section 2, A deny stops the unit): explain the block and ask the user to run it. The same file runs the stop gate, `gate_on_stop.py`, on `Stop` and `SubagentStop`: fix a failure it reports, or report it with its output; never claim success over it.
- Grok also runs the hooks of `.claude/settings.json` (Claude compatibility, on by default), but the output of an allowing `UserPromptSubmit` hook is discarded (G/10-hooks.md:121): the delivery preflight line that hook adds under Claude Code never reaches a Grok session, so this rule carries it (Delivery, below).

## Role definitions and the launch route

- The role definitions are the generated `.grok/agents/implementer.md`, `.grok/agents/integrator.md`, `.grok/agents/researcher.md`, `.grok/agents/reviewer.md`, and `.grok/agents/verifier.md`: `scripts/sync-claude-skills.sh` writes them from `.claude/agents/`, keeping only the frontmatter the guide documents for an agent, each field cited in the file's `## Under Grok Build` section. Edit `.claude/agents/` and rerun the script, never the generated files. A role a project adds to `.claude/agents/` is named in a rule of its own under `.grok/rules/`.
- The Lead starts a role with Grok's spawn tool, `Task` in grok 2.0.15 (live check of 2026-12-14, #1429; the guide names it `spawn_subagent`), passing the role's name as `subagent_type` (G/16-subagents.md:71). Every hook payload of that subagent carries the name, bare, as `subagentType` (`.agents/policy/tests/fixtures/grok/subagent_payloads.json`): `.agents/policy/adapter_grok.py` holds a type that `read_only_agents` names to the read-only allowlist and records the `REVIEW-VERDICT` a type that `review_agents` names posts, so `scripts/agent_merge.py` accepts the verdict of a spawned `reviewer`.
- Grok Build also reads `.claude/agents/` (`grok inspect --json`, 2026-12-13), and a project's `.grok/config.toml` cannot turn that off (G/26-config-reference.md:22); with both present it lists each role once, from `.grok/agents/` (#1429). Both directories name each role alike, so the role's type is its name.

## Subagents and worktrees

- An agent definition has no isolation field: `default_isolation` is a persona's (G/16-subagents.md:109), and an unset isolation is `none`, the shared workspace (G/16-subagents.md:140). For a role whose `.claude/agents/` file declares `isolation: worktree`, the Lead passes `isolation: worktree` to the spawn tool where it offers it (G/16-subagents.md:155). `Task` in grok 2.0.15 offers none (#1429), so the Lead creates the worktree with `git worktree add`, names its absolute path in the brief, and checks `git worktree list` (`agent-delivery` Section 7, Isolation the runtime does not enforce): Grok does not move a subagent into a worktree, the brief does.
- An agent definition has no turn limit either (only a headless run's `--max-turns`, G/14-headless-mode.md:62, which counts model rounds, :315-318): each generated role states its limit in assistant messages, the unit the turn-budget hook counts, and the Lead puts the unit's turn budget in the brief.
- Each generated role lists its `tools`; until a live check shows Grok Build enforces that list for a project agent, the policy hook, not the list, is what holds a read-only role to its allowlist.
- On the shell route only the top-level session spawns subagents (G/16-subagents.md:436): the Lead starts every role itself.
- **Agent identity** (`setup` Section 7, item 4): a subagent keeps this session's environment, so it runs its definition's identity check before its first write and stops on the maintainer's account.

## Delivery

- In `delegated` or `prototype` mode, before triage, planning, a sprint, or implementation: Delivery preflight: load agent-delivery Section 1 and agile-workflow Section 3 before acting.
- **Model tiers** (`agent-delivery` Section 8, Match effort to the unit): a subagent runs on its parent's model unless `[subagents.models]` in the user's Grok configuration routes its type (G/16-subagents.md:283-287).
