#!/usr/bin/env python3
"""Grok Build PreToolUse adapter for the shared command policy.

Wired in the project's `.grok/hooks/policy.json`, which the installer writes once (the project
owns it; an update adds each template entry it lacks, #1213):

    {"hooks": {"PreToolUse": [
      {"matcher": "Bash|monitor|workflow|scheduler_create|kill_command_or_subagent", "hooks": [
        {"type": "command", "command": "python3 .agents/policy/adapter_grok.py",
         "timeout": 10, "failClosed": true}]},
      {"matcher": "Edit|Write|...|EditNotebook|Delete|CallDynamicTool", "hooks": [
        {"type": "command", "command": "python3 .agents/policy/adapter_grok.py file-tools",
         "timeout": 10, "failClosed": true}]}]}}

Command tools (#1177): the first entry selects every tool that runs a command, the shell tool
(`Bash`) and `monitor`, `workflow`, `scheduler_create` and `kill_command_or_subagent`, and
sets `failClosed: true`, so a hook that times out, crashes, or answers malformed output blocks
the call. A live payload is recorded for the shell tool only. Without the argument
`file-tools` the adapter therefore reads a command only from a call whose `toolName` and
alias `tool_name` both name the shell tool (SHELL_TOOLS), and denies every other PreToolUse
call that reaches it with exit 2 and a reason naming the tool: it guesses no field name, so
those four tools are blocked until their payloads are recorded. That deny, and the deny of a
shell call whose command cannot be read, is the policy's (UnreadCommand, #1405): it reads
`Blocked by repository policy:` and is appended to the agent records like any other, as the
file-tool entry's deny of `CallDynamicTool` is (#1384); only an adapter error, after the event
and truncation checks, still fails closed.

File tools (#1213, template ADR 0068): the second entry selects every Grok edit tool the user
guide's Tool Name Aliases name (`search_replace`, `hashline_edit`, `write`, and the preset
aliases `StrReplace`, `Write`, and `EditNotebook`), and with the argument `file-tools` the
adapter judges the path each names in `file_path`, `path`, or `target_notebook` (FILE_PATH_KEYS,
under `toolInput` or its alias `tool_input`) with adapter_claude.file_tool_decision, the one
home of the judge: policy.evaluate_file_write on the path as given and as its symlinks resolve,
the stricter decision kept. A call inside a subagent carries `subagentType`, which is passed as
the agent; without it the call is the main session's, whose ask is blocked like a shell gate's
(FILE_ASK_REASON). A call with no readable path, or a judge that cannot be imported, is denied.

Deletes and dynamic tools (#1384; payloads captured live on 2026-12-13 under `grok 2.0.15
(public 1.0.106)`, tests/fixtures/grok/): the file-tool entry also selects `Delete`, whose
captured `toolInput` is `{"file_path": ...}`, so its path is judged as a write's: a subagent
is denied a protected path and the main session is asked. It selects `CallDynamicTool` too,
through which an agent reported deleting a file; no payload of it is recorded, so it is denied
with a reason naming the tool and no field of its input is read (UNRECORDED_FILE_TOOLS): a
policy deny, appended to the agent records like any other, not an adapter error.
`GetDynamicTools` only lists tools (its captured `toolInput` names a `namespace` and
`"toolName": "Delete"`, no file and no content), so the entry does not select it, and a call
of it that reaches the adapter gets no opinion (LISTING_TOOLS) once its input is whole and
both tool keys name it.

Contract (https://docs.x.ai/build/features/hooks, "The script contract"): "The event arrives as
JSON on stdin, including `hookEventName`, `sessionId`, `cwd`, `workspaceRoot`, and for tool
events `toolName` and `toolInput`." PreToolUse is "the only blocking event". A hook denies with
`{"decision": "deny", "reason": ...}` on stdout; "Exit code 0 allows, exit code 2 denies.
Everything else — timeouts, crashes, malformed output — is fail-open". So:
  allow -> exit 0, no output (Grok Build's own permission rules still decide)
  ask   -> exit 2, {"decision": "ask", "reason": ...}, the reason also on stderr (#1126). The
           user guide (Hooks, Output): "An `allow`, `ask` or `defer` reply does not lift an
           exit-2 deny", and "At exit 2, a `deny` reply's reason replaces stderr as the deny
           message", so an ask's message is stderr. An ask with exit 0 would reach the
           permission prompt, which "A client running in full always-approve/YOLO mode ...
           will still auto-approve": exit 2 keeps a human-in-the-loop gate blocked, and the
           user runs the command
  deny  -> exit 2, {"decision": "deny", "reason": "Blocked by repository policy: ..."}
Any adapter error exits 2 with a JSON deny and the reason on stderr (fail closed), since a
crash or malformed output would let the call through; that includes a policy module that
cannot be imported, and a SystemExit or KeyboardInterrupt (a project_policy.py that calls
`sys.exit()`), which would otherwise end the hook with exit 0 and no answer. An answer that
cannot be written (a closed pipe) exits 2 too, not 1 or Python's 120 (#646), and so does a
decision whose action is not allow, ask, or deny (#651).

Payload (Grok user guide, Hooks chapter, Writing Hook Scripts, Input; #1121): a PreToolUse event
carries `hookEventName: "pre_tool_use"` (Grok's snake_case value) and the Claude alias
`hook_event_name: "PreToolUse"`, `toolName: "run_terminal_command"` for the shell tool, and
`toolInput: {"command": ...}`, each top-level key with a snake_case alias (`tool_name`,
`tool_input`). Older builds sent `hookEventName: "PreToolUse"`, which is judged too. The
matcher name "Bash" selects the shell tool (the guide's Tool Name Aliases: `Bash` ->
`run_terminal_command`), and without the argument `file-tools` the adapter judges the
`command` of a shell call with the shared policy, as the Claude adapter judges `Bash`; the
command is read from `toolInput` or its alias `tool_input`, which must agree (#1379). A shell
call without a `command` string is denied, so a shell tool that names its command otherwise
is blocked rather than let through unjudged, and so is any other tool the matcher catches
(Command tools, above). Other events get no opinion. The adapter never answers "allow". Each
deny or ask of the policy is appended to the agent records
(session_records.py, #584) after the answer is written; that write is best effort and never
changes the decision. It goes to the main checkout of `workspaceRoot`, never of the command's
`cwd`.

Truncated input (#1219; Grok user guide, Hooks chapter, Writing Hook Scripts, Input, as
installed with the CLI `grok 2.0.15 (public 1.0.106)` in `~/.grok/docs/user-guide/10-hooks.md`,
read 2026-12-13): the payload "also always includes `toolUseId` and `toolInputTruncated`", and
"A cut string hides its end, so a guard that checks a string's text should deny unless `toolInputTruncated` is `false`."
So a PreToolUse call whose `toolInputTruncated` is not the JSON value `false` (`true`, absent,
or any other value) is denied with exit 2 and a reason naming truncation, on both entries:
after the event check, and before the tool is named, a command is read, or a file path is
read (whole_input). The same guide says "A string of 4 KiB or less is never cut, so a field
such as `file_path` stays whole"; the file-tool entry denies all the same, so no path is
judged from a payload that does not say its input is whole. With `false` every decision is as
before.

Agent identity (#1126): a call inside a subagent carries `subagentType`, absent in the main
session (subagent_type, which reads no other key, the environment, or the command). That type
is passed to the policy as the agent, so `read_only_agents` holds for a Grok subagent, and when
the decision is allow, verdict_recorder.record_verdicts, the recorder the Claude adapter uses
too, records the REVIEW-VERDICT a subagent whose type is in `review_agents` posts, with
`runtime: "grok"` (template ADR 0014) and the subagent's own id as `agent_id`, the id its stop
records carry (verdict_agent_id, #1734). A record that cannot be written, or a recorder that
cannot be imported, denies the call.

Launched roles (#1385, template ADR 0063): a role started by scripts/agent_launch.py runs with
AGENT_ROLE, AGENT_LAUNCH_ID and AGENTS_HOOK_ROOT set, and a Grok hook gets the environment of
the process that started `grok`, which is among its ancestors (tests/fixtures/grok/
hook-ancestry.json, captured live on 2026-12-14 under `grok 2.0.15`). Under either marker the
call's agent is the role role_binding.bind_role binds (call_agent): the adapter lies under
AGENTS_HOOK_ROOT, a launch record names the id and the role, and its launcher pid is alive and
an ancestor of the hook. That role is the agent of both entries, ahead of any `subagentType`: a bound read-only role is held to
the read-only allowlist and denied every file write, and the verdict of a bound review agent is
recorded with its launch id as `agent_id`. A marker that no record binds denies the call with
BINDING_DENY and the reason, on both entries, and is never judged as the main session; with no
marker no binding is tried and the call is judged by `subagentType` as before. The helpers the
adapters share live in hook_io.py.

Before each shell command, for every caller and before any role is bound, the adapter runs
integrity checks (a) and (b) through hook_io.integrity_denial (template ADR 0070, decision 3;
#1718) and denies the command while the shared git directory holds a non-sample hook or a
program key, naming the file and key; a check that raises or cannot be imported fails closed.

Gaps under Grok Build (README.md, Shared Policy, Native Enforcement):
- The main session posts no REVIEW-VERDICT line through this hook. While `verdict_provenance`
  is on, its post is denied with VERDICT_NOTE, which names the supported unblock paths, and
  nothing is recorded (#610). The note is added when the policy's own deny is that one
  (denies_review_verdict), so the command is parsed once, within policy.EVALUATION_BUDGET
  (#646). A `--body-file` is read inside the workspace and, when the path is a literal file
  under a temporary directory, from there too (file_reader).
- Project hooks run only after `/hooks-trust` (or `grok --trust`); before that no hook runs: no
  command or file-tool policy, no verdict record, no stop gate. Once trusted, both PreToolUse
  entries set `failClosed: true`, so a hook that times out, crashes, or answers malformed
  output blocks its call (#1177). An update brings a command entry equal to the template's
  earlier one (matcher `Bash`, no `failClosed`) and a file-tool entry equal to its earlier one
  (matcher without `|Delete|CallDynamicTool`) to the template's form, and names an entry of
  either the project edited that is not fail-closed, which stays as it is until it is edited
  by hand (#1379).
- The contract is the user guide's, and most tests feed its documented payloads. The capture
  of 2026-12-13 (tests/fixtures/grok/payloads.json, #1384) recorded live that a whole input
  arrives with `toolInputTruncated: false`: every captured payload carries it, beside the
  camelCase keys and their snake_case aliases. A live check on a Grok Build host has still to
  confirm that the shell call of a template `reviewer` Task carries `subagentType:
  "reviewer"`, that a failing stop gate blocks the stop once, and that a worktree subagent's
  stop payload names its worktree in `cwd`.
- Grok Build also runs the hooks of `.claude/settings.json`. adapter_claude.py sees Grok's
  `hookEventName` (adapter_claude.grok_envelope) and gives no opinion and no record, whatever
  the tool, so each call is judged once, here.

Stop and SubagentStop (#1127, #1122): not this adapter. They can block the stop, and
`.grok/hooks/policy.json` runs gate_on_stop.py on Stop, SubagentStop (timeout 600), and
SubagentStart, the same entries as `.claude/settings.json`, so Grok Build runs each once. That
hook reads the alias `hook_event_name` and runs the stop gate, and on a subagent's stop in its
own worktree the process guard and the ignored-output check, as under Claude Code; its records
name a Grok subagent by `subagentType` and `subagentId`, and give one without a `subagentId`
no agent id (session_records.payload_identity, #1221).

Delivery preflight prompt hook (#716): not wired. Grok Build's UserPromptSubmit hook can block
a prompt (user guide 10-hooks.md:99, grok 2.0.15), but "One current limit:
stdout of an allowing hook is discarded (no `additionalContext`)" (10-hooks.md:121; again at
:754). Grok runs the Claude Code hook of .claude/settings.json (adapter_claude_prompt.py), and its payload
carries the alias `hook_event_name: "UserPromptSubmit"` (10-hooks.md:462), so that hook may
answer with the line, which Grok then drops. The line reaches a Grok Build session through
.grok/rules/grok-adapter.md (its Delivery section), which Grok loads whole in every session; a
PreToolUse or PostToolUse `additionalContext` would reach the model too (10-hooks.md:475,
:519), but only once a tool runs, after the request it should shape has been read.
"""
import json
import os
import sys
from pathlib import Path

