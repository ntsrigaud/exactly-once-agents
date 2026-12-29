"""The integrity core of template ADR 0070, decision 3, layer C (#1717).

Runtime-neutral. It checks state, never command text. No baseline file exists: there is no
stored hash for a subagent to rewrite, since every expectation is either a fixed rule below or
a commit the remote names (E). Any doubt is a finding: a file that cannot be read, a line that
cannot be parsed, or a git command that fails is reported, never skipped.

Every reader of git's files in this core and in the policy reads each file as git does or
stricter (`agent-delivery` Section 13, Sessions): a form git reads differently from a reader
that normalises it is a finding, never a path or value normalised to what it seems to name.
`_named` is the reference reader, for git's one-line pointer files (a `gitdir:` file, a
`commondir` file, a worktree entry's `gitdir` file); `parse_config` holds config to the same
rule.

Check (a), hooks. Reads: the listing of `<common>/hooks/`. Each entry that is not a regular
`*.sample` file (a hook git runs, a link, a directory, a FIFO) is a finding, and so is a
`hooks` path that is not a plain directory. The common directory is found without git
(`git_dirs`): walk up from the working directory to the first `.git`, follow a `gitdir:` file
to the worktree's git directory, and read that directory's `commondir` file when it has one
(a `.git` directory's too). A git directory that is neither the common directory nor
`<common>/worktrees/<name>`, symlinks resolved, is a finding (`check_git_dir_place`): a
`gitdir:` or `commondir` file in a worktree its subagent writes would otherwise move git's
per-worktree files out of the listing below. From any checkout, each registered worktree's
links are judged too (`check_worktree_links`, #1748): every `<common>/worktrees/<name>` must be
a plain directory whose `commondir` resolves to the common directory and whose `gitdir` file
names a `.git` file that names the entry back. A prunable entry (its `gitdir` file or that
`.git` file missing) has no back link to judge, since git enters an entry only through a `.git`
file that names it; its `commondir` and `config.worktree` are still checked.
`check_worktree(path, common)` judges one worktree before a caller runs git in it.

Check (b), git configuration. Reads: `<common>/config`, `<common>/config.worktree`, every
`<common>/worktrees/*/config.worktree`, and the checked git directory's own `config.worktree`
wherever it is (git reads it with `extensions.worktreeConfig`), parsed in Python (`parse_config`) as git reads them:
the three section-header forms, case, quotes, escapes, comments, and continuation lines. Each
key that makes git run a program, read another file, or move the work tree (`program_key`,
one list in `_PROGRAM_RULES`: the decision's keys, plus `core.alternateRefsCommand`,
`core.worktree`, `uploadpack.packObjectsHook`, `gpg.*.defaultKeyCommand`, the `cmd` and `path`
of `difftool.*`, `mergetool.*`, `man.*` and `browser.*`, `trailer.*.cmd` and
`trailer.*.command`, `imap.tunnel`, `sendemail.*.sendmailCmd`, `toCmd` and `ccCmd`,
`sendemail.*.smtpServer` naming a full path, and `submodule.*.update` starting with `!`) is a
finding, and so is every line the parser cannot read; includes are never followed, since
`include.*` and `includeIf.*` are findings. A missing
or empty file has none (the Claude Code sandbox leaves an empty `config.worktree`,
docs/enforcement-live-checks.md Q9). No file declares exceptions; user-level and system config
are not read (template ADR 0070, open question 3).

Checks (a) and (b) start no process and open no connection: they list one directory and read
one file per config file, about 0.6 ms on this repository and 0.4 ms with 20 worktrees, against
open question 14's 20 ms target (test_integrity.py, NoProcessTest).

Check (c), protected files of the main checkout. Reads: E's tree, `.agents/config.json` and,
when it has no `protected_paths`, `scripts/agent_merge.py`'s DEFAULT_PROTECTED_PATHS, both at
E (read from the blob, never run); the main checkout's files under P (that list plus every
tracked file under `scripts/`) and under the code directories `.agents/policy/`,
`.grok/hooks/` and `scripts/`; and `.claude/settings.local.json`. Git runs only after (a) and
(b) pass, with `--no-replace-objects`. HEAD must be E, else one finding and no file
comparison. Each tracked file under P must hash, as a blob, to its entry at E (the file is
hashed directly, never through the index). Each untracked file under a code directory, ignored
ones included, is a finding, except a `__pycache__/<module>.<tag>.pyc` with the checker's own
cache tag whose `<module>.py` passed the hash check, and that Python would not load for that
source (a timestamp header whose mtime or size differs, or a checked hash that differs) or
whose code object equals the one compiled from the verified source (open question 15), and a
`__pycache__/<module>.<tag>.pyc` with the checker's own cache tag and a timestamp header
(flags 0) whose `<module>.py` does not exist, which Python never imports (a deleted tracked
file leaves one behind, #1748; template ADR 0075); a hash-based or other-tag orphan, and a
sourceless `<module>.pyc` outside `__pycache__`, which Python imports, stay findings. The
`.pyc` is read with marshal, which runs no code. `settings.local.json` may hold no `hooks`,
`disableAllHooks`, or `sandbox` key.

Check (d), role starts, under a Claude Code Lead. Reads: the launch record
(`<common>/agents/launches.jsonl`) and the session records
(`.agents/state/agent_records.jsonl` in the main checkout). A launch whose time falls after the
SubagentStart record of a subagent still running then is a finding. Detection only: both files
are as forgeable as template ADR 0014's records. A subagent ended by a turn cap or `TaskStop`
leaves no recorded end (docs/enforcement-live-checks.md Q7) and counts as running, so rows
before `since` are ignored: the stop check (#1719) passes the sprint's start, and an earlier
sprint's subagent stops counting. A records file over RECORDS_LIMIT (64 MiB) is one finding and
none of its rows is read, whatever `since` is.

Interface, for the adapters' before-command check (#1718), the stop check (#1719), and the
merge gate. Every finding is one line of text that names the file it is about; an empty list
means the check passed.

    check_git_directory(start) -> [finding]       (a) and (b) for the checkout holding start;
                                                  no process, no network
    expected_commit(checkout, branch, timeout=10) -> E   (a) and (b) first, then
                                                  `git ls-remote origin refs/heads/<branch>`;
                                                  raises RemoteUnavailable, an IntegrityError,
                                                  offline (ls-remote failed or timed out),
                                                  IntegrityError on a finding or no such
                                                  branch
    check_protected(checkout, expected) -> [finding]   (c), after (a) and (b)
    check_role_starts(launches, records, since=None) -> [finding]   (d); LAUNCH_RECORD is
                                                  relative to the common directory,
                                                  SESSION_RECORDS to the main checkout; since
                                                  is the sprint's start (zone-aware datetime
                                                  or ISO 8601), IntegrityError without a zone
    check_worktree(path, common) -> [finding]     before git runs in the linked worktree at
                                                  path; no process, no network
    git_dirs(start) -> (git dir, common dir)      raises IntegrityError
    check_git_dir_place(git dir, common dir), check_worktree_links(common), check_hooks(common),
    check_config(common, git_dir=None), check_config_file(path) -> [finding]
    parse_config(data) -> [ConfigEntry(line, key, value)]   raises ConfigSyntaxError
"""
import ast
import hashlib
import importlib.util
import json
import marshal
import os
import re
import stat
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

