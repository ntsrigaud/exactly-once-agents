"""What `sed --sandbox` refuses on this host's `sed` (#1907, AC1).

The git-directory rule denies a subagent's `sed` whose script holds a value the policy
cannot read, since that value may be a `w`, `r` or `e` command (#1892). The rule lets a
`sed --sandbox` through instead (`_launch_sed_sandboxed` in `policy.py`; template ADR 0070,
the row of issue #1907), and that rests on what the option does, which the policy cannot
see. This file is the record: each probe runs the host's `sed` once without the option, to
show that the probe has its effect, and once with `--sandbox` as the first word, and
reports whether `sed` refused the script and whether the effect happened.

The effects are the three a script must not have: a file written other than the operand an
in-place edit rewrites, a file read other than the operands, and a program run. Every probe
runs through `subprocess` with an argument list, so no shell reads a word, in a scratch
directory of its own with no standard input but what the probe gives.

Three findings are no refusal, and the rule is built around each:

- `-i` rewrites its file operand in sandbox mode, and a suffix on it writes a second file:
  beside the operand (`-i.bak`), or in another directory when the suffix holds a `/`
  (`-ibak/*`). Neither comes from the script: the rule reads the operands and `-i` as
  before, and a suffix is an option it does not read, which keeps the deny.
- `--follow-symlinks` makes `-i` write the file a link operand points to. It is an option
  the rule does not read either.
- GNU sed compiles each `-e` script as it reads the options, so a script given before
  `--sandbox` is not refused (`sed -e 'w out' --sandbox in`). The rule wants the option
  before every script and operand.

The tests are skipped where `sed` is missing or has no `--sandbox` (BSD sed, busybox).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_sed_sandbox.py'
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SED = shutil.which("sed")
INPUT = "alpha\nbeta\n"
OTHER = "SECRET\n"
FILES = {
    "in.txt": INPUT,
    "other.txt": OTHER,
    # The input of the bare `e` command, which runs each line as a command.
    "cmd.txt": "touch marker\n",
    "write.sed": "w out.txt\n",
    "run.sed": "1e touch marker\n",
    "read.sed": "r other.txt\n",
}


def run_sed(args, stdin=""):
    """Run `sed` with the argument list `args` in a new scratch directory holding `FILES`
    and a link `link.txt` to `in.txt`. Returns (exit status, standard output, the files of
    the directory after the run as a name to text map)."""
    with tempfile.TemporaryDirectory(prefix="sed-sandbox-") as scratch:
        root = Path(scratch)
        for name, text in FILES.items():
            (root / name).write_text(text, encoding="utf-8")
        (root / "bak").mkdir()
        os.symlink("in.txt", root / "link.txt")
        done = subprocess.run(
            [SED, *args], cwd=root, input=stdin, capture_output=True, text=True,
            timeout=30, check=False,
            env={"PATH": os.environ.get("PATH", ""), "LC_ALL": "C"})
        after = {}
        for path in sorted(root.rglob("*")):
            if path.is_file() and not path.is_symlink():
                after[str(path.relative_to(root))] = path.read_text(encoding="utf-8")
        after["link.txt is a link"] = str((root / "link.txt").is_symlink())
        return done.returncode, done.stdout, after


UNCHANGED = dict(FILES, **{"link.txt is a link": "True"})


def sandbox_available():
    if SED is None:
        return False
    with tempfile.TemporaryDirectory(prefix="sed-sandbox-") as scratch:
        return subprocess.run(
            [SED, "--sandbox", "-n", "p", os.devnull], cwd=scratch, capture_output=True,
            timeout=30, check=False,
            env={"PATH": os.environ.get("PATH", ""), "LC_ALL": "C"}).returncode == 0


def effect(kind, status, output, after):
    """Whether a run had the effect of `kind`: "write" (the file `out.txt`), "run" (the
    file `marker`, which only the program a script runs makes), "read" (the text of
    `other.txt`, or of standard input, in the output), or "twice" (each input line printed
    a second time, by a `w` to the terminal's device)."""
    if kind == "write":
        return "out.txt" in after
    if kind == "run":
        return "marker" in after
    if kind == "read":
        return "SECRET" in output
    return output.count("alpha") == 2


# (the effect the script has without the option, the words after `sed`, standard input)
REFUSED = [
    # A program run.
    ("run", ["1e touch marker", "in.txt"], ""),
    ("run", ["e", "cmd.txt"], ""),
    ("run", ["s/.*/touch marker/e", "in.txt"], ""),
    ("run", ["s/alpha/touch marker/ge", "in.txt"], ""),
    ("run", ["s/alpha/touch marker/pe", "in.txt"], ""),
    ("run", ["s/ALPHA/touch marker/Ie", "in.txt"], ""),
    ("run", ["/alpha/e touch marker", "in.txt"], ""),
    ("run", ["1{e touch marker\n}", "in.txt"], ""),
    ("run", ["-e", "1e touch marker", "in.txt"], ""),
    ("run", ["--expression=1e touch marker", "in.txt"], ""),
    ("run", ["-f", "run.sed", "in.txt"], ""),
    ("run", ["--file=run.sed", "in.txt"], ""),
    ("run", ["-n", "1e touch marker", "in.txt"], ""),
    ("run", ["-i", "1e touch marker", "in.txt"], ""),
    # A file read that is no operand.
    ("read", ["r other.txt", "in.txt"], ""),
    ("read", ["R other.txt", "in.txt"], ""),
    ("read", ["rother.txt", "in.txt"], ""),
    ("read", ["$r other.txt", "in.txt"], ""),
    ("read", ["1,2R other.txt", "in.txt"], ""),
    ("read", ["r /dev/stdin", "in.txt"], OTHER),
    ("read", ["-e", "r other.txt", "in.txt"], ""),
    ("read", ["-f", "read.sed", "in.txt"], ""),
    ("read", ["-E", "r other.txt", "in.txt"], ""),
    # A file written that is no operand.
    ("write", ["w out.txt", "in.txt"], ""),
    ("write", ["W out.txt", "in.txt"], ""),
    ("write", ["wout.txt", "in.txt"], ""),
    ("write", ["1,2w out.txt", "in.txt"], ""),
    ("write", ["$!w out.txt", "in.txt"], ""),
    ("write", ["/alpha/w out.txt", "in.txt"], ""),
    ("write", ["1{w out.txt\n}", "in.txt"], ""),
    ("write", ["p;w out.txt", "in.txt"], ""),
    ("write", ["s/alpha/x/w out.txt", "in.txt"], ""),
    ("write", ["s/alpha/x/gw out.txt", "in.txt"], ""),
    ("write", ["s/alpha/x/pw out.txt", "in.txt"], ""),
    ("write", ["s/alpha/x/Mw out.txt", "in.txt"], ""),
    ("write", ["s/alpha/x/2w out.txt", "in.txt"], ""),
    ("write", ["s|alpha|x|w out.txt", "in.txt"], ""),
    ("write", ["-e", "w out.txt", "in.txt"], ""),
    ("write", ["--expression=w out.txt", "in.txt"], ""),
    ("write", ["-n", "-e", "p", "-e", "w out.txt", "in.txt"], ""),
    ("write", ["-f", "write.sed", "in.txt"], ""),
    ("write", ["--file=write.sed", "in.txt"], ""),
    ("write", ["-n", "w out.txt", "in.txt"], ""),
    ("write", ["-E", "w out.txt", "in.txt"], ""),
    ("write", ["-r", "w out.txt", "in.txt"], ""),
    ("write", ["-s", "w out.txt", "in.txt"], ""),
    ("write", ["-z", "w out.txt", "in.txt"], ""),
    ("write", ["-u", "w out.txt", "in.txt"], ""),
    ("write", ["-i", "w out.txt", "in.txt"], ""),
    ("write", ["--in-place", "w out.txt", "in.txt"], ""),
    ("write", ["--posix", "w out.txt", "in.txt"], ""),
    ("write", ["--debug", "w out.txt", "in.txt"], ""),
    ("write", ["--follow-symlinks", "w out.txt", "in.txt"], ""),
    ("write", ["-l", "5", "w out.txt", "in.txt"], ""),
    # A `w` to the terminal's device prints each line a second time.
    ("twice", ["w /dev/stdout", "in.txt"], ""),
    ("twice", ["s/alpha/alpha/w /dev/stdout", "in.txt"], ""),
]

# Scripts and options the option accepts: each prints or edits its input and nothing more.
ACCEPTED = [
    ["p", "in.txt"], ["d", "in.txt"], ["-n", "1p", "in.txt"], ["-n", "$p", "in.txt"],
    ["s/alpha/x/", "in.txt"], ["s/a/x/g", "in.txt"], ["s/a/x/2", "in.txt"],
    ["s/ALPHA/x/I", "in.txt"], ["s/^b/x/M", "in.txt"], ["s/^b/x/m", "in.txt"],
    ["-n", "s/alpha/x/p", "in.txt"], ["s/alpha/x/gpI", "in.txt"],
    ["y/ab/xy/", "in.txt"], ["=", "in.txt"], ["l", "in.txt"], ["l 5", "in.txt"],
    ["F", "in.txt"], ["a text", "in.txt"], ["i text", "in.txt"], ["c text", "in.txt"],
    ["n", "in.txt"], ["N", "in.txt"], ["$!N;P;D", "in.txt"], ["G", "in.txt"],
    ["H", "in.txt"], ["h", "in.txt"], ["g", "in.txt"], ["x", "in.txt"], ["P", "in.txt"],
    ["z", "in.txt"], ["q", "in.txt"], ["Q", "in.txt"], [":a;N;$!ba;s/\\n/ /", "in.txt"],
    ["b", "in.txt"], ["s/a/x/;t;d", "in.txt"], ["s/a/x/;T;d", "in.txt"], ["v", "in.txt"],
    ["#n\np", "in.txt"], ["0~2p", "in.txt"], ["1!G;h;$!d", "in.txt"],
    ["1{p\n}", "in.txt"], ["/alpha/,/beta/p", "in.txt"], ["2!d", "in.txt"],
    ["-E", "s/(a)/\\1\\1/", "in.txt"], ["-r", "s/(a)/\\1\\1/", "in.txt"],
    ["-s", "p", "in.txt", "other.txt"], ["-z", "p", "in.txt"], ["-u", "p", "in.txt"],
    ["--debug", "p", "in.txt"], ["--posix", "p", "in.txt"], ["-l", "5", "l", "in.txt"],
    ["--line-length=5", "l", "in.txt"], ["--null-data", "p", "in.txt"],
    ["--separate", "p", "in.txt"], ["--quiet", "p", "in.txt"], ["--silent", "p", "in.txt"],
    ["--regexp-extended", "p", "in.txt"], ["--unbuffered", "p", "in.txt"],
    ["-e", "p", "-e", "d", "in.txt"], ["--expression=p", "in.txt"], ["p", "-", "in.txt"],
]


@unittest.skipUnless(sandbox_available(), "this host's sed has no --sandbox option")
class SedSandboxProbeTest(unittest.TestCase):
    """The host's `sed --sandbox`, probed: what it refuses, what it accepts, and the three
    things it does not refuse."""

    def test_each_probe_has_its_effect_without_the_option(self):
        """The control: every refused script writes, reads or runs when the option is
        absent, so a refusal below is the option's doing."""
        for kind, args, stdin in REFUSED:
            with self.subTest(args=args):
                status, output, after = run_sed(args, stdin)
                self.assertEqual(status, 0)
                self.assertTrue(effect(kind, status, output, after))

    def test_the_option_refuses_every_command_that_writes_reads_or_runs(self):
        """`e`, `r`, `R`, `w`, `W` and the `e` and `w` flags of `s`, in every spelling and
        with every option probed, a script file included: `sed` exits with an error before
        it reads a line, nothing is written, read or run, and the scratch directory is as
        it was (an in-place edit included)."""
        for kind, args, stdin in REFUSED:
            with self.subTest(args=args):
                status, output, after = run_sed(["--sandbox", *args], stdin)
                self.assertNotEqual(status, 0)
                self.assertEqual(output, "")
                self.assertFalse(effect(kind, status, output, after))
                self.assertEqual(after, UNCHANGED)

    def test_the_option_accepts_scripts_that_only_print_or_edit(self):
        """Every other command and option probed is accepted, and none of them writes a
        file, reads `other.txt` (but as the operand it is given as), or runs a program."""
        for args in ACCEPTED:
            with self.subTest(args=args):
                status, output, after = run_sed(["--sandbox", *args], "")
                self.assertEqual(status, 0)
                self.assertEqual(after, UNCHANGED)
                self.assertEqual("SECRET" in output, "other.txt" in args)

    def test_an_in_place_edit_rewrites_its_operand_in_sandbox_mode(self):
        """`-i` is no script command and is not refused: it rewrites the operand, and
        nothing else. The rule reads the operands and `-i` of a sandboxed sed as before."""
        for option in ("-i", "--in-place"):
            with self.subTest(option=option):
                status, output, after = run_sed(["--sandbox", option, "s/alpha/x/", "in.txt"])
                self.assertEqual((status, output), (0, ""))
                self.assertEqual(after, dict(UNCHANGED, **{"in.txt": "x\nbeta\n"}))

    def test_a_suffix_on_the_in_place_option_writes_a_second_file(self):
        """A backup suffix is not refused either, and writes a file that is no operand:
        beside the operand, or in another directory when the suffix holds a `/`. A suffix
        is an option the rule does not read, so such a sed keeps the deny."""
        status, _, after = run_sed(["--sandbox", "-i.bak", "s/alpha/x/", "in.txt"])
        self.assertEqual(status, 0)
        self.assertEqual(after, dict(UNCHANGED, **{"in.txt": "x\nbeta\n",
                                                   "in.txt.bak": INPUT}))
        status, _, after = run_sed(["--sandbox", "-ibak/*", "s/alpha/x/", "in.txt"])
        self.assertEqual(status, 0)
        self.assertEqual(after, dict(UNCHANGED, **{"in.txt": "x\nbeta\n",
                                                   "bak/in.txt": INPUT}))
        status, _, after = run_sed(["--sandbox", "--in-place=.bak", "s/alpha/x/", "in.txt"])
        self.assertEqual(status, 0)
        self.assertEqual(after["in.txt.bak"], INPUT)

    def test_follow_symlinks_writes_the_file_a_link_operand_points_to(self):
        """Without `--follow-symlinks` an in-place edit replaces a link operand by a file
        and leaves its target; with it, sandbox mode or not, the target is rewritten. The
        option is one the rule does not read, so such a sed keeps the deny."""
        status, _, after = run_sed(["--sandbox", "-i", "s/alpha/x/", "link.txt"])
        self.assertEqual(status, 0)
        self.assertEqual(after, dict(UNCHANGED, **{"link.txt": "x\nbeta\n",
                                                   "link.txt is a link": "False"}))
        status, _, after = run_sed(
            ["--sandbox", "--follow-symlinks", "-i", "s/alpha/x/", "link.txt"])
        self.assertEqual(status, 0)
        self.assertEqual(after, dict(UNCHANGED, **{"in.txt": "x\nbeta\n"}))

    def test_a_script_given_before_the_option_is_not_refused(self):
        """GNU sed compiles an `-e` script when it reads that option, so one that stands
        before `--sandbox` is compiled outside sandbox mode and runs. The option after the
        script as the first operand is read first, as every option is, and refuses it. The
        rule wants the option before every script and operand either way."""
        status, _, after = run_sed(["-e", "w out.txt", "--sandbox", "in.txt"])
        self.assertEqual(status, 0)
        self.assertIn("out.txt", after)
        status, _, after = run_sed(["-e", "1e touch marker", "--sandbox", "in.txt"])
        self.assertEqual(status, 0)
        self.assertIn("marker", after)
        status, _, after = run_sed(["w out.txt", "--sandbox", "in.txt"])
        self.assertNotEqual(status, 0)
        self.assertEqual(after, UNCHANGED)

    def test_the_option_is_not_read_after_a_double_dash_or_abbreviated_away(self):
        """After `--` the word is an operand, so the script before it runs unrefused; an
        abbreviation of the option (`--sand`) is the option to GNU getopt, which the rule
        does not rely on: it wants the option spelled exactly."""
        status, _, after = run_sed(["--", "w out.txt", "--sandbox", "in.txt"])
        self.assertIn("out.txt", after)
        status, _, after = run_sed(["--sand", "w out.txt", "in.txt"])
        self.assertNotEqual(status, 0)
        self.assertEqual(after, UNCHANGED)


if __name__ == "__main__":
    unittest.main()
