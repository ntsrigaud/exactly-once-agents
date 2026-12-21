"""No shipped file tells anyone to post a MAINTAINER-VERDICT line (template ADR 0063, #807).

The template ADR 0063 decision 1 removed the line: the merge helper reads only a recorded
REVIEW-VERDICT, and the command policy keeps denying the line to every agent. The shipped files
are the ones `scripts/install.sh` installs (its template trees, its template files, and the
files of its runtime table) plus the README. A shipped line may still name the line only to say
that it no longer counts. Decision records and the changelog are history and stay as written;
tests post the line to check that it is denied.
"""
import importlib.util
import re
import unittest
from pathlib import Path
from unittest import mock

import runtime_table

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALLER = REPO_ROOT / "scripts" / "install.sh"
# The template's own README and Template CI: an installed project has neither (#949).
TEMPLATE_README = REPO_ROOT / "README.md"
TEMPLATE_CI = REPO_ROOT / ".github" / "workflows" / "template-ci.yml"
LINE = "MAINTAINER-VERDICT"
# The policy's own pattern for the line it denies; it names the line as code, not as advice.
PATTERN = re.compile(r"^MAINTAINER_VERDICT = re\.compile\(")
HISTORY = (".agents/decisions/", "CHANGELOG.md")
POST_LINE = re.compile(r"MAINTAINER-VERDICT\s*:", re.IGNORECASE)
POST_VERB = re.compile(
    r"(?:\bpost(?:s|ed)?\b[^.\n`|]{0,60}MAINTAINER-VERDICT|"
    r"MAINTAINER-VERDICT[^.\n`|]{0,60}\bpost(?:s|ed)?\b)",
    re.IGNORECASE,
)
REMOVAL_NOTICE = re.compile(
    r"(?:`)?MAINTAINER-VERDICT(?:`)?\s+line(?:\s*,\s*which)?\s+no\s+longer\s+counts?",
    re.IGNORECASE,
)


def installer_list(name, text):
    """The paths of a bash array the installer assigns (`NAME=(...)`) or extends (`NAME+=(...)`)."""
    paths = []
    for match in re.finditer(rf"^\s*{name}\+?=\(([^)]*)\)", text, re.MULTILINE):
        paths += match.group(1).split()
    return paths


def shipped_files():
    text = INSTALLER.read_text(encoding="utf-8")
    roots = installer_list("TEMPLATE_TREES", text) + installer_list("TEMPLATE_FILES", text)
    roots += [path for _, _, path in runtime_table.rows()] + ["README.md"]
    files = set()
    for root in roots:
        path = REPO_ROOT / root
        if path.is_dir():
            files.update(f for f in path.rglob("*") if f.is_file())
        elif path.is_file():
            files.add(path)
    return sorted(files)


def is_exempt(rel):
    return rel.startswith(HISTORY) or "/tests/" in f"/{rel}" or "__pycache__" in rel


def line_advises_maintainer_verdict(line):
    """True when a shipped line tells anyone to post the line, not only that it was removed."""
    if LINE not in line:
        return False
    if PATTERN.match(line):
        return False
    if POST_LINE.search(line) or POST_VERB.search(line):
        return True
    if REMOVAL_NOTICE.search(line):
        return False
    return True


def scan_offenders(files=None):
    """Each `rel:number` of a shipped line that advises posting MAINTAINER-VERDICT."""
    offenders = []
    for path in files or shipped_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        if is_exempt(rel):
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(lines, 1):
            if line_advises_maintainer_verdict(line):
                offenders.append(f"{rel}:{number}")
    return offenders


class MaintainerVerdictRemovedTest(unittest.TestCase):
    def test_the_installer_lists_are_read(self):
        files = {f.relative_to(REPO_ROOT).as_posix() for f in shipped_files()}
        for rel in ("AGENTS.md", "CLAUDE.md", "scripts/agent_merge.py",
                    ".agents/policy/policy.py",
                    ".agents/skills/agent-delivery/references/3-the-reviewer-loop.md"):
            with self.subTest(rel=rel):
                self.assertIn(rel, files)

    @unittest.skipUnless(TEMPLATE_CI.exists() and TEMPLATE_README.exists(),
                         "not the template repository")
    def test_the_template_readme_is_read(self):
        files = {f.relative_to(REPO_ROOT).as_posix() for f in shipped_files()}
        self.assertIn("README.md", files)

    @runtime_table.skip_unless_listed("grok")
    def test_the_grok_files_are_read(self):
        # A Grok Build project file is installed only when runtimes lists grok or is absent (#887;
        # the Cursor files it read before are gone, #1390).
        files = {f.relative_to(REPO_ROOT).as_posix() for f in shipped_files()}
        self.assertIn(".grok/hooks/policy.json", files)

    def test_no_shipped_file_tells_anyone_to_post_the_line(self):
        offenders = scan_offenders()
        self.assertEqual(offenders, [], f"a shipped line names {LINE} without saying it "
                                        f"no longer counts (template ADR 0063)")

    def test_the_check_flags_advice_and_passes_a_void_mention(self):
        cases = (
            ("the maintainer posts `MAINTAINER-VERDICT: APPROVE` on the head", True),
            ("a `MAINTAINER-VERDICT` line no longer counts (template ADR 0063)", False),
            ("post MAINTAINER-VERDICT: APPROVE; the old rule no longer counts", True),
            ("Approve by MAINTAINER-VERDICT: CHANGES though it no longer counts", True),
        )
        for line, advises in cases:
            with self.subTest(line=line):
                self.assertEqual(line_advises_maintainer_verdict(line), advises)


def with_runtimes(config):
    """A fresh copy of this module whose skip decorators read `config` as the project's (#887)."""
    spec = importlib.util.spec_from_file_location("maintainer_verdict_copy", __file__)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(runtime_table, "project_config", return_value=config):
        spec.loader.exec_module(module)
    return module


def run_one(module, name):
    result = unittest.TestResult()
    module.MaintainerVerdictRemovedTest(name).run(result)
    return result


class RuntimesTest(unittest.TestCase):
    """The Grok checks skip when a valid `runtimes` leaves Grok out, and run otherwise (#887)."""

    GROK = "test_the_grok_files_are_read"
    REST = "test_the_installer_lists_are_read"

    def test_grok_checks_skip_when_runtimes_leaves_grok_out(self):
        module = with_runtimes({"runtimes": ["claude", "antigravity"]})
        grok = run_one(module, self.GROK)
        self.assertEqual(len(grok.skipped), 1)
        self.assertIn("runtimes", grok.skipped[0][1])
        rest = run_one(module, self.REST)
        self.assertTrue(rest.wasSuccessful(), rest.failures + rest.errors)
        self.assertEqual(rest.skipped, [])

    def test_grok_checks_run_when_runtimes_is_absent_or_lists_grok(self):
        # Ran, not skipped: whether it passes is the Grok check's own result, not this one's.
        for config in ({}, {"runtimes": ["claude", "grok"]}):
            with self.subTest(config=config):
                result = run_one(with_runtimes(config), self.GROK)
                self.assertEqual(result.testsRun, 1)
                self.assertEqual(result.skipped, [])


if __name__ == "__main__":
    unittest.main()