#!/usr/bin/env python3
"""Neo PreToolUse adapter for the shared command policy.

Wired in the project's `.neo/config.toml`, which the installer writes once (the project owns it):

    [hooks]
    required = true

    [[hooks.pre_tool_use]]
    command = "python3"
    args = [".agents/policy/adapter_neo.py"]

Contract (Neo's docs/guide/hooks.md, "Deciding a tool call"): Neo writes one JSON object on stdin
(`tool_name`, `tool_input` with `command` and an optional `cwd` relative to the workspace, and
`cwd`, the workspace or null) and reads the answer from stdout and the exit status:
  allow -> exit 0, no output (Neo's own permission policy still decides)
  ask   -> exit 0, {"decision": "ask", "reason": ...} (Neo shows the reason and its prompt)
  deny  -> exit 0, {"decision": "deny", "reason": ...} (Neo reports the reason to the model)
Any adapter error exits 2 with the reason on stderr: Neo denies a non-zero exit, a timeout, and
malformed output (fail closed). That includes a SystemExit or KeyboardInterrupt (a
project_policy.py that calls `sys.exit()`), which would otherwise end the hook with exit 0 and
no answer: no opinion under Neo. So do a policy module that cannot be imported (missing, renamed,
raising, or not parsing) and an answer that cannot be written (a closed pipe, #646), and a
decision whose action is not allow, ask, or deny (#651). Only Neo's
shell tool, `run_command`, is judged; other tools get no opinion. The adapter never answers
"allow": granting permission stays with Neo.
Before each shell command the adapter runs integrity checks (a) and (b) through
hook_io.integrity_denial (template ADR 0070, decision 3; #1718) and denies the command while
the shared git directory holds a non-sample hook or a program key, naming the file and key; a
check that raises or cannot be imported exits 2 (fail closed).
Each deny or ask is also appended to the agent records (session_records.py, #584) after the
answer is written; that write is best effort and never changes the decision. It goes to the
main checkout of the payload's workspace (`cwd`), never of the command's own `cwd`, which the
agent chooses.

Gaps under Neo (README.md, Shared Policy, Native Enforcement):
- The payload names no agent, so every call is judged as the main session's: `read_only_agents`
  is not enforced, and no agent can post a REVIEW-VERDICT line through this hook, inline or in
  a `--body-file` the hook reads (only files inside the workspace; others are not judged
  readable). The adapter still passes the Claude adapter's `is_script` predicate
  (template ADR 0021, #1205), as every other adapter does, but no `review_commands` entry is
  judged by it while no call names a read-only agent.
- Neo's `stop` hook only observes, so the stop gate and the process guard (gate_on_stop.py)
  do not run.
- Project hooks run only after `neo trust`; `required = true` makes Neo deny every tool call
  until the hook loads, instead of running without it.

Delivery preflight prompt hook (#716): not wired. Neo has a `user_prompt_submit` event, but
"Only `PreToolUse` hooks decide anything (below); the others observe" (Neo's
docs/guide/hooks.md, "Lifecycle hooks"), so a hook cannot add context to the prompt.
"""
import json
import os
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

# The integrity check before each command (template ADR 0070, decision 3; #1718) has one home,
# hook_io.integrity_denial. Without it a shell call is denied (fail closed).
HOOK_IO_ERROR = None
try:
    import hook_io  # noqa: E402
except BaseException as exc:  # noqa: BLE001 - any import failure must fail closed
    hook_io, HOOK_IO_ERROR = None, exc

try:  # `is_script` has one home (template ADR 0021, #1205); without it no entry names a script.
    from adapter_claude import script_predicate  # noqa: E402
except BaseException:  # noqa: BLE001 - the policy then judges as with no predicate
    script_predicate = None

# Neo's shell tool (`command`, optional `cwd`).
SHELL_TOOLS = {"run_command"}


def directory_predicate(base):
    """`is_directory` for policy.evaluate, resolving relative paths against `base`."""
    if not base:
        return None
    return lambda path: Path(base, path).is_dir()


def file_reader(workspace, base):
    """`read_file` for policy.evaluate: a file's text, or None when it cannot be read.

    Relative paths resolve against `base` (the command's own directory). Only a regular file
    that, once links are resolved, lies inside the workspace counts: a path or symlink leading
    outside it is not read (None), and neither is a device or pipe (`/dev/stdin`, #150).
    """
    if not workspace:
        return None
    root = Path(workspace).resolve()

    def read(path):
        try:
            target = Path(base or workspace, path).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                return None
            return target.read_text(encoding="utf-8")
        except (OSError, RuntimeError, UnicodeDecodeError, ValueError):
            return None  # RuntimeError: a symlink loop before Python 3.13 (#629)
    return read


def main():
    pending = None  # the arguments of the record to append once the answer is written
    try:
        payload = json.loads(sys.stdin.read())
        answer = None
        if payload.get("tool_name") in SHELL_TOOLS:
            tool_input = payload["tool_input"]
            command = tool_input["command"]
            if not isinstance(command, str):
                raise TypeError("tool_input.command must be a string")
            if POLICY_ERROR is not None:
                raise RuntimeError(f"the policy could not be imported: {POLICY_ERROR!r}")
            # The command's own working directory (relative to the workspace), else the workspace.
            workspace = payload.get("cwd")
            relative = tool_input.get("cwd")
            base = str(Path(workspace, relative)) if workspace and relative else workspace
            # Neo denies a hook past its timeout; answer before it with the policy's reason.
            config = policy.load_config()
            if hook_io is None:
                raise RuntimeError(f"hook_io could not be imported: {HOOK_IO_ERROR!r}")
            denial = hook_io.integrity_denial()  # every caller, before the policy
            decision = policy.Decision("deny", denial) if denial else policy.evaluate_in_time(
                command, config, is_directory=directory_predicate(base),
                read_file=file_reader(workspace, base),
                is_script=script_predicate and script_predicate(base), cwd=base)
            if decision.action not in ("allow", "ask", "deny"):  # a broken policy (#651)
                raise RuntimeError(f"the policy returned an unknown action: "
                                   f"{decision.action!r}")
            if decision.action in ("deny", "ask"):
                reason = decision.reason or ""
                if decision.action == "deny":
                    reason = f"Blocked by repository policy: {reason}"
                answer = {"decision": decision.action, "reason": reason}
                # Recorded in the workspace's checkout, never in one the command's cwd names.
                pending = (workspace or os.getcwd(), config, decision.action, decision.reason,
                           command, workspace)
    except BaseException as exc:  # noqa: BLE001 - a project policy's SystemExit too
        print(f"Policy hook error (failing closed): {exc!r}", file=sys.stderr)
        return 2
    # The answer is fixed and written before the record, which cannot change it (#584).
    if answer is not None:
        print(json.dumps(answer), flush=True)
    try:
        if session_records and pending:
            *arguments, workspace = pending
            session_records.record_decision(*arguments, runtime="neo", project_dir=workspace)
    except BaseException:  # noqa: BLE001 - a record never changes the answer
        pass
    return 0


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