# Grok Build lets a crash through, so a policy that cannot be imported (missing, renamed, or
# broken) is kept as an error and answered with a deny once a call reaches the hook.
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

try:  # `is_script` has one home (template ADR 0021, #1162); without it no entry names a script.
    from adapter_claude import script_predicate  # noqa: E402
except BaseException:  # noqa: BLE001 - None judges a repository script as before
    script_predicate = None

# The file-tool judge has one home (template ADR 0068): the Claude adapter's, which judges a
# path as given and as its symlinks resolve and keeps the stricter decision. Without it a
# file-tool call is denied (#1213).
FILE_JUDGE_ERROR = None
try:
    from adapter_claude import file_tool_decision  # noqa: E402
except BaseException as exc:  # noqa: BLE001 - any import failure must fail closed
    file_tool_decision, FILE_JUDGE_ERROR = None, exc

try:  # The temporary-path rule has one home, hook_io.py (#1121, #1385); without it /tmp is unread.
    from hook_io import read_temporary_file  # noqa: E402
except BaseException:  # noqa: BLE001 - None reads only inside the workspace, as before
    read_temporary_file = None

# The integrity check before each command (template ADR 0070, decision 3; #1718) has one home,
# hook_io.integrity_denial. Without it a shell call is denied (fail closed).
INTEGRITY_ERROR = None
try:
    from hook_io import integrity_denial  # noqa: E402
