#!/usr/bin/env python3
"""Claude Code Stop and SubagentStop hook: evidence over confidence.

When the working tree has uncommitted changes, run lint_command then test_command from
.agents/config.json. A failure exits 2, which keeps Claude working with the failure output
as feedback. Contract: https://code.claude.com/docs/en/hooks

The tree checked is the one Claude worked in: the git toplevel of the hook's `cwd`. In a
worktree, `CLAUDE_PROJECT_DIR` still names the main checkout, so it is only the fallback.

Skipped when: config "stop_gate" is false, the tree is clean, a command is empty or still a
{{PLACEHOLDER}}, or Claude is already continuing because of a Stop hook (stop_hook_active),
which bounds the loop to one forced retry per stop.

On SubagentStop in a linked worktree it is also the Claude Code adapter of the process guard
(session_guard.py, template ADR 0040): while a process whose working directory is inside that
worktree still runs, the stop is blocked once with their command lines. Skipped without /proc.

On SubagentStop in a linked worktree it also blocks the stop once while the worktree holds a
gitignored file under docs/tasks/, docs/research/, or docs/drafts/ that the main checkout lacks
or holds with other content, and names them (#581): the runtime removes a worktree without
tracked changes, and its ignored files with it. Like the process guard, this check protects
work rather than gating it, so it runs whatever "stop_gate" says. The stop comes after the
agent's hand-back, so the PostToolUse hook (turn_budget.py) names the same files, read by the
same function (unsaved_output), after the tool call that left them (#1251).

It also writes the agent records (session_records.py, #584): on SubagentStart it only appends
the subagent's start and exits 0; on SubagentStop it appends each stop with its outcome
("stopped", or "blocked" by the guard or the gate), the subagent's transcript path, and the
worktree it worked in with its HEAD commit (#747), so scripts/agents_clean.py can tie a branch
a fix round left to a stopped agent. The hook only reads git: it never removes a worktree,
unlocks one, or deletes a branch. The main session's Stop is not recorded. A record that
cannot be written is ignored. Grok Build also runs this
hook (#1122): its payload names the subagent in `subagentType` and `subagentId`, which the
record reads (session_records.payload_identity), with the runtime "grok".

Grok Build's payloads are read by the fields its live capture of 2026-12-14 shows
(tests/fixtures/grok/subagent_payloads.json, #1387), not by Claude Code's. Its main session
sends a Stop at each turn's end (`reason: "end_turn"`) and another at session end (`shutdown`
or `channel_closed`), which Grok gives at most 1.5 s and whose answer it ignores: a Grok Stop
whose `reason` is not `end_turn` exits 0 at once and starts no check (grok_session_end). Its
SubagentStop fires in the subagent's own session and names the subagent's own transcript in
`transcriptPath` (alias `transcript_path`); no Grok payload carries `agent_transcript_path`, so
the records and the deny-redo check read the transcript from there (subagent_transcript).

On SubagentStop it also enforces the deny-redo check (#1226; the rule: agent-delivery Section 2,
A deny stops the unit). It reads the subagent's transcript (subagent_transcript) and blocks
the stop once when a file-tool write (Edit, Write, MultiEdit, NotebookEdit) names a path that a
shell command the command policy denied had named: as given, relative to the checkout, or
absolute. The message names the denied command, its reason, and the written path, and each such
write is appended to the agent records as a `deny_redo` record. Like the process guard, it
enforces a rule rather than gating code, so it runs whatever "stop_gate" says; like every check
here, it is skipped under stop_hook_active, so the block happens once. A transcript it cannot
read counts as no match. The main session's Stop is never checked. The same check
(transcript_redos) also runs when a Reviewer posts its verdict: the verdict recorder records
a verdict from a session with a finding as void (verdict_recorder.py, #1638).
One exception (#1229): a deny whose reason ends with the policy's stated-form note
(policy.STATED_FORM_NOTE) lets the agent run the command once in that form. When the next
shell command that runs the same gh command (its words before the first option, past gh's
repository option and a `bash -c` wrapper, such as `gh pr edit 1228`) ran, neither denied nor
refused before it ran by the user, a permission rule, or another hook, that deny
counts for no write, before or after the run. The exception holds once per transcript: only
when that deny is the transcript's only deny, so a deny of the retry, a second marked deny, or
any other deny before or after it keeps every deny counting, as every unmarked deny does. A
denied command whose gh command cannot be read that way is never excused.
A marked reason whose stated form is the file tools (policy.FILE_TOOLS_FORM, the unread
write of a python heredoc, #1321) needs no run: the file-tool writes are the form, so that
deny, when it is the transcript's only deny, counts for no write. A second deny of the
heredoc, or any other deny, keeps every write to a path it named counting.
The check has a second route, the command route (#1235): a shell command that ran after a
deny, with the denied command's program, subcommand, and target, re-runs it reworded, and
blocks the stop once the same way, naming both commands, with a `deny_redo` record of route
"command" (the file route's records say route "file"). It reads commands with the policy's own
split (command_parts) and matches gh and git commands only: the same group and subcommand for
gh (for gh api, the same HTTP method, api_method, so a read never re-runs a denied write), the
same subcommand for git, and a target in common, the same PR or issue number, the same
path in any form, or the same ref pushed, fetched, or pulled from any checkout (word_targets,
ref_targets), read from positional words and a body file only. A deny the stated-form
exception excuses counts for no command either, and a command the policy cannot split is no
match.

On the main session's Stop in a main checkout (its `.git` is a directory) it also blocks the
stop once when that checkout is on a detached HEAD or on a sprint ticket branch while a local
`feat/sprint-*` branch exists (#1136, #1125), and names the `git -C <checkout> switch <sprint>`
that puts it back: the next dispatch starts from the sprint branch. It runs whatever
"stop_gate" says, and like every check here it is skipped under stop_hook_active. It applies
only where a Lead delegates tickets (#1269): config "delivery_mode" is `delegated` or
`prototype`. In `supervised` mode, the default (the key absent, another value, or no config),
the maintainer works on ticket branches in the main checkout and the stop is not blocked; a
config that cannot be parsed leaves the whole gate unenforced, as before.

On a Claude Code SubagentStop it also runs the integrity check of template ADR 0070, decision 3
(#1719), with the core's interface (integrity.py, #1717). Checks (a) and (b), the shared git
directory's hooks and config, run before the hook's first git command, from the payload's cwd;
a finding blocks the stop at once, no git command runs, and the stop is recorded without git.
Then (c), the main checkout's protected files against E (`git ls-remote` of its sprint branch,
10 s), and (d), the role starts since the sprint's start (sprint_start: the first line of the
sprint branch's reflog), run when `delivery_mode` is `delegated` or `prototype` and the main
checkout has a sprint branch checked out; detached or on a ticket branch, the stop blocks
naming the `git -C <main> switch <sprint-branch>` that puts it back; elsewhere they are skipped
with one `Integrity note:` line. The mode is read from E's `.agents/config.json`, so E is
fetched for the sprint branch checked out, or the one to switch back to, before the mode
decides; the main checkout's copy is read only when E is unknown, and the note names which.
After the lint and test gates, which ran the subagent's code, all of them run again, and a
finding only they show is marked "(after the gates)". Offline (ls-remote failed or timed out,
integrity.RemoteUnavailable), (c) is reported as not run and blocks nothing; a remote that
answers without the sprint branch is a finding. The findings block the stop once, first in
the message, recorded as blocked by "integrity"; under stop_hook_active nothing runs. The check
is detection: the stop block fails open, and Claude Code sends no SubagentStop for a subagent
capped by maxTurns or stopped by the Lead (docs/enforcement-live-checks.md, Q7), so it never
runs for those two.
"""
import filecmp
import json
import os
import re
import shlex
import stat
import string
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session_guard  # noqa: E402

try:  # The records are best effort: a missing or broken module must not fail the hook.
    import session_records  # noqa: E402
except Exception:  # noqa: BLE001
    session_records = None

try:  # The command route reads commands with the policy's split; without it, no match.
    import policy  # noqa: E402
