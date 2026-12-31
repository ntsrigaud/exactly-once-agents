"""Agent session and policy decision records (#584): one JSONL file in the main checkout.

Runtime-neutral. A runtime's policy adapter calls `record_decision` for each deny or ask, and
its subagent hooks call `record_session` when a subagent starts and each time it tries to stop,
and `record_turn_warning` each time the turn-budget hook warns a subagent. The stop hook calls
`record_deny_redo` for each deny-redo finding of a subagent's stop, and `record_stated_form`
for each run in a stated form that check excused. `record_lead_stop`
records a subagent the Lead stopped itself, which no subagent hook sees
(`python3 scripts/agent_records.py --record-stop <agent-id>`).
scripts/agent_records.py summarises the file, so limits and budgets can be set from data.

Every write is best effort: any error is swallowed and the call returns False, so a record
never changes a policy decision and never fails a hook.

The file is RECORDS_FILE in the main checkout, the parent of the git common directory, found
by reading git's files (no subprocess) from the session's project directory when the runtime
names one (Claude Code's CLAUDE_PROJECT_DIR), else from the directory the hook ran in. A record
written from an agent's worktree therefore outlives that worktree, and a session working in
another checkout still records into its own project. The installer's .gitignore block ignores
`.agents/state/`. The environment variable ENV_FILE names another file (the tests use it), and
`"agent_records": false` in .agents/config.json turns recording off.

A write never blocks and never follows a link: the state directories and the file are opened
with O_NOFOLLOW, the file with O_NONBLOCK, and only a regular file with one link is appended
to, with one write of one line (`append_line`, which the verdict record also uses). Git's
small files (`.git`, `commondir`, HEAD) are read the same way. A file of MAX_BYTES or more is
not appended to: move it aside to start a new one.

A record holds only what the hook already saw: the command line and the policy's reason, each
cut to a bounded length with control characters escaped. A secret written on a command line is
recorded as written, as it already is in the session transcript; keep secrets off command lines.

Tokens and turns (#965): a subagent's stop record holds its session's assistant turns and its
input, output, cache-creation and cache-read token sums, read from its transcript at the stop
(`transcript_usage`; the fields are under `session` below), so no OpenTelemetry collector is
needed and a transcript deleted later costs nothing. scripts/agent_records.py sums them per
session, role, ticket and sprint. What is not counted: the main session (the Lead), which
writes no stop record; a transcript over TRANSCRIPT_USAGE_BYTES, or missing or unreadable at
the stop; a runtime whose transcript holds no usage (any but Claude Code); and a session that
ran to its turn cap, where no stop hook fires.

Skill sections read (#1829): the turn-budget hook (.agents/policy/turn_budget.py), which runs
after every tool call of every session, the main session included, calls
`record_section_read` for each skill file a call read: a `SKILL.md` or a
`references/<N>-<slug>.md` under `.agents/skills/` or the `.claude/skills/` mirror, in the
main checkout or an agent's worktree. `.claude/settings.json` needs no change: its PostToolUse
entry has no matcher. scripts/agent_records.py counts the `section_read` records per role and
lists the skill files none names. What a record cannot see: a file read through a pipe or by
a path the command line does not spell (a glob, a variable, `xargs`), a file read by a tool
the hook does not name (a search tool, an MCP tool), the skills a runtime preloads into a
session without a tool call, and a file a failed call named (no PostToolUse fires). A
`command` record says only that a shell command named the path, not that the file was read.

Work branch (#1879): a subagent works on a detached HEAD in a worktree named after its agent,
so its `branch` is null and its worktree names no ticket. Its stop record therefore also holds
work_branch, the ticket, sprint, or changelog branch its checkout worked on (TICKET_BRANCH,
SPRINT_BRANCH, CHANGELOG_BRANCH, without the remote's name), and work_branch_from, what named
it (`work_branch`): "branch" for such a branch checked out; else the two local facts in this
order: "tip" for the one remote-tracking ticket branch whose tip is HEAD, then "checkout" for
the newest `checkout: moving from <a> to <b>` entry of the checkout's own HEAD reflog that
names a remote-tracking ticket, sprint, or changelog branch (`git switch --detach
origin/<branch>` writes one when HEAD leaves a branch or moves; a detached HEAD that does not
move writes none), then "tip" for the one sprint or changelog branch whose tip is HEAD. The
stop hook runs the git commands, each with a timeout and none reaching a remote. What stays
unattributed: the main session, which writes no stop record; a session ended at its turn cap,
where no stop hook fires; a stop with neither fact, a failing git, or a stop blocked before
any git command (both fields null); a record written before #1879 (neither field); and a
`section_read` record of a subagent recorded without an agent id, which joins no session.
The fields are a measurement, never a gate: an agent can write its own reflog.

One JSON object per line; FORMAT is its version. Fields:
  record     "decision", "session", "turn_warning", "lead_stop", "deny_redo",
             "stated_form", or "section_read"
  v, time    FORMAT; UTC time, ISO 8601 to the second
  runtime    the adapter that wrote it ("claude", "antigravity", "cursor", "grok", "neo");
             a role `scripts/agent_launch.py` starts runs Grok Build, even under its
             `--runtime cursor`, so its adapter writes "grok" (#1389); "cursor" comes only
             from the Cursor adapter, which Sprint 79d removes
  agent_type, agent_id   the subagent's role and id; null for the main session. A
             Claude-format hook reads them with `payload_identity`: Claude Code's
             `agent_type` and `agent_id`, or Grok Build's `subagentType` and `subagentId`
             (#1122), which the live capture of 2026-12-14 shows on SubagentStart and
             SubagentStop (tests/fixtures/grok/subagent_payloads.json, #1387; the user
             guide does not name `subagentId`). A Grok subagent whose payload has no
             `subagentId` keeps its role and an unknown (null) agent_id, never the
             `sessionId` (#1221), which names the parent at SubagentStart:
             scripts/agent_records.py counts such records per role and joins none into a
             session. Records written before that hold the `sessionId` there
  branch     the branch checked out where the hook ran (null when detached)
  decision:  action ("deny" or "ask"), reason, command
  session:   event ("start" or "stop"); a stop also has outcome ("stopped", "blocked"),
             blocked_by (any of "integrity", "guard", "ignored-output", "deny-redo",
             "gate"),
             transcript (the subagent's transcript path), worktree (the checkout the
             subagent worked in) and
             head (its HEAD commit, null when unknown): with branch, they tie a branch a fix
             round left to a stopped agent (scripts/agents_clean.py, #747). Every stop
             also has work_branch and work_branch_from ("branch", "tip", "checkout"), both
             null when no work branch is named (Work branch, above; #1879). A stop whose
             transcript names a model also has model (the model of the transcript's last
             assistant turn, the one the session ended on) and models (each model it
             used, in order of first use, at most MODELS_LIMIT): a subagent can run on
             more than one, by a per-call override or a fallback, and the last alone
             would hide a tier that ran only in part. `transcript_models` reads them from
             the last TRANSCRIPT_TAIL_BYTES of the transcript, so a model used only
             before that is not listed. A stop with no model read (a transcript that is
             missing, unreadable, or names none; any runtime but Claude Code; a record
             written before #1173) has neither field. A stop whose transcript names a
             usage also has turns (its assistant messages, each `message.id` once, API
             error rows skipped) and input_tokens, output_tokens,
             cache_creation_input_tokens and cache_read_input_tokens (USAGE_FIELDS: the
             sums of `message.usage` over those messages, each counted once though every
             row of a message repeats it). `transcript_usage` reads the whole transcript
             for them, without blocking, up to TRANSCRIPT_USAGE_BYTES. The sums cover the
             session up to that stop, so a later stop of the same session holds larger
             ones and the last is the session's total. A stop with no usage read (a
             transcript that is missing, unreadable, over the cap, or without usage; any
             runtime but Claude Code; a record written before #965) has none of the five
  turn_warning: turn and max_turns, the subagent's assistant turn when the turn-budget hook
             warned it and its maxTurns (.agents/policy/turn_budget.py, #952)
  deny_redo: route ("file" or "command"), command (the command the policy denied), reason
             (the policy's reason), tool (the tool that redid it), transcript (the
             subagent's transcript path), and redo (the command run, route "command") or
             path (the path written, route "file"); one per finding of the stop hook's
             deny-redo check (.agents/policy/gate_on_stop.py, #1226, #1238)
  stated_form: command (the command the policy denied), reason (its reason, which names a
             stated form), tool (the tool that ran the form), run (the command run in the
             stated form), and transcript; one per deny whose stated-form run the stop
             hook's deny-redo check excused, in place of a deny_redo (#1656)
  section_read: skill (the skill's directory name), section (the number of a
             `references/<N>-<slug>.md`, null for `SKILL.md`), file (the file under the
             skill, `SKILL.md` or `references/<N>-<slug>.md`), how (the way it was read:
             "read" for the file-reading tool, "skill" for the skill-loading tool, "command"
             for a shell command whose text names the path), tree (".agents" or ".claude",
             the mirror; null for a skill load), and session (the runtime's session id, which
             a subagent shares with its parent; null when the payload names none). agent_type
             and agent_id are null for the main session, whose reads are told apart by
             session. One record per file per tool call (#1829)
  lead_stop: reason (text or null); written by the Lead after it stops a subagent, so
             agent_type and agent_id name the stopped subagent and branch is the Lead's
             (#937 item 7). It is a record of its own, not a session stop: the runtime's
             SubagentStop record stays the only final stop scripts/agents_clean.py reads.
             writer names the checkout the command ran in (`writer_of`): "main-checkout",
             "worktree:<path>" for a linked worktree, or "unknown". It is where the record
             came from, not a verified identity: a command line names no session, so a
             subagent's record shows its worktree, and only the policy could refuse it.
"""
import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path

