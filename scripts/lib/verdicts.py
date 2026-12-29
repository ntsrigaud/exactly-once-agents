r"""Review verdicts: the one reader of a Reviewer's verdict lines and criterion table (#1158).

`scripts/agent_merge.py` and `scripts/flow_metrics.py` both read verdicts through this module,
so the CHANGES rounds the flow metrics report are the rounds the merge helper enforced.

The API, stable for the scripts that import it:

- `parse(body)`: the `Verdict(word, head)` of a comment or review body, or None when no line
  starts with `REVIEW-VERDICT:`. `word` is the first word after it (`APPROVE`, `CHANGES`, or any
  other word); `head` is the SHA of the first `REVIEWED-HEAD:` line, or None without one. The
  patterns are the policy hook's (`.agents/policy/policy.py`; a test keeps them identical), so
  what is read here is what the hook records (template ADR 0014).
- `approves(verdict)`: True only for `APPROVE` with a head. A word other than `APPROVE` or
  `CHANGES` (`REVIEW-VERDICT: MAYBE`) is still a verdict: it never approves, so as the newest
  verdict it blocks a merge, and it is no CHANGES round.
- `distinct(posts)`: each post of `(time, kind, body)`, oldest first, whose body carries a
  verdict, as `(time, kind, verdict)`. The same post made both as a comment (`COMMENT`) and as
  a PR review (`REVIEW`) counts once: a post pairs with one earlier unpaired post of the other
  kind whose body is the same once normalised (`\r\n` read as `\n`, trailing whitespace dropped
  from each line, leading and trailing blank lines dropped), and the earlier one stays. Any
  other difference, other findings or another spelling of the head, keeps two posts and two
  rounds, so pairing never counts fewer rounds than two distinct posts. Two comments, or two
  reviews, never pair: a re-review of the same head is a round of its own. A verdict without a
  head pairs with nothing.
- `changes_rounds(posts)`: the `CHANGES` verdicts among `distinct(posts)`, less each body-only
  round (#1790): a `CHANGES` that carries the line `REVIEW-SCOPE: body` (on a line
  `fences.strict_lines` keeps) and whose next verdict among them names the same
  `REVIEWED-HEAD` (one SHA a prefix of the other). The same head is the proof that the round
  changed no code; a marked `CHANGES` followed by a verdict on another head, by a verdict
  without a head, or by none, counts.
- `table_rows(body)`: the `Row(id, result, evidence)` of each `AC<n>` or `STORY` row of the
  Reviewer's strict table (#1771), in order. The table is the header row
  `| Criterion | Result | Evidence |`, its delimiter row (`|---|---|---|`, colons allowed), and
  the rows right below it, up to the first line that is no row. Every line of it starts at most
  three spaces in with `|` and ends with `|`; a `|` written `\|` stays in its cell, as `|`. A
  row counts with exactly three cells, the id (`AC<n>` or `STORY`) and the result (`MET`,
  `PARTIAL` or `NOT MET`) as written, and `evidence` is the third cell, stripped, `""` when it
  is empty, `-`, or holds only HTML comments, as GitHub shows it empty. Every line of the table must be one `fences.strict_lines` keeps, so a table
  or row GitHub hides or shows as code gives no row.
- `table_answers(body)`: each `AC<n>` or `STORY` the Reviewer's verdict answers, with every
  answer it gives: the `MET` answers first, then the `NOT MET` and `PARTIAL` ones. It reads the
  rows of `table_rows` and the plain `AC<n>: <answer>` lines that verdicts posted before the
  table carry (#1165, #1335). A `MET` answer is read through `fences.strict_lines`, so one
  GitHub hides or shows as code never counts; a `NOT MET` or `PARTIAL` answer, a table row
  (`| AC1 | NOT MET | ... |`, with or without the header or its outer pipes, with any text
  after the answer in its cell) or a plain line, through the wider `fences.unfenced_lines`, so
  one GitHub may show still refuses (#1505, #1926).
"""
import re
from collections import namedtuple

from .fences import LINE_END, strict_lines, unfenced_lines