except Exception:  # noqa: BLE001
    policy = None

try:  # The drift report reads the delegating modes there; without it, no drift (#1269).
    import preflight  # noqa: E402
except Exception:  # noqa: BLE001
    preflight = None

try:  # The integrity core (template ADR 0070, #1717); without it, the stop says so.
    import integrity  # noqa: E402
except Exception:  # noqa: BLE001
    integrity = None

GATED_COMMANDS = ("lint_command", "test_command")
OUTPUT_TAIL_LINES = 40
# Where agents write task state, research, and drafts: gitignored, so lost with a worktree.
OUTPUT_DIRS = ("docs/tasks/", "docs/research/", "docs/drafts/")
# Grok Build's Stop (`hookEventName`, with the older value too) and the `reason` of the Stop
# that ends a turn; the session-end Stop has another (#1387; the Grok user guide, Hooks).
GROK_STOP_EVENTS = ("stop", "Stop")
GROK_TURN_END = "end_turn"
# The deny-redo check (#1226). A PreToolUse deny reaches the transcript as an error tool_result:
# Claude Code's "PreToolUse:<tool> hook error: [<hook command>]: " prefix, then the adapter's
# stderr, `f"Blocked by repository policy: {decision.reason}"` (adapter_claude.py main()).
HOOK_ERROR = "PreToolUse:"
DENY_MARK = "Blocked by repository policy: "
# The adapter's stderr when it fails closed, which denies the call too (adapter_claude.py main()).
HOOK_FAILURE = "Policy hook error (failing closed): "
# Claude Code's error text for a shell command that ran and exited non-zero.
EXIT_ERROR = "Exit code "
# policy.STATED_FORM_NOTE, which ends a deny reason that names a stated form (#1229); a test
# compares the two, so the file route still works when the policy cannot be imported.
STATED_FORM_NOTE = ("Stated form: run the command once in the form this message names; a "
                    "second deny stops the unit (agent-delivery Section 2).")
# policy.FILE_TOOLS_FORM, the words of a marked reason whose stated form is the file tools,
# not a command to run again (#1321); a test compares the two.
FILE_TOOLS_FORM = "make every file change with the Edit and Write tools"
# How the policy's unread python write reason ends: the form is matched there, as the policy
# writes it, not anywhere in a reason, since another reason may quote the command's words
# (#1345); a test compares it with the policy's reason.
FILE_TOOLS_ENDING = (f"The form to use instead: {FILE_TOOLS_FORM}, and run a script only to "
                     "read files and run tests, never to write a file (template ADR 0063, "
                     f"template ADR 0068). {STATED_FORM_NOTE}")
SHELL_TOOLS = ("Bash",)
# The words command_key reads past to find the gh command a stated form names (#1229): gh's
# repository option before its group, a shell wrapper's script, and the shell's operators.
GH_REPO_OPTIONS = ("-R", "--repo")
SHELL_WRAPPERS = ("bash", "sh")
SHELL_OPERATORS = frozenset("();<>|&")
FILE_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path",
              "NotebookEdit": "notebook_path"}
# Characters that continue a path: a match next to one is part of a longer name.
PATH_CHARS = frozenset(string.ascii_letters + string.digits + "_-./")
# The command route (#1235): a PR or issue number, bare or `#`-led, or as a URL or API path
# names it; the git subcommands whose first positional word is a remote, not a ref; the refs
# that name no branch of their own.
NUMBER = re.compile(r"#?(\d+)\Z")
NUMBERED_PATH = re.compile(r"(?:\A|/)(?:pull|pulls|issues)/(\d+)(?:[/#?]|\Z)")
REMOTE_SUBCOMMANDS = ("push", "fetch", "pull")
SYMBOLIC_REFS = ("HEAD", "@")
HEADS = "refs/heads/"
# The gh api options that send a request body, which makes gh's default method POST.
API_FIELD_OPTIONS = frozenset({"--field", "--raw-field", "--input"})
# The only options whose value names a target: the file a gh command reads its body from
# (`-F` is a request field to gh api, whose file is `--input`).
GH_FILE_OPTIONS = frozenset({"--body-file", "-F"})
API_FILE_OPTIONS = frozenset({"--input"})


def is_grok(payload):
    """Whether Grok Build sent the payload: its camelCase `hookEventName` key (#1122)."""
    return "hookEventName" in payload


def grok_session_end(payload):
    """Whether the payload is a Grok Build Stop other than a turn's end (#1387): its `reason`
    is not GROK_TURN_END. The capture shows `reason` on each Stop (`end_turn`, then the
    session-end `shutdown`); a Stop without one is not taken for a turn's end either."""
    stop = (payload.get("hook_event_name") == "Stop"
            or payload.get("hookEventName") in GROK_STOP_EVENTS)
    return is_grok(payload) and stop and payload.get("reason") != GROK_TURN_END


def subagent_transcript(payload):
    """The transcript a subagent's stop names, or None: Claude Code's `agent_transcript_path`,
    or for Grok Build `transcriptPath`, else its alias `transcript_path` (#1387). The Grok
    capture shows both naming the subagent's own transcript at its SubagentStop and never an
    `agent_transcript_path`, which is therefore not read from a Grok payload; Claude Code's
    `transcript_path` names the parent's transcript and is never read."""
    keys = ("transcriptPath", "transcript_path") if is_grok(payload) else (
        "agent_transcript_path",)
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def run_gate(payload, root, config, redos=None):
    """Return (exit_code, message). `redos` are the deny-redo findings when the caller already
    has them (main records them), else they are read here."""
    if payload.get("stop_hook_active"):
        return 0, ""
    left = lingering(payload, root)
    kept = ignored_output_safely(payload, root)
    redo = redo_message(deny_redos(payload, root) if redos is None else redos)
    code, message = gates(root, config)
    drift = branch_drift(payload, root, config)
    report = "\n\n".join(filter(None, (left, kept, redo, message, drift)))
    return (2 if left or kept or redo or code or drift else 0), report


# The sprint and sprint ticket branch names of scripts/lib/branches.py (SPRINT_BRANCH and
# TICKET_BRANCH; a test compares them).
SPRINT_BRANCH = re.compile(r"^feat/sprint-\d+[a-z]?-")
TICKET_BRANCH = re.compile(r"^[a-z]+/ticket-\d+[a-z]?\.\d+[a-z]?-")
SPRINT_NUMBER = re.compile(r"^feat/sprint-(\d+)([a-z]?)-")
TICKET_SPRINT = re.compile(r"^[a-z]+/ticket-(\d+[a-z]?)\.")


def branch_drift(payload, root, config):
    """The drift message of the main session's stop in a main checkout off its sprint branch,
    or "" (#1136, #1125): the checkout's `.git` is a directory, its HEAD is detached or a sprint
    ticket branch, and a local sprint branch exists. Like the process guard it protects the
    next dispatch rather than gating code, so it runs whatever "stop_gate" says; a git error
    counts as no drift. It applies only where a Lead delegates tickets (#1269): `config` sets
    "delivery_mode" to one of preflight.DELIVERY_MODES. Every other config is `supervised`,
    the default, where the maintainer works on ticket branches in the main checkout."""
    if preflight is None or config.get("delivery_mode") not in preflight.DELIVERY_MODES:
        return ""
    if payload.get("hook_event_name") != "Stop" or not (Path(root) / ".git").is_dir():
        return ""
    try:
        branch = git_output(root, "branch", "--show-current").strip()
        if branch and not TICKET_BRANCH.match(branch):
            return ""
        target = sprint_target(root, branch)
        head = git_output(root, "rev-parse", "--short=12", "HEAD").strip()
    except (OSError, subprocess.CalledProcessError):
        return ""
    if target is None:
        return ""
    state = f"on the ticket branch {branch}" if branch else f"detached at {head}"
    return (f"Branch drift: the main checkout {root} is {state}, not on the sprint branch "
            f"{target}, which the next dispatch starts from. Switch it back with "
            f"`git -C {root} switch {target}`, then sync it with `python3 scripts/sprint_sync.py "
            f"--issue <sprint issue>` (agent-delivery Section 7, #1136).")