# The strict reader of git's pointer files (#1757): a core that cannot be imported reads no
# `.git` file, so no record is written from a linked worktree rather than one in another place.
try:
    import integrity
except BaseException:  # noqa: BLE001 - records are best effort and never fail a hook
    integrity = None

RECORDS_FILE = Path(".agents") / "state" / "agent_records.jsonl"
ENV_FILE = "AGENT_RECORDS_FILE"
FORMAT = 1
COMMAND_LIMIT = 300
REASON_LIMIT = 300
# Each text of a `section_read` record (#1829): a skill name, a file under it, a session id.
SECTION_TEXT_LIMIT = 100
# Past this size no record is appended; move the file aside to start a new one.
MAX_BYTES = 5 * 1024 * 1024
SMALL_FILE_LIMIT = 4096
# The model read from a subagent's transcript (#1173): only the last TRANSCRIPT_TAIL_BYTES are
# read, so a stop never waits on a transcript of many megabytes. The cost: a model used only
# before that tail is missing from `models`, and a tail that holds no whole row gives no model.
TRANSCRIPT_TAIL_BYTES = 4 * 1024 * 1024
MODEL_LIMIT = 100
MODELS_LIMIT = 8
# The turns and token sums read from a subagent's transcript (#965): a sum needs every message,
# so the whole file is read, and one larger than TRANSCRIPT_USAGE_BYTES is not read at all: its
# stop record then has no sums, never a part of them. The cap is the size past which the
# turn-budget hook stops counting turns too (turn_budget.MAX_TRANSCRIPT_BYTES).
TRANSCRIPT_USAGE_BYTES = 64 * 1024 * 1024
# The token counts of a Claude Code `message.usage` that a stop record sums, under these names.
USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                "cache_read_input_tokens")
# The work branch of a stop (#1879): a ticket, sprint, or changelog branch, the shapes
# scripts/lib/branches.py reads (a lettered sprint `104b` and a split ticket `36.1b` included).
TICKET_BRANCH = re.compile(r"[a-z]+/ticket-\d+[a-z]?\.\d+[a-z]?-[A-Za-z0-9._-]+", re.ASCII)
SPRINT_BRANCH = re.compile(r"feat/sprint-\d+[a-z]?-[A-Za-z0-9._-]+", re.ASCII)
CHANGELOG_BRANCH = re.compile(r"docs/sprint-\d+[a-z]?-changelog", re.ASCII)
# What names it: the branch checked out, a remote-tracking tip at HEAD, or a HEAD reflog entry.
WORK_BRANCH_FROM = ("branch", "tip", "checkout")
# The subject of a HEAD reflog entry `git switch --detach origin/<branch>` writes.
_CHECKOUT_ENTRY = re.compile(r"checkout: moving from \S+ to (\S+)")
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_APPEND = (os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
           | os.O_CLOEXEC)