except BaseException as exc:  # noqa: BLE001 - any import failure must fail closed
    integrity_denial, INTEGRITY_ERROR = None, exc

# A launched role is bound through its launch record (template ADR 0063, #1385). Without the
# module a call made under a launch marker is denied; one without a marker is judged as before.
BINDING_ERROR = None
try:
    import role_binding  # noqa: E402
except BaseException as exc:  # noqa: BLE001 - any import failure must fail closed
    role_binding, BINDING_ERROR = None, exc

# The verdict recorder has one home (template ADR 0014), shared with the Claude adapter.
# Without it a shell call is denied, since a reviewer's verdict could not be recorded
# (#1126).
RECORDER_ERROR = None
try:
    from verdict_recorder import record_verdicts  # noqa: E402
except BaseException as exc:  # noqa: BLE001 - any import failure must fail closed
    record_verdicts, RECORDER_ERROR = None, exc

# `hookEventName` of a PreToolUse call: Grok's snake_case value, and the PascalCase value older
# builds sent (#1121).
PRE_TOOL_USE_EVENTS = ("pre_tool_use", "PreToolUse")
ASK_REASON = ("Needs the user's confirmation, which a Grok Build prompt cannot be trusted to "
              "ask for; ask the user to run it yourself: {}")
FILE_ASK_REASON = ("Needs the user's confirmation, which a Grok Build prompt cannot be trusted "
                   "to ask for; ask the user to make this edit: {}")
