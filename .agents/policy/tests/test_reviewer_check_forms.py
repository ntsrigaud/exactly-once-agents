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
    "<job id>": "123",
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
    "python3 scripts/run_tests.py -s <dir> --timeout <n>",
    # Ticket 104.4 (#1862 AC6): several issues' states (#1739) and the job-log reader (#1714).
    "gh issue list --state all --limit 500 --json number,state "
    "--jq 'map(select(.number==1257 or .number==1260))'",
    "python3 scripts/job_log.py <job id>",
)
REQUIRED_DENIED = ("--output", "--ext-diff", "--textconv", "*.md", "{", "--grep=<a>|<b>",
                   "env ", "FOO=1 ", "python3 scripts/",
                   # #1862 AC6: the raw reads of a job log.
                   "gh run view <n> --log", "gh run view <n> --log-failed",
                   "gh run view --job <n> --log", "/actions/jobs/<n>/logs")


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


class RunnerLineTest(unittest.TestCase):
    """#1641 AC1: a read-only agent runs `scripts/run_tests.py` as a whole line, with the
    runner's own options; every other `python3 scripts/...` line stays denied."""

    def action(self, line, config=None):
        return policy.evaluate(line, config or {}, agent="reviewer", project=None)

    def test_the_runner_line_is_allowed_with_its_options(self):
        for line in (
            "python3 scripts/run_tests.py -s .agents/policy/tests",
            "python3 scripts/run_tests.py -s tests --timeout 170",
            "python3 scripts/run_tests.py --start-directory tests --jobs 4 --timeout 170",
            "python3 scripts/run_tests.py -s tests -j 2 --timeout 170 "
            "--pattern 'test_install_*.py' --exclude 'test_install_u*'",
            'python3 scripts/run_tests.py -s tests --pattern "test_[!i]*.py"',
            "python3 scripts/run_tests.py -s tests --pattern test_policy.py",
            "time python3 scripts/run_tests.py -s tests --timeout 170",
        ):
            with self.subTest(line=line):
                decision = self.action(line)
                self.assertEqual(decision.action, "allow", decision.reason)

    def test_the_judgement_follows_the_configured_read_only_agents(self):
        decision = policy.evaluate("python3 scripts/run_tests.py -s tests --timeout 170",
                                   {"read_only_agents": ["auditor"]}, agent="auditor",
                                   project=None)
        self.assertEqual(decision.action, "allow", decision.reason)

    def test_any_other_form_of_the_runner_or_another_script_is_denied(self):
        for line in (
            # --durations rewrites the file it names.
            "python3 scripts/run_tests.py -s tests --durations /tmp/d.json",
            "python3 scripts/run_tests.py -s tests --durations .test-durations.json",
            # Only the separate-word options the policy reads, never an abbreviation.
            "python3 scripts/run_tests.py -s tests --timeout=170",
            "python3 scripts/run_tests.py -s tests --time 170",
            "python3 scripts/run_tests.py -stests",
            "python3 scripts/run_tests.py -s tests --help",
            "python3 scripts/run_tests.py",
            "python3 scripts/run_tests.py -s tests -s .agents/policy/tests",
            "python3 scripts/run_tests.py -s tests --timeout 170 --timeout 100",
            "python3 scripts/run_tests.py -s tests -j two",
            "python3 scripts/run_tests.py -s tests --timeout 1.5e3",
            # The test directory is a literal path in the checkout.
            "python3 scripts/run_tests.py -s /tmp/x",
            "python3 scripts/run_tests.py -s ../other/tests",
            "python3 scripts/run_tests.py -s tests/../../x",
            "python3 scripts/run_tests.py -s '$HOME'",
            "python3 scripts/run_tests.py -s ~/tests",
            "python3 scripts/run_tests.py -s -j",
            # A pattern is quoted when it globs, and is never an option.
            "python3 scripts/run_tests.py -s tests --pattern test_*.py",
            "python3 scripts/run_tests.py -s tests --pattern '-x'",
            "python3 scripts/run_tests.py -s tests --exclude ''",
            # Nothing added to the line.
            "python3 scripts/run_tests.py -s tests --timeout 170 | tail -n 5",
            "python3 scripts/run_tests.py -s tests --timeout 170 > /tmp/out",
            "python3 scripts/run_tests.py -s tests --timeout 170; echo $?",
            "python3 scripts/run_tests.py -s $DIR",
            "python3 scripts/run_tests.py -s tests --pattern \"$P\"",
            "PYTHONPATH=. python3 scripts/run_tests.py -s tests",
            "env python3 scripts/run_tests.py -s tests",
            # Another spelling of the interpreter or the script.
            "python3 -u scripts/run_tests.py -s tests",
            "python scripts/run_tests.py -s tests",
            "python3 ./scripts/run_tests.py -s tests",
            "python3 scripts//run_tests.py -s tests",
            "python3 -m scripts.run_tests -s tests",
            # Any other repository script.
            "python3 scripts/agent_records.py --sprint 84",
            "python3 scripts/run_tests_extra.py -s tests",
        ):
            with self.subTest(line=line):
                self.assertEqual(self.action(line).action, "deny")

    def test_the_quiet_flag_is_allowed_once_in_any_position(self):
        """#1856 AC4: `--quiet`, a flag with no value, anywhere after the script."""
        for line in (
            "python3 scripts/run_tests.py -s tests --timeout 170 --quiet",
            "python3 scripts/run_tests.py --quiet -s tests --timeout 170",
            "python3 scripts/run_tests.py -s tests --quiet --timeout 170",
            "python3 scripts/run_tests.py -s .agents/policy/tests --quiet",
            "python3 scripts/run_tests.py -s tests -j 2 --quiet --pattern 'test_a*.py' "
            "--exclude 'test_ab*' --timeout 170",
            "time python3 scripts/run_tests.py -s tests --timeout 170 --quiet",
            "TEST_TIER=slow python3 scripts/run_tests.py -s tests --quiet --timeout 170",
        ):
            with self.subTest(line=line):
                decision = self.action(line)
                self.assertEqual(decision.action, "allow", decision.reason)

    def test_other_forms_of_the_quiet_flag_stay_denied(self):
        for line in (
            "python3 scripts/run_tests.py -s tests --timeout 170 --quiet --quiet",
            "python3 scripts/run_tests.py --quiet -s tests --quiet",
            "python3 scripts/run_tests.py -s tests --quiet=1",
            "python3 scripts/run_tests.py -s tests --quiet 1",
            "python3 scripts/run_tests.py -s tests --quiet true --timeout 170",
            "python3 scripts/run_tests.py -s tests -q",
            "python3 scripts/run_tests.py -s tests --qui",
            "python3 scripts/run_tests.py -s tests --q",
            "python3 scripts/run_tests.py -s tests '--quiet'",
            "python3 scripts/run_tests.py -s tests \"--quiet\"",
            "python3 scripts/run_tests.py -s tests --QUIET",
            "python3 scripts/run_tests.py --quiet",
            "python3 scripts/run_tests.py --quiet tests",
            "python3 -u scripts/run_tests.py -s tests --quiet",
            "python3 scripts/run_tests.py -s tests --quiet --durations /tmp/d.json",
            "python3 scripts/run_tests.py -s tests --durations",
            "python3 scripts/run_tests.py -s tests --quiet | tail -n 5",
            "python3 scripts/run_tests.py -s tests --quiet > /tmp/out",
            "python3 scripts/run_tests.py -s --quiet",
            "python3 scripts/run_tests.py -s tests --pattern --quiet",
            "python3 scripts/run_tests.py -s tests --timeout --quiet",
        ):
            with self.subTest(line=line):
                self.assertEqual(self.action(line).action, "deny")


