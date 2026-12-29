#!/usr/bin/env python3
"""Antigravity (AGY) PreToolUse adapter for the shared command policy.

Wired in .agents/hooks.json (matcher "run_command"). Contract: https://antigravity.google/docs/hooks/
  allow -> "ask"       ("Prompts the user, but respects 'Always Allow' settings")
  ask   -> "force_ask" ("Always prompts the user, ignoring cached permissions")
  deny  -> "deny"
The adapter never answers "allow" ("Automatically allows the tool execution") and never
emits permissionOverrides: granting permission belongs to the user's AGY settings.
Any adapter error answers "deny" (fail closed), a SystemExit or KeyboardInterrupt included (a
project_policy.py that calls `sys.exit()`), which would otherwise end the hook with no answer,
and a policy module that cannot be imported (missing, renamed, raising, or not parsing) or
that cannot build the AGY rules (no `Rule`, or one that raises, #654). An answer that cannot be
written (a closed pipe) ends the hook with exit 2, not with a crash (#646). A decision whose
action is not allow, ask, or deny, or whose reason is not text, is answered with a JSON deny, and
so is an answer that cannot be written as JSON (#651).
Before each `run_command` call, for every caller, the adapter runs integrity checks (a) and
(b) through hook_io.integrity_denial (template ADR 0070, decision 3; #1718) and denies the
command while the shared git directory holds a non-sample hook or a program key, naming the
file and key; a check that raises or cannot be imported denies (fail closed).
Each deny or ask is also appended to the agent records (session_records.py, #584); that write
is best effort and never changes the decision. It goes to the main checkout of the first
workspace root (`workspacePaths[0]`), not of the command's `Cwd`, which the agent chooses.

Gaps under Antigravity (README.md, Shared Policy, Native Enforcement; template ADR 0065):
- A launched role is bound only when the launch record matches its environment and the
  supervisor process is a live ancestor of the hook process; without that binding every call
  is judged as the main session's.
- While `verdict_provenance` is on, a REVIEW-VERDICT post without a bound reviewer is denied
  with VERDICT_NOTE, which names the supported unblock paths, and nothing is recorded (#610).
  The note is added when the policy's own deny is that one (adapter_grok.denies_review_verdict),
  so the command is parsed once, within the evaluation budget (#646). A `--body-file` is read
  inside the workspace or the checkout holding the command's `Cwd` (a sibling worktree,
  #1600) and, when the path is a literal file under a temporary directory, from there too
  (same rules as the mktemp allowlist).
- A `review_commands` entry naming a repository script is checked with the Claude adapter's
  `is_script` predicate (template ADR 0021, #1205), in the directory the command runs in.

File tools (#1178, template ADR 0068): a `write_to_file` or `replace_file_content` call
(FILE_TOOLS) that reaches the adapter is decided by adapter_claude.file_tool_decision, the one
home of the judge: policy.evaluate_file_write on the path as given and as its symlinks resolve,
the stricter decision kept, with the bound role as the agent (none for an unbound call, which
is the main session's). The path is read from the `toolCall.args` keys of FILE_PATH_KEYS, and
a call that names its file under none of them is denied (fail closed). That tuple is empty:
the one captured PreToolUse payload is a `run_command` call (tests/fixtures/agy/payloads.json,
template ADR 0065), so no captured payload shows which key names a file tool's path, whether
it is absolute, or that PreToolUse fires for these tools at all, and none is assumed. Every
file-tool call that reaches the adapter is therefore denied, and `.agents/hooks.json` routes
none here: the gap is recorded in `agent-delivery` Section 13 and closes with a live capture
(the key added to FILE_PATH_KEYS, the payload to the fixtures, then the hook entry).

Stop (#1178): not wired. The Stop hook fires and inherits the launcher's environment (run T1
of tests/fixtures/agy/hook_env.json), but no capture shows its payload or how a hook blocks a
stop, and gate_on_stop.py answers by Claude Code's contract (exit 2, bounded by
`stop_hook_active`); Section 13 records that gap too.

Delivery preflight prompt hook (#716): not wired. The hooks page lists SessionStart,
PreToolUse, PostToolUse, PreInvocation, PostInvocation, and Stop: no prompt-submit event.
PreInvocation can inject steps, but it "Fires before the model is called", on each model call
rather than once per prompt, so it is not used in its place (preflight.py).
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

try:
    from verdict_recorder import record_verdicts  # noqa: E402
    import role_binding  # noqa: E402
except BaseException:  # noqa: BLE001
    record_verdicts = role_binding = None

# The file-tool judge has one home (template ADR 0068): the Claude adapter's. Without it a
# file-tool call is denied (#1178).
FILE_JUDGE_ERROR = None
try:
    from adapter_claude import file_tool_decision  # noqa: E402
except BaseException as exc:  # noqa: BLE001 - any import failure must fail closed
    file_tool_decision, FILE_JUDGE_ERROR = None, exc

try:  # `is_script` has one home (template ADR 0021, #1205); without it no entry names a script.
    from adapter_claude import script_predicate  # noqa: E402
except BaseException:  # noqa: BLE001 - the policy then judges as with no predicate
    script_predicate = None

# The integrity check before each command (template ADR 0070, decision 3; #1718) has one home,
# hook_io.integrity_denial. Without it a `run_command` call is denied (fail closed).
HOOK_IO_ERROR = None
try:
    import hook_io  # noqa: E402
except BaseException as exc:  # noqa: BLE001 - any import failure must fail closed
    hook_io, HOOK_IO_ERROR = None, exc

# The file-writing tools (GEMINI.md, Hooks and Permissions, AGY-only rules).
FILE_TOOLS = ("write_to_file", "replace_file_content")
# The `toolCall.args` keys that name the file such a tool writes. None is recorded: no captured
# payload shows a file tool's args (tests/fixtures/agy/payloads.json), and a key is added here
# only with the capture that shows it (test_agy_hook_env.py checks that).
FILE_PATH_KEYS = ()

# AGY-only rules: AGY exposes structured file tools that should be preferred over shell.
_AGY_RULES = (
    ("deny", r"^cat\b", 'Use view_file or write_to_file instead of "cat".'),
    ("deny", r"^ls\b", 'Use list_dir instead of "ls".'),
    ("deny", r"^sed\b", 'Use replace_file_content instead of "sed".'),
    ("deny", r"^python3?\s+-c\s+.*\byaml\.",
         "Edit YAML with replace_file_content or a structured script, not inline python."),
    ("deny", r"__main__\.__file__\s*=",
         "Monkey-patching __main__.__file__ is forbidden (GEMINI.md: Zero Server-State Mocking)."),
    ("deny", r"\bimport\s+server\b",
         "Importing internal server modules from CLI scripts is forbidden (GEMINI.md: Zero Server-State Mocking)."),
)
# Built under a handler: a policy that imports without a usable `Rule` also denies (#654).
AGY_RULES = ()
try:
    if policy is not None:
        AGY_RULES = tuple(policy.Rule(*rule) for rule in _AGY_RULES)
except BaseException as exc:  # noqa: BLE001 - a policy that cannot build the rules fails closed
    POLICY_ERROR = exc

_DECISIONS = {"allow": "ask", "ask": "force_ask", "deny": "deny"}
# The deny written when an answer cannot be written as JSON (#651).
UNWRITABLE_REASON = "Policy hook error (failing closed): the answer cannot be written as JSON."
VERDICT_NOTE = (" Under Antigravity only a launched Reviewer started through "
                "scripts/agent_launch.py --runtime agy posts a recorded REVIEW-VERDICT line: "
                "otherwise start a Reviewer under Claude Code, whose hook records its verdict, "
                "or the maintainer merges the PR by hand (template ADRs 0063 and 0065).")


def directory_predicate(base):
    """`is_directory` for policy.evaluate, resolving relative paths against `base`."""
    if not base:
        return None
    return lambda path: Path(base, path).is_dir()


def _resolved_under_temporary(path):
    """True when `path` resolves to a regular file below a temporary directory."""
    if policy is None:
        return False
    try:
        target = path.resolve()
    except OSError:
        return False
    if not target.is_file():
        return False
    normal = os.path.normpath(str(target))
    return any(normal.startswith(root) and normal != root.rstrip("/")
               for root in policy._TEMPORARY_DIRECTORIES)


def checkout_root(base):
    """The checkout that holds `base`: the nearest directory at or above it, links resolved,
    with a `.git` entry (a linked worktree's is a `gitdir:` file), or None.

    `base` is the payload's `Cwd`, which the agent's own call supplies. That is acceptable:
    the reader it widens only lets the policy judge the text a command posts (a verdict in
    it is still denied), and the Claude Code adapter's reader resolves against its
    payload's `cwd` the same way."""
    if not base:
        return None
    try:
        start = Path(base).resolve()
    except (OSError, RuntimeError):
        return None
    for directory in (start, *start.parents):
        if os.path.lexists(directory / ".git"):
            return directory
    return None


def file_reader(workspace, base):
    """`read_file` for policy.evaluate: a file's text, or None when it cannot be read.

    A regular file is read when, links resolved, it lies in the workspace or in the checkout
    that holds the command's own directory (a sibling worktree, #1600), or when it is named by
    a literal path below a temporary directory and resolves there."""
    if not workspace:
        return None
    roots = [Path(workspace).resolve()]
    checkout = checkout_root(base)
    if checkout is not None:
        roots.append(checkout)

    def read(path):
        try:
            literal = Path(path)
            target = (literal if literal.is_absolute() else Path(base or workspace, path)).resolve()
            if not target.is_file():
                return None
            if any(target.is_relative_to(root) for root in roots):
                return target.read_text(encoding="utf-8")
            if (literal.is_absolute() and policy._temporary_path(path, False, path)
                    and _resolved_under_temporary(literal)):
                return target.read_text(encoding="utf-8")
            return None
        except (OSError, RuntimeError, UnicodeDecodeError, ValueError):
            return None  # RuntimeError: a symlink loop before Python 3.13
    return read


def file_decision(tool, args, config, base, agent):
    """(decision, label) for a file-tool call: adapter_claude.file_tool_decision on each path
    its `args` name under a FILE_PATH_KEYS key, the strictest kept (template ADR 0068). A call
    with no such key, or one whose value is not a non-empty string, is an error (fail
    closed), and so is every call while no key is recorded."""
    if file_tool_decision is None:
        raise RuntimeError(f"the file-tool judge could not be imported: {FILE_JUDGE_ERROR!r}")
    if not isinstance(args, dict):
        raise TypeError("toolCall.args must be an object that names the file path")
    rank = {"allow": 0, "ask": 1, "deny": 2}
    chosen = label = None
    for key in FILE_PATH_KEYS:
        if key not in args:
            continue
        path = args[key]
        if not isinstance(path, str) or not path:
            raise ValueError(f"toolCall.args.{key} is no file path: {path!r}")
        decision, _ = file_tool_decision({"tool_name": tool, "tool_input": {"file_path": path},
                                          "agent_type": agent, "cwd": base}, config)
        if chosen is None or rank.get(decision.action, 3) > rank.get(chosen.action, 3):
            chosen, label = decision, f"{tool} {path}"
    if chosen is None:
        raise ValueError(f"the {tool} call names no file path under a recorded key "
                         f"(recorded: {list(FILE_PATH_KEYS)}, keys: {sorted(args)})")
    return chosen, label


def main():
    pending = None  # the arguments of the record to append once the answer is written
    try:
        payload = json.loads(sys.stdin.read())
        tool_call = payload["toolCall"]
        tool = tool_call.get("name")
        file_tool = tool in FILE_TOOLS
        if tool != "run_command" and not file_tool:
            result = {"decision": "ask"}
        else:
            args = tool_call["args"]
            command = None if file_tool else args["CommandLine"]
            if POLICY_ERROR is not None:
                raise RuntimeError(f"the policy could not be imported: {POLICY_ERROR!r}")
            if role_binding is None or record_verdicts is None:
                raise RuntimeError("role_binding or verdict_recorder is missing")
            workspace = (payload.get("workspacePaths") or [None])[0]
            # A file tool's args name no recorded directory: its path resolves in the workspace.
            base = (None if file_tool else args.get("Cwd")) or workspace
            if workspace and base:
                base = str(Path(workspace, base))  # an absolute Cwd stays as it is
            agent = role_binding.bound_role(base or workspace or os.getcwd(), Path(__file__))
            config = policy.load_config()
            if file_tool:
                decision, command = file_decision(tool, args, config, base or os.getcwd(), agent)
            else:
                read_file = file_reader(workspace, base)
                if hook_io is None:
                    raise RuntimeError(f"hook_io could not be imported: {HOOK_IO_ERROR!r}")
                denial = hook_io.integrity_denial()  # every caller, bound role or not
                decision = policy.Decision("deny", denial) if denial else policy.evaluate_in_time(
                    command, config, extra_rules=AGY_RULES,
                    is_directory=directory_predicate(base), read_file=read_file, agent=agent,
                    is_script=script_predicate and script_predicate(base), cwd=base)
            if decision.action not in ("allow", "ask", "deny"):
                raise RuntimeError(f"the policy returned an unknown action: {decision.action!r}")
            if decision.action != "deny" and not file_tool:
                record_verdicts(checkout=base or workspace, command=command, read_file=read_file,
                                config=config, agent_type=agent,
                                agent_id=os.environ.get("AGENT_LAUNCH_ID"),
                                runtime="antigravity")
            result = {"decision": _DECISIONS[decision.action]}
            if not isinstance(decision.reason, str):  # never written as JSON: deny (#651)
                raise TypeError(f"the policy returned a reason that is not text: "
                                f"{type(decision.reason).__name__}")
            if decision.action == "deny":
                reason = decision.reason or ""
                from adapter_grok import denies_review_verdict  # its one home
                if denies_review_verdict(decision):
                    reason += VERDICT_NOTE
                if reason:
                    result["reason"] = reason
            elif decision.reason:
                result["reason"] = decision.reason
            if decision.action in ("deny", "ask"):
                pending = (workspace or os.getcwd(), config, decision.action, decision.reason,
                           command, agent, workspace)
    except BaseException as exc:  # noqa: BLE001 - a project policy's SystemExit too
        result = {"decision": "deny", "reason": f"Policy hook error (failing closed): {exc!r}"}
    try:
        text = json.dumps(result)
    except BaseException:  # noqa: BLE001 - always a JSON answer
        text, pending = json.dumps({"decision": "deny", "reason": UNWRITABLE_REASON}), None
    print(text, flush=True)
    try:
        if session_records and pending:
            *arguments, agent, project_dir = pending
            session_records.record_decision(*arguments, agent_type=agent, runtime="antigravity",
                                            project_dir=project_dir)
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