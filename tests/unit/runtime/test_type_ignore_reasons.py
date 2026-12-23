"""Every type suppression under `tests/` names its error code and says why (#99, AC2).

mypy checks `src/eoa` only, so nothing else reads these comments: a suppression a test carries
is a note to its reader, and one without a code or a reason says nothing. The form is the one
mypy accepts on the line, `# type: ignore[code]  # reason`.

The scan reads comment tokens, so the text of a string literal, this file's samples included,
is never taken for a suppression.
"""

from __future__ import annotations

import io
import re
import tokenize
from pathlib import Path

TESTS = Path(__file__).resolve().parents[2]

SUPPRESSION = re.compile(r"#\s*type:\s*ignore\b.*")
WITH_CODE_AND_REASON = re.compile(
    r"# type: ignore\[[a-z][a-z0-9-]*(, ?[a-z][a-z0-9-]*)*\]\s+#\s*\S.*"
)


def suppressions(source: str) -> list[tuple[int, str]]:
    """Each type suppression in a comment of `source`: its line, and its text to the line's end."""
    return [
        (token.start[0], found.group())
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT and (found := SUPPRESSION.search(token.string))
    ]


def unexplained(source: str) -> list[tuple[int, str]]:
    """The suppressions of `source` that lack an error code or a reason after it."""
    return [
        (line, text)
        for line, text in suppressions(source)
        if not WITH_CODE_AND_REASON.fullmatch(text)
    ]


SAMPLE = (
    "import os\n"
    "a = f(1)  # type: ignore\n"
    "b = f(2)  # type: ignore[arg-type]\n"
    "c = f(3)  # type: ignore[arg-type]  # the refusal of a float is what is tested\n"
    "d = f(4)  # type: ignore  # a reason without a code\n"
    "e = f(5)  # type: ignore[arg-type, index]  # two codes, one reason\n"
    "g = f(6)  # type: ignore[arg-type]  #\n"
    "h = f(7)  # a note first  # type: ignore[arg-type]\n"
    "text = 'i = f(8)  # type: ignore'\n"
    'more = """\n'
    "j = f(9)  # type: ignore[index]\n"
    '"""\n'
)


def test_the_scan_sees_each_suppression_in_a_comment_and_none_in_a_string() -> None:
    assert [line for line, _ in suppressions(SAMPLE)] == [2, 3, 4, 5, 6, 7, 8]


def test_a_suppression_needs_its_error_code_and_a_reason_after_it() -> None:
    assert unexplained(SAMPLE) == [
        (2, "# type: ignore"),
        (3, "# type: ignore[arg-type]"),
        (5, "# type: ignore  # a reason without a code"),
        (7, "# type: ignore[arg-type]  #"),
        (8, "# type: ignore[arg-type]"),
    ]


def test_every_type_suppression_under_tests_names_its_code_and_its_reason() -> None:
    """#99, AC2: a failure names each file and line, with the comment as it stands."""
    files = sorted(TESTS.rglob("*.py"))
    assert Path(__file__).resolve() in files
    seen: list[str] = []
    failures: list[str] = []
    for file in files:
        source = file.read_text(encoding="utf-8")
        where = file.relative_to(TESTS.parent).as_posix()
        seen.extend(f"{where}:{line}" for line, _ in suppressions(source))
        failures.extend(f"{where}:{line}: {text}" for line, text in unexplained(source))
    # The scan is not blind: it finds the suppression the W1 test is known to carry.
    assert any(place.startswith("tests/unit/workloads/test_w1.py:") for place in seen), seen
    assert failures == []