# Same patterns as .agents/policy/policy.py (a test keeps them identical).
VERDICT = re.compile(r"^REVIEW-VERDICT:\s*(\w+)", re.MULTILINE)
REVIEWED_HEAD = re.compile(r"^REVIEWED-HEAD:\s*([0-9a-f]{7,40})\b", re.MULTILINE)
# One line of the Reviewer's table, `AC<n>: <answer>` or `STORY: <answer>`, optionally a list
# item and followed by ` - <evidence>` or ` (<evidence>)` (#1335); `agent-delivery` Section 3 is
# the format's one home (a test reads its sample lines with this pattern). A `MET` answer counts
# only at most three spaces in: four, or a tab, start a Markdown code block, so an indented `MET`
# answers nothing. A `NOT MET` or `PARTIAL` line counts at any indent (SHORT_LINE), so an
# indented one still refuses.
TABLE_LINE = re.compile(r"^ {0,3}(?:[-*+][ \t]+)?(AC[1-9]\d*|STORY):[ \t]*(NOT MET|PARTIAL|MET)"
                        r"(?:[ \t]+(?:-[ \t]|\().*)?[ \t]*$", re.MULTILINE)
SHORT_LINE = re.compile(r"^[ \t]*(?:[-*+][ \t]+)?(AC[1-9]\d*|STORY):[ \t]*(NOT MET|PARTIAL)"
                        r"(?:[ \t]+(?:-[ \t]|\().*)?[ \t]*$", re.MULTILINE)
# A table row marking an id or the story short of MET (#1771): at any indent, with or without
# the header above it, its leading or its closing `|`, and whatever follows `NOT MET` or
# `PARTIAL` in the result cell (a note, a `\|`), as GitHub shows each of them as the id short of
# MET; read as widely as SHORT_LINE, so it still refuses (#1926). A longer word (`PARTIALLY`) or
# an id cell holding `\|` is no short row.
SHORT_ROW = re.compile(r"^[ \t]*\|?[ \t]*(AC[1-9]\d*|STORY)[ \t]*\|[ \t]*(NOT MET|PARTIAL)(?!\w)",
                       re.MULTILINE)
# The mark of a verdict on the PR body alone (#1790), a line of its own.
BODY_SCOPE = re.compile(r"REVIEW-SCOPE:[ \t]*body[ \t]*")
APPROVE, CHANGES = "APPROVE", "CHANGES"
MET, STORY = "MET", "STORY"
SHORT = ("NOT MET", "PARTIAL")
COMMENT, REVIEW = "comment", "review"
# The strict table (#1771): its header cells, a delimiter cell, and an id cell.
TABLE_HEADER = ["Criterion", "Result", "Evidence"]
DELIMITER_CELL = re.compile(r":?-+:?")
CRITERION = re.compile(r"AC[1-9]\d*|STORY")
HTML_COMMENT = re.compile(r"<!--.*?-->")
MARK = "\x00"  # After a table line's text, ahead of its index (`shown`).

Verdict = namedtuple("Verdict", "word head")
Row = namedtuple("Row", "id result evidence")


def parse(body):
    """The verdict `body` carries, or None."""
    word = VERDICT.search(body or "")
    if not word:
        return None
    head = REVIEWED_HEAD.search(body)
    return Verdict(word.group(1), head.group(1) if head else None)


def approves(verdict):
    return verdict is not None and verdict.word == APPROVE and verdict.head is not None


def normalised(body):
    r"""`body` as one post:`\r\n` as `\n`, no trailing whitespace, no edge blank lines."""
    lines = [line.rstrip() for line in body.replace("\r\n", "\n").split("\n")]
    return "\n".join(lines).strip("\n")


def distinct(posts):
    """`(time, kind, verdict)` per verdict of `posts`, one post made as comment and review once."""
    return [(time, kind, verdict) for time, kind, verdict, _ in kept_posts(posts)]


def kept_posts(posts):
    """`(time, kind, verdict, body)` per post `distinct` keeps."""
    kept, unpaired = [], []
    for time, kind, body in posts:
        verdict = parse(body)
        if verdict is None:
            continue
        text = normalised(body)
        match = next((i for i, (other_kind, other_text) in enumerate(unpaired)
                      if other_kind != kind and other_text == text), None)
        if match is not None:
            del unpaired[match]
            continue
        if verdict.head is not None:
            unpaired.append((kind, text))
        kept.append((time, kind, verdict, body))
    return kept


def same_head(head, other):
    """Whether two REVIEWED-HEAD values name one commit: one is a prefix of the other."""
    return head.startswith(other) or other.startswith(head)