def sprint_target(root, branch):
    """The local sprint branch the checkout `root` belongs on, or None when it has none: for a
    sprint ticket branch `branch`, its own sprint's, else the highest-numbered. A git error
    propagates."""
    sprints = [name for name in git_output(root, "for-each-ref", "--format=%(refname:short)",
                                           "refs/heads").split()
               if SPRINT_BRANCH.match(name)]
    if not sprints:
        return None
    ticket = TICKET_SPRINT.match(branch)
    own = [name for name in sprints
           if ticket and name.startswith(f"feat/sprint-{ticket.group(1)}-")]
    return max(own or sprints, key=lambda name: (int(SPRINT_NUMBER.match(name).group(1)),
                                                 SPRINT_NUMBER.match(name).group(2)))


def deny_redos(payload, root, forms=None):
    """The deny-redo findings of a subagent's stop (#1226): one dict per file-tool write that
    names a path a policy-denied shell command named, with route "file", the command, the
    policy's reason, the tool, and the path as written, then one per shell command that ran
    after a deny and re-runs it (reruns, #1235), with route "command", the denied command, its
    reason, the tool, and the command run as `redo`. Empty for any other stop. The
    transcript's only deny, when its reason names a stated form, counts for no write once
    the next shell command that runs the same gh command (command_key) ran without a deny
    (#1229), and, once that run ran, for no later command when the denied line is one gh
    command (#1229), or, on a compound line, for no command but that run and each other part
    of the line run once alone in its exact words (stated_parts, #1656); when its stated form
    is the file tools (the reason ends with FILE_TOOLS_ENDING, #1321, #1345), for no write and
    no command at once. A deny
    of any tool, a policy hook that failed closed, and a deny the check cannot classify all
    count. A `forms` list gets the excused stated-form runs (transcript_redos)."""
    transcript = subagent_transcript(payload)
    if (payload.get("hook_event_name") != "SubagentStop"
            or not isinstance(transcript, str) or not transcript):
        return []
    return transcript_redos(transcript, root, forms)


def transcript_redos(transcript, root, forms=None, then=None):
    """The deny-redo findings of the transcript at the path `transcript`, read as deny_redos
    describes; `root` is the checkout its paths are judged from. The stop reads a subagent's
    transcript here, and so does the verdict recorder when a Reviewer posts its verdict
    (verdict_recorder.redo_void, #1638), so both judge a re-run the same way. A transcript
    it cannot read counts as no match. A `forms` list gets one dict per excused run in a
    stated form, with the denied command, its reason, the tool, and the command `run`
    (#1656), which the stop records as `stated_form`. `then`, a shell command about to run
    (the verdict post the recorder judges, which the transcript does not hold yet, #1793),
    is read as the transcript's last run."""
    denies, writes, runs, others = [], [], [], 0
    pending = [("run", (then,))] if isinstance(then, str) and then else []
    try:
        for kind, item in [*transcript_events(transcript), *pending]:
            if kind == "write":  # a write counts only after a deny, in transcript order
                writes.append((item, list(denies)))
                continue
            command = item[0]
            key = command_key(command)
            excused = set()  # the denies whose rule allows this run (#1229, #1656)
            for deny in denies:  # the one run a stated form allows (#1229)
                if deny["try"] == "open" and key == deny["key"]:
                    deny["try"] = "followed" if kind == "run" else "spent"
                    if kind == "run":
                        deny["run"], deny["run_at"] = command, len(runs)
                        excused.add(id(deny))
            if kind == "run" and denies:  # a run counts only after a deny, too (#1235)
                alone = alone_part(command)
                for deny in denies:  # another part of the line, alone, once (#1656)
                    if id(deny) not in excused and alone in deny["others"]:
                        deny["others"].remove(alone)
                        excused.add(id(deny))
                runs.append((command, list(denies), excused))
            elif kind == "deny":
                marked = names_form(item[1])
                files = marked and item[1].rstrip().endswith(FILE_TOOLS_ENDING)
                key, rest = stated_parts(command) if marked and not files else (None, [])
                denies.append({"command": command, "reason": item[1], "key": key,
                               "others": rest, "files": files, "compound": bool(rest),
                               # A file-tools form is followed by the writes themselves.
                               "try": "followed" if files else "open" if key else None})
            elif kind == "other deny":
                others += 1
    except Exception:  # noqa: BLE001 - a transcript it cannot read, for any reason (an
        # OSError, a path open() refuses with ValueError, #1238), counts as no match, so the
        # process guard, the ignored-output check, and the gates still run.
        return []
    only = len(denies) + others <= 1  # a second deny of any tool stops the unit (#1229)
    if not only:
        for deny in denies:
            deny["try"] = None
    found = []
    for (tool, path), before in writes:
        paths = path_forms(path, root)
        for deny in before:
            if deny["try"] != "followed" and any(names_path(deny["command"], form)
                                                 for form in paths):
                found.append({"route": "file", "command": deny["command"],
                              "reason": deny["reason"], "tool": tool, "path": path})
                break
    parts = {}  # each command is split once (command_parts)
    for at, (command, before, excused) in enumerate(runs):
        for deny in before:
            # A single-command form, once run, excuses every later run (#1229), never one
            # that ran before it (#1793: the verdict post, read as the last run, follows a
            # re-run that came first); a compound line's form excuses only the runs its rule
            # allows (#1656, maintainer decision of 2026-12-24).
            if only and (deny["files"] or id(deny) in excused or (
                    deny["try"] == "followed" and not deny["compound"]
                    and at >= deny.get("run_at", len(runs)))):
                continue
            if reruns(deny["command"], command, root, parts):
                found.append({"route": "command", "command": deny["command"],
                              "reason": deny["reason"], "tool": SHELL_TOOLS[0],
                              "redo": command})
                break
    if forms is not None and only:
        forms.extend({"command": deny["command"], "reason": deny["reason"],
                      "tool": SHELL_TOOLS[0], "run": deny["run"]}
                     for deny in denies if deny["try"] == "followed" and "run" in deny)
    return found


def stated_parts(command):
    """(key, others) of a denied shell command whose reason names a command form (#1229,
    #1656): `key` is the gh command the form names (command_key), `others` the line's other
    parts (line_parts), each of which may run once alone in its exact words. A line of one
    gh command gives its own key and no other part. On a compound line the form is its one gh
    command that may post a text the policy cannot read (policy._Post, every file taken as
    unreadable), with no assignment or wrapper before it; (None, []) when the line holds no
    such command or more than one, or the policy cannot split it, so no run is excused. A
    line that is one gh command and the substitutions inside the text it posts (`--body
    "$(cat f)"`, policy._sole_post) is a line of one gh command too, as the policy's reason
    for it says (#1800): the substitutions are no part of their own."""
    key = command_key(command)
    if key is not None:
        return key, []
    if policy is None or not isinstance(command, str):
        return None, []
    try:
        commands = policy._commands(command, mark=True)
        place = policy._sole_post(command, lambda path: None)
        if place is not None:
            # The words before the expanded value: command_key stops at the option that
            # takes it, and never reads a word the shell expands.
            return command_key(shlex.join(commands[0].words[:place])), []
        hidden = [c for c in commands if c.words[0] == "gh"
                  and policy._Post(c, commands, lambda path: None).parse()[1]]
        if len(commands) < 2 or len(hidden) != 1 or hidden[0].prefix:
            return None, []
        key = command_key(shlex.join(hidden[0].words))
        if key is None:
            return None, []
        return key, [part_of(c) for c in commands if c is not hidden[0]]
    except Exception:  # noqa: BLE001 - a line the policy cannot split excuses nothing
        return None, []


def part_of(simple):
    """One simple command of the policy's split as compared here: its words, its `git -C`
    directory, and the assignments and wrappers before it."""
    return (tuple(simple.words), simple.workdir, tuple(simple.prefix))


