"""Tests for scripts/pr_checks.py, the pull request hygiene checks (template ADR 0009).

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import contextlib
import http.client
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from git_fixtures import Commit, repository_copy
from script_harness import QUIET_GIT, run_script
from skill_text import skill_text

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "pr_checks.py"
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import pr_checks  # noqa: E402

TYPES = ("feat", "fix", "docs", "style", "refactor", "perf", "test", "build", "ci", "chore",
         "revert")


def prose(length):
    """A body line of `length` characters with a space, so it can wrap (one token is exempt)."""
    return "x" * (length // 2) + " " + "x" * (length - length // 2 - 1)


class TitleTest(unittest.TestCase):
    def test_accepts_conventional_titles(self):
        for title in ("feat(sprint-1): add sprint goal", "fix(ticket-1.3): close race",
                      "chore(my-app): tidy", "fix(core): handle empty config", "chore: bump version",
                      "refactor(a/b.c_d): move module", "docs(governance): record 0009"):
            with self.subTest(title=title):
                self.assertEqual(pr_checks.title_problems(title), [])

    def test_rejects_malformed_titles(self):
        for title in ("update stuff", "feature(core): unknown type", "fix(core) missing colon",
                      "fix(a\\b): backslash in scope", "fix(): empty scope", "fix(core):"):
            with self.subTest(title=title):
                self.assertTrue(pr_checks.title_problems(title))

    def test_rejects_every_type_used_as_its_own_scope(self):
        for kind in TYPES:
            with self.subTest(kind=kind):
                self.assertTrue(pr_checks.repeats_type(f"{kind}({kind}): add something"))

    def test_area_scopes_and_look_alikes_are_not_repeats(self):
        for subject in ("docs(governance): record 0008", "ci(infra): add a runner smoke test",
                        "docs: fix a typo", "fix(fixtures): repair a fixture",
                        "test(ci): cover the title check", "docs(docs-site): move pages"):
            with self.subTest(subject=subject):
                self.assertFalse(pr_checks.repeats_type(subject))


class AllowedScopeTest(unittest.TestCase):
    """A scope comes from `git_scopes` in .agents/config.json (#266)."""

    def test_scopes_outside_the_list_are_named(self):
        subjects = ["feat(core): add", "docs(readme): bump", "fix: no scope",
                    "chore(skills): sync", "update stuff"]
        self.assertEqual(pr_checks.scope_problems(subjects, ["core", "api"]),
                         ["docs(readme): bump", "chore(skills): sync"])

    def test_no_list_checks_nothing(self):
        for scopes in (None, []):
            with self.subTest(scopes=scopes):
                self.assertEqual(pr_checks.scope_problems(["docs(readme): x"], scopes), [])

    def test_the_list_is_read_from_the_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            self.assertIsNone(pr_checks.allowed_scopes(path))
            path.write_text(json.dumps({"commit_subject_max": 75}))
            self.assertIsNone(pr_checks.allowed_scopes(path))
            path.write_text(json.dumps({"git_scopes": []}))
            self.assertEqual(pr_checks.allowed_scopes(path), [])
            path.write_text(json.dumps({"git_scopes": ["core", "readme"]}))
            self.assertEqual(pr_checks.allowed_scopes(path), ["core", "readme"])

    def test_an_invalid_list_is_rejected(self):
        for value in ("core", ["core", 3], {"core": 1}, [""]):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                path.write_text(json.dumps({"git_scopes": value}))
                with self.assertRaisesRegex(ValueError, "git_scopes"):
                    pr_checks.allowed_scopes(path)


# ci.yml's checkout ref: the merge ref of `pr` on a merge-check dispatch, else empty (#1621).
MERGE_CHECK_REF = "${{ inputs.pr && format('refs/pull/{0}/merge', inputs.pr) || '' }}"


class WorkflowConfigTest(unittest.TestCase):
    """CI reads the config the PR itself carries, never one an older ref controls (#266).

    A `pull_request` run checks out the PR's merge ref, which holds the PR head's
    .agents/config.json; `pull_request_target`, or a checkout of another `ref`, would run the
    checks against the base branch's config instead.
    """

    def test_the_workflows_check_out_the_pull_request(self):
        for name in ("pr-checks.yml", "ci.yml"):
            with self.subTest(workflow=name):
                text = (REPO_ROOT / ".github" / "workflows" / name).read_text()
                self.assertIn("scripts/pr_checks.py", text)
                self.assertIn("  pull_request:", text)
                self.assertNotIn("pull_request_target", text)
                # The one `ref:` allowed is ci.yml's merge check (#1621): empty, so the event's
                # own ref, on every event but a workflow_dispatch with `pr`.
                refs = re.findall(r"(?m)^\s+ref:(.*)$", text)
                self.assertEqual([value for value in refs if value.strip() != MERGE_CHECK_REF], [])

    def test_the_workflows_pass_the_pr_author_from_the_event(self):
        # #402: the Issue Reference exemption reads the author only from the event payload.
        for name in ("pr-checks.yml", "ci.yml"):
            with self.subTest(workflow=name):
                text = (REPO_ROOT / ".github" / "workflows" / name).read_text()
                steps = re.split(r"(?m)^      - name:", text)
                step = next(s for s in steps if "python3 scripts/pr_checks.py" in s)
                env = step.split("        run:", 1)[0]
                self.assertRegex(env, r"(?m)^          PR_AUTHOR: "
                                      r"\$\{\{ github\.event\.pull_request\.user\.login \}\}$")

    def test_pr_hygiene_token_can_read_the_ticket_issue(self):
        # AC4: in a private repository the acceptance evidence row reads the ticket issue,
        # which needs `issues: read`; without it the row warns and skips in CI.
        text = (REPO_ROOT / ".github" / "workflows" / "pr-checks.yml").read_text()
        match = re.search(r"(?m)^permissions:\n((?:  \S.*\n)+)", text)
        self.assertIsNotNone(match, "no top-level permissions block")
        lines = [line.strip() for line in match.group(1).splitlines()]
        self.assertEqual(sorted(lines),
                         ["contents: read", "issues: read", "pull-requests: read"])

    def test_the_quality_gate_job_can_read_the_ticket_issue(self):
        # AC4: ci.yml's quality-gate job runs scripts/pr_checks.py too, so its block needs
        # `issues: read` as well; read as plain text, scoped to that job.
        text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()
        job = re.search(r"(?ms)^  quality-gate:\n(.*?)(?=^  \S|\Z)", text)
        self.assertIsNotNone(job, "no quality-gate job")
        match = re.search(r"(?m)^    permissions:\n((?:      \S.*\n)+)", job.group(1))
        self.assertIsNotNone(match, "no permissions block in the quality-gate job")
        lines = [line.strip() for line in match.group(1).splitlines()]
        self.assertEqual(sorted(lines), ["contents: read", "issues: read", "packages: read",
                                         "pull-requests: read"])


class AttributionTest(unittest.TestCase):
    def test_finds_ai_trailers_and_generated_lines(self):
        for text in ("x\n\nCo-Authored-By: Claude <noreply@anthropic.com>",
                     "co-authored-by: GitHub Copilot <x@y>", "Generated with [Claude Code](https://x)",
                     "generated by ChatGPT"):
            with self.subTest(text=text):
                self.assertTrue(pr_checks.attribution_lines(text))

    def test_human_co_authors_are_fine(self):
        self.assertEqual(pr_checks.attribution_lines("Co-Authored-By: Jane Doe <jane@example.com>"), [])


class IdentityTest(unittest.TestCase):
    """AI identities as commit author or committer fail (#99); humans and machine users pass."""

    def test_ai_identities_are_found(self):
        for identity in ("claude[bot]", "41898282+claude[bot]@users.noreply.github.com",
                         "Claude", "claude", "Claude Code", "copilot-swe-agent[bot]",
                         "GitHub Copilot", "openai-codex", "chatgpt-codex-connector[bot]",
                         "gemini-code-assist[bot]", "devin-ai-integration[bot]", "aider",
                         "gpt-5", "Cursor Agent", "noreply@anthropic.com",
                         "noreply@openai.com", "Claude Opus 4.5", "Claude Sonnet 4",
                         "Claude Haiku", "Anthropic Claude", "OpenAI Codex", "Devin AI",
                         "Gemini Code Assist", "google-labs-jules[bot]",
                         "Jane Doe (aider)"):
            with self.subTest(identity=identity):
                self.assertTrue(pr_checks.is_ai_identity(identity))

    def test_humans_and_machine_users_pass(self):
        for identity in ("Neil Rigaud", "neil@example.com", "Claudette Colvin",
                         "claudette@example.com", "Claude Dupont", "Jean Claude",
                         "precursor-ci", "deploy-bot", "release-bot[bot]",
                         "12345+deploy-bot@users.noreply.github.com", "dependabot[bot]",
                         "Geminiano Rossi", "Codexa Labs", "", "jane@anthropic.com",
                         "john@openai.com", "Claude Dupont (contractor)"):
            with self.subTest(identity=identity):
                self.assertFalse(pr_checks.is_ai_identity(identity))


class SubjectLengthTest(unittest.TestCase):
    """70 or fewer is the target; up to commit_subject_max (default 75) warns; over it fails."""

    def test_subjects_are_sorted_into_warnings_and_failures_naming_the_commit(self):
        commits = [("a" * 40, "feat(core): " + "x" * 58), ("b" * 40, "feat(core): " + "x" * 62),
                   ("c" * 40, "feat(core): " + "x" * 64)]
        warnings, failures = pr_checks.subject_problems(commits, 70, 75)
        self.assertEqual(warnings, [f"{'b' * 12}: {commits[1][1]} (74 chars)"])
        self.assertEqual(failures, [f"{'c' * 12}: {commits[2][1]} (76 chars)"])

    def test_a_missing_config_uses_the_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(pr_checks.subject_limits(Path(tmp) / "config.json"), (70, 75))

    def test_a_max_below_the_default_target_lowers_the_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"commit_subject_max": 50}))
            self.assertEqual(pr_checks.subject_limits(path), (50, 50))

    def test_invalid_values_are_rejected(self):
        for keys in ({"commit_subject_max": 0}, {"commit_subject_max": "75"},
                     {"commit_subject_max": None}, {"commit_subject_max": True},
                     {"commit_subject_target": 0}, {"commit_subject_target": "70"},
                     {"commit_subject_target": None}, {"commit_subject_target": False},
                     {"commit_subject_target": 80, "commit_subject_max": 75}):
            with self.subTest(keys=keys), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                path.write_text(json.dumps(keys))
                with self.assertRaisesRegex(ValueError, "commit_subject_"):
                    pr_checks.subject_limits(path)


class BodyWidthTest(unittest.TestCase):
    """Body lines over commit_body_max (default 72) warn, or fail with commit_body_enforce (#884)."""

    def test_a_missing_config_uses_the_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(pr_checks.body_limits(Path(tmp) / "config.json"), (72, False))

    def test_configured_values_are_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"commit_body_max": 100, "commit_body_enforce": True}))
            self.assertEqual(pr_checks.body_limits(path), (100, True))

    def test_invalid_values_are_rejected_naming_the_key(self):
        for keys, key in (({"commit_body_max": 0}, "commit_body_max"),
                          ({"commit_body_max": "72"}, "commit_body_max"),
                          ({"commit_body_max": None}, "commit_body_max"),
                          ({"commit_body_max": True}, "commit_body_max"),
                          ({"commit_body_enforce": "true"}, "commit_body_enforce"),
                          ({"commit_body_enforce": 1}, "commit_body_enforce"),
                          ({"commit_body_enforce": None}, "commit_body_enforce")):
            with self.subTest(keys=keys), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                path.write_text(json.dumps(keys))
                with self.assertRaisesRegex(ValueError, key):
                    pr_checks.body_limits(path)

    def test_long_body_lines_are_named_by_commit_and_line(self):
        message = "feat(core): add\n\n" + prose(72) + "\n" + prose(73) + "\n"
        self.assertEqual(pr_checks.body_problems([("a" * 40, message)], 72),
                         [f"{'a' * 12}: line 4: {prose(73)} (73 chars)"])

    def test_the_subject_is_not_a_body_line(self):
        self.assertEqual(pr_checks.body_problems([("a" * 40, "feat(core): " + "x" * 80)], 72), [])

    def test_bare_urls_and_code_lines_are_exempt(self):
        url = "https://example.com/" + "a" * 80
        lines = [url, f"  <{url}>", "    " + "code " * 20, "\t" + "code " * 20, "```",
                 "fenced " * 15, "```", "/a/very/long/path/" + "p" * 70]
        message = "feat(core): add\n\n" + "\n".join(lines) + "\n"
        self.assertEqual(pr_checks.body_problems([("a" * 40, message)], 72), [])

    def test_prose_that_contains_a_url_is_still_reported(self):
        line = "See https://example.com/" + "a" * 40 + " for the full reasoning here."
        message = "feat(core): add\n\n" + line + "\n"
        self.assertEqual(len(pr_checks.body_problems([("a" * 40, message)], 72)), 1)

    def test_lines_after_a_fence_that_never_closes_are_still_reported(self):
        # An unclosed fence exempts nothing, so a stray fence line cannot hide later prose (#915).
        message = "feat(core): add\n\n```\n" + prose(73) + "\n\nMore " + prose(80) + "\n"
        self.assertEqual(pr_checks.body_problems([("a" * 40, message)], 72),
                         [f"{'a' * 12}: line 4: {prose(73)} (73 chars)",
                          f"{'a' * 12}: line 6: More {prose(80)} (85 chars)"])

    def test_a_closed_fence_still_exempts_its_lines_but_not_later_ones(self):
        message = ("feat(core): add\n\n```text\n" + prose(90) + "\n```\n" + prose(73) + "\n")
        self.assertEqual(pr_checks.body_problems([("a" * 40, message)], 72),
                         [f"{'a' * 12}: line 6: {prose(73)} (73 chars)"])

    def test_wide_characters_count_two_columns(self):
        # 40 CJK characters with a space: 41 characters, 81 columns (#915).
        line = "漢" * 20 + " " + "字" * 20
        message = "feat(core): add\n\n" + line + "\n"
        self.assertEqual(pr_checks.body_problems([("a" * 40, message)], 72),
                         [f"{'a' * 12}: line 3: {line} (81 columns)"])

    def test_wide_characters_within_the_limit_pass(self):
        line = "漢" * 18 + " " + "字" * 17
        self.assertEqual(pr_checks.display_width(line), 71)
        message = "feat(core): add\n\n" + line + "\n"
        self.assertEqual(pr_checks.body_problems([("a" * 40, message)], 72), [])

    def test_display_width_counts_ambiguous_as_one_and_combining_as_zero(self):
        self.assertEqual(pr_checks.display_width("abc"), 3)
        self.assertEqual(pr_checks.display_width("Ａ"), 2)  # fullwidth A: F
        self.assertEqual(pr_checks.display_width("±"), 1)  # plus-minus: ambiguous
        self.assertEqual(pr_checks.display_width("é"), 1)  # e + combining acute


class IssueReferenceTest(unittest.TestCase):
    """Every PR names its issue, so the board tracks it under a sprint (#115)."""

    def test_accepts_closing_and_related_references(self):
        for body in ("Closes #12", "- **Issue Reference**: Fixes #3", "resolved: #40",
                     "Refs #9", "Part of #7", "references #5", "close  #5\nmore text"):
            with self.subTest(body=body):
                self.assertTrue(pr_checks.issue_references(body))

    def test_a_body_without_an_issue_fails(self):
        for body in ("", "No issue here", "See #12", "PR #104 shipped it", "Closes 12",
                     "Fixes #abc", "issue#12"):
            with self.subTest(body=body):
                self.assertEqual(pr_checks.issue_references(body), [])

    def test_the_qualified_and_url_forms_of_this_repository_name_the_issue(self):
        # #1503 AC1: the forms `scripts/lib/closing.py` reads, `<owner>/<name>#<n>` and an
        # issue URL of this repository, name the issue as `#<n>` does.
        for body in ("Closes owner/name#12", "Fixes OWNER/Name#12",
                     "Resolves https://github.com/owner/name/issues/12",
                     "- **Issue Reference**: closes: https://github.com/owner/name/issues/12"):
            with self.subTest(body=body):
                self.assertEqual(pr_checks.issue_references(body, "owner/name"), [12])

    def test_the_row_and_the_closed_ticket_reader_share_one_parser(self):
        # #1503 AC3: the row reads the reference forms through `scripts/lib/closing.py`, with
        # no pattern of its own, and its `Refs` and `Part of` keywords take every form too.
        self.assertFalse(hasattr(pr_checks, "ISSUE_REFERENCE"), "a reference pattern of its own")
        for body in ("Refs owner/name#12", "Part of https://github.com/owner/name/issues/12",
                     "references: owner/name#12", "Refs #12", "part of GH-12"):
            with self.subTest(body=body):
                self.assertEqual(pr_checks.issue_references(body, "owner/name"), [12])
        for body in ("Closes #3\nFixes owner/name#12", "```\nCloses #7\n```\nRefs #12",
                     "Closes https://github.com/owner/name/issues/3 and other/name#4"):
            with self.subTest(body=body):
                closed = pr_checks.closing.read(body, "owner/name").tickets
                named = pr_checks.issue_references(body, "owner/name")
                self.assertTrue(set(closed) <= set(named), (closed, named))
                self.assertNotIn(7, named)


class ExemptAuthorsTest(unittest.TestCase):
    """`issue_reference_exempt_authors` in .agents/config.json (#402, template ADR 0031)."""

    def test_the_list_is_read_from_the_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            self.assertEqual(pr_checks.exempt_authors(path), [])
            path.write_text(json.dumps({"git_scopes": ["core"]}))
            self.assertEqual(pr_checks.exempt_authors(path), [])
            path.write_text(json.dumps({"issue_reference_exempt_authors": ["dependabot[bot]"]}))
            self.assertEqual(pr_checks.exempt_authors(path), ["dependabot[bot]"])

    def test_a_malformed_list_is_rejected(self):
        for value in (None, "dependabot[bot]", [""], [1], [["a"]], {"a": 1}, True):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                path.write_text(json.dumps({"issue_reference_exempt_authors": value}))
                with self.assertRaisesRegex(ValueError, "issue_reference_exempt_authors"):
                    pr_checks.exempt_authors(path)

    def test_only_an_exact_login_matches_ignoring_case(self):
        listed = ["Dependabot[bot]", "renovate[bot]"]
        for author in ("dependabot[bot]", "DEPENDABOT[BOT]", "Renovate[Bot]"):
            with self.subTest(author=author):
                self.assertTrue(pr_checks.is_exempt(author, listed))
        for author in ("", None, "dependabot", "dependabot[bot] ", "alice", "dependabot[bot]x"):
            with self.subTest(author=author):
                self.assertFalse(pr_checks.is_exempt(author, listed))
        self.assertFalse(pr_checks.is_exempt("dependabot[bot]", ["dependabot*"]))
        self.assertFalse(pr_checks.is_exempt("dependabot[bot]", []))


class RepoFixture:
    """A temporary repository with one base commit, and helpers to commit and configure it.

    The repository holds HISTORY, built once per class (git_fixtures, #1615); each test, and
    each subTest that calls setUp again, gets its own copy. `self.base` is the commit BASE.
    """

    HISTORY = (Commit("base", "chore: base"),)
    BASE = "base"

    def setUp(self):
        self.repo, shas = repository_copy(self, self.HISTORY)
        self.base = shas[self.BASE]

    def git(self, *args, env=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c",
                               "commit.gpgsign=false", *args], cwd=self.repo, check=True,
                              capture_output=True, text=True,
                              env={**os.environ, **QUIET_GIT, **(env or {})}).stdout.strip()

    def commit(self, message, author=None, committer=None):
        """An empty commit; `author` and `committer` are (name, email) pairs."""
        env = {}
        for role, identity in (("AUTHOR", author), ("COMMITTER", committer)):
            if identity:
                env[f"GIT_{role}_NAME"], env[f"GIT_{role}_EMAIL"] = identity
        self.git("commit", "-q", "--allow-empty", "-m", message, env=env)
        return self.git("rev-parse", "HEAD")

    def configure(self, **keys):
        (self.repo / ".agents").mkdir(exist_ok=True)
        (self.repo / ".agents" / "config.json").write_text(json.dumps(keys))


