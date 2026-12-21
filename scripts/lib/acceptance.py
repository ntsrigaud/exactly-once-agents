"""Acceptance criterion ids: the one reader of a ticket's `## Acceptance Criteria` (#1163).

Each item of a ticket's `## Acceptance Criteria` section starts with its id, `**AC<n>**`
(`agile-workflow` Section 1 states the format), and a documentation-only criterion, shown by a
quoted line rather than a test, carries `(doc)` right after its id:

    - **AC1** Given ..., When ..., Then ....
    - **AC2** (doc) Given `agile-workflow` Section 1, Then it states ....

The API, stable for the scripts that import it (`scripts/sprint_preflight.py`, and the PR and
merge checks of #1164 and #1165):

- `parse(body)`: the `Criterion(id, kind, text)` of each item of the section that carries an
  id, in order, a duplicated id each time it appears. `id` is `"AC<n>"`, `kind` is `TEST`
  (`"test"`) or `DOC` (`"doc"`), and `text` is the whole item after its id and marker, its
  indented continuation lines included. A body without
  the section has no criteria.
- `problems(body)`: one message naming every item without an id, with the fix once (#1327),
  one per item whose id a colon follows
  (`**AC1**:`, named as such, #1327), one per duplicated id, one when the body holds a second
  `## Acceptance Criteria` heading (#1327), or one when the section lists no criterion at all;
  each ends with the fix. A body without the section has no
  problems: the caller's own heading check names a missing section.

How the section is read:
- the section is the lines under the first `## Acceptance Criteria` heading up to the next
  heading of level 1 or 2; a `###` heading inside it does not end it, and a second
  `## Acceptance Criteria` heading starts no second section (`problems` names it);
- lines inside a fenced code block are skipped, and a heading inside one does not count;
  `unfenced_lines` is the one fence reader of `fences.py`, which skips only code GitHub shows
  as code (#1505), and stays importable from here (`owns.py` and `verdicts.py` import it);
- a criterion is a list item (`-`, `*`, `+` or `1.`) indented by at most one space, with an
  optional task checkbox (`[ ]`, `[x]`); a deeper item, a continuation line or a prose
  paragraph is not a criterion;
- a criterion's text runs on over the indented lines right below its item, joined with single
  spaces (#1327), up to a blank line, a line at the margin, or a deeper list item, which stays
  out of the text;
- the id is `**AC<n>**` with `n` a positive integer without a leading zero, followed by
  whitespace or the end of the line; anything else (`**AC01**`, `**AC1**:`, `AC1`) is no id,
  and `problems` names an id followed by a colon as such rather than as a missing id.
"""
import re
from collections import Counter, namedtuple

from .fences import unfenced_lines

TEST = "test"
DOC = "doc"
SECTION = "Acceptance Criteria"
HINT = ("add `**AC<n>**` ids: start each item of `## Acceptance Criteria` with its own id, and "
        "put `(doc)` after the id of a criterion shown by a quoted line (`agile-workflow` "
        "Section 1)")
SHOWN = 60  # characters of a criterion a problem quotes

Criterion = namedtuple("Criterion", ("id", "kind", "text"))

HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t#]*$")
ITEM = re.compile(r"^ ?(?:[-*+]|\d{1,9}[.)])[ \t]+(?:\[[ xX]\][ \t]+)?(.*?)\s*$")
NESTED_ITEM = re.compile(r"^\s+(?:[-*+]|\d{1,9}[.)])(?:[ \t]|$)")
ID = re.compile(r"^\*\*AC([1-9]\d*)\*\*(?:\s+|$)")
COLON_ID = re.compile(r"^\*\*(AC[1-9]\d*)\*\*:")
DOC_MARKER = re.compile(r"^\(doc\)(?:\s+|$)")


def section_lines(body):
    """The unfenced lines of the `## Acceptance Criteria` section; None when it is missing."""
    lines = None
    for line in unfenced_lines(body):
        match = HEADING.match(line)
        if match and len(match.group(1)) <= 2:
            if lines is not None:
                break
            if len(match.group(1)) == 2 and match.group(2).strip() == SECTION:
                lines = []
            continue
        if lines is not None:
            lines.append(line)
    return lines


def section_headings(body):
    """How many `## Acceptance Criteria` headings `body` holds outside a code fence."""
    return sum(1 for line in unfenced_lines(body)
               if (match := HEADING.match(line)) and len(match.group(1)) == 2
               and match.group(2).strip() == SECTION)


def items(body):
    """Each criterion item of the section as `Criterion`, `id` None when it carries none; None
    when the section is missing."""
    lines = section_lines(body)
    if lines is None:
        return None
    texts, open_item = [], False
    for line in lines:
        item = ITEM.match(line)
        if item:
            texts.append([item.group(1)])
            open_item = True
        elif open_item and line[:1] in (" ", "\t") and line.strip() \
                and not NESTED_ITEM.match(line):
            texts[-1].append(line.strip())
        else:
            open_item = False
    found = []
    for parts in texts:
        text = " ".join(part for part in parts if part)
        number = ID.match(text)
        if not number:
            found.append(Criterion(None, None, text))
            continue
        text = text[number.end():]
        kind = TEST
        if DOC_MARKER.match(text):
            kind, text = DOC, DOC_MARKER.sub("", text, count=1)
        found.append(Criterion(f"AC{number.group(1)}", kind, text.strip()))
    return found


def parse(body):
    """The criteria of `body` that carry an id, in order (see the module docstring)."""
    return [criterion for criterion in items(body) or () if criterion.id]


def shown(text):
    return text if len(text) <= SHOWN else text[:SHOWN - 3].rstrip() + "..."


def problems(body):
    """Why the criteria of `body` are not all numbered once; empty when they are, or when the
    section is missing (see the module docstring)."""
    found = items(body)
    if found is None:
        return []
    messages = []
    headings = section_headings(body)
    if headings > 1:
        messages.append(f"its body has {headings} `## {SECTION}` headings, and only the "
                        "criteria under the first are read: put every criterion under one "
                        "heading and remove the others")
    if not found:
        return messages + [f"its `## {SECTION}` lists no acceptance criterion outside a code "
                           f"fence: {HINT}"]
    unnumbered = []
    for c in found:
        if c.id is not None:
            continue
        colon = COLON_ID.match(c.text)
        if colon:
            name = colon.group(1)
            messages.append(f"its acceptance criterion {shown(c.text)!r} puts a colon after its "
                            f"id {name}: write `**{name}** Given ...`, the id followed by a "
                            "space (`agile-workflow` Section 1)")
        else:
            unnumbered.append(c.text)
    if len(unnumbered) == 1:
        messages.append(f"its acceptance criterion {shown(unnumbered[0])!r} has no "
                        f"`**AC<n>**` id: {HINT}")
    elif unnumbered:
        listed = ", ".join(repr(shown(text)) for text in unnumbered)
        messages.append(f"{len(unnumbered)} of its acceptance criteria have no `**AC<n>**` id "
                        f"({listed}): {HINT}")
    counts = Counter(c.id for c in found if c.id)
    for name in dict.fromkeys(c.id for c in found if c.id):
        if counts[name] > 1:
            messages.append(f"its acceptance criterion id {name} appears {counts[name]} times: "
                            f"{HINT}")
    return messages