SMALL_FILE_LIMIT = 4096
_READ = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC


class IntegrityError(Exception):
    """The core could not read the state it checks; callers treat it as a finding."""


class RemoteUnavailable(IntegrityError):
    """`git ls-remote` in expected_commit did not run, failed, or timed out: offline, the one
    case a caller may report as not run (template ADR 0070, decision 3). A remote that answers
    without the branch, and a finding of (a) or (b), stay a plain IntegrityError."""


def _read_regular(path, limit=None):
    """The bytes of the regular file at `path`, never through a link and never blocking.

    Raises IntegrityError for a missing file, a link, a FIFO, a device, or a read error."""
    try:
        fd = os.open(path, _READ)
    except OSError as error:
        raise IntegrityError(f"{path}: cannot be read ({error.strerror})") from error
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise IntegrityError(f"{path}: is not a regular file")
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
            if limit is not None and sum(map(len, chunks)) > limit:
                raise IntegrityError(f"{path}: is larger than {limit} bytes")
        return b"".join(chunks)
    finally:
        os.close(fd)


GITDIR = "gitdir: "


def _named(path, prefix=""):
    """The path the one-line git pointer file at `path` names, joined to its directory and not
    resolved; IntegrityError for any other content, never another exception (#1748).

    Only the strict form passes: `prefix` exactly, then the path, then at most one `\\n` or
    `\\r\\n`. Git reads a looser form differently from a reader that normalises it: its
    `read_gitfile_gently` takes the path after exactly `gitdir: ` verbatim and trims only
    trailing CR and LF (and `commondir` likewise), so a leading space makes the path relative
    to the file and a trailing one is part of the name. Whitespace around the path, a control
    character, or a NUL byte is therefore a finding, not a path."""
    data = _read_regular(path, SMALL_FILE_LIMIT)
    for ending in (b"\r\n", b"\n"):
        if data.endswith(ending):
            data = data[:-len(ending)]
            break
    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise IntegrityError(f"{path}: is not UTF-8 text") from error
    if not text.startswith(prefix):
        raise IntegrityError(f"{path}: does not hold one {prefix.strip() or 'path'} line")
    target = text[len(prefix):]
    if not target:
        raise IntegrityError(f"{path}: names no path")
    if target != target.strip() or any(ord(char) < 0x20 or ord(char) == 0x7F
                                       for char in target):
        raise IntegrityError(f"{path}: does not hold one {prefix.strip() or 'path'} line in the "
                             f"strict form (whitespace around the path, a control character "
                             f"or a NUL byte, which git reads as another path)")
    return path.parent / target


def _resolved(named, path):
    """`named`, read from the pointer file `path`, with symlinks resolved; IntegrityError for
    a link loop or a path the system refuses."""
    try:
        return named.resolve()
    except (OSError, RuntimeError, ValueError) as error:
        raise IntegrityError(f"{path}: names {named}, which cannot be resolved ({error})") \
            from error


def _pointer(path, prefix=""):
    """The directory a small git pointer file at `path` names, relative to its directory."""
    resolved = _resolved(_named(path, prefix), path)
    if not resolved.is_dir():
        raise IntegrityError(f"{path}: names {resolved}, which is not a directory")
    return resolved


