"""Tests for scripts/job_log.py, the bounded, escape-stripped reader of one CI job's log (#1714).

A fake `gh` on PATH serves the log from a file, byte for byte, so no test calls GitHub. A test
whose log holds a carriage return or bytes that are not UTF-8 runs the script and the fake as
real processes: the in-process harness reads output as text, which turns a carriage return into
a line break before the script sees it.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

from python_fake import write_python_fake
from script_harness import run_script

REPO_ROOT = Path(__file__).resolve().parents[3]
HELPER = REPO_ROOT / "scripts" / "job_log.py"
JOB = "127003854281"
LOG_PATH = "repos/{owner}/{repo}/actions/jobs/" + JOB + "/logs"
# gh 2.99 refuses to print a response holding escape sequences without this option; the reader
# captures the output and strips them itself.
LOG_CALL = ["api", "--allow-escape-sequences", LOG_PATH]
ESC, BEL, CSI_8BIT, OSC_8BIT, ST_8BIT = "\x1b", "\x07", "\x9b", "\x9d", "\x9c"

FAKE_GH = textwrap.dedent('''\
    import json, os, subprocess, sys, time
    with open(os.environ["FAKE_GH_CALLS"], "a") as f:
        f.write(json.dumps(sys.argv[1:]) + "\\n")
    held = os.environ.get("FAKE_GH_CHILD")
    if held:
        # A child that outlives gh and keeps gh's two pipes open, as a credential helper may.
        subprocess.Popen([sys.executable, "-c", "import sys, time; time.sleep(float(sys.argv[1]))",
                          held])
    time.sleep(float(os.environ.get("FAKE_GH_SLEEP", "0")))
    failure = os.environ.get("FAKE_GH_FAILURE")
    if failure:
        sys.stderr.write(failure)
        sys.exit(1)
    if os.environ.get("FAKE_GH_OLD") and "--allow-escape-sequences" in sys.argv:
        # A gh from before the option, as cobra reports an unknown flag.
        sys.stderr.write("unknown flag: --allow-escape-sequences\\n\\nUsage:  gh api <endpoint>\\n")
        sys.exit(1)
    with open(os.environ["FAKE_GH_BODY"], "rb") as f:
        sys.stdout.buffer.write(f.read())
''')


def numbered(count):
    """A log of `count` lines, `line 1` to `line <count>`, as GitHub ends them."""
    return "".join(f"line {number}\r\n" for number in range(1, count + 1))


def load_helper():
    """The script as a module of its own, for the tests that call one of its functions."""
    spec = importlib.util.spec_from_file_location("job_log_under_test", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class JobLogCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH)
        self.cwd = self.tmp / "cwd"
        self.cwd.mkdir()
        self.calls_file = self.tmp / "calls.log"
        self.calls_file.write_text("")
        self.env = {**os.environ,
                    "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
                    "FAKE_GH_CALLS": str(self.calls_file),
                    "FAKE_GH_BODY": str(self.tmp / "body.log")}
        self.env.pop("FAKE_GH_FAILURE", None)
        self.env.pop("FAKE_GH_OLD", None)
        self.env.pop("FAKE_GH_SLEEP", None)
        self.env.pop("FAKE_GH_CHILD", None)

    def serve(self, log):
        (self.tmp / "body.log").write_bytes(log if isinstance(log, bytes) else log.encode())

    def calls(self):
        return [json.loads(line) for line in self.calls_file.read_text().splitlines()]

    def read(self, *args, real=False):
        """Run the script: in process, or with `real` as a process of its own (bytes kept)."""
        if not real:
            return run_script(HELPER, args, env=self.env, cwd=self.cwd)
        result = subprocess.run([sys.executable, str(HELPER), *args], env=self.env, cwd=self.cwd,
                                capture_output=True, timeout=60, check=False)
        return subprocess.CompletedProcess(result.args, result.returncode,
                                           result.stdout.decode("utf-8"),
                                           result.stderr.decode("utf-8"))

    def shown(self, *args, real=False):
        """(first line, the log lines printed) of a run that must exit 0."""
        result = self.read(*args, real=real)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertTrue(result.stdout.endswith("\n"), result.stdout[-80:])
        first, *lines = result.stdout[:-1].split("\n")
        return first, lines


class ReadTest(JobLogCase):
    """AC1: one read-only `gh` call, a first line naming the read, the default bound, no file."""

    def test_a_job_log_is_read_once_and_printed_under_a_first_line_naming_it_untrusted(self):
        self.serve(numbered(3))
        result = self.read(JOB, real=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        first, *lines = result.stdout.splitlines()
        self.assertEqual(lines, ["line 1", "line 2", "line 3"])
        self.assertIn(f"job {JOB}", first)
        self.assertIn("3 lines read", first)
        self.assertIn("3 shown", first)
        self.assertIn("untrusted", first)
        self.assertNotIn("cut:", first)
        # One call, a plain GET of the job's log: no method and no field.
        self.assertEqual(self.calls(), [LOG_CALL])
        self.assertEqual(list(self.cwd.iterdir()), [], "the reader wrote a file")

    def test_a_gh_without_the_escape_option_is_asked_again_without_it(self):
        self.serve(numbered(2))
        self.env["FAKE_GH_OLD"] = "1"
        first, lines = self.shown(JOB)
        self.assertEqual(lines, ["line 1", "line 2"])
        self.assertIn("2 lines read", first)
        self.assertEqual(self.calls(), [LOG_CALL, ["api", LOG_PATH]])

    def test_without_an_option_only_the_last_200_lines_are_shown_and_the_cut_is_named(self):
        self.serve(numbered(450))
        first, lines = self.shown(JOB)
        self.assertEqual(lines, [f"line {number}" for number in range(251, 451)])
        self.assertIn("450 lines read", first)
        self.assertIn("200 shown", first)
        self.assertIn("cut: 250 lines not shown", first)
        self.assertEqual(self.calls(), [LOG_CALL])
        self.assertEqual(list(self.cwd.iterdir()), [], "the reader wrote a file")


class EscapeTest(JobLogCase):
    """AC2: no escape sequence or control character but the line break and the tab is printed."""

    def assert_clean(self, text):
        bad = sorted({f"U+{ord(c):04X}" for c in text
                      if c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cf")})
        self.assertEqual(bad, [], "control or format characters reached standard output")

    def test_colour_codes_and_osc_sequences_are_removed_whole(self):
        link = f"{ESC}]8;;https://example.invalid/x{ESC}\\"
        self.serve(f"{ESC}[1;31mFAILED{ESC}[0m tests/test_a.py\n"
                   f"{ESC}]0;window title{BEL}after the title\n"
                   f"{link}link text{ESC}]8;;{ESC}\\ and the rest\n"
                   f"{ESC}[2K{ESC}[1Gprogress done\n"
                   f"{ESC}(B{ESC}=plain\n"
                   f"{CSI_8BIT}32mgreen{CSI_8BIT}0m {OSC_8BIT}2;title{ST_8BIT}eight bit\n")
        result = self.read(JOB, real=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_clean(result.stdout)
        self.assertEqual(result.stdout.splitlines()[1:],
                         ["FAILED tests/test_a.py", "after the title",
                          "link text and the rest", "progress done", "plain",
                          "green eight bit"])

    def test_an_unfinished_sequence_loses_its_introducer_and_keeps_the_text_after_it(self):
        # An OSC that never ends would hide the rest of the line in a terminal: the reader
        # shows that text rather than dropping it.
        self.serve(f"before {ESC}]0;hidden error text\nnext {ESC}[31\nlast {ESC}\n")
        result = self.read(JOB, real=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_clean(result.stdout)
        self.assertEqual(result.stdout.splitlines()[1:],
                         ["before 0;hidden error text", "next 31", "last "])

    def test_other_control_and_invisible_characters_are_removed_and_the_tab_is_kept(self):
        tag = "".join(chr(0xE0000 + ord(c)) for c in "hi")  # invisible tag characters
        self.serve(f"a\x00b\x08c\x7fd\tkept\n\ufeffbom \u202edir\u202c zero\u200bwidth {tag}end\n")
        result = self.read(JOB, real=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_clean(result.stdout)
        self.assertEqual(result.stdout.splitlines()[1:],
                         ["abcd\tkept", "bom dir zerowidth end"])

    def test_invisible_characters_outside_the_format_category_are_removed_too(self):
        # Variation selectors and fillers print nothing, are neither control nor format
        # characters, and can carry hidden text: 256 variation selectors encode any byte.
        hidden = "".join(chr(0xE0100 + byte) for byte in b"hidden")
        self.serve(f"vs \u2714\ufe0f\ufe00 text{hidden} end\n"
                   f"filler \u115f\u1160\u3164\uffa0 end\n"
                   f"joiner a\u034fb mongolian \u180b\u180c\u180d\u180f end\n"
                   f"kept: caf\u00e9 e\u0301 \ud55c\uae00 \u2714\n")
        result = self.read(JOB, real=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_clean(result.stdout)
        self.assertEqual(result.stdout.splitlines()[1:],
                         ["vs \u2714 text end", "filler  end", "joiner ab mongolian  end",
                          "kept: caf\u00e9 e\u0301 \ud55c\uae00 \u2714"])

    def test_a_carriage_return_never_lets_one_part_of_a_line_overwrite_another(self):
        self.serve("tests FAILED\rtests passed\r\nnext line\r\n")
        result = self.read(JOB, real=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("\r", result.stdout)
        first, *lines = result.stdout.split("\n")[:-1]
        self.assertEqual(lines, ["tests FAILED", "tests passed", "next line"])
        self.assertIn("3 lines read", first)

    def test_bytes_that_are_not_utf_8_are_replaced_not_fatal(self):
        self.serve(b"ok \xff\xfe bytes\ncaf\xc3\xa9\n")
        result = self.read(JOB, real=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_clean(result.stdout)
        self.assertEqual(result.stdout.splitlines()[1:], ["ok \ufffd\ufffd bytes", "caf\u00e9"])

    def test_a_long_line_of_unfinished_8_bit_sequences_is_read_within_the_time_limit(self):
        # About 1.4 MB on two lines, each introducer starting a string sequence that never
        # ends: the whole read stays within the 60 s of `read(real=True)`.
        self.serve(OSC_8BIT * 400000 + "end\n" + f"{OSC_8BIT}ab" * 200000 + "\n")
        result = self.read(JOB, real=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_clean(result.stdout)
        first, *lines = result.stdout.splitlines()
        self.assertEqual(lines, ["end", "ab" * 250])
        self.assertIn("2 lines read", first)
        self.assertIn("cut: 1 lines cut at 500 characters", first)


class CleanTimeTest(unittest.TestCase):
    """Cleaning a line takes time linear in its length, whatever sequences it starts.

    A log line is text the code of a pull request prints, and every line is cleaned before any
    cap applies. Each line below is cleaned at two lengths, SMALL and FACTOR times SMALL:
    linear cleaning takes about FACTOR times as long on the longer one and quadratic cleaning
    FACTOR squared times, and RATIO lies a factor of four from both, so a loaded host does not
    decide the result. Each time is the best of several runs. A line of WHOLE characters is then
    cleaned within LIMIT seconds, which quadratic cleaning misses by minutes.
    """

    SMALL, FACTOR, RATIO = 2000, 16, 64
    WHOLE, LIMIT = 400000, 30
    RUNS, LONG_RUN = 5, 0.5
    # (name, the start of the line, the text repeated up to its length)
    LINES = (
        ("8-bit DCS", "", "\x90"),
        ("8-bit SOS", "", "\x98"),
        ("8-bit OSC", "", OSC_8BIT),
        ("8-bit PM", "", "\x9e"),
        ("8-bit APC", "", "\x9f"),
        ("8-bit OSC and text", "", f"{OSC_8BIT}ab"),
        ("the five 8-bit string introducers", "", "\x90\x98\x9d\x9e\x9f"),
        ("one ESC ] and 8-bit OSC", f"{ESC}]", OSC_8BIT),
        ("ESC ]", "", f"{ESC}]"),
        ("ESC P", "", f"{ESC}P"),
        ("ESC ] and text", "", f"{ESC}]ab"),
        ("ESC ] and 8-bit OSC", "", f"{ESC}]{OSC_8BIT}"),
        ("ESC [", "", f"{ESC}["),
        ("ESC [ and parameters", "", f"{ESC}[1;"),
        ("8-bit CSI and parameters", "", f"{CSI_8BIT}1;"),
        ("one ESC [ and parameters", f"{ESC}[", "1;"),
        ("one ESC [ and intermediates", f"{ESC}[1", " "),
        ("ESC and intermediates", "", f"{ESC} "),
        ("one ESC and intermediates", ESC, " "),
    )

    @classmethod
    def setUpClass(cls):
        cls.clean = staticmethod(load_helper().clean)

    @staticmethod
    def line(start, unit, length):
        return start + unit * ((length - len(start)) // len(unit))

    def seconds(self, text):
        """The best time of RUNS cleanings of `text`; one run over LONG_RUN is not repeated."""
        best = None
        for _ in range(self.RUNS):
            started = time.perf_counter()
            self.clean(text)
            took = time.perf_counter() - started
            best = took if best is None else min(best, took)
            if took > self.LONG_RUN:
                break
        return best

    def test_the_time_to_clean_a_line_of_unfinished_sequences_grows_with_its_length(self):
        for name, start, unit in self.LINES:
            with self.subTest(line=name):
                short = self.seconds(self.line(start, unit, self.SMALL))
                long = self.seconds(self.line(start, unit, self.SMALL * self.FACTOR))
                self.assertLessEqual(
                    long, short * self.RATIO,
                    f"{self.SMALL} characters took {short:.5f} s and "
                    f"{self.SMALL * self.FACTOR} took {long:.5f} s: more than {self.RATIO} "
                    f"times as long for {self.FACTOR} times the length")
                whole = self.seconds(self.line(start, unit, self.WHOLE))
                self.assertLess(whole, self.LIMIT,
                                f"{self.WHOLE} characters took {whole:.1f} s")

    def test_an_unfinished_string_sequence_ends_at_the_next_introducer(self):
        # Only the introducer of a sequence that never ends is removed, in the 8-bit forms as
        # in the 7-bit ones, and a sequence another introducer interrupts is unfinished.
        self.assertEqual(self.clean(f"a{OSC_8BIT}b\x90c\x98d\x9ee\x9ff"), "abcdef")
        self.assertEqual(self.clean(f"a{ESC}]t{OSC_8BIT}x{BEL}b"), "atb")
        self.assertEqual(self.clean(f"a{OSC_8BIT}t{ESC}]x{ST_8BIT}b"), "atb")
        self.assertEqual(self.clean(f"a{OSC_8BIT}hidden{ST_8BIT}b{ESC}Pq{ESC}\\c"), "abc")


class SelectTest(JobLogCase):
    """AC3: --grep, --tail and --head select lines, within caps no option raises."""

    def test_tail_and_head_select_the_last_and_the_first_lines(self):
        self.serve(numbered(50))
        first, lines = self.shown(JOB, "--tail", "3")
        self.assertEqual(lines, ["line 48", "line 49", "line 50"])
        self.assertIn("50 lines read", first)
        self.assertIn("3 shown", first)
        self.assertIn("cut: 47 lines not shown", first)
        first, lines = self.shown(JOB, "--head", "2")
        self.assertEqual(lines, ["line 1", "line 2"])
        self.assertIn("2 shown", first)
        self.assertIn("cut: 48 lines not shown", first)

    def test_grep_is_a_literal_substring_never_a_regular_expression(self):
        self.serve("a.c one\nabc two\n[x]+ three\nA.C four\n")
        first, lines = self.shown(JOB, "--grep", "a.c")
        self.assertEqual(lines, ["a.c one"])
        self.assertIn("4 lines read", first)
        self.assertIn("1 match", first)
        self.assertIn("1 shown", first)
        self.assertNotIn("cut:", first)
        _, lines = self.shown(JOB, "--grep", "[x]+")
        self.assertEqual(lines, ["[x]+ three"])

    def test_grep_matches_the_whole_cleaned_line_also_past_the_500_character_cut(self):
        # The match is on the cleaned line before it is cut, so a line whose text lies past
        # character 500 is still found; it is shown cut, and the first line counts that cut.
        self.serve("x" * 600 + " needle\nneedle near the start\nno match\n")
        first, lines = self.shown(JOB, "--grep", "needle")
        self.assertEqual(lines, ["x" * 500, "needle near the start"])
        self.assertIn("2 match", first)
        self.assertIn("cut: 1 lines cut at 500 characters", first)

    def test_grep_matches_the_cleaned_text_and_combines_with_head_and_tail(self):
        self.serve("".join(f"{ESC}[31mERR{ESC}[0mOR {n}\nfine {n}\n" for n in range(1, 11)))
        first, lines = self.shown(JOB, "--grep", "ERROR", "--tail", "2", real=True)
        self.assertEqual(lines, ["ERROR 9", "ERROR 10"])
        self.assertIn("20 lines read", first)
        self.assertIn("10 match", first)
        self.assertIn("cut: 8 lines not shown", first)
        _, lines = self.shown(JOB, "--head", "1", "--grep=ERROR")
        self.assertEqual(lines, ["ERROR 1"])

    def test_a_grep_without_a_match_prints_the_first_line_alone(self):
        self.serve(numbered(5))
        result = self.read(JOB, "--grep", "absent")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertIn("0 match", result.stdout)
        self.assertIn("0 shown", result.stdout)

    def test_no_option_raises_the_cap_of_1000_lines(self):
        self.serve(numbered(1500))
        for option, expected in (("--tail", range(501, 1501)), ("--head", range(1, 1001))):
            with self.subTest(option=option):
                first, lines = self.shown(JOB, option, "5000")
                self.assertEqual(lines, [f"line {number}" for number in expected])
                self.assertIn("1000 shown", first)
                self.assertIn("cut: 500 lines not shown", first)
                self.assertIn("1000 lines at most", first)

    def test_a_long_line_is_cut_at_500_characters_and_the_first_line_says_so(self):
        self.serve("x" * 501 + "\n" + "y" * 500 + "\n" + "\u00e9" * 2000 + "\n")
        first, lines = self.shown(JOB)
        self.assertEqual(lines, ["x" * 500, "y" * 500, "\u00e9" * 500])
        self.assertIn("cut: 2 lines cut at 500 characters", first)

    def test_the_output_stops_at_200000_bytes_keeping_the_side_the_option_names(self):
        # 1000 lines of 500 bytes with their line break are 500000 bytes: 400 of them fit.
        self.serve("".join(f"{number:04d}" + "z" * 495 + "\n" for number in range(1000)))
        for option, kept in (("--tail", range(600, 1000)), ("--head", range(0, 400))):
            with self.subTest(option=option):
                result = self.read(JOB, option, "1000")
                self.assertEqual(result.returncode, 0, result.stderr)
                first, body = result.stdout.split("\n", 1)
                self.assertLessEqual(len(body.encode()), 200000)
                self.assertEqual([line[:4] for line in body.splitlines()],
                                 [f"{number:04d}" for number in kept])
                self.assertIn("400 shown", first)
                self.assertIn("cut: 600 lines not shown", first)
                self.assertIn("200000 bytes at most", first)


class ResponseTest(JobLogCase):
    """What the reader holds of the `gh` response, and how long it waits for it, is bounded.

    The bounds are module values no option changes; these tests lower them on the script
    loaded as a module, and `gh` is the same fake, run as a real process.
    """

    def setUp(self):
        super().setUp()
        self.helper = load_helper()

    def main(self, *args, **values):
        """(exit status, standard output, standard error) of `main` with the module `values`."""
        out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.multiple(self.helper, **values), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
            status = self.helper.main([JOB, *args])
        out.flush()
        return status, out.buffer.getvalue().decode("utf-8"), err.getvalue()

    def test_a_response_over_the_byte_limit_is_read_to_the_limit_and_the_cut_is_named(self):
        # 2 MB, far over a pipe's capacity: the fake blocks on its write until the reader,
        # which has its 1000 bytes, stops it. "line 1" to "line 9" are 9 lines of 7 bytes and
        # "line 10" to "line 99" 90 lines of 8: 783 bytes; "line 100" to "line 124" end at
        # byte 1008, so byte 1000 falls inside "line 124", which is left out.
        self.serve("".join(f"line {number}\n" for number in range(1, 250001)))
        started = time.monotonic()
        status, out, err = self.main(MAX_RESPONSE=1000)
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual((status, err), (0, ""))
        first, *lines = out.splitlines()
        self.assertEqual(lines, [f"line {number}" for number in range(1, 124)])
        self.assertIn("123 lines read", first)
        self.assertIn("cut: only the first 1000 bytes of the log were read", first)
        self.assertEqual(self.calls(), [LOG_CALL])
        status, out, _ = self.main("--head", "2", MAX_RESPONSE=1000)
        self.assertEqual(status, 0)
        first, *lines = out.splitlines()
        self.assertEqual(lines, ["line 1", "line 2"])
        self.assertIn("cut: only the first 1000 bytes of the log were read, "
                      "121 lines not shown", first)

    def test_a_response_of_exactly_the_byte_limit_is_whole(self):
        self.serve("".join(f"line {number:03d}\n" for number in range(1, 101)))  # 900 bytes
        status, out, err = self.main(MAX_RESPONSE=900)
        self.assertEqual((status, err), (0, ""))
        first, *lines = out.splitlines()
        self.assertEqual(len(lines), 100)
        self.assertNotIn("cut:", first)
        self.assertNotIn("bytes of the log", first)

    def test_the_byte_limit_is_far_above_what_is_printed(self):
        self.assertGreaterEqual(self.helper.MAX_RESPONSE, 100 * self.helper.MAX_BYTES)

    def test_a_gh_that_does_not_answer_in_time_is_stopped_and_refused(self):
        self.serve(numbered(3))
        self.env["FAKE_GH_SLEEP"] = "20"
        started = time.monotonic()
        status, out, err = self.main(GH_TIMEOUT=0.5)
        self.assertLess(time.monotonic() - started, 15, "the reader waited for the stopped gh")
        self.assertEqual((status, out), (1, ""))
        self.assertEqual(len(err.splitlines()), 1, err)
        self.assertTrue(err.startswith("Error: "), err)
        self.assertIn(JOB, err)
        self.assertIn("0.5 s", err)

    def assert_stopped_within_the_bound(self):
        """The read fails with its one line well before the child that holds the pipes ends:
        the reader threads are joined with a bound, since nobody can stop that child."""
        started = time.monotonic()
        # `create`: a reader without the bound has no such value, and fails on the time below.
        with mock.patch.object(self.helper, "READER_WAIT", 0.5, create=True):
            status, out, err = self.main(GH_TIMEOUT=0.5)
        self.assertLess(time.monotonic() - started, 5,
                        "the reader waited for the child that holds the pipes")
        self.assertEqual((status, out), (1, ""))
        self.assertEqual(len(err.splitlines()), 1, err)
        self.assertTrue(err.startswith("Error: "), err)
        self.assertIn(JOB, err)
        self.assertEqual(self.calls(), [LOG_CALL])

    def test_a_stopped_gh_whose_child_holds_the_pipes_is_not_waited_for(self):
        self.serve(numbered(3))
        self.env["FAKE_GH_SLEEP"] = "20"
        self.env["FAKE_GH_CHILD"] = "9"
        self.assert_stopped_within_the_bound()

    def test_an_ended_gh_whose_child_holds_the_pipes_is_not_waited_for(self):
        self.serve(numbered(3))
        self.env["FAKE_GH_CHILD"] = "9"
        self.assert_stopped_within_the_bound()


class RefusalTest(JobLogCase):
    """AC4: a bad argument, a failed `gh`, or an empty log: one line on stderr, no log text."""

    def assert_refused(self, result, *causes):
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
        self.assertTrue(result.stderr.startswith("Error: "), result.stderr)
        for cause in causes:
            self.assertIn(cause, result.stderr)

    def test_a_job_id_that_is_not_literal_digits_is_refused_before_any_gh_call(self):
        self.serve(numbered(3))
        for job in ("12a", "12 3", "", "1/../2", "12\n", "\u0661\u0662", "\u00b2", "+12", "1.5",
                    "{job}", "1" * 21):
            with self.subTest(job=job):
                self.assert_refused(self.read(job), "job id")
        self.assert_refused(self.read(), "job id")
        self.assertEqual(self.calls(), [])

    def test_an_unknown_or_malformed_option_is_refused_before_any_gh_call(self):
        self.serve(numbered(3))
        for args in (("--follow",), ("--allow-escape-sequences",), ("--tai", "3"),
                     ("--tail", "0"), ("--tail", "x"), ("--head", "-1"), ("--head", "\u0663"),
                     ("--tail", "2", "--head", "2"), ("--grep", ""), ("--grep",), (JOB,)):
            with self.subTest(args=args):
                self.assert_refused(self.read(JOB, *args))
        self.assertEqual(self.calls(), [])

    def test_a_failed_gh_call_is_named_on_one_line_as_a_real_process(self):
        self.env["FAKE_GH_FAILURE"] = (f"gh: Not Found (HTTP 404)\n{ESC}[31msecond line{ESC}[0m\n")
        result = self.read(JOB, real=True)
        self.assert_refused(result, "gh", "Not Found (HTTP 404)", JOB)
        self.assertNotIn(ESC, result.stderr)
        self.assertEqual(self.calls(), [LOG_CALL])

    def test_a_log_gh_returns_empty_is_refused(self):
        for log in ("", "\r\n\n", " \t\n"):
            with self.subTest(log=log):
                self.serve(log)
                self.assert_refused(self.read(JOB, real=True), "empty", JOB)

    def test_a_missing_gh_is_refused(self):
        self.env["PATH"] = str(self.tmp / "nowhere")
        self.assert_refused(self.read(JOB, real=True), "gh")


if __name__ == "__main__":
    unittest.main()
