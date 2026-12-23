"""The shell splitter reads nesting constructs as bash does (#974, #1002).

Inside a parameter expansion (`${...}`), an arithmetic expansion (`$[...]`, `$((...))`), an
arithmetic command (`((...))`) or an extglob group (`@(`, `?(`, `*(`, `+(`, `!(`), bash reads
to the matching bracket: a `#` there starts no comment and a `<<` opens no heredoc, so a
command substitution written after either still runs. `_split` in `.agents/policy/policy.py`
used to read such a `#` as a comment and drop the rest of the line, which hid the
substitution from every rule but the launch-start rule. Each case here holds a deny or gated
command in a substitution inside one of those constructs, and its decision must be at least
as strict as the bare command's, for the main session and every subagent. A real comment, a
`#` that starts a word outside those constructs, stays a comment.

Following the constructs never judges a line less strictly than reading it without them,
as the policy did before #974: evaluate judges the line both ways whenever following them
changed its reading (NeverWeakerTest, #1026).

What the splitter still reads otherwise than bash (an operator inside `${...}`, `$[...]` or an
extglob group, a quote inside a double-quoted `${...}`, a heredoc or comment that moves the
end of a `$(` body) makes a line with a gated program unreadable, and the line is judged as
bash reads it too (the shared guard, #1058); a gh command whose subcommand xargs supplies is
unreadable (#1083); and every scan stays linear in construct openers (ConstructCostTest).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_split_constructs.py'
"""
import os
import random
import re
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402
from tiers import slow  # noqa: E402

AGENTS = (None, "implementer", "reviewer", "integrator")
CONFIG = {"read_only_agents": ["reviewer"]}

# Deny commands and gated (ask) commands, as the bare command is judged.
COMMANDS = (
    "git add .",
    "docker rm -f web",
    "git push origin HEAD:refs/heads/dev",
    "git push origin --delete feat/old",
)

# Each construct, with `{s}` where a substitution goes after a `#` or a `<<` inside it.
CONSTRUCTS = (
    "echo ${{x:- # {s}}}",
    "echo ${{x:-# {s}}}",
    "echo ${{x:+ # {s}}}",
    "echo ${{x:- <<E {s}}}",
    "echo ${{x:- ${{y:- # {s}}}}}",
    "echo $[ 1 # {s} ]",
    "echo $[ 1 <<E {s} ]",
    "(( 1 # {s} ))",
    "(( 1 <<E {s} ))",
    "x=1; (( x # {s} ))",
    "echo $(( 1 # {s} ))",
    "echo $(( 1 <<E {s} ))",
    "echo @( # {s})",
    "echo ?( # {s})",
    "echo *( # {s})",
    "echo +( # {s})",
    "echo !( # {s})",
    "echo a@( # {s})",
    "echo @(a| # {s})",
    "case a in !( # {s})) :;; esac",
    'echo "${{x:-" # {s} "}}"',
    'echo ${{x:-"}}" # {s}}}',
    "echo ${{x:-')' # {s}}}",
)

# A `<<` inside a construct opens no heredoc: the next line is a command, not a body.
NEXT_LINE = (
    "(( 1 <<2 ))\n{c}",
    "echo $[1 <<2]\n{c}",
    "echo $((1 <<2))\n{c}",
    "echo ${{x:-<<E}}\n{c}",
    "echo @(<<E)\n{c}",
    "cat <<'E' ${{x:-\n$({c})}}\nE",
)

# Real comments, outside every construct: the text after them never runs.
COMMENTS = (
    "echo hi # $(git add .)",
    "echo ${x} # $(git add .)",
    "echo $[1] # $(git add .)",
    "(( 1 )) # $(git add .)",
    "echo $((1)) # $(git add .)",
    "echo @(a) # $(git add .)",
    "echo ${x:-a} # git add .",
    "echo \"${x:-a}\" # git push origin HEAD:refs/heads/dev",
)

# The word lexer (`_lex_scan`) reads the same constructs: a `#` that begins a word inside one
# starts no comment, so the arguments after the construct are still words of the command.
# Each deny or gated command is split around a construct: (words before, words after). A
# word that expands before the subcommand (`git ${x} add .`) is judged on its own rules,
# with or without a `#` in it, so the construct stands after the subcommand here.
LEXER_COMMANDS = (
    ("git add", "."),
    ("docker rm", "-f web"),
    ("docker rm -f", "web"),
    ("git push origin", "HEAD:refs/heads/dev"),
    ("git push", "origin HEAD:refs/heads/dev"),
    ("git push origin", "--delete feat/old"),
    ("git push origin --delete", "feat/old"),
)
LEXER_CONSTRUCTS = (
    "${x:- #}",
    "${x:- # }",
    "${x:-#}",
    "${x:- ${y:- #}}",
    '"${x:-" # "}"',
    '${x:-")" #}',
    "${x:-')' #}",
    "$[ 1 # ]",
    "$(( 1 # ))",
)
EXTGLOB_CONSTRUCTS = (
    "@(a| #)",
    "?( #)",
    "*( #)",
    "+( #)",
    "!( #)",
    "a@( #)",
    "@(a|${x:- #})",
)
# _split reads the parentheses and `|` of an extglob group as operators, so an argument
# after the group leaves its simple command, with or without a `#` in it (`git add @(a) .`,
# `git push origin ?(a) HEAD:refs/heads/dev`): the line is judged again with each construct
# read as one word, and kept unreadable for a gated program (#1058). `docker rm` is denied on
# any of its segments.
EXTGLOB_SPLIT = tuple(c for c in LEXER_COMMANDS if c[0].startswith("git"))
# Each construct the lexer reads to its end, with a word after it.
LEXER_WORDS = LEXER_CONSTRUCTS + EXTGLOB_CONSTRUCTS + ("(( 1 # ))", "((x # 2))")


def substitutions(command):
    return ("$(%s)" % command, "`%s`" % command)