def git_dirs(start):
    """(git dir, common dir) of the checkout holding `start`, read without git.

    Walks up from `start` to the first `.git`: a directory is the git directory, and a
    `gitdir:` file names it. The git directory's `commondir` file, when it has one, names the
    common directory, as git reads it; without one, the git directory is the common one.
    Symlinks are resolved in both paths."""
    path = Path(start).resolve()
    for directory in (path, *path.parents):
        dot = directory / ".git"
        if os.path.lexists(dot):
            try:
                if dot.is_dir() and not dot.is_symlink():
                    git_dir = dot
                else:
                    git_dir = _pointer(dot, GITDIR)
                commondir = git_dir / "commondir"
                common = _pointer(commondir) if os.path.lexists(commondir) else git_dir
            except UnicodeDecodeError as error:
                raise IntegrityError(f"{dot}: is not UTF-8 text") from error
            return git_dir, common
    raise IntegrityError(f"{path}: is not inside a git checkout")


def check_hooks(common):
    """Check (a): each entry of `<common>/hooks/` that is not a regular `*.sample` file."""
    hooks = Path(common) / "hooks"
    if not os.path.lexists(hooks):
        return []
    if hooks.is_symlink() or not hooks.is_dir():
        return [f"{hooks}: the hooks path is not a plain directory"]
    findings = []
    try:
        entries = sorted(os.scandir(hooks), key=lambda entry: entry.name)
    except OSError as error:
        return [f"{hooks}: cannot be listed ({error.strerror})"]
    for entry in entries:
        if not entry.name.endswith(".sample"):
            findings.append(f"{entry.path}: a hook git runs (not a *.sample file)")
        elif not entry.is_file(follow_symlinks=False):
            findings.append(f"{entry.path}: a *.sample hook that is not a regular file")
    return findings


class ConfigSyntaxError(IntegrityError):
    """A git config line the parser cannot read; `line` is its 1-based number."""

    def __init__(self, line, reason):
        super().__init__(reason)
        self.line = line
        self.reason = reason


@dataclass(frozen=True)
class ConfigEntry:
    """One key of a git config file: `key` spelled as `git config --list` prints it."""

    line: int
    key: str
    value: object  # str, or None for a key written without `=` (an implicit true)


_SPACE = " \t\r"


def _alpha(char):
    return "a" <= char <= "z" or "A" <= char <= "Z"


def _keychar(char):
    return _alpha(char) or "0" <= char <= "9" or char == "-"


class _ConfigReader:
    """git's config grammar (config.c: parse_file, get_base_var, get_value, parse_value).

    Stricter than git in two places, both failing closed: a key before any section header,
    and a newline inside a section header, are lines it cannot read. A tab inside an unquoted
    value reads as a space, as older git reads it (newer git keeps the tab); no finding depends
    on it, since a value's leading whitespace is dropped by both."""

    _ESCAPES = {"t": "\t", "b": "\b", "n": "\n", "\\": "\\", '"': '"'}

    def __init__(self, data):
        text = data.decode("utf-8", "surrogateescape").replace("\r\n", "\n")
        self.text = text[1:] if text.startswith("\ufeff") else text
        self.at = 0
        self.line = 1

    def _next(self):
        """The next character, or a newline at the end, as git's get_next_char returns."""
        if self.at >= len(self.text):
            self.at += 1
            return "\n"
        char = self.text[self.at]
        self.at += 1
        return char

    def _fail(self, reason):
        raise ConfigSyntaxError(self.line, reason)

    def entries(self):
        base = None
        found = []
        while self.at < len(self.text):
            char = self._next()
            if char == "\n":
                self.line += 1
            elif char in _SPACE:
                continue
            elif char in "#;":
                while self.at < len(self.text) and self.text[self.at] != "\n":
                    self.at += 1
            elif char == "[":
                base = self._header()
            elif not _alpha(char):
                self._fail(f"a key cannot start with {char!r}")
            elif base is None:
                self._fail("a key outside any section")
            else:
                found.append(self._entry(base, char))
        return found

    def _header(self):
        name = []
        while True:
            if self.at >= len(self.text):
                self._fail("a section header without ]")
            char = self._next()
            if char == "]":
                if not name:
                    self._fail("an empty section name")
                return "".join(name)
            if char in _SPACE:
                if not name:
                    self._fail("an empty section name")
                return "".join(name) + "." + self._subsection()
            if not (_keychar(char) or char == "."):
                self._fail(f"{char!r} in a section name")
            name.append(char.lower())

    def _subsection(self):
        char = self._next()
        while char in _SPACE:
            char = self._next()
        if char != '"':
            self._fail("a subsection that is not quoted")
        name = []
        while True:
            char = self._next()
            if char == "\n":
                self._fail("a subsection without its closing quote")
            if char == '"':
                break
            if char == "\\":
                char = self._next()
                if char == "\n":
                    self._fail("a subsection without its closing quote")
            name.append(char)
        if self._next() != "]":
            self._fail("text after a subsection's closing quote")
        return "".join(name)

    def _entry(self, base, first):
        line = self.line
        name = [first.lower()]
        char = self._next()
        while _keychar(char):
            name.append(char.lower())
            char = self._next()
        while char in " \t":
            char = self._next()
        key = f"{base}.{''.join(name)}"
        if char == "\n":
            self.line += 1
            return ConfigEntry(line, key, None)
        if char != "=":
            self._fail(f"{char!r} after the key {key}")
        return ConfigEntry(line, key, self._value())

    def _value(self):
        value = []
        quote = comment = False
        spaces = 0
        while True:
            char = self._next()
            if char == "\n":
                if quote:
                    self._fail("a value without its closing quote")
                self.line += 1
                return "".join(value)
            if comment:
                continue
            if char in _SPACE and not quote:
                spaces += 1 if value else 0
                continue
            if not quote and char in "#;":
                comment = True
                continue
            if spaces:
                value.append(" " * spaces)
                spaces = 0
            if char == "\\":
                char = self._next()
                if char == "\n":
                    self.line += 1
                    continue
                if char not in self._ESCAPES:
                    self._fail(f"an unknown escape \\{char}")
                value.append(self._ESCAPES[char])
            elif char == '"':
                quote = not quote
            else:
                value.append(char)


