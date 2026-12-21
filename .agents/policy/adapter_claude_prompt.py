#!/usr/bin/env python3
"""Claude Code UserPromptSubmit adapter for the delivery preflight line (#716).

Wired in .claude/settings.json (UserPromptSubmit), with no matcher and no `onFailure`:

    {"hooks": [{"type": "command", "timeout": 10,
                "command": "python3 \"$CLAUDE_PROJECT_DIR/.agents/policy/adapter_claude_prompt.py\""}]}

Contract (https://code.claude.com/docs/en/hooks#userpromptsubmit): the payload carries the
common fields and `prompt`, "the submitted text"; `hookSpecificOutput.additionalContext` is a
"String added to Claude's context alongside the submitted prompt"; exit 2 "Blocks the prompt,
so it never reaches Claude", and any other failure is a non-blocking error.
  a delivery request -> exit 0, {"continue": true, "hookSpecificOutput": {"hookEventName":
                        "UserPromptSubmit", "additionalContext": preflight.PREFLIGHT_LINE}}
  anything else      -> exit 0, no output
preflight.context_line decides, from the prompt and the project's .agents/config.json (next to
this file's directory). The hook fails open: any error, a missing or broken preflight module, a
SystemExit or KeyboardInterrupt included, ends it with exit 0 and no output, so it never
blocks a prompt. It never writes, records, or echoes the prompt: the only output is the line.

Other runtimes run this file too: Grok Build runs .claude/settings.json hooks and sends Claude's
PascalCase event name under the `hook_event_name` alias beside its own `hookEventName` (user
guide 10-hooks.md:462, grok 2.0.15), so this adapter answers a Grok prompt as it answers Claude
Code's. Grok discards the output of an allowing UserPromptSubmit hook (10-hooks.md:121), so the
line never reaches a Grok session: .grok/rules/grok-adapter.md carries it instead. The explicit
`"continue": true` keeps the answer an allow wherever `continue` is read (10-hooks.md:118).
"""
import json
import os
import sys
from pathlib import Path

EVENT = "UserPromptSubmit"


def main():
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import preflight

        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict) or payload.get("hook_event_name") != EVENT:
            return 0
        config = preflight.load_config(Path(__file__).resolve().parents[1] / "config.json")
        line = preflight.context_line(payload.get("prompt"), config)
        if line is None:
            return 0
        answer = json.dumps({"continue": True, "hookSpecificOutput": {
            "hookEventName": EVENT, "additionalContext": line}})
    except BaseException:  # noqa: BLE001 - the hook fails open: nothing may block the prompt
        return 0
    try:
        sys.stdout.write(answer + "\n")
        sys.stdout.flush()
    except BaseException:  # noqa: BLE001 - a closed pipe must not turn into a blocking exit
        # Python exits 120 when it cannot flush stdout at exit: point it at the null device.
        try:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        except BaseException:  # noqa: BLE001 - no descriptor left: Python skips None at exit
            sys.stdout = None
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
