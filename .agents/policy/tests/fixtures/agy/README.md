# Antigravity (AGY) Hook Fixtures

Redacted evidence from ticket #828 live checks on 2026-11-22 under AGY CLI `1.5.14` (`agy --version`), terminal only (no IDE).

## How They Were Captured

- A scratch git repository outside this one at `/workspace/repo` (capture used `/tmp/agy-live-check-828`, rewritten here).
- `.agents/hooks.json` wired `SessionStart`, `PreToolUse` (`run_command`), and `Stop` to `tools/loghook.py`, which appended redacted rows to `hook_log.jsonl` and answered `allow` / `{}`.
- Runs used `agy --print='…'`, `--print-timeout`, `--dangerously-skip-permissions`, and `--model gpt-oss-120b-medium` (quota blocked an early `gemini-3.8-flash-low` run after T1).
- Launch markers were set on the `agy` process environment (`ROLE_MARKER`, `LEAD_MARKER`, `HOOK_ROOT`, and the template launch names for completeness).

## Redaction

Scratch repository paths read `/workspace/repo`. Home and brain paths read `~/.gemini/antigravity-cli/...`. Conversation ids and tool call ids are kept as logged. No account email, token, or username appears.

## Files

- `hook_env.json`: hook-process environment per research question (T1–T3, T6, T7).
- `payloads.json`: a full `PreToolUse` payload sample and print-mode behaviour notes.

`test_agy_hook_env.py` loads `hook_env.json`.