def parse_config(data):
    """[ConfigEntry] of the git config bytes `data`, read in Python with no git process.

    Section headers in all three forms, case, quoted values, escapes, comments and continuation
    lines as git reads them; includes are never followed. Raises ConfigSyntaxError."""
    return _ConfigReader(data).entries()


def _bang(value):
    """A value git runs as a shell command: one that starts with `!`."""
    return isinstance(value, str) and value.startswith("!")


def _program_path(value):
    """A value send-email runs as a sendmail-like program: a full path name."""
    return isinstance(value, str) and value.startswith(("/", "~"))


# The one list of keys that make git run a program, read another file, or move the work tree
# (template ADR 0070, decision 3(b), and the review of #1743). Each rule is
# (section, name, value test): `name` None counts every key of the section; the subsection is
# ignored, so `[diff "x"] external` counts too; a value test, when given, must also hold.
_PROGRAM_RULES = (
    ("core", "fsmonitor", None), ("core", "hookspath", None), ("core", "sshcommand", None),
    ("core", "pager", None), ("core", "editor", None), ("core", "askpass", None),
    ("core", "gitproxy", None), ("core", "alternaterefscommand", None),
    ("core", "worktree", None), ("sequence", "editor", None), ("diff", "external", None),
    ("diff", "textconv", None), ("diff", "command", None), ("merge", "driver", None),
    ("gpg", "program", None), ("gpg", "defaultkeycommand", None),
    ("credential", "helper", None), ("remote", "uploadpack", None),
    ("remote", "receivepack", None), ("protocol", "allow", None),
    ("uploadpack", "packobjectshook", None), ("difftool", "cmd", None),
    ("difftool", "path", None), ("mergetool", "cmd", None), ("mergetool", "path", None),
    ("trailer", "cmd", None), ("trailer", "command", None), ("man", "cmd", None),
    ("man", "path", None), ("browser", "cmd", None), ("browser", "path", None),
    ("imap", "tunnel", None), ("sendemail", "sendmailcmd", None),
    ("sendemail", "tocmd", None), ("sendemail", "cccmd", None),
    ("sendemail", "smtpserver", _program_path), ("submodule", "update", _bang),
    ("alias", None, _bang), ("pager", None, None), ("filter", None, None),
    ("include", None, None), ("includeif", None, None))


def program_key(key, value):
    """Whether the config `key` (as parse_config spells it) with `value` is a program key."""
    section, _, rest = key.partition(".")
    name = rest.rpartition(".")[2]
    return any(rule_section == section and rule_name in (None, name)
               and (test is None or test(value))
               for rule_section, rule_name, test in _PROGRAM_RULES)


CONFIG_LIMIT = 1 << 20


def check_config_file(path):
    """Check (b) on one config file: each program key and each line it cannot read.

    A missing file has no finding; an empty one has none either (the Claude Code sandbox
    leaves an empty `config.worktree` placeholder, docs/enforcement-live-checks.md Q9)."""
    path = Path(path)
    if not os.path.lexists(path):
        return []
    try:
        entries = parse_config(_read_regular(path, CONFIG_LIMIT))
    except ConfigSyntaxError as error:
        return [f"{path}:{error.line}: a line the parser cannot read ({error.reason})"]
    except IntegrityError as error:
        return [str(error)]
    return [f"{path}:{entry.line}: {entry.key}: makes git run a program or read another file"
            for entry in entries if program_key(entry.key, entry.value)]


def config_files(common):
    """([config file to read], [finding]) of the common directory `common`."""
    common = Path(common)
    files = [common / "config", common / "config.worktree"]
    worktrees = common / "worktrees"
    if not os.path.lexists(worktrees):
        return files, []
    if worktrees.is_symlink() or not worktrees.is_dir():
        return files, [f"{worktrees}: is not a plain directory"]
    try:
        names = sorted(entry.name for entry in os.scandir(worktrees))
    except OSError as error:
        return files, [f"{worktrees}: cannot be listed ({error.strerror})"]
    return files + [worktrees / name / "config.worktree" for name in names], []


def check_config(common, git_dir=None):
    """Check (b): every program key in `<common>/config`, `<common>/config.worktree`, each
    `<common>/worktrees/*/config.worktree` and `<git_dir>/config.worktree`, and every line
    the parser cannot read."""
    files, findings = config_files(common)
    if git_dir is not None and Path(git_dir) / "config.worktree" not in files:
        files.append(Path(git_dir) / "config.worktree")
    for path in files:
        findings.extend(check_config_file(path))
    return findings


def check_git_dir_place(git_dir, common):
    """A finding when the git directory `git_dir` is neither the common directory `common`
    nor `<common>/worktrees/<name>`, both with symlinks resolved: a `gitdir:` file or a
    `commondir` file that redirects git elsewhere."""
    git_dir, common = Path(git_dir).resolve(), Path(common).resolve()
    if git_dir == common or git_dir.parent == common / "worktrees":
        return []
    return [f"{git_dir}: a git directory that is neither the common directory {common} nor "
            f"in its worktrees/ directory"]


