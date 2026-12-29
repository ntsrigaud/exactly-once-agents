# Antigravity/Gemini Adapter

The universal operating contract lives in `AGENTS.md` and applies in full. This document covers only what is specific to the Google Antigravity (AGY) runtime. Design rationale: `.agents/decisions/0004-runtime-adapter-layering.md`.

> For Claude Code, see `CLAUDE.md`. For local LLMs, see `.agents/skills/llm-local-adapter/SKILL.md`.

---

## 1. Skills

Skills live in `.agents/skills/<name>/SKILL.md`. Load a skill only when its `description` matches the current step (lazy loading is mandatory).

---

## 2. Planning and Delegation

- Follow the bounded-planning gate in `AGENTS.md` Section 3: the plan goes in `docs/tasks/<slug>.md` and needs user approval before multi-file edits.
- **Delivery preflight** (`delegated` and `prototype` mode): no Antigravity hook can add context to a prompt (#716), so this adapter carries the line itself. Before triage, planning, a sprint, a milestone, implementation, or a template update, follow it as if a hook had added it: Delivery preflight: load agent-delivery Section 1 and agile-workflow Section 3 before acting.
- Subagent delegation (`invoke_subagent`) is optional outside sprint delivery. Use it to isolate noisy, self-contained phases. Give each subagent the task file path, the files in scope, one objective, and the expected output. Ask for a short summary, not a transcript.
- **Parallel tickets** (`agent-delivery` Section 7): create one worktree per ticket beside the repository, a detached checkout of the ticket branch that `scripts/sprint_sync.py --ticket` pushed at the sprint tip (`git fetch origin <ticket-branch>`, then `git worktree add --detach ../<repo>-ticket-<N>.<M> origin/<ticket-branch>`; no local ticket branch, `agent-delivery` Section 8), and run each Implementer subagent or session in its own worktree, never two in one checkout. After the ticket PR merges, remove its worktree and any leftover branch with `python3 scripts/agents_clean.py --apply`, the one cleanup path (#750).
- **Agent identity** (`delegated` and `prototype` mode; the identity itself and its env file: `setup` Section 7, item 4; #1088): every `invoke_subagent` subagent runs each `run_command` from the main checkout and reaches its worktree, a sibling `../<repo>-ticket-<N>.<M>`, only inside the command (`cd`, or `git -C <path>`), so a selector keyed on the directory a shell starts in keeps the maintainer's identity. This adapter therefore selects the identity from the environment Antigravity starts with, never from a directory: when subagents will write (push, comment, or open a PR), the maintainer starts Antigravity from a shell that has sourced the agent identity env file, so the Lead and every subagent inherit it. A Reviewer started through the Role launcher (Section 5) runs in `.agents/worktrees/<id>` with the variables of the file `agent_identity_env` names, and does not start while that file is missing or invalid. Each brief still carries the identity check of `setup` Section 7, item 4 (Stop instead of falling back): a subagent runs it before its first write and stops on the maintainer's account, because nothing has verified that every `run_command` shell inherits that environment.
- **Sessions per unit of work** (`agent-delivery` Section 8): call `invoke_subagent` anew for each unit (a ticket, a fix round, the review of one head) with the handoff brief as its prompt, rather than continuing an earlier subagent; continue one only for a short clarification within the same unit. This adapter defines no agent files, so the turn bound and the 20-line report contract go in each brief.
- **Model tiers** (`agent-delivery` Section 8, Match effort to the unit): this adapter cannot choose a model per subagent: it passes no model to `invoke_subagent`, so every unit runs on the session's model whatever tier `scripts/model_route.py` prints. The map's one home, `model_routing.models` in `.agents/config.json`, therefore has no `antigravity` entry in the template, and `python3 scripts/model_route.py --runtime antigravity` prints `model: unmapped`. Still run the router when `model_routing.enabled` is true, and put its `Model:` line in the brief and the Sessions row, with the printed effort and turn budget as instructions in the brief: the record shows which tier each unit was meant for.

---

## 3. Watching Pull Requests

- Wait for review feedback (`agent-delivery` Section 4) by running `python3 scripts/agent_watch.py <pr> --since <time> --timeout 170` with `run_command` in the foreground, and act on its JSON output when it exits. On a `timeout` event, run it again.

---

## 4. Reviews

- In `delegated` and `prototype` mode (template ADR 0008), run the review loop in `agent-delivery` Sections 3 and 4: start a Reviewer for every ticket PR this session did not write (`.claude/agents/reviewer.md` under Claude Code, or the Role launcher in the next section under Antigravity). Verdict comment shape and the merge helper gate are in template ADR 0014 and `agent-delivery` Section 3.
- Recorded `REVIEW-VERDICT` lines come only from agents the policy hook treats as Reviewers (`review_agents` in `.agents/config.json`); a maintainer's verdict line no longer counts (`AGENTS.md` Section 5). When no recorded path exists, the maintainer merges the PR by hand.
- Under Antigravity the Lead always dispatches a Reviewer for every ticket PR when one can be recorded: use the Role launcher in the next section, a Claude Code Reviewer subagent when the project also uses Claude Code, or, with neither path available for a recorded verdict, stop for the maintainer to merge by hand. Never patch `adapter_agy.py` locally to bind roles another way; that edit is unsupported and is overwritten on template update.

---

## 5. Hooks and Permissions

`.agents/hooks.json` registers a `PreToolUse` hook on `run_command` that runs `.agents/policy/adapter_agy.py`. The adapter translates the shared policy's decisions into AGY's decision values:

| Policy | AGY decision | Effect |
|---|---|---|
| allow | `ask` | Defers to your Always Allow settings (Tier 1 below). |
| ask | `force_ask` | Always prompts: the human-in-the-loop gate of `AGENTS.md` Section 5. |
| deny | `deny` | Hard block. Never rephrase, wrap, or split the command, except once in the stated form its reason marks (`agent-delivery` Section 2, A deny stops the unit): explain the block and ask the user to run it. |

The hook never answers `allow` and never emits `permissionOverrides`. Any hook error answers `deny`.

**Hook entries** (#1178): that `run_command` entry is the only one in `.agents/hooks.json`. Two more wait for a live capture of what Antigravity sends, and until then no hook enforces their rules, so you hold them yourself (both gaps: `agent-delivery` Section 13):

- **File writes**: no entry routes `write_to_file` or `replace_file_content` to the adapter. The adapter decides such a call with `policy.evaluate_file_write` (template ADR 0068) and denies one whose path it cannot read; no captured payload shows which `toolCall.args` key names the file, so an entry would deny every write. A subagent never writes a hook or settings file (`.agents/hooks.json`, `.cursor/hooks.json`, `.grok/hooks/`, `.claude/settings.json`, `.claude/settings.local.json`), `.agents/state/`, a path under `.git`, or the main checkout's `.agents/policy/`; a Reviewer writes no file; and the main session asks the user before it writes a hook or settings file, `.agents/state/`, or a path under `.git`.
- **Stop gate**: no `Stop` entry runs `.agents/policy/gate_on_stop.py`. The `Stop` hook fires (template ADR 0065), but no captured payload shows what it receives or how it blocks a stop, and the gate answers by Claude Code's contract. Before finishing with uncommitted changes, run `lint_command` and `test_command` from `.agents/config.json` yourself and read their output (`AGENTS.md` Section 3).

**Role launcher**: this is the one statement of the launcher procedure for Antigravity; `agent-delivery` Sections 2, 3, 8, and 9 point here (template ADR 0063). The Lead starts the Reviewer only through `python3 scripts/agent_launch.py start --runtime agy --role reviewer --pr <n> --brief-file <f> [--model <slug>]`, then `python3 scripts/agent_launch.py wait <id> --timeout 540` in the foreground, repeating the wait on exit 2 with `TIMEOUT:` as for `scripts/pr_wait.py`, and uses `status <id>` or `stop <id>` when needed. For AGY, treat `print_timeout` in the CLI output as failure even when the process exits 0 (template ADR 0065). A launched Reviewer runs in `.agents/worktrees/<id>`, binds through the launch record, the hook enforces `read_only_agents`, and records a `REVIEW-VERDICT` with `runtime: "antigravity"`. `invoke_subagent` in the IDE carries no launch record and does not bind (#821, template ADR 0065).

**Review verdicts**: AGY's `PreToolUse` payload carries no agent identity ([template ADR 0065](.agents/decisions/0065-antigravity-launch-bound-reviewer-route.md)), so an unbound session is judged as the main session's and cannot post a recorded `REVIEW-VERDICT` while `verdict_provenance` is `true` (#610). The routes to a recorded review are those of Section 4: the Role launcher above, or a Reviewer subagent under Claude Code, whose hook records the verdict with `runtime: "claude"`; without either, `scripts/agent_merge.py` will not merge. Never bind a Reviewer through a prompt prefix, a `/tmp` marker, or environment tricks; those routes are forgeable and are not in the template adapter (#821). Never edit `adapter_agy.py` in the project; the file is template-owned and updates overwrite local changes. On an Antigravity-only install, `/setup` and `scripts/install.sh --runtime antigravity` set `verdict_provenance` to `false` when no other runtime records verdicts, and then `scripts/agent_merge.py` accepts a `REVIEW-VERDICT` by its text without hook provenance; projects that use the launcher or Claude Code should keep `verdict_provenance: true`.

**Hook working directory**: AGY runs hook commands from `.agents/`, so the hook command resolves the repository root itself and fails outside a git repository (template ADR 0004).

**AGY-only rules** (enforced by the adapter): use `view_file`, `write_to_file`, `replace_file_content`, and `list_dir` instead of shell `cat`, `ls`, and `sed`. No inline Python YAML manipulation.

### Tier 1: Global Allowlist

Routine commands run without prompts only if you allowlist them in `~/.gemini/antigravity-cli/settings.json`. Use `command(regex:<pattern>)` entries exclusively, never one-off exact strings:

```json
"command(regex:docker exec .*)"
"command(regex:docker compose (ps|logs|config|images|top).*)"
"command(regex:make (lint|test|coverage).*)"
"command(regex:python3? .*)"
"command(regex:pytest .*)"
"command(regex:git .*)"
"command(regex:gh .*)"
"command(regex:curl .*)"
"command(regex:find .*)"
"command(regex:grep .*)"
"command(regex:head .*)"
"command(regex:wc .*)"
"command(regex:stat .*)"
"command(regex:echo .*)"
"command(regex:which .*)"
"command(regex:pgrep .*)"
"command(regex:ps .*)"
"command(regex:df .*)"
```

Hook `deny` and `force_ask` decisions override these entries.

---

## 6. Zero Server-State Mocking

Never import internal service singletons or monkey-patch process globals inside CLI scripts or `run_command`. Interact with running background services only through public HTTP/REST/WebSocket APIs or official SDKs. The adapter blocks the common forms.

---

## 7. Resuming After Compaction

Read `docs/tasks/<slug>.md` before re-reading any source file. See `agent-task-state`.