class SlowTierPrefixTest(unittest.TestCase):
    """#1668 AC1: `TEST_TIER=slow` before an allowed test line (the `unittest` forms and the
    runner line) is allowed for a read-only agent; any other variable prefix or value, or the
    prefix before anything else, stays denied."""

    def action(self, line, config=None):
        return policy.evaluate(line, config or {}, agent="reviewer", project=None)

    def test_the_prefix_before_an_allowed_test_line_is_allowed(self):
        for line in (
            "TEST_TIER=slow python3 -m unittest discover -s tests -p 'test_tiers.py'",
            "TEST_TIER=slow python3 -m unittest tests.test_tiers",
            "TEST_TIER=slow PYTHONPATH=. python3 -m unittest discover -s .agents/policy/tests "
            "-p test_tiers.py",
            "TEST_TIER=slow python3 scripts/run_tests.py -s tests --timeout 170",
            "TEST_TIER=slow python3 scripts/run_tests.py -s .agents/policy/tests -j 4 "
            "--timeout 170 --pattern 'test_install_*.py'",
            "time TEST_TIER=slow python3 -m unittest discover -s tests -p test_tiers.py",
            "time TEST_TIER=slow python3 scripts/run_tests.py -s tests --timeout 170",
        ):
            with self.subTest(line=line):
                decision = self.action(line)
                self.assertEqual(decision.action, "allow", decision.reason)

    def test_the_judgement_follows_the_configured_read_only_agents(self):
        for line in ("TEST_TIER=slow python3 -m unittest discover -s tests -p test_tiers.py",
                     "TEST_TIER=slow python3 scripts/run_tests.py -s tests --timeout 170"):
            with self.subTest(line=line):
                decision = policy.evaluate(line, {"read_only_agents": ["auditor"]},
                                           agent="auditor", project=None)
                self.assertEqual(decision.action, "allow", decision.reason)

    def test_any_other_prefix_value_or_command_is_denied(self):
        for line in (
            # No other value, spelling, or name.
            "TEST_TIER=fast python3 -m unittest discover -s tests",
            "TEST_TIER= python3 -m unittest discover -s tests",
            "TEST_TIER=slowx python3 -m unittest discover -s tests",
            "TEST_TIER='slow' python3 -m unittest discover -s tests",
            'TEST_TIER="slow" python3 -m unittest discover -s tests',
            "TEST_TIER=$T python3 -m unittest discover -s tests",
            "TEST_TIER+=slow python3 -m unittest discover -s tests",
            "test_tier=slow python3 -m unittest discover -s tests",
            "TEST_TIERS=slow python3 -m unittest discover -s tests",
            "FOO=1 python3 -m unittest discover -s tests",
            "TEST_TIER=slow python3 scripts/run_tests.py -s tests --timeout 170 "
            "--durations /tmp/d.json",
            "TEST_TIER=fast python3 scripts/run_tests.py -s tests",
            "TEST_TIER='slow' python3 scripts/run_tests.py -s tests",
            # No other assignment beside it, and the prefix once, first.
            "TEST_TIER=slow TEST_TIER=slow python3 -m unittest discover -s tests",
            "TEST_TIER=slow FOO=1 python3 -m unittest discover -s tests",
            "PYTHONPATH=. TEST_TIER=slow python3 -m unittest discover -s tests",
            "TEST_TIER=slow PYTHONPATH=/tmp python3 -m unittest discover -s tests",
            "TEST_TIER=slow PYTHONPATH=. python3 scripts/run_tests.py -s tests",
            "FOO=1 TEST_TIER=slow python3 scripts/run_tests.py -s tests",
            # Only before a test line.
            "TEST_TIER=slow",
            "TEST_TIER=slow python3 -m pytest tests",
            "TEST_TIER=slow python3 /tmp/x.py",
            "TEST_TIER=slow python3 scripts/pr_wait.py 12",
            "TEST_TIER=slow python3 scripts/agent_records.py --sprint 84",
            "TEST_TIER=slow cat README.md",
            "TEST_TIER=slow git log -1",
            "TEST_TIER=slow time python3 -m unittest discover -s tests",
            "TEST_TIER=slow MANPAGER=cat man git",
            "TEST_TIER=slow scripts/sync-claude-skills.sh --check",
            # No other way to set it.
            "env TEST_TIER=slow python3 -m unittest discover -s tests",
            "export TEST_TIER=slow",
            "TEST_TIER=slow; python3 -m unittest discover -s tests",
            # Nothing added to the runner line.
            "TEST_TIER=slow python3 scripts/run_tests.py -s tests | tail -n 5",
            "TEST_TIER=slow python3 scripts/run_tests.py -s tests; echo $?",
        ):
            with self.subTest(line=line):
                self.assertEqual(self.action(line).action, "deny")