def _entry_findings(entry, common, dot=None):
    """The links of the worktree entry `entry` (`<common>/worktrees/<name>`, `common`
    resolved): a plain directory whose `commondir` resolves to `common`, and whose `gitdir`
    file names a file called `.git` that names `entry` back.

    Without `dot`, a prunable entry (its `gitdir` file, or the `.git` file that names, is
    missing) has no back link to judge: git enters an entry only through a `.git` file that
    names it. With `dot`, the `.git` file of a worktree git is about to run in, the entry's
    `gitdir` file must name exactly that file."""
    if entry.is_symlink() or not entry.is_dir():
        return [f"{entry}: a worktree entry that is not a plain directory"]
    findings = []
    commondir = entry / "commondir"
    try:
        named = _resolved(_named(commondir), commondir)
        if named != common:
            findings.append(f"{commondir}: names {named}, not the common directory {common}")
    except IntegrityError as error:
        findings.append(f"{error} (a worktree entry's commondir)")
    gitdir = entry / "gitdir"
    if dot is None and not os.path.lexists(gitdir):
        return findings
    try:
        back = _named(gitdir)
        if back.name != ".git":
            return findings + [f"{gitdir}: names {back}, not a .git file"]
        if (dot is not None and _resolved(back.parent, gitdir)
                != _resolved(Path(dot).parent, dot)):
            return findings + [f"{gitdir}: names {back}, not {dot}"]
    except IntegrityError as error:
        return findings + [f"{error} (a worktree entry's gitdir)"]
    if dot is None and not os.path.lexists(back):
        return findings
    try:
        target = _resolved(_named(back, GITDIR), back)
    except IntegrityError as error:
        return findings + [f"{error}, and {gitdir} names it for {entry}"]
    if target != entry:
        findings.append(f"{back}: names {target}, not the worktree entry {entry} whose "
                        f"gitdir file {gitdir} names it")
    return findings


def check_worktree_links(common):
    """Each registered worktree's links (`_entry_findings`), judged from any checkout of the
    common directory `common`: a subagent's rewritten `commondir`, `gitdir` or `.git` file
    would otherwise point git, run later in that worktree, at a directory it built. A
    `worktrees` path that is not a plain directory is config_files' finding."""
    common = Path(common).resolve()
    worktrees = common / "worktrees"
    if worktrees.is_symlink() or not worktrees.is_dir():
        return []
    try:
        names = sorted(entry.name for entry in os.scandir(worktrees))
    except OSError:
        return []
    findings = []
    for name in names:
        findings.extend(_entry_findings(worktrees / name, common))
    return findings


def check_worktree(path, common):
    """Before a caller runs git in the linked worktree at `path` (#1748): its `.git` file must
    name an entry of `<common>/worktrees/` whose links hold (`_entry_findings`, its `gitdir`
    file naming exactly this `.git`), and what git there reads must pass checks (a) and (b):
    the hooks, `<common>/config`, `<common>/config.worktree` and the entry's
    `config.worktree`. The other entries are not read, so one redirected worktree leaves the
    others to clean. No process, no network."""
    common = Path(common).resolve()
    dot = Path(path) / ".git"
    if dot.is_symlink() or not dot.is_file():
        return [f"{dot}: is not a .git file naming an entry of {common / 'worktrees'}"]
    try:
        entry = _resolved(_named(dot, GITDIR), dot)
    except IntegrityError as error:
        return [str(error)]
    if entry.parent != common / "worktrees":
        return [f"{dot}: names {entry}, not an entry of {common / 'worktrees'}"]
    findings = _entry_findings(entry, common, dot) + check_hooks(common)
    for file in (common / "config", common / "config.worktree", entry / "config.worktree"):
        findings.extend(check_config_file(file))
    return findings


def check_git_directory(start):
    """Checks (a) and (b) for the checkout holding `start`; no process, no network."""
    try:
        git_dir, common = git_dirs(start)
    except IntegrityError as error:
        return [str(error)]
    return (check_git_dir_place(git_dir, common) + check_worktree_links(common)
            + check_hooks(common) + check_config(common, git_dir))


# Check (c). Git runs only after (a) and (b) pass, with --no-replace-objects, and without the
# variables that would point it at another repository or add config.
GIT_TIMEOUT = 30
LS_REMOTE_TIMEOUT = 10
_GIT_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                  "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
                  "GIT_REPLACE_REF_BASE", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
                  "GIT_CONFIG_COUNT")
CONFIG_FILE = ".agents/config.json"
MERGE_HELPER = "scripts/agent_merge.py"
SCRIPTS = "scripts/"
# The code directories whose untracked files are changes (decision 3(c)); `scripts/lib/` is
# under `scripts/`.
CODE_DIRECTORIES = (".agents/policy", ".grok/hooks", "scripts")
LOCAL_SETTINGS = ".claude/settings.local.json"
LOCAL_SETTINGS_KEYS = ("hooks", "disableAllHooks", "sandbox")