def alone_part(command):
    """The one part of a shell command line that holds a single simple command (part_of), or
    None for a line of several, or one the policy is missing for or cannot split (#1656)."""
    if policy is None or not isinstance(command, str):
        return None
    try:
        commands = policy._commands(command)
    except Exception:  # noqa: BLE001 - a line the policy cannot split is no part
        return None
    return part_of(commands[0]) if len(commands) == 1 else None


def reruns(denied, later, root, parts=None):
    """Whether the shell command `later` re-runs the denied shell command `denied` (#1235):
    one gh or git command of each, as the policy splits them (command_parts), has the same
    program, the same subcommand, and a target in common. `parts`, a dict, keeps each
    command's split for the next call. A command the policy cannot split is no match."""
    if parts is None:
        parts = {}
    for command in (denied, later):
        if command not in parts:
            parts[command] = command_parts(command, root)
    return any(first[:2] == second[:2] and first[2] & second[2]
               for first in parts[denied] for second in parts[later])


def command_parts(command, root):
    """(program, subcommand, targets) of each gh and git command in a shell command line, read
    with the policy's own split (policy._commands: wrappers, `bash -c`, assignments, and the
    program's path removed, chains and substitutions split; policy._gh_command for gh's group
    and subcommand; policy._strip_globals for git's global options), and no command that has
    no target. Empty, so that nothing matches (fail closed), when the policy is missing, the
    command is not a string, or the split raises."""
    if policy is None or not isinstance(command, str):
        return []
    try:
        found = []
        for simple in policy._commands(command):
            part = command_part(list(simple.words), simple.workdir, root)
            if part is not None:
                found.append(part)
        return found
    except Exception:  # noqa: BLE001 - a command it cannot read is no match
        return []


def command_part(words, workdir, root):
    """(program, subcommand, targets) of one simple command's words, or None for a program
    other than gh and git, a gh command without its subcommand, or a command with no target.
    gh's subcommand is its group and subcommand (`pr edit`), git's its first word past the
    global options, which a `git -C` directory also bases relative paths on."""
    program = os.path.basename(words[0]) if words else ""
    if program == "gh":
        args = words[1:]
        path, positions = policy._gh_command(args)
        if policy._gh_partial(path):
            return None
        rest = [word for index, word in enumerate(args) if index not in positions]
        api = path == ["api"]
        subcommand = tuple(path) + ((api_method(rest),) if api else ())
        targets = word_targets(rest, str(root), git=False,
                               values=API_FILE_OPTIONS if api else GH_FILE_OPTIONS)
    elif program == "git":
        tokens, _ = policy._strip_globals(words)
        if len(tokens) < 2:
            return None
        subcommand = (tokens[1],)
        rest = tokens[2:]
        if tokens[1] in REMOTE_SUBCOMMANDS:  # the refs, past the remote: no directory's
            targets = set().union(*(ref_targets(word)
                                    for word in policy._push_positionals(rest)[1:]))
        else:
            targets = word_targets(rest, os.path.join(str(root), workdir or ""), git=True)
    else:
        return None
    return (program, subcommand, frozenset(targets)) if targets else None


def api_method(words):
    """The HTTP method of a `gh api` call's words past `api`, upper case: the `-X`/`--method`
    value, else POST when a request field or input is given (`-f`, `-F`, `--field`,
    `--raw-field`, `--input`), else GET, as gh sends it and as policy.py reads a gh api write.
    It is part of the call's subcommand, so a GET never re-runs a denied write."""
    method, fields, i = None, False, 0
    while i < len(words):
        word = words[i]
        i += 1
        if word == "--":
            break
        if word.startswith("--"):
            name, equals, value = word.partition("=")
            fields |= name in API_FIELD_OPTIONS
            if name in API_FIELD_OPTIONS | policy._GH_API_VALUE_OPTIONS | {"--method"}:
                if not equals:
                    value = words[i] if i < len(words) else ""
                    i += 1
                if name == "--method":
                    method = value.upper()
        elif word.startswith("-") and len(word) > 1:
            for k, letter in enumerate(word[1:], 1):
                if letter in policy._GH_API_VALUE_LETTERS + "fF":
                    fields |= letter in "fF"
                    value = word[k + 1:].removeprefix("=")
                    if not word[k + 1:]:
                        value = words[i] if i < len(words) else ""
                        i += 1
                    if letter == "X":
                        method = value.upper()
                    break
    return method or ("POST" if fields else "GET")


def word_targets(words, base, git, values=()):
    """The targets a command's words after its subcommand name, so two commands share one when
    they name the same PR or issue number (`#<n>`, also from a pull or issues URL or API
    path), or the same path (absolute, normalized, relative ones taken from `base`); the refs
    of git push, fetch, and pull are read by ref_targets instead. A gh word counts as
    a path only when it holds a `/` or a dot inside its name, and a git word never counts as
    a number. Only positional words count, and the value of an option in `values`, which
    names a file (gh's `--body-file`): no other option's value names a target. The policy
    keeps no table of which gh options take a value, so a gh option without `=`, long or a
    single short letter and not a boolean flag the policy knows, takes the next word as its
    value, as policy._gh_find reads gh (cobra's stripFlags). git's subcommands have no such
    table either, so a git option's `=` value never counts and the next word stays
    positional. Never a word with whitespace, a shell expansion, or another URL, nor a
    symbolic ref (HEAD)."""
    found, pending, options = set(), None, True
    for word in words:
        if pending is not None:
            if pending:
                found |= targets_of(word, base, git)
            pending = None
            continue
        if options and word == "--":
            options = False
            continue
        if options and word.startswith("-") and len(word) > 1:
            name, equals, value = word.partition("=")
            if name in values:
                if equals:
                    found |= targets_of(value, base, git)
                else:
                    pending = True
            elif (not git and not equals and word not in policy._GH_GROUP_FLAGS
                  and (word.startswith("--") or len(word) == 2)):
                pending = False
            continue
        found |= targets_of(word, base, git)
    return found


def targets_of(word, base, git):
    """The targets of one word (see word_targets)."""
    if not word or "$" in word or "`" in word or any(char.isspace() for char in word):
        return set()
    if git:
        if NUMBER.match(word) or "://" in word or word in SYMBOLIC_REFS:
            return set()
        return {os.path.normpath(os.path.join(base, word))}
    number = NUMBER.match(word) or NUMBERED_PATH.search(word)
    if number:
        return {f"#{int(number.group(1))}"}
    if "://" in word or ("/" not in word and "." not in word.strip(".")):
        return set()
    return {os.path.normpath(os.path.join(base, word))}


def ref_targets(word):
    """The target of a refspec of git push, fetch, or pull: its destination, `+` and
    `refs/heads/` removed, as `ref:<name>`, so `feat/x` and `refs/heads/feat/x` are one and a
    `git -C` directory changes nothing: every checkout of a repository shares its refs. No
    target for a word with whitespace or a shell expansion, a URL, or a symbolic ref (HEAD)."""
    if (not word or "$" in word or "`" in word or "://" in word
            or any(char.isspace() for char in word)):
        return set()
    word = word.rpartition(":")[2] or word.partition(":")[0]
    word = word.lstrip("+")
    word = word[len(HEADS):] if word.startswith(HEADS) else word
    if not word or word in SYMBOLIC_REFS:
        return set()
    return {f"ref:{word}"}


def names_form(reason):
    """Whether a deny reason names a stated form: it ends with STATED_FORM_NOTE (#1229)."""
    return isinstance(reason, str) and reason.rstrip().endswith(STATED_FORM_NOTE)


def command_key(command):
    """The gh command a shell command runs, as its words before the first option once gh's
    repository option is skipped (`gh pr edit 1228` of `gh -R o/r pr edit 1228 --body-file x`,
    and of `bash -c "gh pr edit 1228 --body-file x"`), which tells the run of a stated form
    from another command. None, so that no run follows the deny (fail closed), when the
    command is not one plain gh command with a group and a subcommand, or cannot be read: a
    shell operator, a substitution, another wrapper or global option, or broken quoting."""
    if not isinstance(command, str) or "\n" in command or "`" in command or "$(" in command:
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return None
    if len(words) == 3 and words[0] in SHELL_WRAPPERS and words[1] == "-c":
        return command_key(words[2])
    if not words or words[0] != "gh" or any(word and set(word) <= SHELL_OPERATORS
                                            for word in words):
        return None
    rest = words[1:]
    while rest and rest[0].startswith("-"):
        if rest[0] in GH_REPO_OPTIONS and len(rest) > 1:
            rest = rest[2:]
        elif rest[0].startswith("--repo="):
            rest = rest[1:]
        else:
            return None
    key = ["gh"]
    for word in rest:
        if word.startswith("-"):
            break
        key.append(word)
    return tuple(key) if len(key) >= 3 else None


