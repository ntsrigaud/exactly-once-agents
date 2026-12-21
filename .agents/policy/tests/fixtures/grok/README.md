# Grok Build Hook Payload Fixtures

`payloads.json` holds the `PreToolUse` payloads Grok Build really sent, captured on 2026-12-13 for ticket #1384 and used by `test_adapter_grok.py` (`GrokCapturedFileToolTest`) for the `write`, `search_replace`, `Delete`, `GetDynamicTools`, and `run_terminal_command` calls.

## Version

- **Grok CLI** (`grok --version`): `grok 2.0.15 (public 1.0.106)`, started as `cursor-agent`, which is the Grok Build agent host. `grok_cli_version` in `payloads.json` names it.

## How They Were Captured

- A scratch git repository outside this one, with a Grok-format `.grok/hooks/` file whose `PreToolUse` matcher group had no matcher, so every tool call reached the hook, wired to a throwaway script that appended its stdin to a log.
- One print-mode run, `grok -p --trust --always-approve`, with a prompt to write a file, edit it, delete it, and run `echo done`. The agent looked up the delete tool (`GetDynamicTools`, `namespace: cursor`, `toolName: Delete`), then called `write`, `search_replace`, `Delete`, and `run_terminal_command`.
- Each entry of `payloads` is one payload as logged, keyed by its `toolName`. Every payload carries `toolInputTruncated: false` and both the camelCase keys and their snake_case aliases.

## Redaction

The scratch repository is `/workspace/repo`, the transcript path is `~/.grok/sessions/<redacted>`, and account fields are left out. Session and tool call ids are random per run and kept as logged.

## Left Out and Not Captured

- The same run also logged one Cursor-format `preToolUse` payload, for the `Shell` call of `echo done` (`hook_event_name: "preToolUse"`, `cursor_version: "headless"`). It is not kept here: it is not a Grok-format payload, and Cursor support is being removed in M28.
- No `CallDynamicTool` payload was captured. In a run without the logging hook, the agent reported deleting the file through `CallDynamicTool`, so the adapter denies that tool, naming it, until a live payload shows where it names its file.

## Subagent and Stop Payloads

`subagent_payloads.json` holds the `SubagentStart`, `SubagentStop`, and `Stop` payloads Grok Build really sent, captured on 2026-12-14 for ticket #1387 and used by `test_gate_on_stop_grok.py` (`GrokCapturedSubagentPayloadTest`, `GrokStopReasonTest`, `GrokSubagentFieldsTest`, `GrokDenyRedoTest`). It has the same form as `payloads.json`, with an `isolation` key, and each entry of `payloads` is one payload as logged, keyed by its event (and, for the two `PreToolUse` payloads, by whose call it was).

- **Grok CLI** (`grok --version`): `grok 2.0.15 (f5c6f2a85b5a, public 1.0.106) [unified]`, which `grok_cli_version` names.
- **How**: a scratch git repository outside this one, with a throwaway hook file `.grok/hooks/capture.json` whose `PreToolUse`, `Stop`, `SubagentStart`, and `SubagentStop` matcher groups appended each event's stdin to a log and answered no decision, and a project agent `.grok/agents/scribe.md` (frontmatter `name: scribe` and a `description`, no tools or hooks). One print-mode run, `grok -p "<prompt>" --trust --always-approve --max-turns 25 --cwd <scratch repository>`, whose prompt asked the main agent to start `scribe` twice, each writing one file. The fixture keeps the first subagent's payloads and both `Stop` payloads; the second subagent's were the same in shape.
- **Redaction**: the scratch repository is `/workspace/repo`, the home directory `/home/user`, and the project slug in the transcript path `workspace-repo`. Unlike `payloads.json`, the transcript paths are kept past the home directory, because where they point is what the stop gate reads: the parent's transcript, or the subagent's own under `subagents/<id>/`. Session, subagent, prompt, and tool call ids are random per run and kept as logged.

What the payloads show:

- `SubagentStart` fires in the parent: its `sessionId` is the parent's, and its `transcriptPath` the parent's transcript. It carries `subagentId`, `subagentType`, `description`, and `promptId`.
- `SubagentStop` fires in the subagent: its `sessionId` equals its `subagentId`, and its `transcriptPath` (alias `transcript_path`) is the subagent's own transcript, `.../agent-transcripts/<parent>/subagents/<id>/<id>.jsonl`. It carries `subagentType`, `phase: "gate"`, `stopHookActive` (alias `stop_hook_active`), and `lastAssistantMessage`. No payload carries Claude Code's `agent_transcript_path`.
- The subagent's own `PreToolUse` carries `subagentType`, and the subagent's id as its `sessionId`, but no `subagentId`.
- The main session sent two `Stop` payloads: `reason: "end_turn"`, with `backgroundTasks`, `sessionCrons`, and `lastAssistantMessage`, then the session-end `reason: "shutdown"`.

Not captured:

- **Worktree isolation**: both subagents ran in the shared workspace (`cwd` is the repository). A second run that asked for an isolated subagent got the agent's answer that its subagent tool takes no `isolation` parameter in this build, although the user guide's Subagents chapter documents one; the parent's call (`spawn_subagent`, kept here) carries `description`, `prompt`, `subagent_type`, and `background` only. So the fixtures show only the shared-workspace case, and whether a worktree subagent's stop names its worktree in `cwd` is still open (`agent-delivery` Section 10, Sessions).
- **Transcript rows**: the payloads name the transcript files, not what they hold, so no row of a Grok transcript, and no deny inside one, is recorded here.

## Hook Process Ancestry

`hook-ancestry.json` holds the process ancestry and environment keys of one `PreToolUse` hook process, captured on 2026-12-14 for ticket #1385 and used by `test_grok_role_binding.py` (`GrokHookAncestryFixtureTest`) for the ancestry check of a launched role's binding (template ADR 0063).

- **Grok CLI**: `grok 2.0.15 (f5c6f2a85b5a, public 1.0.106)`, named in `grok_cli_version`.
- **Run**: one headless turn, `grok -p '<prompt>' --trust --always-approve --max-turns 5 --cwd <scratch repo>`, started from a shell in a scratch repository outside this one, whose `PreToolUse` hook logged its `/proc` ancestry (`chain`, the hook process first) and which of the watched variables it saw (`env`, `env_keys`).
- **What it shows**: the chain is `python3 <- sh <- node <- sh <- grok <- bash <- launcher`, so the process that starts `grok -p` is an ancestor of the hook process, with no shared daemon in between, and that process's environment reaches the hook beside the variables Grok sets (`GROK_SESSION_ID`, `GROK_HOOK_EVENT`, `GROK_WORKSPACE_ROOT`, and the others in `env_keys`).
- **Not set**: no launch marker (`AGENT_ROLE`, `AGENT_LAUNCH_ID`, `AGENTS_HOOK_ROOT` are `null`): template ADR 0063 forbids setting them by hand, and the run did not go through `scripts/agent_launch.py`.
- **Redaction**: the two `launcher` entries are the process that started the shell; its `CLAUDE*` environment keys were present in the hook and are left out, and the scratch repository is `/workspace/repo`.