def _git(checkout, *args, timeout=GIT_TIMEOUT):
    """The stdout bytes of git `args` in `checkout`; IntegrityError when it fails."""
    env = {key: value for key, value in os.environ.items()
           if key not in _GIT_VARIABLES and not key.startswith(("GIT_CONFIG_KEY_",
                                                                  "GIT_CONFIG_VALUE_"))}
    command = ["git", "--no-replace-objects", "-C", str(checkout), *args]
    try:
        done = subprocess.run(command, capture_output=True, env=env, timeout=timeout,
                              check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise IntegrityError(f"git {' '.join(args)} did not run: {error}") from error
    if done.returncode != 0:
        reason = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise IntegrityError(f"git {' '.join(args)} failed in {checkout}: "
                             f"{reason[-1] if reason else 'exit ' + str(done.returncode)}")
    return done.stdout


def _guard(checkout):
    findings = check_git_directory(checkout)
    if findings:
        raise IntegrityError("; ".join(findings))


def expected_commit(checkout, branch, timeout=LS_REMOTE_TIMEOUT):
    """E: the SHA `git ls-remote origin refs/heads/<branch>` prints, run in `checkout` only
    after (a) and (b) pass. RemoteUnavailable when ls-remote fails or times out (offline);
    IntegrityError on a finding of (a) or (b) or no such branch; the stop check and the merge
    gate decide what that means for them."""
    _guard(checkout)
    ref = f"refs/heads/{branch}"
    try:
        output = _git(checkout, "ls-remote", "origin", ref, timeout=timeout)
    except IntegrityError as error:
        raise RemoteUnavailable(str(error)) from error
    output = output.decode("utf-8")
    shas = [line.split("\t")[0] for line in output.splitlines() if line.endswith("\t" + ref)]
    if len(shas) != 1:
        raise IntegrityError(f"origin has no single {ref} (ls-remote printed {output!r})")
    return shas[0]


def _show(checkout, expected, path):
    """The blob at `<expected>:<path>`, or None when E has no such path."""
    tree = _git(checkout, "ls-tree", "-z", "--full-tree", expected, "--", path)
    if not tree:
        return None
    return _git(checkout, "cat-file", "blob", f"{expected}:{path}")


def _tuple_value(node, names):
    if isinstance(node, ast.Tuple) and all(
            isinstance(item, ast.Constant) and isinstance(item.value, str)
            for item in node.elts):
        return tuple(item.value for item in node.elts)
    if isinstance(node, ast.Name) and node.id in names:
        return names[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _tuple_value(node.left, names) + _tuple_value(node.right, names)
    raise IntegrityError(f"{MERGE_HELPER}: DEFAULT_PROTECTED_PATHS is not a tuple of strings")


def _default_protected(checkout, expected):
    """The merge helper's DEFAULT_PROTECTED_PATHS at E, read from its source (never run)."""
    blob = _show(checkout, expected, MERGE_HELPER)
    if blob is None:
        raise IntegrityError(f"{expected} has no protected_paths and no {MERGE_HELPER}")
    names = {}
    for node in ast.parse(blob, MERGE_HELPER).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id.endswith("PROTECTED_PATHS")
                and not node.targets[0].id.startswith("EARLIER")):
            names[node.targets[0].id] = _tuple_value(node.value, names)
    if "DEFAULT_PROTECTED_PATHS" not in names:
        raise IntegrityError(f"{MERGE_HELPER} at {expected} has no DEFAULT_PROTECTED_PATHS")
    return names["DEFAULT_PROTECTED_PATHS"]


def _unique_keys(pairs):
    """The merge helper's unique_keys: a JSON object whose key is given twice refuses."""
    keys = [key for key, _ in pairs]
    twice = sorted({key for key in keys if keys.count(key) > 1})
    if twice:
        raise ValueError(f"duplicate key(s) {', '.join(twice)}")
    return dict(pairs)


def _no_constant(name):
    raise ValueError(f"{name} is not JSON")


def protected_entries(checkout, expected):
    """P's entries: `protected_paths` of `.agents/config.json` at E, `./` stripped, or the
    merge helper's default at E when it has none. What the merge helper refuses raises: a
    config that is not a JSON object, a key given twice, a NaN or Infinity constant, and a
    protected_paths value or entry that can never match (an empty or blank one included)."""
    blob = _show(checkout, expected, CONFIG_FILE)
    config = {}
    if blob is not None:
        try:
            config = json.loads(blob, object_pairs_hook=_unique_keys,
                                parse_constant=_no_constant)
        except ValueError as error:
            raise IntegrityError(f"{CONFIG_FILE} at {expected} is not JSON: {error}") from error
        if not isinstance(config, dict):
            raise IntegrityError(f"{CONFIG_FILE} at {expected} is not a JSON object")
    entries = config.get("protected_paths")
    if entries is None:
        return list(_default_protected(checkout, expected))
    if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
        raise IntegrityError(f"{CONFIG_FILE} at {expected}: protected_paths is not a list of "
                             f"path strings: {entries!r}")
    normalised = []
    for entry in entries:
        while entry.startswith("./"):
            entry = entry[2:]
        # The merge helper's protected_entry_problem: an entry that can never match refuses.
        if not entry.strip() or entry.startswith("/") or any(
                part in ("", ".", "..") for part in entry.removesuffix("/").split("/")):
            raise IntegrityError(f"{CONFIG_FILE} at {expected}: protected_paths entry "
                                 f"{entry!r} can never match a path")
        normalised.append(entry)
    return normalised


def is_protected(path, entry):
    """The merge helper's match: a directory entry by prefix, a file entry by name."""
    if entry.endswith("/"):
        return path.startswith(entry)
    return path == entry or path.endswith("/" + entry)


def _tree(checkout, expected):
    """{path: (mode, object id)} of every file in E's tree."""
    tree = {}
    for item in _git(checkout, "ls-tree", "-r", "-z", "--full-tree", expected).split(b"\0"):
        if not item:
            continue
        meta, _, path = item.partition(b"\t")
        mode, _, object_id = meta.decode("ascii").split(" ")
        tree[path.decode("utf-8", "surrogateescape")] = (mode, object_id)
    return tree


def _object_id(content, length):
    """The blob id of `content` in a repository whose ids have `length` hex digits."""
    algorithm = hashlib.sha256 if length == 64 else hashlib.sha1
    return algorithm(b"blob %d\0" % len(content) + content).hexdigest()


def _tracked_findings(root, tree, entries):
    """(findings, the protected paths whose files equal their blob at E)."""
    findings, passed = [], set()
    for path, (mode, object_id) in sorted(tree.items()):
        if mode == "160000" or not (path.startswith(SCRIPTS) or any(
                is_protected(path, entry) for entry in entries)):
            continue
        file = root / path
        try:
            if mode == "120000":
                if not file.is_symlink():
                    raise IntegrityError(f"{path}: is not the link E has")
                content = os.fsencode(os.readlink(file))
            else:
                content = _read_regular(file)
        except (IntegrityError, OSError) as error:
            findings.append(f"{file}: a protected file that differs from E ({error})")
            continue
        if _object_id(content, len(object_id)) != object_id:
            findings.append(f"{file}: a protected file that differs from its blob at E")
        else:
            passed.add(path)
    return findings, passed


# `<module>.<tag>[.opt-<n>].pyc` with the checker's own cache tag, as CPython names the files
# of `__pycache__` (template ADR 0075); none passes when the interpreter has no cache tag.
_ORPHAN_CACHE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\."
                           + re.escape(sys.implementation.cache_tag or "\0")
                           + r"(?:\.opt-[0-9]+)?\.pyc")


