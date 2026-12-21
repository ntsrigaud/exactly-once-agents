"""Fenced code: the one fence reader of every PR, issue and comment body reader (#1505).

The closed-ticket reader (`closing.py`), the acceptance-criteria reader (`acceptance.py`),
`owns.py`, `verdicts.py`, and `scripts/sprint_issues.py` (with the preflight that imports it)
all skip fenced code through this module, so no check reads a line another skips unless it
reads strictly on purpose (`strict_lines`).

The API, stable for the scripts that import it:

- `unfenced_lines(body)`: the lines of `body`, in order, without the fenced code the reader is
  sure of. Only code GitHub shows as code is skipped; everything the reader is unsure of is read
  as text, a little more than GitHub reads, never less (#1337 as amended):
  - a line ends only at LF, CR or CRLF, as in CommonMark (`str.splitlines` also breaks at form
    feed, U+2028 and others, where GitHub shows one line);
  - a fence is skipped only when CommonMark accepts its opener at the margin, indented by at
    most one space (so it sits in no list item, whose text is indented two or more), and a
    matching fence closes it; an unclosed fence is read (GitHub shows it as code up to the end
    of its container, which the reader cannot place for sure);
  - a backtick fence with a backtick in its info string is no fence (CommonMark 4.5);
  - from a fence indented two or three spaces, or a line that may start an HTML block, on, no
    fence is skipped: either may change where GitHub's fences open and close.
- `strict_lines(body)`: the lines of `body` without every line `unfenced_lines` is unsure of,
  for the readers where reading a line GitHub hides is the unsafe direction: a `MET` answer in
  `verdicts.py` and the Owns line in `owns.py` (fail closed; its docstring states the rules).
"""
import re

# CommonMark ends a line only at LF, CR or CRLF.
LINE_END = re.compile(r"\r\n|\r|\n")
# A fence opener (CommonMark 4.5): up to three spaces, three or more backticks or tildes, and an
# info string, which holds no backtick after a backtick fence; its closer is the same character,
# at least as many, and nothing but spaces after them.
FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
# What may stand before a block's own text on a line: indentation, `>`, list markers.
CONTAINER = re.compile(r"^(?:[ \t]*(?:>|[-+*](?=[ \t]|$)|\d{1,9}[.)](?=[ \t]|$)))*[ \t]*")
# HTML blocks that run past a blank line (CommonMark 4.6, kinds 1 to 5), with their end marks.
HTML_RAW = tuple(
    (re.compile(start, re.IGNORECASE), re.compile(end, re.IGNORECASE)) for start, end in (
        (r"<(?:pre|script|style|textarea)(?:[\s>]|$)", r"</(?:pre|script|style|textarea)>"),
        (r"<!--", r"-->"), (r"<\?", r"\?>"), (r"<!\[CDATA\[", r"\]\]>"), (r"<![A-Za-z]", r">")))


def _closer(lines, start, fence):
    """The index of the line that closes `fence`, opened on line `start`, or None."""
    closer = re.compile(rf" {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*")
    return next((at for at in range(start + 1, len(lines)) if closer.fullmatch(lines[at])), None)


def unfenced_lines(body):
    """The lines of `body` without the fenced code the reader is sure of (module docstring)."""
    lines, out = LINE_END.split(body or ""), []
    fences, raw_end, at = True, None, 0
    while at < len(lines):
        line = lines[at]
        opener = FENCE.match(line) if raw_end is None else None
        if opener and opener.group(2)[0] == "`" and "`" in opener.group(3):
            opener = None
        if opener and fences and len(opener.group(1)) < 2:
            end = _closer(lines, at, opener.group(2))
            if end is not None:
                at = end + 1
                continue
        elif opener:
            fences = False
        content = line[CONTAINER.match(line).end():]
        if raw_end is None and content.startswith("<"):
            fences = False
            raw_end = next((end for start, end in HTML_RAW if start.match(content)
                            and not end.search(content, 1)), None)
        elif raw_end is not None and raw_end.search(line):
            raw_end = None
        out.append(line)
        at += 1
    return out


BLANK = "blank"  # An HTML block (CommonMark 4.6, kinds 6 and 7) ends at a blank line.


def _fence_end(lines, start, prefix, fence):
    """The last line of the fence `fence` opened on line `start` after `prefix`, read strictly.

    Its closer only when the reader is sure of it: the opener stands after spaces alone, at most
    three, and no line before the closer is indented less than the opener, so no list item
    around it may end first. Else the last line of the body.
    """
    last = len(lines) - 1
    if prefix.strip(" ") or len(prefix) > 3:
        return last
    closer = re.compile(rf" {{{len(prefix)},3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*")
    for at in range(start + 1, len(lines)):
        if closer.fullmatch(lines[at]):
            return at
        if lines[at].strip() and len(lines[at]) - len(lines[at].lstrip(" ")) < len(prefix):
            return last
    return last


def _in_comment(line, inside):
    """Whether an HTML comment is open after `line`, given whether one was open before it."""
    at = 0
    while True:
        at = line.find("-->" if inside else "<!--", at)
        if at < 0:
            return inside
        at, inside = at + (3 if inside else 4), not inside


def strict_lines(body):
    """The lines of `body` outside every fence and HTML the reader may see (fail closed).

    For a reader where reading a hidden line is the unsafe direction (a `MET` answer, the Owns
    line), every line `unfenced_lines` is unsure of is skipped:
    - a fence opener, at any indent or in any container, skips to its closer when the reader is
      sure of it (`_fence_end`), else to the end of the body;
    - a line that may open an HTML block skips to the block's end mark (kinds 1 to 5), or to the
      next blank line (kinds 6 and 7);
    - an HTML comment skips to its `-->`, wherever on a line it opens and whatever it holds.
    """
    lines, out, at = LINE_END.split(body or ""), [], 0
    comment, block = False, None
    while at < len(lines):
        line = lines[at]
        at += 1
        if comment:
            comment = _in_comment(line, True)
            continue
        if block is not None:
            if (not line.strip()) if block is BLANK else block.search(line):
                block = None
            comment = _in_comment(line, False)
            continue
        prefix = line[:CONTAINER.match(line).end()]
        content = line[len(prefix):]
        opener = FENCE.match(content)
        if opener:
            at = _fence_end(lines, at - 1, prefix, opener.group(2)) + 1
            continue
        comment = _in_comment(line, False)
        if content.startswith("<!--"):  # The comment reading above ends it.
            continue
        if content.startswith("<"):
            block = next((end for begin, end in HTML_RAW if begin.match(content)), BLANK)
            if block is not BLANK and block.search(content, 1):
                block = None
            continue
        if not comment:
            out.append(line)
    return out