# C0 and C1 controls, DEL, the Unicode line and paragraph separators, and the bidirectional
# embedding, override, and isolate controls: none may reach a terminal from a record.
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f  ‪-‮⁦-⁩]")


def bounded(text, limit):
    """`text` cut to `limit` characters, then each control character escaped (`\\x1b`)."""
    text = str(text)
    extra = len(text) - limit
    if extra > 0:
        text = text[:limit]
    text = _CONTROL.sub(lambda m: (f"\\x{ord(m.group()):02x}" if ord(m.group()) < 0x100
                                   else f"\\u{ord(m.group()):04x}"), text)
    return f"{text}... [{extra} more]" if extra > 0 else text


def _read_small(path):
    """The text of the regular file at `path`, read without blocking; None for anything else.

    A FIFO or device planted where git keeps a small file would block a plain read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        return os.read(fd, SMALL_FILE_LIMIT).decode("utf-8", errors="replace").strip()
    finally:
        os.close(fd)


def _git_dirs(start):
    """(git dir, common dir) of the checkout holding `start`, or None.

    A `.git` file, and the git directory's `commondir` file when it has one, are read by
    integrity._named, as git reads them or stricter (#1757): exactly `gitdir: ` (for `.git`),
    the path verbatim, then at most one LF or CRLF. Any other form names no directory, never
    the path a looser reader would strip it to."""
    path = Path(start).resolve()
    for directory in (path, *path.parents):
        dot = directory / ".git"
        if dot.is_dir():
            return dot, dot
        if dot.is_file():
            if integrity is None:
                return None
            try:
                git_dir = integrity._named(dot, integrity.GITDIR).resolve()
                commondir = git_dir / "commondir"
                if not os.path.lexists(commondir):
                    return git_dir, git_dir
                return git_dir, integrity._named(commondir).resolve()
            except (integrity.IntegrityError, OSError, RuntimeError, ValueError):
                return None
    return None


def _main_checkout(start):
    """The main checkout of the repository holding `start`, or None."""
    if not start:
        return None
    dirs = _git_dirs(start)
    if dirs is None or dirs[1].name != ".git":
        return None
    return dirs[1].parent


def main_checkout(start):
    """The main checkout of the repository holding `start`, or None (no subprocess)."""
    return _main_checkout(start)


def _target(start, project_dir=None):
    """(directory, its subdirectories, file name) of the records file, or None."""
    if os.environ.get(ENV_FILE):
        path = Path(os.environ[ENV_FILE])
        return path.parent, (), path.name
    root = _main_checkout(project_dir) or _main_checkout(start)
    if root is None:
        return None
    return root, RECORDS_FILE.parent.parts, RECORDS_FILE.name


def records_file(start, project_dir=None):
    """The records file for a hook run in `start`: ENV_FILE, else RECORDS_FILE in the main
    checkout of `project_dir` (the session's project) when it is in a checkout, else of
    `start`; None when neither is in a checkout with a `.git` directory."""
    target = _target(start, project_dir)
    if target is None:
        return None
    base, parts, name = target
    return base.joinpath(*parts, name)


def branch_of(start):
    """The branch checked out in the checkout holding `start`, or None (detached, no checkout)."""
    dirs = _git_dirs(start)
    if dirs is None:
        return None
    head = _read_small(dirs[0] / "HEAD") or ""
    prefix = "ref: refs/heads/"
    return head[len(prefix):] if head.startswith(prefix) else None


def work_branch_shape(name):
    """Whether `name` is a ticket, sprint, or changelog branch name (#1879)."""
    return isinstance(name, str) and any(
        shape.fullmatch(name) for shape in (TICKET_BRANCH, SPRINT_BRANCH, CHANGELOG_BRANCH))


def _checkout_branch(subjects, remotes):
    """The newest target of a `checkout: moving from <a> to <b>` entry among the HEAD reflog
    `subjects` (newest first) that names a remote-tracking work branch, `<remote>/<name>` or
    `refs/remotes/<remote>/<name>` with `<remote>` one of `remotes`: `<name>`, else None."""
    for subject in subjects:
        match = _CHECKOUT_ENTRY.fullmatch(subject)
        if not match:
            continue
        remote, _, name = match.group(1).removeprefix("refs/remotes/").partition("/")
        if remote in remotes and work_branch_shape(name):
            return name
    return None


def work_branch(start, head, remote_refs, reflog):
    """(work_branch, work_branch_from) of a stop in the checkout holding `start` (#1879), whose
    HEAD commit is `head`; `remote_refs` lists (object, ref name) for each ref under
    `refs/remotes`, None when git could not list them, and `reflog()` gives the subjects of
    the checkout's HEAD reflog, newest first, or None when git could not read them; it is
    called only when the tip leaves the ticket open. In order: a ticket, sprint, or changelog
    branch checked out ("branch"); the one remote-tracking ticket branch whose tip is `head`
    ("tip"); the newest HEAD reflog checkout of a remote-tracking work branch
    (`_checkout_branch`, "checkout"); the one remote-tracking sprint or changelog branch whose
    tip is `head` ("tip"); else (None, None), as without a head, the listing, or a readable
    reflog when it is needed: a fact git could not give is never guessed. A name is given
    without its remote's. Starts no process itself: the caller's `reflog` runs git."""
    if not head or remote_refs is None:
        return None, None
    branch = branch_of(start)
    if work_branch_shape(branch):
        return branch, "branch"
    remotes, tips = set(), set()
    for obj, ref in remote_refs:
        parts = ref.split("/", 3)
        if len(parts) != 4 or parts[:2] != ["refs", "remotes"]:
            continue
        remotes.add(parts[2])
        if obj == head and work_branch_shape(parts[3]):
            tips.add(parts[3])
    tickets = {name for name in tips if TICKET_BRANCH.fullmatch(name)}
    if len(tickets) == 1:
        return tickets.pop(), "tip"
    subjects = reflog()
    if subjects is None:
        return None, None
    named = _checkout_branch(subjects, remotes)
    if named:
        return named, "checkout"
    others = tips - tickets
    if len(others) == 1:
        return others.pop(), "tip"
    return None, None


def writer_of(start):
    """The checkout a command ran in, for a record a command line writes: "main-checkout"
    for the main checkout, "worktree:<path>" for a linked worktree, else "unknown"."""
    try:
        path = Path(start).resolve()
        for directory in (path, *path.parents):
            dot = directory / ".git"
            if dot.is_dir():
                return "main-checkout"
            if dot.is_file():
                return f"worktree:{bounded(directory, REASON_LIMIT)}"
    except (OSError, ValueError):
        return "unknown"
    return "unknown"


def enabled(config):
    return config.get("agent_records", True) is not False


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def append_line(base, parts, name, data, max_bytes=None):
    """Append `data` (bytes) to `name` in `base`/`parts` with one write; False when skipped.

    The shared safe write of every record a policy hook keeps, these records and the verdict
    record of the Claude Code adapter (#605). Each directory under `base` is created when
    missing (0755) and opened with O_NOFOLLOW; the file is created 0600 and opened with
    O_NOFOLLOW and O_NONBLOCK, so a symbolic link raises and a FIFO without a reader raises at
    once instead of waiting. Only a regular file with one link (a hard link elsewhere is
    skipped) and, with `max_bytes`, under that size is written. An OSError propagates."""
    directory = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in parts:
            try:
                os.mkdir(part, 0o755, dir_fd=directory)
            except FileExistsError:
                pass
            child = os.open(part, _DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(name, _APPEND, 0o600, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink > 1
                or (max_bytes is not None and info.st_size >= max_bytes)):
            return False
        return os.write(fd, data) == len(data)
    finally:
        os.close(fd)


def _append(start, record, project_dir=None):
    """Append `record` as one line through `append_line`, under MAX_BYTES; False when skipped."""
    target = _target(start, project_dir)
    if target is None:
        return False
    base, parts, name = target
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    return append_line(base, parts, name, line, MAX_BYTES)


def _text(value):
    """`value` when it is a non-empty string, else None."""
    return value if isinstance(value, str) and value else None


def payload_identity(payload, runtime):
    """(agent_type, agent_id, runtime) a Claude-format hook payload names (#1122).

    Claude Code names a subagent in `agent_type` and `agent_id`, and the main session in
    neither. Grok Build, which also runs these hooks, marks its payload with `hookEventName`,
    names a subagent in `subagentType`, and names it by `subagentId`; Claude's fields still
    win when both are present. The user guide does not name `subagentId`: the live capture
    of 2026-12-14 (tests/fixtures/grok/subagent_payloads.json, #1387) shows it, the same id,
    on the SubagentStart and the SubagentStop of one subagent. Without a `subagentId` the id
    is unknown (None), never the `sessionId` (#1221): the capture shows a SubagentStart's
    `sessionId` naming the parent, which its subagents share, so the records would join them
    into one session, and only the SubagentStop's `sessionId` naming the subagent. A Grok
    payload without `subagentType` is the main session, whose `sessionId` is not recorded.
    `runtime` is the caller's runtime, replaced by "grok" for a Grok payload."""
    if "hookEventName" not in payload:  # Claude Code's payload, recorded as it always was
        return payload.get("agent_type"), payload.get("agent_id"), runtime
    agent_type, agent_id = _text(payload.get("agent_type")), _text(payload.get("agent_id"))
    subagent = _text(payload.get("subagentType"))
    if subagent and not agent_type:
        agent_type = subagent
        agent_id = agent_id or _text(payload.get("subagentId"))
    return agent_type, agent_id, "grok"


def _read_tail(path, limit):
    """The text of the last `limit` bytes of the regular file at `path`, read without
    blocking, from the first whole row on; None for anything but a regular file."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        offset = max(0, info.st_size - limit)
        os.lseek(fd, offset, os.SEEK_SET)
        chunks, left = [], limit
        while left > 0:
            chunk = os.read(fd, min(left, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if offset:  # the window starts inside a row: drop what is left of it
        cut = data.find(b"\n")
        data = data[cut + 1:] if cut != -1 else b""
    return data.decode("utf-8", errors="replace")


def transcript_models(path):
    """(model, models) a Claude Code subagent transcript names (#1173): the model of its last
    assistant turn, and each model it used in order of first use (at most MODELS_LIMIT).

    A transcript is JSON lines; an assistant row holds the model that wrote it in
    `message.model`. The runtime's own rows (an API error, `isApiErrorMessage`, or a model in
    angle brackets such as `<synthetic>`) name no model that ran and are skipped. Only the
    last TRANSCRIPT_TAIL_BYTES are read. Each name is cut to MODEL_LIMIT characters with its
    control characters escaped. Never raises and never blocks: a path that is no text, a
    missing or unreadable file, a FIFO or directory, a row that is not JSON, and any other
    error give (None, [])."""
    try:
        if not isinstance(path, str) or not path:
            return None, []
        text = _read_tail(path, TRANSCRIPT_TAIL_BYTES)
        last, models = None, []
        for line in (text or "").splitlines():
            if '"model"' not in line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (not isinstance(row, dict) or row.get("type") != "assistant"
                    or row.get("isApiErrorMessage")):
                continue
            message = row.get("message")
            model = _text(message.get("model")) if isinstance(message, dict) else None
            if not model or model.startswith("<"):
                continue
            last = bounded(model, MODEL_LIMIT)
            if last not in models and len(models) < MODELS_LIMIT:
                models.append(last)
        return last, models
    except Exception:  # noqa: BLE001 - the model is best effort, like the record it is for
        return None, []


def _count(value):
    """Whether `value` is a count: an integer that is no bool and not negative."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def transcript_usage(path):
    """{"turns": n, <each of USAGE_FIELDS>: sum} of a Claude Code subagent transcript (#965),
    or None when it holds nothing to record.

    A transcript is JSON lines, and Claude Code writes one row per content block: each row of
    one assistant message repeats that message's `message.id` and its `message.usage`. A
    turn is therefore one `message.id` (else the row's `requestId`; a row with neither is a
    turn of its own), as the turn-budget hook counts it, and a message's usage is counted
    once: the last one its rows name, since a row written while the message streams holds
    counts that are not final. API error rows (`isApiErrorMessage`) are skipped. A count that
    is no non-negative integer adds nothing.

    The whole file is read, without blocking, when it is a regular file of at most
    TRANSCRIPT_USAGE_BYTES; a larger one, or one that grows past the cap while it is read,
    gives None. So does a transcript no message of which names a usage count: another
    runtime's (a Grok Build row has a `role` and no `type`, and no usage). Never raises: a
    path that is no text, a missing or unreadable file, a FIFO or directory, a row that is
    not JSON, and any other error give None, or skip the row."""
    try:
        if not isinstance(path, str) or not path:
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > TRANSCRIPT_USAGE_BYTES:
                return None
            handle = os.fdopen(os.dup(fd), "rb")
        finally:
            os.close(fd)
        messages, read, found = {}, 0, False
        with handle:
            for line in handle:
                read += len(line)
                if read > TRANSCRIPT_USAGE_BYTES:
                    return None
                if b'"assistant"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if (not isinstance(row, dict) or row.get("type") != "assistant"
                        or row.get("isApiErrorMessage")):
                    continue
                message = row.get("message")
                if not isinstance(message, dict):
                    continue
                key = _text(message.get("id")) or _text(row.get("requestId")) or object()
                used = message.get("usage")
                counts = ({name: used[name] for name in USAGE_FIELDS if _count(used.get(name))}
                          if isinstance(used, dict) else {})
                found = found or bool(counts)
                if counts or key not in messages:
                    messages[key] = counts
        if not found:
            return None
        totals = {"turns": len(messages)}
        for name in USAGE_FIELDS:
            totals[name] = sum(counts.get(name, 0) for counts in messages.values())
        return totals
    except Exception:  # noqa: BLE001 - the sums are best effort, like the record they are for
        return None


def _usage_fields(usage):
    """The stop-record fields of `usage` (`transcript_usage`): its turns and each of
    USAGE_FIELDS when all five are counts, else {} so a record never holds a part of them."""
    if not isinstance(usage, dict):
        return {}
    names = ("turns", *USAGE_FIELDS)
    if not all(_count(usage.get(name)) for name in names):
        return {}
    return {name: usage[name] for name in names}


def _base(kind, start, runtime, agent_type, agent_id):
    return {"record": kind, "v": FORMAT, "time": _now(), "runtime": runtime,
            "agent_type": agent_type, "agent_id": agent_id, "branch": branch_of(start)}


def record_decision(start, config, action, reason, command, *, agent_type=None, agent_id=None,
                    runtime=None, project_dir=None):
    """Append a deny or ask decision. `project_dir` is the session's project directory when
    the runtime names one. Returns True when written; never raises."""
    try:
        if not enabled(config):
            return False
        record = _base("decision", start, runtime, agent_type, agent_id)
        record.update(action=action, reason=bounded(reason or "", REASON_LIMIT),
                      command=bounded(command, COMMAND_LIMIT))
        return _append(start, record, project_dir)
    except Exception:  # noqa: BLE001 - recording is best effort by contract
        return False


def record_session(start, config, event, *, agent_type=None, agent_id=None, outcome=None,
                   blocked_by=(), transcript=None, worktree=None, head=None, runtime=None,
                   project_dir=None, model=None, models=(), usage=None, work_branch=None,
                   work_branch_from=None):
    """Append a subagent's start or stop, as `record_decision` does. A stop given a `model`
    (`transcript_models`) records it with `models`; without one it has neither field, as
    before #1173. A stop given a `usage` (`transcript_usage`) records its `turns` and each
    of USAGE_FIELDS; without one, or with one that is not five counts, it has none of them,
    as before #965. A stop always has `work_branch` and `work_branch_from` (#1879): the
    given branch (`work_branch`), bounded, when it has a work branch's shape and its source
    is one of WORK_BRANCH_FROM, else both null. Returns True when written; never raises."""
    try:
        if not enabled(config):
            return False
        record = _base("session", start, runtime, agent_type, agent_id)
        record["event"] = event
        if event == "stop":
            named = work_branch_shape(work_branch) and work_branch_from in WORK_BRANCH_FROM
            record.update(outcome=outcome, blocked_by=list(blocked_by), transcript=transcript,
                          worktree=worktree, head=head,
                          work_branch=bounded(work_branch, REASON_LIMIT) if named else None,
                          work_branch_from=work_branch_from if named else None)
            if model:
                record.update(model=model, models=list(models) or [model])
            record.update(_usage_fields(usage))
        return _append(start, record, project_dir)
    except Exception:  # noqa: BLE001 - recording is best effort by contract
        return False


def record_lead_stop(start, config, agent_id, *, agent_type=None, reason=None, runtime=None,
                     project_dir=None):
    """Append the Lead's stop of the subagent `agent_id` (#937 item 7), as `record_decision`
    does; `start` is the Lead's checkout, whose branch ties the session to the sprint. Returns
    True when written, False for an empty `agent_id`; never raises. The record names its
    `writer` (`writer_of(start)`)."""
    try:
        if not enabled(config) or not agent_id:
            return False
        record = _base("lead_stop", start, runtime, agent_type, str(agent_id))
        record["reason"] = bounded(reason, REASON_LIMIT) if reason else None
        record["writer"] = writer_of(start)
        return _append(start, record, project_dir)
    except Exception:  # noqa: BLE001 - recording is best effort by contract
        return False


def record_deny_redo(start, config, route, command, reason, tool, *, redo=None, path=None,
                     transcript=None, agent_type=None, agent_id=None, runtime=None,
                     project_dir=None):
    """Append a deny-redo finding of the stop hook (#1226, #1238), as `record_decision` does:
    the denied `command`, the policy's `reason`, the `tool` that redid it, and the
    subagent's `transcript`; route "command" names the command run as `redo`, any other
    route the written `path`. Returns True when written; never raises."""
    try:
        if not enabled(config):
            return False
        record = _base("deny_redo", start, runtime, agent_type, agent_id)
        record.update(route=route, command=bounded(command or "", COMMAND_LIMIT),
                      reason=bounded(reason or "", REASON_LIMIT), tool=tool,
                      transcript=transcript)
        if route == "command":
            record["redo"] = bounded(redo or "", COMMAND_LIMIT)
        else:
            record["path"] = bounded(path or "", COMMAND_LIMIT)
        return _append(start, record, project_dir)
    except Exception:  # noqa: BLE001 - recording is best effort by contract
        return False


def record_stated_form(start, config, command, reason, tool, *, run=None, transcript=None,
                       agent_type=None, agent_id=None, runtime=None, project_dir=None):
    """Append the one run a stated-form deny allows (#1229, #1656), as `record_decision`
    does: the denied `command`, the policy's `reason`, the `tool` that ran it, the command
    `run` in the stated form, and the subagent's `transcript`. The stop hook writes it in
    place of a `deny_redo`, so the records tell the permitted run from a re-run. Returns True
    when written; never raises."""
    try:
        if not enabled(config):
            return False
        record = _base("stated_form", start, runtime, agent_type, agent_id)
        record.update(command=bounded(command or "", COMMAND_LIMIT),
                      reason=bounded(reason or "", REASON_LIMIT), tool=tool,
                      run=bounded(run or "", COMMAND_LIMIT), transcript=transcript)
        return _append(start, record, project_dir)
    except Exception:  # noqa: BLE001 - recording is best effort by contract
        return False


def record_section_read(start, config, skill, section, how, *, file=None, tree=None,
                        session=None, agent_type=None, agent_id=None, runtime=None,
                        project_dir=None):
    """Append a `section_read` record (#1829), as `record_decision` does: the session read
    `file` of the skill `skill`, section `section` (a count; anything else, as for
    `SKILL.md`, is recorded as null), in the way `how` names, from the tree `tree`, in the
    runtime session `session`. Each text is cut to SECTION_TEXT_LIMIT. Returns True when
    written, False without a skill name; never raises."""
    try:
        if not enabled(config) or not _text(skill):
            return False

        def short(value):
            return bounded(value, SECTION_TEXT_LIMIT) if _text(value) else None

        record = _base("section_read", start, runtime, agent_type, agent_id)
        record.update(skill=short(skill), section=section if _count(section) else None,
                      file=short(file), how=short(how), tree=short(tree),
                      session=short(session))
        return _append(start, record, project_dir)
    except Exception:  # noqa: BLE001 - recording is best effort by contract
        return False


def record_turn_warning(start, config, *, agent_type=None, agent_id=None, turn=None,
                        max_turns=None, runtime=None, project_dir=None):
    """Append a turn-budget warning a subagent was given at `turn` of `max_turns` (#952), as
    `record_decision` does. Returns True when written; never raises."""
    try:
        if not enabled(config):
            return False
        record = _base("turn_warning", start, runtime, agent_type, agent_id)
        record.update(turn=turn, max_turns=max_turns)
        return _append(start, record, project_dir)
    except Exception:  # noqa: BLE001 - recording is best effort by contract
        return False
