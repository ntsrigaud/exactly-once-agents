#!/usr/bin/env python3
"""Claude Code and Grok Build PostToolUse hook: warn a subagent at fractions of its turn budget
(#952, #936; Grok Build #1220, below), and name the gitignored output its worktree would lose
(#1251, below).

Wired in .claude/settings.json (PostToolUse), with no matcher, so it runs after every tool call:

    {"hooks": [{"type": "command", "timeout": 10,
                "command": "python3 \"$CLAUDE_PROJECT_DIR/.agents/policy/turn_budget.py\""}]}

Contract (https://code.claude.com/docs/en/hooks#posttooluse): the payload carries the common
fields (`session_id`, `transcript_path`, `cwd`, `hook_event_name`), and `agent_id` and
`agent_type` when the hook fires inside a subagent, as the PreToolUse payload the policy adapter
records does; PostToolUse adds `tool_name`, `tool_input`, `tool_response`, and `tool_use_id`.
`hookSpecificOutput.additionalContext` adds text to the model's context for its next request.

A subagent sees no turn counter, so it can reach its `maxTurns` with its work uncommitted. This
hook counts the subagent's assistant turns in its transcript and, at the first tool call at or
past one of the warning turns, answers once with a reminder naming that turn and the budget:
  - the transcript is `transcript_path` when it is the subagent's own (`agent-<agent_id>.jsonl`),
    else `<transcript_path without .jsonl>/subagents/agent-<agent_id>.jsonl`, where Claude Code
    keeps a subagent's transcript (the path SubagentStop reports as `agent_transcript_path`);
  - a turn is one assistant message (its `message.id`; Claude Code writes one row per content
    block), API error rows excluded; the turn of this call is the message holding `tool_use_id`.
    Claude Code may write that message only after the hook runs (#1030): a call whose id is not
    in the transcript yet is on the turn after the last message, or on the last message itself
    when that one holds no tool call yet (its text row came first), so it is never counted twice;
  - the budget is the `maxTurns` line of `.claude/agents/<agent_type>.md` in the project;
  - the warning turns are each fraction of `turn_warnings` in .agents/config.json times the
    budget, rounded up: the default DEFAULT_FRACTIONS when the key is missing or true; false, or
    any value that is not a list of numbers between 0 and 1, warns at no turn;
  - "once" is kept in a marker per agent and warning turn, `<agent_id>-<turn>` in STATE_DIR of
    the main checkout (the environment variable STATE_ENV names another directory and is
    resolved, so a symlinked parent is not rejected by O_NOFOLLOW), created with O_EXCL and
    O_NOFOLLOW: a call at or past warning turns without markers claims them all
    and warns once, at its own turn, so a skipped warning turn (a jump past it between calls)
    still warns and parallel calls of one turn warn once. When the markers cannot be read or
    written, the hook adds nothing: it fails open, never warns on every call.
Each warning is also a `turn_warning` record (session_records.record_turn_warning), which
`"agent_records": false` turns off without turning off the warning.

Grok Build (#1220). Grok also runs this hook, from the PostToolUse entry it imports from
.claude/settings.json and from the same entry in .grok/hooks/policy.json; the two commands
are the same, so Grok runs it once per call ("a handler that several selected groups name runs
once per call", user guide 10-hooks.md:360, grok 2.0.15), and a second run would find each
marker claimed. A payload that carries Grok's `hookEventName` is read as Grok's (identity):
  - the type is `subagentType` ("Subagent identity is `subagentType`, not `agent_type`",
    10-hooks.md:757), absent in the main session, which gets nothing;
  - the id is `sessionId` (alias `session_id`), the subagent's own id in the captured
    PreToolUse of a subagent (tests/fixtures/grok/subagent_payloads.json), taken only when
    `transcript_path` (alias of `transcriptPath`) is that subagent's own transcript,
    `<parent>/subagents/<id>/<id>.jsonl`, as the capture shows: a SubagentStart's `sessionId`
    names the parent (#1221), whose transcript is not under `subagents/`;
  - a turn is one row with `role: "assistant"` and no `type`: the transcript the capture of
    2026-12-14 left beside its payloads holds one row per assistant message, text and tool
    calls together, each call's `id` the payload's `toolUseId`, with no message id. Whether
    Grok writes the message before PostToolUse runs is not recorded, so the rule of #1030
    above applies as it does to Claude Code;
  - the budget is the same `.claude/agents/<subagentType>.md` `maxTurns`: the generated
    `.grok/agents/<role>.md` copy it into their body, and Grok's agent definitions have no
    turn limit field (only a headless run's `--max-turns`, 14-headless-mode.md:62);
  - the warning, markers, and notice are those above, and the record names `runtime: "grok"`.
No PostToolUse payload of a Grok subagent is captured: its keys are the guide's ("Every event
carries the same common fields: `hookEventName`, `sessionId`, `cwd`, ...", 10-hooks.md:462;
the snake_case aliases, 10-hooks.md:739) and the captured PreToolUse's. The guide delivers a
PostToolUse `additionalContext` to the model next to the tool result (10-hooks.md:519).

Nothing is guessed: without a subagent's identity (the main session), a safe id and type, the
transcript, a `maxTurns`, or the state directory, the hook adds nothing. It never blocks a tool
call and fails open: any error ends it with exit 0 and no output. It only reads, apart from the
markers and the record.

The ignored-output notice (#1251). The same hook tells a subagent in its own worktree about a
gitignored file under docs/tasks/, docs/research/, or docs/drafts/ that the main checkout lacks
or holds otherwise, after the tool call that left it: the SubagentStop check of gate_on_stop.py
(#581) names such a file only once the hand-back has ended the run, when no turn can act on it.
  - the worktree is the first directory at or above the payload's `cwd` that has a `.git`
    entry, when that entry is a file (a linked worktree); a `.git` directory is a main
    checkout, which gets no notice. Finding it runs no command;
  - the files are those of gate_on_stop.unsaved_output, which the stop check reads too: one
    `git ls-files` over the three directories, and a second git command only when a file is
    listed. gate_on_stop is imported only for such a worktree;
  - each file is named once per agent: its marker is `<agent_id>-<number>` beside the warning
    markers, the number being NOTICE_BASE plus the first 8 bytes of the SHA-256 of its name, so
    it is past every turn number and scripts/agents_clean.py removes it with the agent's
    warning markers. A later change to a file already named is not named again;
  - the notice needs no `maxTurns`, transcript, or `turn_warnings`, and writes no record. When
    a turn warning is due on the same call, both lines share one `additionalContext`, the
    warning first;
  - any error in the check (git, the markers, the import) adds no notice and leaves the turn
    warning as it is. Each git command is ended after NOTICE_GIT_TIMEOUT seconds, which counts
    as such an error, and the notice is read before the turn warning claims its marker: a
    hook killed at its timeout while git runs has claimed no warning, so a later call gives it.

Section reads (#1829). The hook has no matcher, so it also sees which skill files a session
reads, the main session's too, and writes one `section_read` record per file per call
(session_records.record_section_read). `.claude/settings.json` needs no change for it.
  - a skill file is a `SKILL.md` or a `references/<N>-<slug>.md` of a skill, under
    `.agents/skills/` or the `.claude/skills/` mirror, at the top of the main checkout or of
    one of its linked worktrees (the directory holding the tree has a `.git` entry and the
    same main checkout as this hook's project), and it exists. Finding it runs no command;
  - the tool is read from `tool_name` and Grok Build's `toolName`, its input from `tool_input`
    and `toolInput`; keys that disagree name no tool. Three ways are recorded, each under its
    own `how`: "read", the file-reading tool (READ_TOOLS) whose `file_path` is such a file,
    taken against `cwd` when relative; "skill", the skill-loading tool (SKILL_TOOLS) whose
    `skill` names a directory of the project's `.agents/skills/` (the key is the one a
    Claude Code session transcript shows for the call; no Grok payload of it is captured);
    and "command", the shell tool (SHELL_TOOLS) whose command text names such a path, which
    says that a command named the file, not that it was read. A command adds at most
    SECTION_READS_PER_CALL records, each file once, and only its first MAX_COMMAND_CHARS
    characters are searched;
  - the record names the subagent as the turn warning does (identity); a payload that names
    none is the main session's, recorded with a null agent type and id. `session` is the
    payload's session id when it is a safe name;
  - what it cannot see: a file read through a pipe or by a path the command does not spell
    (a glob, a variable, `xargs`), a tool the hook does not name (a search tool, an MCP
    tool), the skills a runtime preloads without a tool call, and a call that failed, for
    which no PostToolUse fires;
  - it never changes the answer: the files are looked for before the config is read, a call
    that names none reads nothing more, `"agent_records": false` writes nothing, and any
    error writes no record and leaves the turn warning and the notice as they are.
"""
import hashlib
import json
import math
import os
import re
import stat
import sys
from pathlib import Path