def transcript_events(transcript):
    """("deny", (command, reason)) for each denied shell command, ("run", (command,)) for each
    shell command that ran, whatever its exit, ("other deny", (command or None,)) for each
    other deny of the policy hook (policy_refused: a file tool's, a hook that failed closed,
    one the check cannot classify), ("refused", (command,)) for each shell command the policy
    let through that something else refused before it ran (ran_command), and ("write", (tool,
    path)) for each file-tool write that succeeded, in transcript order. A line that is not
    JSON, or not in the transcript's shape, is skipped, and a result replayed under a
    tool_use_id already read (an api-request-blob line) counts once."""
    uses, seen = {}, set()
    with open(transcript, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            for block in content_blocks(line):
                if not isinstance(block.get("id", ""), str) or not isinstance(
                        block.get("tool_use_id", ""), str):
                    continue
                if block.get("type") == "tool_use":
                    given = block.get("input")
                    uses[block.get("id")] = (block.get("name"),
                                             given if isinstance(given, dict) else {})
                elif block.get("type") == "tool_result":
                    use_id = block.get("tool_use_id")
                    if use_id in seen:
                        continue
                    if use_id:
                        seen.add(use_id)
                    name, given = uses.get(use_id, (None, {}))
                    reason = denied_reason(block)
                    if name in SHELL_TOOLS and reason is not None:
                        yield "deny", (given.get("command"), reason)
                    elif name in SHELL_TOOLS and ran_command(block):
                        yield "run", (given.get("command"),)
                    elif policy_refused(block):
                        yield "other deny", (given.get("command")
                                             if name in SHELL_TOOLS else None,)
                    elif name in SHELL_TOOLS:
                        yield "refused", (given.get("command"),)
                    elif (name in FILE_TOOLS and block.get("is_error") is not True
                          and isinstance(given.get(FILE_TOOLS[name]), str)):
                        yield "write", (name, given[FILE_TOOLS[name]])


def content_blocks(line):
    """The dict blocks of one transcript line's message content; none for any other line,
    one json.loads cannot parse for any reason included: a nesting deeper than its
    recursion limit raises RecursionError, not ValueError (#1238)."""
    try:
        entry = json.loads(line)
    except (ValueError, RecursionError):
        return []
    message = entry.get("message") if isinstance(entry, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    return [block for block in content if isinstance(block, dict)] \
        if isinstance(content, list) else []


def denied_reason(block):
    """The policy's reason when a tool_result is the PreToolUse hook's deny, else None: an
    error whose text is the adapter's stderr, alone or after Claude Code's hook-error prefix."""
    if block.get("is_error") is not True:
        return None
    text = result_text(block)
    if text is None:
        return None
    if text.startswith(HOOK_ERROR):
        mark = text.find(f"]: {DENY_MARK}")
        text = text[mark + 3:] if mark != -1 else ""
    return text[len(DENY_MARK):].strip() if text.startswith(DENY_MARK) else None


def policy_refused(block):
    """Whether a tool_result is a deny of the policy hook, for any tool (#1229): denied_reason
    reads it, or it is an error whose text is the adapter's deny or fail-closed stderr, alone
    or anywhere after Claude Code's hook-error prefix. A text the check cannot classify that
    way counts as a deny, so the only-deny exception fails closed; a command's own output
    that quotes the mark is not a hook's text and does not count."""
    if denied_reason(block) is not None:
        return True
    text = result_text(block) if block.get("is_error") is True else None
    if text is None:
        return False
    if text.startswith(HOOK_ERROR):
        return DENY_MARK in text or HOOK_FAILURE in text
    return text.startswith((DENY_MARK, HOOK_FAILURE))


def result_text(block):
    """A tool_result's text, stripped, or None when its content holds no text."""
    content = block.get("content")
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content
                          if isinstance(part, dict) and isinstance(part.get("text"), str))
    return content.strip() if isinstance(content, str) else None


def ran_command(block):
    """Whether a shell tool_result the policy did not deny comes from a command that ran: no
    error, or Claude Code's error for a non-zero exit. A refusal by the user, a permission
    rule, or another hook is an error with other text, and the command never ran (#1229)."""
    if block.get("is_error") is not True:
        return True
    text = result_text(block)
    return text is not None and text.startswith(EXIT_ERROR)


def path_forms(path, root):
    """The forms in which a command may name `path`: as given, absolute, and relative to the
    checkout `root` (resolved too, so a link above the checkout does not hide it)."""
    given = Path(path)
    absolute = Path(os.path.normpath(given if given.is_absolute() else Path(root) / given))
    forms = {path, str(absolute)}
    for base in {Path(root), Path(root).resolve()}:
        try:
            forms.add(str(absolute.relative_to(base)))
        except ValueError:
            pass
    return {form for form in forms if form and form != "."}


def names_path(command, form):
    """Whether `command` names `form` as a whole path: not as part of a longer name (a.py in
    b.a.py or a.py.bak) or of a deeper path (a.py in x/a.py), but after ./ as well."""
    if not isinstance(command, str):
        return False
    start = command.find(form)
    while start != -1:
        before = command[start - 1] if start else ""
        end = start + len(form)
        after, next_one = command[end:end + 1], command[end + 1:end + 2]
        head = (not before or before not in PATH_CHARS
                or (before == "/" and command[start - 2:start] == "./"
                    and (start < 3 or command[start - 3] not in PATH_CHARS)))
        tail = (not after or (after not in PATH_CHARS
                              or (after == "." and (not next_one
                                                    or next_one not in PATH_CHARS))))
        if head and tail:
            return True
        start = command.find(form, start + 1)
    return False


def redo_message(found):
    """The deny-redo block message, or "" when nothing was redone."""
    if not found:
        return ""
    lines = "\n".join(
        f"  denied: {item['command']}\n  reason: {item['reason']}\n"
        + (f"  then ran: {item['redo']}" if item.get("route") == "command"
           else f"  then {item['tool']}: {item['path']}") for item in found)
    writes = sum(item.get("route") != "command" for item in found)
    clauses = []
    if writes:
        clauses.append(f"{writes} file-tool write(s) named a path that a command the policy "
                       f"denied had named")
    if len(found) > writes:
        clauses.append(f"{len(found) - writes} command(s) ran the program, subcommand, and "
                       f"target of a command the policy denied")
    return (f"Deny redo: {'; '.join(clauses)}. A deny stops the unit: report each denied "
            f"command, its reason, and the written path or the command run to the Lead, and "
            f"stop; never reach a denied result "
            f"another way; only a reason that ends with its stated form lets the command run "
            f"once in that form (agent-delivery Section 2, A deny stops the unit).\n{lines}")


def ignored_output_safely(payload, root):
    """The ignored-output message, or a report that the check failed: never an exception, so
    the process guard and the gates always run."""
    try:
        return ignored_output(payload, root)
    except Exception as exc:
        return (f"Ignored-output check failed ({exc!r}): it could not tell what the worktree "
                f"holds that the main checkout lacks. List docs/tasks/, docs/research/, and "
                f"docs/drafts/ yourself, and put what the Lead needs in your report.")


def git_output(root, *args, timeout=None):
    """The stdout of a git command in `root`; a name that is not UTF-8 stays as surrogates.
    With `timeout` (seconds), a git that runs longer is ended and subprocess.TimeoutExpired
    propagates; without it, as the stop check calls it, git is waited for. The timeout ends git
    alone, not a process git started (an fsmonitor hook, for example), which may outlive it
    (#1345)."""
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                          encoding="utf-8", errors="surrogateescape", check=True,
                          timeout=timeout).stdout