# The names of the shell tool, the one tool whose command the adapter reads (#1177): the user
# guide's example payload names it `run_terminal_command`, the matcher name `Bash` maps to it,
# and the preset alias names it `Shell` (Hooks, Tool Name Aliases).
SHELL_TOOLS = ("run_terminal_command", "Bash", "Shell")
# The payload keys that name the tool: `toolName` and its snake_case alias.
TOOL_NAME_KEYS = ("toolName", "tool_name")
# The payload keys that hold the tool's input: `toolInput` and its snake_case alias (#1379).
TOOL_INPUT_KEYS = ("toolInput", "tool_input")
# The payload key that says whether Grok Build cut a string of `toolInput` (#1219). Only this
# camelCase key is read: the guide names no snake_case alias of it in a matcher group's input.
TRUNCATED_KEY = "toolInputTruncated"
# The argument of the file-tool entry in .grok/hooks/policy.json (#1213).
FILE_TOOLS_ARG = "file-tools"
# The toolInput keys that name the file a Grok edit tool writes (user guide, Hooks, Tool Name
# Aliases): "`StrReplace` and `Write` name the file in `path`", "`EditNotebook` names the
# notebook in `target_notebook`", and Grok's own tools name it in `file_path`. Every key
# present is judged, and the strictest decision kept.
FILE_PATH_KEYS = ("file_path", "path", "target_notebook")
# File tools the file-tool entry selects whose payload shape is not recorded (#1384): a call
# naming one is denied, naming the tool, before any field of its input is read.
UNRECORDED_FILE_TOOLS = ("CallDynamicTool",)
# Tools that only list other tools and write nothing (#1384): the captured `GetDynamicTools`
# names a namespace and a tool, no file. A call whose every tool key names one gets no opinion.
LISTING_TOOLS = ("GetDynamicTools",)
RANK = {"allow": 0, "ask": 1, "deny": 2}
# Part of the reason of the policy's deny of a REVIEW-VERDICT post (policy.evaluate).
VERDICT_DENY = "posts a REVIEW-VERDICT line; start one to review the PR"
# Appended to the policy's deny of a REVIEW-VERDICT post while verdict provenance is on (#610).
VERDICT_NOTE = (" Under Grok Build only a subagent whose `subagentType` is in review_agents, "
                "or a Reviewer started through scripts/agent_launch.py, posts a recorded "
                "REVIEW-VERDICT line: start a Reviewer subagent, or a Reviewer under Claude "
                "Code, whose hook records its verdict, or the maintainer merges the PR by hand "
                "(README.md, Shared Policy, Native Enforcement; template ADRs 0059 and 0063).")