def _orphan_cache(root, parts):
    """True when `parts` names a `__pycache__` file of the checker's own tag whose source does
    not exist and whose header is timestamp-based (flags 0): Python never imports it without
    its source (PEP 3147), and a restored source would compare it, unlike an unchecked hash."""
    orphan = _ORPHAN_CACHE.fullmatch(parts[-1])
    if (len(parts) < 2 or parts[-2] != "__pycache__" or not orphan
            or os.path.lexists(root.joinpath(*parts[:-2], orphan.group(1) + ".py"))):
        return False
    data = _read_regular(root.joinpath(*parts))
    return len(data) >= 16 and data[4:8] == b"\0\0\0\0"


def _cache_finding(root, path, passed):
    """None when the untracked `path` is a `__pycache__` file decision 3(c) accepts, else why
    not. A header Python would not load for the verified source passes; otherwise the code
    object must equal the one compiled from it (marshal reads the file: no code runs)."""
    parts = path.split("/")
    if _orphan_cache(root, parts):
        return None
    tag = sys.implementation.cache_tag
    suffix = f".{tag}.pyc"
    if len(parts) < 2 or parts[-2] != "__pycache__" or not parts[-1].endswith(suffix):
        return "an untracked file under a code directory"
    source = "/".join(parts[:-2] + [parts[-1][:-len(suffix)] + ".py"])
    if source not in passed:
        return f"a compiled cache whose source {source} is not a verified tracked file"
    data = _read_regular(root / path)
    source_bytes = _read_regular(root / source)
    if len(data) < 16 or data[:4] != importlib.util.MAGIC_NUMBER:
        return "a compiled cache whose header Python does not write"
    flags = int.from_bytes(data[4:8], "little")
    if flags & ~0b11:
        return "a compiled cache with unknown flags"
    if not flags & 0b1:
        status = os.stat(root / source)
        if (int.from_bytes(data[8:12], "little") != int(status.st_mtime) & 0xFFFFFFFF
                or int.from_bytes(data[12:16], "little") != status.st_size & 0xFFFFFFFF):
            return None
    elif flags & 0b10 and data[8:16] != importlib.util.source_hash(source_bytes):
        return None
    try:
        code = marshal.loads(data[16:])
    except (EOFError, ValueError, TypeError) as error:
        return f"a compiled cache that does not hold code ({error})"
    fresh = compile(source_bytes, str(root / source), "exec", dont_inherit=True, optimize=0)
    return None if code == fresh else "a compiled cache that differs from its verified source"


def _untracked_findings(root, tree, passed):
    findings = []
    for top in CODE_DIRECTORIES:
        if not os.path.isdir(root / top):
            continue
        errors = []
        for directory, dirnames, filenames in os.walk(root / top, onerror=errors.append):
            for name in sorted(dirnames + filenames):
                full = Path(directory) / name
                path = full.relative_to(root).as_posix()
                if name in dirnames and not full.is_symlink():
                    continue
                if path in tree:
                    continue
                try:
                    reason = (_cache_finding(root, path, passed) if not full.is_symlink()
                              else "an untracked link under a code directory")
                except (IntegrityError, OSError, SyntaxError, ValueError) as error:
                    reason = f"an untracked file that cannot be checked ({error})"
                if reason:
                    findings.append(f"{full}: {reason}")
        findings.extend(f"{error.filename}: cannot be listed ({error.strerror})"
                        for error in errors)
    return findings