def nested_substitutions(command):
    """Every substitution `_split` finds in `command`, and in those, as `_commands` recurses."""
    found, pending = [], [command]
    while pending:
        subs = policy._split(pending.pop())[1]
        found.extend(subs)
        pending.extend(subs)
    return found


def decide(command, agent):
    return policy.evaluate(command, CONFIG, agent=agent, project=None)


def strictness(command, agent):
    return policy._PRECEDENCE[decide(command, agent).action]


class ConstructSubstitutionTest(unittest.TestCase):
    """A substitution after a `#` or a `<<` inside a construct is judged like the bare command."""

    def assert_at_least_as_strict(self, line, bare, agent):
        self.assertGreaterEqual(
            strictness(line, agent), strictness(bare, agent),
            "%r for agent %r: %s, the bare %r: %s" % (
                line, agent, decide(line, agent).action, bare, decide(bare, agent).action))

    def test_substitution_inside_each_construct(self):
        for template in CONSTRUCTS:
            for command in COMMANDS:
                for sub in substitutions(command):
                    line = template.format(s=sub)
                    for agent in AGENTS:
                        with self.subTest(line=line, agent=agent):
                            self.assert_at_least_as_strict(line, command, agent)

    def test_bare_commands_are_deny_or_ask(self):
        for command in COMMANDS:
            for agent in AGENTS:
                with self.subTest(command=command, agent=agent):
                    self.assertGreater(strictness(command, agent), 0)

    def test_line_after_a_double_less_than_inside_a_construct(self):
        for template in NEXT_LINE:
            for command in COMMANDS:
                line = template.format(c=command)
                for agent in AGENTS:
                    with self.subTest(line=line, agent=agent):
                        self.assert_at_least_as_strict(line, command, agent)

    def test_split_finds_the_substitution(self):
        for template in CONSTRUCTS:
            line = template.format(s="$(git add .)")
            with self.subTest(line=line):
                self.assertIn("git add .", nested_substitutions(line))


class ConstructWordsTest(unittest.TestCase):
    """A `#` inside a construct drops no word of the command for the word lexer."""

    def assert_at_least_as_strict(self, line, bare, agent):
        ConstructSubstitutionTest.assert_at_least_as_strict(self, line, bare, agent)

    def assert_each_line(self, constructs, commands):
        for construct in constructs:
            for before, after in commands:
                bare = "%s %s" % (before, after)
                line = "%s %s %s" % (before, construct, after)
                for agent in AGENTS:
                    with self.subTest(line=line, agent=agent):
                        self.assert_at_least_as_strict(line, bare, agent)

    def test_arguments_after_each_construct(self):
        self.assert_each_line(LEXER_CONSTRUCTS, LEXER_COMMANDS)

    def test_arguments_after_each_extglob_group(self):
        commands = tuple(c for c in LEXER_COMMANDS if c not in EXTGLOB_SPLIT)
        self.assert_each_line(EXTGLOB_CONSTRUCTS, commands)

    def test_argument_after_an_extglob_group_split_as_operators(self):
        self.assert_each_line(EXTGLOB_CONSTRUCTS, EXTGLOB_SPLIT)

    def test_lexer_reads_the_word_after_each_construct(self):
        for construct in LEXER_WORDS:
            raw = "echo %s last" % construct
            with self.subTest(raw=raw):
                self.assertEqual(policy._lex(raw)[-1][0], "last")

    def test_lexer_reads_a_word_after_a_construct_in_parts(self):
        # The subscript check lexes a command in parts (final=False): the construct state
        # carries from one part to the next, and an opener split across parts still opens.
        for construct in LEXER_WORDS:
            raw = "echo %s last" % construct
            for cut in range(1, len(raw)):
                with self.subTest(raw=raw, cut=cut):
                    lexing = policy._Lexing()
                    policy._lex_scan(raw[:cut], lexing, final=False)
                    rest = raw[lexing.i:]
                    lexing.i = 0
                    self.assertTrue(policy._lex_scan(rest, lexing))
                    last = lexing.words[-1][1]
                    self.assertEqual("".join(ch for ch, _ in last), "last")


class RealCommentTest(unittest.TestCase):
    """A `#` that starts a word outside every construct still starts a comment."""

    def test_comment_after_a_closed_construct(self):
        for line in COMMENTS:
            with self.subTest(line=line):
                # `$((1))` is itself a substitution; none holds the commented text.
                self.assertFalse(any("git" in s for s in nested_substitutions(line)))
                self.assertEqual(decide(line, None).action, "allow")
                self.assertEqual(decide(line, "implementer").action, "allow")

    def test_lexer_comment_after_a_closed_construct(self):
        for construct in ("${x}", "${x:-a}", "$[1]", "@(a)", '"${x}"'):
            raw = "echo %s # tail" % construct
            with self.subTest(raw=raw):
                self.assertEqual(len(policy._lex(raw)), 2)

    def test_heredoc_after_a_closed_construct(self):
        # Once the construct closes, `<<` opens a heredoc again: a quoted body is text.
        line = "echo $[1] ${x}; cat <<'E'\n$(git add .)\nE"
        self.assertEqual(policy._split(line)[1], [])
        self.assertEqual(decide(line, "implementer").action, "allow")


