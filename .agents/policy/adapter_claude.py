#!/usr/bin/env python3
"""Claude Code PreToolUse and ConfigChange adapter for the shared command policy.

Wired in .claude/settings.json (PreToolUse matchers "Bash" and
"Edit|Write|NotebookEdit|MultiEdit", ConfigChange matcher "project_settings|local_settings").
Contract:
https://code.claude.com/docs/en/hooks
  allow -> exit 0, no output (Claude Code's native permission settings decide)
  ask   -> exit 0, hookSpecificOutput.permissionDecision = "ask"
  deny  -> exit 2, reason on stderr
A file-tool call is judged by policy.evaluate_file_write on its path as given and on the path
its symlinks resolve to; a ConfigChange to the project's or the local settings is blocked
(template ADR 0068). The file-tool entry runs the adapter with the argument `file-tools`, which
only gives it a command of its own, so scripts/install.sh merges it into a project's settings.
Any adapter error exits 2 (fail closed): other non-zero codes are non-blocking in Claude Code,
and so is exit 0 without output. That includes a SystemExit or KeyboardInterrupt (a
project_policy.py that calls `sys.exit()`), which evaluate_in_time hands back like any error.
So is a hook past its timeout, so an evaluation longer than policy.EVALUATION_BUDGET is denied.
A policy module that cannot be imported (missing, renamed, raising, or not parsing) and an answer
that cannot be written (a closed pipe) exit 2 as well (#646), and so does a decision whose action
is not allow, ask, or deny (a broken or partially updated policy, #651).

When a reviewer subagent posts a verdict, the adapter appends it to the verdict record that
scripts/agent_merge.py trusts (template ADR 0014); if it cannot, the command is blocked. The
record is written as the agent records are (session_records.append_line, #605): a link or a
FIFO at its path blocks the post at once, and nothing is written through a link.

Before each Bash command, for every caller, the adapter runs integrity checks (a) and (b)
through hook_io.integrity_denial (template ADR 0070, decision 3; #1718) and denies the command
while the shared git directory holds a non-sample hook or a program key, naming the file and
key; a check that raises or cannot be imported denies (fail closed).

Each deny or ask is also appended to the agent records (session_records.py, #584). That write
is best effort: a failure is ignored and never changes the decision.

Grok Build also runs these hooks (#1122): a payload with Grok's `hookEventName` gets exit 0, no
output, and no record, whatever its `tool_name`, because adapter_grok.py judges Grok's calls.
"""
import json
import os
import stat
import sys
from pathlib import Path

# A policy that cannot be imported is kept as an error and answered with a deny (#646).
POLICY_ERROR = None
try:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import policy  # noqa: E402
except BaseException as exc:  # noqa: BLE001 - any import failure must fail closed
    policy, POLICY_ERROR = None, exc

try:  # The records are best effort: a missing or broken module must not fail the hook.
    import session_records  # noqa: E402
except BaseException:  # noqa: BLE001 - even a SystemExit must not stop the judging
    session_records = None

try:
    from verdict_recorder import record_verdicts  # noqa: E402
except BaseException:  # noqa: BLE001
    record_verdicts = None

# The integrity check before each command (template ADR 0070, decision 3; #1718) has one home,
# hook_io.integrity_denial. Without it a Bash call is denied (fail closed).
HOOK_IO_ERROR = None
try:
    import hook_io  # noqa: E402
except BaseException as exc:  # noqa: BLE001 - any import failure must fail closed
    hook_io, HOOK_IO_ERROR = None, exc

# The file tools judged by policy.evaluate_file_write, kept here so a policy that cannot be
# imported still fails their calls closed (template ADR 0068).
FILE_TOOLS = frozenset({"Edit", "Write", "NotebookEdit", "MultiEdit"})
# The ConfigChange sources whose change a running session does not take (template ADR 0068).
CONFIG_CHANGE_BLOCKED = frozenset({"project_settings", "local_settings"})


def directory_predicate(base):
    """`is_directory` for policy.evaluate, resolving relative paths against `base`."""
    if not base:
        return None
    return lambda path: Path(base, path).is_dir()


def file_reader(base):
    """`read_file` for policy.evaluate: a file's text, or None when it cannot be read.

    Only a regular file counts: a device, pipe, or symlink to one (`/dev/stdin`) would show the
    hook its own input, not what the command posts (#150).
    """
    def read(path):
        try:
            target = Path(base or ".", path)
            if not target.is_file():
                return None
            return target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
    return read


def script_predicate(base):
    """`is_script` for policy.evaluate (template ADR 0021): True when `path`, relative to
    `base`, a checkout (it holds `.git`), is a regular file reached through no symlink: neither
    the file nor any directory between `base` and it is a symlink. A `review_commands` entry
    naming `python3 scripts/<name>.py` then runs a file of the checkout, never one a link in
    the pull request points to elsewhere."""
    if not base:
        return None

    def is_script(path):
        try:
            parts = Path(path).parts
            if not parts or Path(path).is_absolute() or any(p in (".", "..") for p in parts):
                return False
            root = Path(base)
            if not os.path.lexists(root / ".git"):
                return False
            current = root
            for part in parts:
                current = current / part
                mode = os.lstat(current).st_mode
                if stat.S_ISLNK(mode):
                    return False
            return stat.S_ISREG(mode)
        except (OSError, ValueError):
            return False
    return is_script


def grok_envelope(payload):
    """Whether Grok Build sent the payload: its camelCase `hookEventName` (#1122). Grok runs
    these Claude-format hooks beside its own, and adapter_grok.py, wired in .grok/hooks/,
    judges and records its calls, so this adapter gives no opinion and records nothing,
    whatever `tool_name` says: each command is judged once."""
    return isinstance(payload, dict) and "hookEventName" in payload