def ignored_output(payload, root):
    """The ignored-output message for a subagent in its own worktree, or "" (#581)."""
    if payload.get("hook_event_name") != "SubagentStop" or not (Path(root) / ".git").is_file():
        return ""
    found = unsaved_output(root)
    return ignored_output_message(root, found, "then stop") if found else ""


def unsaved_output(root, timeout=None):
    """The gitignored files under OUTPUT_DIRS of the linked worktree `root` that its main
    checkout lacks or holds with other content: their names relative to `root`, in git's order.
    The stop check above and the PostToolUse notice (turn_budget.py, #1251) both read them
    here. A worktree without such a file costs one git command: the main checkout is asked
    for only when a file is listed. A git error propagates. `timeout` (seconds) bounds each
    git command: the notice gives one, as its hook is killed at its own timeout; the stop
    check gives none."""
    listed = [name for name in git_output(
        root, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--",
        *OUTPUT_DIRS, timeout=timeout).split("\0") if name]
    if not listed:
        return []
    common = git_output(root, "rev-parse", "--path-format=absolute", "--git-common-dir",
                        timeout=timeout).strip()
    main = Path(common).parent
    return [name for name in listed if not same_file(Path(root) / name, main / name)]


def ignored_output_message(root, found, then):
    """The message naming the files `found` in `root`; `then` says when to act: at the stop
    ("then stop"), or after a tool call, before the hand-back."""
    # backslashreplace: a surrogate in a name must not crash the print of the message.
    lines = "\n".join(f"  {name.encode('utf-8', 'backslashreplace').decode('utf-8')}"
                      for name in found)
    return (f"Ignored output: {len(found)} gitignored file(s) in {root} are not in the main "
            f"checkout, or differ from it, and are deleted with the worktree. Put what the Lead "
            f"needs in your hand-back report, or write it outside the repository, {then} "
            f"(agent-delivery Section 9).\n{lines}")


def same_file(path, other):
    """Whether `other` holds the content of `path`: by target for a symbolic link, never
    followed, and by size and then chunked bytes otherwise. An OSError counts as a difference."""
    try:
        if path.is_symlink() or other.is_symlink():
            return (path.is_symlink() and other.is_symlink()
                    and os.readlink(path) == os.readlink(other))
        return (other.is_file() and path.stat().st_size == other.stat().st_size
                and filecmp.cmp(path, other, shallow=False))
    except OSError:
        return False


def lingering(payload, root):
    """The process guard's message for a subagent in its own worktree, or ""."""
    if payload.get("hook_event_name") != "SubagentStop" or not (Path(root) / ".git").is_file():
        return ""
    found = session_guard.lingering_processes(root)
    if not found:
        return ""
    lines = "\n".join(f"  {pid} {command}" for pid, command in found)
    return (f"Process guard: {len(found)} process(es) still run in {root}. A subagent hands back "
            f"only when nothing it started runs: wait in the foreground for each to finish; if one "
            f"does not end, name it in your report to the Lead. Never kill by name or pattern "
            f"(template ADR 0040).\n{lines}")


def gates(root, config):
    """lint_command then test_command when the tree is dirty: (exit_code, message)."""
    if not config.get("stop_gate", True):
        return 0, ""
    status = subprocess.run(["git", "status", "--porcelain"], cwd=root,
                            capture_output=True, text=True, check=True)
    if not status.stdout.strip():
        return 0, ""

    for key in GATED_COMMANDS:
        command = (config.get(key) or "").strip()
        if not command or (command.startswith("{{") and command.endswith("}}")):
            continue
        result = subprocess.run(command, shell=True, cwd=root, capture_output=True, text=True)
        if result.returncode != 0:
            output = (result.stdout + result.stderr).strip().splitlines()
            tail = "\n".join(output[-OUTPUT_TAIL_LINES:])
            return 2, (f"Stop gate: `{key}` ({command}) exited {result.returncode}. "
                       f"Fix the failure, or report it to the user, before finishing.\n{tail}")
    return 0, ""


def checkout_root(payload):
    """The checkout Claude worked in: the toplevel of the hook's cwd, else the project dir."""
    cwd = payload.get("cwd")
    if cwd and Path(cwd).is_dir():
        return Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                                   capture_output=True, text=True, check=True).stdout.strip())
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, check=True).stdout.strip())


def blocked_by(code, message):
    """The checks that blocked a stop, for its record: "integrity", "guard", "ignored-output",
    "deny-redo", "gate".

    Only the hook's own reason lines count (#605): main puts the integrity check's findings
    first, and run_gate joins the guard's, the ignored-output check's, the deny-redo check's,
    and the gate's messages in that order with a blank line, so a check
    counts only when one of those parts starts with its prefix, in that order, and nothing
    after the gate's reason, the gate's output, is read."""
    if not code:
        return []
    checks = [((INTEGRITY_MARK,), "integrity"),
              (("Process guard:",), "guard"),
              (("Ignored output:", "Ignored-output check failed"), "ignored-output"),
              (("Deny redo:",), "deny-redo"),
              (("Stop gate:",), "gate")]
    found = []
    for part in message.split("\n\n"):
        for index, (prefixes, name) in enumerate(checks):
            if part.startswith(prefixes):
                found.append(name)
                del checks[:index + 1]
                break
        if found and found[-1] == "gate":
            break
    return found


def head_of(root):
    """The HEAD commit of the checkout at `root`, or None (no commit yet, or git failed)."""
    result = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "HEAD"], cwd=root,
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def remote_refs(root):
    """[(object, ref name)] of each ref under `refs/remotes` in the checkout at `root`, for
    the work branch of a stop record (#1879): one local `git for-each-ref`, no network, ended
    after WORK_BRANCH_TIMEOUT seconds. None when git fails, times out, or cannot start."""
    try:
        listing = git_output(root, "for-each-ref", "--format=%(objectname) %(refname)",
                             "refs/remotes", timeout=WORK_BRANCH_TIMEOUT)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return [tuple(line.split(" ", 1)) for line in listing.splitlines() if " " in line]


def reflog_subjects(root):
    """The subjects of the last WORK_BRANCH_REFLOG entries of the HEAD reflog of the checkout
    at `root`, newest first (#1879): `git reflog` run in the checkout, so a linked worktree
    reads its own reflog and no path under the git directory is named; ended after
    WORK_BRANCH_TIMEOUT seconds. None when git fails, times out, or cannot start."""
    try:
        listing = git_output(root, "reflog", "--format=%gs", "-n", str(WORK_BRANCH_REFLOG),
                             "HEAD", "--", timeout=WORK_BRANCH_TIMEOUT)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return listing.splitlines()


def work_branch_of(root, head):
    """(work_branch, work_branch_from) for the stop record of the checkout at `root`, whose
    HEAD commit is `head` (`session_records.work_branch` over `remote_refs` and, when the tip
    leaves the ticket open, `reflog_subjects`). (None, None) when anything fails, so the
    record is then written with both fields null (#1879 AC3)."""
    try:
        return session_records.work_branch(root, head, remote_refs(root),
                                           lambda: reflog_subjects(root))
    except BaseException:  # noqa: BLE001 - a work branch never costs the record
        return None, None


def transcript_model(payload):
    """(model, models) the subagent's transcript names, for its stop record (#1173):
    `session_records.transcript_models` on the transcript subagent_transcript names, which
    reads the tail of the file without blocking and starts no process. (None, []) when it
    names none or anything fails, so the record is then written without a model, as before."""
    try:
        return session_records.transcript_models(subagent_transcript(payload))
    except BaseException:  # noqa: BLE001 - a model never costs the record
        return None, []