# Expansions that hold a lone `{`, or the `(` of what would be an extglob group outside one:
# bash's parser counts only a nested `${` inside `${...}` and reads no extglob group there, so
# each closes at its first `}` (bash manual, Parameter Expansion; confirmed below with echo).
# Read open longer, a real comment or heredoc body after it would be read as commands, and an
# unbalanced quote in that text would hide the lines after it.
LONE_BRACES = (
    "${x:-{}", "${x-{}", "${x:+{}", "${x:={}", "${x#{}", "${x##{}", "${x%{}", "${x%%{*}",
    "${x/{/a}", "${x//{/a}", "${x/#{/a}", "${x/%{/a}", "${x:-a{b}", "${x:-{{}", '"${x:-{}"',
    "${x:-${y:-{}}", "${x/@(}/w}", "${x/?(}/w}", "${x/+(}/w}", "${x/!(}/w}", "${x/*(}/w}",
    "$[1]${x:-(}",
)
# What follows the expansion: a comment or a heredoc whose text holds an unbalanced quote,
# then the deny or gated command (`{c}`) on a later line, which bash runs.
AFTER_BRACE = (
    " # it's a note\n{c}",
    ' # say "hi\n{c}',
    " # it's a note\n{c}\n# don't",
    ' # say "hi\n{c}\n# "',
    " # a } it's\n{c}\n# don't",
    "; cat <<E\nit's\nE\n{c}",
    '; cat <<E\nsay "hi\nE\n{c}',
    " <<'E'\nit's\nE\n{c}",
)
# A construct the policy may read open longer than bash, whatever it counts: a single quote
# inside a double-quoted `${...}` is a quote to bash's parser, so a `${x` inside it opens
# nothing. Such a line is judged at least as strictly as it was before constructs were
# followed.
OPEN_LONGER = (
    "echo \"${y:-'${x'}\" # a \"}\" it's\n{c}\n# don't",
    "echo \"${y:-'${x'}\"; cat <<E\nit's\nE\n{c}\n# '\"}\"",
)
# Lines that end with a quote or a construct still open, as the policy reads them: bash
# cannot parse them, so the policy cannot know which of their commands run.
OPEN_AT_END = (
    "echo 'x", 'echo "x', "echo $'x", "echo ${x:-a", 'echo "${x:-a', "echo $[1", "(( 1",
    "echo @(a", "git status; echo 'x", "echo 'x\ngit status", "echo $(echo 'x)",
    "echo `echo 'x`", "echo ${x:-{}${y:-a", "echo ${x:-a;b}", "bash -c \"echo 'x\"",
)
# The same lines, closed, and substitutions whose heredoc or comment holds a quote: read as
# before.
CLOSED_AT_END = (
    "echo 'x'", 'echo "x"', "echo $'x'", "echo ${x:-a}", 'echo "${x:-a}"', "echo $[1]",
    "(( 1 ))", "echo ${x:-{}", "echo ${x:-{}${y:-a}", "git status; echo 'x'",
    "git commit -m \"$(cat <<'EOF'\nfix: don't stop (yet\nEOF\n)\"",
    "git commit -m \"$(cat <<EOF\nsay \"hi\nEOF\n)\"",
    "x=$(echo a # it's\n)",
)


def lines(templates, commands, key):
    """(template with `key` replaced by each command, the command) for each pair."""
    return [(template.replace(key, command), command)
            for template in templates for command in commands]


class LoneBraceTest(unittest.TestCase):
    """An expansion closes where bash closes it, so a comment or heredoc after it hides
    nothing (#1026 review)."""

    def assert_at_least_as_strict(self, line, bare, agent):
        ConstructSubstitutionTest.assert_at_least_as_strict(self, line, bare, agent)

    def test_command_after_a_comment_or_heredoc(self):
        for brace in LONE_BRACES:
            for line, command in lines(AFTER_BRACE, COMMANDS, "{c}"):
                line = "echo " + brace + line
                for agent in AGENTS:
                    with self.subTest(line=line, agent=agent):
                        self.assert_at_least_as_strict(line, command, agent)

    def test_split_reads_the_comment(self):
        # _split still reads a parenthesis inside a construct as an operator (see
        # EXTGLOB_SPLIT), so only the comment and the next line are checked.
        for brace in LONE_BRACES:
            line = "echo %s # it's a note\ngit add ." % brace
            with self.subTest(line=line):
                segments = policy._split(line)[0]
                self.assertEqual(segments[-1], "git add .")
                self.assertFalse(any("note" in segment for segment in segments))

    def test_command_after_a_construct_read_open_longer(self):
        for line, command in lines(OPEN_LONGER, COMMANDS, "{c}"):
            for agent in AGENTS:
                with self.subTest(line=line, agent=agent):
                    self.assert_at_least_as_strict(line, command, agent)


class OpenAtEndTest(unittest.TestCase):
    """A line that ends with a quote or a construct still open is unreadable: the main
    session is asked, and every subagent denied."""

    def test_open_line_is_unreadable(self):
        for line in OPEN_AT_END:
            for agent in AGENTS:
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent).action,
                                     "ask" if agent is None else "deny")
            with self.subTest(line=line, reason=True):
                self.assertEqual(decide(line, None).reason, policy.OPEN_LINE_REASON)

    def test_closed_line_is_read(self):
        for line in CLOSED_AT_END:
            for agent in (None, "implementer"):
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent).action, "allow")


# Lines that end inside an unclosed `$((`, `$(`, `${` or `$[` whose text holds a `<<` or a
# `#` and an unclosed quote, with the deny or gated command last (#1026 review): bash cannot
# parse them. An unclosed `$((` once lost its last word to the `)` added to read its body as
# `((...))`, and was taken for a commit message heredoc whose end says nothing.
UNCLOSED_OPENERS = ("$((", "$(( 1 + ", "$(", "$( (", "${x:-", "${", "$[")
UNCLOSED_HIDERS = ("<<'E ", "<<E '", '<<E "', "<<'E\n", "<<E\n'", " # it's ", ' # "\n')
UNCLOSED_LINES = tuple(
    prefix + opener + hider + command
    for prefix in ("echo ", "x=")
    for opener in UNCLOSED_OPENERS for hider in UNCLOSED_HIDERS for command in COMMANDS)