class ScriptTest(RepoFixture, unittest.TestCase):
    """The script as CI runs it: the PR's commits come from git, the title and body from env."""

    def run_checks(self, title, body="Closes #1", head=None, base_ref="dev", author=None,
                   extra=None):
        # GITHUB_HEAD_REF names the PR's branch in CI; a test sets it only through `extra`.
        inherited = {k: v for k, v in os.environ.items() if k != "GITHUB_HEAD_REF"}
        env = {**inherited, "PR_TITLE": title, "PR_BODY": body, "BASE_SHA": self.base,
               "HEAD_SHA": head or self.git("rev-parse", "HEAD"), "GITHUB_BASE_REF": base_ref,
               **(extra or {})}
        env.pop("GITHUB_STEP_SUMMARY", None)
        env.pop("PR_AUTHOR", None)
        if author is not None:
            env["PR_AUTHOR"] = author
        return run_script(SCRIPT, cwd=self.repo, env=env)

    def test_a_clean_pull_request_passes(self):
        self.commit("feat(core): add a thing")
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_each_problem_fails(self):
        cases = [
            ("bad title", {"title": "update stuff"}, "Conventional Commits"),
            ("title scope", {"title": "docs(docs): add"}, "repeats its type"),
            ("commit scope", {"message": "ci(ci): add a job"}, "ci(ci): add a job"),
            ("commit trailer", {"message": "feat(core): x\n\nCo-Authored-By: Claude <c@anthropic.com>"},
             "AI attribution"),
            ("body line", {"body": "Closes #1\nGenerated with Claude Code"}, "AI attribution"),
            ("no issue", {"body": "A change without an issue"}, "names no issue"),
        ]
        for name, case, expected in cases:
            with self.subTest(case=name):
                self.setUp()
                self.commit(case.get("message", "feat(core): add a thing"))
                result = self.run_checks(case.get("title", "feat(core): add a thing"),
                                         case.get("body", "Closes #1"))
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(expected, result.stdout)

    def test_a_subject_of_74_characters_warns_and_76_fails(self):
        subject = "feat(core): " + "x" * 64
        self.assertEqual(len(subject), 76)
        sha = self.commit(subject)
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(f"{sha[:12]}: {subject} (76 chars)", result.stdout)
        self.assertIn("FAILED  Commit Subject Length", result.stdout)

        for length in (75, 74, 71):
            with self.subTest(length=length):
                self.setUp()
                sha = self.commit(subject[:length])
                result = self.run_checks("feat(core): add a thing")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("::warning::", result.stdout)
                self.assertIn(f"{sha[:12]}: {subject[:length]} ({length} chars)", result.stdout)
                self.assertIn("Passed (warning) Commit Subject Length", result.stdout)

        self.setUp()
        self.commit(subject[:70])
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("::warning::", result.stdout)

    def test_a_title_of_74_characters_warns_and_76_fails(self):
        self.commit("feat(core): add a thing")
        title = "feat(core): " + "x" * 64
        result = self.run_checks(title)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("(76 chars)", result.stdout)
        self.assertIn("FAILED  PR Title Format", result.stdout)

        for length in (74, 71):
            result = self.run_checks(title[:length])
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("::warning::", result.stdout)
            self.assertIn(f"({length} chars)", result.stdout)

    def test_custom_commit_subject_limits_are_honoured(self):
        cases = [({"commit_subject_max": 40}, 41, 1, False),
                 ({"commit_subject_max": 40}, 40, 0, False),
                 ({"commit_subject_max": 100}, 100, 0, True),
                 ({"commit_subject_target": 40, "commit_subject_max": 50}, 45, 0, True),
                 ({"commit_subject_target": 40, "commit_subject_max": 50}, 51, 1, False),
                 ({"commit_subject_target": 75, "commit_subject_max": 75}, 75, 0, False)]
        for keys, length, code, warns in cases:
            with self.subTest(keys=keys, length=length):
                self.setUp()
                self.configure(**keys)
                self.commit("feat(core): " + "x" * (length - 12))
                result = self.run_checks("feat(core): add a thing")
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                self.assertIn(f"({length} chars)" if code or warns else "Passed", result.stdout)
                self.assertEqual("::warning::" in result.stdout, warns, result.stdout)

    def test_invalid_commit_subject_limits_fail(self):
        for keys in ({"commit_subject_max": 0}, {"commit_subject_max": "75"},
                     {"commit_subject_max": None}, {"commit_subject_max": True},
                     {"commit_subject_target": 0}, {"commit_subject_target": "70"},
                     {"commit_subject_target": 80}):
            with self.subTest(keys=keys):
                self.setUp()
                self.configure(**keys)
                self.commit("feat(core): add a thing")
                result = self.run_checks("feat(core): add a thing")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(next(iter(keys)), result.stdout)

    def test_a_long_body_line_warns_naming_the_commit_and_line(self):
        sha = self.commit("feat(core): add a thing\n\n" + prose(73))
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("::warning::", result.stdout)
        self.assertIn("commit_body_max", result.stdout)
        self.assertIn(f"{sha[:12]}: line 3: {prose(73)} (73 chars)", result.stdout)
        self.assertIn("Passed (warning) Commit Body Width", result.stdout)

    def test_a_body_line_of_72_characters_passes_without_a_warning(self):
        self.commit("feat(core): add a thing\n\n" + prose(72))
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("::warning::", result.stdout)
        self.assertIn("Passed  Commit Body Width", result.stdout)

    def test_commit_body_enforce_turns_the_warning_into_a_failure(self):
        self.configure(commit_body_enforce=True)
        sha = self.commit("feat(core): add a thing\n\n" + prose(73))
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(f"{sha[:12]}: line 3:", result.stdout)
        self.assertIn("FAILED  Commit Body Width", result.stdout)

    def test_a_custom_commit_body_max_is_honoured(self):
        self.configure(commit_body_max=100)
        self.commit("feat(core): add a thing\n\n" + prose(100))
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("::warning::", result.stdout)

    def test_invalid_commit_body_settings_fail_naming_the_key(self):
        for keys in ({"commit_body_max": 0}, {"commit_body_max": "72"},
                     {"commit_body_enforce": "yes"}):
            with self.subTest(keys=keys):
                self.setUp()
                self.configure(**keys)
                self.commit("feat(core): add a thing")
                result = self.run_checks("feat(core): add a thing")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(next(iter(keys)), result.stdout)
                self.assertIn("FAILED  Commit Body Width", result.stdout)

    def merge_range(self, side_subject, author=None):
        """A sprint-like range: a ticket commit on a side branch merged with --no-ff."""
        self.commit("feat(core): add a thing")
        self.git("checkout", "-q", "-b", "side", self.base)
        self.commit(side_subject, author=author)
        self.git("checkout", "-q", "-")
        self.git("merge", "-q", "--no-ff", "-m", "Merge branch 'side'", "side")

    def test_a_range_with_a_merge_commit_skips_the_commit_rules_with_a_notice(self):
        self.merge_range("fix(core): " + "x" * 65)
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("::notice::", result.stdout)
        self.assertIn("Skipped Commit Subject Length", result.stdout)
        self.assertIn("Skipped Commit Identities", result.stdout)

    def test_a_merge_commit_range_into_main_skips_the_commit_rules(self):
        self.merge_range("fix(core): " + "x" * 65)
        result = self.run_checks("feat(core): add a thing", base_ref="main")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped Commit Subject Length", result.stdout)

    def test_a_merge_commit_range_into_another_base_keeps_every_rule(self):
        for base_ref in ("feat/sprint-9-upstream", "proto/demo", ""):
            with self.subTest(base_ref=base_ref):
                self.setUp()
                self.merge_range("fix(core): " + "x" * 65,
                                 author=("claude[bot]",
                                         "41898282+claude[bot]@users.noreply.github.com"))
                result = self.run_checks("feat(core): add a thing", base_ref=base_ref)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("(76 chars)", result.stdout)
                self.assertIn("claude[bot]", result.stdout)
                self.assertNotIn("Skipped", result.stdout)

    def test_a_merge_commit_range_into_dev_skips_the_body_width_rule(self):
        self.merge_range("fix(core): side fix\n\n" + prose(80))
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped Commit Body Width", result.stdout)
        self.assertNotIn("::warning::", result.stdout)

    def test_a_merge_commit_range_into_a_sprint_checks_body_width(self):
        self.merge_range("fix(core): side fix\n\n" + prose(80))
        result = self.run_checks("feat(core): add a thing", base_ref="feat/sprint-9-upstream")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed (warning) Commit Body Width", result.stdout)

    def test_long_merge_commit_bodies_are_not_checked(self):
        self.commit("feat(core): add a thing")
        self.git("checkout", "-q", "-b", "side", self.base)
        self.commit("fix(core): side fix")
        self.git("checkout", "-q", "-")
        self.git("merge", "-q", "--no-ff", "-m", "Merge branch 'side'\n\n" + prose(80), "side")
        result = self.run_checks("feat(core): add a thing", base_ref="feat/sprint-9-upstream")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  Commit Body Width", result.stdout)

    def test_a_range_with_a_merge_commit_skips_ai_identities(self):
        self.merge_range("fix(core): side fix",
                         author=("claude[bot]", "41898282+claude[bot]@users.noreply.github.com"))
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_range_with_a_merge_commit_still_checks_the_title_and_body(self):
        for title, body, expected in (("feat(core): " + "x" * 64, "Closes #1", "(76 chars)"),
                                      ("update stuff", "Closes #1", "Conventional Commits"),
                                      ("feat(core): add", "Closes #1\nGenerated with Claude Code",
                                       "AI attribution")):
            with self.subTest(title=title):
                self.setUp()
                self.merge_range("fix(core): side fix")
                result = self.run_checks(title, body)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(expected, result.stdout)

    def test_the_summary_records_warnings_and_skips(self):
        self.merge_range("fix(core): side fix")
        summary = self.repo / "summary.md"
        # GITHUB_HEAD_REF names the PR's branch in CI; it would leak into this fake PR.
        inherited = {k: v for k, v in os.environ.items() if k != "GITHUB_HEAD_REF"}
        env = {**inherited, "PR_TITLE": "feat(core): " + "x" * 62, "PR_BODY": "Closes #1",
               "BASE_SHA": self.base, "HEAD_SHA": self.git("rev-parse", "HEAD"),
               "GITHUB_BASE_REF": "dev", "GITHUB_STEP_SUMMARY": str(summary)}
        result = subprocess.run([sys.executable, str(SCRIPT)], cwd=self.repo, env=env,
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = summary.read_text()
        self.assertIn("| Commit Subject Length | Skipped |", text)
        self.assertIn("| PR Title Format | Passed (warning) |", text)

    def test_long_merge_subjects_are_not_checked(self):
        self.commit("feat(core): add a thing")
        self.git("checkout", "-q", "-b", "side", self.base)
        self.commit("fix(core): side fix")
        self.git("checkout", "-q", "-")
        self.git("merge", "-q", "--no-ff", "-m", "Merge branch 'side' " + "x" * 80, "side")
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_an_ai_author_fails_and_names_the_commit(self):
        sha = self.commit("feat(core): add a thing",
                          author=("claude[bot]", "41898282+claude[bot]@users.noreply.github.com"))
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("FAILED  Commit Identities", result.stdout)
        self.assertIn(sha[:12], result.stdout)
        self.assertIn("author claude[bot]", result.stdout)

    def test_an_ai_committer_with_a_human_author_fails(self):
        self.commit("feat(core): add a thing", author=("Jane Doe", "jane@example.com"),
                    committer=("claude[bot]", "41898282+claude[bot]@users.noreply.github.com"))
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("committer claude[bot]", result.stdout)

    def test_human_and_machine_user_commits_pass(self):
        self.commit("feat(core): add a thing", author=("Claudette Colvin", "cc@example.com"))
        self.commit("fix(core): fix a thing",
                    author=("deploy-bot", "12345+deploy-bot@users.noreply.github.com"),
                    committer=("GitHub", "noreply@github.com"))
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_vendor_identities_fail_as_author_and_committer(self):
        for name, email in (("Claude Opus 4.5", "noreply@anthropic.com"),
                            ("Jane Doe (aider)", "jane@example.com"),
                            ("Jane Doe", "noreply@openai.com")):
            for role in ("author", "committer"):
                with self.subTest(name=name, email=email, role=role):
                    human = ("Jane Doe", "jane@example.com")
                    ai = (name, email)
                    self.commit("feat(core): add a thing",
                                author=ai if role == "author" else human,
                                committer=ai if role == "committer" else human)
                    result = self.run_checks("feat(core): add a thing")
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn(f"{role} {name}", result.stdout)

    def test_a_scope_outside_git_scopes_fails_and_names_the_allowed_scopes(self):
        cases = [("title", "docs(readme): bump", "feat(core): add a thing"),
                 ("commit", "feat(core): add a thing", "docs(readme): bump")]
        for name, title, message in cases:
            with self.subTest(case=name):
                self.setUp()
                self.configure(git_scopes=["core", "api"])
                self.commit(message)
                result = self.run_checks(title)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("docs(readme): bump", result.stdout)
                self.assertIn("core, api", result.stdout)

    def test_an_unlisted_scope_message_says_reuse_a_covering_scope_first(self):
        # #458: point to the covering scope and the history first, then to a report with a
        # reason; never suggest that any listed scope will do.
        cases = [("title", "docs(readme): bump", "feat(core): add a thing"),
                 ("commit", "feat(core): add a thing", "docs(readme): bump")]
        for name, title, message in cases:
            with self.subTest(case=name):
                self.setUp()
                self.configure(git_scopes=["core", "api"])
                self.commit(message)
                result = self.run_checks(title)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("reuse the listed scope that covers the area", result.stdout)
                self.assertIn("git log --format=%s -- <file>", result.stdout)
                self.assertIn("report the missing scope with its reason", result.stdout)
                self.assertIn("with another meaning to pass the check", result.stdout)
                self.assertNotIn("use one of", result.stdout)

    def test_listed_scopes_and_subjects_without_a_scope_pass(self):
        self.configure(git_scopes=["core", "readme"])
        self.commit("docs(readme): bump")
        self.commit("chore: tidy")
        result = self.run_checks("docs: tidy the readme")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_missing_or_empty_git_scopes_skips_the_check(self):
        for keys in ({}, {"git_scopes": []}):
            with self.subTest(keys=keys):
                self.setUp()
                self.configure(**keys)
                self.commit("docs(anything): bump")
                result = self.run_checks("feat(whatever): add a thing")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_sprint_pr_title_needs_a_listed_scope_not_sprint_n(self):
        """The skills prescribe a listed scope with the sprint number in the text (#296)."""
        self.configure(git_scopes=["core", "template"])
        self.commit("feat(core): add a thing")
        for base_ref in ("dev", "main", "proto/demo"):
            with self.subTest(base_ref=base_ref):
                ok = self.run_checks("feat(template): Sprint 16 delivery friction",
                                     base_ref=base_ref)
                self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
                bad = self.run_checks("feat(sprint-16): delivery friction", base_ref=base_ref)
                self.assertEqual(bad.returncode, 1, bad.stdout)
                self.assertIn("feat(sprint-16): delivery friction", bad.stdout)

    def test_a_ticket_pr_into_a_sprint_branch_with_sprint_n_fails(self):
        self.configure(git_scopes=["core", "template"])
        self.commit("feat(core): add a thing")
        result = self.run_checks("feat(sprint-16): add a thing", base_ref="feat/sprint-16-x")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("core, template", result.stdout)

    def test_the_skills_prescribe_a_sprint_pr_title_with_a_listed_scope(self):
        for name in ("agile-workflow", "git-orchestration"):
            text = skill_text(name)
            self.assertNotIn("(sprint-<N>)", text, name)
            self.assertIn("Sprint <N> <sprint-goal-summary>", text, name)

    def test_an_invalid_git_scopes_fails(self):
        self.configure(git_scopes="core")
        self.commit("feat(core): add a thing")
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("git_scopes", result.stdout)

    def test_a_merge_commit_range_into_dev_exempts_scopes_behind_a_second_parent(self):
        self.configure(git_scopes=["core"])
        self.merge_range("fix(skills): side fix")
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.run_checks("feat(skills): add a thing")
        self.assertEqual(result.returncode, 1, result.stdout)

    def test_a_merge_commit_range_into_dev_checks_first_parent_scopes(self):
        """A commit made on the PR's own branch was checked nowhere else (#274)."""
        self.configure(git_scopes=["core"])
        self.merge_range("fix(core): side fix")
        self.commit("fix(skills): pushed to the branch")
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("fix(skills): pushed to the branch", result.stdout)
        self.assertNotIn("fix(core): side fix", result.stdout)

    def test_a_merge_commit_range_into_a_sprint_checks_every_scope(self):
        self.configure(git_scopes=["core"])
        self.merge_range("fix(skills): side fix")
        result = self.run_checks("feat(core): add a thing", base_ref="feat/sprint-9-upstream")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("fix(skills): side fix", result.stdout)

    def test_merge_commits_are_not_scope_checked(self):
        self.commit("feat(core): add a thing")
        self.git("checkout", "-q", "-b", "side", self.base)
        self.commit("fix(core): side fix")
        self.git("checkout", "-q", "-")
        self.git("merge", "-q", "--no-ff", "-m", "Merge branch 'side'", "side")
        result = self.run_checks("feat(core): add a thing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class ExemptAuthorScriptTest(RepoFixture, unittest.TestCase):
    """A listed bot author skips the Issue Reference and PR Body Sections rows (template ADR 0031)."""

    run_checks = ScriptTest.run_checks

    BOT = "dependabot[bot]"
    TITLE = "chore(core): bump a dependency"
    BODY = "Bumps a dependency from 1.0 to 1.1."

    def setUp(self):
        super().setUp()
        self.commit(self.TITLE)

    def row(self, result):
        return next(line for line in result.stdout.splitlines()
                    if line.endswith("Issue Reference"))

    def test_a_listed_author_passes_the_row_and_the_author_is_printed(self):
        self.configure(issue_reference_exempt_authors=[self.BOT])
        result = self.run_checks(self.TITLE, self.BODY, author=self.BOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped (exempt author)", self.row(result))
        self.assertIn(f"PR author: {self.BOT}", result.stdout)
        self.assertNotIn("names no issue", result.stdout)

    def test_the_login_match_ignores_case(self):
        self.configure(issue_reference_exempt_authors=["Dependabot[Bot]"])
        result = self.run_checks(self.TITLE, self.BODY, author="dependabot[BOT]")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped (exempt author)", self.row(result))

    def test_an_unlisted_author_fails(self):
        self.configure(issue_reference_exempt_authors=[self.BOT])
        for author in ("alice", "renovate[bot]", "dependabot", ""):
            with self.subTest(author=author):
                result = self.run_checks(self.TITLE, self.BODY, author=author)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("names no issue", result.stdout)
                self.assertIn("FAILED", self.row(result))

    def test_no_author_fails(self):
        self.configure(issue_reference_exempt_authors=[self.BOT])
        result = self.run_checks(self.TITLE, self.BODY)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("names no issue", result.stdout)

    def test_a_human_on_a_bot_named_branch_fails(self):
        # The author is the only input: a branch named like the bot, a bot commit author, or a
        # head ref from the event never exempts a PR.
        self.configure(issue_reference_exempt_authors=[self.BOT])
        self.git("checkout", "-q", "-b", "dependabot/pip/requests-2.32.0")
        self.commit("chore(core): bump requests",
                    author=(self.BOT, "49699333+dependabot[bot]@users.noreply.github.com"))
        result = self.run_checks(self.TITLE, self.BODY, author="alice",
                                 extra={"GITHUB_HEAD_REF": "dependabot/pip/requests-2.32.0"})
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("names no issue", result.stdout)
        self.assertIn("PR author: alice", result.stdout)

    def test_an_empty_or_missing_list_changes_nothing(self):
        for keys in ({"issue_reference_exempt_authors": []}, {}):
            with self.subTest(keys=keys):
                self.configure(**keys)
                result = self.run_checks(self.TITLE, self.BODY, author=self.BOT)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("names no issue", result.stdout)

    def test_a_pattern_is_not_a_glob(self):
        self.configure(issue_reference_exempt_authors=["dependabot*", "*"])
        result = self.run_checks(self.TITLE, self.BODY, author=self.BOT)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("names no issue", result.stdout)

    def test_every_other_row_still_runs(self):
        self.configure(issue_reference_exempt_authors=[self.BOT])
        self.commit("chore(core): x\n\nCo-Authored-By: Claude <c@anthropic.com>")
        result = self.run_checks("update stuff", self.BODY + "\nGenerated with Claude Code",
                                 author=self.BOT)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("Conventional Commits", result.stdout)
        self.assertIn("AI attribution", result.stdout)
        self.assertIn("Skipped (exempt author)", self.row(result))

    def test_a_malformed_list_fails_and_exempts_no_one(self):
        for value in ("dependabot[bot]", [""], [1], None):
            with self.subTest(value=value):
                self.configure(issue_reference_exempt_authors=value)
                result = self.run_checks(self.TITLE, self.BODY, author=self.BOT)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("issue_reference_exempt_authors", result.stdout)
                self.assertIn("names no issue", result.stdout)
                result = self.run_checks(self.TITLE, "Closes #1", author=self.BOT)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("issue_reference_exempt_authors", result.stdout)

    # #1137: a listed author's PR title skips the length only; type and scope still apply.
    SCOPES = ["core", "deps"]

    @staticmethod
    def padded(title, length):
        """`title` extended with words to exactly `length` characters."""
        while len(title) < length:
            title += " x" if length - len(title) > 1 else "x"
        return title

    def title_row(self, result):
        return next(line for line in result.stdout.splitlines()
                    if line.endswith("PR Title Format"))

    def test_a_listed_author_skips_the_title_length(self):
        self.configure(issue_reference_exempt_authors=[self.BOT], git_scopes=self.SCOPES)
        title = self.padded("chore(deps): bump the pip group across 1 directory with 3 updates",
                            96)
        self.assertEqual(len(title), 96)
        result = self.run_checks(title, self.BODY, author=self.BOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.title_row(result).startswith("Passed"), result.stdout)
        self.assertNotIn("longer than", result.stdout)

    def test_a_listed_author_still_needs_a_type_and_a_listed_scope(self):
        self.configure(issue_reference_exempt_authors=[self.BOT], git_scopes=self.SCOPES)
        for title in (self.padded("bump the pip group across 1 directory with 3 updates", 96),
                      self.padded("chore(npm): bump the npm group across 1 directory", 96)):
            with self.subTest(title=title):
                result = self.run_checks(title, self.BODY, author=self.BOT)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("FAILED", self.title_row(result))

    def test_an_unlisted_author_still_fails_a_long_title(self):
        self.configure(issue_reference_exempt_authors=[self.BOT], git_scopes=self.SCOPES)
        title = self.padded("chore(deps): bump the pip group across 1 directory", 76)
        for author in ("alice", None):
            with self.subTest(author=author):
                result = self.run_checks(title, "Closes #1", author=author)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("FAILED", self.title_row(result))
                self.assertIn("The PR title is longer than 75 characters", result.stdout)

    def test_a_listed_author_commit_subject_length_still_applies(self):
        self.configure(issue_reference_exempt_authors=[self.BOT], git_scopes=self.SCOPES)
        self.commit(self.padded("chore(deps): bump the pip group across 1 directory", 96))
        result = self.run_checks(self.TITLE, self.BODY, author=self.BOT)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("commit_subject_max", result.stdout)

    # #1278: a commit whose author email is a listed login's GitHub noreply address skips the
    # length of its subject; a human's commit with the same subject is still checked.
    BOT_EMAIL = "49699333+dependabot[bot]@users.noreply.github.com"
    LONG_SUBJECT = "chore(deps): bump the pip group across 1 directory with 3 updates"

    def length_row(self, result):
        return next(line for line in result.stdout.splitlines()
                    if line.endswith("Commit Subject Length"))

    def test_a_listed_bot_commit_skips_the_subject_length_and_says_why(self):
        self.configure(issue_reference_exempt_authors=[self.BOT], git_scopes=self.SCOPES)
        subject = self.padded(self.LONG_SUBJECT, 96)
        sha = self.commit(subject, author=(self.BOT, self.BOT_EMAIL))
        for pr_author in (self.BOT, None):
            with self.subTest(pr_author=pr_author):
                body = self.BODY if pr_author else "Closes #1"
                result = self.run_checks(self.TITLE, body, author=pr_author)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(self.length_row(result).startswith("Passed"), result.stdout)
                self.assertNotIn("commit_subject_max", result.stdout)
                self.assertIn(f"{sha[:12]}: length skipped (exempt author {self.BOT})",
                              result.stdout)

    def test_a_human_commit_with_the_same_subject_still_fails(self):
        self.configure(issue_reference_exempt_authors=[self.BOT], git_scopes=self.SCOPES)
        subject = self.padded(self.LONG_SUBJECT, 96)
        bot = self.commit(subject, author=(self.BOT, self.BOT_EMAIL))
        # The name alone is not the identity: a human who signs as the bot is still checked.
        for author in (None, ("alice", "alice@example.com"), (self.BOT, "alice@example.com")):
            with self.subTest(author=author):
                self.git("reset", "-q", "--hard", bot)
                human = self.commit(subject, author=author)
                result = self.run_checks(self.TITLE, self.BODY, author=self.BOT)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("FAILED", self.length_row(result))
                self.assertIn(f"{human[:12]}: {subject} (96 chars)", result.stdout)
                self.assertNotIn(f"{bot[:12]}: {subject}", result.stdout)

    def test_an_unlisted_bot_commit_still_fails(self):
        subject = self.padded(self.LONG_SUBJECT, 96)
        self.commit(subject, author=("renovate[bot]",
                                     "29139614+renovate[bot]@users.noreply.github.com"))
        for keys in ({"issue_reference_exempt_authors": [self.BOT]},
                     {"issue_reference_exempt_authors": []}, {}):
            with self.subTest(keys=keys):
                self.configure(git_scopes=self.SCOPES, **keys)
                result = self.run_checks(self.TITLE, "Closes #1")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("FAILED", self.length_row(result))

    def test_the_noreply_login_match(self):
        listed = ["Dependabot[Bot]"]
        for email in ("49699333+dependabot[bot]@users.noreply.github.com",
                      "dependabot[bot]@users.noreply.github.com",
                      "49699333+DEPENDABOT[BOT]@USERS.NOREPLY.GITHUB.COM"):
            with self.subTest(email=email):
                self.assertEqual(pr_checks.exempt_commit_author(email, listed), "Dependabot[Bot]")
        for email in ("dependabot[bot]@example.com", "49699333+dependabot@users.noreply.github.com",
                      "x+dependabot[bot]@users.noreply.github.com",
                      "dependabot[bot]@users.noreply.github.com.example.com", "", None):
            with self.subTest(email=email):
                self.assertIsNone(pr_checks.exempt_commit_author(email, listed))


SECTIONS = ["Context & Motivation", "Verification"]
FULL_BODY = """## Context & Motivation
- **Goal / Problem**: PR Hygiene checks the body's structure.
- **Issue Reference**: Closes #1

## Proposed Solution & Architecture
- **Check**: a new row.

## Key Changes
| Component | Type | Highlights |
|---|---|---|
| `scripts/pr_checks.py` | `Feat` | The row |

## Verification & Empirical Evidence
```bash
python3 -m unittest
# OK
```

## Changelog
### Added
- **PR Hygiene**: checks the body (#1)

## Risk Assessment & Rollback Plan
- **Risk Level**: `Low`

## Definition of Done Checklist
- [x] Tests pass.
"""
TICKET_BODY = """## Context & Motivation
- **Goal / Problem**: PR Hygiene checks the body's structure.
- **Issue Reference**: Closes #1

## Key Changes
- `scripts/pr_checks.py`: the row.

## Verification
- Fails on the base: the new test fails before the change.

## Changelog
None
"""


def pull_request_template(heading, opening, closing):
    """The PR body template under `heading` in git-orchestration Section 5: the lines after
    the `opening` line, up to the first `closing` line."""
    text = skill_text("git-orchestration").split(heading, 1)[1]
    lines = text.split(f"\n{opening}\n", 1)[1].splitlines()
    return "\n".join(lines[:lines.index(closing)]) + "\n"


class BodySectionsConfigTest(unittest.TestCase):
    """`pr_body_sections` in .agents/config.json (#701)."""

    def test_the_list_is_read_from_the_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            self.assertEqual(pr_checks.body_sections(path), [])
            path.write_text(json.dumps({"git_scopes": ["core"]}))
            self.assertEqual(pr_checks.body_sections(path), [])
            path.write_text(json.dumps({"pr_body_sections": SECTIONS}))
            self.assertEqual(pr_checks.body_sections(path), SECTIONS)
            path.write_text(json.dumps({"pr_body_sections": []}))
            self.assertEqual(pr_checks.body_sections(path), [])

    def test_a_malformed_list_is_rejected(self):
        for value in (None, "Verification", [""], [" "], [1], [["a"]], {"a": 1}, True,
                      ["## Verification"], ["Context\nVerification"]):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                path.write_text(json.dumps({"pr_body_sections": value}))
                with self.assertRaisesRegex(ValueError, "pr_body_sections"):
                    pr_checks.body_sections(path)

    def test_the_template_config_requires_the_canonical_sections(self):
        config = json.loads((REPO_ROOT / ".agents" / "config.json").read_text())
        self.assertEqual(config["pr_body_sections"], SECTIONS)


class BodyStructureTest(unittest.TestCase):
    """`body_structure_problems`: the git-orchestration Section 5 structure (#701)."""

    def test_the_full_and_the_ticket_bodies_pass(self):
        for body in (FULL_BODY, TICKET_BODY):
            with self.subTest(body=body[:40]):
                self.assertEqual(pr_checks.body_structure_problems(body, SECTIONS), [])

    def test_the_skill_templates_pass(self):
        # The full template and the ticket variant that git-orchestration Section 5 shows.
        full = pull_request_template("#### Canonical Pull Request Description Template",
                                     "```markdown", "#### Ticket Pull Request Variant")
        ticket = pull_request_template("#### Ticket Pull Request Variant", "~~~markdown", "~~~")
        for body in (full, ticket):
            with self.subTest(body=body[:60]):
                self.assertTrue(body.startswith("## Context & Motivation\n"), body)
                self.assertEqual(pr_checks.body_structure_problems(body, SECTIONS), [])

    def test_text_before_the_first_heading_passes(self):
        body = "Refs #5\n\n" + TICKET_BODY
        self.assertEqual(pr_checks.body_structure_problems(body, SECTIONS), [])

    def test_ad_hoc_headings_fail_and_name_the_missing_sections(self):
        for body in ("## What\nA check.\n\n## Why\nCloses #1\n",
                     "## Summary\nCloses #1\n", "## What and why\nCloses #1\n", "Closes #1", ""):
            with self.subTest(body=body):
                problems = "\n".join(pr_checks.body_structure_problems(body, SECTIONS))
                self.assertIn("## Context & Motivation", problems)
                self.assertIn("## Verification", problems)

    def test_context_must_be_the_first_heading(self):
        for first in ("# feat(scripts): a title\n\n", "## Summary\nA check.\n\n",
                      "### Context & Motivation\n\n"):
            with self.subTest(first=first):
                problems = pr_checks.body_structure_problems(first + TICKET_BODY, SECTIONS)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("first heading", problems[0])
                self.assertIn("## Context & Motivation", problems[0])

    def test_a_missing_verification_heading_fails(self):
        for body in (TICKET_BODY.replace("## Verification", "## Tests"),
                     TICKET_BODY.replace("## Verification", "### Verification"),
                     TICKET_BODY.replace("## Verification", "## Verifications")):
            with self.subTest(body=body):
                problems = pr_checks.body_structure_problems(body, SECTIONS)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("## Verification", problems[0])

    def test_headings_inside_code_fences_are_not_counted(self):
        fenced = "```markdown\n## Context & Motivation\n- **Goal / Problem**: x\n```\n"
        for body in (fenced + "## Verification\nok\n",
                     "~~~\n" + TICKET_BODY + "~~~\n",
                     TICKET_BODY.replace("## Verification", "```\n## Verification\n```")):
            with self.subTest(body=body):
                self.assertNotEqual(pr_checks.body_structure_problems(body, SECTIONS), [])

    def test_the_goal_bullet_is_required_under_context(self):
        for body in (TICKET_BODY.replace("- **Goal / Problem**: ", "- "),
                     TICKET_BODY.replace("- **Goal / Problem**: PR Hygiene checks the body's "
                                         "structure.\n", "") + "- **Goal / Problem**: late\n"):
            with self.subTest(body=body):
                problems = pr_checks.body_structure_problems(body, SECTIONS)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("**Goal / Problem**", problems[0])

    def test_sections_are_required_in_the_listed_order(self):
        body = "## Verification\nfirst\n\n" + TICKET_BODY.replace("## Verification", "## Tests")
        problems = pr_checks.body_structure_problems(body, SECTIONS)
        self.assertTrue(any("first heading" in p for p in problems), problems)
        self.assertTrue(any("## Verification" in p and "after" in p for p in problems), problems)

    def test_a_project_list_replaces_the_default(self):
        sections = ["Summary", "Tests"]
        body = "## Summary\nCloses #1\n\n## Tests\nok\n"
        self.assertEqual(pr_checks.body_structure_problems(body, sections), [])
        problems = pr_checks.body_structure_problems(TICKET_BODY, sections)
        self.assertTrue(any("## Summary" in p for p in problems), problems)

    def test_an_empty_list_checks_nothing(self):
        self.assertEqual(pr_checks.body_structure_problems("## What\n", []), [])


def hidden(text):
    """`text` inside an HTML comment, which GitHub does not show."""
    return f"<!--\n{text}-->\n"


class BodyFenceReaderTest(unittest.TestCase):
    """#1503 AC4: the body section reader skips code with `scripts/lib/fences.py`, not a fence
    pattern of its own. Each caller reads only lines GitHub surely shows (`strict_lines`), since
    a line it reads can satisfy its check: a heading, a row or an entry GitHub hides never does."""

    def test_the_reader_keeps_no_fence_pattern_of_its_own(self):
        self.assertFalse(hasattr(pr_checks, "FENCE"), "a fence pattern of its own")

    def test_a_fence_github_does_not_show_hides_no_heading(self):
        # GitHub ends a line only at LF, CR or CRLF: after a form feed or U+2028, three
        # backticks open no fence, so the headings below it still count.
        for mark in ("\x0c", " ", "\x1c"):
            body = TICKET_BODY.replace("the row.", f"the row.{mark}```")
            with self.subTest(mark=mark):
                self.assertEqual(pr_checks.body_structure_problems(body, SECTIONS), [])

    def test_a_hidden_heading_satisfies_no_section(self):
        verification = ("## Verification\n"
                        "- Fails on the base: the new test fails before the change.\n")
        body = TICKET_BODY.replace(verification, hidden(verification))
        problems = pr_checks.body_structure_problems(body, SECTIONS)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("## Verification", problems[0])
        goal = "- **Goal / Problem**: PR Hygiene checks the body's structure.\n"
        problems = pr_checks.body_structure_problems(
            TICKET_BODY.replace(goal, hidden(goal)), SECTIONS)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("**Goal / Problem**", problems[0])

    def test_a_hidden_evidence_block_satisfies_no_criterion(self):
        shown = evidence_body(TEST_ROW + DOC_ROW)
        self.assertEqual(len(pr_checks.evidence_rows(shown)), 2)
        section = "## Verification & Empirical Evidence\n" + EVIDENCE_HEADER + TEST_ROW + DOC_ROW
        self.assertIn(section, shown)
        self.assertIsNone(pr_checks.evidence_rows(shown.replace(section, hidden(section))))
        rows = TEST_ROW + DOC_ROW
        self.assertIsNone(pr_checks.evidence_rows(
            shown.replace(EVIDENCE_HEADER + rows, hidden(EVIDENCE_HEADER + rows))))

    def test_a_hidden_outside_owns_entry_draws_no_exemption(self):
        entry = "## Outside Owns\n- `scripts/other.py`: the parser moved there\n"
        reasoned, _ = pr_checks.outside_owns_entries("## Context & Motivation\n" + entry)
        self.assertEqual(reasoned, [{"path": "scripts/other.py"}])
        self.assertEqual(pr_checks.outside_owns_entries(
            "## Context & Motivation\n" + hidden(entry)), ([], []))

    def test_a_hidden_reproduction_section_shows_no_defect(self):
        self.assertIsNone(pr_checks.reproduction_problem(REPRODUCED, "v0.22.0"))
        section = REPRODUCED[REPRODUCED.index("## Reproduces"):REPRODUCED.index("## Changelog")]
        problem = pr_checks.reproduction_problem(
            REPRODUCED.replace(section, hidden(section)), "v0.22.0")
        self.assertIn("has no `## Reproduces on v0.22.0` section", problem)

    # A heading GitHub shows that `strict_lines` skips: the `<!--` in the middle of a paragraph
    # is literal text there, and an ATX heading interrupts a paragraph, so GitHub shows
    # `## Other`, and what follows it belongs to that section, not the one before.
    SHOWN_OTHER = "See <!--\n## Other\n-->\n"

    def test_a_shown_heading_strict_lines_skips_ends_the_goal_section(self):
        goal = "- **Goal / Problem**: PR Hygiene checks the body's structure.\n"
        body = TICKET_BODY.replace(goal, self.SHOWN_OTHER + goal)
        problems = pr_checks.body_structure_problems(body, SECTIONS)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("**Goal / Problem**", problems[0])

    def test_a_shown_heading_strict_lines_skips_ends_the_evidence_section(self):
        shown = evidence_body(TEST_ROW + DOC_ROW)
        body = shown.replace(EVIDENCE_HEADER, self.SHOWN_OTHER + EVIDENCE_HEADER)
        self.assertNotEqual(body, shown)
        self.assertIsNone(pr_checks.evidence_rows(body))

    def test_a_shown_heading_strict_lines_skips_ends_the_outside_owns_section(self):
        body = "## Outside Owns\n" + self.SHOWN_OTHER + "- `scripts/other.py` because x\n"
        self.assertEqual(pr_checks.outside_owns_entries(body), ([], []))

    def test_a_shown_heading_strict_lines_skips_ends_the_reproduction_section(self):
        body = REPRODUCED.replace("## Reproduces on v0.22.0\n",
                                  "## Reproduces on v0.22.0\n" + self.SHOWN_OTHER)
        self.assertNotEqual(body, REPRODUCED)
        problem = pr_checks.reproduction_problem(body, "v0.22.0")
        self.assertIsNotNone(problem)

    def test_a_shown_heading_strict_lines_skips_opens_no_section(self):
        body = "## Context & Motivation\nSee <!--\n## Outside Owns\n-->\n- `scripts/other.py` x\n"
        self.assertEqual(pr_checks.outside_owns_entries(body), ([], []))

    def test_each_line_keeps_its_place_and_the_readers_reading(self):
        # The text lines are those `strict_lines` reads and the code and fence lines those
        # `unfenced_lines` skips, line for line, also for repeated lines and lines that end in
        # spaces or tabs, which the line tags follow.
        fences = pr_checks.fences
        for body in (TICKET_BODY, REPRODUCED, FULL_BODY, evidence_body(TEST_ROW + DOC_ROW),
                     "x\n```\nx\n```\nx\n", "x \n```\t\n x\t\n```  \nx\n\n\n",
                     "- a\n  ```\n## H\n  ```\n## H\n", "<div>\n## H\n\n## H\n",
                     "<!-- a\n## H\n-->\n## H\n", "```\nnever closed\n## H\n",
                     "~~~\n```\n~~~\nok\r\n## H\r## H", "", "\n" * 300 + "## H\n"):
            with self.subTest(body=body[:40]):
                lines = pr_checks.fenced_lines(body)
                self.assertEqual([line for line, _ in lines], fences.LINE_END.split(body))
                self.assertEqual([line for line, kind in lines if kind == "text"],
                                 fences.strict_lines(body))
                self.assertEqual(sum(kind in ("code", "fence") for _, kind in lines),
                                 len(lines) - len(fences.unfenced_lines(body)))


class BodyStructureScriptTest(RepoFixture, unittest.TestCase):
    """The PR Body Sections row of the script (#701)."""

    run_checks = ScriptTest.run_checks
    TITLE = "feat(core): add a thing"
    AD_HOC = "## What\nA thing.\n\n## Why\nCloses #1\n"

    def setUp(self):
        super().setUp()
        self.commit(self.TITLE)
        self.configure(pr_body_sections=SECTIONS)

    def row(self, result):
        return next(line for line in result.stdout.splitlines()
                    if line.endswith("PR Body Sections"))

    def test_a_canonical_body_passes(self):
        for body in (FULL_BODY, TICKET_BODY):
            with self.subTest(body=body[:40]):
                result = self.run_checks(self.TITLE, body)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("Passed", self.row(result))

    def test_an_ad_hoc_body_fails_and_names_the_sections(self):
        result = self.run_checks(self.TITLE, self.AD_HOC)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("FAILED", self.row(result))
        self.assertIn("git-orchestration Section 5", result.stdout)
        self.assertIn("## Context & Motivation", result.stdout)
        self.assertIn("## Verification", result.stdout)

    def test_an_empty_or_missing_list_turns_the_check_off(self):
        for keys in ({"pr_body_sections": []}, {}):
            with self.subTest(keys=keys):
                self.configure(**keys)
                result = self.run_checks(self.TITLE, self.AD_HOC)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotRegex(result.stdout, r"(?m)PR Body Sections$")
                self.assertIn("pr_body_sections is empty or absent", result.stdout)

    def test_an_exempt_author_skips_the_row(self):
        self.configure(pr_body_sections=SECTIONS,
                       issue_reference_exempt_authors=["dependabot[bot]"])
        result = self.run_checks(self.TITLE, "Bumps a dependency.", author="dependabot[bot]")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped (exempt author)", self.row(result))
        result = self.run_checks(self.TITLE, self.AD_HOC, author="alice")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("FAILED", self.row(result))

    def test_a_malformed_list_fails(self):
        self.configure(pr_body_sections="Verification")
        result = self.run_checks(self.TITLE, TICKET_BODY)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("pr_body_sections", result.stdout)
        self.assertIn("FAILED", self.row(result))

    def test_a_local_run_skips_the_row(self):
        self.git("branch", "sprint", self.base)
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA", "GITHUB_BASE_REF",
                            "GITHUB_TOKEN", "PR_NUMBER", "GITHUB_STEP_SUMMARY")}
        result = run_script(SCRIPT, ["--local", "sprint"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped", self.row(result))


class LocalTest(RepoFixture, unittest.TestCase):
    """`--local <base>` checks the branch's commits before a push, with no token or PR (#302)."""

    def setUp(self):
        super().setUp()
        self.git("branch", "sprint")
        self.git("checkout", "-q", "-b", "ticket")

    def run_local(self, *args, base="sprint"):
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA", "GITHUB_BASE_REF",
                            "GITHUB_TOKEN", "PR_NUMBER", "GITHUB_STEP_SUMMARY")}
        return run_script(SCRIPT, ["--local", base, *args], cwd=self.repo, env=env)

    def test_a_long_body_line_warns_in_a_local_run(self):
        sha = self.commit("feat(core): add a thing\n\n" + prose(73))
        result = self.run_local()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"{sha[:12]}: line 3:", result.stdout)

    def test_an_unlisted_scope_fails_and_names_the_commit_and_the_allowed_scopes(self):
        self.configure(git_scopes=["core", "api"])
        self.commit("feat(core): add a thing")
        sha = self.commit("test(policy): cover a thing")
        result = self.run_local()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{sha[:12]}: test(policy): cover a thing", result.stdout)
        self.assertIn("core, api", result.stdout)
        self.assertIn("FAILED  Commit Scopes", result.stdout)

    def test_listed_scopes_pass_without_a_title_body_or_token(self):
        self.configure(git_scopes=["core", "api"])
        self.commit("feat(core): add a thing")
        self.commit("fix(api): handle a thing")
        result = self.run_local()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped PR Title Format", result.stdout)
        self.assertIn("Skipped Issue Reference", result.stdout)
        self.assertNotIn("names no issue", result.stdout)

    def test_a_planned_title_is_checked_with_title(self):
        self.configure(git_scopes=["core", "template"])
        self.commit("feat(core): add a thing")
        bad = self.run_local("--title", "feat(sprint-16): delivery friction")
        self.assertEqual(bad.returncode, 1, bad.stdout)
        self.assertIn("feat(sprint-16): delivery friction", bad.stdout)
        self.assertIn("core, template", bad.stdout)
        ok = self.run_local("--title", "feat(template): Sprint 16 delivery friction")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("Passed  PR Title Format", ok.stdout)

    def test_the_other_commit_rules_run_too(self):
        cases = [("long subject", "feat(core): " + "x" * 64, None, "(76 chars)"),
                 ("trailer", "feat(core): x\n\nCo-Authored-By: Claude <c@anthropic.com>", None,
                  "AI attribution"),
                 ("repeated type", "ci(ci): add a job", None, "repeat their type"),
                 ("identity", "feat(core): add a thing",
                  ("claude[bot]", "41898282+claude[bot]@users.noreply.github.com"),
                  "author claude[bot]")]
        for name, message, author, expected in cases:
            with self.subTest(case=name):
                self.setUp()
                self.commit(message, author=author)
                result = self.run_local()
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(expected, result.stdout)

    def test_only_the_commits_since_the_merge_base_are_checked(self):
        self.configure(git_scopes=["core"])
        self.commit("feat(core): add a thing")
        self.git("checkout", "-q", "sprint")
        self.commit("fix(elsewhere): landed on the sprint branch after the fork")
        self.git("checkout", "-q", "ticket")
        result = self.run_local()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_pr_author_is_ignored(self):
        # #402: a local run has no PR, so no author; PR_AUTHOR in the shell exempts nothing.
        self.configure(issue_reference_exempt_authors=["dependabot[bot]"])
        self.commit("feat(core): add a thing")
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA", "GITHUB_BASE_REF",
                            "GITHUB_TOKEN", "PR_NUMBER", "GITHUB_STEP_SUMMARY")}
        env["PR_AUTHOR"] = "dependabot[bot]"
        result = run_script(SCRIPT, ["--local", "sprint"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("PR author", result.stdout)
        self.assertNotIn("exempt author", result.stdout)
        self.assertRegex(result.stdout, r"(?m)^Skipped Issue Reference$")

    def test_an_unknown_base_fails_and_names_it(self):
        self.commit("feat(core): add a thing")
        result = self.run_local(base="no-such-branch")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no-such-branch", result.stdout + result.stderr)

    def test_title_needs_local(self):
        result = run_script(SCRIPT, ["--title", "feat(core): x"], cwd=self.repo,
                            env=dict(os.environ))
        self.assertEqual(result.returncode, 2)


BASE_CHANGELOG = """# Changelog

## [Unreleased]

### Added
- An earlier entry of this sprint (#1)

## [0.2.0] - 2026-01-02

### Highlights
- The second release

### Fixed
- A released fix (#2)

## [0.1.0] - 2026-01-01

### Highlights
- The first release
"""


class ChangelogSectionTest(RepoFixture, unittest.TestCase):
    """A sprint changelog PR changes no line outside `## [Unreleased]` of CHANGELOG.md (#460)."""

    CHANGELOG_BRANCH = "docs/sprint-3-changelog"
    HISTORY = RepoFixture.HISTORY + (Commit("released", "docs(changelog): release 0.2.0",
                                            files={"CHANGELOG.md": BASE_CHANGELOG}),)
    BASE = "released"

    def write_changelog(self, text, message="docs(changelog): add the sprint 3 entries"):
        (self.repo / "CHANGELOG.md").write_text(text, encoding="utf-8")
        self.git("add", "CHANGELOG.md")
        self.git("commit", "-q", "-m", message)

    def run_checks(self, head_ref=CHANGELOG_BRANCH):
        return ScriptTest.run_checks(self, "docs(changelog): Sprint 3 entries", body="Refs #3",
                                     base_ref="feat/sprint-3-release",
                                     extra={"GITHUB_HEAD_REF": head_ref})

    def test_a_changelog_pr_that_edits_a_released_section_fails(self):
        # The Neo Sprint 34 defect: a bullet written under every `### Highlights` heading.
        self.write_changelog(BASE_CHANGELOG.replace(
            "### Highlights\n", "### Highlights\n- A new feature of this sprint\n"))
        result = self.run_checks()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  Changelog Sections", result.stdout)
        self.assertIn("adds CHANGELOG.md line 11, in section '## [0.2.0] - 2026-01-02': "
                      "'- A new feature of this sprint'", result.stdout)

    def test_a_changelog_pr_that_edits_only_unreleased_passes(self):
        # The Highlights block opens the section, as release_notes.py requires (#1463).
        self.write_changelog(BASE_CHANGELOG.replace(
            "## [Unreleased]\n\n### Added\n- An earlier entry of this sprint (#1)\n",
            "## [Unreleased]\n\n### Highlights\n- The third release\n\n"
            "### Added\n- An earlier entry of this sprint (#1)\n- A new entry (#3)\n"))
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  Changelog Sections", result.stdout)

    def test_a_removed_or_reworded_released_line_fails(self):
        for name, text, expected in (
                ("removed", BASE_CHANGELOG.replace("- A released fix (#2)\n", ""),
                 "removes CHANGELOG.md line 14 of the base, in section "
                 "'## [0.2.0] - 2026-01-02': '- A released fix (#2)'"),
                ("reworded", BASE_CHANGELOG.replace("- The first release\n",
                                                    "- The first release, edited\n"),
                 "adds CHANGELOG.md line 19, in section '## [0.1.0] - 2026-01-01': "
                 "'- The first release, edited'"),
                ("renamed heading", BASE_CHANGELOG.replace("## [Unreleased]", "## [0.3.0]"),
                 "adds CHANGELOG.md line 3, in section '## [0.3.0]': '## [0.3.0]'"),
                ("preamble", "Intro\n" + BASE_CHANGELOG,
                 "adds CHANGELOG.md line 1, before the first section: 'Intro'")):
            with self.subTest(case=name):
                self.setUp()
                self.write_changelog(text)
                result = self.run_checks()
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(expected, result.stdout)

    def test_an_unreleased_heading_line_is_not_inside_unreleased(self):
        # A `## [Unreleased]` heading added, removed, or moved is a change to the headings (#460).
        moved_down = BASE_CHANGELOG.replace("## [Unreleased]\n", "", 1).replace(
            "### Highlights\n- The second release\n",
            "### Highlights\n## [Unreleased]\n- The second release\n")
        moved_up = "## [Unreleased]\n" + BASE_CHANGELOG.replace("## [Unreleased]\n", "", 1)
        for name, text, expected in (
                ("inserted under a released section",
                 BASE_CHANGELOG.replace("### Highlights\n- The second release\n",
                                        "### Highlights\n## [Unreleased]\n- stray\n"
                                        "- The second release\n"),
                 "adds CHANGELOG.md line 11, in section '## [Unreleased]': '## [Unreleased]'"),
                ("moved below a released heading", moved_down,
                 "adds CHANGELOG.md line 7, in section '## [0.2.0] - 2026-01-02': "
                 "'## [0.2.0] - 2026-01-02'"),
                ("moved above the title", moved_up,
                 "removes CHANGELOG.md line 1 of the base, before the first section: "
                 "'# Changelog'"),
                ("a second Unreleased heading",
                 BASE_CHANGELOG.replace("## [0.2.0]",
                                        "## [Unreleased]\n- Another entry (#3)\n\n## [0.2.0]"),
                 "adds CHANGELOG.md line 3, in section '## [Unreleased]': '## [Unreleased]'")):
            with self.subTest(case=name):
                self.setUp()
                self.write_changelog(text)
                result = self.run_checks()
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("FAILED  Changelog Sections", result.stdout)
                self.assertIn(expected, result.stdout)

    def test_a_head_with_two_unreleased_headings_fails_even_when_the_base_had_them(self):
        text = "# Changelog\n\n## [Unreleased]\n- a\n\n## [Unreleased]\n- b\n"
        self.assertEqual(pr_checks.changelog_section_problem(text, text.replace("- a", "- c")),
                         "keeps CHANGELOG.md line 6, a second ## [Unreleased] heading: "
                         "'## [Unreleased]'")

    def test_a_first_unreleased_section_may_be_added_above_the_releases(self):
        released = ("# Changelog\n\n## [0.1.0] - 2026-01-01\n\n"
                    "### Highlights\n- The first release\n")
        unreleased = "## [Unreleased]\n\n### Added\n- A new entry (#3)\n\n"
        for name, text, expected in (
                ("first", released.replace("## [0.1.0]", unreleased + "## [0.1.0]"), None),
                ("after a release", released + unreleased,
                 "adds CHANGELOG.md line 7, in section '## [Unreleased]': '## [Unreleased]'"),
                ("above the title", unreleased + released,
                 "removes CHANGELOG.md line 1 of the base, before the first section: "
                 "'# Changelog'")):
            with self.subTest(case=name):
                self.setUp()
                self.write_changelog(released, "docs(changelog): release 0.1.0")
                self.base = self.git("rev-parse", "HEAD")
                self.write_changelog(text)
                result = self.run_checks()
                if expected is None:
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("Passed  Changelog Sections", result.stdout)
                else:
                    self.assertEqual(result.returncode, 1, result.stdout)
                    self.assertIn(expected, result.stdout)

    def test_other_branches_are_not_checked(self):
        # template ADR 0039 lets one ticket PR backfill `### Highlights` in released sections.
        self.write_changelog(BASE_CHANGELOG.replace(
            "- The first release\n", "- The first release\n- A backfilled highlight\n"))
        for head_ref in ("docs/ticket-26.8-release-highlights-backfill", ""):
            with self.subTest(head_ref=head_ref):
                result = self.run_checks(head_ref)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("Changelog Sections", result.stdout)

    def test_a_base_without_a_changelog_passes(self):
        self.base = self.git("rev-parse", "HEAD~1")
        self.git("checkout", "-q", "-b", "fresh", self.base)
        self.write_changelog("# Changelog\n\n## [Unreleased]\n\n- A first entry (#1)\n")
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  Changelog Sections", result.stdout)

    def test_the_base_is_the_merge_base_not_the_base_tip(self):
        # A release on the sprint branch after the fork is not the PR's change.
        self.git("branch", "sprint")
        self.write_changelog(BASE_CHANGELOG.replace("- An earlier entry of this sprint (#1)\n",
                                                    "- An earlier entry of this sprint (#1)\n"
                                                    "- A new entry (#3)\n"))
        head = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "sprint")
        self.write_changelog(BASE_CHANGELOG.replace("- The first release\n",
                                                    "- The first release, amended\n"))
        self.base = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", head)
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_local_run_checks_the_current_branch(self):
        self.git("branch", "feat/sprint-3-release")
        self.git("checkout", "-q", "-b", self.CHANGELOG_BRANCH)
        self.write_changelog(BASE_CHANGELOG.replace("- The first release\n",
                                                    "- The first release, edited\n"))
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA", "GITHUB_BASE_REF",
                            "GITHUB_HEAD_REF", "GITHUB_TOKEN", "PR_NUMBER",
                            "GITHUB_STEP_SUMMARY")}
        result = run_script(SCRIPT, ["--local", "feat/sprint-3-release"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("line 19, in section '## [0.1.0] - 2026-01-01'", result.stdout)


    def test_a_local_run_on_a_detached_head_says_why_it_skips_the_row(self):
        self.git("branch", "feat/sprint-3-release")
        self.write_changelog(BASE_CHANGELOG.replace("- The first release\n",
                                                    "- The first release, edited\n"))
        self.git("checkout", "-q", "--detach")
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA", "GITHUB_BASE_REF",
                            "GITHUB_HEAD_REF", "GITHUB_TOKEN", "PR_NUMBER",
                            "GITHUB_STEP_SUMMARY")}
        result = run_script(SCRIPT, ["--local", "feat/sprint-3-release"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"(?m)^Skipped Changelog Sections$")
        self.assertIn("HEAD is detached, so no branch name is known", result.stdout)


# The release summary at the top of `## [Unreleased]` (template ADR 0039), within the limits
# of scripts/release_notes.py (#1463).
HIGHLIGHTS = "### Highlights\n\nThe third release.\n\n- A main change\n- Another change\n\n"
RELEASE_NOTES = REPO_ROOT / "scripts" / "release_notes.py"


class ReleaseHighlightsTest(RepoFixture, unittest.TestCase):
    """A PR that changes CHANGELOG.md passes the check of `release_notes.py --unreleased` on the
    `### Highlights` block of its `## [Unreleased]` section, when it has one (#1463)."""

    HISTORY = ChangelogSectionTest.HISTORY
    BASE = ChangelogSectionTest.BASE

    def write_changelog(self, text, message="docs(changelog): add the sprint 3 entries"):
        ChangelogSectionTest.write_changelog(self, text, message)

    def write_highlights(self, block):
        self.write_changelog(BASE_CHANGELOG.replace("## [Unreleased]\n\n",
                                                    "## [Unreleased]\n\n" + block, 1))

    def run_checks(self, head_ref="docs/sprint-3-changelog"):
        return ScriptTest.run_checks(self, "docs(changelog): Sprint 3 entries", body="Refs #3",
                                     base_ref="feat/sprint-3-release",
                                     extra={"GITHUB_HEAD_REF": head_ref})

    def script_reason(self):
        """The reason `release_notes.py 0.3.0 --ref HEAD --unreleased` gives on the fixture."""
        config = self.repo / ".agents" / "config.json"
        result = run_script(RELEASE_NOTES, ["0.3.0", "--ref", "HEAD", "--unreleased", "--repo",
                                            "owner/name", "--config", str(config)],
                            cwd=self.repo, env=dict(os.environ))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        match = re.fullmatch(r"release_notes: (.*) in CHANGELOG\.md at HEAD\n", result.stderr)
        self.assertIsNotNone(match, result.stderr)
        return match.group(1)

    def assert_fails_with_the_script_reason(self, expected):
        reason = self.script_reason()
        self.assertIn(expected, reason)
        result = self.run_checks()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  Release Highlights", result.stdout)
        self.assertIn(reason, result.stdout)
        self.assertIn("release_notes.py <version> --ref HEAD --unreleased", result.stdout)

    def test_a_line_over_the_length_limit_fails_with_the_script_reason(self):
        self.write_highlights(HIGHLIGHTS.replace("- Another change", "- " + "x" * 159))
        self.assert_fails_with_the_script_reason(
            "line 4 of the `### Highlights` block of the `## [Unreleased]` section is 161 "
            "characters, over release_notes_max_line_length (160)")

    def test_too_many_bullets_fail_with_the_script_reason(self):
        bullets = "".join(f"- Change {n}\n" for n in range(8))
        self.write_highlights(HIGHLIGHTS.replace("- A main change\n- Another change\n", bullets))
        self.assert_fails_with_the_script_reason(
            "has 8 bullets, over release_notes_max_bullets (7)")

    def test_too_many_lines_fail_with_the_script_reason(self):
        self.configure(release_notes_max_bullets=None)
        lines = "".join(f"- Change {n}\n" for n in range(15))
        self.write_highlights(HIGHLIGHTS.replace("- A main change\n- Another change\n", lines))
        self.assert_fails_with_the_script_reason("has 16 lines, over release_notes_max_lines (15)")

    def test_a_block_that_is_not_the_first_group_fails_with_the_script_reason(self):
        self.write_changelog(BASE_CHANGELOG.replace(
            "- An earlier entry of this sprint (#1)\n",
            "- An earlier entry of this sprint (#1)\n\n" + HIGHLIGHTS, 1))
        self.assert_fails_with_the_script_reason(
            "the `### Highlights` block is not the first `###` heading of the `## [Unreleased]` "
            "section")

    def test_an_empty_block_fails_with_the_script_reason(self):
        self.write_highlights("### Highlights\n\n")
        self.assert_fails_with_the_script_reason(
            "the `### Highlights` block of the `## [Unreleased]` section is empty")

    def test_the_limits_come_from_the_config(self):
        self.configure(release_notes_max_line_length=20)
        self.write_highlights(HIGHLIGHTS.replace("- Another change", "- Another, longer change"))
        self.assert_fails_with_the_script_reason(
            "is 24 characters, over release_notes_max_line_length (20)")

    def test_a_config_limit_that_cannot_be_used_fails(self):
        self.configure(release_notes_max_bullets=0)
        self.write_highlights(HIGHLIGHTS)
        result = self.run_checks()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  Release Highlights", result.stdout)
        self.assertIn("release_notes_max_bullets 0", result.stdout)

    def test_a_block_within_the_limits_passes(self):
        bullets = "".join(f"- Change {n}\n" for n in range(7))
        for name, block in (
                ("the fixture", HIGHLIGHTS),
                ("at each limit", HIGHLIGHTS.replace(
                    "- A main change\n- Another change\n",
                    bullets + "\n**Upgrading**: " + "x" * 145 + "\n"))):
            with self.subTest(case=name):
                self.setUp()
                self.write_highlights(block)
                result = self.run_checks()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertRegex(result.stdout, r"(?m)^Passed  Release Highlights$")

    def test_a_local_run_checks_the_block_on_any_branch(self):
        # An Integrator sees the failure before pushing, a detached checkout included.
        self.git("branch", "feat/sprint-3-release")
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA", "GITHUB_BASE_REF",
                            "GITHUB_HEAD_REF", "GITHUB_TOKEN", "PR_NUMBER",
                            "GITHUB_STEP_SUMMARY")}
        for checkout in (("-b", "docs/sprint-3-changelog"), ("--detach",)):
            with self.subTest(checkout=checkout[0]):
                self.git("checkout", "-q", *checkout, "feat/sprint-3-release")
                self.write_highlights(HIGHLIGHTS.replace("- Another change", "- " + "x" * 159))
                reason = self.script_reason()
                result = run_script(SCRIPT, ["--local", "feat/sprint-3-release"], cwd=self.repo,
                                    env=env)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("FAILED  Release Highlights", result.stdout)
                self.assertIn(reason, result.stdout)
                self.git("checkout", "-q", "HEAD~1")
                self.write_highlights(HIGHLIGHTS)
                result = run_script(SCRIPT, ["--local", "feat/sprint-3-release"], cwd=self.repo,
                                    env=env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertRegex(result.stdout, r"(?m)^Passed  Release Highlights$")

    def test_an_unreleased_section_without_a_block_passes(self):
        # The normal state between releases: the block comes in the milestone-closing sprint.
        for name, text in (
                ("entries only", BASE_CHANGELOG.replace(
                    "- An earlier entry of this sprint (#1)\n",
                    "- An earlier entry of this sprint (#1)\n- A new entry (#3)\n")),
                ("a released section's block only", BASE_CHANGELOG.replace(
                    "## [Unreleased]\n\n### Added\n- An earlier entry of this sprint (#1)\n\n",
                    ""))):
            with self.subTest(case=name):
                self.setUp()
                self.write_changelog(text)
                result = self.run_checks("docs/ticket-3.1-changelog-backfill")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertRegex(result.stdout, r"(?m)^Passed  Release Highlights$")


# A hotfix PR body that shows the defect on the release it patches, v0.22.0 (#612).
REPRODUCED = """Closes #9

## Reproduces on v0.22.0

```console
$ python3 scripts/release_notes.py 0.22.0 --ref v0.22.0
error: the notes link names no section
```

## Changelog
"""


class HotfixRouteTest(RepoFixture, unittest.TestCase):
    """A hotfix PR goes into `main` on the next patch; a back-merge into `dev` (template ADR 0043)."""

    def setUp(self):
        super().setUp()
        for tag in ("v0.21.0", "v0.22.0", "v0.22.1-rc.1"):
            self.git("tag", tag)
        self.commit("fix(core): repair the notes link")

    def run_checks(self, head_ref, base_ref, body=None):
        return ScriptTest.run_checks(self, "fix(core): repair the notes link",
                                     body=REPRODUCED if body is None else body,
                                     base_ref=base_ref, extra={"GITHUB_HEAD_REF": head_ref})

    def test_a_hotfix_into_main_on_the_next_patch_passes(self):
        result = self.run_checks("hotfix/0.22.1-notes-link", "main")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  Hotfix Route", result.stdout)

    def test_a_hotfix_into_another_base_fails(self):
        result = self.run_checks("hotfix/0.22.1-notes-link", "dev")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  Hotfix Route", result.stdout)
        self.assertIn("a hotfix PR goes into main, not dev", result.stdout)

    def test_a_hotfix_that_skips_a_patch_fails(self):
        result = self.run_checks("hotfix/0.22.2-notes-link", "main")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("not the next hotfix version of the latest release v0.22.0", result.stdout)

    def test_a_four_part_hotfix_on_the_next_micro_segment_passes(self):
        # `0.22.0.1` patches `v0.22.0`, the release REPRODUCED names (#613).
        result = self.run_checks("hotfix/0.22.0.1-notes-link", "main")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  Hotfix Route", result.stdout)
        self.assertIn("Passed  Hotfix Reproduction", result.stdout)

    def test_the_back_merge_routes_pass(self):
        for head in ("main", "chore/hotfix-0.22.1-into-dev"):
            with self.subTest(head=head):
                result = self.run_checks(head, "dev")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_back_merge_branch_into_another_base_fails(self):
        result = self.run_checks("chore/hotfix-0.22.1-into-dev", "main")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("a hotfix back-merge PR goes into dev, not main", result.stdout)

    def test_a_malformed_hotfix_branch_fails_into_any_base(self):
        for head in ("hotfix/v0.22.1-x", "hotfix/0.22.1-Fix", "hotfix/0.22.1", "hotfix/x"):
            for base in ("main", "dev"):
                with self.subTest(head=head, base=base):
                    result = self.run_checks(head, base)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("FAILED  Hotfix Route", result.stdout)
                    self.assertIn("hotfix/X.Y.Z-<slug>", result.stdout)
                    self.assertIn("template ADR 0043", result.stdout)

    def test_other_branches_have_no_hotfix_row(self):
        for head, base in (("feat/ticket-1.2-x", "feat/sprint-1-x"),
                           ("dev", "feat/sprint-1-x"), ("dev", "main"), ("main", "dev")):
            with self.subTest(head=head, base=base):
                result = self.run_checks(head, base)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("Hotfix Route", result.stdout)

    def test_a_local_run_checks_the_current_hotfix_branch(self):
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.git("checkout", "-q", "-b", "hotfix/0.23.1-notes-link")
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA", "GITHUB_BASE_REF",
                            "GITHUB_HEAD_REF", "GITHUB_TOKEN", "PR_NUMBER",
                            "GITHUB_STEP_SUMMARY")}
        result = run_script(SCRIPT, ["--local", "origin/main"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("name it hotfix/0.22.1-<slug>", result.stdout)


class ReproductionSectionTest(unittest.TestCase):
    """`reproduction_problem`: the section names the patched tag and shows a command (#612)."""

    def test_a_section_with_the_tag_and_a_fenced_command_and_output_passes(self):
        self.assertIsNone(pr_checks.reproduction_problem(REPRODUCED, "v0.22.0"))

    def test_a_tilde_fence_passes(self):
        body = "## Reproduces on v0.22.0\n\n~~~\nmake check\nFAIL: x\n~~~\n"
        self.assertIsNone(pr_checks.reproduction_problem(body, "v0.22.0"))

    def test_a_missing_section_fails_and_names_the_tag(self):
        for body in ("Closes #9", "", "### Reproduces on v0.22.0\n```\na\nb\n```",
                     "```\n## Reproduces on v0.22.0\na\nb\n```"):
            with self.subTest(body=body):
                problem = pr_checks.reproduction_problem(body, "v0.22.0")
                self.assertIn("## Reproduces on v0.22.0", problem)
                self.assertIn("template ADR 0043", problem)

    def test_a_section_that_names_another_tag_fails(self):
        body = REPRODUCED.replace("Reproduces on v0.22.0", "Reproduces on v0.21.0")
        problem = pr_checks.reproduction_problem(body, "v0.22.0")
        self.assertIn("v0.21.0", problem)
        self.assertIn("v0.22.0", problem)

    def test_a_section_without_a_command_and_its_output_fails(self):
        for section in ("It fails on the tag.", "```\n```", "```\nmake check\n```",
                        "`make check` prints FAIL", "```\nmake check\nFAIL"):
            with self.subTest(section=section):
                body = f"## Reproduces on v0.22.0\n\n{section}\n"
                if not section.endswith("FAIL"):
                    body += "\n## Changelog\n```\na\nb\n```\n"
                problem = pr_checks.reproduction_problem(body, "v0.22.0")
                self.assertIn("fenced block", problem)

    def test_the_patched_release_is_the_patch_before_the_hotfix(self):
        self.assertEqual(pr_checks.patched_release("hotfix/0.22.1-notes-link"), "v0.22.0")
        self.assertEqual(pr_checks.patched_release("hotfix/1.0.10-x"), "v1.0.9")
        self.assertIsNone(pr_checks.patched_release("hotfix/1.0.0-x"))
        self.assertIsNone(pr_checks.patched_release("fix/ticket-1.2-x"))

    def test_the_patched_release_of_a_four_part_hotfix(self):
        # `X.Y.Z.1` patches `X.Y.Z`; `X.Y.Z.N` patches `X.Y.Z.(N-1)` (#613).
        self.assertEqual(pr_checks.patched_release("hotfix/0.26.45.1-x"), "v0.26.45")
        self.assertEqual(pr_checks.patched_release("hotfix/0.26.45.2-x"), "v0.26.45.1")
        self.assertEqual(pr_checks.patched_release("hotfix/0.26.45.10-x"), "v0.26.45.9")
        self.assertIsNone(pr_checks.patched_release("hotfix/0.26.45.0-x"))

    def test_the_patched_release_is_the_latest_tag_the_hotfix_follows(self):
        # #629: after a four-part release, a three-part hotfix patches that release, the
        # latest tag (template ADR 0043), not the three-part version before its own.
        tags = ["v0.26.44", "v0.26.45", "v0.26.45.1", "not-a-release"]
        self.assertEqual(pr_checks.patched_release("hotfix/0.26.46-x", tags), "v0.26.45.1")
        self.assertEqual(pr_checks.patched_release("hotfix/0.26.45.2-x", tags), "v0.26.45.1")
        self.assertEqual(pr_checks.patched_release("hotfix/0.26.45.1-x", ["v0.26.45"]),
                         "v0.26.45")
        self.assertEqual(pr_checks.patched_release("hotfix/0.22.1-x", ["v0.22.0", "v0.23.0"]),
                         "v0.22.0")
        # No tag the hotfix follows: the version before its own, as without tags.
        self.assertEqual(pr_checks.patched_release("hotfix/0.26.46-x", ["v0.20.0"]),
                         "v0.26.45")
        self.assertIsNone(pr_checks.patched_release("hotfix/0.26.46.0-x", tags))


class HotfixReproductionTest(RepoFixture, unittest.TestCase):
    """A hotfix PR shows the defect on the tag it patches; PR Hygiene checks the section (#612)."""

    def setUp(self):
        super().setUp()
        self.git("tag", "v0.22.0")
        self.commit("fix(core): repair the notes link")

    def run_checks(self, body, head_ref="hotfix/0.22.1-notes-link"):
        return ScriptTest.run_checks(self, "fix(core): repair the notes link", body=body,
                                     base_ref="main", extra={"GITHUB_HEAD_REF": head_ref})

    def test_a_hotfix_with_the_section_passes(self):
        result = self.run_checks(REPRODUCED)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  Hotfix Reproduction", result.stdout)

    def test_a_hotfix_without_the_section_fails(self):
        result = self.run_checks("Closes #9")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  Hotfix Reproduction", result.stdout)
        self.assertIn("## Reproduces on v0.22.0", result.stdout)
        self.assertIn("pressing-issue protocol", result.stdout)

    def test_other_branches_have_no_reproduction_row(self):
        for head in ("fix/ticket-1.2-x", "dev", "chore/hotfix-0.22.1-into-dev"):
            with self.subTest(head=head):
                result = self.run_checks("Closes #9", head_ref=head)
                self.assertNotIn("Hotfix Reproduction", result.stdout)

    def test_a_local_run_skips_the_row(self):
        self.git("update-ref", "refs/remotes/origin/main", self.base)
        self.git("checkout", "-q", "-b", "hotfix/0.22.1-notes-link")
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA", "GITHUB_BASE_REF",
                            "GITHUB_HEAD_REF", "GITHUB_TOKEN", "PR_NUMBER",
                            "GITHUB_STEP_SUMMARY")}
        result = run_script(SCRIPT, ["--local", "origin/main"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped Hotfix Reproduction", result.stdout)

    def test_a_three_part_hotfix_after_a_four_part_release_names_that_tag(self):
        # #629: the route accepts hotfix/0.22.1 after v0.22.0.1; the row asks for that tag.
        self.git("tag", "v0.22.0.1")
        result = self.run_checks(REPRODUCED)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Passed  Hotfix Route", result.stdout)
        self.assertIn("## Reproduces on v0.22.0.1", result.stdout)
        body = REPRODUCED.replace("## Reproduces on v0.22.0", "## Reproduces on v0.22.0.1")
        result = self.run_checks(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class ReleaseBaseTest(RepoFixture, unittest.TestCase):
    """A release PR into `main` fails while `main` holds commits `dev` lacks (template ADR 0043, #612)."""

    def setUp(self):
        super().setUp()
        self.git("branch", "-M", "main")
        self.git("checkout", "-q", "-b", "dev")
        self.commit("feat(core): add a thing")
        self.git("checkout", "-q", "main")

    def run_checks(self, head_ref="dev", base_ref="main", body="Refs #9"):
        main, dev = self.git("rev-parse", "main"), self.git("rev-parse", "dev")
        return ScriptTest.run_checks(self, "chore(core): release 0.23.0", body=body, head=dev,
                                     base_ref=base_ref,
                                     extra={"GITHUB_HEAD_REF": head_ref, "BASE_SHA": main})

    def test_a_main_that_dev_contains_passes(self):
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  Release Base", result.stdout)

    def test_a_main_with_only_release_merges_passes(self):
        # The previous release PR's merge commit is on main only; its parents are in dev.
        self.git("merge", "-q", "--no-ff", "-m", "Merge pull request #1 from o/dev", "dev")
        self.git("checkout", "-q", "dev")
        self.commit("fix(core): repair a thing")
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  Release Base", result.stdout)

    def test_a_hotfix_not_brought_back_fails_and_names_the_back_merge(self):
        sha = self.commit("fix(core): hotfix the notes link")
        result = self.run_checks()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  Release Base", result.stdout)
        self.assertIn(f"{sha[:12]} fix(core): hotfix the notes link", result.stdout)
        self.assertIn("back-merge", result.stdout)
        self.assertIn("template ADR 0043 decision 5", result.stdout)

    def test_a_back_merged_hotfix_passes(self):
        self.commit("fix(core): hotfix the notes link")
        self.git("checkout", "-q", "dev")
        self.git("merge", "-q", "--no-ff", "-m", "Merge branch main into dev", "main")
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_only_a_pr_into_main_from_a_non_hotfix_head_has_the_row(self):
        self.commit("fix(core): hotfix the notes link")
        for head, base in (("dev", "dev"), ("feat/ticket-1.2-x", "feat/sprint-1-x"),
                           ("hotfix/0.22.1-notes-link", "main")):
            with self.subTest(head=head, base=base):
                result = self.run_checks(head_ref=head, base_ref=base, body=REPRODUCED)
                self.assertNotIn("Release Base", result.stdout)

    def test_a_malformed_hotfix_head_keeps_the_row(self):
        # Only a full hotfix branch name skips the row: `hotfix/release` is no hotfix branch.
        sha = self.commit("fix(core): hotfix the notes link")
        result = self.run_checks(head_ref="hotfix/release")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  Release Base", result.stdout)
        self.assertIn(sha[:12], result.stdout)
        self.assertIn("FAILED  Hotfix Route", result.stdout)

    def test_a_local_run_checks_the_named_base(self):
        self.commit("fix(core): hotfix the notes link")
        self.git("checkout", "-q", "dev")
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA", "GITHUB_BASE_REF",
                            "GITHUB_HEAD_REF", "GITHUB_TOKEN", "PR_NUMBER",
                            "GITHUB_STEP_SUMMARY")}
        result = run_script(SCRIPT, ["--local", "main"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  Release Base", result.stdout)
        self.assertIn("back-merge", result.stdout)


class PipelineParityTest(RepoFixture, unittest.TestCase):
    """A hotfix PR into `main` is published by the pipeline of its tag: PR Hygiene warns when
    `dev` changed a release pipeline file since the base (template ADR 0043, #620)."""

    HOTFIX = "hotfix/0.22.1-notes-link"

    def setUp(self):
        super().setUp()
        self.git("branch", "-M", "main")
        self.git("tag", "v0.22.0")
        self.git("checkout", "-q", "-b", "dev")

    def change(self, path, message):
        """A commit that writes `path`; its sha."""
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{message}\n")
        self.git("add", path)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def hotfix(self):
        self.git("checkout", "-q", "-b", self.HOTFIX, "v0.22.0")
        self.change("src/notes.py", "fix(core): repair the notes link")

    def run_checks(self, head_ref=None, base_ref="main"):
        return ScriptTest.run_checks(self, "fix(core): repair the notes link", body=REPRODUCED,
                                     base_ref=base_ref,
                                     extra={"GITHUB_HEAD_REF": head_ref or self.HOTFIX,
                                            "BASE_SHA": self.git("rev-parse", "main")})

    def test_a_pipeline_file_dev_changed_is_a_warning_naming_it_and_its_commits(self):
        sha = self.change("scripts/release_publish.py", "fix(scripts): derive the title")
        self.hotfix()
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed (warning) Pipeline Parity", result.stdout)
        warning = next(line for line in result.stdout.split("::warning::")[1:]
                       if "Pipeline Parity" in line or "pipeline" in line)
        self.assertIn("scripts/release_publish.py", warning)
        self.assertIn(f"{sha[:12]} fix(scripts): derive the title", warning)
        self.assertIn("template ADR 0043", warning)

    def test_no_pipeline_difference_passes(self):
        self.change("README.md", "docs(readme): describe a thing")
        self.hotfix()
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  Pipeline Parity", result.stdout)
        self.assertNotIn("::warning::", result.stdout)

    def test_the_default_paths_cover_the_release_workflow_and_scripts(self):
        for path in (".github/workflows/release.yml", ".github/actions/project-release/",
                     "scripts/release_publish.py", "scripts/release_notes.py",
                     "scripts/release_tag.py"):
            with self.subTest(path=path):
                self.assertIn(path, pr_checks.DEFAULT_PIPELINE_PATHS)
        self.change(".github/actions/project-release/action.yml", "ci(infra): build an image")
        self.hotfix()
        result = self.run_checks()
        self.assertIn("Passed (warning) Pipeline Parity", result.stdout)
        self.assertIn(".github/actions/project-release/action.yml", result.stdout)

    def test_configured_pipeline_paths_are_compared_too(self):
        self.change("scripts/release.py", "fix(scripts): build the engine image")
        self.hotfix()
        self.configure(release_pipeline_paths=[*pr_checks.DEFAULT_PIPELINE_PATHS,
                                               "scripts/release.py"])
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed (warning) Pipeline Parity", result.stdout)
        self.assertIn("scripts/release.py", result.stdout)

    def test_an_invalid_configured_list_fails(self):
        self.hotfix()
        for value in ("scripts/release.py", [""], [1], {}):
            with self.subTest(value=value):
                self.configure(release_pipeline_paths=value)
                result = self.run_checks()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("release_pipeline_paths", result.stdout)

    def test_a_path_outside_the_repository_fails_as_invalid_config(self):
        self.hotfix()
        for path in ("/etc/release.yml", "../release.yml", "scripts/../../release.yml", ".."):
            with self.subTest(path=path):
                self.configure(release_pipeline_paths=[*pr_checks.DEFAULT_PIPELINE_PATHS, path])
                result = self.run_checks()
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("FAILED  Pipeline Parity", result.stdout)
                self.assertIn("release_pipeline_paths", result.stdout)
                self.assertNotIn("Traceback", result.stderr)

    def test_a_git_error_is_a_failed_row_not_a_traceback(self):
        self.change("scripts/release_publish.py", "fix(scripts): derive the title")
        self.hotfix()
        self.configure(release_pipeline_paths=[":(bogus)scripts"])
        result = self.run_checks()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  Pipeline Parity", result.stdout)
        self.assertIn("git diff", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_only_a_hotfix_pr_into_main_has_the_row(self):
        self.change("scripts/release_publish.py", "fix(scripts): derive the title")
        self.hotfix()
        for head, base in (("fix/ticket-1.2-x", "feat/sprint-1-x"), ("dev", "main"),
                           ("chore/hotfix-0.22.1-into-dev", "dev")):
            with self.subTest(head=head, base=base):
                self.assertNotIn("Pipeline Parity", self.run_checks(head, base).stdout)

    def test_without_a_dev_ref_the_row_is_skipped(self):
        self.hotfix()
        self.git("branch", "-D", "dev")
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped Pipeline Parity", result.stdout)

    def test_a_local_run_compares_the_named_base_with_dev(self):
        self.change("scripts/release_notes.py", "fix(scripts): read the milestone")
        self.hotfix()
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA", "GITHUB_BASE_REF",
                            "GITHUB_HEAD_REF", "GITHUB_TOKEN", "PR_NUMBER",
                            "GITHUB_STEP_SUMMARY")}
        result = run_script(SCRIPT, ["--local", "main"], cwd=self.repo, env=env)
        self.assertIn("Passed (warning) Pipeline Parity", result.stdout)
        self.assertIn("scripts/release_notes.py", result.stdout)


class HotfixPipelineRuleTest(unittest.TestCase):
    """The Hotfix Lane asks for the dry run's output in the PR body, and both template ADRs say
    a hotfix is published by the pipeline of its tag (#620)."""

    def test_the_hotfix_lane_requires_the_dry_run_output_in_the_body(self):
        lane = (REPO_ROOT / ".agents" / "skills" / "git-orchestration" / "references"
                / "9-hotfix-lane.md").read_text(encoding="utf-8")
        self.assertIn("python3 scripts/release_publish.py --dry-run", lane)
        self.assertIn("`## Release Dry Run`", lane)
        self.assertIn("Pipeline Parity", lane)
        self.assertIn("published by the pipeline of its tag", lane)

    def test_both_adrs_say_a_hotfix_is_published_by_the_pipeline_of_its_tag(self):
        for name in ("0043-hotfix-lane-into-main.md", "0052-ci-publishes-the-release-on-the-merge.md"):
            with self.subTest(adr=name):
                text = (REPO_ROOT / ".agents" / "decisions" / name).read_text(encoding="utf-8")
                self.assertIn("published by the pipeline of its tag", text)
                self.assertIn("#620", text)


def adr(number, status, *extra):
    """The text of ADR `number` with `status`, and any `extra` header lines under it."""
    return "\n".join([f"# {number}: A decision", "", "**Date**: 2026-11-02",
                      f"**Status**: {status}", *extra, "", "## Context", "", "Why.", ""])


class HeadCaseTest(RepoFixture, unittest.TestCase):
    """A head differing only in case from a push-covered name has its gate skipped with no push
    run known to cover it (decision 22 on #542, template ADR 0055)."""

    REFUSED = ("Dev", "DEV", "dEv", "Main", "MAIN", "Feat/Sprint-1-x", "FEAT/SPRINT-1-X",
               "feat/Sprint-1-x", "Feat/sprint-1-x", "Feat/sprint-1-a/b")
    ALLOWED = ("main", "dev", "feat/sprint-1-x", "feat/sprint-32-m17-close", "feat/sprint-1-a/b",
               "feat/sprint-1-X", "fix/ticket-32.2-one-gate-per-commit", "feat/ticket-1.2-add",
               "Fix/ticket-32.2-one-gate", "docs/sprint-32-changelog", "proto/demo",
               "hotfix/0.23.1-fix", "chore/hotfix-0.23.1-into-dev", "Develop", "develop",
               "Mainline", "maintenance", "Feat/Sprint", "feat/sprint", "My/Dev", "dev/Main")

    def run_checks(self, head_ref):
        self.commit("fix(core): repair a thing")
        return ScriptTest.run_checks(self, "fix(core): repair a thing", base_ref="dev",
                                     extra={"GITHUB_HEAD_REF": head_ref})

    def run_local(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("GITHUB_HEAD_REF", "GITHUB_BASE_REF", "GITHUB_STEP_SUMMARY")}
        return run_script(SCRIPT, ["--local", "base"], cwd=self.repo, env=env)

    def test_only_a_case_variant_of_a_push_covered_name_is_a_problem(self):
        for head in self.REFUSED:
            with self.subTest(head=head):
                self.assertIn(head, pr_checks.head_case_problem(head))
        for head in self.ALLOWED:
            with self.subTest(head=head):
                self.assertIsNone(pr_checks.head_case_problem(head))

    def test_the_names_are_those_of_the_push_filter(self):
        text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()
        names = re.search(r"^  push:\n    branches: \[(.*)\]$", text, re.MULTILINE).group(1)
        self.assertEqual(names, ", ".join([*pr_checks.LONG_LIVED,
                                           f"'{pr_checks.PUSH_COVERED_PREFIX}**'"]))

    def test_a_case_variant_head_fails_the_row_and_names_the_branch(self):
        result = self.run_checks("Feat/Sprint-1-x")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  Head Branch Case", result.stdout)
        self.assertIn("Feat/Sprint-1-x", result.stdout)

    def test_a_ticket_head_passes_the_row(self):
        result = self.run_checks("fix/ticket-32.2-one-gate-per-commit")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  Head Branch Case", result.stdout)

    def test_a_local_run_on_a_case_variant_branch_fails_before_the_push(self):
        self.git("branch", "base")
        self.git("checkout", "-q", "-b", "Dev")
        self.commit("fix(core): repair a thing")
        result = self.run_local()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  Head Branch Case", result.stdout)

    def test_a_local_run_on_a_ticket_branch_passes(self):
        self.git("branch", "base")
        self.git("checkout", "-q", "-b", "fix/ticket-1.1-add")
        self.commit("fix(core): repair a thing")
        result = self.run_local()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  Head Branch Case", result.stdout)

    def test_a_local_run_on_a_detached_head_skips_the_row(self):
        self.git("branch", "base")
        self.commit("fix(core): repair a thing")
        self.git("checkout", "-q", "--detach")
        result = self.run_local()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped Head Branch Case", result.stdout)


class AdrLinkTest(RepoFixture, unittest.TestCase):
    """An added `**Amended by**` or `Superseded by` link names an Accepted ADR (adr-management)."""

    def setUp(self):
        super().setUp()
        self.write_adr("docs/adr/1001-first.md", adr("1001", "Accepted"))
        self.write_adr(".agents/decisions/0007-seventh.md", adr("0007", "Accepted"))
        self.base = self.git("rev-parse", "HEAD")

    def write_adr(self, path, text, message="docs(governance): record a decision"):
        (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / path).write_text(text, encoding="utf-8")
        self.git("add", path)
        self.git("commit", "-q", "-m", message)

    def run_checks(self):
        return ScriptTest.run_checks(self, "docs(governance): amend a decision", body="Refs #3",
                                     base_ref="feat/sprint-3-x")

    def test_an_amended_by_line_to_a_proposed_adr_fails_and_names_the_file_and_line(self):
        self.write_adr("docs/adr/1002-second.md",
                       adr("1002", "Proposed — Amends [1001](./1001-first.md)"))
        self.write_adr("docs/adr/1001-first.md", adr(
            "1001", "Accepted", "**Amended by**: [1002](./1002-second.md)"))
        result = self.run_checks()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  ADR Links", result.stdout)
        self.assertIn("docs/adr/1001-first.md:5", result.stdout)
        self.assertIn("docs/adr/1002-second.md", result.stdout)
        self.assertIn("'Proposed — Amends [1001](./1001-first.md)'", result.stdout)
        self.assertIn("adr-management", result.stdout)

    def test_an_amended_by_line_to_an_accepted_adr_passes(self):
        self.write_adr("docs/adr/1002-second.md", adr("1002", "Proposed"),
                       "docs(governance): propose a decision")
        self.base = self.git("rev-parse", "HEAD")
        # Accepted in this same PR: the status at the head counts, not the one at the base.
        self.write_adr("docs/adr/1002-second.md",
                       adr("1002", "Accepted — Amends [1001](./1001-first.md)"))
        self.write_adr("docs/adr/1001-first.md", adr(
            "1001", "Accepted", "**Amended by**: [1002](./1002-second.md)"))
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  ADR Links", result.stdout)

    def test_an_adr_added_and_accepted_in_the_same_pr_passes(self):
        self.write_adr(".agents/decisions/0008-eighth.md",
                       adr("0008", "Accepted — Amends [0007](./0007-seventh.md)"))
        self.write_adr(".agents/decisions/0007-seventh.md", adr(
            "0007", "Accepted", "**Amended by**: [0008](./0008-eighth.md)"))
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  ADR Links", result.stdout)

    def test_a_superseded_by_status_to_a_proposed_adr_fails(self):
        self.write_adr(".agents/decisions/0008-eighth.md",
                       adr("0008", "Proposed — Supersedes [0007](./0007-seventh.md)"))
        self.write_adr(".agents/decisions/0007-seventh.md",
                       adr("0007", "Superseded by [0008](./0008-eighth.md)"))
        result = self.run_checks()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  ADR Links", result.stdout)
        self.assertIn(".agents/decisions/0007-seventh.md:4", result.stdout)
        self.assertIn("Superseded by", result.stdout)

    def test_a_link_to_a_missing_adr_fails(self):
        self.write_adr("docs/adr/1001-first.md", adr(
            "1001", "Accepted", "**Amended by**: [1009](./1009-missing.md)"))
        result = self.run_checks()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("docs/adr/1009-missing.md", result.stdout)
        self.assertIn("does not exist", result.stdout)

    def test_existing_links_the_pr_does_not_add_are_not_checked(self):
        # A link already at the base stays, even to an ADR that is not Accepted, and a new
        # link appended to the same line is checked on its own.
        self.write_adr("docs/adr/1002-second.md", adr("1002", "Proposed"))
        self.write_adr("docs/adr/1003-third.md", adr("1003", "Accepted"))
        self.write_adr("docs/adr/1001-first.md", adr(
            "1001", "Accepted", "**Amended by**: [1002](./1002-second.md)"))
        self.base = self.git("rev-parse", "HEAD")
        self.write_adr("docs/adr/1001-first.md", adr(
            "1001", "Accepted",
            "**Amended by**: [1002](./1002-second.md), [1003](./1003-third.md)") + "More.\n")
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  ADR Links", result.stdout)

    def test_renaming_an_adr_does_not_recheck_its_existing_links(self):
        # 1002 was Accepted when 1001 linked it, and a later ADR superseded it since.
        self.write_adr("docs/adr/1002-second.md", adr("1002", "Accepted"))
        self.write_adr("docs/adr/1001-first.md", adr(
            "1001", "Accepted", "**Amended by**: [1002](./1002-second.md)"))
        self.write_adr("docs/adr/1002-second.md", adr("1002", "Superseded by [1003](./x.md)"))
        self.base = self.git("rev-parse", "HEAD")
        self.git("mv", "docs/adr/1001-first.md", "docs/adr/1001-renamed.md")
        self.git("commit", "-q", "-m", "docs(governance): rename a decision")
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  ADR Links", result.stdout)

    def test_a_link_added_while_renaming_an_adr_is_still_checked(self):
        self.write_adr("docs/adr/1002-second.md", adr("1002", "Proposed"))
        self.base = self.git("rev-parse", "HEAD")
        self.git("mv", "docs/adr/1001-first.md", "docs/adr/1001-renamed.md")
        self.write_adr("docs/adr/1001-renamed.md", adr(
            "1001", "Accepted", "**Amended by**: [1002](./1002-second.md)"))
        result = self.run_checks()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("docs/adr/1001-renamed.md:5", result.stdout)

    def test_an_absolute_url_link_is_reported_as_an_unsupported_form(self):
        url = "https://github.com/o/r/blob/dev/docs/adr/1002-second.md"
        self.write_adr("docs/adr/1001-first.md", adr(
            "1001", "Accepted", f"**Amended by**: [1002]({url})"))
        result = self.run_checks()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  ADR Links", result.stdout)
        self.assertIn("unsupported link form", result.stdout)
        self.assertIn(url, result.stdout)
        self.assertNotIn("does not exist", result.stdout)

    def test_a_local_run_checks_the_branch(self):
        self.git("branch", "sprint")
        self.git("checkout", "-q", "-b", "ticket")
        self.write_adr("docs/adr/1002-second.md", adr("1002", "Proposed"))
        self.write_adr("docs/adr/1001-first.md", adr(
            "1001", "Accepted", "**Amended by**: [1002](./1002-second.md)"))
        env = {k: v for k, v in os.environ.items()
               if k not in ("PR_TITLE", "PR_BODY", "BASE_SHA", "HEAD_SHA", "GITHUB_BASE_REF",
                            "GITHUB_HEAD_REF", "GITHUB_TOKEN", "PR_NUMBER",
                            "GITHUB_STEP_SUMMARY")}
        result = run_script(SCRIPT, ["--local", "sprint"], cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("FAILED  ADR Links", result.stdout)
        self.assertIn("docs/adr/1001-first.md:5", result.stdout)

    def test_other_files_and_the_index_are_not_checked(self):
        self.write_adr("docs/adr/README.md", "**Amended by**: [1009](./1009-missing.md)\n")
        self.write_adr("docs/notes.md", "**Amended by**: [1009](./adr/1009-missing.md)\n")
        result = self.run_checks()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Passed  ADR Links", result.stdout)


@contextlib.contextmanager
def api(**kwargs):
    """Serve the script's API request with a mock; yields the opener's `open` mock."""
    with mock.patch("urllib.request.build_opener") as build_opener:
        build_opener.return_value.open.configure_mock(**kwargs)
        yield build_opener.return_value.open


class FakeHTTPSConnection:
    """Stands in for http.client.HTTPSConnection: records each request, answers from REPLIES."""

    REPLIES = {}
    sent = []
    debuglevel, _http_vsn = 0, 11  # read by urllib's handlers when built

    def __init__(self, host, timeout=None, **kwargs):
        self.host, self.sock = host, None

    def set_debuglevel(self, level):
        pass

    def request(self, method, selector, data, headers, **kwargs):
        self.sent.append((self.host, selector, dict(headers)))
        self.selector = selector

    def getresponse(self):
        raw = self.REPLIES[(self.host, self.selector)]

        class Sock:
            def makefile(self, mode):
                return io.BytesIO(raw)

        response = http.client.HTTPResponse(Sock())
        response.begin()
        return response

    def close(self):
        pass


class FakeResponse:
    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class CurrentPullRequestTest(unittest.TestCase):
    """With PR_NUMBER and a token, the title and body come from the API, not the event (#301)."""

    ENV = {"PR_TITLE": "event title", "PR_BODY": "event body", "PR_NUMBER": "42",
           "GITHUB_TOKEN": "t0ken", "GITHUB_REPOSITORY": "owner/repo"}

    def test_without_the_variables_the_environment_is_used(self):
        for missing in ("PR_NUMBER", "GITHUB_TOKEN", "GITHUB_REPOSITORY"):
            with self.subTest(missing=missing), api() as urlopen:
                env = {k: v for k, v in self.ENV.items() if k != missing}
                self.assertEqual(pr_checks.pull_request_text(env), ("event title", "event body"))
                urlopen.assert_not_called()

    def test_the_api_title_and_body_are_used(self):
        response = FakeResponse({"title": "api title", "body": "Closes #9"})
        with api(return_value=response) as urlopen:
            self.assertEqual(pr_checks.pull_request_text(self.ENV), ("api title", "Closes #9"))
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/owner/repo/pulls/42")
        self.assertEqual(request.get_header("Authorization"), "Bearer t0ken")
        self.assertIn("timeout", urlopen.call_args.kwargs)

    def test_an_empty_api_body_is_empty_text(self):
        response = FakeResponse({"title": "api title", "body": None})
        with api(return_value=response):
            self.assertEqual(pr_checks.pull_request_text(self.ENV), ("api title", ""))

    def test_github_api_url_is_honoured(self):
        env = {**self.ENV, "GITHUB_API_URL": "https://ghe.example.com/api/v3/"}
        response = FakeResponse({"title": "t", "body": "b"})
        with api(return_value=response) as urlopen:
            pr_checks.pull_request_text(env)
        self.assertEqual(urlopen.call_args.args[0].full_url,
                         "https://ghe.example.com/api/v3/repos/owner/repo/pulls/42")

    def test_an_api_error_falls_back_to_the_environment_with_a_warning(self):
        errors = [urllib.error.HTTPError("u", 403, "Forbidden", {}, None),
                  urllib.error.URLError("unreachable"), TimeoutError("timed out")]
        for error in errors:
            with self.subTest(error=error), \
                    api(side_effect=error), \
                    mock.patch("sys.stdout") as stdout:
                self.assertEqual(pr_checks.pull_request_text(self.ENV),
                                 ("event title", "event body"))
                printed = "".join(c.args[0] for c in stdout.write.call_args_list)
                self.assertIn("::warning::", printed)
                self.assertNotIn("t0ken", printed)

    def test_an_unexpected_response_falls_back(self):
        for data in ([], {"body": "b"}, {"title": 3, "body": "b"}, {"title": "t", "body": 3}):
            with self.subTest(data=data), \
                    api(return_value=FakeResponse(data)), \
                    mock.patch("sys.stdout"):
                self.assertEqual(pr_checks.pull_request_text(self.ENV),
                                 ("event title", "event body"))

    def test_an_invalid_number_or_repository_is_not_requested(self):
        for keys in ({"PR_NUMBER": "4/2"}, {"GITHUB_REPOSITORY": "owner/repo/../x"}):
            with self.subTest(keys=keys), api() as urlopen, \
                    mock.patch("sys.stdout"):
                self.assertEqual(pr_checks.pull_request_text({**self.ENV, **keys}),
                                 ("event title", "event body"))
                urlopen.assert_not_called()

    def test_http_client_errors_fall_back(self):
        errors = [http.client.BadStatusLine("garbage"), http.client.IncompleteRead(b"par"),
                  http.client.InvalidURL("bad url"), http.client.RemoteDisconnected("gone")]
        for error in errors:
            with self.subTest(error=error), api(side_effect=error), \
                    mock.patch("sys.stdout") as stdout:
                self.assertEqual(pr_checks.pull_request_text(self.ENV),
                                 ("event title", "event body"))
                printed = "".join(c.args[0] for c in stdout.write.call_args_list)
                self.assertIn("::warning::", printed)
                self.assertNotIn("t0ken", printed)

    def test_a_response_that_is_not_json_or_text_falls_back(self):
        class Raw(FakeResponse):
            def __init__(self, data):
                self.data = data
        for raw in (b"not json", b"\xff\xfe", b"null", b'"text"', b"42"):
            with self.subTest(raw=raw), api(return_value=Raw(raw)), mock.patch("sys.stdout"):
                self.assertEqual(pr_checks.pull_request_text(self.ENV),
                                 ("event title", "event body"))
        for data in ({"title": None, "body": "b"}, {"title": ["t"], "body": "b"},
                     {"title": "t", "body": {"x": 1}}):
            with self.subTest(data=data), api(return_value=FakeResponse(data)), \
                    mock.patch("sys.stdout"):
                self.assertEqual(pr_checks.pull_request_text(self.ENV),
                                 ("event title", "event body"))

    def test_only_an_ascii_number_and_an_exact_repository_are_requested(self):
        invalid = [{"PR_NUMBER": n} for n in ("\u0661\u0662", "+42", "-42", " 42", "42 ", "42\n",
                                              "4 2", "\uff14\uff12", "\u00b2")]
        invalid += [{"GITHUB_REPOSITORY": r} for r in ("owner/repo\n", "owner/repo/", "/repo",
                                                      "owner/", "owner/re po", "ow ner/repo",
                                                      "owner/repo?x=1", "owner/repo#x",
                                                      "../repo", "owner/..", "owner",
                                                      "owner/r\u00e9po")]
        for keys in invalid:
            with self.subTest(keys=keys), api() as urlopen, mock.patch("sys.stdout") as stdout:
                self.assertEqual(pr_checks.pull_request_text({**self.ENV, **keys}),
                                 ("event title", "event body"))
                urlopen.assert_not_called()
                printed = "".join(c.args[0] for c in stdout.write.call_args_list)
                self.assertIn("::warning::", printed)
        for keys in ({"PR_NUMBER": "312"}, {"GITHUB_REPOSITORY": "my-org.x/my_repo.name-2"}):
            with self.subTest(keys=keys), api(return_value=FakeResponse({"title": "t",
                                                                         "body": "b"})):
                self.assertEqual(pr_checks.pull_request_text({**self.ENV, **keys}), ("t", "b"))

    def test_the_token_goes_only_to_an_https_api_url(self):
        for url in ("http://api.github.com", "file:///etc/passwd", "ftp://api.github.com",
                    "HTTP://api.github.com", "https://", "https:///repos",
                    "https://user:pw@api.github.com", "https://user@api.github.com",
                    "https://:pw@api.github.com", "api.github.com", "//api.github.com"):
            with self.subTest(url=url), api() as urlopen, mock.patch("sys.stdout") as stdout:
                self.assertEqual(pr_checks.pull_request_text({**self.ENV,
                                                              "GITHUB_API_URL": url}),
                                 ("event title", "event body"))
                urlopen.assert_not_called()
                printed = "".join(c.args[0] for c in stdout.write.call_args_list)
                self.assertIn("::warning::", printed)
                self.assertNotIn("t0ken", printed)

    def test_a_token_with_a_control_character_or_space_is_not_sent(self):
        for token in ("t0ken\n", "t0\rken", "to ken", "t0ken\x00", "t\u00e9ken", "tok\ten"):
            with self.subTest(token=token), api() as urlopen, mock.patch("sys.stdout") as stdout:
                env = {**self.ENV, "GITHUB_TOKEN": token}
                self.assertEqual(pr_checks.pull_request_text(env), ("event title", "event body"))
                urlopen.assert_not_called()
                printed = "".join(c.args[0] for c in stdout.write.call_args_list)
                self.assertIn("::warning::", printed)
                self.assertNotIn(token.strip(), printed)

    def test_a_printable_ascii_token_is_sent(self):
        # The check guards the Authorization header, not a token format: the Actions
        # `github.token` is not limited to `[A-Za-z0-9_]` (#385), so any printable ASCII goes.
        for token in ("ghs_" + "A1b2" * 9, "ghp_" + "Z9y8" * 9, "gho_" + "x" * 36,
                      "github_pat_11ABCDEFG0_" + "aB3" * 20, "v1.0123456789abcdef",
                      "ghs_ab-cd", "ghs_ab.cd", "ab+cd/ef==", "ghs_ab:cd", "ghs_ab%0Acd",
                      "ghs_ab'cd", 'ghs_ab"cd', "!#$&()*,;<>?@[]^`{|}~\\"):
            response = FakeResponse({"title": "api title", "body": "api body"})
            with self.subTest(token=token), api(return_value=response) as urlopen, \
                    mock.patch("sys.stdout") as stdout:
                env = {**self.ENV, "GITHUB_TOKEN": token}
                self.assertEqual(pr_checks.pull_request_text(env), ("api title", "api body"))
                urlopen.assert_called_once()
                request = urlopen.call_args.args[0]
                self.assertEqual(request.get_header("Authorization"), f"Bearer {token}")
                self.assertEqual("".join(c.args[0] for c in stdout.write.call_args_list), "")

    def test_a_token_with_whitespace_a_control_or_non_ascii_character_is_not_sent(self):
        refusal = ("::warning::GITHUB_TOKEN has a character that is not allowed in a header; it "
                   "is not sent, checking PR_TITLE and PR_BODY from the event instead")
        for token in ("ghs_ab cd", "ghs_abcd\n", "ghs_ab\rcd", "ghs_ab\tcd", "ghs_ab\x7fcd",
                      "ghs_ab\x00cd", "ghs_\u00e9cd", "ghs_ab\u00a0cd", "ghs_ab\u2028cd"):
            with self.subTest(token=token), api() as urlopen, mock.patch("sys.stdout") as stdout:
                env = {**self.ENV, "GITHUB_TOKEN": token}
                self.assertEqual(pr_checks.pull_request_text(env), ("event title", "event body"))
                urlopen.assert_not_called()
                printed = "".join(c.args[0] for c in stdout.write.call_args_list)
                self.assertEqual(printed, refusal + "\n")
                self.assertNotIn(token.strip(), printed)

    def test_http_client_rejects_a_bad_token_without_printing_it(self):
        env = {**self.ENV, "GITHUB_TOKEN": "t0ken\n"}
        with mock.patch("sys.stdout") as stdout:
            self.assertEqual(pr_checks.pull_request_text(env), ("event title", "event body"))
        printed = "".join(c.args[0] for c in stdout.write.call_args_list)
        self.assertNotIn("t0ken", printed)

    def test_a_warning_never_contains_the_token(self):
        token = self.ENV["GITHUB_TOKEN"]
        errors = [ValueError(f"Invalid header value b'Bearer {token}'"),
                  OSError(f"failed with {token} and {token}"),
                  http.client.HTTPException(f"bad {token}"),
                  urllib.error.URLError(f"Bearer {token}")]
        for error in errors:
            with self.subTest(error=error), api(side_effect=error), \
                    mock.patch("sys.stdout") as stdout:
                self.assertEqual(pr_checks.pull_request_text(self.ENV),
                                 ("event title", "event body"))
                printed = "".join(c.args[0] for c in stdout.write.call_args_list)
                self.assertIn("::warning::", printed)
                self.assertNotIn(token, printed)

    def test_deeply_nested_json_falls_back(self):
        class Raw(FakeResponse):
            def __init__(self, data):
                self.data = data
        raw = b"[" * 100000 + b"]" * 100000
        with api(return_value=Raw(raw)), mock.patch("sys.stdout") as stdout:
            self.assertEqual(pr_checks.pull_request_text(self.ENV), ("event title", "event body"))
        printed = "".join(c.args[0] for c in stdout.write.call_args_list)
        self.assertIn("::warning::", printed)

    def test_the_response_is_closed_when_an_error_follows(self):
        error = urllib.error.HTTPError("u", 302, "redirect refused", {}, None)
        with mock.patch.object(error, "close") as close, api(side_effect=error), \
                mock.patch("sys.stdout"):
            self.assertEqual(pr_checks.pull_request_text(self.ENV), ("event title", "event body"))
        close.assert_called()

    def test_a_redirect_is_refused_and_the_token_is_not_sent_on(self):
        selector = "/repos/owner/repo/pulls/42"
        for status in (301, 302, 307, 308):
            for target in ("https://elsewhere.example.com/steal", "http://api.github.com" + selector):
                reply = (f"HTTP/1.1 {status} Moved\r\nLocation: {target}\r\n"
                         "Content-Length: 0\r\n\r\n").encode()
                FakeHTTPSConnection.sent = []
                FakeHTTPSConnection.REPLIES = {("api.github.com", selector): reply}
                proxyless = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
                with self.subTest(status=status, target=target), \
                        mock.patch.dict(os.environ, proxyless, clear=True), \
                        mock.patch("http.client.HTTPSConnection", FakeHTTPSConnection), \
                        mock.patch("http.client.HTTPConnection", FakeHTTPSConnection), \
                        mock.patch("sys.stdout") as stdout:
                    self.assertEqual(pr_checks.pull_request_text(self.ENV),
                                     ("event title", "event body"))
                    self.assertEqual(len(FakeHTTPSConnection.sent), 1, FakeHTTPSConnection.sent)
                    host, sent_selector, headers = FakeHTTPSConnection.sent[0]
                    self.assertEqual((host, sent_selector), ("api.github.com", selector))
                    self.assertEqual(headers["Authorization"], "Bearer t0ken")
                    printed = "".join(c.args[0] for c in stdout.write.call_args_list)
                    self.assertIn("::warning::", printed)
                    self.assertNotIn("t0ken", printed)

    def test_the_real_opener_reads_a_direct_answer(self):
        selector = "/repos/owner/repo/pulls/42"
        payload = json.dumps({"title": "api title", "body": "Closes #9"}).encode()
        reply = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                 + str(len(payload)).encode() + b"\r\n\r\n" + payload)
        FakeHTTPSConnection.sent = []
        FakeHTTPSConnection.REPLIES = {("api.github.com", selector): reply}
        proxyless = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
        with mock.patch.dict(os.environ, proxyless, clear=True), \
                mock.patch("http.client.HTTPSConnection", FakeHTTPSConnection):
            self.assertEqual(pr_checks.pull_request_text(self.ENV), ("api title", "Closes #9"))
        self.assertEqual(len(FakeHTTPSConnection.sent), 1)


class CurrentPullRequestScriptTest(RepoFixture, unittest.TestCase):
    """A rerun after a body edit passes: the script checks the PR's current text (#301)."""

    def test_the_script_checks_the_current_body(self):
        self.commit("feat(core): add a thing")
        # GITHUB_HEAD_REF names the PR's branch in CI; it would leak into this fake PR.
        inherited = {k: v for k, v in os.environ.items() if k != "GITHUB_HEAD_REF"}
        env = {**inherited, "PR_TITLE": "feat(core): add a thing", "PR_BODY": "no issue yet",
               "BASE_SHA": self.base, "HEAD_SHA": self.git("rev-parse", "HEAD"),
               "GITHUB_BASE_REF": "dev", "PR_NUMBER": "7", "GITHUB_TOKEN": "t",
               "GITHUB_REPOSITORY": "owner/repo"}
        env.pop("GITHUB_STEP_SUMMARY", None)
        current = FakeResponse({"title": "feat(core): add a thing", "body": "Closes #1"})
        with api(return_value=current):
            result = run_script(SCRIPT, cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with api(side_effect=urllib.error.URLError("down")):
            result = run_script(SCRIPT, cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("names no issue", result.stdout)


class SameHeadPullRequestTest(unittest.TestCase):
    """Another open PR from this PR's head branch is a duplicate candidate: a warning (#616)."""

    ENV = CurrentPullRequestTest.ENV
    THIS = {"title": "t", "body": "b", "head": {"label": "owner:feat/ticket-1.1-x"}}

    def test_the_other_open_prs_from_the_head_are_named(self):
        replies = [FakeResponse(self.THIS), FakeResponse([{"number": 42}, {"number": 50}])]
        with api(side_effect=replies) as urlopen:
            self.assertEqual(pr_checks.same_head_pull_requests(self.ENV), [50])
        listing = urlopen.call_args_list[1].args[0]
        self.assertEqual(listing.full_url, "https://api.github.com/repos/owner/repo/pulls"
                         "?state=open&head=owner%3Afeat%2Fticket-1.1-x&per_page=100")
        self.assertEqual(listing.get_header("Authorization"), "Bearer t0ken")

    def test_no_other_pr_is_an_empty_list(self):
        replies = [FakeResponse(self.THIS), FakeResponse([{"number": 42}])]
        with api(side_effect=replies):
            self.assertEqual(pr_checks.same_head_pull_requests(self.ENV), [])

    def test_without_the_variables_or_with_unsafe_ones_nothing_is_read(self):
        cases = [{k: v for k, v in self.ENV.items() if k != "PR_NUMBER"},
                 {**self.ENV, "GITHUB_API_URL": "http://api.example.com"},
                 {**self.ENV, "GITHUB_TOKEN": "a b"}, {**self.ENV, "PR_NUMBER": "4 2"}]
        for env in cases:
            with self.subTest(env=env), api() as urlopen, mock.patch("sys.stdout"):
                self.assertIsNone(pr_checks.same_head_pull_requests(env))
                urlopen.assert_not_called()

    def test_an_api_error_warns_without_the_token_and_checks_nothing(self):
        for replies in ([OSError("down t0ken")], [FakeResponse(self.THIS), FakeResponse({})],
                        [FakeResponse({"head": None})]):
            with self.subTest(replies=replies), api(side_effect=replies), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
                self.assertIsNone(pr_checks.same_head_pull_requests(self.ENV))
            self.assertIn("::warning::Could not list the open PRs", stdout.getvalue())
            self.assertNotIn("t0ken", stdout.getvalue())


class SameHeadScriptTest(RepoFixture, unittest.TestCase):
    """The row PR Hygiene prints for the head branch: it warns, it never fails."""

    def run_main(self, others, argv=(), head="feat/ticket-1.1-x"):
        self.commit("feat(core): add a thing")
        env = {"PR_TITLE": "feat(core): add a thing", "PR_BODY": "Closes #1",
               "BASE_SHA": self.base, "HEAD_SHA": self.git("rev-parse", "HEAD"),
               "GITHUB_BASE_REF": "dev", "GITHUB_HEAD_REF": head}
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(pr_checks, "same_head_pull_requests",
                                  return_value=others) as check, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
            code = pr_checks.main(list(argv))
        return code, stdout.getvalue(), check

    def test_another_open_pr_from_the_head_warns_and_passes(self):
        code, output, _ = self.run_main([50])
        self.assertEqual(code, 0, output)
        self.assertIn("::warning::Open PR #50 also comes from this PR's head branch "
                      "feat/ticket-1.1-x", output)
        self.assertIn("Passed (warning) Duplicate Head", output)

    def test_no_other_pr_passes_and_an_unread_api_shows_no_row(self):
        code, output, _ = self.run_main([])
        self.assertEqual(code, 0, output)
        self.assertIn("Passed  Duplicate Head", output)
        code, output, _ = self.run_main(None)
        self.assertEqual(code, 0, output)
        self.assertNotIn("Duplicate Head", output)

    def test_a_long_lived_head_is_not_checked(self):
        # #636 review: a release PR and a catch-up PR both come from `dev` by design.
        self.configure(integration_branch="trunk")
        for head in ("dev", "main", "trunk", "proto/alpha"):
            with self.subTest(head=head):
                code, output, check = self.run_main([50], head=head)
                check.assert_not_called()
                self.assertNotIn("Duplicate Head", output)
                self.assertNotIn("also comes from this PR's head", output)

    def test_a_local_run_reads_no_api(self):
        self.git("checkout", "-q", "-b", "feat/ticket-1.1-x")
        code, output, check = self.run_main([50], ["--local", self.base])
        self.assertEqual(code, 0, output)
        check.assert_not_called()
        self.assertNotIn("Duplicate Head", output)


# The Acceptance Evidence row (#1164): the criterion ids of the ticket a PR closes, each
# answered by a row of the evidence block in the body (git-orchestration Section 5).
EVIDENCE_TICKET = """**Ticket branch**: `feat/ticket-1.1-x`

## Acceptance Criteria
- **AC1** Given a thing, When it runs, Then it passes.
- **AC2** (doc) Given Section 5, Then it states the format.

## Definition of Done
- [ ] Done.
"""
EVIDENCE_HEADER = "| Criterion | Test | Red commit | Command |\n|---|---|---|---|\n"
# A red commit must be a commit of the PR (#1661): AcceptanceEvidenceTest.run_main stands the
# PR's commit in for FIXTURE_RED, so a row naming it answers with a commit of the fixture PR.
FIXTURE_RED = "1a2b3c4"
TEST_ROW = f"| AC1 | `test_x.XTest.test_a` | `{FIXTURE_RED}` | `python3 -m unittest test_x` |\n"
DOC_ROW = "| AC2 | doc | `docs/x.md` | \"It states the format.\" |\n"


def evidence_body(rows, closes="Closes #5", block=True):
    """A ticket PR body whose `## Verification` section holds the evidence block of `rows`."""
    table = EVIDENCE_HEADER + rows if block else rows
    return ("## Context & Motivation\n- **Goal / Problem**: A thing.\n"
            f"- **Issue Reference**: {closes}\n\n## Verification & Empirical Evidence\n"
            f"{table}\n- **Gates**: all pass\n\n## Changelog\nNone\n")


class AcceptanceEvidenceTest(RepoFixture, unittest.TestCase):
    """The Acceptance Evidence row: each criterion id of the closed ticket has its row (#1164)."""

    TITLE = "feat(core): add a thing"

    def setUp(self):
        super().setUp()
        self.commit(self.TITLE)
        self.fetched = []

    def fetcher(self, tickets):
        def fetch(number):
            self.fetched.append(number)
            if number not in tickets:
                raise pr_checks.TicketUnreadable("HTTP Error 404: Not Found")
            return tickets[number]
        return fetch

    def run_main(self, body, tickets=None, base_ref="feat/sprint-1-x",
                 head_ref="feat/ticket-1.1-x", author=None, argv=(), repository=None):
        head = self.git("rev-parse", "HEAD")
        env = {"PR_TITLE": self.TITLE, "PR_BODY": body.replace(FIXTURE_RED, head[:7]),
               "BASE_SHA": self.base, "HEAD_SHA": head, "GITHUB_BASE_REF": base_ref,
               "GITHUB_HEAD_REF": head_ref}
        if author is not None:
            env["PR_AUTHOR"] = author
        if repository is not None:
            env["GITHUB_REPOSITORY"] = repository
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        fetch = self.fetcher({5: EVIDENCE_TICKET} if tickets is None else tickets)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
            code = pr_checks.main(list(argv), fetch_ticket=fetch)
        return code, stdout.getvalue()

    def draft(self, rows):
        """A body file of the evidence block of `rows`, with FIXTURE_RED as the PR's commit."""
        path = self.repo / "body.md"
        path.write_text(evidence_body(rows).replace(FIXTURE_RED, self.git("rev-parse",
                                                                           "HEAD")[:7]),
                        encoding="utf-8")
        return path

    def row(self, output):
        return next(line for line in output.splitlines()
                    if line.endswith("Acceptance Evidence"))

    def assert_fails_naming(self, body, *names, tickets=None):
        code, output = self.run_main(body, tickets)
        self.assertEqual(code, 1, output)
        self.assertIn("FAILED", self.row(output))
        for name in names:
            self.assertIn(name, output)
        return output

    # AC1: an id without its row fails, naming the id; a row holds what its kind needs.

    def test_each_criterion_with_its_row_passes(self):
        code, output = self.run_main(evidence_body(TEST_ROW + DOC_ROW))
        self.assertEqual(code, 0, output)
        self.assertRegex(self.row(output), r"^Passed ")
        self.assertEqual(self.fetched, [5])

    def test_a_criterion_without_a_row_fails_naming_it(self):
        output = self.assert_fails_naming(evidence_body(TEST_ROW), "AC2")
        self.assertIn("AC2 has no evidence row", output)
        self.assertNotIn("AC1 has no evidence row", output)

    def test_a_body_without_the_block_fails_naming_each_id(self):
        body = evidence_body("Ran the tests.\n", block=False)
        output = self.assert_fails_naming(body, "AC1 has no evidence row",
                                          "AC2 has no evidence row")
        self.assertIn("git-orchestration Section 5", output)

    def test_the_block_counts_only_in_the_verification_section(self):
        outside = evidence_body("").replace(
            "## Changelog\nNone\n", "## Changelog\n" + EVIDENCE_HEADER + TEST_ROW + DOC_ROW)
        fenced = evidence_body("```\n" + EVIDENCE_HEADER + TEST_ROW + DOC_ROW + "```\n",
                               block=False)
        for body in (outside, fenced):
            with self.subTest(body=body):
                self.assert_fails_naming(body, "AC1 has no evidence row")

    def test_a_test_row_needs_a_test_a_red_sha_and_a_command(self):
        cases = [("no test", "| AC1 |  | 1a2b3c4 | python3 -m unittest |", "test id"),
                 ("short sha", "| AC1 | t.T.test_a | 1a2b3c | python3 -m unittest |",
                  "red commit"),
                 ("long sha", f"| AC1 | t.T.test_a | {'a' * 41} | python3 -m unittest |",
                  "red commit"),
                 ("not hex", "| AC1 | t.T.test_a | 1a2b3cz | python3 -m unittest |",
                  "red commit"),
                 ("no command", "| AC1 | t.T.test_a | 1a2b3c4 | - |", "command"),
                 ("doc row", "| AC1 | doc | `docs/x.md` | \"a line\" |", "test id"),
                 ("short row", "| AC1 | t.T.test_a | 1a2b3c4 |", "4 cells")]
        for name, row, expected in cases:
            with self.subTest(case=name):
                output = self.assert_fails_naming(evidence_body(row + "\n" + DOC_ROW),
                                                  "AC1", expected)
                self.assertNotIn("AC2", output)

    def test_a_red_sha_of_7_to_40_hex_characters_passes(self):
        # The full SHA in capitals: the commit is matched by prefix, ignoring case (#1661).
        for sha in (FIXTURE_RED, self.git("rev-parse", "HEAD").upper(), f"`{FIXTURE_RED}`"):
            with self.subTest(sha=sha):
                row = f"| **AC1** | `t.T.test_a` | {sha} | `python3 -m unittest` |\n"
                code, output = self.run_main(evidence_body(row + DOC_ROW))
                self.assertEqual(code, 0, output)

    def test_a_doc_row_needs_the_file_and_the_quoted_line(self):
        for name, row in (("no file", "| AC2 | doc |  | \"It states the format.\" |"),
                          ("no line", "| AC2 | doc | `docs/x.md` | - |")):
            with self.subTest(case=name):
                self.assert_fails_naming(evidence_body(TEST_ROW + row + "\n"), "AC2",
                                         "file" if name == "no file" else "quoted line")

    def test_a_doc_criterion_may_be_shown_by_a_test(self):
        row = "| AC2 | t.T.test_doc | 1a2b3c4 | python3 -m unittest |\n"
        code, output = self.run_main(evidence_body(TEST_ROW + row))
        self.assertEqual(code, 0, output)

    def test_a_local_run_with_a_body_file_checks_the_block(self):
        self.git("branch", "sprint", self.base)
        self.git("checkout", "-q", "-b", "feat/ticket-1.1-x")
        stale = "| AC1 | t.T.test_a | 0badc0d | python3 -m unittest |\n"
        for rows, expected in ((TEST_ROW + DOC_ROW, 0), (TEST_ROW, 1), (stale + DOC_ROW, 1)):
            with self.subTest(rows=rows):
                draft = self.draft(rows)
                code, output = self.run_main("", argv=["--local", "sprint", "--body-file",
                                                       str(draft)])
                self.assertEqual(code, expected, output)
                if rows.startswith(stale):
                    self.assertIn("0badc0d, which is not in the PR", output)

    # #1848 AC1: a tested criterion's red commit is one of the PR's commits, by prefix and
    # ignoring case; a commit outside the PR, even one of the repository, fails the row.

    def test_a_red_commit_not_in_the_pr_fails_naming_the_criterion_and_the_sha(self):
        for sha in ("0badc0d", self.base[:12], self.base.upper()):
            with self.subTest(sha=sha):
                row = f"| AC1 | `t.T.test_a` | `{sha}` | `python3 -m unittest` |\n"
                output = self.assert_fails_naming(evidence_body(row + DOC_ROW),
                                                  f"the evidence row for AC1 names red commit "
                                                  f"{sha}, which is not in the PR")
                self.assertNotIn("AC2", output)

    def test_a_doc_row_names_no_commit_and_passes(self):
        row = "| AC2 | doc | `0badc0d` | \"It states the format.\" |\n"
        code, output = self.run_main(evidence_body(TEST_ROW + row))
        self.assertEqual(code, 0, output)

    # #1848 AC2: a prefix of two commits of the PR names no single commit.

    def test_a_prefix_of_two_commits_asks_for_a_longer_sha(self):
        criteria = pr_checks.acceptance.parse(EVIDENCE_TICKET)
        commits = ["abc1234" + "0" * 33, "ABC1234" + "1" * 33, "fff" * 13 + "f"]
        rows = pr_checks.evidence_rows(evidence_body(
            "| AC1 | t.T.test_a | abc1234 | python3 -m unittest |\n" + DOC_ROW))
        problems = pr_checks.evidence_problems(5, criteria, rows, commits)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("the evidence row for AC1 names red commit abc1234, which is a prefix "
                      "of 2 commits of the PR: write a longer SHA", problems[0])
        for sha in ("abc12341", "ABC12340", "fffffff"):
            with self.subTest(sha=sha):
                rows = pr_checks.evidence_rows(evidence_body(
                    f"| AC1 | t.T.test_a | {sha} | python3 -m unittest |\n" + DOC_ROW))
                self.assertEqual(pr_checks.evidence_problems(5, criteria, rows, commits), [])

    def test_a_prefix_of_two_commits_fails_the_check_through_main(self):
        # The PR's commit list gains a twin of the head's 7-character prefix.
        head, real = self.git("rev-parse", "HEAD"), pr_checks.git_log

        def git_log(fmt, base, tip, *options):
            twin = f"{head[:7]}{'0' * 33}\n" if (fmt, options) == ("%H", ()) else ""
            return real(fmt, base, tip, *options) + twin

        with mock.patch.object(pr_checks, "git_log", git_log):
            self.assert_fails_naming(evidence_body(TEST_ROW + DOC_ROW), "AC1", (
                f"names red commit {head[:7]}, which is a prefix of 2 commits of the PR: write "
                "a longer SHA"))

    # AC2: a row whose id the ticket lacks fails, naming the row.

    def test_a_row_whose_id_the_ticket_lacks_fails_naming_it(self):
        extra = "| AC3 | t.T.test_c | 0badc0d | python3 -m unittest |"
        output = self.assert_fails_naming(evidence_body(TEST_ROW + DOC_ROW + extra + "\n"),
                                          extra, "AC3", "#5")
        self.assertIn("lacks", output)

    def test_a_row_without_a_criterion_id_fails_naming_it(self):
        for cell in ("step one", "AC01", "ac1", "AC1a"):
            with self.subTest(cell=cell):
                extra = f"| {cell} | t.T.test_c | 0badc0d | python3 -m unittest |"
                self.assert_fails_naming(evidence_body(TEST_ROW + DOC_ROW + extra + "\n"),
                                         extra, "no criterion id")

    # AC3: a PR with no ticket criteria to answer passes with a note.

    def assert_passes_with_note(self, note, body=None, tickets=None, **kwargs):
        body = evidence_body("Ran the tests.\n", block=False) if body is None else body
        code, output = self.run_main(body, tickets, **kwargs)
        self.assertEqual(code, 0, output)
        self.assertRegex(self.row(output), r"^Passed ")
        self.assertIn(f"::notice::Acceptance Evidence: {note}", output)
        return output

    def test_a_ticket_without_ids_passes_with_a_note(self):
        tickets = {5: "## Acceptance Criteria\n- Given a thing, Then it passes.\n",
                   6: "No criteria at all.\n"}
        for number in (5, 6):
            with self.subTest(ticket=number):
                self.assert_passes_with_note(f"ticket #{number} has no criterion ids",
                                             evidence_body("", closes=f"Closes #{number}"),
                                             tickets)

    def test_a_refs_only_pr_passes_with_a_note_and_reads_no_ticket(self):
        self.assert_passes_with_note("no `Closes #<ticket>`",
                                     evidence_body("Ran.\n", closes="Refs #5", block=False))
        self.assertEqual(self.fetched, [])

    def test_a_closing_reference_in_a_code_fence_closes_nothing(self):
        body = evidence_body("Ran.\n```\nCloses #5\n```\n", closes="Refs #5", block=False)
        self.assert_passes_with_note("no `Closes #<ticket>`", body)
        self.assertEqual(self.fetched, [])
        code, output = self.run_main(evidence_body(TEST_ROW + DOC_ROW) + "```\nCloses #6\n```\n",
                                     {5: EVIDENCE_TICKET})
        self.assertEqual(code, 0, output)
        self.assertEqual(self.fetched, [5])

    def test_a_closing_reference_in_an_inline_code_span_is_read(self):
        # #1337 AC1, amended: no inline span is skipped, as the merge helper skips none.
        for spans in ("Ran `Closes #5`.\n", "Ran ``closes #5``.\n", "Ran ```Fixes #5```.\n"):
            with self.subTest(spans=spans):
                self.fetched = []
                body = evidence_body(spans, closes="Refs #7", block=False)
                code, output = self.run_main(body)
                self.assertEqual(code, 1, output)
                self.assertEqual(self.fetched, [5])

    def test_the_qualified_and_url_forms_of_this_repository_name_the_ticket(self):
        # #1337 AC1: scripts/lib/closing.py, the merge helper's reader too, reads `owner/repo#n`
        # and the issue URL of this repository (GITHUB_REPOSITORY) as closing the ticket.
        for closes in ("Closes owner/name#5", "Fixes OWNER/name#5",
                       "Resolves https://github.com/owner/name/issues/5"):
            with self.subTest(closes=closes):
                code, output = self.run_main(evidence_body(TEST_ROW, closes=closes),
                                             repository="owner/name")
                self.assertEqual(code, 1, output)
                self.assertIn("AC2 has no evidence row", output)
                self.assertEqual(self.fetched[-1], 5)

    def test_a_closing_reference_to_another_repository_fails_naming_it(self):
        # #1337 AC2: neither check can read another repository's ticket, so the row fails,
        # naming it, as for a ticket it cannot read; Ticket Ownership names it in its notice.
        # Without a known repository, a qualified reference cannot be matched: it fails too.
        for closes, repository, named in (
                ("Closes other/name#5", "owner/name", "other/name#5"),
                ("Closes https://github.com/other/name/issues/5", "owner/name", "other/name#5"),
                ("Closes #5\nFixes owner/other#6", "owner/name", "owner/other#6"),
                ("Closes owner/name#5", None, "owner/name#5")):
            with self.subTest(closes=closes, repository=repository):
                self.fetched.clear()
                body = evidence_body(TEST_ROW + DOC_ROW, closes=closes)
                code, output = self.run_main(body, repository=repository)
                self.assertEqual(code, 1, output)
                self.assertIn("FAILED", self.row(output))
                self.assertIn(f"closes {named} in another repository", output)
                notice = next(line for line in output.splitlines()
                              if line.startswith("::notice::Ticket Ownership:"))
                self.assertIn(named, notice)
                self.assertNotIn(6, self.fetched)

    def test_a_code_span_does_not_reach_across_a_blank_line(self):
        stray = "a stray ` here\n\nCloses #5\n\nlater `code` span"
        body = evidence_body("", closes=stray, block=False)
        code, output = self.run_main(body)
        self.assertEqual(code, 1, output)
        self.assertIn("AC1 has no evidence row", output)
        self.assertEqual(self.fetched, [5])

    def test_a_code_span_does_not_cross_a_newline(self):
        body = evidence_body("Ran `see\nCloses #5 and `x` here.\n", closes="Refs #7",
                             block=False)
        code, output = self.run_main(body)
        self.assertEqual(code, 1, output)
        self.assertEqual(self.fetched, [5])

    def test_a_stray_backtick_never_hides_a_reference_in_a_nested_item(self):
        stray = "- a stray ` here\n    - Closes #5, see `x`"
        body = evidence_body("", closes=stray, block=False)
        code, output = self.run_main(body)
        self.assertEqual(code, 1, output)
        self.assertEqual(self.fetched, [5])

    def test_a_stray_backtick_never_hides_a_reference_past_a_rule_or_underline(self):
        for mark in ("---", "==="):
            with self.subTest(mark=mark):
                self.fetched = []
                stray = f"a stray ` here\n{mark}\nCloses #5 later `code` span"
                body = evidence_body("", closes=stray, block=False)
                code, output = self.run_main(body)
                self.assertEqual(code, 1, output)
                self.assertEqual(self.fetched, [5])

    def test_a_code_span_does_not_reach_across_a_code_fence(self):
        stray = "a stray ` here\n```\ncode\n```\nCloses #5\nlater `code` span"
        body = evidence_body("", closes=stray, block=False)
        code, output = self.run_main(body)
        self.assertEqual(code, 1, output)
        self.assertEqual(self.fetched, [5])

    def test_a_code_span_does_not_reach_across_list_items(self):
        stray = "a stray ` here\n- Closes #5\n- later `code` span"
        body = evidence_body("", closes=stray, block=False)
        code, output = self.run_main(body)
        self.assertEqual(code, 1, output)
        self.assertEqual(self.fetched, [5])

    def test_an_unmatched_backtick_is_literal_text(self):
        body = evidence_body("Ran a ` tick.\n", closes="Closes #5", block=False)
        code, output = self.run_main(body)
        self.assertEqual(code, 1, output)
        self.assertEqual(self.fetched, [5])

    def test_a_release_pr_is_dev_into_main_or_the_bump_into_dev(self):
        for base_ref, head_ref in (("main", "dev"), ("dev", "chore/release-1.2.3"),
                                   ("dev", "chore/release-v1.2.3")):
            with self.subTest(head=head_ref, base=base_ref):
                self.fetched = []
                self.assert_passes_with_note("a release PR", base_ref=base_ref,
                                             head_ref=head_ref)
                self.assertEqual(self.fetched, [])

    def test_another_head_into_main_or_a_bump_into_another_base_is_checked(self):
        for base_ref, head_ref in (("main", "feat/ticket-1.1-x"), ("main", "fix/x"),
                                   ("main", "chore/release-1.2.3"),
                                   ("feat/sprint-1-x", "chore/release-1.2.3"),
                                   ("dev", "chore/release-latest")):
            with self.subTest(head=head_ref, base=base_ref):
                self.fetched = []
                code, output = self.run_main(evidence_body(TEST_ROW), base_ref=base_ref,
                                             head_ref=head_ref)
                self.assertEqual(code, 1, output)
                self.assertIn("AC2 has no evidence row", output)
                self.assertEqual(self.fetched, [5])

    def test_a_sprint_changelog_or_release_pr_passes_with_a_note(self):
        for base_ref, head_ref, kind in (("dev", "feat/sprint-1-x", "sprint"),
                                         ("proto/alpha", "feat/sprint-1-x", "sprint"),
                                         ("feat/sprint-1-x", "docs/sprint-1-changelog",
                                          "changelog"),
                                         ("main", "dev", "release")):
            with self.subTest(head=head_ref, base=base_ref):
                self.fetched = []
                self.assert_passes_with_note(f"a {kind} PR", base_ref=base_ref,
                                             head_ref=head_ref)
                self.assertEqual(self.fetched, [])

    def test_a_head_named_like_a_sprint_or_changelog_into_another_base_is_checked(self):
        for base_ref, head_ref in (("feat/sprint-2-x", "docs/sprint-1-changelog"),
                                   ("feat/sprint-1-x", "docs/sprint-2-changelog"),
                                   ("feat/ticket-1.1-x", "docs/sprint-1-changelog"),
                                   ("dev", "docs/sprint-1-changelog"),
                                   ("feat/sprint-1-x", "feat/sprint-1-y"),
                                   ("feat/ticket-1.1-x", "feat/sprint-1-y"),
                                   ("proto/alpha-x", "docs/sprint-1-changelog")):
            with self.subTest(head=head_ref, base=base_ref):
                self.fetched = []
                code, output = self.run_main(evidence_body(TEST_ROW), base_ref=base_ref,
                                             head_ref=head_ref)
                self.assertEqual(code, 1, output)
                self.assertIn("AC2 has no evidence row", output)
                self.assertEqual(self.fetched, [5])

    def test_a_sprint_or_changelog_head_with_a_non_ascii_digit_is_checked(self):
        # The branch patterns read only ASCII digits (#1504): an Arabic-Indic or fullwidth one.
        for digit in ("١", "１"):
            sprint, changelog = f"feat/sprint-{digit}-x", f"docs/sprint-{digit}-changelog"
            for base_ref, head_ref in ((sprint, changelog), ("dev", sprint),
                                       ("proto/alpha-x", sprint)):
                with self.subTest(head=head_ref, base=base_ref):
                    self.fetched = []
                    code, output = self.run_main(evidence_body(TEST_ROW), base_ref=base_ref,
                                                 head_ref=head_ref)
                    self.assertEqual(code, 1, output)
                    self.assertIn("AC2 has no evidence row", output)
                    self.assertEqual(self.fetched, [5])

    def test_a_hotfix_pr_into_main_is_checked(self):
        code, output = self.run_main(evidence_body(TEST_ROW), base_ref="main",
                                     head_ref="hotfix/1.0.1-x")
        self.assertIn("AC2 has no evidence row", output)
        self.assertEqual(self.fetched, [5])

    def test_an_unreadable_ticket_fails_the_row_naming_it(self):
        code, output = self.run_main(evidence_body(TEST_ROW), tickets={})
        self.assertEqual(code, 1, output)
        self.assertIn("FAILED", self.row(output))
        self.assertIn("could not read ticket #5", output)
        self.assertIn("404", output)

    def test_an_unreadable_ticket_does_not_hide_the_readable_one(self):
        body = evidence_body("Ran.\n", closes="Closes #5, closes #404", block=False)
        output = self.assert_fails_naming(body, "AC1 has no evidence row", "#404",
                                          tickets={5: EVIDENCE_TICKET})
        self.assertIn("AC2 has no evidence row", output)
        self.assertEqual(self.fetched, [5, 404])

    def test_an_unreadable_ticket_fails_with_the_readable_one_answered(self):
        body = evidence_body(TEST_ROW + DOC_ROW, closes="Closes #5, closes #404")
        output = self.assert_fails_naming(body, "#404", tickets={5: EVIDENCE_TICKET})
        self.assertNotIn("has no evidence row", output)

    def test_a_local_run_without_gh_reads_no_ticket_and_shows_no_row(self):
        self.git("branch", "sprint", self.base)
        self.git("checkout", "-q", "-b", "feat/ticket-1.1-x")
        draft = self.repo / "body.md"
        draft.write_text(evidence_body(TEST_ROW), encoding="utf-8")
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch("shutil.which", return_value=None), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
            code = pr_checks.main(["--local", "sprint", "--body-file", str(draft)])
        self.assertEqual(code, 0, stdout.getvalue())
        self.assertNotIn("Acceptance Evidence\n", stdout.getvalue())
        self.assertIn("::notice::Acceptance Evidence: skipped", stdout.getvalue())

    def test_without_a_body_or_for_an_exempt_author_the_row_is_skipped(self):
        self.configure(issue_reference_exempt_authors=["dependabot[bot]"])
        code, output = self.run_main("Bumps a thing.", author="dependabot[bot]")
        self.assertEqual(code, 0, output)
        self.assertIn("Skipped (exempt author) Acceptance Evidence", output)
        self.git("branch", "sprint", self.base)
        code, output = self.run_main("", argv=["--local", "sprint"])
        self.assertEqual(code, 0, output)
        self.assertRegex(output, r"(?m)^Skipped Acceptance Evidence$")
        self.assertEqual(self.fetched, [])

    def test_two_closed_tickets_with_ids_fail(self):
        body = evidence_body(TEST_ROW + DOC_ROW, closes="Closes #5, closes #6")
        output = self.assert_fails_naming(body, "#5", "#6",
                                          tickets={5: EVIDENCE_TICKET, 6: EVIDENCE_TICKET})
        self.assertIn("one ticket", output)
        code, output = self.run_main(body, {5: EVIDENCE_TICKET, 6: "No criteria.\n"})
        self.assertEqual(code, 0, output)

    def test_ci_without_a_token_shows_no_row_and_a_note(self):
        # Like Duplicate Head: without the API there is no row, so the other rows' tests
        # that expect no `Skipped` keep holding.
        env = {"PR_TITLE": self.TITLE, "PR_BODY": evidence_body(TEST_ROW),
               "BASE_SHA": self.base, "HEAD_SHA": self.git("rev-parse", "HEAD"),
               "GITHUB_BASE_REF": "feat/sprint-1-x", "GITHUB_HEAD_REF": "feat/ticket-1.1-x"}
        result = run_script(SCRIPT, cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Acceptance Evidence\n", result.stdout)
        self.assertIn("::notice::Acceptance Evidence: skipped: no token", result.stdout)

    def test_section_5_states_the_evidence_block_format(self):
        text = skill_text("git-orchestration")
        self.assertIn("| Criterion | Test | Red commit | Command |", text)
        self.assertIn("**Acceptance evidence** (#1164)", text)
        for words in ("`doc` in the Test column", "7 to 40 hex characters",
                      "## Verification", "`Refs #<ticket>`", "`feat/sprint-<N>-*`",
                      "fails the row, naming it, when it cannot read a closed ticket"):
            with self.subTest(words=words):
                self.assertIn(words, text)
        variant = pull_request_template("#### Ticket Pull Request Variant", "~~~markdown",
                                        "~~~")
        self.assertIn("| Criterion | Test | Red commit | Command |", variant)


class IssueReferenceRowTest(RepoFixture, unittest.TestCase):
    """The Issue Reference row reads every closing form the other rows read (#1503)."""

    TITLE = AcceptanceEvidenceTest.TITLE
    fetcher = AcceptanceEvidenceTest.fetcher
    run_main = AcceptanceEvidenceTest.run_main

    def setUp(self):
        super().setUp()
        self.commit(self.TITLE)
        self.fetched = []

    def row(self, output):
        return next(line for line in output.splitlines() if line.endswith("Issue Reference"))

    def test_the_qualified_and_url_forms_of_this_repository_pass(self):
        # AC1: a body whose only reference is the qualified form or the issue URL of this
        # repository (GITHUB_REPOSITORY) passes the row, as it passes Acceptance Evidence.
        for closes in ("Closes owner/name#5", "Fixes https://github.com/owner/name/issues/5"):
            with self.subTest(closes=closes):
                body = evidence_body(TEST_ROW + DOC_ROW, closes=closes)
                code, output = self.run_main(body, repository="owner/name")
                self.assertEqual(code, 0, output)
                self.assertRegex(self.row(output), r"^Passed ")

    def test_a_reference_to_another_repository_names_no_issue_of_this_one(self):
        # AC2: another repository's reference, or any qualified one when the repository is
        # unknown, is no issue of this one, as `scripts/lib/closing.py` judges it; the row
        # fails, naming it.
        for closes, repository, named in (
                ("Closes other/name#5", "owner/name", "other/name#5"),
                ("Refs https://github.com/other/name/issues/5", "owner/name", "other/name#5"),
                ("Closes owner/name#5", None, "owner/name#5")):
            with self.subTest(closes=closes, repository=repository):
                body = evidence_body(TEST_ROW + DOC_ROW, closes=closes)
                code, output = self.run_main(body, repository=repository)
                self.assertEqual(code, 1, output)
                self.assertRegex(self.row(output), r"^FAILED ")
                failure = next(line for line in output.splitlines()
                               if line.startswith("::error::The PR body names no issue"))
                self.assertIn(f"{named} in another repository", failure)
        self.assertEqual(pr_checks.issue_references("Closes other/name#5", "owner/name"), [])


# The Ticket Ownership row (#964): the changed paths of a ticket PR against the `**Owns**:`
# line of the ticket it closes. A warning, never a failure.
OWNS_TICKET = """**Ticket branch**: `feat/ticket-1.1-x`

## Acceptance Criteria
- Given a thing, When it runs, Then it passes.

## Plan note
- **Owns**: `scripts/tool.py`, `docs/guide/`, `tests/test_*.py`, `scripts/shared.py` (the parser)
- Sprint 1 wave 1.
"""
OUTSIDE_FORM = "- `<path>`: <reason>"
# #1579: the home of the rule for a path outside `**Owns**:`, which the skills point to, and
# words of its conditions that only the home states.
OUTSIDE_OWNS_HOME = "the Implementer's role definition, step 4"
OUTSIDE_OWNS_CONDITION_WORDS = ("direct consequence", "copies or pins", "hook file")


def owns_body(outside="", closes="Closes #5"):
    """A ticket PR body, with `outside` as the lines of its `## Outside Owns` section."""
    body = ("## Context & Motivation\n- **Goal / Problem**: A thing.\n"
            f"- **Issue Reference**: {closes}\n\n## Verification & Empirical Evidence\n"
            "- **Gates**: all pass\n\n## Changelog\nNone\n")
    return body + (f"\n## Outside Owns\n{outside}" if outside else "")


class TicketOwnershipTest(RepoFixture, unittest.TestCase):
    """The Ticket Ownership row: a changed path outside the ticket's Owns line is named in a
    warning, and the row never fails (#964)."""

    TITLE = "feat(core): add a thing"
    OWNED = ("scripts/tool.py", "docs/guide/a.md", "docs/guide/deep/b.md", "tests/test_x.py",
             "scripts/shared.py")

    def setUp(self):
        super().setUp()
        self.change("legacy/old.py", "scripts/tool.py")
        self.base = self.git("rev-parse", "HEAD")
        self.fetched = []

    def change(self, *paths, remove=()):
        for path in paths:
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as file:
                file.write("a line\n")
            self.git("add", "-f", "--", path)
        for path in remove:
            self.git("rm", "-q", "--", path)
        self.git("commit", "-q", "-m", self.TITLE)

    def fetcher(self, tickets):
        def fetch(number):
            self.fetched.append(number)
            if number not in tickets:
                raise pr_checks.TicketUnreadable("HTTP Error 404: Not Found")
            return tickets[number]
        return fetch

    def run_main(self, body, tickets=None, base_ref="feat/sprint-1-x",
                 head_ref="feat/ticket-1.1-x", author=None, argv=(), repository=None):
        env = {"PR_TITLE": self.TITLE, "PR_BODY": body, "BASE_SHA": self.base,
               "HEAD_SHA": self.git("rev-parse", "HEAD"), "GITHUB_BASE_REF": base_ref,
               "GITHUB_HEAD_REF": head_ref}
        if author is not None:
            env["PR_AUTHOR"] = author
        if repository is not None:
            env["GITHUB_REPOSITORY"] = repository
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        fetch = self.fetcher({5: OWNS_TICKET} if tickets is None else tickets)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
            code = pr_checks.main(list(argv), fetch_ticket=fetch)
        return code, stdout.getvalue()

    def row(self, output):
        return next(line for line in output.splitlines() if line.endswith("Ticket Ownership"))

    def warning(self, output):
        """The lines of the row's warning, or [] when it gave none."""
        lines = output.splitlines()
        start = next((i for i, line in enumerate(lines)
                      if line.startswith("::warning::") and "**Owns**:" in line), None)
        if start is None:
            return []
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("::")
                    or re.match(r"(Passed|Skipped|FAILED)", lines[i])), len(lines))
        return lines[start:end]

    def assert_warns(self, body, named, unnamed=(), **kwargs):
        code, output = self.run_main(body, **kwargs)
        self.assertEqual(code, 0, output)
        self.assertNotIn("::error::", output)
        self.assertEqual(self.row(output), "Passed (warning) Ticket Ownership")
        warning = self.warning(output)
        for path in named:  # each on a line of its own, a note after it at most
            self.assertTrue(any(line == path or line.startswith(path + " ")
                                for line in warning), f"{path} is not named:\n{output}")
        for path in unnamed:
            self.assertNotIn(path, "\n".join(warning))
        return "\n".join(warning)

    def assert_passes(self, body, **kwargs):
        code, output = self.run_main(body, **kwargs)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.warning(output), [], output)
        self.assertEqual(self.row(output), "Passed  Ticket Ownership")
        return output

    def assert_skipped(self, body, *notice, **kwargs):
        code, output = self.run_main(body, **kwargs)
        self.assertEqual(self.warning(output), [], output)
        self.assertEqual(self.row(output), "Skipped Ticket Ownership")
        noted = next(line for line in output.splitlines()
                     if line.startswith("::notice::Ticket Ownership: skipped"))
        for words in notice:
            self.assertIn(words, noted)
        return code, output

    # AC1: a changed path outside the Owns line is named with the ticket; never a failure.

    def test_a_path_outside_owns_warns_naming_it_and_the_ticket(self):
        self.change("scripts/tool.py", "scripts/other.py", "README.md")
        warning = self.assert_warns(owns_body(), ["scripts/other.py", "README.md"],
                                    unnamed=["scripts/tool.py"])
        self.assertIn("ticket #5", warning)
        self.assertIn("## Outside Owns", warning)
        self.assertIn(OUTSIDE_FORM, warning)
        self.assertEqual(self.fetched, [5])

    def test_a_test_file_outside_owns_is_named(self):
        self.change("scripts/tool.py", ".agents/policy/tests/test_other.py",
                    "tests/deep/test_y.py")
        self.assert_warns(owns_body(), [".agents/policy/tests/test_other.py",
                                        "tests/deep/test_y.py"])

    def test_a_deleted_path_and_both_ends_of_a_rename_are_judged(self):
        self.change(remove=["legacy/old.py"])
        self.assert_warns(owns_body(), ["legacy/old.py"])
        self.git("mv", "scripts/tool.py", "scripts/moved.py")
        self.git("commit", "-q", "-m", self.TITLE)
        self.assert_warns(owns_body(), ["legacy/old.py", "scripts/moved.py"],
                          unnamed=["scripts/tool.py"])

    def test_the_summary_row_shows_the_warning(self):
        self.change("scripts/other.py")
        summary = self.repo / "summary.md"
        env = {"PR_TITLE": self.TITLE, "PR_BODY": owns_body(), "BASE_SHA": self.base,
               "HEAD_SHA": self.git("rev-parse", "HEAD"), "GITHUB_BASE_REF": "feat/sprint-1-x",
               "GITHUB_HEAD_REF": "feat/ticket-1.1-x", "GITHUB_STEP_SUMMARY": str(summary)}
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            code = pr_checks.main([], fetch_ticket=self.fetcher({5: OWNS_TICKET}))
        self.assertEqual(code, 0)
        self.assertRegex(summary.read_text(encoding="utf-8"),
                         r"(?m)^\| Ticket Ownership \| Passed \(warning\) \| #5: .*1 outside")

    # AC2: owned paths and generated mirrors pass with no warning.

    def test_owned_files_directories_globs_and_scoped_entries_pass(self):
        self.change(*self.OWNED)
        self.assert_passes(owns_body())

    def test_generated_mirrors_are_ignored(self):
        self.change("scripts/tool.py", ".claude/skills/x/SKILL.md", ".grok/agents/reviewer.md")
        self.assert_passes(owns_body())

    def test_two_closed_tickets_own_what_either_lists(self):
        self.change("scripts/tool.py", "scripts/second.py", "scripts/third.py")
        second = "## Plan note\n- **Owns**: `scripts/second.py`\n"
        warning = self.assert_warns(owns_body(closes="Closes #5, closes #6"),
                                    ["scripts/third.py"], unnamed=["scripts/second.py"],
                                    tickets={5: OWNS_TICKET, 6: second})
        self.assertIn("#5", warning)
        self.assertIn("#6", warning)

    # AC3: `## Outside Owns` silences a path it lists with a reason.

    def test_a_path_listed_with_a_reason_draws_no_warning(self):
        self.change("scripts/tool.py", "scripts/other.py")
        for item in ("- `scripts/other.py`: the helper needs the new argument",
                     "* `scripts/other.py` — the helper needs the new argument",
                     "- `./scripts/other.py` the helper needs the new argument",
                     "- `scripts/other.*`: the helper and its data file",
                     "Paths this PR changes outside its ticket:\n\n"
                     "- `README.md`: names the new row\n"
                     "- `scripts/other.py`: the helper needs the new argument"):
            with self.subTest(item=item):
                output = self.assert_passes(owns_body(item + "\n"))
                self.assertRegex(output, r"(?m)^Passed  Ticket Ownership$")

    def test_a_listed_directory_covers_the_paths_under_it(self):
        self.change("scripts/tool.py", "vendor/a/b.py", "vendor/c.py", "vendored.py")
        self.assert_warns(owns_body("- `vendor/`: the generated client is rebuilt\n"),
                          ["vendored.py"], unnamed=["vendor/a/b.py", "vendor/c.py"])

    def test_a_path_listed_without_a_reason_still_warns(self):
        self.change("scripts/tool.py", "scripts/other.py", "README.md")
        for item in ("- `scripts/other.py`", "- `scripts/other.py`:", "- `scripts/other.py` —  ",
                     "- `scripts/other.py`: -"):
            with self.subTest(item=item):
                outside = f"{item}\n- `README.md`: names the new row\n"
                warning = self.assert_warns(owns_body(outside), ["scripts/other.py"],
                                            unnamed=["README.md"])
                self.assertIn("without a reason", warning)

    def test_only_a_list_item_of_the_section_outside_a_fence_counts(self):
        self.change("scripts/tool.py", "scripts/other.py")
        reason = "- `scripts/other.py`: the helper needs the new argument\n"
        for name, body in (
                ("fenced", owns_body(f"```markdown\n{reason}```\n")),
                ("fenced heading", owns_body() + f"\n~~~\n## Outside Owns\n{reason}~~~\n"),
                ("another section", owns_body().replace("None\n", "None\n" + reason)),
                ("a later section", owns_body("None.\n\n## Risk Assessment\n" + reason)),
                ("a deeper heading", owns_body() + f"\n### Outside Owns\n{reason}"),
                ("prose", owns_body("`scripts/other.py`: the helper needs the argument\n")),
                ("no backticks", owns_body("- scripts/other.py: the helper needs it\n"))):
            with self.subTest(case=name):
                self.assert_warns(body, ["scripts/other.py"])

    # AC4: nothing to compare with is a skip with a notice, never a failure.

    def test_a_ticket_without_a_readable_owns_line_is_skipped_with_a_notice(self):
        self.change("scripts/other.py")
        for name, ticket, words in (
                ("no plan note", "## Acceptance Criteria\n- Given a thing.\n", "## Plan note"),
                ("no line", "## Plan note\n- Sprint 1 wave 1.\n", "**Owns**:"),
                ("malformed", "## Plan note\n- **Owns**: scripts/tool.py\n", "malformed"),
                ("fenced", "## Plan note\n```\n- **Owns**: `scripts/tool.py`\n```\n",
                 "**Owns**:")):
            with self.subTest(case=name):
                code, _ = self.assert_skipped(owns_body(), "#5", words, tickets={5: ticket})
                self.assertEqual(code, 0)

    def test_a_pr_without_a_closing_reference_is_skipped_with_a_notice(self):
        self.change("scripts/other.py")
        for closes in ("Refs #5", "Refs #5\n\n```\nCloses #5\n```"):
            with self.subTest(closes=closes):
                self.fetched = []
                code, _ = self.assert_skipped(owns_body(closes=closes), "Closes #<ticket>")
                self.assertEqual(code, 0)
                self.assertEqual(self.fetched, [])

    def test_a_closing_reference_in_an_inline_code_span_reads_the_ticket(self):
        # #1337 AC1, amended: no inline span is skipped, so the ticket's Owns line is read.
        self.change("scripts/other.py")
        _, output = self.run_main(owns_body(closes="Refs #5 (`Closes #5` in the last PR)"))
        self.assertNotEqual(self.row(output), "Skipped Ticket Ownership", output)
        self.assertEqual(self.fetched, [5])

    def test_sprint_changelog_and_release_prs_are_skipped_with_a_notice(self):
        self.change("scripts/other.py")
        for kind, base_ref, head_ref in (("sprint", "dev", "feat/sprint-1-x"),
                                         ("sprint", "proto/alpha", "feat/sprint-1-x"),
                                         ("changelog", "feat/sprint-1-x",
                                          "docs/sprint-1-changelog"),
                                         ("release", "main", "dev"),
                                         ("release", "dev", "chore/release-1.2.0")):
            with self.subTest(head=head_ref, base=base_ref):
                self.fetched = []
                code, _ = self.assert_skipped(owns_body(), f"{kind} PR", base_ref=base_ref,
                                              head_ref=head_ref)
                self.assertEqual(code, 0)
                self.assertEqual(self.fetched, [])

    def test_an_unreadable_ticket_is_skipped_with_a_notice(self):
        self.change("scripts/other.py")
        self.assert_skipped(owns_body(), "#5", "404", tickets={})

    def test_an_unreadable_ticket_does_not_hide_the_readable_one(self):
        self.change("scripts/other.py")
        code, output = self.run_main(owns_body(closes="Closes #5, closes #404"))
        self.assertEqual(self.row(output), "Passed (warning) Ticket Ownership")
        self.assertIn("scripts/other.py", self.warning(output))
        self.assertIn("ticket #5", self.warning(output)[0])
        self.assertRegex(output, r"(?m)^::notice::Ticket Ownership: .*#404")

    def test_each_ticket_is_read_once_for_both_rows(self):
        self.change("scripts/tool.py")
        self.assert_passes(owns_body(closes="Closes #5, closes #6"),
                           tickets={5: OWNS_TICKET, 6: OWNS_TICKET})
        self.assertEqual(self.fetched, [5, 6])

    def test_without_a_body_or_for_an_exempt_author_the_row_is_skipped(self):
        self.change("scripts/other.py")
        self.configure(issue_reference_exempt_authors=["dependabot[bot]"])
        code, output = self.run_main("Bumps a thing.", author="dependabot[bot]")
        self.assertEqual(code, 0, output)
        self.assertIn("Skipped (exempt author) Ticket Ownership", output)
        self.git("branch", "sprint", self.base)
        code, output = self.run_main("", argv=["--local", "sprint"])
        self.assertEqual(code, 0, output)
        self.assertRegex(output, r"(?m)^Skipped Ticket Ownership$")
        self.assertEqual(self.fetched, [])

    def test_a_local_run_with_a_body_file_checks_the_commits_since_the_base(self):
        self.git("branch", "sprint", self.base)
        self.git("checkout", "-q", "-b", "feat/ticket-1.1-x")
        self.change("scripts/tool.py", "scripts/other.py")
        draft = self.repo / "body.md"  # untracked: not a changed path
        draft.write_text(owns_body(), encoding="utf-8")
        self.assert_warns(owns_body(), ["scripts/other.py"], unnamed=["scripts/tool.py"],
                          argv=["--local", "sprint", "--body-file", str(draft)])

    def test_ci_without_a_token_shows_no_row_and_a_note(self):
        self.change("scripts/other.py")
        env = {"PR_TITLE": self.TITLE, "PR_BODY": owns_body(), "BASE_SHA": self.base,
               "HEAD_SHA": self.git("rev-parse", "HEAD"),
               "GITHUB_BASE_REF": "feat/sprint-1-x", "GITHUB_HEAD_REF": "feat/ticket-1.1-x"}
        result = run_script(SCRIPT, cwd=self.repo, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Ticket Ownership\n", result.stdout)
        self.assertIn("::notice::Ticket Ownership: skipped: no token", result.stdout)

    # AC6: the skills state the optional section and name the warning as the enforcer.

    def test_section_5_states_the_outside_owns_section(self):
        text = skill_text("git-orchestration")
        paragraph = next((line for line in text.splitlines()
                          if line.startswith("- **Outside Owns** (#964)")), "")
        for words in (f"`## {pr_checks.OUTSIDE_OWNS_SECTION}`", "optional",
                      pr_checks.OUTSIDE_OWNS_FORM, "`**Owns**:`", "a warning, never a failure",
                      "an item without a reason still warns", "test files are not exempt",
                      "`scripts/lib/owns.py`", "skipped with a notice",
                      OUTSIDE_OWNS_HOME):
            with self.subTest(words=words):
                self.assertIn(words, paragraph)
        # #1579 AC4: the section points to the rule's home and never restates its conditions.
        for words in OUTSIDE_OWNS_CONDITION_WORDS:
            with self.subTest(restated=words):
                self.assertNotIn(words, paragraph)

    def test_section_10_names_the_warning_as_the_pr_time_enforcer_of_owns(self):
        rows = [line for line in skill_text("agent-delivery").splitlines()
                if line.startswith("|")]
        pr_time = [row for row in rows if "**Owns**:" in row and "Ticket Ownership" in row]
        self.assertTrue(pr_time, "no Owns row names the Ticket Ownership warning")
        own_row = next((row for row in pr_time
                        if row.startswith("| A ticket PR changes a path outside")), "")
        # #1579: the row names the rule's home by its path, as the table's home cells do; its
        # detail, `scripts/pr_checks.py` included, is in `git-orchestration` Section 5, which
        # the home points to (the file's byte cap).
        for words in ("`## Outside Owns`", "`.claude/agents/implementer.md`, step 4",
                      "CI: PR Hygiene warns, never fails", "Reviewer"):
            with self.subTest(words=words):
                self.assertIn(words, own_row)
        disjoint = next(row for row in rows if "disjoint ownership" in row)
        self.assertIn("Ticket Ownership", disjoint)

    def test_the_lead_decides_each_widening_of_owns(self):
        # #1579 AC3: the Lead widens a ticket's `**Owns**:` line, recorded in its Plan note with
        # the PR, or narrows the criterion and files a follow-up, without the maintainer; the
        # retrospective counts widenings. `agile-workflow` Section 2 is the home, after Gaps
        # seen, and Section 10 has its row beside the Outside Owns row.
        rule = next((line for line in skill_text("agile-workflow").splitlines()
                     if line.startswith("**Edits outside Owns**")), "")
        for words in (OUTSIDE_OWNS_HOME, "`## Outside Owns`", "the Lead decides each widening",
                      "`## Plan note`", "naming the PR", "narrows the criterion",
                      "follow-up issue", "without a maintainer approval", "retrospective"):
            with self.subTest(home=words):
                self.assertIn(words, rule)
        for words in OUTSIDE_OWNS_CONDITION_WORDS:
            with self.subTest(restated=words):
                self.assertNotIn(words, rule)
        rows = [line for line in skill_text("agent-delivery").splitlines()
                if line.startswith("|")]
        own = next((i for i, row in enumerate(rows)
                    if row.startswith("| A ticket PR changes a path outside")), None)
        self.assertIsNotNone(own, "Section 10 has no Outside Owns row")
        widening = rows[own + 1]
        for words in ("The Lead, not the maintainer, widens `**Owns**:`", "narrows a criterion",
                      "retrospective", "`agile-workflow` Section 2, Edits outside Owns"):
            with self.subTest(row=words):
                self.assertIn(words, widening)


class TicketFetcherTest(unittest.TestCase):
    """How the row reads the ticket: the API in CI, gh in a local run (#1164)."""

    ENV = CurrentPullRequestTest.ENV

    def test_the_api_fetcher_reads_the_issue_body_with_the_token(self):
        fetch = pr_checks.api_ticket_fetcher(self.ENV)
        with api(return_value=FakeResponse({"number": 5, "body": "the ticket"})) as urlopen:
            self.assertEqual(fetch(5), "the ticket")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/owner/repo/issues/5")
        self.assertEqual(request.get_header("Authorization"), "Bearer t0ken")

    def test_without_the_variables_or_with_unsafe_ones_there_is_no_api_fetcher(self):
        cases = [{k: v for k, v in self.ENV.items() if k != "GITHUB_TOKEN"},
                 {k: v for k, v in self.ENV.items() if k != "PR_NUMBER"},
                 {**self.ENV, "GITHUB_API_URL": "http://api.example.com"},
                 {**self.ENV, "GITHUB_TOKEN": "a b"}, {**self.ENV, "GITHUB_REPOSITORY": "x"}]
        for env in cases:
            with self.subTest(env=env):
                self.assertIsNone(pr_checks.api_ticket_fetcher(env))

    def test_an_api_error_is_unreadable_without_the_token(self):
        fetch = pr_checks.api_ticket_fetcher(self.ENV)
        for reply in (OSError("403 t0ken"), FakeResponse([]), FakeResponse({"body": 3})):
            kwargs = ({"side_effect": reply} if isinstance(reply, Exception)
                      else {"return_value": reply})
            with self.subTest(reply=reply), api(**kwargs):
                with self.assertRaises(pr_checks.TicketUnreadable) as raised:
                    fetch(5)
                self.assertNotIn("t0ken", str(raised.exception))

    def test_the_gh_fetcher_reads_the_issue_body(self):
        done = subprocess.CompletedProcess([], 0, json.dumps({"body": "the ticket"}), "")
        with mock.patch("subprocess.run", return_value=done) as run:
            self.assertEqual(pr_checks.gh_ticket_fetcher()(5), "the ticket")
        self.assertEqual(run.call_args.args[0][:4], ["gh", "issue", "view", "5"])

    def test_a_gh_failure_is_unreadable(self):
        cases = [{"return_value": subprocess.CompletedProcess([], 1, "", "not logged in")},
                 {"side_effect": FileNotFoundError("gh")},
                 {"side_effect": subprocess.TimeoutExpired(["gh"], 30)},
                 {"return_value": subprocess.CompletedProcess([], 0, "not json", "")}]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs), mock.patch("subprocess.run", **kwargs):
                with self.assertRaises(pr_checks.TicketUnreadable):
                    pr_checks.gh_ticket_fetcher()(5)


class LocalHeadTest(RepoFixture, unittest.TestCase):
    """`--local` on a detached HEAD reads the head `--head` names (#1337 AC4)."""

    TITLE = "feat(core): Sprint 1 summary"
    SPRINT = "feat/sprint-1-x"

    def setUp(self):
        super().setUp()
        self.git("branch", "dev", self.base)
        self.commit("feat(core): add a thing")
        self.git("checkout", "-q", "--detach")
        self.draft = self.repo / "body.md"
        self.fetched = []
        cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, cwd)

    def run_local(self, closes, *extra):
        """main() with --local dev and a draft body that closes `closes`, the evidence block
        empty: a sprint PR passes the Acceptance Evidence row, a ticket PR fails it."""
        self.draft.write_text(evidence_body("", closes=closes), encoding="utf-8")

        def fetch(number):
            self.fetched.append(number)
            return EVIDENCE_TICKET
        argv = ["--local", "dev", "--title", self.TITLE, "--body-file", str(self.draft), *extra]
        with mock.patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
            code = pr_checks.main(argv, fetch_ticket=fetch)
        return code, stdout.getvalue()

    def row(self, output, name):
        return next(line for line in output.splitlines() if line.endswith(name))

    def test_head_names_the_sprint_branch_on_a_detached_head(self):
        code, output = self.run_local("Closes #5", "--head", self.SPRINT)
        self.assertEqual(code, 0, output)
        self.assertIn("::notice::Acceptance Evidence: a sprint PR", output)
        self.assertEqual(self.fetched, [])
        self.assertNotIn("HEAD is detached", output)
        self.assertRegex(self.row(output, "Head Branch Case"), r"^Passed ")

    def test_without_head_a_detached_head_is_no_sprint_pr(self):
        # The base's behaviour, which --head fixes: the row reads a ticket PR and fails.
        code, output = self.run_local("Closes #5")
        self.assertEqual(code, 1, output)
        self.assertIn("FAILED", self.row(output, "Acceptance Evidence"))
        self.assertIn("HEAD is detached", output)

    def test_head_overrides_the_checked_out_branch(self):
        self.git("checkout", "-q", "-b", "feat/ticket-1.1-y")
        code, output = self.run_local("Closes #5", "--head", self.SPRINT)
        self.assertEqual(code, 0, output)
        self.assertIn("::notice::Acceptance Evidence: a sprint PR", output)

    def test_head_needs_local(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr, \
                self.assertRaises(SystemExit):
            pr_checks.parse_args(["--head", self.SPRINT])
        self.assertIn("--head needs --local", stderr.getvalue())

    def test_a_local_run_reads_this_repository_from_origin(self):
        # #1337 AC1 in a local run: `owner/repo#n` of the origin's repository closes the ticket.
        self.git("remote", "add", "origin", "git@github.com:owner/name.git")
        code, output = self.run_local("Closes owner/name#5", "--head", "feat/ticket-1.1-x")
        self.assertEqual(code, 1, output)
        self.assertIn("AC1 has no evidence row", output)
        self.assertEqual(self.fetched, [5])

    def test_sprint_integrate_passes_the_sprint_branch(self):
        # #1337 AC4: the preflight's local PR Hygiene run names the sprint branch as its head,
        # the checked-out branch or the one --head gives on a detached HEAD.
        import sprint_integrate
        self.draft.write_text("body", encoding="utf-8")
        base = ["--preflight", "--base", "dev", "--title", self.TITLE, "--body-file",
                str(self.draft)]
        for checkout, extra in ((self.SPRINT, []), (None, ["--head", self.SPRINT]),
                                ("feat/ticket-1.1-y", ["--head", self.SPRINT])):
            with self.subTest(checkout=checkout, extra=extra):
                if checkout:
                    self.git("checkout", "-q", "-B", checkout)
                with mock.patch.object(sprint_integrate, "preflight_failures", return_value=[]), \
                        mock.patch.object(sprint_integrate, "run_pr_checks",
                                          return_value=0) as run, \
                        mock.patch("sys.stdout", new_callable=io.StringIO) as stdout:
                    self.assertEqual(sprint_integrate.main(base + extra), 0)
                self.assertIn(self.SPRINT, run.call_args.args)
                # #1511 AC4: the head line is captured, not printed into the test output.
                self.assertEqual(stdout.getvalue(),
                                 f"preflight: the sprint PR's head is {self.SPRINT}\n")
                self.git("checkout", "-q", "--detach")
        done = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(sprint_integrate.subprocess, "run", return_value=done) as run, \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            sprint_integrate.run_pr_checks("dev", self.TITLE, self.draft, self.SPRINT)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--head") + 1], self.SPRINT)
        self.assertEqual(command[command.index("--local") + 1], "dev")

    def test_sprint_integrate_refuses_an_unknown_head(self):
        # On a detached HEAD without --head the preflight cannot name the sprint PR's head.
        import sprint_integrate
        self.draft.write_text("body", encoding="utf-8")
        with mock.patch.object(sprint_integrate, "preflight_failures", return_value=[]), \
                mock.patch.object(sprint_integrate, "run_pr_checks", return_value=0) as run, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            code = sprint_integrate.main(["--preflight", "--base", "dev", "--title", self.TITLE,
                                          "--body-file", str(self.draft)])
        self.assertEqual(code, 1)
        self.assertIn("--head", stderr.getvalue())
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