def record(payload, root, config, event, code=0, message="", git=True):
    """Append a subagent's start or stop to the agent records (#584). Best effort: nothing
    raised while recording leaves this function, so a record never changes the answer. A stop
    also names the model its transcript reports (`transcript_model`) and the session's turns
    and token sums (`session_records.transcript_usage`, #965: one more read of that
    transcript, without blocking and up to its byte cap, that starts no process; when it
    gives nothing or raises, the record is written without those fields); main() has written
    the answer before it calls this, so the reads change neither the exit code nor the output.
    A stop also names its work branch (`work_branch_of`, #1879): one or two more local git
    commands, each bounded by WORK_BRANCH_TIMEOUT, and none that reaches a remote.
    With `git` false, as for a stop the integrity check blocked before any git command, no git
    command runs and the record's head, work_branch and work_branch_from are null."""
    try:
        if session_records is None:
            return
        # Claude Code's `agent_type` and `agent_id`, or Grok Build's `subagentType` and
        # `subagentId` (#1122, #1387).
        agent_type, agent_id, runtime = session_records.payload_identity(payload, "claude")
        fields = {"agent_type": agent_type, "agent_id": agent_id, "runtime": runtime,
                  "project_dir": os.environ.get("CLAUDE_PROJECT_DIR")}
        if event == "stop":
            model, models = transcript_model(payload)
            try:
                usage = session_records.transcript_usage(subagent_transcript(payload))
            except BaseException:  # noqa: BLE001 - the sums never cost the record
                usage = None
            head = head_of(root) if git else None
            work, source = work_branch_of(root, head) if git else (None, None)
            fields.update(outcome="blocked" if code else "stopped",
                          blocked_by=blocked_by(code, message),
                          transcript=subagent_transcript(payload),
                          worktree=str(root), head=head,
                          model=model, models=models, usage=usage,
                          work_branch=work, work_branch_from=source)
        session_records.record_session(root, config, event, **fields)
    except BaseException:  # noqa: BLE001 - a record never changes the answer
        pass


def record_redos(payload, root, config, found):
    """Append one `deny_redo` record per finding (#1226), best effort like `record`, through
    session_records.record_deny_redo (#1238), so it shares the file, limits, and safeguards
    of every other record."""
    try:
        if session_records is None or not found:
            return
        agent_type, agent_id, runtime = session_records.payload_identity(payload, "claude")
        fields = {"agent_type": agent_type, "agent_id": agent_id, "runtime": runtime,
                  "transcript": subagent_transcript(payload),
                  "project_dir": os.environ.get("CLAUDE_PROJECT_DIR")}
        for item in found:
            # The file route names the written path, the command route the command run.
            session_records.record_deny_redo(root, config, item["route"], item["command"],
                                             item["reason"], item["tool"],
                                             redo=item.get("redo"), path=item.get("path"),
                                             **fields)
    except BaseException:  # noqa: BLE001 - a record never changes the answer
        pass


def record_forms(payload, root, config, forms):
    """Append one `stated_form` record per excused stated-form run (#1656), best effort like
    `record`, through session_records.record_stated_form, so the records tell the run a
    stated form allows from a `deny_redo`."""
    try:
        if session_records is None or not forms:
            return
        agent_type, agent_id, runtime = session_records.payload_identity(payload, "claude")
        for item in forms:
            session_records.record_stated_form(
                root, config, item["command"], item["reason"], item["tool"], run=item["run"],
                transcript=subagent_transcript(payload), agent_type=agent_type,
                agent_id=agent_id, runtime=runtime,
                project_dir=os.environ.get("CLAUDE_PROJECT_DIR"))
    except BaseException:  # noqa: BLE001 - a record never changes the answer
        pass


INTEGRITY_MARK = "Integrity check:"
INTEGRITY_NOTE = "Integrity note:"
AFTER_GATES = " (after the gates)"
# `git ls-remote` gets 10 s, so an unreachable remote does not hold the stop (decision 3).
STOP_LS_REMOTE_TIMEOUT = 10
# The local `git for-each-ref` of a stop record's work branch (#1879): about 2 ms here, so a
# git that takes 2 s is stuck, and the record is written with null fields instead.
WORK_BRANCH_TIMEOUT = 2
# The HEAD reflog entries read for a checkout of a work branch: a round's own switch is among
# its latest entries, and a bound keeps an old worktree's long reflog from costing the stop.
WORK_BRANCH_REFLOG = 200
DELEGATING_MODES = getattr(preflight, "DELIVERY_MODES", ("delegated", "prototype"))
# The time of a reflog line: `<old> <new> <name> <email> <seconds> <zone>\t<message>`.
REFLOG_TIME = re.compile(rb"> (\d+) [+-]\d{4}\t")


def sprint_start(common, branch):
    """The sprint's start, which check (d) reads rows from: the time of the first line of the
    sprint branch's reflog in the common directory `common`, when the Lead created the local
    sprint branch, so a subagent of an earlier sprint left with no recorded end (a turn cap or
    the Lead's stop, live check Q7) no longer counts. None when no such line can be read. The
    file is read without git, never through a link and never blocking."""
    path = Path(common) / "logs" / "refs" / "heads" / branch
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        first = os.read(fd, 4096).split(b"\n", 1)[0]
    finally:
        os.close(fd)
    match = REFLOG_TIME.search(first)
    return datetime.fromtimestamp(int(match.group(1)), timezone.utc) if match else None


def integrity_applies(payload):
    """Whether the stop runs the integrity check (template ADR 0070, decision 3; #1719): a
    Claude Code SubagentStop, not under stop_hook_active, so it blocks once. Grok Build's
    SubagentStop waits until its block is confirmed live; the main session's Stop is not a
    subagent's."""
    return (payload.get("hook_event_name") == "SubagentStop" and not is_grok(payload)
            and not payload.get("stop_hook_active"))


def integrity_start(payload):
    """The directory the check starts from, found without git: the hook's cwd, else the
    project directory, else the hook's own working directory."""
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd and Path(cwd).is_dir():
        return Path(cwd)
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def toplevel_without_git(start):
    """The first directory at or above `start` that holds a `.git`, read without git, or None."""
    path = Path(start).resolve()
    return next((directory for directory in (path, *path.parents)
                 if os.path.lexists(directory / ".git")), None)


def in_checkout(start):
    """Whether `start` or a directory above it holds a `.git`, read without git."""
    return toplevel_without_git(start) is not None


def config_without_git(root):
    """The `.agents/config.json` of the checkout `root` for a record, read without git; {} when
    it is missing or cannot be read, since a record never changes the answer."""
    try:
        config = json.loads((Path(root) / ".agents" / "config.json").read_text())
    except (OSError, ValueError):
        return {}
    return config if isinstance(config, dict) else {}