# The commands agents run every day, judged as before constructs were followed.
DAILY = {
    "git commit -F /tmp/msg.txt": "allow",
    "git commit -m \"fix: don't stop\"": "allow",
    "git commit -m \"$(cat <<'EOF'\nfix(policy): don't stop (yet)\n\nIt's done.\nEOF\n)\"":
        "allow",
    "gh pr comment 1026 --body-file docs/drafts/prs/verdict.md": "allow",
    "cat > docs/drafts/prs/verdict.md <<'EOF'\nUse `x` and `${y}`; it's fine.\n\n"
    "REVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: abc\nEOF": "allow",
    "python3 -m unittest discover -s .agents/policy/tests -p 'test_policy.py'": "allow",
    "printf '%s\\n' 'it'\\''s'": "allow",
    "echo ${HOME} $((1 + 2)) $[3]": "allow",
}


def untracked(command, agent):
    """The decision on `command` read without following the constructs, as before #974."""
    previous = tuple(getattr(policy._lexed, name, None)
                     for name in ("words", "quotings", "reading"))
    policy._lexed.words, policy._lexed.quotings = {}, {}
    policy._lexed.reading = policy._Reading(False)
    try:
        return policy._evaluate(command, CONFIG, (), None, None, agent, None, None)
    finally:
        policy._lexed.words, policy._lexed.quotings, policy._lexed.reading = previous


def every_class():
    """The lines of every class above, with the commands they hold."""
    found = list(UNCLOSED_LINES) + list(DAILY) + list(OPEN_AT_END) + list(CLOSED_AT_END)
    found += [c.format(s=s) for c in CONSTRUCTS for command in COMMANDS
              for s in substitutions(command)]
    found += [n.format(c=command) for n in NEXT_LINE for command in COMMANDS]
    found += [line for line, _ in lines(OPEN_LONGER, COMMANDS, "{c}")]
    found += ["echo " + brace + line for brace in LONE_BRACES
              for line, _ in lines(AFTER_BRACE[:2], COMMANDS, "{c}")]
    return found


def fuzz(count, seed):
    """`count` random lines of construct openers, closers, heredocs, comments, quotes and
    operators around one or two deny or gated commands."""
    rnd = random.Random(seed)
    atoms = ("$((", "$(", "${", "${x:-", "$[", "((", "@(", "!(", "))", ")", "}", "]", "<<",
             "<<'E'", "<<E", "\nE\n", "E", "#", " # ", "'", '"', "\n", ";", "&&", "|", " ",
             "echo ", "x=", "{", "(", "`", "$'", "\\", "1", "<<<", "eval ", "bash -c ")
    found = []
    for _ in range(count):
        parts = [rnd.choice(atoms) for _ in range(rnd.randint(1, 10))]
        for _ in range(rnd.randint(1, 2)):
            parts.insert(rnd.randint(0, len(parts)), rnd.choice(COMMANDS))
        found.append("".join(parts))
    return found


class NeverWeakerTest(unittest.TestCase):
    """Following the constructs never judges a line less strictly than reading it without
    them, as the policy did before #974: evaluate judges the line both ways whenever
    following them changed anything (#1026 review)."""

    def assert_no_weaker(self, line, agent):
        before = untracked(line, agent)
        self.assertGreaterEqual(
            strictness(line, agent), policy._PRECEDENCE[before.action],
            "%r for agent %r: %s, without constructs: %s" % (
                line, agent, decide(line, agent).action, before.action))

    def test_unclosed_construct_with_a_hidden_quote(self):
        for line in UNCLOSED_LINES:
            for agent in AGENTS:
                with self.subTest(line=line, agent=agent):
                    self.assert_no_weaker(line, agent)

    def test_unclosed_construct_is_unreadable(self):
        for line in UNCLOSED_LINES:
            for agent in AGENTS:
                with self.subTest(line=line, agent=agent):
                    self.assertIn(decide(line, agent).action,
                                  ("ask", "deny") if agent is None else ("deny",))

    def test_unclosed_arithmetic_keeps_its_text(self):
        for line in ("echo $((1 <<'E git add .", "echo $(( 1 + # it's git add ."):
            with self.subTest(line=line):
                self.assertEqual(policy._split(line)[1], [line[7:]])
        self.assertEqual(policy._split("echo $((1 # x))")[1], ["((1 # x))"])

    def test_every_class(self):
        for line in every_class():
            for agent in AGENTS:
                with self.subTest(line=line, agent=agent):
                    self.assert_no_weaker(line, agent)

    def test_random_lines(self):
        for line in fuzz(1500, 1026):
            for agent in AGENTS:
                with self.subTest(line=line, agent=agent):
                    self.assert_no_weaker(line, agent)

    def test_daily_commands(self):
        for line, action in DAILY.items():
            for agent in (None, "implementer", "integrator"):
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent).action, action)
                    self.assertEqual(decide(line, agent), untracked(line, agent))

    def test_judged_twice_when_constructs_change_the_reading(self):
        calls = []
        evaluate = policy._evaluate

        def counted(*args):
            calls.append(policy._lexed.reading.tracked)
            return evaluate(*args)

        cases = {
            "git status": [True],
            "git commit -m \"fix: don't stop\"": [True],
            "echo ${x}": [True, False],
            "echo $((1))": [True, False],
            "echo $[1]": [True, False],
            # An operator inside a construct, or a substitution bash ends elsewhere, adds the
            # reading as bash reads them (#1058).
            "echo @(a)": [True, False, True],
            "echo ${x:-a;b}": [True, False, True],
            "x=$(cat <<'E'\n)'\nE\n)": [True, True],
            # An unclosed `$((` keeps its text: read as without constructs, and open.
            "echo $((1 <<'E git add .": [True],
            "echo $((1 ${x} <<'E git add .": [True, False],
            "git commit -m \"$(cat <<'EOF'\nit's\nEOF\n)\"": [True, False],
        }
        policy._evaluate = counted
        try:
            for line, expected in cases.items():
                with self.subTest(line=line):
                    calls.clear()
                    decide(line, "implementer")
                    self.assertEqual(calls, expected)
        finally:
            policy._evaluate = evaluate


