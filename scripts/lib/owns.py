"""Ticket ownership: the one reader of a ticket's `**Owns**:` line (template ADR 0064, #964).

Each ticket issue carries exactly one `**Owns**:` line in its `## Plan note` section
(`agile-workflow` Section 2, Ticket ownership states the format): a comma-separated list of
backticked repository-relative paths, each a file, a directory with a trailing `/`, or a glob
in the `pr_size_exclude` dialect, with an optional scope in parentheses after a path. The
scope is read whole: its parentheses nest and a code span in it may hold `(` or `)`, while an
unclosed parenthesis or backtick is an error that names the item (#1633):

    ## Plan note
    - **Owns**: `scripts/tool.py`, `docs/guide/`, `tests/test_*.py`, `scripts/shared.py` (parser)

The API, stable for the scripts that import it (`scripts/sprint_issues.py`, which keeps these
names importable, `scripts/sprint_sync.py`, `scripts/sprint_preflight.py`, and PR Hygiene,
`scripts/pr_checks.py`):

- `owns_problem(body)`: why the ticket has no well-formed line, as a phrase, or None.
- `own_items(body)`: the items of a well-formed line, each `{"path", "scope", "raw"}`; `[]`
  when `owns_problem` names a problem.
- `parse_own_items(text)`: `(items, None)` or `(None, error)` for the value of one line.
- `items_overlap(left, right)`: whether two items overlap (the planning and dispatch checks).
- `owns_path(items, path)`: whether a changed file is inside the ownership: it is an item's
  file, lies under an item's directory, or matches an item's glob. A scoped entry owns its
  path. A directory needs its trailing `/` (#819).
- `outside(items, paths)`: the paths no item owns, in order, without the generated mirrors
  (`GENERATED_MIRRORS`), which a ticket never lists and its PR still changes. Test files are
  not exempt (template ADR 0064, Decision 1).

Two more `## Plan note` lines feed the Owns trace (`scripts/owns_trace.py`, #1580), read the
same way:

- `plan_values(body)`: the backticked literals or identifiers on the `**Values**:` lines,
  the values the ticket changes, in order and once each; None when the note has no such line.
- `trace_dispositions(body)`: `{"path", "reason"}` for each backticked path a `**Trace**:`
  line names before its reason (`` - **Trace**: `a.py`, `docs/`: reads only the help ``);
  `reason` is None when the line gives none. A path, directory or glob disposes of the trace
  candidates it would own.

Lines inside a fenced code block or HTML are skipped, read with `strict_lines` of
`scripts/lib/fences.py`, which skips every line it is unsure of (#1505). A glob is matched by `glob_match` of `scripts/agent_merge.py`,
imported when the first glob is met.
"""
import re

from .acceptance import HEADING
from .fences import strict_lines

SECTION = "Plan note"
OWNS_LINE = re.compile(r"^\s*-?\s*\*\*Owns\*\*:(.*)$")
# The backticked path an item opens with; `_read_item` reads the scope after it (#1633).
OWN_ITEM = re.compile(r"`([^`]*)`")
VALUES_LINE = re.compile(r"^\s*-?\s*\*\*Values\*\*:(.*)$")
TRACE_LINE = re.compile(r"^\s*-?\s*\*\*Trace\*\*:(.*)$")
BACKTICKED = re.compile(r"`([^`]+)`")
# Between the paths a `**Trace**:` line names, then the separator before its reason.
TRACE_JOINER = re.compile(r"[\s,]*(?:and\s+)?")
TRACE_SEPARATOR = re.compile(r"\s*(?::|-|—|–)\s*(.*)$")
# An unbackticked path left outside the items of an `**Owns**:` line.
BARE_PATH = re.compile(r"(?:^|[\s,;])(?:[\w.-]+/)+[\w.-]+")
# Generated mirrors must not appear on the line; edit sources instead (template ADR 0064).
GENERATED_MIRRORS = (".claude/skills/", ".grok/agents/")