EVENT = "PostToolUse"
DEFAULT_FRACTIONS = (0.5, 0.75, 0.9)
# A transcript larger than this is not read: the hook must answer within its timeout.
MAX_TRANSCRIPT_BYTES = 64 * 1024 * 1024
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
MAX_TURNS = re.compile(r"maxTurns:\s*(\d+)\s*")
STATE_DIR = Path(".agents") / "state" / "turn_budget"
STATE_ENV = "TURN_BUDGET_STATE_DIR"
# A notice marker's number starts here: 21 digits, past every turn number (#1251).
NOTICE_BASE = 10 ** 20
NOTICE_THEN = "before your hand-back, which ends your run"
# Seconds each git command of the notice may run: two of them end well inside the hook's 10.
NOTICE_GIT_TIMEOUT = 2
# Section reads (#1829). The tools whose call names a skill file: Claude Code's name, then the
# Grok Build names its user guide maps it to (10-hooks.md, Tool Name Aliases: `Read` to
# `read_file`, `Bash` to `run_terminal_command` and, as a client tool name, `Shell`).
READ_TOOLS = ("Read", "read_file")
SKILL_TOOLS = ("Skill",)
SHELL_TOOLS = ("Bash", "run_terminal_command", "Shell")
TOOL_NAME_KEYS = ("tool_name", "toolName")
TOOL_INPUT_KEYS = ("tool_input", "toolInput")
SESSION_KEYS = ("session_id", "sessionId")
# The records one command may add, and the characters of its text that are searched.
SECTION_READS_PER_CALL = 16
MAX_COMMAND_CHARS = 64 * 1024
_SKILL_FILE = (r"(?P<tree>\.agents|\.claude)/skills/(?P<skill>[A-Za-z0-9][A-Za-z0-9_-]{0,127})/"
               r"(?P<file>SKILL\.md|references/(?P<section>\d{1,6})-[A-Za-z0-9_-]+\.md)")