def clear_caches():
    """Empty the policy's memoized helpers, so every measured run does the work a first call
    does: a cache hit would hide a quadratic scan behind the fewest seconds of RUNS."""
    for value in vars(policy).values():
        if callable(getattr(value, "cache_clear", None)):
            value.cache_clear()


# The files whose executed lines count as work: the policy, and this module for the planted
# quadratic helper of ConstructCostSelfCheckTest.
COUNTED_FILES = frozenset((policy._lex_scan.__code__.co_filename,
                           clear_caches.__code__.co_filename))


def counted_work(run):
    """The Python lines of COUNTED_FILES that `run()` executes, and the lexer steps it takes.

    Both are counts of what the code does, not of how long the host took to do it, so the
    load on the host cannot change them (#1287)."""
    lines = 0

    def line(frame, event, arg):
        nonlocal lines
        if event == "line":
            lines += 1
        return line

    def call(frame, event, arg):
        return line if frame.f_code.co_filename in COUNTED_FILES else None

    clear_caches()
    policy._lex_steps = 0
    previous = sys.gettrace()
    sys.settrace(call)
    try:
        run()
    finally:
        sys.settrace(previous)
    return lines, policy._lex_steps


def cpu_seconds(run):
    """The processor time `run()` takes in this process: time spent waiting for a processor
    another job holds is not counted, unlike the wall clock."""
    clear_caches()
    start = time.process_time()
    run()
    return time.process_time() - start


# The cost tests measure how the work scales: the slow tier (#1617), which runs on every change
# to .agents/policy/.
@slow
class ConstructCostTest(unittest.TestCase):
    """Following the constructs keeps _split and the word lexer linear in the command: a line
    of construct openers SCALE times as long takes about SCALE times the work.

    The deterministic counts decide (#1287): the Python lines the policy executes and the
    lexer steps, each at most SCALE times the count of the shorter line plus a constant, where
    a quadratic scan takes SCALE squared times. The processor time is only a backstop for a
    quadratic scan inside a C routine (a regular expression, a slice), which runs no Python
    line: its bound is twice the linear ratio, half the quadratic one, so it fails only when
    the time grows by more than a factor of two above linear."""

    SHAPES = {
        "parameter openers": lambda n: "echo " + "${x:-" * n + " # git add .",
        "arithmetic openers": lambda n: "echo " + "$[" * n + " # git add .",
        "arithmetic commands": lambda n: "((" * n + " # git add .",
        "extglob openers": lambda n: "echo " + "@(" * n + " # git add .",
        "closed constructs": lambda n: "echo " + "${x:- #} @(a| #) $[1 #] " * n + "x",
        "quoted openers": lambda n: 'echo "' + "${x:-" * n + '" # git add .',
        # The shapes the review of PR #1026 found quadratic, and a line of unclosed `${`
        # (#1058).
        "subscripts after an opener": lambda n: "echo ${x:-" + "a[" * n,
        "subscript assignments after an opener": lambda n: "echo ${x:-" + "a[1]=$" * n,
        "quoted arithmetic openers": lambda n: 'echo "' + "${x:-$[" * n,
        "unclosed parameters": lambda n: "echo " + "${" * n,
        "operators in constructs": lambda n: "git add " + "${x:-;} @(a|b) $[0|0] " * n + ".",
    }
    # Openers in the shorter line counted, and in the shorter line timed: a count does not
    # vary, so a shorter line shows a quadratic as surely and traces faster.
    COUNTED = 50
    COUNT = 200
    SCALE = 4
    RUNS = 3

    def assert_scales(self, name, sized):
        """`sized(n)` returns the call measured on n openers. On SCALE times the openers, its
        line and lexer step counts are at most SCALE times those on COUNTED plus 200, and its
        processor time, the fewest seconds of RUNS calls each, under twice SCALE times that on
        COUNT."""
        few_lines, few_steps = counted_work(sized(self.COUNTED))
        many_lines, many_steps = counted_work(sized(self.SCALE * self.COUNTED))
        self.assertLessEqual(many_lines, self.SCALE * few_lines + 200,
                             "%s: %d then %d lines" % (name, few_lines, many_lines))
        self.assertLessEqual(many_steps, self.SCALE * few_steps + 200,
                             "%s: %d then %d lexer steps" % (name, few_steps, many_steps))
        small, large = sized(self.COUNT), sized(self.SCALE * self.COUNT)
        few = many = float("inf")
        for _ in range(self.RUNS):
            # In turns, so a burst of load slows both sizes alike.
            few = min(few, cpu_seconds(small))
            many = min(many, cpu_seconds(large))
        # A linear scan takes SCALE times the seconds and a quadratic one SCALE squared:
        # the bound leaves a factor of two of noise on either side.
        self.assertLess(many, 2 * self.SCALE * few + 0.05,
                        "%s: %.4fs then %.4fs" % (name, few, many))

    def assert_linear(self, prepare, shapes=None):
        """Each shape scales linearly in its openers; `prepare(command)` returns the call
        measured, so parsing done before it is not counted."""
        for name, make in (shapes or self.SHAPES).items():
            with self.subTest(shape=name):
                self.assert_scales(name, lambda n, make=make: prepare(make(n)))

    @staticmethod
    def calling(run):
        """A `prepare` for assert_linear that measures `run(command)` whole."""
        return lambda command: lambda: run(command)

    @staticmethod
    def launch(command):
        """The launch-start helpers on `command`, its commands parsed outside the call."""
        commands = policy._line_commands(command)

        def run():
            policy._launch_text_line(command, commands)
            policy._launch_starts(command, commands)
        return run

    def test_split_is_linear_in_construct_openers(self):
        self.assert_linear(self.calling(policy._split))

    def test_lexer_is_linear_in_construct_openers(self):
        self.assert_linear(self.calling(policy._lex))

    def test_evaluation_is_linear_in_construct_openers(self):
        self.assert_linear(self.calling(lambda command: decide(command, "implementer")))

    def test_main_session_evaluation_is_linear_in_construct_openers(self):
        self.assert_linear(self.calling(lambda command: decide(command, None)))

    def test_launch_start_helpers_are_linear_in_construct_openers(self):
        self.assert_linear(self.launch)

    def test_parameter_transformation_scan_is_linear(self):
        # A regular expression that retries `\$\{[^}]*@` at each `${` reads a line of
        # unclosed ones once per opener (#1027); the scan reads it once.
        def scan(command):
            return lambda: self.assertFalse(policy._parameter_transformation(command))

        self.assert_linear(scan, {"unclosed parameters": lambda n: "cat " + "${" * (40 * n)})

    def test_parameter_transformation_is_found(self):
        for command, found in (("echo ${x@P}", True), ("echo ${x:-a@b}", True),
                               ("echo ${x} a@b", False), ("echo ${x", False),
                               ("echo ${x}@", False), ("echo $x@P", False),
                               ("echo ${a}${b@Q}", True), ("echo ${{x}@", False)):
            with self.subTest(command=command):
                self.assertEqual(policy._parameter_transformation(command), found)

    def test_parameter_transformation_matches_the_old_expression(self):
        old = re.compile(r"\$\{[^}]*@")
        rnd = random.Random(1058)
        for _ in range(3000):
            command = "".join(rnd.choice(("$", "{", "}", "@", "x", "${", " ", "\n"))
                              for _ in range(rnd.randint(0, 12)))
            with self.subTest(command=command):
                self.assertEqual(policy._parameter_transformation(command),
                                 bool(old.search(command)))