def normalize_own_path(path):
    """A repository-relative path as the overlap rules read it."""
    path = path.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    if path.startswith("/"):
        raise ValueError("an absolute path")
    return path


def is_generated_mirror(path):
    """Whether `path` is a generated mirror (template ADR 0064)."""
    normalized = normalize_own_path(path)
    for mirror in GENERATED_MIRRORS:
        if normalized == mirror.rstrip("/") or normalized.startswith(mirror):
            return True
    return False


def _glob_match(path, pattern):
    from agent_merge import glob_match
    return glob_match(path, pattern)


def _is_glob(path):
    return "*" in path or "?" in path


def items_overlap(left, right):
    """Whether two ownership items overlap (template ADR 0064)."""
    p1, p2 = left["path"], right["path"]
    if p1 == p2:
        return True
    if p1.endswith("/"):
        if p2.startswith(p1) or (not p2.endswith("/") and p2 + "/" == p1):
            return True
    if p2.endswith("/"):
        if p1.startswith(p2) or (not p1.endswith("/") and p1 + "/" == p2):
            return True
    # Directory prefix containment requires a trailing `/` on the directory item (#819).
    if _is_glob(p1):
        if _glob_match(p2.rstrip("/"), p1):
            return True
    if _is_glob(p2):
        if _glob_match(p1.rstrip("/"), p2):
            return True
    return False


def _scope_end(text, start, path):
    """The index after the scope whose `(` is at `start`: parentheses nest and a code span
    is read whole, so a `(` or `)` inside one does not count (#1633). Raises ValueError."""
    depth = 0
    index = start
    while index < len(text):
        char = text[index]
        if char == "`":
            close = text.find("`", index + 1)
            if close < 0:
                raise ValueError(f"the scope of `{path}` has a backtick left open")
            index = close + 1
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    raise ValueError(f"the scope of `{path}` has an unclosed parenthesis")


def _read_item(text, start):
    """`(path, scope, raw, end)` for the item whose backtick is at `start`, its scope read
    whole; raises ValueError naming the item and the problem."""
    match = OWN_ITEM.match(text, start)
    if not match:
        raise ValueError(f"the backtick before `{text[start + 1:].strip()}` is left open")
    path, end, scope = match.group(1), match.end(), None
    after = end + len(text[end:]) - len(text[end:].lstrip())
    if text[after:after + 1] == "(":
        scope_end = _scope_end(text, after, path)
        scope = text[after + 1:scope_end - 1].strip() or None
        end = scope_end
    return path, scope, text[start:end], end


def _scan_items(text):
    """`(items, leftover)` of an `**Owns**:` value: each `(path, scope, raw)` and the text
    between them. Raises ValueError for a `)` the leftover never opened."""
    items, leftover, depth, index = [], [], 0, 0
    while True:
        tick = text.find("`", index)
        segment = text[index:] if tick < 0 else text[index:tick]
        for char in segment:
            if char == "(":
                depth += 1
            elif char == ")" and depth:
                depth -= 1
            elif char == ")":
                after = f"after `{items[-1][0]}`" if items else "before the first path"
                raise ValueError(f"a `)` {after} closes no parenthesis")
        leftover.append(segment)
        if tick < 0:
            return items, " ".join(leftover)
        path, scope, raw, index = _read_item(text, tick)
        items.append((path, scope, raw))


def parse_own_items(text):
    """The ownership items of one `**Owns**:` line value, or an error string."""
    try:
        scanned, leftover = _scan_items(text)
    except ValueError as error:
        return None, str(error)
    items = []
    for raw_path, scope, raw in scanned:
        try:
            path = normalize_own_path(raw_path)
        except ValueError:
            return None, f"`{raw_path}` is not a repository-relative path"
        if not path or path in (".", ".."):
            return None, f"`{raw_path}` is not a repository-relative path"
        if is_generated_mirror(path):
            return None, (f"`{path}` is a generated mirror ({', '.join(GENERATED_MIRRORS)}): "
                          "edit the source under `.agents/skills/` or `.claude/agents/` instead")
        items.append({"path": path, "scope": scope, "raw": raw})
    if not items:
        return None, "the line lists no backticked paths"
    if BARE_PATH.search(leftover):
        return None, "every owned path must be backticked"
    return items, None