# The deny of a call made under launch markers that no launch record binds (#1385 AC2).
BINDING_DENY = ("the launched role cannot be bound (template ADR 0063): {}; a role started "
                "through scripts/agent_launch.py is never judged as the main session")


def directory_predicate(base):
    """`is_directory` for policy.evaluate, resolving relative paths against `base`."""
    if not base:
        return None
    return lambda path: Path(base, path).is_dir()


def file_reader(workspace, base):
    """`read_file` for policy.evaluate: a file's text, or None when it cannot be read.

    Relative paths resolve against `base` (the command's directory). Only a regular file that,
    once links are resolved, lies inside the workspace counts, as does a literal absolute path
    under a temporary directory that still resolves there, such as a Reviewer's
    `mktemp /tmp/review-<n>-XXXXXX` verdict file (hook_io.read_temporary_file, the rule's one
    home; #1121, #1385): a path or symlink leading outside those bounds is not read (None),
    and neither is a device or pipe (`/dev/stdin`, #150).
    """
    if not workspace:
        return None
    root = Path(workspace).resolve()

    def read(path):
        try:
            target = Path(base or workspace, path).resolve()
            if not target.is_file():
                return None
            if target.is_relative_to(root):
                return target.read_text(encoding="utf-8")
            return read_temporary_file(path) if read_temporary_file else None
        except (OSError, UnicodeDecodeError, ValueError):
            return None
    return read


def denies_review_verdict(decision):
    """True when `decision` is the policy's deny of a REVIEW-VERDICT post by a call that names no
    agent, which it gives while verdict provenance is on (template ADR 0014).

    It reads the decision of the bounded evaluation and never parses the command again, which
    could run past the hook's timeout (#646).
    """
    return decision.action == "deny" and VERDICT_DENY in (decision.reason or "")


def pre_tool_use(payload):
    """True when either event key names PreToolUse (#1121): Grok Build sends
    `hookEventName: "pre_tool_use"` with the Claude alias `hook_event_name: "PreToolUse"`, and
    older builds sent `hookEventName: "PreToolUse"`."""
    if not isinstance(payload, dict):
        raise TypeError("the hook payload must be a JSON object")
    return (payload["hookEventName"] in PRE_TOOL_USE_EVENTS
            or payload.get("hook_event_name") == "PreToolUse")


def subagent_type(payload):
    """The agent a call runs in: the payload's `subagentType`, or None for the main session.

    The user guide (Hooks, Porting Claude Code hooks): "Subagent identity is `subagentType`, not
    `agent_type`: grok puts it in the payload of the events that can fire inside a subagent",
    and it is "Absent in the main session" (#1126). Only that key is read: never a snake_case
    spelling (`subagent_type`, `agent_type`), the environment (`AGENT_ROLE`), or the command's
    text, which the agent itself writes. A missing, null, or empty value is the main session's;
    any other value that is not a string is an error (fail closed).
    """
    value = payload.get("subagentType")
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise TypeError(f"subagentType must be a string: {value!r}")
    return value


def call_agent(payload, checkout):
    """(agent, launch id, failure) for a call (#1385).

    Without a launch marker in the hook's environment (role_binding.launch_markers) the agent
    is the payload's `subagentType`, else None for the main session, and no binding is tried
    (AC3). Under a marker the agent is the role role_binding.bind_role binds (template ADR
    0063), whatever `subagentType` the call carries, and
    the launch id is AGENT_LAUNCH_ID (AC1); a marker no record binds gives no agent and the
    reason, which denies the call (AC2). A hook gets the environment of the process that
    started `grok`, and that process is among its ancestors (tests/fixtures/grok/
    hook-ancestry.json, captured on 2026-12-14).
    """
    if role_binding is None:
        if not (os.environ.get("AGENT_ROLE") or os.environ.get("AGENT_LAUNCH_ID")):
            return subagent_type(payload), None, None
        raise RuntimeError(f"role_binding could not be imported: {BINDING_ERROR!r}")
    if not role_binding.launch_markers():
        return subagent_type(payload), None, None
    role, failure = role_binding.bind_role(checkout, Path(__file__))
    if failure is not None:
        return None, None, failure
    return role, os.environ.get("AGENT_LAUNCH_ID"), None