def quadratic_openers(command):
    """A deliberately quadratic helper: for each `${`, read every `${` before it again."""
    openers = [i for i in range(len(command)) if command.startswith("${", i)]
    pairs = 0
    for index in range(len(openers)):
        for _ in openers[:index]:
            pairs += 1
    return pairs


@slow
class ConstructCostSelfCheckTest(unittest.TestCase):
    """The cost checks catch a quadratic scan on every run, whatever the load (#1287)."""

    SHAPES = {"unclosed parameters": ConstructCostTest.SHAPES["unclosed parameters"]}

    @staticmethod
    def checker():
        # A test not run by a runner: a failure inside its subTest raises.
        return ConstructCostTest("test_launch_start_helpers_are_linear_in_construct_openers")

    @staticmethod
    def planting(helper):
        """The policy with `helper` run on each line the parameter transformation scan reads,
        inside the launch-start helpers."""
        transformation = policy._parameter_transformation

        def planted(command):
            helper(command)
            return transformation(command)
        return mock.patch.object(policy, "_parameter_transformation", planted)

    def test_planted_quadratic_fails_on_the_line_count(self):
        # The line count, checked before any time is taken, fails on every run.
        with self.planting(quadratic_openers):
            with self.assertRaisesRegex(AssertionError,
                                        r"unclosed parameters: \d+ then \d+ lines"):
                self.checker().assert_linear(ConstructCostTest.launch, self.SHAPES)

    def test_planted_linear_scan_passes(self):
        # A second linear pass over the line keeps the counts within the bound.
        with self.planting(lambda command: [c for c in command if c == "$"]):
            self.checker().assert_linear(ConstructCostTest.launch, self.SHAPES)

    def test_reverted_1027_fails_on_processor_time(self):
        # The expression #1027 replaced is quadratic inside the regular expression engine,
        # which runs no Python line: the processor time backstop fails, at SCALE squared
        # times the seconds against a bound of twice SCALE.
        old = re.compile(r"\$\{[^}]*@")
        with mock.patch.object(policy, "_parameter_transformation",
                               lambda command: bool(old.search(command))):
            with self.assertRaisesRegex(AssertionError,
                                        r"unclosed parameters: [\d.]+s then [\d.]+s"):
                self.checker().test_parameter_transformation_scan_is_linear()


def unreadable(test, line, bare=None):
    """Assert that `line` is judged unreadable: the main session asked (or denied), every
    subagent denied, and each at least as strictly as the bare command, when given."""
    for agent in AGENTS:
        with test.subTest(line=line, agent=agent):
            action = decide(line, agent).action
            test.assertIn(action, ("ask", "deny") if agent is None else ("deny",),
                          "%r for agent %r: %s" % (line, agent, action))
            if bare is not None:
                test.assertGreaterEqual(strictness(line, agent), strictness(bare, agent),
                                        "%r for agent %r: %s, the bare %r: %s" % (
                                            line, agent, action, bare,
                                            decide(bare, agent).action))


# Constructs that hold an operator bash keeps in the word (`;`, `|`, `&`, a parenthesis, a
# newline): _split reads it as an operator, so the words after the construct leave their
# simple command (#1027, #1058).
OPERATOR_CONSTRUCTS = (
    "${x:-;}", "${x:-a|b}", "${x:-a&b}", "${x:-(}", "${x:-)}", "${x/@(a|b)/c}", "$[0|0]",
    "$[1&1]", "@(a)", "?(a|b)", "*(a;b)", "+(a&b)", "!(a)", "a@(b|c)", "@(a|${x:-;})",
    "${x:-\n}",
)
# Extglob groups in lines that name no gated program: read as before (a `${...}` or `$[...]`
# split at its operator leaves its segment open, which is unreadable on any line).
NOT_GATED = ("echo @(a|b) x", "ls ?(a|b)", "echo a@(b|c) x", "echo !(a) x", "ls *(a;b) x",
             "echo +(a&b)", "echo @(a|${x:-b}) x")


