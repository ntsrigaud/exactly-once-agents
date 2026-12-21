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
- `changes_rounds(posts)`: the `CHANGES` verdicts among `distinct(posts)`.
- `table_answers(body)`: each `AC<n>` or `STORY` the Reviewer's table answers, with every answer
  it gives, in order; `agent-delivery` Section 3 states the line format (#1165, #1335). A `MET`
  answer is read through `fences.strict_lines`, so one GitHub hides or shows as code never
  counts; a `NOT MET` or `PARTIAL` answer through the wider `fences.unfenced_lines`, so one
  GitHub may show still refuses (#1505).
"""
import re
from collections import namedtuple

from .fences import strict_lines, unfenced_lines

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
APPROVE, CHANGES = "APPROVE", "CHANGES"
MET, STORY = "MET", "STORY"
COMMENT, REVIEW = "comment", "review"

Verdict = namedtuple("Verdict", "word head")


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
        kept.append((time, kind, verdict))
    return kept


def changes_rounds(posts):
    return sum(1 for _, _, verdict in distinct(posts) if verdict.word == CHANGES)


def table_answers(body):
    """Each id or STORY the table in `body` answers, with every answer it gives, in order."""
    answers = {}
    for name, answer in TABLE_LINE.findall("\n".join(strict_lines(body))):
        if answer == MET:
            answers.setdefault(name, []).append(answer)
    for name, answer in SHORT_LINE.findall("\n".join(unfenced_lines(body))):
        answers.setdefault(name, []).append(answer)
    return answers