def verdict_agent_id(payload, launch_id):
    """The `agent_id` a verdict is recorded under (#1734): the launch id of a launched role,
    else a subagent's own id, the `sessionId` of its call, which the stop hook's records name
    as its `subagentId` (session_records.payload_identity; the capture in tests/fixtures/grok/
    subagent_payloads.json shows the two equal), so scripts/agent_merge.py `void_verdict`
    matches the verdict to the session's `deny_redo` record. None for the main session, or a
    `sessionId` that is no string or disagrees with its alias `session_id`."""
    if launch_id:
        return launch_id
    if subagent_type(payload) is None:
        return None
    session = payload.get("sessionId")
    if not isinstance(session, str) or not session or payload.get("session_id",
                                                                   session) != session:
        return None
    return session


def whole_input(payload):
    """An error (fail closed) unless the payload's `toolInputTruncated` is the JSON value
    `false` (#1219): Grok Build cuts the long strings of a large `toolInput` and "A cut string
    hides its end", so a call whose flag is `true`, absent, or any other value (null, 0, a
    string) is not judged on the part that is left. No path and no command is read before it.
    """
    if TRUNCATED_KEY not in payload:
        raise ValueError(f"the tool input may be truncated: the payload carries no "
                         f"{TRUNCATED_KEY}, so the call cannot be judged on its whole input")
    if payload[TRUNCATED_KEY] is not False:
        raise ValueError(f"the tool input may be truncated: {TRUNCATED_KEY} is "
                         f"{payload[TRUNCATED_KEY]!r}, not false, so the call cannot be judged "
                         f"on its whole input")


class UnreadCommand(LookupError):
    """The command entry's deny of a call whose command is not read (#1405): a tool that is not
    the shell tool, or a shell call whose command cannot be read. It is the policy's deny,
    answered `Blocked by repository policy:` and recorded like any other, with `tool` as the
    record's command; every other error of the adapter still fails closed (fail)."""

    def __init__(self, reason, tool):
        super().__init__(reason)
        self.tool = tool


def tool_label(name):
    """The name of a tool as a record's command: the name itself, or its repr when it is not a
    string (#1405)."""
    return name if isinstance(name, str) else repr(name)


def shell_tool(payload):
    """The name of the shell tool a PreToolUse call runs, read from `toolName` and its alias
    `tool_name`; UnreadCommand, a policy deny, for any other tool (#1177, #1405).

    Every key present must hold a SHELL_TOOLS name, so a call whose two keys disagree is not
    read, and neither is one that names no tool. The command entry's matcher also selects
    `monitor`, `workflow`, `scheduler_create` and `kill_command_or_subagent`: no live payload
    of theirs is recorded, so their command is not looked for under any field name.
    """
    names = [payload[key] for key in TOOL_NAME_KEYS if key in payload]
    if not names:
        raise UnreadCommand("no shell command can be read: the call names no tool", "no tool")
    for name in names:
        if not isinstance(name, str) or name not in SHELL_TOOLS:
            raise UnreadCommand(f"no shell command can be read from tool {name!r}: no live "
                                f"payload shape is recorded for it, and no field is guessed",
                                tool_label(name))
    return names[0]


def shell_command(payload):
    """The command of a PreToolUse call of the shell tool, or None for any other event.

    Grok Build sends `hookEventName: "pre_tool_use"` with the Claude alias
    `hook_event_name: "PreToolUse"`; older builds sent `hookEventName: "PreToolUse"` (#1121).
    A call is judged when either key names PreToolUse, so a payload whose two keys disagree is
    judged rather than let through. A PreToolUse call whose input may be truncated is an error
    first (whole_input, #1219). Only the shell tool's payload is recorded, so a PreToolUse
    call of any other tool is denied next (shell_tool, #1177), and then a shell call without
    a `command` string in its input: each of these two names the tool and is the policy's
    deny (UnreadCommand, #1405), while a cut input fails closed. The input is read from
    `toolInput` and its snake_case alias `tool_input` (#1379;
    the user guide, Porting Claude Code hooks: "grok's stdin envelope uses camelCase keys, and
    also sends Claude's snake_case spelling of these top-level keys"), so a call carrying only
    the alias is judged; every key present must hold the same command, and a call with
    neither key, or whose two keys disagree, is denied naming the tool.
    """
    if not pre_tool_use(payload):
        return None
    whole_input(payload)
    tool = shell_tool(payload)
    keys = [key for key in TOOL_INPUT_KEYS if key in payload]
    if not keys:
        raise UnreadCommand(f"no shell command can be read from tool {tool!r}: the call "
                            f"carries no {' or '.join(TOOL_INPUT_KEYS)}", tool)
    commands = []
    for key in keys:
        tool_input = payload[key]
        if not isinstance(tool_input, dict):
            raise UnreadCommand(f"{key} of tool {tool!r} must be an object", tool)
        if "command" not in tool_input:
            raise UnreadCommand(f"no shell command in {key} of tool {tool!r} "
                                f"(keys: {sorted(tool_input)})", tool)
        if not isinstance(tool_input["command"], str):
            raise UnreadCommand(f"{key}.command of tool {tool!r} must be a string", tool)
        commands.append(tool_input["command"])
    if len(set(commands)) != 1:
        raise UnreadCommand(f"no shell command can be read from tool {tool!r}: toolInput and "
                            f"tool_input name different commands", tool)
    return commands[0]


