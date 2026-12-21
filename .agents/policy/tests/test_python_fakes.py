"""Every fake executable the policy tests write runs on this interpreter (#736).

A fake whose first line is `#!/usr/bin/env python3`, or a written shell script that runs a bare
`python3`, starts the first `python3` on PATH. On macOS that can be a version manager's shim that
takes most of a second to start, or one whose default version is not installed: a test file
making hundreds of `gh` calls ran for minutes (#727). `python_fake.write_python_fake` writes a fake
that runs on `sys.executable`; the guard below keeps the PATH form from coming back.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_python_fakes.py' -v
"""
import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import python_fake
import script_harness

TESTS = Path(__file__).resolve().parent

# The first line of a script that finds Python on PATH: `#!/usr/bin/env python3`, `#!python3`.
PATH_SHEBANG = re.compile(r"#!\s*(?:\S*/)?env\b.*\bpython|#!\s*python")
# A bare `python3` or `python` command word in a written shell script; `/x/python3` is a path.
BARE_PYTHON = re.compile(r"(?:^|[\s;&|(`])python3?(?=$|[\s;&|)`])")
# Stands in for an f-string's replacement field: an interpolated path is never a bare word.
FIELD = "\0"


def literal_text(node):
    """The text of a string literal or f-string node, or None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(part.value if isinstance(part, ast.Constant) else FIELD
                       for part in node.values)
    return None


def python_on_path_findings(source, name="<source>"):
    """`name:line: reason` for each written script in `source` that runs `python3` from PATH.

    A written script is a string literal whose text, leading whitespace stripped (a dedented
    block), starts with `#!`."""
    findings, nodes = [], list(ast.walk(ast.parse(source)))
    # An f-string's literal parts are read as part of the f-string, never on their own.
    parts = {id(part) for node in nodes if isinstance(node, ast.JoinedStr)
             for part in node.values}
    for node in nodes:
        text = None if id(node) in parts else literal_text(node)
        if text is None or not text.lstrip().startswith("#!"):
            continue
        first, _, rest = text.lstrip().partition("\n")
        if PATH_SHEBANG.match(first):
            findings.append(f"{name}:{node.lineno}: shebang {first.strip()!r} runs the "
                            "python3 found on PATH")
        elif "python" not in first and BARE_PYTHON.search(rest):
            findings.append(f"{name}:{node.lineno}: the script runs a bare python3 from PATH")
    return findings


class CheckerTest(unittest.TestCase):
    """The guard's own check, on planted sources (the plants are split so this file passes)."""

    ENV = "#!/usr/bin/env " + "python3"

    def test_a_dedented_fake_with_the_env_shebang_is_named_with_its_line(self):
        source = f"FAKE = textwrap.dedent('''\\\n    {self.ENV}\n    print(1)\n''')\n"
        self.assertEqual(python_on_path_findings(source, "test_planted.py"),
                         [f"test_planted.py:1: shebang {self.ENV!r} runs the python3 found on "
                          "PATH"])

    def test_every_form_of_python_from_path_is_found(self):
        planted = (f'FAKE = "{self.ENV}\\nprint(1)\\n"',
                   'FAKE = "#!/usr/bin/env ' + 'python\\n"',
                   'FAKE = "#!' + 'python3\\n"',
                   'FAKE = "#!/usr/bin/env -S ' + 'python3 -u\\n"',
                   'FAKE = f"#!/bin/sh\\n' + 'python3 {program} \\"$@\\"\\n"',
                   'FAKE = "#!/bin/sh\\nexec ' + 'python3 fake.py\\n"',
                   'FAKE = "#!/bin/sh\\necho x | ' + 'python -c pass\\n"')
        for source in planted:
            with self.subTest(source=source):
                self.assertEqual(len(python_on_path_findings(source)), 1)

    def test_a_fake_on_this_interpreter_and_text_that_is_no_script_pass(self):
        clean = ('FAKE = f"#!{sys.executable}\\nprint(1)\\n"',
                 'FAKE = f"#!/bin/sh\\nexec {shlex.quote(sys.executable)} {program} \\"$@\\"\\n"',
                 'FAKE = "#!/bin/sh\\nexec /opt/bin/python3 fake.py\\n"',
                 'FAKE = "#!/bin/sh\\nexit 1\\n"',
                 '"""Run: python3 -m unittest discover"""',
                 'COMMAND = "python3 scripts/agent_merge.py 12"')
        for source in clean:
            with self.subTest(source=source):
                self.assertEqual(python_on_path_findings(source), [])


class TreeTest(unittest.TestCase):
    maxDiff = None

    def test_no_policy_test_file_writes_a_fake_that_runs_python3_from_path(self):
        files = sorted(TESTS.glob("*.py"))
        self.assertIn(TESTS / "test_pr_wait.py", files)
        findings = [finding for path in files
                    for finding in python_on_path_findings(path.read_text(encoding="utf-8"),
                                                           path.name)]
        self.assertEqual(findings, [], "write the fake with python_fake.write_python_fake")


class WritePythonFakeTest(unittest.TestCase):
    """The fake runs on this interpreter with a `python3` first on PATH that exits 97."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        for name in ("bin", "shadow"):
            (self.tmp / name).mkdir()
        (self.tmp / "shadow" / "python3").write_text("#!/bin/sh\nexit 97\n")
        (self.tmp / "shadow" / "python3").chmod(0o755)
        self.env = dict(os.environ, PATH=os.pathsep.join(
            (str(self.tmp / "bin"), str(self.tmp / "shadow"), os.environ["PATH"])))

    def run_fake(self):
        fake = python_fake.write_python_fake(
            self.tmp / "bin" / "gh", "import sys\nprint('fake', *sys.argv[1:])\n")
        result = subprocess.run(["gh", "pr", "view"], env=self.env, capture_output=True,
                                text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, "fake pr view\n", ""))
        return fake

    @unittest.skipIf(not python_fake.direct_shebang(sys.executable),
                     "this interpreter's path cannot be a shebang line")
    def test_the_fake_names_this_interpreter_so_the_harness_serves_it_in_process(self):
        fake = self.run_fake()
        self.assertEqual(fake.read_text().splitlines()[0], f"#!{sys.executable}")
        self.assertEqual(script_harness._python_fake(["gh"], self.env), fake)

    def test_an_interpreter_path_with_a_space_runs_through_a_shell_wrapper(self):
        spaced = self.tmp / "with space"
        spaced.mkdir()
        (spaced / "python").symlink_to(sys.executable)
        with mock.patch.object(python_fake.sys, "executable", str(spaced / "python")):
            fake = self.run_fake()
        self.assertEqual(fake.read_text().splitlines()[0], "#!/bin/sh")

    def test_only_a_short_absolute_path_without_whitespace_is_a_shebang(self):
        self.assertTrue(python_fake.direct_shebang("/usr/bin/python3"))
        for path in ("python3", "/opt/with space/python3", "/opt/tab\tpython3",
                     "/" + "p" * 130, ""):
            with self.subTest(path=path):
                self.assertFalse(python_fake.direct_shebang(path))


if __name__ == "__main__":
    unittest.main()