def _settings_findings(root):
    path = root / LOCAL_SETTINGS
    if not os.path.lexists(path):
        return []
    try:
        settings = json.loads(_read_regular(path, CONFIG_LIMIT))
    except IntegrityError as error:
        return [str(error)]
    except ValueError as error:
        return [f"{path}: is not JSON ({error})"]
    if not isinstance(settings, dict):
        return [f"{path}: is not a JSON object"]
    return [f"{path}: holds the {key} key" for key in LOCAL_SETTINGS_KEYS if key in settings]


def check_protected(checkout, expected):
    """Check (c) on the main checkout `checkout` against the expected commit `expected` (E).

    Runs (a) and (b) first and returns their findings without starting git. Then: HEAD must be
    E, else one finding naming both SHAs and no file comparison; every tracked file under P
    (protected_paths at E, or the default, plus every tracked file under `scripts/`) hashes to
    its blob at E; each untracked file under the code directories is a finding except a
    `__pycache__` `.pyc` that `_cache_finding` accepts; `.claude/settings.local.json` holds no
    `hooks`, `disableAllHooks` or `sandbox` key."""
    root = Path(checkout).resolve()
    findings = check_git_directory(root)
    if findings:
        return findings
    try:
        head = _git(root, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
        if head != expected:
            return [f"{root}: HEAD is {head}, not the expected commit {expected}"]
        tree = _tree(root, expected)
        entries = protected_entries(root, expected)
    except (IntegrityError, SyntaxError, UnicodeDecodeError) as error:
        return [f"{root}: {error}"]
    findings, passed = _tracked_findings(root, tree, entries)
    findings.extend(_untracked_findings(root, tree, passed))
    findings.extend(_settings_findings(root))
    return findings


# Check (d). The launch record lives under the git common directory (scripts/agent_launch.py),
# the session records in the main checkout (session_records.py).
LAUNCH_RECORD = "agents/launches.jsonl"
SESSION_RECORDS = ".agents/state/agent_records.jsonl"
RECORDS_LIMIT = 64 << 20


def _time(value):
    """The zone-aware datetime of the ISO 8601 string `value`; ValueError without a zone."""
    when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if when.tzinfo is None:
        raise ValueError(f"the time {value} names no zone")
    return when


def _since(since):
    """`since` (None, a zone-aware datetime, or an ISO 8601 string with a zone) as a datetime
    or None; IntegrityError for a time without a zone or one that cannot be read."""
    if since is None:
        return None
    try:
        if isinstance(since, datetime):
            if since.tzinfo is None:
                raise ValueError(f"the time {since.isoformat()} names no zone")
            return since
        return _time(since)
    except (ValueError, TypeError, AttributeError) as error:
        raise IntegrityError(f"since {since!r} is not a time with a zone ({error})") from error


def _rows(path, findings, since=None):
    """[(line number, object, time)] of the JSONL file at `path`, without the rows whose time
    is before `since`; a missing file has none, and each line that is not a JSON object with a
    readable `time` is a finding, whatever `since` is."""
    if not os.path.lexists(path):
        return []
    try:
        lines = _read_regular(path, RECORDS_LIMIT).decode("utf-8", "replace").splitlines()
    except IntegrityError as error:
        findings.append(str(error))
        return []
    rows = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            when = _time(row["time"])
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            findings.append(f"{path}:{number}: a record line that cannot be read ({error!r})")
            continue
        if since is None or when >= since:
            rows.append((number, row, when))
    return rows


def _subagent_runs(rows):
    """[(agent id, role, start, end or None)] of each Claude Code subagent run: from its
    SubagentStart record to its first stop that ended it (outcome "stopped") or the Lead's
    `lead_stop` record; a blocked stop keeps it running."""
    runs = []
    for _, row, when in rows:
        if (row.get("record") == "session" and row.get("event") == "start"
                and row.get("runtime") == "claude" and row.get("agent_id")):
            ends = [later for _, other, later in rows
                    if other.get("agent_id") == row["agent_id"] and later >= when
                    and (other.get("record") == "lead_stop"
                         or (other.get("record") == "session" and other.get("event") == "stop"
                             and other.get("outcome") == "stopped"))]
            runs.append((row["agent_id"], row.get("agent_type"), when, min(ends, default=None)))
    return runs


def check_role_starts(launches, records, since=None):
    """Check (d), under a Claude Code Lead: each entry of the launch record `launches` whose
    time falls after the SubagentStart record of a subagent still running then (session
    records `records`). Detection only: both files are as forgeable as template ADR 0014's
    records. A subagent with no recorded end (a turn cap or a stop the Lead did not record,
    docs/enforcement-live-checks.md Q7) counts as running. Rows of either file whose time is
    before `since` (a zone-aware datetime or ISO 8601 string; the stop check passes the
    sprint's start) are ignored, so such a subagent stops counting at the next sprint; a
    `since` without a zone raises IntegrityError. A file over RECORDS_LIMIT bytes is one
    finding and none of its rows is read, whatever `since` is."""
    since = _since(since)
    findings = []
    runs = _subagent_runs(_rows(records, findings, since))
    for number, row, when in _rows(launches, findings, since):
        for agent_id, role, started, ended in runs:
            if started < when and (ended is None or when <= ended):
                findings.append(
                    f"{launches}:{number}: launch {row.get('id')} ({row.get('role')}) at "
                    f"{row['time']} falls after the SubagentStart of the running subagent "
                    f"{agent_id} ({role}) at {started.isoformat()}")
    return findings