def config_change(payload):
    """The status for a ConfigChange event (template ADR 0068): 2 blocks a change to the
    project's or the local hook and permission settings from taking effect in this session;
    every other source passes. Claude Code applies a change the session made through
    /permissions without running the hook, so only a write to the file itself is blocked."""
    source = payload["source"]
    if source in CONFIG_CHANGE_BLOCKED:
        print(f"Blocked by repository policy: a change to {source} "
              f"({payload.get('file_path') or 'the settings file'}) does not take effect in a "
              "running session; the maintainer reviews it and restarts the session "
              "(template ADR 0068).", file=sys.stderr)
        return 2
    return 0


def file_tool_decision(payload, config):
    """(decision, label) for a file-tool call: the stricter of the policy's decisions on the
    path as given and on the path its symlinks resolve to (template ADR 0068). When the real
    path is the path as given, the second judgment would get the same arguments and give the
    same decision, so it is skipped: a deleted directory is then walked once (#1543)."""
    tool_input = payload["tool_input"]
    path = tool_input.get("notebook_path") if payload["tool_name"] == "NotebookEdit" else None
    path = path or tool_input.get("file_path")
    if not isinstance(path, str) or not path:
        raise ValueError(f"the {payload['tool_name']} call names no file path")
    agent = payload.get("agent_type")
    cwd = payload.get("cwd") or os.getcwd()
    target = Path(cwd, path)
    decision = policy.evaluate_file_write(payload["tool_name"], path, config, agent=agent,
                                          cwd=cwd)
    real = os.path.realpath(target)
    if real == path:
        return decision, f"{payload['tool_name']} {path}"
    resolved = policy.evaluate_file_write(payload["tool_name"], real, config, agent=agent,
                                          cwd=cwd)
    rank = {"allow": 0, "ask": 1, "deny": 2}
    if rank.get(resolved.action, 3) > rank.get(decision.action, 3):
        decision = resolved
    return decision, f"{payload['tool_name']} {path}"


def main():
    try:
        payload = json.loads(sys.stdin.read())
        if grok_envelope(payload):
            return 0
        if payload.get("hook_event_name") == "ConfigChange":
            return config_change(payload)
        tool = payload.get("tool_name")
        file_tool = tool in FILE_TOOLS
        if tool != "Bash" and not file_tool:
            return 0
        if POLICY_ERROR is not None:
            raise RuntimeError(f"the policy could not be imported: {POLICY_ERROR!r}")
        # A subagent's call carries its `agent_type`; the main session's carries none.
        config = policy.load_config()
        if file_tool:
            decision, command = file_tool_decision(payload, config)
        else:
            command = payload["tool_input"]["command"]
            read_file = file_reader(payload.get("cwd"))
            if hook_io is None:
                raise RuntimeError(f"hook_io could not be imported: {HOOK_IO_ERROR!r}")
            denial = hook_io.integrity_denial()  # every caller, the Lead included
            # A hook past its timeout does not block, so a slow evaluation is denied first.
            decision = policy.Decision("deny", denial) if denial else policy.evaluate_in_time(
                command, config, is_directory=directory_predicate(payload.get("cwd")),
                agent=payload.get("agent_type"), read_file=read_file,
                is_script=script_predicate(payload.get("cwd")),
                cwd=payload.get("cwd"))
        if decision.action not in ("allow", "ask", "deny"):  # a broken policy denies (#651)
            raise RuntimeError(f"the policy returned an unknown action: {decision.action!r}")
        if decision.action != "deny" and not file_tool:
            if record_verdicts is None:
                raise RuntimeError("verdict_recorder is missing: the verdict cannot be recorded")
            record_verdicts(checkout=payload.get("cwd"), command=command, read_file=read_file,
                            config=config, agent_type=payload.get("agent_type"),
                            agent_id=payload.get("agent_id"), runtime="claude",
                            payload=payload)
    except BaseException as exc:  # noqa: BLE001 - a project policy's SystemExit too
        print(f"Policy hook error (failing closed): {exc!r}", file=sys.stderr)
        return 2

    # The answer is fixed and written before the record, which cannot change it (#584).
    code = 0
    if decision.action == "deny":
        print(f"Blocked by repository policy: {decision.reason}", file=sys.stderr)
        code = 2
    elif decision.action == "ask":
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "ask",
                "permissionDecisionReason": decision.reason,
            }
        }))
    if decision.action in ("deny", "ask"):
        sys.stdout.flush()
        sys.stderr.flush()
        try:
            if session_records:
                session_records.record_decision(
                    payload.get("cwd") or os.getcwd(), config, decision.action, decision.reason,
                    command, agent_type=payload.get("agent_type"),
                    agent_id=payload.get("agent_id"), runtime="claude",
                    project_dir=os.environ.get("CLAUDE_PROJECT_DIR"))
        except BaseException:  # noqa: BLE001 - a record never changes the answer
            pass
    return code


def exit_status():
    """main()'s status once its answer is written, or 2 when the answer cannot be written (#646).

    Python exits 120 when it cannot flush a standard stream at exit, whatever status was asked
    for, so both streams are pointed at the null device (or at None, which Python does not flush,
    when it cannot be opened) before the status is returned.
    """
    try:
        code = main()
        sys.stdout.flush()
        sys.stderr.flush()
        return code
    except BaseException:  # noqa: BLE001 - a closed pipe (BrokenPipeError) blocks the command
        try:
            sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
        except BaseException:  # noqa: BLE001 - no descriptor left: Python skips None at exit
            sys.stdout = sys.stderr = None
        return 2


if __name__ == "__main__":
    sys.exit(exit_status())