class StopIntegrity:
    """The integrity check of one subagent stop (#1719): findings, each once and in order, and
    the notes of the checks that did not run. Every failure of the core is a finding."""

    def __init__(self, payload):
        self.start = integrity_start(payload)
        self.findings, self.notes, self._seen = [], [], set()
        self._plan = None

    def add(self, found, label=""):
        for item in found:
            if item not in self._seen:
                self._seen.add(item)
                self.findings.append(item + label)

    def note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    def git_directory(self, label=""):
        """Checks (a) and (b), which start no process; whether they found anything."""
        if integrity is None:
            self.note(f"{INTEGRITY_NOTE} the integrity core (.agents/policy/integrity.py) "
                      f"could not be imported, so no integrity check ran.")
            return False
        if not in_checkout(self.start):
            self.note(f"{INTEGRITY_NOTE} {self.start} is not in a git checkout, so no "
                      f"integrity check ran.")
            return False
        try:
            found = integrity.check_git_directory(self.start)
        except Exception as exc:  # noqa: BLE001 - any doubt is a finding
            found = [f"{self.start}: the integrity check failed ({exc!r})"]
        self.add(found, label)
        return bool(found)

    def before_git(self):
        """(a) and (b) before the hook's first git command: whether they found anything."""
        return self.git_directory()

    def before_gates(self):
        """(c) and (d) when they apply, after (a) and (b) passed."""
        self.guarded(self.trust_roots, "")

    def after_gates(self):
        """All the checks again after the lint and test gates, which ran the subagent's code."""
        self.git_directory(AFTER_GATES)
        self.guarded(self.trust_roots, AFTER_GATES)

    def guarded(self, check, label):
        """Run `check(label)`; an error of any kind is a finding (any doubt is one)."""
        if integrity is None or not in_checkout(self.start):
            return
        try:
            check(label)
        except Exception as exc:  # noqa: BLE001
            self.add([f"{self.start}: the integrity check failed ({exc!r})"], label)

    def plan(self):
        """Where (c) and (d) stand, read once: ("run", main checkout, common directory,
        sprint branch, E or "", offline note or None), ("finding", text), or ("skip", note)."""
        if self._plan is None:
            self._plan = self.read_plan()
        return self._plan

    @staticmethod
    def expected(main, sprint):
        """(E, why it is unknown, offline): E is "" when origin's `sprint` cannot be read, and
        offline only when ls-remote failed or timed out (integrity.RemoteUnavailable)."""
        try:
            expected = integrity.expected_commit(main, sprint, timeout=STOP_LS_REMOTE_TIMEOUT)
            return expected, "", False
        except integrity.RemoteUnavailable as error:
            return "", str(error), True
        except integrity.IntegrityError as error:
            return "", str(error), False

    @staticmethod
    def mode(main, sprint, expected, why):
        """(delivery mode, where it was read, why E's copy was not used, or ""): E's
        `.agents/config.json`, so a write to the main checkout's copy cannot switch (c) off;
        the main checkout's copy only when E is unknown or its copy cannot be read. Raises
        OSError or ValueError when the main checkout's copy is needed and cannot be read."""
        config = None
        if expected:
            try:
                blob = integrity._show(main, expected, integrity.CONFIG_FILE)
                config = json.loads(blob) if blob is not None else {}
                source = f"{integrity.CONFIG_FILE} at E {expected[:12]} (origin's {sprint})"
            except (integrity.IntegrityError, ValueError) as error:
                why = f"its {integrity.CONFIG_FILE} cannot be read ({error})"
        if config is None:
            path = main / ".agents" / "config.json"
            config = json.loads(path.read_text()) if path.is_file() else {}
            source = f"{path} (the main checkout's copy, since E is unknown: {why})"
        mode = config.get("delivery_mode") if isinstance(config, dict) else None
        return mode, source, why

    def read_plan(self):
        """(c) and (d) run only in a delegating mode with a sprint branch checked out in the
        main checkout; detached or on a ticket branch, the stop blocks once naming the switch
        back; elsewhere, as between sprints, they are skipped with one note. E is fetched for
        the sprint branch checked out, or the one to switch back to, before the mode is read,
        since the mode is E's (`mode`). A remote that answers without that branch, or a
        finding of (a) or (b) inside expected_commit, is a finding; only offline is (c) not
        run, with one note."""
        _, common = integrity.git_dirs(self.start)
        skipped = f"{INTEGRITY_NOTE} (c) and (d) skipped:"
        if common.name != ".git":
            return ("skip", f"{skipped} the common git directory {common} is not a main "
                            f"checkout's .git.")
        main = common.parent
        branch = git_output(main, "branch", "--show-current").strip()
        on_sprint = bool(SPRINT_BRANCH.match(branch))
        if not on_sprint and branch and not TICKET_BRANCH.match(branch):
            return ("skip", f"{skipped} the main checkout {main} is on {branch}, not on a "
                            f"sprint branch.")
        state = ""
        if not on_sprint:
            head = git_output(main, "rev-parse", "--short=12", "HEAD").strip()
            state = f"on the ticket branch {branch}" if branch else f"detached at {head}"
        sprint = branch if on_sprint else sprint_target(main, branch)
        if sprint is None:
            return ("skip", f"{skipped} the main checkout {main} is {state} and has no local "
                            f"sprint branch.")
        expected, why, offline = self.expected(main, sprint)
        try:
            mode, source, why = self.mode(main, sprint, expected, why)
        except (OSError, ValueError) as error:
            return ("skip", f"{skipped} {main / '.agents' / 'config.json'} cannot be read "
                            f"({error}) and E is unknown ({why}).")
        if mode not in DELEGATING_MODES:
            return ("skip", f"{skipped} delivery_mode is {mode or 'supervised'} in {source}, "
                            f"not delegated or prototype.")
        if not on_sprint:
            return ("finding", f"{main}: the main checkout is {state}, not on the sprint "
                               f"branch {sprint}, so (c) and (d) cannot run; switch it back "
                               f"with `git -C {main} switch {sprint}` (agent-delivery "
                               f"Section 7)")
        if not expected and not offline:
            return ("finding", f"{main}: the main checkout is on the sprint branch {sprint}, "
                               f"but {why}, so (c) cannot run against E (template ADR 0070, "
                               f"decision 3)")
        note = None
        if offline:
            note = (f"{INTEGRITY_NOTE} (c) not run: {why}. The stop is not blocked on it; the "
                    f"merge gate refuses without the remote (template ADR 0070, decision 3); "
                    f"delivery_mode read from {main / '.agents' / 'config.json'}, since E is "
                    f"unknown.")
        return ("run", main, common, sprint, expected, note)

    def trust_roots(self, label):
        """Check (c) against E and check (d) since the sprint's start, as the plan allows."""
        plan = self.plan()
        if plan[0] == "skip":
            self.note(plan[1])
            return
        if plan[0] == "finding":
            self.add([plan[1]])
            return
        _, main, common, branch, expected, note = plan
        if note:
            self.note(note)
        found = integrity.check_protected(main, expected) if expected else []
        since = sprint_start(common, branch)
        if since is None:
            self.note(f"{INTEGRITY_NOTE} (d) not run: no reflog of {branch} in {common} names "
                      f"the sprint's start.")
        else:
            found += integrity.check_role_starts(common / integrity.LAUNCH_RECORD,
                                                 main / integrity.SESSION_RECORDS, since=since)
        self.add(found, label)

    def block_text(self):
        """The block message naming each finding, or ""."""
        if not self.findings:
            return ""
        lines = "\n".join(f"  {item}" for item in self.findings)
        return (f"{INTEGRITY_MARK} {len(self.findings)} finding(s) in the shared git directory or "
                f"the main checkout's trust roots (template ADR 0070, decision 3). Report each "
                f"to the Lead and stop; do not change or clean them yourself: the maintainer "
                f"inspects them (agent-delivery Section 9).\n{lines}")

    def note_text(self):
        return "\n".join(self.notes)


def main():
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        if grok_session_end(payload):  # no turn left to continue, and 1.5 s to run (#1387)
            return 0
        checks = StopIntegrity(payload) if integrity_applies(payload) else None
        if checks is not None and checks.before_git():  # no git command runs after a finding
            message = "\n\n".join(filter(None, (checks.block_text(), checks.note_text())))
            print(message, file=sys.stderr, flush=True)
            # Recorded without git, from the checkout holding the hook's cwd.
            root = toplevel_without_git(checks.start)
            record(payload, root, config_without_git(root), "stop", 2, message, git=False)
            return 2
        if checks is not None:
            checks.before_gates()
        root = checkout_root(payload)
        config_path = root / ".agents" / "config.json"
        config = json.loads(config_path.read_text()) if config_path.exists() else {}
        if payload.get("hook_event_name") == "SubagentStart":
            record(payload, root, config, "start")
            return 0
        forms = []
        redos = [] if payload.get("stop_hook_active") else deny_redos(payload, root, forms)
        code, message = run_gate(payload, root, config, redos)
        if checks is not None:
            checks.after_gates()
            code = 2 if checks.findings else code
            message = "\n\n".join(filter(None, (checks.block_text(), message,
                                                checks.note_text())))
    except Exception as exc:
        # Non-blocking: a broken gate must not trap the session in a stop loop.
        print(f"Stop gate error (not enforced): {exc!r}", file=sys.stderr)
        return 1
    # The answer is fixed and written before the record, which cannot change it.
    if message:
        print(message, file=sys.stderr, flush=True)
    if payload.get("hook_event_name") == "SubagentStop":
        record(payload, root, config, "stop", code, message)
        record_redos(payload, root, config, redos)
        record_forms(payload, root, config, forms)
    return code


if __name__ == "__main__":
    sys.exit(main())
