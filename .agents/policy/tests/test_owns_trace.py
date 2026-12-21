"""Tests for scripts/owns_trace.py, which lists the files that read a ticket's owned files (#988).

Each test builds a scratch git repository in a temporary directory and runs the script there.
The ticket body reaches the script through `--body-file`, so no test calls GitHub; the tests of
`--issue` put a fake `gh` on PATH that answers `gh issue view <n> --json body` and logs its
arguments. Nothing here reads the project's own files, so the tests pass in an installed project.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_owns_trace.py' -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from python_fake import write_python_fake
from script_harness import QUIET_GIT, run_script

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "owns_trace.py"

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    args = sys.argv[1:]
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(json.dumps(args) + "\\n")
    bodies = json.load(open(os.environ["FAKE_GH_BODIES"]))
    if args[:2] == ["issue", "view"] and args[2] in bodies:
        print(json.dumps({"body": bodies[args[2]]}))
    else:
        sys.exit("fake gh: HTTP 404 for " + " ".join(args))
''')

TOOL = textwrap.dedent('''\
    """A tool."""
    import os

    LIMIT = 3


    def run_tool(path):
        return os.path.basename(path)


    class ToolError(Exception):
        pass


    def _private():
        return None
''')


def ticket(*owned):
    """A ticket body whose `## Plan note` owns the paths `owned`."""
    line = ", ".join(f"`{path}`" for path in owned)
    return ("**Ticket branch**: `feat/ticket-1.1-tool`\n\n## Context\nA tool.\n\n"
            f"## Plan note\n- **Owns**: {line}\n- **Protected**: no.\n")


class OwnsTraceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.env = {**os.environ, **QUIET_GIT, "HOME": str(self.tmp),
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
                    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
                    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"}
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            self.env.pop(name, None)
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        result = subprocess.run(["git", "-C", str(self.repo), *args], env=self.env,
                                capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def commit(self, files):
        """Write `files` (path: text) into the scratch repository and commit them."""
        for path, text in files.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        self.git("add", "--", *files)
        self.git("commit", "-q", "-m", "files")

    def trace(self, body, *args):
        """Run the script in the scratch repository on the ticket `body`."""
        body_file = self.tmp / "body.md"
        body_file.write_text(body, encoding="utf-8")
        return run_script(SCRIPT, ["--body-file", str(body_file), *args], env=self.env,
                          cwd=self.repo)

    def candidates(self, result):
        """The candidate lines of a run: every stdout line but the class headings, the notes
        and the count."""
        return [line for line in result.stdout.splitlines()
                if not line.startswith(("class ", "note:", "owns_trace:"))]

    def classes(self, result):
        """`{class number: [candidate lines]}` of a run, read under each class heading."""
        found, current = {}, None
        for line in result.stdout.splitlines():
            if line.startswith("class "):
                current = int(line.split(":")[0].split()[1])
                found[current] = []
            elif not line.startswith(("note:", "owns_trace:")):
                found[current].append(line)
        return found

    def state(self):
        """What a run must leave as it was: the status, the refs, and every file's content."""
        files = {path.relative_to(self.repo).as_posix(): path.read_bytes()
                 for path in sorted(self.repo.rglob("*"))
                 if path.is_file() and ".git" not in path.relative_to(self.repo).parts}
        return (self.git("status", "--porcelain", "--untracked-files=all"),
                self.git("for-each-ref"), self.git("rev-parse", "HEAD"), files)

    # AC1: a file that imports or names an owned file, and is not in Owns, is listed.

    def test_a_test_that_imports_an_owned_python_file_is_listed_with_its_reason(self):
        self.commit({"scripts/tool.py": TOOL,
                     "tests/test_tool.py": "import unittest\n\nimport tool\n",
                     "tests/test_other.py": "import unittest\n"})
        result = self.trace(ticket("scripts/tool.py"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.candidates(result), ["tests/test_tool.py: imports scripts/tool.py"])
        self.assertIn("owns_trace: 1 candidate outside Owns (1 owned file traced)",
                      result.stdout.splitlines())

    def test_python_import_forms_are_read_and_another_module_of_that_name_is_not(self):
        self.commit({"pkg/core/tool.py": TOOL,
                     "pkg/other/tool.py": "X = 1\n",
                     "tests/test_from.py": "from pkg.core.tool import run_tool\n",
                     "tests/test_package.py": "from pkg.core import os, tool\n",
                     "tests/test_dotted.py": "import sys, pkg.core.tool as t\n",
                     "pkg/core/sibling.py": "from .tool import run_tool\n",
                     "tests/test_elsewhere.py": "from pkg.other.tool import X\n",
                     "tests/test_prose.py": "# we import the tool here, later\n"})
        result = self.trace(ticket("pkg/core/tool.py"))
        self.assertEqual(self.candidates(result),
                         ["pkg/core/sibling.py: imports pkg/core/tool.py",
                          "tests/test_dotted.py: imports pkg/core/tool.py",
                          "tests/test_from.py: imports pkg/core/tool.py",
                          "tests/test_package.py: imports pkg/core/tool.py"])

    def test_a_typescript_test_that_imports_an_owned_module_is_listed(self):
        self.commit({"src/app/main.tsx": "export function App() { return null }\n",
                     "src/app/main.test.tsx": "import { App } from './main'\n",
                     "src/shell/entry.ts": 'const m = await import("../app/main.tsx")\n',
                     "src/alias.ts": "import { App } from '@/app/main'\n",
                     "src/other/main.ts": "export const other = 1\n",
                     "src/other/user.ts": "import { other } from './main'\n"})
        result = self.trace(ticket("src/app/main.tsx"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.candidates(result),
                         ["src/alias.ts: imports src/app/main.tsx",
                          "src/app/main.test.tsx: imports src/app/main.tsx",
                          "src/shell/entry.ts: imports src/app/main.tsx"])

    def test_a_file_that_names_the_path_or_the_basename_is_listed_with_that_reason(self):
        self.commit({"scripts/tool.py": TOOL,
                     "docs/guide.md": "Run `python3 scripts/tool.py` first.\n",
                     "tests/test_cli.py": 'SCRIPT = ROOT / "scripts" / "tool.py"\n',
                     "tests/test_near.py": 'NAME = "mytool.py"\n'})
        result = self.trace(ticket("scripts/tool.py"))
        # A test that names the file is class 2, ranked above a document that names it.
        self.assertEqual(self.candidates(result),
                         ["tests/test_cli.py: names tool.py (scripts/tool.py)",
                          "docs/guide.md: names scripts/tool.py"])

    def test_one_candidate_takes_one_line_with_a_reason_per_owned_file(self):
        self.commit({"scripts/tool.py": TOOL, "scripts/other.sh": "echo other\n",
                     "tests/test_both.py": "import tool\nSHELL = 'scripts/other.sh'\n"})
        result = self.trace(ticket("scripts/tool.py", "scripts/other.sh"))
        self.assertEqual(self.candidates(result),
                         ["tests/test_both.py: imports scripts/tool.py; names scripts/other.sh"])
        self.assertIn("owns_trace: 1 candidate outside Owns (2 owned files traced)",
                      result.stdout.splitlines())

    def test_an_owned_file_that_is_not_in_the_tree_yet_is_skipped(self):
        self.commit({"scripts/tool.py": TOOL, "tests/test_tool.py": "import tool\n"})
        result = self.trace(ticket("scripts/tool.py", "scripts/new.py (new)"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.candidates(result), ["tests/test_tool.py: imports scripts/tool.py"])

    def test_a_generated_mirror_is_never_a_candidate(self):
        self.commit({"scripts/tool.py": TOOL,
                     ".agents/skills/demo/SKILL.md": "Run `scripts/tool.py`.\n",
                     ".claude/skills/demo/SKILL.md": "Run `scripts/tool.py`.\n",
                     ".grok/agents/demo.md": "Run `scripts/tool.py`.\n"})
        result = self.trace(ticket("scripts/tool.py"))
        self.assertEqual(self.candidates(result),
                         [".agents/skills/demo/SKILL.md: names scripts/tool.py"])

    def test_the_output_is_sorted_and_the_same_on_a_second_run(self):
        self.commit({"scripts/tool.py": TOOL, "b.md": "scripts/tool.py\n",
                     "a.md": "scripts/tool.py\n", "c/d.md": "scripts/tool.py\n"})
        first = self.trace(ticket("scripts/tool.py"))
        second = self.trace(ticket("scripts/tool.py"))
        self.assertEqual(first.stdout, second.stdout)
        names = [line.split(":")[0] for line in self.candidates(first)]
        self.assertEqual(names, ["a.md", "b.md", "c/d.md"])

    # AC2: every reader is in Owns, so --strict passes and prints no candidate.

    def test_strict_passes_when_every_reader_is_in_owns(self):
        self.commit({"scripts/tool.py": TOOL,
                     "tests/test_tool.py": "import tool\n",
                     "docs/guide/use.md": "Run `scripts/tool.py`.\n",
                     "e2e/tool.spec.ts": "// drives scripts/tool.py\n"})
        result = self.trace(ticket("scripts/tool.py", "tests/test_tool.py", "docs/guide/",
                                   "e2e/*.spec.ts"), "--strict")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.candidates(result), [])
        self.assertEqual(result.stdout.splitlines(),
                         ["owns_trace: 0 candidates outside Owns (4 owned files traced)"])

    # AC3: one candidate outside Owns fails --strict, which names it.

    def test_strict_fails_on_one_candidate_and_names_it(self):
        self.commit({"scripts/tool.py": TOOL, "tests/test_tool.py": "import tool\n"})
        result = self.trace(ticket("scripts/tool.py"), "--strict")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.candidates(result), ["tests/test_tool.py: imports scripts/tool.py"])
        self.assertIn("--strict", result.stderr)
        self.assertIn("tests/test_tool.py", result.stderr)

    def test_without_strict_a_candidate_does_not_fail_the_run(self):
        self.commit({"scripts/tool.py": TOOL, "tests/test_tool.py": "import tool\n"})
        result = self.trace(ticket("scripts/tool.py"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")

    # AC4: the script changes no file, issue or branch.

    def test_a_run_changes_no_file_ref_or_issue(self):
        self.commit({"scripts/tool.py": TOOL, "tests/test_tool.py": "import tool\n",
                     "src/main.ts": "export const a = 1\n"})
        (self.repo / "untracked.txt").write_text("scripts/tool.py\n")
        bodies = self.tmp / "bodies.json"
        bodies.write_text(json.dumps({"7": ticket("scripts/tool.py", "src/")}))
        log = self.tmp / "gh.log"
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        write_python_fake(bin_dir / "gh", FAKE_GH)
        env = {**self.env, "PATH": f"{bin_dir}{os.pathsep}{self.env['PATH']}",
               "FAKE_GH_LOG": str(log), "FAKE_GH_BODIES": str(bodies)}
        before = self.state()
        for extra in ((), ("--strict",), ("--names",), ("--strict", "--names")):
            with self.subTest(extra=extra):
                # A real process, as the Lead runs it.
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), "--issue", "7", *extra], env=env,
                    cwd=self.repo, capture_output=True, text=True, timeout=60, check=False)
                self.assertIn("tests/test_tool.py: imports scripts/tool.py", result.stdout,
                              result.stdout + result.stderr)
                self.assertEqual(self.state(), before)
        # An untracked file is not searched, and gh was only asked to read the issue.
        self.assertNotIn("untracked.txt", result.stdout)
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(len(calls), 4)
        for call in calls:
            self.assertEqual(call, ["issue", "view", "7", "--json", "body"])

    # AC5: the exported-name search runs only with --names.

    def test_a_file_that_only_uses_an_exported_python_name_needs_the_names_flag(self):
        self.commit({"scripts/tool.py": TOOL,
                     "tests/test_usage.py": "result = helpers.run_tool('a')\n",
                     "tests/test_error.py": "raise ToolError('a')\n",
                     "tests/test_private.py": "_private()\nLIMIT = 4\n"})
        default = self.trace(ticket("scripts/tool.py"), "--strict")
        self.assertEqual(default.returncode, 0, default.stdout + default.stderr)
        self.assertEqual(self.candidates(default), [])
        named = self.trace(ticket("scripts/tool.py"), "--names")
        self.assertEqual(named.returncode, 0, named.stdout + named.stderr)
        self.assertEqual(self.candidates(named),
                         ["tests/test_error.py: uses ToolError of scripts/tool.py",
                          "tests/test_usage.py: uses run_tool of scripts/tool.py"])
        strict = self.trace(ticket("scripts/tool.py"), "--names", "--strict")
        self.assertEqual(strict.returncode, 1, strict.stdout + strict.stderr)

    def test_a_file_that_only_uses_a_typescript_export_needs_the_names_flag(self):
        self.commit({"src/app/format.ts": "export function formatDate(d) { return d }\n"
                                          "export const LOCALE = 'en'\n"
                                          "export default class Formatter {}\n"
                                          "function hidden() {}\n",
                     "e2e/date.spec.ts": "expect(formatDate(now)).toBe('x')\n",
                     "e2e/both.spec.ts": "new Formatter(LOCALE)\n",
                     "e2e/none.spec.ts": "hidden()\n"})
        default = self.trace(ticket("src/app/format.ts"))
        self.assertEqual(self.candidates(default), [])
        named = self.trace(ticket("src/app/format.ts"), "--names")
        self.assertEqual(self.candidates(named),
                         ["e2e/both.spec.ts: uses Formatter, LOCALE of src/app/format.ts",
                          "e2e/date.spec.ts: uses formatDate of src/app/format.ts"])

    def test_an_importer_is_not_listed_again_for_the_names_it_uses(self):
        self.commit({"scripts/tool.py": TOOL,
                     "tests/test_tool.py": "from tool import run_tool\nrun_tool('a')\n"})
        result = self.trace(ticket("scripts/tool.py"), "--names")
        self.assertEqual(self.candidates(result), ["tests/test_tool.py: imports scripts/tool.py"])

    # The bounds: a directory or glob item, and the files that name one owned file.

    def test_a_directory_item_traces_its_tracked_files_up_to_the_bound(self):
        self.commit({"lib/a.py": "A = 1\n", "lib/b.py": "B = 1\n", "lib/c.py": "C = 1\n",
                     "tests/test_a.py": "import a\n", "tests/test_b.py": "import b\n",
                     "tests/test_c.py": "import c\n"})
        whole = self.trace(ticket("lib/"))
        self.assertEqual(self.candidates(whole),
                         ["tests/test_a.py: imports lib/a.py", "tests/test_b.py: imports lib/b.py",
                          "tests/test_c.py: imports lib/c.py"])
        self.assertNotIn("note:", whole.stdout)
        bounded = self.trace(ticket("lib/"), "--max-files", "2")
        self.assertEqual(self.candidates(bounded),
                         ["tests/test_a.py: imports lib/a.py", "tests/test_b.py: imports lib/b.py"])
        self.assertIn("note: `lib/` holds 3 tracked files: only the first 2 traced "
                      "(--max-files 2; 0 traces all)", bounded.stdout.splitlines())
        self.assertIn("owns_trace: 2 candidates outside Owns (2 owned files traced)",
                      bounded.stdout.splitlines())
        everything = self.trace(ticket("lib/"), "--max-files", "0")
        self.assertEqual(everything.stdout, whole.stdout)

    def test_a_glob_item_is_bounded_like_a_directory(self):
        self.commit({"lib/a.py": "A = 1\n", "lib/b.py": "B = 1\n", "lib/c.txt": "c\n",
                     "tests/test_a.py": "import a\n", "tests/test_b.py": "import b\n"})
        result = self.trace(ticket("lib/*.py"), "--max-files", "1")
        self.assertEqual(self.candidates(result), ["tests/test_a.py: imports lib/a.py"])
        self.assertIn("note: `lib/*.py` holds 2 tracked files: only the first 1 traced "
                      "(--max-files 1; 0 traces all)", result.stdout.splitlines())

    def test_a_name_too_many_files_carry_is_counted_not_listed(self):
        self.commit({"scripts/tool.py": TOOL, "tests/test_tool.py": "import tool\n",
                     "a.md": "scripts/tool.py\n", "b.md": "scripts/tool.py\n",
                     "c.md": "tool.py\n"})
        result = self.trace(ticket("scripts/tool.py"), "--max-per-file", "2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # The importer is always listed; the three files that only name it are counted.
        self.assertEqual(self.candidates(result), ["tests/test_tool.py: imports scripts/tool.py"])
        self.assertIn("note: 3 files name or use scripts/tool.py: not listed "
                      "(--max-per-file 2; 0 lists all)", result.stdout.splitlines())
        self.assertIn("owns_trace: 1 candidate outside Owns, 3 more not listed "
                      "(1 owned file traced)", result.stdout.splitlines())
        strict = self.trace(ticket("scripts/tool.py"), "--max-per-file", "3", "--strict")
        self.assertEqual(len(self.candidates(strict)), 4)
        self.assertEqual(strict.returncode, 1)

    def test_strict_fails_on_readers_that_are_counted_but_not_listed(self):
        self.commit({"scripts/tool.py": TOOL, "a.md": "scripts/tool.py\n",
                     "b.md": "scripts/tool.py\n"})
        result = self.trace(ticket("scripts/tool.py"), "--max-per-file", "1", "--strict")
        self.assertEqual(self.candidates(result), [])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("scripts/tool.py", result.stderr)

    # #1580 AC1: ranked classes; importers, tests and values are never capped.

    def test_candidates_are_printed_in_ranked_classes(self):
        self.commit({"scripts/tool.py": TOOL,
                     "scripts/user.py": "import tool\n",
                     "tests/test_tool.py": "import tool\n",
                     "tests/test_cli.py": 'run(["python3", "scripts/tool.py"])\n',
                     "docs/limits.md": "The tool stops at LIMIT = 3 files.\n",
                     "docs/guide.md": "Run `scripts/tool.py` first.\n"})
        result = self.trace(ticket("scripts/tool.py"), "--value", "LIMIT = 3")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[:9], [
            "class 1: files that import an owned module",
            "scripts/user.py: imports scripts/tool.py",
            "tests/test_tool.py: imports scripts/tool.py",
            "class 2: test files that run or name an owned file",
            "tests/test_cli.py: names scripts/tool.py",
            "class 3: files that hold a value the ticket changes",
            "docs/limits.md: holds `LIMIT = 3` at line 1: The tool stops at LIMIT = 3 files.",
            "class 4: files that only name an owned path",
            "docs/guide.md: names scripts/tool.py"])
        self.assertIn("owns_trace: 5 candidates outside Owns (1 owned file traced, 1 value "
                      "searched)", lines)

    def test_importers_tests_and_values_are_never_capped(self):
        files = {"scripts/tool.py": TOOL}
        files.update({f"scripts/user_{n}.py": "import tool\n" for n in range(3)})
        files.update({f"tests/test_run_{n}.py": "SCRIPT = 'scripts/tool.py'\n" for n in range(3)})
        files.update({f"docs/copy_{n}.md": "LIMIT = 3\n" for n in range(3)})
        files.update({f"docs/name_{n}.md": "scripts/tool.py\n" for n in range(3)})
        self.commit(files)
        result = self.trace(ticket("scripts/tool.py"), "--value", "LIMIT = 3",
                            "--max-per-file", "1")
        found = self.classes(result)
        self.assertEqual([line.split(":")[0] for line in found[1]],
                         [f"scripts/user_{n}.py" for n in range(3)])
        self.assertEqual([line.split(":")[0] for line in found[2]],
                         [f"tests/test_run_{n}.py" for n in range(3)])
        self.assertEqual([line.split(":")[0] for line in found[3]],
                         [f"docs/copy_{n}.md" for n in range(3)])
        self.assertNotIn(4, found)
        self.assertIn("note: 3 files name or use scripts/tool.py: not listed "
                      "(--max-per-file 1; 0 lists all)", result.stdout.splitlines())

    def test_adrs_and_the_changelog_are_left_out_of_class_4_unless_all(self):
        self.commit({"scripts/tool.py": TOOL,
                     ".agents/decisions/0001-tool.md": "Adds `scripts/tool.py`.\n",
                     "docs/adr/tool-decision.md": "Uses `scripts/tool.py`.\n",
                     "CHANGELOG.md": "- `scripts/tool.py` added.\n",
                     "docs/guide.md": "Run `scripts/tool.py`.\n"})
        default = self.trace(ticket("scripts/tool.py"), "--strict")
        self.assertEqual(self.candidates(default), ["docs/guide.md: names scripts/tool.py"])
        self.assertIn("note: 3 ADR or changelog files that only name an owned file are left "
                      "out (--all lists them)", default.stdout.splitlines())
        # They are not counted as hidden candidates: one candidate fails --strict.
        self.assertIn("1 candidate outside Owns of", default.stderr)
        self.assertNotIn("more not listed", default.stderr)
        everything = self.trace(ticket("scripts/tool.py"), "--all")
        self.assertEqual(self.candidates(everything),
                         [".agents/decisions/0001-tool.md: names scripts/tool.py",
                          "CHANGELOG.md: names scripts/tool.py",
                          "docs/adr/tool-decision.md: names scripts/tool.py",
                          "docs/guide.md: names scripts/tool.py"])
        self.assertNotIn("left out", everything.stdout)

    def test_a_changelog_that_holds_a_value_stays_in_class_3(self):
        self.commit({"scripts/tool.py": TOOL, "CHANGELOG.md": "- LIMIT = 3 in `scripts/tool.py`.\n"})
        result = self.trace(ticket("scripts/tool.py"), "--value", "LIMIT = 3")
        self.assertEqual(self.classes(result),
                         {3: ["CHANGELOG.md: holds `LIMIT = 3` at line 1: - LIMIT = 3 in "
                              "`scripts/tool.py`.; names scripts/tool.py"]})

    # #1580 AC2: the values a ticket changes, from its `**Values**:` line or --value.

    def test_the_values_line_of_the_plan_note_is_searched(self):
        self.commit({"scripts/tool.py": TOOL,
                     "tests/fixture.py": "\n\nDEFAULT = ['max-per-file', 'other']\n",
                     "docs/rules.md": "| a rule | None automatic: run it |\n" * 3,
                     "docs/regex.md": "None-automatic, max_per_file\n"})
        body = ticket("scripts/tool.py") + "- **Values**: `max-per-file`, `None automatic`\n"
        result = self.trace(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.classes(result), {3: [
            "docs/rules.md: holds `None automatic` at line 1, and 2 more lines: "
            "| a rule | None automatic: run it |",
            "tests/fixture.py: holds `max-per-file` at line 3: "
            "DEFAULT = ['max-per-file', 'other']"]})
        self.assertIn("owns_trace: 2 candidates outside Owns (1 owned file traced, 2 values "
                      "searched)", result.stdout.splitlines())

    def test_a_value_is_searched_as_a_fixed_string_outside_owns_and_mirrors(self):
        self.commit({"scripts/tool.py": "PATTERN = 'a.b'\n",
                     "docs/dot.md": "a.b\n", "docs/any.md": "axb\n",
                     ".claude/skills/demo/SKILL.md": "a.b\n",
                     "docs/owned.md": "a.b\n"})
        result = self.trace(ticket("scripts/tool.py", "docs/owned.md"), "--value", "a.b")
        self.assertEqual(self.candidates(result), ["docs/dot.md: holds `a.b` at line 1: a.b"])

    def test_values_from_the_line_and_the_option_are_searched_once_each(self):
        self.commit({"scripts/tool.py": TOOL, "a.md": "alpha\n", "b.md": "beta\n"})
        body = ticket("scripts/tool.py") + "- **Values**: `alpha`\n"
        result = self.trace(body, "--value", "beta", "--value", "alpha")
        self.assertEqual(self.candidates(result), ["a.md: holds `alpha` at line 1: alpha",
                                                   "b.md: holds `beta` at line 1: beta"])
        self.assertIn("(1 owned file traced, 2 values searched)", result.stdout)

    def test_a_long_matched_line_is_cut_around_the_value(self):
        line = "x" * 100 + " None automatic " + "y" * 100
        self.commit({"scripts/tool.py": TOOL, "docs/long.md": line + "\n"})
        result = self.trace(ticket("scripts/tool.py"), "--value", "None automatic")
        [candidate] = self.candidates(result)
        self.assertIn("None automatic", candidate)
        self.assertLess(len(candidate), 160, candidate)
        self.assertIn("...", candidate)

    def test_an_empty_value_is_a_usage_error(self):
        result = self.trace(ticket("scripts/tool.py"), "--value", "")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("--value", result.stderr)

    def test_the_values_line_is_read_from_the_plan_note_only(self):
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        from lib.owns import plan_values
        owns = "## Plan note\n- **Owns**: `a.py`\n"
        self.assertIsNone(plan_values(owns))
        self.assertEqual(plan_values(owns + "- **Values**: `max-per-file`, `None automatic`\n"),
                         ["max-per-file", "None automatic"])
        self.assertEqual(plan_values(owns + "- **Values**: `a`\n- **Values**: `b`, `a`\n"),
                         ["a", "b"])
        self.assertEqual(plan_values(owns + "- **Values**: none\n"), [])
        elsewhere = "## Context\n- **Values**: `x`\n\n" + owns
        self.assertIsNone(plan_values(elsewhere))
        fenced = owns + "```\n- **Values**: `x`\n```\n"
        self.assertIsNone(plan_values(fenced))

    # #1581 AC3: .agents/couplings.json adds coupled docs outside Owns as class-3 candidates.

    def test_coupled_doc_outside_owns_is_a_class_3_candidate(self):
        couplings = {
            "couplings": [
                {
                    "source": "scripts/tool.py",
                    "key": "LIMIT",
                    "docs": [{"path": "README.md", "anchors": ["## Limits", "**Version**:"]}],
                },
                {
                    "source": ".github/workflows/*.yml",
                    "docs": [{"path": "docs/guide.md", "anchors": ["## Workflows"]}],
                },
            ]
        }
        self.commit({
            "scripts/tool.py": TOOL,
            ".github/workflows/ci.yml": "name: CI\n",
            "README.md": "## Limits\n\n**Version**: 1.0.0\n",
            "docs/guide.md": "## Workflows\n",
            "docs/other1.md": "scripts/tool.py\n",
            "docs/other2.md": "scripts/tool.py\n",
            ".agents/couplings.json": json.dumps(couplings),
        })
        result = self.trace(ticket("scripts/tool.py", ".github/workflows/ci.yml"),
                            "--max-per-file", "1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        found = self.classes(result)
        self.assertEqual(found[3], [
            "README.md: coupled to scripts/tool.py (LIMIT) (`## Limits`, `**Version**:`)",
            "docs/guide.md: coupled to .github/workflows/*.yml (`## Workflows`)",
        ])
        self.assertNotIn(4, found)
        strict = self.trace(ticket("scripts/tool.py"), "--strict")
        self.assertEqual(strict.returncode, 1, strict.stdout + strict.stderr)
        self.assertIn("README.md", strict.stderr)

    def test_coupled_doc_already_in_owns_is_not_a_candidate(self):
        couplings = {
            "couplings": [{
                "source": "scripts/tool.py",
                "key": "LIMIT",
                "docs": [{"path": "README.md", "anchors": ["## Limits"]}],
            }]
        }
        self.commit({
            "scripts/tool.py": TOOL,
            "README.md": "## Limits\n",
            ".agents/couplings.json": json.dumps(couplings),
        })
        result = self.trace(ticket("scripts/tool.py", "README.md"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(3, self.classes(result))
        self.assertFalse(any(line.startswith("README.md:") for line in self.candidates(result)),
                         result.stdout)

    def test_absent_couplings_table_skips_the_coupling_class(self):
        self.commit({"scripts/tool.py": TOOL, "README.md": "## Limits\n"})
        self.assertFalse((self.repo / ".agents" / "couplings.json").exists())
        result = self.trace(ticket("scripts/tool.py"), "--strict")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.candidates(result), [])

    def test_malformed_couplings_table_stops_the_run(self):
        self.commit({"scripts/tool.py": TOOL, ".agents/couplings.json": "{bad json\n"})
        result = self.trace(ticket("scripts/tool.py"))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(".agents/couplings.json", result.stderr)
        self.commit({".agents/couplings.json": json.dumps({"couplings": "not-a-list"})})
        bad_schema = self.trace(ticket("scripts/tool.py"))
        self.assertEqual(bad_schema.returncode, 2, bad_schema.stdout + bad_schema.stderr)
        self.assertIn(".agents/couplings.json", bad_schema.stderr)

    # What stops the run: exit 2, never the --strict status.

    def test_a_ticket_without_a_readable_owns_line_stops_with_the_reason(self):
        self.commit({"scripts/tool.py": TOOL})
        for body, reason in (("## Context\nNo plan note.\n", "no `## Plan note` section"),
                             ("## Plan note\n- **Owns**: scripts/tool.py\n", "malformed")):
            with self.subTest(reason=reason):
                result = self.trace(body, "--issue", "7")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("#7", result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertEqual(result.stdout, "")

    def test_an_issue_gh_cannot_read_stops_the_run(self):
        self.commit({"scripts/tool.py": TOOL})
        bodies = self.tmp / "bodies.json"
        bodies.write_text("{}")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        write_python_fake(bin_dir / "gh", FAKE_GH)
        env = {**self.env, "PATH": f"{bin_dir}{os.pathsep}{self.env['PATH']}",
               "FAKE_GH_LOG": str(self.tmp / "gh.log"), "FAKE_GH_BODIES": str(bodies)}
        result = run_script(SCRIPT, ["--issue", "9", "--strict"], env=env, cwd=self.repo)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("HTTP 404", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_a_body_file_that_cannot_be_read_stops_the_run(self):
        self.commit({"scripts/tool.py": TOOL})
        result = run_script(SCRIPT, ["--body-file", str(self.tmp / "missing.md")],
                            env=self.env, cwd=self.repo)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("missing.md", result.stderr)

    def test_outside_a_git_repository_the_run_stops(self):
        body_file = self.tmp / "body.md"
        body_file.write_text(ticket("scripts/tool.py"))
        outside = self.tmp / "plain"
        outside.mkdir()
        env = {**self.env, "GIT_CEILING_DIRECTORIES": str(self.tmp)}
        result = run_script(SCRIPT, ["--body-file", str(body_file)], env=env, cwd=outside)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("git", result.stderr)

    def test_the_issue_or_a_body_file_is_required(self):
        result = run_script(SCRIPT, ["--strict"], env=self.env, cwd=self.repo)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("--issue", result.stderr)

    def test_a_run_from_a_subdirectory_reads_the_whole_repository(self):
        self.commit({"scripts/tool.py": TOOL, "tests/test_tool.py": "import tool\n",
                     "docs/guide.md": "scripts/tool.py\n"})
        body_file = self.tmp / "body.md"
        body_file.write_text(ticket("scripts/tool.py"))
        result = run_script(SCRIPT, ["--body-file", str(body_file)], env=self.env,
                            cwd=self.repo / "docs")
        self.assertEqual(self.candidates(result),
                         ["tests/test_tool.py: imports scripts/tool.py",
                          "docs/guide.md: names scripts/tool.py"])


if __name__ == "__main__":
    unittest.main()