class ReviewerPointerTest(unittest.TestCase):
    """AC1: the Reviewer's definition points to the table instead of listing examples."""

    def commands_section(self):
        text = REVIEWER.read_text(encoding="utf-8")
        return text.split("## Commands You May Run", 1)[1].split("\n## ", 1)[0]

    def test_commands_you_may_run_points_to_the_routine_checks_table(self):
        section = self.commands_section()
        self.assertIn("`agent-delivery` Section 3, Routine checks", section)
        self.assertNotIn("So `sed`, `awk`", section)

    def test_commands_you_may_run_lists_the_runner_line(self):
        # #1641 AC3: the runner is one of the whole lines the Reviewer may run.
        self.assertIn("`python3 scripts/run_tests.py -s <dir>`", self.commands_section())
        self.assertNotIn("until #1641", REVIEWER.read_text(encoding="utf-8"))

    def test_gate_lines_run_as_listed_and_searches_use_the_file_tools(self):
        # #1641 AC4: a gate line runs exactly as listed, adding nothing, and every search
        # and excerpt goes through the Read and Grep tools.
        section = self.commands_section()
        self.assertIn("exactly as listed, adding nothing", section)
        for added in ("pipe", "redirection", "`echo $?`", "loop", "substitution", "variable"):
            with self.subTest(added=added):
                self.assertIn(added, section)
        # The Lead's addition to #1668: a runtime without a Grep tool searches with plain
        # `grep -n`, which the allowlist permits, never added to a gate line.
        self.assertIn("Do every other search and excerpt with the `Read` tool and the `Grep` "
                      "tool, or plain `grep -n` in a runtime without one, and list with the "
                      "`Glob` tool (Claude Code's names; another runtime has its own).",
                      section)
        decision = policy.evaluate("grep -n Owns README.md", {}, agent="reviewer",
                                   project=None)
        self.assertEqual(decision.action, "allow", decision.reason)

    def test_the_session_lifecycle_runs_suites_through_the_runner(self):
        # The Lead's addition to #1668: since #1641 the Reviewer runs each suite through the
        # runner, and the parts are only its fallback (as ticket 100.4 states elsewhere).
        text = REVIEWER.read_text(encoding="utf-8")
        lifecycle = text.split("## Session Lifecycle", 1)[1].split("\n## ", 1)[0]
        # #1857: in the runner's quiet mode.
        self.assertIn("running each suite through `scripts/run_tests.py --quiet`, its parts "
                      "only a fallback", lifecycle)
        self.assertNotIn("running a longer gate in parts", lifecycle)

    def test_commands_you_may_run_lists_the_slow_tier_prefix(self):
        # #1668 AC2: the prefix is listed, before the unittest forms and the runner line.
        section = self.commands_section()
        self.assertIn("`TEST_TIER=slow` before `python3 -m unittest` or the runner line",
                      section)