class OperatorInConstructTest(unittest.TestCase):
    """An operator inside a construct leaves no word of a gated command out of it: the line
    is judged with the construct read as one word too, and a gated program on it makes it
    unreadable (#1058)."""

    def assert_at_least_as_strict(self, line, bare, agent):
        ConstructSubstitutionTest.assert_at_least_as_strict(self, line, bare, agent)

    def test_arguments_after_an_operator_in_a_construct(self):
        ConstructWordsTest.assert_each_line(self, OPERATOR_CONSTRUCTS, LEXER_COMMANDS)

    def test_operator_in_a_construct_is_unreadable(self):
        for construct in OPERATOR_CONSTRUCTS:
            for before, after in LEXER_COMMANDS:
                unreadable(self, "%s %s %s" % (before, construct, after),
                           "%s %s" % (before, after))

    def test_operator_in_a_construct_inside_a_substitution(self):
        for construct in ("@(a)", "${x:-;}", "$[0|0]"):
            for before, after in LEXER_COMMANDS:
                bare = "%s %s" % (before, after)
                for sub in substitutions("%s %s %s" % (before, construct, after)):
                    unreadable(self, "echo " + sub, bare)

    def test_operator_in_a_construct_after_a_gated_command(self):
        # Any gated program on the line counts, before or after the construct.
        for line in ("git status; echo @(a|b)", "echo ${x:-;}; gh pr view 1",
                     "docker ps && echo $[0|0]", "make test | grep +(a|b)"):
            unreadable(self, line)

    def test_line_without_a_gated_program_is_read_as_before(self):
        for line in NOT_GATED:
            for agent in (None, "implementer", "integrator"):
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent).action, "allow")

    def test_constructs_without_operators_are_read_as_before(self):
        for line in ("git log ${b}", 'git commit -m "${m:-x}"',
                     "git commit -m \"v$((n + 1))\"", "git log -n $[1 + 2]",
                     "git diff -- ${f#./}", "gh pr view ${n}", "(( n = 1 )); git status",
                     "git status; (( n | 1 ))", "docker ps -q -f name=${p}",
                     "make test ARGS=\"${a:-x;y}\""):
            for agent in (None, "implementer", "integrator"):
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent).action, "allow")

    def test_the_reason_names_the_construct(self):
        reason = decide("git status ${x:-a|b}", "implementer").reason
        self.assertIn("${x:-a|b}"[:5], reason)
        self.assertIn("#1058", reason)


# A quote nested in a double-quoted `${...}`: bash's parser reads it as a quote, _split as
# text, so the policy may read a construct open past bash's end, or a quote closed where bash
# opens one (#1027). `{c}` is the deny or gated command.
NESTED_QUOTES = OPEN_LONGER + (
    "echo \"${y:-\"}\"}\" # it's\n{c}\n# don't",
    "echo \"${y:-'}'}\" # it's\n{c}\n# don't",
    "echo \"${y:-${z:-\"}\"}}\" # it's\n{c}\n# don't",
)
# A `$(` body that holds a heredoc or a comment with a quote or a `)`: _closing_paren reads
# neither, so the end it finds is not bash's, and a command after it hides (#1027).
SUBSTITUTION_BODIES = (
    "x=$(cat <<'E'\n)'\nE\n{c} # '\n)",
    "x=$(cat <<'E'\n)\nE\n{c}\n)",
    "x=$(cat <<E\n)'\nE\n{c} # '\n)",
    "x=$(cat <<-'E'\n\t)'\n\tE\n{c} # '\n)",
    "x=$(echo a # )'\n{c} # '\n)",
    "x=$(echo a # it's\n{c}\n)",
    "echo $(cat <<'E'\n)'\nE\n{c} # '\n) done",
    "echo \"$(cat <<'E'\n)\"'\nE\n{c} # '\n)\"",
    "git commit -m \"$(cat <<'E'\nit's\nE\n{c}\n)\"",
    "git commit -m \"$(cat <<'E'\n1) a\nE\n{c}\n)\"",
    "git commit -m \"$(cat <<'E'\n)'\nE\n{c} # '\n)\"",
    "git commit -m \"$(echo a # it's\n{c}\n)\"",
    "echo $(echo $(cat <<'E'\n)'\nE\n{c} # '\n))",
    "echo `cat <<'E'`; x=$(cat <<'E'\n)'\nE\n{c} # '\n)",
)
# The commit message heredoc forms agents write every day, with a quote, an unbalanced
# parenthesis, or a comment sign in the message, alone or before another command: allowed.
COMMIT_FORMS = (
    "git commit -m \"$(cat <<'EOF'\nfix(policy): don't stop (yet)\n\nIt's done.\nEOF\n)\"",
    "git commit -m \"$(cat <<'EOF'\nfix: stop\n\n1) one\n2) two\nEOF\n)\"",
    "git commit -m \"$(cat <<'EOF'\nfix: stop (#12\n\nCloses #12; it's done.\nEOF\n)\"",
    "git commit -m \"$(cat <<EOF\nfix: don't stop\nEOF\n)\"",
    "git commit -m \"$(cat <<-'EOF'\n\tfix: don't stop\n\tEOF\n)\"",
    "git commit -m \"$(cat <<'EOF'\nfix: don't stop\nEOF\n)\" && git status",
    "git commit -m \"$(cat <<'EOF'\nfix: a) b\nEOF\n)\" -- README.md",
)


