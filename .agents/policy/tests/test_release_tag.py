"""Tests for scripts/release_tag.py, the release tag message check (#400, #419, #456).

A release tag message is the milestone title verbatim, `M<nn> — <Description> (v<version>)`, an
em dash (U+2014) with a single space on each side: the one standard of template ADR 0041, which
retired the `release-dash` form `Release vX.Y.Z — <description>` and the `release_tag_pattern`
setting that picked it (git-orchestration Section 10, Post-Merge Release Publishing). Tags made
before keep their messages; only new tags are checked.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import importlib.util
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from script_harness import QUIET_GIT, run_script

REPO_ROOT = Path(__file__).resolve().parents[3]
HELPER = REPO_ROOT / "scripts" / "release_tag.py"
sys.path.insert(0, str(REPO_ROOT / ".agents" / "policy"))

import policy  # noqa: E402

DASH = "—"
RELEASE_DASH = f"Release v0.21.0 {DASH} Delivery robustness and downstream feedback"
TITLE = f"M14 {DASH} Delivery robustness and downstream feedback (v0.21.0)"
OLD_FORM = "M14 Delivery robustness and downstream feedback (v0.21.0)"
SYNC = REPO_ROOT / "components" / "project-sync" / "project_sync.py"


def load_helper():
    spec = importlib.util.spec_from_file_location("release_tag", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OneStandardTest(unittest.TestCase):
    """One tag message form for every project; `release-dash` is retired (#456)."""

    def setUp(self):
        self.helper = load_helper()

    def test_the_pattern_is_stated_once(self):
        self.assertEqual(self.helper.MILESTONE_TITLE_PATTERN,
                         f"M<nn> {DASH} <Description> (v<version>)")

    def test_no_pattern_setting_is_left(self):
        for name in ("PATTERN", "PATTERNS", "DEFAULT_PATTERN", "STATED", "configured_pattern",
                     "milestone_description", "DEFAULT_CONFIG"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(self.helper, name))
        self.assertEqual(list(inspect.signature(self.helper.check_message).parameters),
                         ["version", "message", "milestone_title"])

    def test_a_release_dash_message_fails(self):
        for milestone in (None, TITLE):
            with self.subTest(milestone=milestone):
                self.assertIsNotNone(self.helper.check_message("0.21.0", RELEASE_DASH, milestone))
        self.assertIn(self.helper.MILESTONE_TITLE_PATTERN,
                      self.helper.check_message("0.21.0", RELEASE_DASH))


class MilestoneTitlePatternTest(unittest.TestCase):
    """The message is the milestone title verbatim (#419, #456)."""

    def setUp(self):
        self.helper = load_helper()

    def check(self, version, message, milestone=None):
        return self.helper.check_message(version, message, milestone)

    def test_a_message_equal_to_the_title_passes(self):
        for version in ("0.21.0", "v0.21.0"):
            with self.subTest(version=version):
                self.assertIsNone(self.check(version, TITLE))
                self.assertIsNone(self.check(version, TITLE, TITLE))
        self.assertIsNone(self.check("1.0.0", f"M100 {DASH} First stable (v1.0.0)"))

    def test_a_message_other_than_the_title_fails(self):
        other = f"M14 {DASH} Delivery robustness (v0.21.0)"
        reason = self.check("0.21.0", other, TITLE)
        self.assertIn(TITLE, reason)

    def test_a_message_that_does_not_match_fails(self):
        cases = {
            "missing number": f"M {DASH} Delivery robustness (v0.21.0)",
            "no M": f"14 {DASH} Delivery robustness (v0.21.0)",
            "one-digit number": f"M4 {DASH} Delivery robustness (v0.21.0)",
            "hyphen instead of em dash": "M14 - Delivery robustness (v0.21.0)",
            "en dash": "M14 – Delivery robustness (v0.21.0)",
            "trailing period": f"M14 {DASH} Delivery robustness (v0.21.0).",
            "period before the version": f"M14 {DASH} Delivery robustness. (v0.21.0)",
            "newline": f"M14 {DASH} Delivery robustness\nand feedback (v0.21.0)",
            "trailing newline": TITLE + "\n",
            "empty description": f"M14 {DASH}  (v0.21.0)",
            "double space": f"M14 {DASH} Delivery  robustness (v0.21.0)",
            "no version": f"M14 {DASH} Delivery robustness",
            "release dash form": RELEASE_DASH,
            "project name form": "Neo v0.9.1",
            "empty": "",
        }
        for name, message in cases.items():
            with self.subTest(name):
                self.assertIsNotNone(self.check("0.21.0", message))

    def test_a_one_digit_number_names_the_padding(self):
        reason = self.check("0.21.0", f"M4 {DASH} Delivery robustness (v0.21.0)")
        self.assertIn("two digits", reason)

    def test_a_version_that_differs_from_the_tags_fails(self):
        for version in ("0.22.0", "0.20.0", "1.21.0", "0.21.0-alpha"):
            with self.subTest(version=version):
                reason = self.check(version, TITLE)
                self.assertIn("v0.21.0", reason)
        reason = self.check("0.22.0", TITLE, TITLE)
        self.assertIn("v0.21.0", reason)

    def test_the_old_milestone_form_is_not_a_tag_message(self):
        self.assertIsNotNone(self.check("0.21.0", OLD_FORM))
        self.assertIsNotNone(self.check("0.21.0", OLD_FORM, OLD_FORM))

    @unittest.skipUnless(SYNC.exists(), "project has no board sync component")
    def test_the_board_sync_accepts_both_milestone_forms(self):
        spec = importlib.util.spec_from_file_location("project_sync", SYNC)
        sync = importlib.util.module_from_spec(spec)
        sys.modules.setdefault("project_sync", sync)
        spec.loader.exec_module(sync)
        self.assertTrue(sync.MILESTONE_NAME.match(OLD_FORM))
        self.assertTrue(sync.MILESTONE_NAME.match(TITLE))

    def test_a_pre_release_version_passes(self):
        title = f"M01 {DASH} First preview (v0.1.0-alpha)"
        for version in ("0.1.0-alpha", "v0.1.0-alpha"):
            with self.subTest(version=version):
                self.assertIsNone(self.check(version, title))
                self.assertIsNone(self.check(version, title, title))
        self.assertIsNone(self.check("1.0.0-rc.1", f"M20 {DASH} Stable (v1.0.0-rc.1)"))
        self.assertIsNotNone(self.check("0.1.0", title))
        self.assertIsNotNone(self.check("0.1.0-beta", title))

    def test_a_patch_release_takes_its_parent_milestones_title(self):
        for version in ("0.21.1", "v0.21.2"):
            with self.subTest(version=version):
                self.assertIsNone(self.check(version, TITLE))
                self.assertIsNone(self.check(version, TITLE, TITLE))
        patch_parent = f"M05 {DASH} Policy hardening (v0.13.1)"
        self.assertIsNone(self.check("0.13.2", patch_parent))
        # Only a later patch of the same MAJOR.MINOR: never an earlier or another minor.
        for version in ("0.13.0", "0.14.1", "1.13.2", "0.13.2-rc1"):
            with self.subTest(version=version):
                self.assertIsNotNone(self.check(version, patch_parent))

    def test_an_invalid_version_fails(self):
        for version in ("1", "v1.0", "0.21", "", "0.21.0-", "0.21.0-a..b"):
            with self.subTest(version=version):
                self.assertIsNotNone(self.check(version, TITLE))


class HotfixTitleTest(unittest.TestCase):
    """A hotfix milestone takes no `M<nn>`: `Hotfix v<version> — <Summary>` (#613)."""

    def setUp(self):
        self.helper = load_helper()

    def check(self, version, message, milestone=None):
        return self.helper.check_message(version, message, milestone)

    def test_the_hotfix_pattern_is_stated(self):
        self.assertEqual(self.helper.HOTFIX_TITLE_PATTERN, f"Hotfix v<version> {DASH} <Summary>")

    def test_a_hotfix_title_of_its_own_version_passes(self):
        for version, title in (("0.22.1", f"Hotfix v0.22.1 {DASH} Repair the notes link"),
                               ("v0.26.45.1", f"Hotfix v0.26.45.1 {DASH} Fix the build")):
            with self.subTest(version=version):
                self.assertIsNone(self.check(version, title))
                self.assertIsNone(self.check(version, title, title))

    def test_a_hotfix_title_names_only_its_own_version(self):
        title = f"Hotfix v0.22.1 {DASH} Repair the notes link"
        for version in ("0.22.2", "0.22.0", "0.22.1.1"):
            with self.subTest(version=version):
                self.assertIn("v0.22.1", self.check(version, title))

    def test_a_malformed_hotfix_title_fails(self):
        cases = {
            "no v": f"Hotfix 0.22.1 {DASH} Repair",
            "hyphen": "Hotfix v0.22.1 - Repair",
            "trailing period": f"Hotfix v0.22.1 {DASH} Repair.",
            "empty summary": f"Hotfix v0.22.1 {DASH} ",
            "numbered": f"M07 {DASH} Hotfix v0.22.1 {DASH} Repair",
            "lower case": f"hotfix v0.22.1 {DASH} Repair",
        }
        for name, message in cases.items():
            with self.subTest(name):
                self.assertIsNotNone(self.check("0.22.1", message))

    def test_a_failed_message_names_both_forms(self):
        reason = self.check("0.22.1", "Neo v0.22.1")
        self.assertIn(self.helper.MILESTONE_TITLE_PATTERN, reason)
        self.assertIn(self.helper.HOTFIX_TITLE_PATTERN, reason)


class FourPartVersionTest(unittest.TestCase):
    """A calendar-versioned project's four-part version `X.Y.Z.N` is a release version (#613)."""

    def setUp(self):
        self.helper = load_helper()

    def test_a_milestone_title_of_a_four_part_version_passes(self):
        title = f"M07 {DASH} Weekly release (v0.26.45.1)"
        self.assertIsNone(self.helper.check_message("0.26.45.1", title, title))

    def test_a_four_part_version_takes_no_parent_title(self):
        # The parent rule is for three-part patches; a micro segment has its own milestone.
        title = f"M06 {DASH} Weekly release (v0.26.45)"
        self.assertIn("v0.26.45", self.helper.check_message("0.26.45.1", title))
        self.assertIsNotNone(self.helper.check_message(
            "0.26.46", f"M07 {DASH} Weekly release (v0.26.45.1)"))

    def test_a_five_part_version_fails(self):
        self.assertIsNotNone(self.helper.check_message(
            "0.26.45.1.2", f"Hotfix v0.26.45.1.2 {DASH} Fix the build"))


class CliTest(unittest.TestCase):
    """`python3 scripts/release_tag.py <version> [<message>] [--milestone <title>]`."""

    def test_a_matching_message_exits_zero(self):
        result = run_script(HELPER, ["0.21.0", TITLE, "--milestone", TITLE])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("v0.21.0", result.stdout)
        self.assertIn(load_helper().MILESTONE_TITLE_PATTERN, result.stdout)

    def test_a_release_dash_message_exits_one_with_the_reason(self):
        result = run_script(HELPER, ["0.21.0", RELEASE_DASH])
        self.assertEqual(result.returncode, 1)
        self.assertIn(load_helper().MILESTONE_TITLE_PATTERN, result.stderr)

    def test_the_config_option_is_gone(self):
        result = run_script(HELPER, ["0.21.0", TITLE, "--config", "config.json"])
        self.assertEqual(result.returncode, 2)

    def test_a_real_process_run(self):
        result = subprocess.run([sys.executable, str(HELPER), "1", "v1"],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr.strip())


class LocalTagTest(unittest.TestCase):
    """Without a message, the check reads the subject of the local annotated tag v<version>."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        env = {**os.environ, **QUIET_GIT, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        self.env = env
        self.git("init", "-q")
        self.git("commit", "-q", "--allow-empty", "-m", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True,
                       capture_output=True)

    def test_an_annotated_tag_with_the_milestone_title_passes(self):
        self.git("tag", "-a", "v0.21.0", "-m", TITLE)
        result = run_script(HELPER, ["0.21.0", "--milestone", TITLE], cwd=self.repo)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_an_annotated_tag_with_another_message_fails(self):
        for version, message in (("1.0.0", "wip"), ("0.21.0", RELEASE_DASH)):
            with self.subTest(message=message):
                self.git("tag", "-a", f"v{version}", "-m", message)
                result = run_script(HELPER, [version], cwd=self.repo)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)

    def test_a_lightweight_or_missing_tag_fails(self):
        self.git("tag", "v1.0.0")
        for version in ("1.0.0", "2.0.0"):
            with self.subTest(version=version):
                result = run_script(HELPER, [version], cwd=self.repo)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"v{version}", result.stderr)


class RetiredSettingTest(unittest.TestCase):
    """A config that still names `release_tag_pattern` changes nothing (#456)."""

    def test_a_checkout_config_naming_release_dash_is_not_read(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "scripts").mkdir()
        (root / ".agents").mkdir()
        script = root / "scripts" / "release_tag.py"
        shutil.copy(HELPER, script)
        (root / ".agents" / "config.json").write_text(
            json.dumps({"release_tag_pattern": "release-dash"}))
        for message, code in ((TITLE, 0), (RELEASE_DASH, 1)):
            with self.subTest(message=message):
                result = subprocess.run([sys.executable, str(script), "0.21.0", message],
                                        cwd=root, capture_output=True, text=True, check=False)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)


class TagAskMessageTest(unittest.TestCase):
    """The policy's ask for creating and pushing tags names the one standard (#400, #456)."""

    def test_the_tag_asks_name_the_milestone_title_form_only(self):
        helper = load_helper()
        for command in ("git tag -a v0.20.0 -m x", "git tag -s v1 -m wip",
                        "git push origin v0.20.0 --follow-tags", "git push origin --tags",
                        "git push origin refs/tags/v0.20.0"):
            with self.subTest(command=command):
                decision = policy.evaluate(command, {}, project=None)
                self.assertEqual(decision.action, "ask")
                self.assertIn(helper.MILESTONE_TITLE_PATTERN, decision.reason)
                self.assertNotIn("Release v<version>", decision.reason)
                self.assertNotIn("release_tag_pattern", decision.reason)


if __name__ == "__main__":
    unittest.main()