class AllowlistFalseDeniesDocTest(unittest.TestCase):
    """Ticket 104.4 (#1862) AC6, AC8 and AC9: the Reviewer's documents state the rules the
    allowlist now follows, and each line they name is judged as they say."""

    ENTRY = {"review_commands": ["go test *"]}
    DECISIONS = ROOT / ".agents" / "decisions" / "0016-read-only-allowlist.md"
    RULES = (ROOT / ".agents" / "skills" / "agent-delivery" / "references"
             / "10-rules-and-their-enforcers.md")

    def routine_checks(self):
        """The Routine checks paragraph of Section 3, up to its first table."""
        text = REFERENCE.read_text(encoding="utf-8")
        return text.split("**Routine checks**", 1)[1].split("\n\n", 1)[0]

    def job_log_rows(self, header):
        return [cells for cells in table(header)
                if any("scripts/job_log.py" in span for span in code_spans(cells[-1]))]

    def commands_section(self):
        text = REVIEWER.read_text(encoding="utf-8")
        return text.split("## Commands You May Run", 1)[1].split("\n## ", 1)[0]

    def test_quoted_text_on_a_review_commands_line_is_the_arguments_text(self):
        paragraph = self.routine_checks()
        self.assertIn("On a `review_commands` line, quoted text is the argument's text",
                      paragraph)
        example = "go test ./internal/ipc -run 'TestA|TestB' -count=1"
        self.assertIn(f"`{example}`", paragraph)
        self.assertIn("a `$` or a backtick anywhere on the line", paragraph)
        for line, action in ((example, "allow"),
                             ('go test ./internal/ipc -run "TestA|TestB" -count=1', "allow"),
                             ("go test ./internal/ipc -run 'a$b' -count=1", "deny"),
                             ("go test ./internal/ipc -run TestA|TestB -count=1", "deny"),
                             ("go test ./internal/ipc -run 'a' > /tmp/x", "deny")):
            with self.subTest(line=line):
                decision = policy.evaluate(line, self.ENTRY, agent="reviewer", project=None)
                self.assertEqual(decision.action, action, decision.reason)
        # Without the entry the example is no allowed line: the rule is about an entry's line.
        self.assertEqual(judge(example).action, "deny")

    def test_the_integration_gate_is_cited_or_left_unless_review_commands_lists_it(self):
        paragraph = self.routine_checks()
        self.assertIn("The integration gate (`integration_test_command`) is not a Reviewer "
                      "gate: cite it from CI or leave it to the maintainer, unless "
                      "`review_commands` lists the same line", paragraph)
        gates = {"lint_command": "make lint", "integration_test_command": "make it"}
        for config, action in ((gates, "deny"),
                               (dict(gates, review_commands=["make it"]), "allow")):
            with self.subTest(config=config):
                decision = policy.evaluate("make it", config, agent="reviewer", project=None)
                self.assertEqual(decision.action, action, decision.reason)
        self.assertEqual(policy.evaluate("make lint", gates, agent="reviewer",
                                         project=None).action, "allow")
        # The role definition names the three gates a Reviewer runs as whole lines.
        self.assertIn("the lint, test, and coverage gates", self.commands_section())
        self.assertNotIn("the configured gates", self.commands_section())

    def test_a_job_log_is_untrusted_text_read_only_through_the_helper(self):
        [allowed] = self.job_log_rows(ALLOWED_HEADER)
        for words in ("untrusted text", "read only in this form", "escape sequences",
                      "two `gh` calls on a `gh` without `--allow-escape-sequences`"):
            with self.subTest(words=words):
                self.assertIn(words, allowed[0])
        [denied] = self.job_log_rows(DENIED_HEADER)
        self.assertEqual(code_spans(denied[2]), ["python3 scripts/job_log.py <job id>"])
        self.assertIn("`python3 scripts/job_log.py <job id>`", self.commands_section())

    def test_one_allowed_form_reads_several_issues_states(self):
        rows = [cells for cells in table(ALLOWED_HEADER) if "issues' states" in cells[0]]
        self.assertEqual(len(rows), 1)
        [form] = code_spans(rows[0][1])
        self.assertIn("gh issue list --state all", form)
        self.assertIn("--json number,state", form)

    def test_the_decision_record_carries_a_dated_amendment(self):
        text = self.DECISIONS.read_text(encoding="utf-8")
        [amended] = [line for line in text.splitlines() if line.startswith("**Amended**:")]
        self.assertIn("2026-12-26 (issue #1862)", amended)
        heading = ("## Amendment: False Denies, the Integration Gate, and Job Logs "
                   "(2026-12-26, issue #1862)")
        self.assertEqual(text.count(heading), 1)
        amendment = text.split(heading, 1)[1].split("\n## ", 1)[0]
        for words in ("Quoted text is the argument's text",
                      "go test ./internal/ipc -run 'TestA\\|TestB' -count=1",
                      "cites the gate from CI or leaves it to the maintainer",
                      "`python3 scripts/job_log.py <job id>`", "untrusted",
                      "two on a `gh` without `--allow-escape-sequences`",
                      "`--body-file <literal absolute path>` stated form"):
            with self.subTest(words=words):
                self.assertIn(words, amendment)

    def test_the_rules_table_names_the_allowlist_as_the_enforcer(self):
        rows = [split_cells(line) for line in self.RULES.read_text(encoding="utf-8").splitlines()
                if line.startswith("| The Reviewer never edits, commits, pushes, or merges |")]
        self.assertEqual(len(rows), 1)
        self.assertIn("the Reviewer's role definition", rows[0][1])
        self.assertEqual(rows[0][2], "Policy (`read_only_agents` allowlist)")

    def test_a_draft_post_still_follows_the_identity_check(self):
        # AC9: a `REVIEW-DRAFT:` post is a write, so the identity check of step 7 runs first.
        text = " ".join(REVIEWER.read_text(encoding="utf-8").split())
        self.assertIn("post once, by this method without step 2 but after step 7's identity "
                      "check, a comment whose first line is `REVIEW-DRAFT:", text)
        self.assertRegex(text, r"7\. Before your first write, run `gh api user --jq \.login` "
                               r"and `git var GIT_AUTHOR_IDENT`")

    def test_a_denied_post_with_a_stated_form_runs_once_in_it(self):
        # AC4's rule for the Reviewer, at the place that says what a denied post means.
        text = " ".join(REFERENCE.read_text(encoding="utf-8").split())
        self.assertIn("The one exception is a deny whose reason ends with the stated-form note "
                      "(Section 2, A deny stops the unit), as for a `--body` that holds a "
                      "variable or a substitution: the post runs once in the form the reason "
                      "names, `--body-file <literal path>`, and a verdict posted so counts",
                      text)


if __name__ == "__main__":
    unittest.main()