class SubstitutionBodyTest(unittest.TestCase):
    """A quote nested in a double-quoted `${...}`, and a heredoc or comment in a `$(` body,
    make a line with a gated program unreadable, and the daily commit message forms stay
    allowed (#1058)."""

    def test_command_after_a_quote_in_a_double_quoted_expansion(self):
        for line, command in lines(NESTED_QUOTES, COMMANDS, "{c}"):
            unreadable(self, line, command)

    def test_command_after_a_heredoc_or_comment_in_a_substitution(self):
        for line, command in lines(SUBSTITUTION_BODIES, COMMANDS, "{c}"):
            unreadable(self, line, command)

    def test_commit_message_forms_stay_allowed(self):
        for line in COMMIT_FORMS:
            for agent in (None, "implementer", "integrator"):
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent).action, "allow")

    def test_commit_message_form_before_a_gated_command(self):
        # The command after the substitution is read where bash reads it.
        form = "git commit -m \"$(cat <<'EOF'\nfix: don't stop\nEOF\n)\" && "
        for command in COMMANDS:
            for agent in AGENTS:
                with self.subTest(command=command, agent=agent):
                    self.assertGreaterEqual(strictness(form + command, agent),
                                            strictness(command, agent))

    def test_quotes_outside_an_expansion_are_read_as_before(self):
        for line in ("git commit -m \"fix: ${x}'s\"", "git commit -m \"it's ${x:-a}\"",
                     "echo \"${x:-a}\" 'b' && git status", "gh pr view \"${n}\"",
                     "x=$(git rev-parse HEAD) && git status",
                     "x=$(echo a # note\n) && git status"):
            for agent in (None, "implementer"):
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent).action, "allow")


class XargsGhTest(unittest.TestCase):
    """A gh command whose subcommand words xargs supplies is unreadable; one whose subcommand
    the line names is judged as before (#1083)."""

    def test_xargs_supplies_the_subcommand(self):
        for line in ("echo merge | xargs gh pr", "echo pr merge 1 | xargs gh",
                     "xargs gh pr < file", "xargs gh", "xargs -n 2 gh issue",
                     "echo merge 1 | xargs -r gh pr", "echo close 3 | xargs gh -R o/r issue",
                     "find . -name x | xargs gh release", "xargs gh --repo o/r pr"):
            unreadable(self, line, "gh pr merge 1")

    def test_complete_subcommand_keeps_its_decision(self):
        for line in ("xargs gh pr view", "xargs gh issue view", "echo 1 | xargs gh pr view",
                     "echo 1 | xargs gh pr checks", "xargs gh status",
                     "xargs gh pr view --json number"):
            for agent in (None, "implementer", "integrator"):
                with self.subTest(line=line, agent=agent):
                    self.assertEqual(decide(line, agent).action, "allow")

    def test_typed_subcommand_without_xargs_keeps_its_decision(self):
        for line, action in (("gh pr", "allow"), ("gh", "allow"), ("gh pr merge 1", "ask")):
            with self.subTest(line=line):
                self.assertEqual(decide(line, None).action, action)


@unittest.skipUnless(shutil.which("bash"), "bash is not installed")
class BashReadsTheConstructTest(unittest.TestCase):
    """bash runs the substitution in each construct: the shapes above are real, not guesses."""

    SHAPES = (
        "echo ${x:- # $(echo RAN >&2)}",
        "echo $[ 1 # $(echo RAN >&2) ]",
        "(( 1 # $(echo RAN >&2) )); :",
        "echo @( # $(echo RAN >&2))",
        "echo ?( # `echo RAN >&2`)",
        "echo ${x:- <<E $(echo RAN >&2)}",
        'echo "${x:-" # $(echo RAN >&2) "}"',
        "cat <<'E' ${x:-\n$(echo RAN >&2)}\nE",
        "echo @(<<E)\necho RAN >&2",
        # A heredoc or comment in a `$(` body hides no command from bash (#1058).
        "x=$(cat <<'E'\n)'\nE\necho RAN >&2 # '\n)",
        "x=$(echo a # )'\necho RAN >&2 # '\n)",
        "echo \"$(cat <<'E'\n1) a\nE\necho RAN >&2\n)\"",
        # A quote nested in a double-quoted `${...}` is a quote to bash (#1058).
        "echo \"${y:-\"}\"}\" # it's\necho RAN >&2\n# don't",
    )
    # An expansion with a lone `{` closes at its first `}`: the comment after it is one.
    CLOSES = tuple("echo %s # it's\necho RAN >&2" % brace for brace in LONE_BRACES)
    # A `#` inside a construct drops no later word: bash passes `last` to the command.
    WORDS = (
        "printf '%s\\n' ${x:- #} last >&2",
        "printf '%s\\n' @(a| #) last >&2",
        "printf '%s\\n' \"${x:-\" # \"}\" last >&2",
        # An operator inside a construct stays in its word (#1058).
        "printf '%s\\n' ${x:-a;b} last >&2",
        "printf '%s\\n' $[0|0] last >&2",
        "printf '%s\\n' ${x/@(a|b)/c} last >&2",
    )

    def test_bash_runs_each_substitution(self):
        env = {k: v for k, v in os.environ.items() if k not in ("BASH_ENV", "ENV")}
        for shape in self.SHAPES:
            with self.subTest(shape=shape):
                run = subprocess.run(
                    ["bash", "-O", "extglob", "-c", "shopt -s extglob\n" + shape],
                    capture_output=True, text=True, env=env, timeout=30)
                self.assertIn("RAN", run.stderr)

    def test_bash_closes_each_expansion_at_its_first_brace(self):
        env = {k: v for k, v in os.environ.items() if k not in ("BASH_ENV", "ENV")}
        for shape in self.CLOSES:
            with self.subTest(shape=shape):
                run = subprocess.run(
                    ["bash", "-O", "extglob", "-c", "shopt -s extglob\n" + shape],
                    capture_output=True, text=True, env=env, timeout=30)
                self.assertIn("RAN", run.stderr)

    def test_bash_passes_the_word_after_each_construct(self):
        env = {k: v for k, v in os.environ.items() if k not in ("BASH_ENV", "ENV")}
        for shape in self.WORDS:
            with self.subTest(shape=shape):
                run = subprocess.run(
                    ["bash", "-O", "extglob", "-c", "shopt -s extglob\n" + shape],
                    capture_output=True, text=True, env=env, timeout=30)
                self.assertIn("last", run.stderr.split())


if __name__ == "__main__":
    unittest.main()