def body_only(body):
    """Whether `body` carries the `REVIEW-SCOPE: body` line on a line the strict reader keeps."""
    return any(BODY_SCOPE.fullmatch(line) for line in strict_lines(body))


def changes_rounds(posts):
    """The `CHANGES` verdicts among `distinct(posts)`, less each body-only round (#1790): one
    that carries `REVIEW-SCOPE: body` and whose next verdict names the same head."""
    kept = kept_posts(posts)
    rounds = 0
    for at, (_, _, verdict, body) in enumerate(kept):
        if verdict.word != CHANGES:
            continue
        following = kept[at + 1][2] if at + 1 < len(kept) else None
        if (verdict.head is not None and following is not None and following.head is not None
                and same_head(verdict.head, following.head) and body_only(body)):
            continue
        rounds += 1
    return rounds


def cells(line):
    """The stripped cells of the table line `line`, `\\|` read as `|`; None when the line does
    not start and end with `|`."""
    text = line.strip()
    if not text.startswith("|"):
        return None
    found, cell, at = [], [], 1
    while at < len(text):
        char = text[at]
        if char == "\\" and at + 1 < len(text):
            following = text[at + 1]
            cell.append(following if following == "|" else char + following)
            at += 2
            continue
        if char == "|":
            found.append("".join(cell).strip())
            cell = []
        else:
            cell.append(char)
        at += 1
    return None if "".join(cell).strip() or not found else found


def table_line(line):
    """The cells of `line` when it may be a line of the strict table, else None."""
    if len(line) - len(line.lstrip(" ")) > 3 or line.lstrip(" ").startswith("\t"):
        return None
    return cells(line)


def pipe_line(line):
    return line.strip().startswith("|")


def shown(lines):
    """Whether `fences.strict_lines` keeps each line of `lines` that starts with `|`, the only
    lines a table holds (False for the others), in one pass: each such line is read with a mark
    after it, `\\x00` and its index, which no rule of `strict_lines` reads on such a line (no
    blank line, fence, HTML start, comment or end mark), so each kept line names its index."""
    marked = [f"{line}{MARK}{at}" if pipe_line(line) else line for at, line in enumerate(lines)]
    kept = {int(line.rsplit(MARK, 1)[1]) for line in strict_lines("\n".join(marked))
            if pipe_line(line) and MARK in line}
    return [at in kept for at in range(len(lines))]


def evidence(cell):
    """The evidence cell `cell`, `""` when it is empty, `-`, or holds only HTML comments
    (GitHub shows each of them empty)."""
    return "" if HTML_COMMENT.sub("", cell).strip() in ("", "-") else cell


def table_rows(body):
    """The `Row` of each id or STORY row of the strict table in `body` (module docstring)."""
    lines = LINE_END.split(body or "")
    visible, rows, at = shown(lines), [], 0
    while at + 1 < len(lines):
        header, delimiter = table_line(lines[at]), table_line(lines[at + 1])
        if not (visible[at] and visible[at + 1] and header == TABLE_HEADER
                and delimiter is not None and len(delimiter) == len(TABLE_HEADER)
                and all(DELIMITER_CELL.fullmatch(cell) for cell in delimiter)):
            at += 1
            continue
        at += 2
        while at < len(lines) and visible[at]:
            row = table_line(lines[at])
            if row is None:
                break
            if (len(row) == len(TABLE_HEADER) and CRITERION.fullmatch(row[0])
                    and row[1] in (MET, *SHORT)):
                rows.append(Row(row[0], row[1], evidence(row[2])))
            at += 1
    return rows


def table_answers(body):
    """Each id or STORY the verdict in `body` answers, with every answer it gives (module
    docstring): the table's rows and the plain lines of verdicts posted before it."""
    answers = {}
    for row in table_rows(body):
        if row.result == MET:
            answers.setdefault(row.id, []).append(MET)
    for name, answer in TABLE_LINE.findall("\n".join(strict_lines(body))):
        if answer == MET:
            answers.setdefault(name, []).append(answer)
    shorts = "\n".join(unfenced_lines(body))
    for pattern in (SHORT_ROW, SHORT_LINE):
        for name, answer in pattern.findall(shorts):
            answers.setdefault(name, []).append(answer)
    return answers