# A whole path that names a skill file, and such a path inside a command's text: there it is a
# run of path characters, so it starts after a space, a quote, or an operator, and `top` is
# the directory before the tree ("" for a path relative to the working directory).
SKILL_PATH = re.compile(rf"(?P<top>.*/){_SKILL_FILE}", re.ASCII | re.DOTALL)
_PATH_CHARS = r"A-Za-z0-9_.~/+@%-"
SKILL_PATH_IN_TEXT = re.compile(
    rf"(?<![{_PATH_CHARS}])(?P<top>(?:[{_PATH_CHARS}]*/)?){_SKILL_FILE}"
    r"(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])", re.ASCII)
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_MARKER = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def fractions(config):
    """The configured warning fractions: DEFAULT_FRACTIONS when `turn_warnings` is missing or
    true; () when it is false or not a non-empty list of numbers strictly between 0 and 1."""
    value = config.get("turn_warnings", True)
    if value is True:
        return DEFAULT_FRACTIONS
    if (not isinstance(value, list) or not value
            or not all(isinstance(f, (int, float)) and not isinstance(f, bool) and 0 < f < 1
                       for f in value)):
        return ()
    return tuple(value)


def warning_turns(fractions_, max_turns):
    """The turns at which a subagent with `max_turns` is warned."""
    return {math.ceil(round(f * max_turns, 6)) for f in fractions_}