def unrecorded_file_tool(payload):
    """The UNRECORDED_FILE_TOOLS tool a file-tool call names on either tool key, or None
    (#1384). Only the tool keys are read, never its input."""
    for key in TOOL_NAME_KEYS:
        if key in payload and payload[key] in UNRECORDED_FILE_TOOLS:
            return payload[key]
    return None


def unrecorded_tool_deny(tool):
    """The policy's deny of a call of an UNRECORDED_FILE_TOOLS tool, worded as the command
    entry's deny of a tool whose payload is not recorded (shell_tool, #1177)."""
    return policy.Decision("deny", f"tool {tool!r} is not judged: no live payload shape is "
                                   f"recorded for it yet, so the file it acts on cannot be "
                                   f"read, and no field is guessed")


def lists_tools_only(payload):
    """True when a file-tool call only lists tools: both tool keys are present and name a
    LISTING_TOOLS tool, as in the captured payload (#1384). A call with one key absent is
    judged as a file tool."""
    return all(key in payload and payload[key] in LISTING_TOOLS for key in TOOL_NAME_KEYS)


def file_paths(payload):
    """The paths a file-tool call writes: the value of each FILE_PATH_KEYS key of `toolInput`
    and of its snake_case alias `tool_input` (#1213). A call with no such key, or one whose
    value is not a non-empty string, is an error (fail closed)."""
    inputs = [payload[key] for key in ("toolInput", "tool_input") if key in payload]
    if not inputs:
        raise KeyError("no toolInput names the file path")
    paths = []
    for tool_input in inputs:
        if not isinstance(tool_input, dict):
            raise TypeError("toolInput must be an object that names the file path")
        for key in FILE_PATH_KEYS:
            if key not in tool_input:
                continue
            value = tool_input[key]
            if not isinstance(value, str) or not value:
                raise ValueError(f"toolInput.{key} is no file path: {value!r}")
            if value not in paths:
                paths.append(value)
    if not paths:
        raise ValueError(f"the {payload.get('toolName')!r} call names no file path "
                         f"(keys: {sorted(inputs[0])})")
    return paths


def file_decision(payload, config, base, agent):
    """(decision, label) for a file-tool call: adapter_claude.file_tool_decision on each path,
    the strictest kept (template ADR 0068). `agent` is the call's (call_agent): a bound role,
    else `subagentType` ("Subagent identity is `subagentType`, not `agent_type`", user guide,
    Hooks); None judges the call as the main session's."""
    if file_tool_decision is None:
        raise RuntimeError(f"the file-tool judge could not be imported: {FILE_JUDGE_ERROR!r}")
    tool = payload.get("toolName") or payload.get("tool_name") or "a file tool"
    chosen = label = None
    for path in file_paths(payload):
        decision, _ = file_tool_decision({"tool_name": tool, "tool_input": {"file_path": path},
                                          "agent_type": agent, "cwd": base}, config)
        if chosen is None or RANK.get(decision.action, 3) > RANK.get(chosen.action, 3):
            chosen, label = decision, f"{tool} {path}"
    return chosen, label


def fail(exc):
    """The fail-closed answer: a JSON deny on stdout, the reason on stderr, exit 2."""
    reason = f"Policy hook error (failing closed): {exc!r}"
    print(reason, file=sys.stderr)
    print(json.dumps({"decision": "deny", "reason": reason}), flush=True)
    return 2