def _plan_note_matches(body, pattern):
    """Each `pattern` match in `## Plan note`, outside code fences; None without the section."""
    matches = None
    in_plan = False
    for line in strict_lines(body or ""):
        match = HEADING.match(line)
        if match and len(match.group(1)) == 2:
            in_plan = match.group(2).strip() == SECTION
            if in_plan and matches is None:
                matches = []
            continue
        if match and len(match.group(1)) <= 2 and in_plan:
            break
        if in_plan:
            found = pattern.match(line)
            if found:
                matches.append(found)
    return matches


def _plan_note_owns_matches(body):
    """Each `**Owns**:` match in `## Plan note`, outside code fences; None without the section."""
    return _plan_note_matches(body, OWNS_LINE)


def plan_values(body):
    """The values on the `**Values**:` lines of `## Plan note`, in order and once each; None
    when the note has no such line (see the module docstring)."""
    matches = _plan_note_matches(body, VALUES_LINE)
    if not matches:
        return None
    values = []
    for match in matches:
        for value in BACKTICKED.findall(match.group(1)):
            if value.strip() and value not in values:
                values.append(value)
    return values


def _trace_parts(text):
    """`(paths, reason)` of a `**Trace**:` value that names its paths, each with an optional
    scope read as on the Owns line, before a separator; None for any other value."""
    index = len(text) - len(text.lstrip())
    paths = []
    while text[index:index + 1] == "`":
        try:
            path, _, _, index = _read_item(text, index)
        except ValueError:
            return None
        paths.append(path)
        index = TRACE_JOINER.match(text, index).end()
    separator = TRACE_SEPARATOR.match(text, index)
    if not paths or not separator:
        return None
    return paths, separator.group(1).strip()


def trace_dispositions(body):
    """`{"path", "reason"}` for each path the `**Trace**:` lines of `## Plan note` name; the
    reason is None when its line gives none (see the module docstring)."""
    found = []
    for match in _plan_note_matches(body, TRACE_LINE) or ():
        text = match.group(1)
        parts = _trace_parts(text)
        paths, reason = parts if parts else (BACKTICKED.findall(text), "")
        for path in paths:
            try:
                path = normalize_own_path(path)
            except ValueError:
                continue
            if path:
                found.append({"path": path, "reason": reason or None})
    return found


def owns_problem(body):
    """The problem of the ticket's `**Owns**:` line in `## Plan note`, or None when well-formed."""
    owns_lines = _plan_note_owns_matches(body)
    if owns_lines is None:
        return "it has no `## Plan note` section with a `**Owns**:` line outside a code fence"
    if not owns_lines:
        return ("it has no well-formed `**Owns**:` line in `## Plan note` "
                "(template ADR 0064)")
    if len(owns_lines) > 1:
        return "it has more than one `**Owns**:` line in `## Plan note`"
    items, error = parse_own_items(owns_lines[0].group(1))
    if error:
        return f"its `**Owns**:` line is malformed: {error}"
    return None


def own_items(body):
    """The parsed ownership items when `owns_problem` is None; else []."""
    if owns_problem(body):
        return []
    items, _ = parse_own_items(_plan_note_owns_matches(body)[0].group(1))
    return items or []


def owns_path(items, path):
    """Whether one of `items` owns the changed file `path` (see the module docstring)."""
    for item in items:
        owned = item["path"]
        if owned == path or (owned.endswith("/") and path.startswith(owned)):
            return True
        if _is_glob(owned) and _glob_match(path, owned):
            return True
    return False


def outside(items, paths):
    """The `paths` that none of `items` owns, in order, generated mirrors left out."""
    return [path for path in paths
            if not is_generated_mirror(path) and not owns_path(items, path)]
