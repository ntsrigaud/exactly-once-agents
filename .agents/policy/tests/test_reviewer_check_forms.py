"""The Reviewer's routine check forms follow the read-only allowlist (#1470, template ADR 0016).

`agent-delivery` Section 3, Routine checks, holds two tables: the allowed form of each routine
check a Reviewer runs, and the forms always denied to it, each with its allowed alternative.
This test reads both tables from the reference, fills each placeholder with a sample argument,
and judges every command in them with the policy as an agent in `read_only_agents`: an
allowed form or alternative must be allowed and a denied example denied, so the table cannot
drift from the allowlist. The Reviewer's definition points to the table.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_reviewer_check_forms.py'
"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402
# Every evaluation here judges the template's rules, never a project's own file (#1314).
from policy_isolation import setUpModule  # noqa: E402,F401

ROOT = Path(__file__).resolve().parents[3]
REFERENCE = (ROOT / ".agents" / "skills" / "agent-delivery" / "references"
             / "3-the-reviewer-loop.md")
REVIEWER = ROOT / ".claude" / "agents" / "reviewer.md"

ALLOWED_HEADER = ("Routine check", "Allowed form")
DENIED_HEADER = ("Always denied", "Example", "Allowed instead")

# A sample argument for each placeholder the tables use; a placeholder not listed fails.
SAMPLES = {
    "<rev>": "origin/dev",
    "<path>": "README.md",
    "<dir>": ".agents/policy/tests",
    "<pattern>": "test_policy.py",
    "<range>": "origin/dev..HEAD",
    "<a>": "Co-Authored",
    "<b>": "Generated",
    "<name>": "config.json",
    "<pr>": "12",
    "<n>": "84",
    "<version>": "0.35.0",
}

# The forms the tickets name (#1470 AC1 and AC2, #1507 AC1): the table may add rows, never
# drop these.
REQUIRED_ALLOWED = (
    "git cat-file -s <rev>:<path>",
    "git show <rev>:<path>",
    "git log -1 --format=%T <rev>",
    "python3 -m unittest discover -s <dir> -p <pattern>",
    "PYTHONPATH=. python3 -m unittest discover -s <dir> -p <pattern>",
    "git ls-files '*.md'",
    "git log --format=%B <range>",
    "git log -E --grep='<a>|<b>' <range>",
    "find . -path ./.git -prune -o -name <name> -print",
    "python3 scripts/release_notes.py <version> --ref <rev> --unreleased",
)
REQUIRED_DENIED = ("--output", "--ext-diff", "--textconv", "*.md", "{", "--grep=<a>|<b>",
                   "env ", "FOO=1 ", "python3 scripts/")


def split_cells(row):
    """The cells of a Markdown table row; `\\|` is a literal bar inside a cell."""
    cells = re.split(r"(?<!\\)\|", row.strip())[1:-1]
    return [cell.strip() for cell in cells]


def code_spans(cell):
    """The code spans of a cell, each with `\\|` read back as `|`."""
    return [span.replace("\\|", "|") for span in re.findall(r"`([^`]+)`", cell)]


def tables(text):
    """Each Markdown table of `text` as (header cells, rows of cells)."""
    found, block = [], []
    for line in text.splitlines() + [""]:
        if line.lstrip().startswith("|"):
            block.append(line)
            continue
        if len(block) >= 3:
            found.append((tuple(split_cells(block[0])), [split_cells(r) for r in block[2:]]))
        block = []
    return found


def table(header):
    rows = [rows for head, rows in tables(REFERENCE.read_text(encoding="utf-8"))
            if head == header]
    if len(rows) != 1:
        raise AssertionError(f"{REFERENCE.name} holds {len(rows)} tables with the header "
                             f"{' | '.join(header)}; Routine checks needs exactly one")
    return rows[0]


def sample(form):
    """`form` with each placeholder replaced by its sample argument."""
    command = form
    for placeholder, value in SAMPLES.items():
        command = command.replace(placeholder, value)
    left = re.findall(r"<[a-z]+>", command)
    if left:
        raise AssertionError(f"no sample argument for {left} in `{form}`: add it to SAMPLES")
    return command


def judge(form):
    return policy.evaluate(sample(form), {}, agent="reviewer", project=None)


class RoutineCheckTableTest(unittest.TestCase):
    """AC3: every row of the Routine checks tables is judged as the table says."""

    def test_each_allowed_form_is_allowed_for_a_read_only_agent(self):
        for cells in table(ALLOWED_HEADER):
            forms = code_spans(cells[1])
            self.assertTrue(forms, f"the row {cells[0]!r} names no allowed form")
            for form in forms:
                with self.subTest(check=cells[0], form=form):
                    decision = judge(form)
                    self.assertEqual(decision.action, "allow", decision.reason)

    def test_each_denied_example_is_denied_and_its_alternative_allowed(self):
        for cells in table(DENIED_HEADER):
            examples, instead = code_spans(cells[1]), code_spans(cells[2])
            self.assertTrue(examples, f"the row {cells[0]!r} names no denied example")
            self.assertTrue(instead, f"the row {cells[0]!r} names no allowed alternative")
            for form in examples:
                with self.subTest(denied=cells[0], form=form):
                    self.assertEqual(judge(form).action, "deny")
            for form in instead:
                with self.subTest(denied=cells[0], instead=form):
                    decision = judge(form)
                    self.assertEqual(decision.action, "allow", decision.reason)

    def test_the_tables_name_the_forms_of_the_ticket(self):
        allowed = [form for cells in table(ALLOWED_HEADER) for form in code_spans(cells[1])]
        for form in REQUIRED_ALLOWED:
            with self.subTest(form=form):
                self.assertIn(form, allowed)
        denied = " ".join(form for cells in table(DENIED_HEADER)
                          for form in code_spans(cells[1]))
        for part in REQUIRED_DENIED:
            with self.subTest(part=part):
                self.assertIn(part, denied)

    def test_an_unquoted_grep_pipe_runs_the_next_word_as_a_command(self):
        """#1510 AC2: the shell cuts `--grep=<a>|<b>` at the bar and runs `<b>` as a command.

        The line is denied only because that word is not an allowed command: with an allowed
        one, such as `cat`, the policy allows it, and the search is wrong either way.
        """
        rows = [cells for cells in table(DENIED_HEADER)
                if any("--grep=<a>|<b>" in span for span in code_spans(cells[1]))]
        self.assertEqual(len(rows), 1, "one denied row holds the unquoted `--grep=<a>|<b>`")
        self.assertIn("runs the next word as a command", rows[0][0])
        [form] = [span for span in code_spans(rows[0][1]) if "--grep=<a>|<b>" in span]
        self.assertEqual(judge(form).action, "deny")
        allowed_word = sample(form).replace(SAMPLES["<b>"], "cat")
        decision = policy.evaluate(allowed_word, {}, agent="reviewer", project=None)
        self.assertEqual(decision.action, "allow", decision.reason)

    def test_the_judgement_follows_the_configured_read_only_agents(self):
        config = {"read_only_agents": ["auditor"]}
        for cells in table(DENIED_HEADER):
            for form in code_spans(cells[1]):
                with self.subTest(form=form):
                    decision = policy.evaluate(sample(form), config, agent="auditor",
                                               project=None)
                    self.assertEqual(decision.action, "deny")


class ReviewerPointerTest(unittest.TestCase):
    """AC1: the Reviewer's definition points to the table instead of listing examples."""

    def test_commands_you_may_run_points_to_the_routine_checks_table(self):
        text = REVIEWER.read_text(encoding="utf-8")
        section = text.split("## Commands You May Run", 1)[1].split("\n## ", 1)[0]
        self.assertIn("`agent-delivery` Section 3, Routine checks", section)
        self.assertNotIn("So `sed`, `awk`", section)


if __name__ == "__main__":
    unittest.main()