def max_turns(root, agent_type):
    """The `maxTurns` in the frontmatter of the project's `.claude/agents/<agent_type>.md`."""
    path = Path(root) / ".claude" / "agents" / f"{agent_type}.md"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            return None
        match = MAX_TURNS.fullmatch(line)
        if match:
            value = int(match.group(1))
            return value if value > 0 else None
    return None


def _safe(*names):
    return all(isinstance(name, str) and SAFE_NAME.fullmatch(name) for name in names)


def grok_transcript(payload, agent_id):
    """The Grok subagent's own transcript, `<parent>/subagents/<id>/<id>.jsonl`, when the
    payload's `transcript_path` names `agent_id` so (and its `transcriptPath`, when sent,
    agrees); else None."""
    given = payload.get("transcript_path")
    if not isinstance(given, str) or not given or payload.get("transcriptPath", given) != given:
        return None
    path = Path(given)
    if (path.name, path.parent.name, path.parent.parent.name) != (
            f"{agent_id}.jsonl", agent_id, "subagents"):
        return None
    return path


def identity(payload):
    """(agent_id, agent_type, runtime) of the subagent whose call the payload reports, or
    None for the main session or a name that is not safe. A payload with Grok's
    `hookEventName` is Grok Build's: its `subagentType` and, as the id, its `sessionId`,
    taken only when its own transcript names that id (grok_transcript); any other is Claude
    Code's, read from `agent_id` and `agent_type` as before."""
    if "hookEventName" not in payload:
        agent_id, agent_type = payload.get("agent_id"), payload.get("agent_type")
        return (agent_id, agent_type, "claude") if _safe(agent_id, agent_type) else None
    agent_type, agent_id = payload.get("subagentType"), payload.get("sessionId")
    if (not _safe(agent_id, agent_type) or payload.get("session_id", agent_id) != agent_id
            or grok_transcript(payload, agent_id) is None):
        return None
    return agent_id, agent_type, "grok"


def transcript_of(payload, agent_id, runtime="claude"):
    """The subagent's transcript path, or None."""
    if runtime == "grok":
        return grok_transcript(payload, agent_id)
    given = payload.get("transcript_path")
    if not isinstance(given, str) or not given:
        return None
    path = Path(given)
    name = f"agent-{agent_id}.jsonl"
    if path.name == name:
        return path
    if path.suffix != ".jsonl":
        return None
    return path.with_suffix("") / "subagents" / name