def respond(payload, file_tools=False):
    """Judge one decoded payload, write the answer, and return the exit status. With
    `file_tools` (the file-tool entry's argument) the call is a file edit (#1213)."""
    pending = None  # the arguments of the record to append once the answer is written
    unread = None  # the command entry's deny of a command it cannot read (#1405)
    try:
        if file_tools:
            if not pre_tool_use(payload):
                return 0
            whole_input(payload)  # before any path is read (#1219)
            unrecorded = unrecorded_file_tool(payload)  # denied below, recorded (#1384)
            if unrecorded is None and lists_tools_only(payload):
                return 0
        else:
            try:
                command = shell_command(payload)
            except UnreadCommand as exc:  # denied below, recorded (#1405)
                unread, command = exc, exc.tool
            if command is None:
                return 0
        if POLICY_ERROR is not None:
            raise RuntimeError(f"the policy could not be imported: {POLICY_ERROR!r}")
        workspace = payload.get("workspaceRoot") or None
        base = payload.get("cwd") or workspace
        if workspace and base:
            base = str(Path(workspace, base))  # an absolute cwd stays as it is
        # Grok Build lets a call through on the hook's timeout: answer before it.
        config = policy.load_config()
        denial = None
        if not file_tools:  # every caller's shell call, before any role is bound (#1718)
            if integrity_denial is None:
                raise RuntimeError(f"hook_io could not be imported: {INTEGRITY_ERROR!r}")
            denial = integrity_denial()
        agent, launch_id, failure = call_agent(payload, base or workspace or os.getcwd())
        if denial is not None:
            decision = policy.Decision("deny", denial)
        elif failure is not None:  # never judged as the main session (#1385 AC2)
            decision = policy.Decision("deny", BINDING_DENY.format(failure))
            if file_tools:
                command = unrecorded or (payload.get("toolName") or payload.get("tool_name")
                                         or "a file tool")
        elif unread is not None:
            decision = policy.Decision("deny", str(unread))
        elif file_tools and unrecorded is not None:
            decision, command = unrecorded_tool_deny(unrecorded), unrecorded
        elif file_tools:
            decision, command = file_decision(payload, config, base or os.getcwd(), agent)
        else:
            if record_verdicts is None:
                raise RuntimeError(f"the verdict recorder could not be imported: "
                                   f"{RECORDER_ERROR!r}")
            read_file = file_reader(workspace or base, base)
            decision = policy.evaluate_in_time(
                command, config, is_directory=directory_predicate(base), read_file=read_file,
                agent=agent, is_script=script_predicate and script_predicate(base), cwd=base)
        if decision.action not in ("allow", "ask", "deny"):  # a broken policy denies (#651)
            raise RuntimeError(f"the policy returned an unknown action: {decision.action!r}")
        if decision.action not in ("deny", "ask"):
            if not file_tools:
                # A review agent's verdict is recorded before the post runs; a record that
                # cannot be written blocks the post (template ADR 0014, #1126). Only an allow
                # records: an ask, like a deny, never lets the post run under this hook.
                record_verdicts(checkout=base or workspace, command=command,
                                read_file=read_file, config=config, agent_type=agent,
                                agent_id=verdict_agent_id(payload, launch_id),
                                runtime="grok", payload=payload)
            return 0
        reason = decision.reason or ""
        if decision.action == "deny":
            reason = f"Blocked by repository policy: {reason}"
            if denies_review_verdict(decision):
                reason += VERDICT_NOTE
        else:
            reason = (FILE_ASK_REASON if file_tools else ASK_REASON).format(reason)
            print(reason, file=sys.stderr)  # at exit 2, an ask's message is stderr (#1126)
        # Recorded in the workspace's checkout, never in one the command's cwd names.
        pending = (workspace or os.getcwd(), config, decision.action, decision.reason,
                   command, agent, workspace)
    except BaseException as exc:  # noqa: BLE001 - a project policy's SystemExit too
        return fail(exc)
    # The answer is fixed and written before the record, which cannot change it (#584).
    print(json.dumps({"decision": decision.action, "reason": reason}), flush=True)
    try:
        if session_records and pending:
            *arguments, agent, workspace = pending
            session_records.record_decision(*arguments, agent_type=agent, runtime="grok",
                                            project_dir=workspace)
    except BaseException:  # noqa: BLE001 - a record never changes the answer
        pass
    return 2


def main():
    try:
        payload = json.loads(sys.stdin.read())
    except BaseException as exc:  # noqa: BLE001
        return fail(exc)
    return respond(payload, file_tools=sys.argv[1:] == [FILE_TOOLS_ARG])


def exit_status():
    """main()'s status once its answer is written, or 2 when the answer cannot be written (#646).

    Grok Build lets a call through on exit 1, and Python exits 120 when it cannot flush a
    standard stream at exit, whatever status was asked for: so both streams are pointed at the
    null device (or at None, which Python does not flush, when it cannot be opened) before the
    status is returned.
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