def _read(path):
    """The text of the regular file at `path`, under MAX_TRANSCRIPT_BYTES, or None."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_TRANSCRIPT_BYTES:
            return None
        with os.fdopen(os.dup(fd), "rb") as handle:
            return handle.read().decode("utf-8", errors="replace")
    finally:
        os.close(fd)


def turns(text):
    """Each assistant message of a transcript, in order, as the list of its tool call ids."""
    messages = {}
    for line in text.splitlines():
        if '"assistant"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("isApiErrorMessage"):
            continue
        # Claude Code's row names its kind in `type`; Grok Build's has no `type`, only `role`.
        kind = row["type"] if "type" in row else row.get("role")
        if kind != "assistant":
            continue
        message = row.get("message")
        if not isinstance(message, dict):
            continue
        key = message.get("id") or row.get("requestId") or object()
        calls = messages.setdefault(key, [])
        content = message.get("content")
        for block in content if isinstance(content, list) else ():
            if isinstance(block, dict) and block.get("type") == "tool_use":
                calls.append(block.get("id"))
    return list(messages.values())


def current_turn(messages, tool_use_id):
    """The turn (1-based) of the message holding `tool_use_id`, or None without a turn. Without
    an id, the last turn. An id not in the transcript yet is on the next turn, or on the last
    message when that one holds no tool call yet (#1030)."""
    if not tool_use_id:
        return len(messages) or None
    for index, calls in enumerate(messages, start=1):
        if tool_use_id in calls:
            return index
    if messages and not messages[-1]:
        return len(messages)
    return len(messages) + 1


def _session_records():
    """The sibling session_records module (the hook runs as a script, outside any package)."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import session_records

    return session_records


def state_dir(root):
    """The directory of the warning markers: STATE_ENV, else STATE_DIR in the main checkout of
    `root`; None outside a checkout. STATE_ENV is resolved, which follows a symlink in any
    component (macOS `/tmp`, or the last one) and makes a relative path absolute, so it is
    walked as a real path: `claim` opens each component with O_NOFOLLOW (#1037). The janitor
    (`scripts/agents_clean.py`) calls this too, so both name one directory (#1156)."""
    if os.environ.get(STATE_ENV):
        return Path(os.environ[STATE_ENV]).resolve()
    checkout = _session_records()._main_checkout(root)
    return checkout / STATE_DIR if checkout is not None else None


def claim(directory, agent_id, due):
    """Create the marker of each warning turn in `due` for `agent_id` under `directory`; True
    when at least one was new. Directories are created when missing and opened with
    O_NOFOLLOW; an OSError other than an existing marker propagates."""
    return bool(claimed(directory, agent_id, due))


def claimed(directory, agent_id, due):
    """Create the marker `<agent_id>-<number>` of each number in `due` under `directory`, as
    `claim` does; the numbers whose marker was new, in the order of `due`."""
    parts = directory.parts
    fd = os.open(parts[0], os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in parts[1:]:
            try:
                os.mkdir(part, 0o755, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, _DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        new = []
        for turn in due:
            try:
                os.close(os.open(f"{agent_id}-{turn}", _MARKER, 0o600, dir_fd=fd))
            except FileExistsError:
                continue
            new.append(turn)
        return new
    finally:
        os.close(fd)


def context(line):
    """The hook's answer that adds `line` to the model's context."""
    return {"hookSpecificOutput": {"hookEventName": EVENT, "additionalContext": line}}


def warning_line(turn, budget):
    return (f"Turn budget: turn {turn} of {budget} (maxTurns) has ended. Now commit and push "
            "your green work, and report what remains if you cannot finish before the cap.")


def warning(turn, budget):
    """The hook's answer for a warning at `turn` of `budget`."""
    return context(warning_line(turn, budget))


def worktree_of(payload):
    """The linked worktree holding the payload's `cwd`, or None: the first directory at or
    above it with a `.git` entry, when that entry is a file. No command is run."""
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return None
    start = Path(cwd)
    for directory in (start, *start.parents):
        entry = directory / ".git"
        if entry.is_file():
            return directory
        if entry.is_dir():
            return None
    return None


def notice_marker(name):
    """The marker number of the file `name`: NOTICE_BASE plus 8 bytes of its SHA-256."""
    digest = hashlib.sha256(name.encode("utf-8", "surrogateescape")).digest()
    return NOTICE_BASE + int.from_bytes(digest[:8], "big")


def _gate_on_stop():
    """The sibling gate_on_stop module, which holds the ignored-output check (#581)."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import gate_on_stop

    return gate_on_stop


def output_notice(payload, root, agent_id):
    """The ignored-output line for a subagent's call in its own worktree, or None (#1251): the
    files of gate_on_stop.unsaved_output this agent was not told about yet, each claimed with
    a marker. It never raises: any error adds no notice."""
    try:
        worktree = worktree_of(payload)
        if worktree is None:
            return None
        gate = _gate_on_stop()
        found = gate.unsaved_output(worktree, timeout=NOTICE_GIT_TIMEOUT)
        directory = state_dir(root) if found else None
        if directory is None:
            return None
        markers = {name: notice_marker(name) for name in found}
        new = set(claimed(directory.absolute(), agent_id, sorted(set(markers.values()))))
        names = [name for name in found if markers[name] in new]
        if not names:
            return None
        return gate.ignored_output_message(worktree, names, NOTICE_THEN)
    except Exception:  # noqa: BLE001 - the notice fails open and leaves the turn warning
        return None


def load_config(root):
    try:
        config = json.loads((Path(root) / ".agents" / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return config if isinstance(config, dict) else {}


def tool_call(payload):
    """(tool name, tool input) of the call the payload reports, or (None, None): the name
    under TOOL_NAME_KEYS and the input under TOOL_INPUT_KEYS, as Claude Code and Grok Build
    name them. Keys that disagree, a name that is no text, and an input that is no object
    name no call."""
    names = [payload[key] for key in TOOL_NAME_KEYS if key in payload]
    inputs = [payload[key] for key in TOOL_INPUT_KEYS if key in payload]
    if (not names or not inputs or any(name != names[0] for name in names)
            or any(given != inputs[0] for given in inputs)
            or not isinstance(names[0], str) or not isinstance(inputs[0], dict)):
        return None, None
    return names[0], inputs[0]


def _skill_file(match, cwd, root):
    """(skill, section, file, tree) of a SKILL_PATH or SKILL_PATH_IN_TEXT match, or None: its
    `top`, taken against `cwd` when relative, must be the top of the main checkout of `root`
    or of one of its linked worktrees, and the file must exist."""
    top = match.group("top")
    if not os.path.isabs(top):
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            return None
        top = os.path.join(cwd, top)
    top = os.path.normpath(top)
    tree, skill, file = match.group("tree", "skill", "file")
    records = _session_records()
    project = records.main_checkout(root)
    if (project is None or not os.path.lexists(os.path.join(top, ".git"))
            or records.main_checkout(top) != project
            or not os.path.isfile(os.path.join(top, tree, "skills", skill, file))):
        return None
    section = match.group("section")
    return skill, int(section) if section else None, file, tree


def skill_files(payload, root):
    """The skill files the payload's tool call read or named (#1829), each once and in order,
    as (skill, section, file, how, tree): one for a READ_TOOLS call on a skill file ("read"),
    one for a SKILL_TOOLS call that names a skill of the project ("skill", with no tree), and
    at most SECTION_READS_PER_CALL for a SHELL_TOOLS command whose text names such paths
    ("command"). [] for any other call."""
    tool, given = tool_call(payload)
    cwd = payload.get("cwd")
    if tool in SKILL_TOOLS:
        skill = given.get("skill")
        if _safe(skill) and (Path(root) / ".agents" / "skills" / skill / "SKILL.md").is_file():
            return [(skill, None, "SKILL.md", "skill", None)]
        return []
    if tool in READ_TOOLS:
        path = given.get("file_path")
        if not isinstance(path, str) or not path:
            return []
        if not os.path.isabs(path):
            if not isinstance(cwd, str) or not os.path.isabs(cwd):
                return []
            path = os.path.join(cwd, path)
        match = SKILL_PATH.fullmatch(os.path.normpath(path))
        found = _skill_file(match, cwd, root) if match else None
        return [(*found[:3], "read", found[3])] if found else []
    if tool not in SHELL_TOOLS or not isinstance(given.get("command"), str):
        return []
    files = {}
    for match in SKILL_PATH_IN_TEXT.finditer(given["command"][:MAX_COMMAND_CHARS]):
        found = _skill_file(match, cwd, root)
        if found is not None:
            files.setdefault(found[:3], (*found[:3], "command", found[3]))
            if len(files) == SECTION_READS_PER_CALL:
                break
    return list(files.values())


def record_section_reads(payload, root, named):
    """Record each skill file of `skill_files` as a `section_read` (#1829) and return how many
    were written. `named` is the subagent's `identity`; without one the payload's own names
    are kept when safe, and the main session has neither. It never raises: any error writes
    nothing more."""
    try:
        found = skill_files(payload, root)
        if not found:
            return 0
        config = load_config(root)
        records = _session_records()
        if named is not None:
            agent_id, agent_type, runtime = named
        else:
            agent_type, agent_id, runtime = records.payload_identity(payload, "claude")
            agent_type = agent_type if _safe(agent_type) else None
            agent_id = agent_id if agent_type and _safe(agent_id) else None
        session = next((payload[key] for key in SESSION_KEYS if _safe(payload.get(key))), None)
        return sum(1 for skill, section, file, how, tree in found
                   if records.record_section_read(
                       payload.get("cwd") or str(root), config, skill, section, how,
                       file=file, tree=tree, session=session, agent_type=agent_type,
                       agent_id=agent_id, runtime=runtime,
                       project_dir=os.environ.get("CLAUDE_PROJECT_DIR")))
    except Exception:  # noqa: BLE001 - a record never changes the hook's answer
        return 0


def answer(payload, root):
    """The answer for one PostToolUse payload in the project at `root`, or None: the turn
    warning, the ignored-output notice, or both in one context, the warning first; a warning
    is also recorded, and so is each skill file the call read (record_section_reads), for
    the main session too."""
    if not isinstance(payload, dict) or payload.get("hook_event_name") != EVENT:
        return None
    named = identity(payload)
    record_section_reads(payload, root, named)
    if named is None:
        return None
    agent_id, agent_type, runtime = named
    # The notice first: it runs git, and a hook killed there has then claimed no warning.
    notice = output_notice(payload, root, agent_id)
    try:
        warned = turn_warning(payload, root, agent_id, agent_type, runtime)
    except Exception:  # noqa: BLE001 - the notice is claimed already: a warning that raises
        # must not lose it (#1345), so it adds no warning and the notice still goes out.
        warned = None
    lines = [line for line in (warned, notice) if line]
    return context("\n".join(lines)) if lines else None


def turn_warning(payload, root, agent_id, agent_type, runtime="claude"):
    """The turn-budget line due on this call of the subagent, or None; it is also recorded."""
    config = load_config(root)
    wanted = fractions(config)
    if not wanted:
        return None
    budget = max_turns(root, agent_type)
    if budget is None:
        return None
    path = transcript_of(payload, agent_id, runtime)
    text = _read(path) if path is not None else None
    if text is None:
        return None
    tool_use_id = payload.get("tool_use_id")
    turn = current_turn(turns(text), tool_use_id if isinstance(tool_use_id, str) else None)
    if turn is None:
        return None
    due = sorted(t for t in warning_turns(wanted, budget) if t <= turn)
    directory = state_dir(root) if due else None
    if directory is None:
        return None
    try:
        if not claim(directory.absolute(), agent_id, due):
            return None
    except OSError:
        return None
    _session_records().record_turn_warning(
        payload.get("cwd") or str(root), config, agent_type=agent_type, agent_id=agent_id,
        turn=turn, max_turns=budget, runtime=runtime,
        project_dir=os.environ.get("CLAUDE_PROJECT_DIR"))
    return warning_line(turn, budget)


def main():
    try:
        payload = json.loads(sys.stdin.read())
        result = answer(payload, Path(__file__).resolve().parents[2])
        if result is None:
            return 0
        text = json.dumps(result)
    except BaseException:  # noqa: BLE001 - the hook fails open: nothing may block a tool call
        return 0
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except BaseException:  # noqa: BLE001 - a closed pipe must not turn into a hook error
        try:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        except BaseException:  # noqa: BLE001 - no descriptor left: Python skips None at exit
            sys.stdout = None
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
