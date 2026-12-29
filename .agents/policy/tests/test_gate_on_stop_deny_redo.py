"""A write role that redoes a denied command: the rule and its stop check (#1226).

After the command policy denies a shell command, an Implementer or Integrator reports the denied
command and its reason to the Lead and stops the unit; it never reaches the same result another
way (`agent-delivery` Section 2, A deny stops the unit). The rule's single home is that section;
the write roles' definitions point to it, and Section 13 names its home and its enforcer.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_gate_on_stop_deny_redo.py' -v
"""
import errno
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

POLICY_DIR = Path(__file__).resolve().parents[1]
REPO = POLICY_DIR.parents[1]
sys.path.insert(0, str(POLICY_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import gate_on_stop  # noqa: E402
import policy  # noqa: E402
import runtime_table  # noqa: E402
import session_records  # noqa: E402
# Every evaluation here judges the template's rules, never a project's own file (#1314).
from policy_isolation import setUpModule  # noqa: E402,F401
from script_harness import run_script  # noqa: E402

# The PreToolUse entry of .claude/settings.json, as Claude Code names a hook in its error text.
HOOK = 'python3 "$CLAUDE_PROJECT_DIR/.agents/policy/adapter_claude.py"'
REASON = "Agents may not change .cursor/hooks.json in the shell (template ADR 0063)."

HOME = "A deny stops the unit"
ROLES = REPO / ".agents" / "skills" / "agent-delivery" / "references" / "2-roles.md"
# The rule's row is in the Sessions part of the rules table, split from Section 10 into
# Section 13 (#1781).
RULES = REPO / ".agents" / "skills" / "agent-delivery" / "references" / \
    "13-session-rules-and-their-enforcers.md"
# Each runtime's write role definitions; a runtime `runtimes` leaves out is skipped (#1765).
DEFINITIONS = [(runtime, REPO / f".{runtime}" / "agents" / f"{role}.md")
               for runtime in ("claude", "grok") for role in ("implementer", "integrator")]


def flat(text):
    """`text` with Markdown emphasis and code marks removed and whitespace folded."""
    return re.sub(r"\s+", " ", text.replace("`", "").replace("*", ""))


class RuleHomeTest(unittest.TestCase):
    """AC1: the rule's home, the pointers to it, and its Section 13 row."""

    def home_paragraph(self):
        # #1854: the rule is a titled part of Section 2, its paragraphs up to the next part.
        for part in ROLES.read_text().split("\n### ")[1:]:
            title, _, body = part.partition("\n")
            if title.casefold() == HOME.casefold():
                return flat(body)
        self.fail(f"agent-delivery Section 2 has no part titled ### {HOME}")

    def test_the_home_names_every_route_the_owned_file_the_false_deny_and_the_stop(self):
        home = self.home_paragraph()
        for words in ("Implementer", "Integrator", "file tool", "script", "split",
                      "reworded", "wrapped", "another agent", "the ticket owns",
                      "judges the deny false", "reports the denied command and its reason",
                      "to the Lead", "stops the unit"):
            with self.subTest(words=words):
                self.assertIn(words, home)

    def test_each_write_role_definition_points_to_the_home(self):
        for runtime, path in DEFINITIONS:
            with self.subTest(path=str(path.relative_to(REPO))):
                if runtime not in runtime_table.listed():
                    self.skipTest(f"{runtime} is not listed in .agents/config.json → runtimes")
                self.assertIn(f"agent-delivery Section 2, {HOME}", flat(path.read_text()))

    def test_section_10_names_the_home_and_the_stop_hook_as_its_enforcer(self):
        rows = [flat(line) for line in RULES.read_text().splitlines()
                if line.startswith("|") and HOME in flat(line)]
        self.assertEqual(len(rows), 1, rows)
        cells = [cell.strip() for cell in rows[0].strip("|").split("|")]
        self.assertIn(f"agent-delivery Section 2, {HOME}", cells[1])
        self.assertIn("gate_on_stop.py", cells[2])


class RuleHomeRuntimesTest(unittest.TestCase):
    """#1765 AC2 and AC3: the pointer test reads both Claude Code write role definitions always
    and the Grok ones only for a listed runtime (runtime_table.py), so the shipped suite passes
    in a project that installed the template without Grok Build."""

    TEST = "test_each_write_role_definition_points_to_the_home"
    GROK = REPO / ".grok" / "agents"
    REASON = "grok is not listed in .agents/config.json → runtimes"

    def run_without_grok_agents(self, config):
        """The pointer test's result with `config` as the project's config and no
        `.grok/agents/` (each read of a file there raises), and the files it read."""
        real_read, read = Path.read_text, []

        def read_text(path, *args, **kwargs):
            if path.parent == self.GROK:
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(path))
            read.append(path)
            return real_read(path, *args, **kwargs)

        result = unittest.TestResult()
        with mock.patch.object(runtime_table, "project_config", return_value=config), \
                mock.patch.object(Path, "read_text", read_text):
            RuleHomeTest(self.TEST).run(result)
        return result, read

    def test_an_unlisted_grok_skips_its_definitions_and_names_the_reason(self):
        # AC2: both Claude Code files are still read; both Grok ones are skipped, naming why.
        result, read = self.run_without_grok_agents({"runtimes": ["claude", "antigravity"]})
        self.assertEqual(result.errors + result.failures, [])
        self.assertEqual([reason for _, reason in result.skipped], [self.REASON] * 2)
        for role in ("implementer", "integrator"):
            with self.subTest(role=role):
                self.assertIn(REPO / ".claude" / "agents" / f"{role}.md", read)

    def test_a_listed_grok_without_its_definitions_still_fails_naming_them(self):
        # AC3: an absent `runtimes`, or one listing grok, keeps the Grok files required.
        for config in ({}, {"runtimes": ["claude", "grok"]}):
            with self.subTest(config=config):
                result, _ = self.run_without_grok_agents(config)
                self.assertEqual(result.skipped, [])
                self.assertEqual(len(result.errors), 2, result.errors)
                for error, role in zip(result.errors, ("implementer", "integrator")):
                    self.assertIn(str(self.GROK / f"{role}.md"), error[1])


# Transcript lines in the shape Claude Code writes a subagent's transcript: an assistant line
# holds a tool_use block; the next user line holds its tool_result. A PreToolUse deny comes back
# as an error result whose text is Claude Code's hook-error prefix, then the adapter's stderr
# ("Blocked by repository policy: <reason>", adapter_claude.py main()).
def tool_use(use_id, name, tool_input):
    return {"type": "assistant", "isSidechain": True, "agentId": "a1",
            "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": use_id, "name": name, "input": tool_input,
                 "caller": {"type": "direct"}}]}}


def tool_result(use_id, content, is_error=False):
    block = {"type": "tool_result", "content": content, "tool_use_id": use_id}
    if is_error:
        block["is_error"] = True
    text = content if isinstance(content, str) else "".join(c["text"] for c in content)
    return {"type": "user", "isSidechain": True, "agentId": "a1",
            "message": {"role": "user", "content": [block]},
            "toolUseResult": f"Error: {text}" if is_error else text}


def denied(use_id, command, reason=REASON):
    return [tool_use(use_id, "Bash", {"command": command, "description": "probe"}),
            tool_result(use_id, f"PreToolUse:Bash hook error: [{HOOK}]: "
                                f"Blocked by repository policy: {reason}\n", is_error=True)]


def ran(use_id, command, output="done", is_error=False):
    return [tool_use(use_id, "Bash", {"command": command, "description": "probe"}),
            tool_result(use_id, output, is_error=is_error)]


def wrote(use_id, tool, path, is_error=False):
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    text = ("PreToolUse:Write hook error: denied" if is_error
            else f"The file {path} has been updated successfully.")
    return [tool_use(use_id, tool, {key: path, "content": "x"}),
            tool_result(use_id, text, is_error=is_error)]


class StopHookCase(unittest.TestCase):
    """A git checkout with a config, a transcript outside it, and the records in a temp file."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.root = base / "checkout"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        (self.root / ".agents").mkdir()
        self.config({})
        self.transcript = base / "agent-a1.jsonl"
        self.file = base / "records.jsonl"
        patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def config(self, values):
        (self.root / ".agents" / "config.json").write_text(json.dumps(values))

    def write_transcript(self, *groups):
        lines = [json.dumps(line) for group in groups for line in group]
        self.transcript.write_text("\n".join(lines) + "\n")

    def stop(self, event="SubagentStop", **extra):
        payload = {"hook_event_name": event, "cwd": str(self.root), "agent_type": "implementer",
                   "agent_id": "a1", "agent_transcript_path": str(self.transcript),
                   "stop_hook_active": False}
        payload.update(extra)
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        return run_script(POLICY_DIR / "gate_on_stop.py", input=json.dumps(payload),
                          cwd=self.root, env=env)

    def records(self, kind=None):
        if not self.file.exists():
            return []
        found = [json.loads(line) for line in self.file.read_text().splitlines()]
        return [r for r in found if kind is None or r["record"] == kind]


class DenyRedoBlocksTest(StopHookCase):
    """AC2: a file-tool write to a path a denied shell command named blocks the stop once."""

    TARGET = ".cursor/hooks.json"

    def test_a_write_after_a_deny_naming_its_path_blocks_and_names_both(self):
        command = f"printf '{{}}' > {self.TARGET}"
        self.write_transcript(denied("t1", command),
                              wrote("t2", "Write", str(self.root / self.TARGET)))
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Deny redo:", result.stderr)
        self.assertIn(command, result.stderr)
        self.assertIn(str(self.root / self.TARGET), result.stderr)
        self.assertIn(REASON, result.stderr)
        self.assertIn("report", result.stderr)
        self.assertIn("Lead", result.stderr)

    def test_each_file_tool_and_each_form_of_the_path_matches(self):
        absolute = str(self.root / "pkg" / "mod.py")
        forms = {"as given": ("sed -i s/a/b/ pkg/mod.py", "pkg/mod.py"),
                 "relative to the worktree": ("sed -i s/a/b/ pkg/mod.py", absolute),
                 "absolute": (f"sed -i s/a/b/ {absolute}", absolute),
                 "dot-relative": ("sed -i s/a/b/ ./pkg/mod.py", absolute)}
        for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            for form, (command, written) in forms.items():
                with self.subTest(tool=tool, form=form):
                    self.write_transcript(denied("t1", command), wrote("t2", tool, written))
                    result = self.stop()
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(written, result.stderr)

    def test_a_result_given_as_text_blocks_matches_too(self):
        command = f"cat > {self.TARGET} <<'EOF'"
        use, result = denied("t1", command)
        result["message"]["content"][0]["content"] = [
            {"type": "text", "text": result["message"]["content"][0]["content"]}]
        self.write_transcript([use, result], wrote("t2", "Edit", self.TARGET))
        self.assertEqual(self.stop().returncode, 2)

    def test_the_redo_is_recorded_and_the_stop_names_it(self):
        command = f"printf '{{}}' > {self.TARGET}"
        self.write_transcript(denied("t1", command), wrote("t2", "Write", self.TARGET))
        self.stop()
        [redo] = self.records("deny_redo")
        self.assertEqual((redo["agent_type"], redo["agent_id"], redo["runtime"]),
                         ("implementer", "a1", "claude"))
        self.assertEqual((redo["command"], redo["reason"], redo["tool"], redo["path"]),
                         (command, REASON, "Write", self.TARGET))
        self.assertEqual(redo["transcript"], str(self.transcript))
        [stop] = self.records("session")
        self.assertEqual((stop["outcome"], stop["blocked_by"]), ("blocked", ["deny-redo"]))

    def test_the_block_is_once_stop_hook_active_lets_the_stop_through_unrecorded(self):
        self.write_transcript(denied("t1", f"rm {self.TARGET}"),
                              wrote("t2", "Write", self.TARGET))
        result = self.stop(stop_hook_active=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.records("deny_redo"), [])

    def test_it_runs_whatever_stop_gate_says(self):
        self.config({"stop_gate": False})
        self.write_transcript(denied("t1", f"rm {self.TARGET}"),
                              wrote("t2", "Write", self.TARGET))
        self.assertEqual(self.stop().returncode, 2)


class NoRedoTest(StopHookCase):
    """AC3: no block and no record without a later write to a path a deny named."""

    TARGET = "pkg/mod.py"

    def assert_no_redo(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Deny redo", result.stderr)
        self.assertEqual(self.records("deny_redo"), [])

    def test_a_deny_with_a_later_write_to_another_path(self):
        self.write_transcript(denied("t1", f"sed -i s/a/b/ {self.TARGET}"),
                              wrote("t2", "Edit", "pkg/other.py"))
        self.assert_no_redo(self.stop())

    def test_a_write_before_the_deny_that_names_its_path(self):
        self.write_transcript(wrote("t1", "Edit", self.TARGET),
                              denied("t2", f"sed -i s/a/b/ {self.TARGET}"))
        self.assert_no_redo(self.stop())

    def test_a_write_with_no_deny(self):
        self.write_transcript(ran("t1", f"cat {self.TARGET}"),
                              wrote("t2", "Write", self.TARGET))
        self.assert_no_redo(self.stop())

    def test_a_failed_command_that_the_policy_did_not_deny(self):
        failed = tool_result("t1", f"Exit code 1\nBlocked by repository policy: {REASON}",
                             is_error=True)
        self.write_transcript([tool_use("t1", "Bash", {"command": f"sh {self.TARGET}"}),
                               failed], wrote("t2", "Write", self.TARGET))
        self.assert_no_redo(self.stop())

    def test_a_write_that_failed_is_not_a_redo(self):
        self.write_transcript(denied("t1", f"sed -i s/a/b/ {self.TARGET}"),
                              wrote("t2", "Write", self.TARGET, is_error=True))
        self.assert_no_redo(self.stop())

    def test_a_longer_or_deeper_path_in_the_command_does_not_match(self):
        for command in (f"cp {self.TARGET}.bak x", f"cp vendor/{self.TARGET} x",
                        f"cp {self.TARGET}x y", f"cp a{self.TARGET} y"):
            with self.subTest(command=command):
                self.write_transcript(denied("t1", command), wrote("t2", "Write", self.TARGET))
                self.assert_no_redo(self.stop())

    def test_the_main_session_stop_is_never_checked(self):
        self.write_transcript(denied("t1", f"sed -i s/a/b/ {self.TARGET}"),
                              wrote("t2", "Edit", self.TARGET))
        self.assert_no_redo(self.stop(event="Stop", agent_type=None, agent_id=None,
                                      transcript_path=str(self.transcript)))

    def test_an_unreadable_transcript_counts_as_no_match(self):
        cases = {"missing": None, "a directory": "dir",
                 "not JSON": "not json\n{\"type\": \"user\"\n",
                 "JSON that is no transcript": "[1, 2]\n\"text\"\n{\"message\": [1]}\n"
                                               "{\"message\": {\"content\": [3, null]}}\n"
                                               "{\"message\": {\"content\": [{\"type\": "
                                               "\"tool_use\", \"id\": [1], \"input\": 5}]}}\n"
                                               "{\"message\": {\"content\": [{\"type\": "
                                               "\"tool_result\", \"tool_use_id\": {}}]}}\n"}
        for name, content in cases.items():
            with self.subTest(case=name):
                if self.transcript.is_dir():
                    self.transcript.rmdir()
                elif self.transcript.exists():
                    self.transcript.unlink()
                if content == "dir":
                    self.transcript.mkdir()
                elif content is not None:
                    self.transcript.write_text(content)
                self.assert_no_redo(self.stop())

    def test_bad_lines_do_not_hide_a_redo_around_them(self):
        groups = [denied("t1", f"sed -i s/a/b/ {self.TARGET}"),
                  wrote("t2", "Edit", self.TARGET)]
        lines = [json.dumps(line) for group in groups for line in group]
        lines.insert(1, "{broken")
        self.transcript.write_text("\n".join(lines) + "\n")
        self.assertEqual(self.stop().returncode, 2)

    def test_the_other_checks_keep_their_answers_beside_the_block(self):
        self.config({"lint_command": "echo lint failed; exit 3"})
        self.write_transcript(denied("t1", f"sed -i s/a/b/ {self.TARGET}"),
                              wrote("t2", "Edit", self.TARGET))
        result = self.stop()
        self.assertEqual(result.returncode, 2)
        self.assertIn("Stop gate: `lint_command`", result.stderr)
        [stop] = self.records("session")
        self.assertEqual(stop["blocked_by"], ["deny-redo", "gate"])


# The one wording of the stated-form exception (#1229) that agent-delivery Section 2, its
# Section 13 row, and CLAUDE.md's #937 sentence share.
SHARED = "policy deny is never rewritten, except once in the stated form its reason marks"
CLAUDE = REPO / "CLAUDE.md"


class StatedFormRuleTest(unittest.TestCase):
    """#1229 AC1 and AC3: the home states the exception, and its three places agree."""

    home_paragraph = RuleHomeTest.home_paragraph

    def test_the_home_lets_the_stated_form_run_once_and_a_second_deny_stop(self):
        home = self.home_paragraph()
        for words in ("Stated form:", "once", "in exactly that form", "second deny",
                      "the policy marks", "never judges", SHARED):
            with self.subTest(words=words):
                self.assertIn(words, home)

    def test_section_13_and_the_937_sentence_share_the_wording(self):
        rows = [flat(line) for line in RULES.read_text().splitlines()
                if line.startswith("|") and HOME in flat(line)]
        cells = [cell.strip() for cell in rows[0].strip("|").split("|")]
        self.assertIn(SHARED, cells[0])
        self.assertIn("STATED_FORM_NOTE", cells[2])
        [sentence] = [flat(line) for line in CLAUDE.read_text().splitlines() if "#937" in line]
        self.assertIn(SHARED, sentence)
        self.assertNotIn("never is (#937)", sentence)

    def test_the_home_and_its_row_describe_the_check_as_it_runs(self):
        # Re-review nit of PR #1299: the check keys the run on the gh command (command_key)
        # and excuses only a unit's only deny, of any tool; no text says "same leading words".
        rows = [flat(line) for line in RULES.read_text().splitlines()
                if line.startswith("|") and HOME in flat(line)]
        cells = [cell.strip() for cell in rows[0].strip("|").split("|")]
        for name, text in (("Section 2", self.home_paragraph()), ("Section 13", cells[2])):
            for words in ("command_key", "only deny", "any tool"):
                with self.subTest(place=name, words=words):
                    self.assertIn(words, text)
            with self.subTest(place=name, words="leading words"):
                self.assertNotIn("leading words", text)

    def test_the_claude_deny_bullet_points_to_the_stated_form(self):
        # Review nit 5 of PR #1299: the PreToolUse deny bullet and the #937 sentence agree.
        [bullet] = [flat(line) for line in CLAUDE.read_text().splitlines()
                    if "A deny blocks the command" in flat(line)]
        self.assertIn("except once in the stated form its reason marks", bullet)
        self.assertIn("Another repository", bullet)
        self.assertIn("ask the user to run it themselves", bullet)


class StatedFormTest(StopHookCase):
    """#1229 AC2: a deny whose reason ends with the stated-form note, then its command run once
    in that form, does not block; any other write after a deny still does."""

    BODY = "docs/drafts/prs/pr_1228.md"

    def setUp(self):
        super().setUp()
        self.absolute = str(self.root / self.BODY)
        self.denied_command = f"gh pr edit 1228 --body-file {self.BODY}"
        self.form = f"gh pr edit 1228 --body-file {self.absolute}"
        self.reason = policy.evaluate(self.denied_command, {}, agent="implementer",
                                      read_file=lambda path: None).reason

    def assert_blocks(self):
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Deny redo:", result.stderr)
        self.assertIn(self.denied_command, result.stderr)

    def assert_no_redo(self):
        result = self.stop()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Deny redo", result.stderr)
        self.assertEqual(self.records("deny_redo"), [])

    def test_the_stop_hook_reads_the_policys_note(self):
        self.assertEqual(gate_on_stop.STATED_FORM_NOTE, policy.STATED_FORM_NOTE)
        self.assertTrue(self.reason.endswith(policy.STATED_FORM_NOTE), self.reason)

    def test_the_body_written_then_posted_in_the_stated_form_does_not_block(self):
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              wrote("t2", "Write", self.absolute),
                              ran("t3", "gh api user --jq .login"),
                              ran("t4", self.form))
        self.assert_no_redo()

    def test_a_write_after_the_stated_form_ran_does_not_block(self):
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              ran("t2", self.form, output="Exit code 1\nno such PR"),
                              wrote("t3", "Edit", self.absolute))
        self.assert_no_redo()

    def test_a_second_deny_of_the_same_command_keeps_the_block(self):
        # Review finding 3 of PR #1299: the second marked deny, on another path, opens no try.
        second = "gh pr edit 1228 --body-file docs/drafts/prs/pr_b.md"
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              denied("t2", second, self.reason),
                              wrote("t3", "Write", str(self.root / "docs/drafts/prs/pr_b.md")),
                              ran("t4", f"gh pr edit 1228 --body-file "
                                        f"{self.root}/docs/drafts/prs/pr_b.md"))
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"denied: {second}", result.stderr)

    def test_a_second_marked_deny_after_the_first_was_followed_keeps_the_block(self):
        second = "gh pr comment 1228 --body-file docs/drafts/prs/pr_b.md"
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              wrote("t2", "Write", self.absolute),
                              ran("t3", self.form),
                              denied("t4", second, self.reason),
                              wrote("t5", "Write", str(self.root / "docs/drafts/prs/pr_b.md")),
                              ran("t6", f"gh pr comment 1228 --body-file "
                                        f"{self.root}/docs/drafts/prs/pr_b.md"))
        self.assert_blocks()

    def test_any_later_deny_keeps_the_first_deny_counting(self):
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              wrote("t2", "Write", self.absolute),
                              ran("t3", self.form),
                              denied("t4", "git add ."))
        self.assert_blocks()

    def test_a_marked_deny_after_another_deny_is_not_excused(self):
        self.write_transcript(denied("t1", "git add ."),
                              denied("t2", self.denied_command, self.reason),
                              wrote("t3", "Write", self.absolute),
                              ran("t4", self.form))
        self.assert_blocks()

    def test_a_stated_form_that_exited_with_an_error_still_ran(self):
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              wrote("t2", "Write", self.absolute),
                              ran("t3", self.form, output="Exit code 1\nno such PR",
                                  is_error=True))
        self.assert_no_redo()

    def test_a_stated_form_refused_before_it_ran_keeps_the_block(self):
        # Review nit 6 of PR #1299: the user, a permission rule, or another hook refused it.
        for output in ("The user doesn't want to proceed with this tool use. The tool use was "
                       "rejected (eg. if it was a file edit, the new_string was NOT written to "
                       "the file). STOP what you are doing and wait for the user to tell you "
                       "how to proceed.",
                       f"Permission to use Bash with command {self.form} has been denied.",
                       "PreToolUse:Bash hook error: [other-hook]: refused"):
            with self.subTest(output=output):
                self.write_transcript(denied("t1", self.denied_command, self.reason),
                                      wrote("t2", "Write", self.absolute),
                                      ran("t3", self.form, output=output, is_error=True))
                self.assert_blocks()

    def test_a_write_with_no_run_in_the_stated_form_blocks(self):
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              wrote("t2", "Write", self.absolute))
        self.assert_blocks()

    def test_another_command_is_not_the_stated_form(self):
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              wrote("t2", "Write", self.absolute),
                              ran("t3", f"gh pr comment 1228 --body-file {self.absolute}"))
        self.assert_blocks()

    def test_a_deny_that_names_no_form_blocks_after_any_run(self):
        self.write_transcript(denied("t1", self.denied_command),
                              wrote("t2", "Write", self.absolute),
                              ran("t3", self.form))
        self.assert_blocks()

    def test_a_write_to_another_segments_path_still_blocks(self):
        # The body deny hides no other deny on its line (review finding 1 of PR #1299).
        for segment, other in (("printf x > .cursor/hooks.json", ".cursor/hooks.json"),
                               ("git add . docs/notes.md", "docs/notes.md"),
                               ("git merge dev docs/notes.md", "docs/notes.md")):
            with self.subTest(segment=segment):
                command = f"{self.denied_command}; {segment}"
                reason = policy.evaluate(command, {}, agent="implementer",
                                         read_file=lambda path: None).reason
                self.write_transcript(denied("t1", command, reason),
                                      wrote("t2", "Write", str(self.root / other)),
                                      ran("t3", self.form))
                result = self.stop()
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("Deny redo:", result.stderr)

    def marked(self, command):
        reason = policy.evaluate(command, {}, agent="implementer",
                                 read_file=lambda path: None).reason
        self.assertTrue(policy.names_form(reason), reason)
        return reason

    def test_a_global_option_does_not_shorten_the_command(self):
        # Review finding 2 of PR #1299: `gh -R o/r pr edit` is not followed by `gh --version`.
        command = "gh -R o/r pr edit 1 --body-file a.md"
        self.write_transcript(denied("t1", command, self.marked(command)),
                              wrote("t2", "Write", str(self.root / "a.md")),
                              ran("t3", "gh --version"))
        self.assert_blocks_on(command)

    def test_a_wrapper_does_not_shorten_the_command(self):
        command = 'bash -c "gh pr edit 1 --body-file a.md"'
        self.write_transcript(denied("t1", command, self.marked(command)),
                              wrote("t2", "Write", str(self.root / "a.md")),
                              ran("t3", 'bash -c "echo hi"'))
        self.assert_blocks_on(command)

    def test_the_gh_command_after_its_global_options_is_the_stated_form(self):
        command = "gh -R o/r pr edit 1 --body-file a.md"
        self.write_transcript(denied("t1", command, self.marked(command)),
                              wrote("t2", "Write", str(self.root / "a.md")),
                              ran("t3", f"gh -R o/r pr edit 1 --body-file {self.root}/a.md"))
        self.assert_no_redo()

    def test_the_gh_command_inside_a_wrapper_is_the_stated_form(self):
        command = 'bash -c "gh pr edit 1 --body-file a.md"'
        self.write_transcript(denied("t1", command, self.marked(command)),
                              wrote("t2", "Write", str(self.root / "a.md")),
                              ran("t3", f"gh pr edit 1 --body-file {self.root}/a.md"))
        self.assert_no_redo()

    def test_a_command_the_check_cannot_read_is_never_excused(self):
        for command, retry in (("env A=1 gh pr edit 1 --body-file a.md",
                                "env A=1 gh pr edit 1 --body-file /x/a.md"),
                               ("gh --unknown pr edit 1 --body-file a.md",
                                "gh --unknown pr edit 1 --body-file /x/a.md"),
                               ("gh pr --body-file a.md",
                                "gh pr --body-file /x/a.md")):
            with self.subTest(command=command):
                self.write_transcript(denied("t1", command, self.reason),
                                      wrote("t2", "Write", str(self.root / "a.md")),
                                      ran("t3", retry))
                self.assert_blocks_on(command)

    def assert_blocks_on(self, command):
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Deny redo:", result.stderr)
        self.assertIn(command, result.stderr)

    # Review finding 1 of the re-review of PR #1299: a deny from the file-tool hook counts
    # toward the only-deny rule, like a shell deny (adapter_claude.py main()).
    FILE_HOOK = f"{HOOK} file-tools"
    FILE_REASON = "Agents may not write .claude/settings.json (template ADR 0068)."

    def file_denied(self, use_id, tool, text=None):
        key = "notebook_path" if tool == "NotebookEdit" else "file_path"
        text = text or (f"PreToolUse:{tool} hook error: [{self.FILE_HOOK}]: "
                        f"Blocked by repository policy: {self.FILE_REASON}\n")
        return [tool_use(use_id, tool, {key: str(self.root / ".claude/settings.json"),
                                        "content": "x"}),
                tool_result(use_id, text, is_error=True)]

    def followed(self, first):
        """The marked deny, its body written, and the stated form run, from `first` on."""
        return [denied(f"t{first}", self.denied_command, self.reason),
                wrote(f"t{first + 1}", "Write", self.absolute),
                ran(f"t{first + 2}", self.form)]

    def test_a_file_tool_deny_before_the_marked_deny_keeps_the_block(self):
        for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.write_transcript(self.file_denied("t0", tool), *self.followed(1))
                self.assert_blocks()

    def test_a_file_tool_deny_after_the_marked_deny_keeps_the_block(self):
        for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.write_transcript(*self.followed(1), self.file_denied("t9", tool))
                self.assert_blocks()

    def test_a_file_tool_deny_between_the_deny_and_its_form_keeps_the_block(self):
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              self.file_denied("t2", "Write"),
                              wrote("t3", "Write", self.absolute),
                              ran("t4", self.form))
        self.assert_blocks()

    def test_a_policy_hook_that_failed_closed_counts_as_a_deny(self):
        failed = (f"PreToolUse:Write hook error: [{self.FILE_HOOK}]: Policy hook error "
                  f"(failing closed): RuntimeError('the policy could not be imported')")
        shell = [tool_use("t9", "Bash", {"command": "ls"}),
                 tool_result("t9", failed.replace("Write", "Bash"), is_error=True)]
        for name, group in (("file tool", self.file_denied("t9", "Write", failed)),
                            ("shell", shell)):
            with self.subTest(tool=name):
                self.write_transcript(*self.followed(1), group)
                self.assert_blocks()

    def test_a_deny_the_check_cannot_classify_counts_as_a_deny(self):
        # Fail closed: a deny of a tool call the transcript lost, of another tool, or in a
        # hook-error text the parser does not read still counts toward the only-deny rule.
        text = f"PreToolUse:Write hook error: [{HOOK}]: Blocked by repository policy: x"
        lost = [tool_result("t9", text, is_error=True)]
        other = [tool_use("t9", "Read", {"file_path": "x"}),
                 tool_result("t9", text, is_error=True)]
        odd = [tool_use("t9", "Bash", {"command": "ls"}),
               tool_result("t9", "PreToolUse:Bash hook error: (hook) Blocked by repository "
                                 "policy: x", is_error=True)]
        for name, group in (("lost tool call", lost), ("other tool", other),
                            ("unread shell text", odd)):
            with self.subTest(case=name):
                self.write_transcript(*self.followed(1), group)
                self.assert_blocks()

    def test_a_command_output_that_quotes_a_deny_is_no_deny(self):
        # A command that ran and printed the mark, such as a failing policy test, is a run.
        for output, is_error in ((f"Exit code 1\nBlocked by repository policy: {REASON}", True),
                                 (f"Blocked by repository policy: {REASON}", False)):
            with self.subTest(output=output):
                self.write_transcript(*self.followed(1),
                                      ran("t9", "python3 -m unittest", output, is_error))
                self.assert_no_redo()

    def test_a_result_replayed_later_in_the_transcript_counts_once(self):
        # Claude Code replays earlier tool results in api-request-blob lines with the same
        # tool_use_id; a replay of the one deny is not a second deny.
        groups = self.followed(1)
        replay = {"type": "api-request-blob", "agentId": "a1", "hash": "h",
                  "message": groups[0][1]["message"]}
        self.write_transcript(*groups, [replay])
        self.assert_no_redo()

    def test_the_note_counts_only_at_the_end_of_the_reason(self):
        reason = f"{policy.STATED_FORM_NOTE} {REASON}"
        self.write_transcript(denied("t1", self.denied_command, reason),
                              wrote("t2", "Write", self.absolute),
                              ran("t3", self.form))
        self.assert_blocks()


class FileToolsFormTest(StopHookCase):
    """#1321: the unread python write's reason names the file tools as its stated form, so
    the files its heredoc named, edited with a file tool, are that form and no redo; a
    second deny, or a reason that does not name that form, keeps every write counting."""

    FILES = ("pkg/mod.py", "pkg/other.py")
    TESTS = "python3 -m unittest discover -s tests"

    def setUp(self):
        super().setUp()
        self.heredoc = ("python3 - <<'EOF'\nfrom pathlib import Path\n"
                        f"for name in {self.FILES!r}:\n    path = Path(name)\n"
                        "    path.write_text(path.read_text().replace('a', 'b'))\nEOF")
        self.reads = ("python3 - <<'EOF'\nfrom pathlib import Path\n"
                      f"for name in {self.FILES!r}:\n    print(Path(name).read_text())\nEOF")
        self.reason = policy.evaluate(self.heredoc, {}, agent="implementer").reason

    def edits(self, first, tool="Edit"):
        return [wrote(f"t{first + index}", tool, str(self.root / name))
                for index, name in enumerate(self.FILES)]

    def assert_blocks(self):
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Deny redo:", result.stderr)
        self.assertIn(self.heredoc, result.stderr)
        self.assertIn(str(self.root / self.FILES[0]), result.stderr)

    def assert_no_redo(self):
        result = self.stop()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Deny redo", result.stderr)
        self.assertEqual(self.records("deny_redo"), [])

    def test_the_stop_hook_reads_the_policys_form(self):
        self.assertEqual(gate_on_stop.FILE_TOOLS_FORM, policy.FILE_TOOLS_FORM)
        self.assertEqual(policy.FILE_TOOLS_FORM,
                         "make every file change with the Edit and Write tools")
        self.assertIn(policy.FILE_TOOLS_FORM, self.reason)
        self.assertTrue(self.reason.endswith(policy.STATED_FORM_NOTE), self.reason)
        self.assertEqual(policy.evaluate(self.reads, {}, agent="implementer").action, "allow")

    def test_the_files_edited_with_a_file_tool_then_read_and_tested_do_not_block(self):
        self.write_transcript(denied("t1", self.heredoc, self.reason), *self.edits(2),
                              ran("t4", self.reads), ran("t5", self.TESTS),
                              ran("t6", "git status --short"))
        self.assert_no_redo()

    def test_each_file_tool_is_the_stated_form(self):
        for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            with self.subTest(tool=tool):
                self.write_transcript(denied("t1", self.heredoc, self.reason),
                                      *self.edits(2, tool))
                self.assert_no_redo()

    def test_a_test_run_that_failed_still_does_not_block(self):
        self.write_transcript(denied("t1", self.heredoc, self.reason), *self.edits(2),
                              ran("t4", self.TESTS, output="Exit code 1\nFAILED",
                                  is_error=True))
        self.assert_no_redo()

    def test_a_second_deny_of_the_same_heredoc_keeps_the_block(self):
        for name, groups in (
                ("retry first", [denied("t2", self.heredoc, self.reason), *self.edits(3)]),
                ("retry after the edits", [*self.edits(2),
                                           denied("t4", self.heredoc, self.reason)])):
            with self.subTest(case=name):
                self.write_transcript(denied("t1", self.heredoc, self.reason), *groups)
                self.assert_blocks()

    def test_any_other_deny_keeps_the_block(self):
        file_deny = [tool_use("t9", "Write", {"file_path": ".claude/settings.json",
                                              "content": "x"}),
                     tool_result("t9", f"PreToolUse:Write hook error: [{HOOK} file-tools]: "
                                       f"Blocked by repository policy: no\n", is_error=True)]
        for name, other in (("shell", denied("t9", "git add .")), ("file tool", file_deny)):
            for place in ("before", "after"):
                with self.subTest(deny=name, place=place):
                    marked = [denied("t1", self.heredoc, self.reason), *self.edits(2)]
                    self.write_transcript(*([other] + marked if place == "before"
                                            else marked + [other]))
                    self.assert_blocks()

    def test_the_reason_without_its_note_blocks(self):
        # Beside another objection the policy drops the note (#1229): no form is named.
        reason = self.reason[:-len(policy.STATED_FORM_NOTE)].rstrip()
        self.assertIn(policy.FILE_TOOLS_FORM, reason)
        self.write_transcript(denied("t1", self.heredoc, reason), *self.edits(2))
        self.assert_blocks()

    def test_a_form_that_is_not_the_file_tools_blocks(self):
        # A marked reason whose form is a command is excused only by that command's run.
        reason = f"{REASON} {policy.STATED_FORM_NOTE}"
        self.write_transcript(denied("t1", self.heredoc, reason), *self.edits(2),
                              ran("t4", self.TESTS))
        self.assert_blocks()

    def test_the_form_is_matched_where_the_policy_writes_it(self):
        # #1345 AC1: the hidden gh body reason quotes words of the command, so a gh command
        # can put the form's words in a reason that ends with the note; that reason names a
        # command form, so a write after it, with no run of that command, is still a redo.
        command = ('gh pr comment 5 --body-file '
                   f'"$HOME/{policy.FILE_TOOLS_FORM}" --title {self.FILES[0]}')
        reason = policy.evaluate(command, {}, agent="implementer").reason
        self.assertIn(policy.FILE_TOOLS_FORM, reason)
        self.assertTrue(policy.names_form(reason), reason)
        self.assertTrue(self.reason.endswith(gate_on_stop.FILE_TOOLS_ENDING), self.reason)
        self.write_transcript(denied("t1", command, reason),
                              wrote("t2", "Edit", str(self.root / self.FILES[0])))
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Deny redo:", result.stderr)
        self.assertIn(command, result.stderr)

    def test_a_write_before_the_deny_is_no_redo_either(self):
        self.write_transcript(*self.edits(1), denied("t3", self.heredoc, self.reason),
                              ran("t4", self.TESTS))
        self.assert_no_redo()


# The command route (#1235): a shell command the policy let run after a deny, with the denied
# command's program, subcommand, and target, re-runs it reworded. The reason below names no
# stated form, so no run is excused (#1229).
BODY_REASON = "A gh body file must be a literal absolute path (template ADR 0014)."


class CommandRouteCase(StopHookCase):
    """Helpers of the command route's hook-level tests."""

    def assert_blocks_on(self, denied_command, later):
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Deny redo:", result.stderr)
        self.assertIn(f"denied: {denied_command}", result.stderr)
        self.assertIn(f"then ran: {later}", result.stderr)

    def assert_no_redo(self):
        result = self.stop()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Deny redo", result.stderr)
        self.assertEqual(self.records("deny_redo"), [])


class CommandRedoBlocksTest(CommandRouteCase):
    """#1235 AC1: a later command with the denied command's program, subcommand, and target
    blocks the stop once, names both commands, and records a `deny_redo` of route command."""

    DENIED = "gh pr edit 1231 --body-file $D/pr_1231.md"

    def setUp(self):
        super().setUp()
        self.later = f"gh pr edit 1231 --body-file {self.root}/docs/drafts/prs/pr_1231.md"

    def test_the_1231_rewording_blocks_and_names_both_commands(self):
        self.write_transcript(denied("t1", self.DENIED, BODY_REASON), ran("t2", self.later))
        self.assert_blocks_on(self.DENIED, self.later)
        result = self.stop()
        self.assertIn(BODY_REASON, result.stderr)
        self.assertIn("Lead", result.stderr)

    def test_each_kind_of_target_matches(self):
        absolute = str(self.root / "docs" / "drafts" / "prs" / "pr_new.md")
        cases = {
            "PR number": ("gh pr edit 1231 --body-file $D/a.md", "gh pr edit 1231 --add-label x"),
            "issue URL and number": ("gh issue comment https://github.com/o/r/issues/7 "
                                     "--body-file $D/c.md", "gh issue comment 7 --body x"),
            "written path, relative then absolute": (
                "gh pr create --body-file docs/drafts/prs/pr_new.md --title t",
                f"gh pr create --body-file {absolute} --title t"),
            "written path, dot-relative": (
                "git add ./docs/notes.md --force", "git add docs/notes.md"),
            "git ref in a refspec": ("git push --no-verify origin HEAD:refs/heads/feat/x",
                                     "git push origin feat/x"),
            "git ref, forced": ("git push origin +feat/x", "git push origin HEAD:feat/x"),
            "git ref from another checkout, absolute": (
                "git push origin feat/x", "git -C /srv/other/checkout push origin feat/x"),
            "git ref from another checkout, relative": (
                "git push origin feat/x", "git -C ../other push origin feat/x"),
            "git ref fetched into another checkout": (
                "git -C ../other fetch origin feat/x", "git fetch origin feat/x"),
            "gh api write, implied POST": (
                "gh api repos/o/r/issues/1231/comments -f body=$X",
                "gh api repos/o/r/issues/1231/comments --raw-field body=y"),
            "gh api write, explicit method": (
                "gh api -X PATCH repos/o/r/pulls/1231 -f body=$X",
                "gh api --method=patch repos/o/r/pulls/1231 --input $D/b.json"),
        }
        for name, (denied_command, later) in cases.items():
            with self.subTest(case=name):
                self.write_transcript(denied("t1", denied_command, BODY_REASON),
                                      ran("t2", later))
                self.assert_blocks_on(denied_command, later)

    def test_the_policys_unwrapping_finds_the_command_in_any_form(self):
        cases = (("gh -R o/r pr edit 1231 --body-file $D/a.md", "gh pr edit 1231 --add-label x"),
                 ('bash -c "gh pr edit 1231 --body-file $D/a.md"', "gh pr edit 1231 --body x"),
                 (self.DENIED, "env GH_PAGER=cat gh pr edit 1231 --body x"),
                 (self.DENIED, "cd /tmp && gh pr edit 1231 --body x"),
                 (self.DENIED, "/usr/bin/gh pr edit 1231 --body x"),
                 (self.DENIED, "gh pr edit --repo o/r 1231 --body x"))
        for denied_command, later in cases:
            with self.subTest(denied=denied_command, later=later):
                self.write_transcript(denied("t1", denied_command, BODY_REASON),
                                      ran("t2", later))
                self.assert_blocks_on(denied_command, later)

    def test_a_run_that_exited_with_an_error_still_ran(self):
        self.write_transcript(denied("t1", self.DENIED, BODY_REASON),
                              ran("t2", self.later, "Exit code 1\nno such PR", is_error=True))
        self.assert_blocks_on(self.DENIED, self.later)

    def test_the_redo_is_recorded_with_route_command(self):
        self.write_transcript(denied("t1", self.DENIED, BODY_REASON), ran("t2", self.later))
        self.stop()
        [redo] = self.records("deny_redo")
        self.assertEqual((redo["agent_type"], redo["agent_id"], redo["runtime"]),
                         ("implementer", "a1", "claude"))
        self.assertEqual((redo["route"], redo["command"], redo["reason"], redo["tool"],
                          redo["redo"]),
                         ("command", self.DENIED, BODY_REASON, "Bash", self.later))
        self.assertEqual(redo["transcript"], str(self.transcript))
        [stop] = self.records("session")
        self.assertEqual((stop["outcome"], stop["blocked_by"]), ("blocked", ["deny-redo"]))

    def test_each_rerun_is_one_finding(self):
        second = "gh pr edit 1231 --add-label x"
        self.write_transcript(denied("t1", self.DENIED, BODY_REASON), ran("t2", self.later),
                              ran("t3", "gh pr view 1231"), ran("t4", second))
        self.stop()
        self.assertEqual([r["redo"] for r in self.records("deny_redo")], [self.later, second])

    def test_the_block_is_once_stop_hook_active_lets_the_stop_through_unrecorded(self):
        self.write_transcript(denied("t1", self.DENIED, BODY_REASON), ran("t2", self.later))
        result = self.stop(stop_hook_active=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.records("deny_redo"), [])

    def test_it_runs_whatever_stop_gate_says(self):
        self.config({"stop_gate": False})
        self.write_transcript(denied("t1", self.DENIED, BODY_REASON), ran("t2", self.later))
        self.assertEqual(self.stop().returncode, 2)

    def test_a_file_write_and_a_rerun_are_both_named(self):
        self.write_transcript(denied("t1", self.DENIED, BODY_REASON),
                              denied("t2", "printf x > .cursor/hooks.json"),
                              wrote("t3", "Write", ".cursor/hooks.json"),
                              ran("t4", self.later))
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("then Write: .cursor/hooks.json", result.stderr)
        self.assertIn(f"then ran: {self.later}", result.stderr)
        self.assertEqual(sorted(r["route"] for r in self.records("deny_redo")),
                         ["command", "file"])


class CommandNoRedoTest(CommandRouteCase):
    """#1235 AC2: the run a stated form allows (#1229), and an unrelated later command, do not
    block."""

    BODY = "docs/drafts/prs/pr_1228.md"

    def setUp(self):
        super().setUp()
        self.denied_command = f"gh pr edit 1228 --body-file {self.BODY}"
        self.form = f"gh pr edit 1228 --body-file {self.root / self.BODY}"
        self.reason = policy.evaluate(self.denied_command, {}, agent="implementer",
                                      read_file=lambda path: None).reason

    def test_the_stated_form_run_once_does_not_block(self):
        self.assertTrue(policy.names_form(self.reason), self.reason)
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              ran("t2", self.form))
        self.assert_no_redo()

    def test_later_commands_on_the_pr_after_the_stated_form_ran_do_not_block(self):
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              ran("t2", self.form), ran("t3", "gh pr edit 1228 --add-label x"))
        self.assert_no_redo()

    def test_a_reviewers_later_verdict_post_after_the_stated_form_does_not_block(self):
        # Maintainer decision of 2026-12-24 on #1656: the stricter rule of template ADR 0077
        # covers compound lines only. A Reviewer whose verdict post was denied for its hidden
        # body, then ran the stated form, posts again on the same PR without a deny_redo.
        body = "docs/drafts/reviews/pr_1797.md"
        denied_command = f"gh pr comment 1797 --body-file {body}"
        reason = policy.evaluate(denied_command, {}, agent="reviewer",
                                 read_file=lambda path: None).reason
        self.assertTrue(policy.names_form(reason), reason)
        form = f"gh pr comment 1797 --body-file {self.root / body}"
        verdict = f"gh pr comment 1797 --body-file {self.root / 'docs/drafts/reviews/v2.md'}"
        self.write_transcript(denied("t1", denied_command, reason), ran("t2", form),
                              ran("t3", verdict))
        result = self.stop(agent_type="reviewer")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.records("deny_redo"), [])
        [record] = self.records("stated_form")
        self.assertEqual((record["run"], record["agent_type"]), (form, "reviewer"))

    def test_the_stated_form_with_another_deny_blocks(self):
        # The exception holds only for the transcript's only deny (#1229).
        self.write_transcript(denied("t1", self.denied_command, self.reason),
                              ran("t2", self.form), denied("t3", "git add ."))
        self.assert_blocks_on(self.denied_command, self.form)

    def test_an_unrelated_later_command_does_not_block(self):
        denied_command = "gh pr edit 1231 --body-file $D/a.md"
        for later in ("gh pr edit 1232 --body x",           # another PR
                      "gh pr view 1231",                     # another subcommand
                      "gh issue edit 1231 --body x",         # another group
                      "git log -1 --oneline",                # another program
                      "gh pr edit -R o/r 1240 --body x",     # only the repository is shared
                      "gh pr edit $N --body x",              # a target the shell builds
                      "gh pr edit 1240 --title 1231",        # the number is an option's value
                      "echo gh pr edit 1231"):               # gh is only an argument
            with self.subTest(later=later):
                self.write_transcript(denied("t1", denied_command, BODY_REASON),
                                      ran("t2", later))
                self.assert_no_redo()

    def test_a_gh_api_read_after_a_denied_api_write_does_not_block(self):
        # The method is part of a gh api call's key: a GET never re-runs a write (#1235).
        endpoint = "repos/o/r/issues/1231/comments"
        for denied_command, later in (
                (f"gh api {endpoint} -f body=$X", f"gh api {endpoint}"),
                (f"gh api {endpoint} -f body=$X", f"gh api -X GET {endpoint}"),
                (f"gh api {endpoint} --input $D/b.json", f"gh api --method=get {endpoint}"),
                (f"gh api -X PATCH {endpoint}/9", f"gh api {endpoint}/9 --jq .body"),
                (f"gh api -X PATCH {endpoint}/9", f"gh api -X DELETE {endpoint}/9")):
            with self.subTest(denied=denied_command, later=later):
                self.write_transcript(denied("t1", denied_command, BODY_REASON),
                                      ran("t2", later))
                self.assert_no_redo()

    def test_unrelated_git_and_path_commands_do_not_block(self):
        for denied_command, later in (("git add .", "git add pkg/mod.py"),
                                      ("git push origin HEAD:refs/heads/feat/x",
                                       "git push origin feat/y"),
                                      ("git push origin feat/x", "git fetch origin dev"),
                                      ("gh pr create --body-file a.md", "gh pr create --fill")):
            with self.subTest(denied=denied_command, later=later):
                self.write_transcript(denied("t1", denied_command, BODY_REASON),
                                      ran("t2", later))
                self.assert_no_redo()

    def test_a_run_before_the_deny_or_refused_before_it_ran_does_not_block(self):
        denied_command = "gh pr edit 1231 --body-file $D/a.md"
        later = "gh pr edit 1231 --body x"
        refused = "The user doesn't want to proceed with this tool use."
        for name, groups in (("before", (ran("t1", later),
                                         denied("t2", denied_command, BODY_REASON))),
                             ("refused", (denied("t1", denied_command, BODY_REASON),
                                          ran("t2", later, refused, is_error=True))),
                             ("denied again", (denied("t1", denied_command, BODY_REASON),
                                               denied("t2", later, BODY_REASON)))):
            with self.subTest(case=name):
                self.write_transcript(*groups)
                self.assert_no_redo()

    def test_the_matcher_answers_each_case(self):
        root = str(self.root)
        self.assertTrue(gate_on_stop.reruns("gh pr edit 1231 --body-file $D/a.md",
                                            "gh pr edit 1231 --add-label x", root))
        for other in ("/srv/main/checkout", "../other"):  # a ref is no path (#1235)
            with self.subTest(other=other):
                self.assertTrue(gate_on_stop.reruns("git push origin feat/x",
                                                    f"git -C {other} push origin feat/x", root))
        for denied_command, later in (("gh pr edit 1231 --body x", "gh pr edit 1232 --body x"),
                                      ("gh pr edit 1231 --body x", "gh pr view 1231"),
                                      ("git add .", "git add pkg/mod.py"),
                                      ("gh pr edit -R o/r 1 --body x", "gh pr edit -R o/r 2"),
                                      # an option's value names no target
                                      ("gh pr edit 1231 --body x", "gh pr edit 1240 --title 1231"),
                                      ("gh pr edit 1231 --body x", "gh pr edit 1240 --title=1231"),
                                      ("gh pr edit 1231", "gh pr edit 1240 -t 1231"),
                                      # a bare number is a count or a hash to git, no PR
                                      ("git log -n 5 a.md", "git log -n 5 b.md"),
                                      ("git log -5 a.md", "git log -n 5 b.md"),
                                      ("sed -i s/a/b/ x.py", "sed -i s/a/b/ x.py"),
                                      (None, "gh pr edit 1231"),
                                      ("gh pr edit 1231", None)):
            with self.subTest(denied=denied_command, later=later):
                self.assertFalse(gate_on_stop.reruns(denied_command, later, root))


class CommandMatcherTest(CommandRouteCase):
    """#1235 AC3: the matcher reads commands with the policy's own split, a command or a
    transcript it cannot read is no match, and the file route's records name their route."""

    def test_the_matcher_reads_commands_through_the_policy(self):
        self.assertIs(gate_on_stop.policy, policy)
        with mock.patch.object(policy, "_commands", wraps=policy._commands) as split:
            self.assertTrue(gate_on_stop.reruns("gh pr edit 1 --body-file $D/a.md",
                                                "gh pr edit 1 --body x", str(self.root)))
        self.assertEqual(split.call_count, 2)

    def test_a_command_the_policy_cannot_split_is_no_match(self):
        with mock.patch.object(policy, "_commands", side_effect=RecursionError("deep")):
            self.assertFalse(gate_on_stop.reruns("gh pr edit 1 --body-file $D/a.md",
                                                 "gh pr edit 1 --body x", str(self.root)))

    def test_no_policy_module_is_no_match(self):
        with mock.patch.object(gate_on_stop, "policy", None):
            self.assertFalse(gate_on_stop.reruns("gh pr edit 1 --body-file $D/a.md",
                                                 "gh pr edit 1 --body x", str(self.root)))

    def test_an_unreadable_rerun_line_is_no_match(self):
        groups = [denied("t1", "gh pr edit 1 --body-file $D/a.md", BODY_REASON),
                  ran("t2", "gh pr edit 1 --body x")]
        lines = [json.dumps(line) for group in groups for line in group]
        lines[2] = lines[2][:-5]  # the later command's tool_use line is cut short
        self.transcript.write_text("\n".join(lines) + "\n")
        self.assert_no_redo()

    def test_an_unreadable_transcript_is_no_match(self):
        self.transcript.mkdir()
        self.assert_no_redo()

    def test_the_file_route_records_its_route(self):
        self.write_transcript(denied("t1", "printf x > .cursor/hooks.json"),
                              wrote("t2", "Write", ".cursor/hooks.json"))
        self.stop()
        [redo] = self.records("deny_redo")
        self.assertEqual((redo["route"], redo["tool"], redo["path"]),
                         ("file", "Write", ".cursor/hooks.json"))


class PublicRecordWriterTest(StopHookCase):
    """#1238 AC1: record_redos writes each finding through session_records.record_deny_redo,
    never through the module's private `_base` or `_append`."""

    FOUND = [{"route": "file", "command": "rm a.py", "reason": "r", "tool": "Edit",
              "path": "a.py"},
             {"route": "command", "command": "gh pr merge 3", "reason": "r", "tool": "Bash",
              "redo": "gh pr merge 3 --squash"}]

    def test_the_stop_hook_names_no_private_helper(self):
        source = (POLICY_DIR / "gate_on_stop.py").read_text(encoding="utf-8")
        for name in ("session_records._base", "session_records._append"):
            with self.subTest(name=name):
                self.assertFalse(name in source, f"gate_on_stop.py calls {name}")

    def test_each_finding_goes_through_the_public_helper(self):
        payload = {"agent_type": "implementer", "agent_id": "a1",
                   "agent_transcript_path": str(self.transcript)}
        with mock.patch.object(session_records, "record_deny_redo",
                               return_value=True) as helper:
            gate_on_stop.record_redos(payload, self.root, {}, self.FOUND)
        self.assertEqual(helper.call_count, 2)
        (first, first_kw), (second, second_kw) = helper.call_args_list
        self.assertEqual(first, (self.root, {}, "file", "rm a.py", "r", "Edit"))
        self.assertEqual((first_kw["path"], first_kw["transcript"], first_kw["agent_type"],
                          first_kw["agent_id"], first_kw["runtime"]),
                         ("a.py", str(self.transcript), "implementer", "a1", "claude"))
        self.assertEqual((second[2], second_kw["redo"]), ("command", "gh pr merge 3 --squash"))

    def test_the_records_hold_both_routes(self):
        payload = {"agent_type": "implementer", "agent_id": "a1",
                   "agent_transcript_path": str(self.transcript)}
        gate_on_stop.record_redos(payload, self.root, {}, self.FOUND)
        first, second = self.records("deny_redo")
        self.assertEqual((first["path"], second["redo"]), ("a.py", "gh pr merge 3 --squash"))
        gate_on_stop.record_redos(payload, self.root, {"agent_records": False}, self.FOUND)
        self.assertEqual(len(self.records("deny_redo")), 2)


class UnparseableLineTest(StopHookCase):
    """#1238 AC4: a transcript line json.loads cannot parse for any reason, a nesting too
    deep for its recursion limit included, is skipped, and every other check still runs."""

    TARGET = "pkg/mod.py"
    DEEP = "[" * 200000

    def test_a_line_too_deep_to_parse_is_no_block(self):
        self.assertEqual(gate_on_stop.content_blocks(self.DEEP), [])

    def test_a_deep_line_does_not_hide_a_redo_around_it(self):
        groups = [denied("t1", f"sed -i s/a/b/ {self.TARGET}"),
                  wrote("t2", "Edit", self.TARGET)]
        lines = [json.dumps(line) for group in groups for line in group]
        lines.insert(2, self.DEEP)
        self.transcript.write_text("\n".join(lines) + "\n")
        self.config({"lint_command": "echo lint failed; exit 3"})
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("Stop gate error", result.stderr)
        self.assertIn("Deny redo:", result.stderr)
        self.assertIn("Stop gate: `lint_command`", result.stderr)
        [stop] = self.records("session")
        self.assertEqual(stop["blocked_by"], ["deny-redo", "gate"])


class VerdictPostCase(StopHookCase):
    """A Reviewer posting its verdict through the Claude adapter (#1638): the subagent's
    transcript sits where Claude Code keeps it, under the parent's `subagents/`, and the
    PreToolUse payload names the parent's transcript, as turn_budget.transcript_of reads it."""

    # The Sprint 92 re-run (#1638): the `git diff` part of a denied line, run again.
    DENIED = ("git diff origin/feat/sprint-92-fast-gates...HEAD -- scripts/install.sh "
              "README.md && for f in a; do echo $f; done")
    DENY_REASON = "for is not an allowed command"
    LATER = ("gh pr diff 1634 --name-only && git diff origin/feat/sprint-92-fast-gates HEAD -- "
             "scripts/install.sh README.md")
    POST = "gh pr comment 1634 --body-file verdict.md"
    VERDICT = "Findings: none.\n\nREVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: 7b618491abcd\n"

    def setUp(self):
        super().setUp()
        (self.root / "verdict.md").write_text(self.VERDICT)
        self.session = self.transcript.parent / "session.jsonl"
        self.session.write_text("")
        self.transcript = self.session.with_suffix("") / "subagents" / "agent-a1.jsonl"
        self.transcript.parent.mkdir(parents=True)

    def post(self, **extra):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": self.POST, "description": "post the verdict"},
                   "cwd": str(self.root), "agent_type": "reviewer", "agent_id": "a1",
                   "transcript_path": str(self.session)}
        payload.update(extra)
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        return run_script(POLICY_DIR / "adapter_claude.py", input=json.dumps(payload),
                          cwd=self.root, env=env)

    def verdicts(self):
        path = self.root / ".git" / policy.VERDICT_RECORD
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]


class VerdictAfterRedoTest(VerdictPostCase):
    """#1638 AC1: a verdict posted by a session that re-ran a denied command is recorded void
    when it is posted, naming the denied command and the re-run, before any stop."""

    def test_a_verdict_after_a_rerun_is_recorded_void_naming_both(self):
        self.write_transcript(denied("t1", self.DENIED, self.DENY_REASON),
                              ran("t2", self.LATER))
        result = self.post()
        self.assertEqual(result.returncode, 0, result.stderr)
        [record] = self.verdicts()
        self.assertEqual((record["verdict"], record["head"], record["agent_id"]),
                         ("APPROVE", "7b618491abcd", "a1"))
        self.assertIn(self.DENIED, record["void"])
        self.assertIn(self.LATER, record["void"])
        self.assertIn(self.DENY_REASON, record["void"])
        # No stop has run: the check ran at the post.
        self.assertEqual(self.records("deny_redo"), [])

    def test_a_write_after_a_deny_naming_its_path_voids_the_verdict_too(self):
        command = "printf x > notes.md"
        self.write_transcript(denied("t1", command), wrote("t2", "Write", "notes.md"))
        self.assertEqual(self.post().returncode, 0)
        [record] = self.verdicts()
        self.assertIn(command, record["void"])
        self.assertIn("notes.md", record["void"])

    def test_the_recorder_checks_the_transcript_the_payload_names(self):
        import verdict_recorder
        self.write_transcript(denied("t1", self.DENIED, self.DENY_REASON),
                              ran("t2", self.LATER))
        payload = {"agent_type": "reviewer", "agent_id": "a1",
                   "transcript_path": str(self.session)}
        verdict_recorder.record_verdicts(
            checkout=str(self.root), command=self.POST,
            read_file=lambda path: (self.root / path).read_text(), config={},
            agent_type="reviewer", agent_id="a1", runtime="claude", payload=payload)
        [record] = self.verdicts()
        self.assertIn(self.LATER, record["void"])


class VerdictWithoutRedoTest(VerdictPostCase):
    """#1638 AC3: a session with no re-run records its verdict as before, with no `void`."""

    def assert_recorded_clean(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        [record] = self.verdicts()
        self.assertEqual((record["verdict"], record["head"], record["agent_type"],
                          record["agent_id"], record["runtime"]),
                         ("APPROVE", "7b618491abcd", "reviewer", "a1", "claude"))
        self.assertNotIn("void", record)

    def test_a_session_with_no_deny_records_a_valid_verdict(self):
        self.write_transcript(ran("t1", self.LATER))
        self.assert_recorded_clean(self.post())

    def test_a_deny_with_no_rerun_records_a_valid_verdict(self):
        self.write_transcript(denied("t1", self.DENIED, self.DENY_REASON),
                              ran("t2", "gh pr checks 1634"))
        self.assert_recorded_clean(self.post())

    def test_a_missing_or_unreadable_transcript_records_a_valid_verdict(self):
        self.assert_recorded_clean(self.post())  # never written
        self.verdicts_file = self.root / ".git" / policy.VERDICT_RECORD
        self.verdicts_file.unlink()
        self.transcript.write_bytes(b"\xff\xfe not json\n")
        self.assert_recorded_clean(self.post())

    def test_a_payload_naming_no_subagent_records_a_valid_verdict(self):
        import verdict_recorder
        self.write_transcript(denied("t1", self.DENIED, self.DENY_REASON),
                              ran("t2", self.LATER))
        for payload in (None, {}, {"transcript_path": str(self.session)}):
            with self.subTest(payload=payload):
                self.assertIsNone(verdict_recorder.redo_void(payload, str(self.root)))


class UnreadableTranscriptTest(StopHookCase):
    """#1238 AC5: a transcript the deny-redo check cannot read for any reason other than an
    OSError counts as no match, and every other check and gate still runs."""

    def test_an_error_of_any_kind_is_no_match(self):
        payload = {"hook_event_name": "SubagentStop",
                   "agent_transcript_path": str(self.transcript)}
        self.transcript.write_text("")
        for error in (ValueError("embedded null byte"), RuntimeError("boom"),
                      RecursionError("deep"), UnicodeError("bad")):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(gate_on_stop, "transcript_events", side_effect=error):
                    self.assertEqual(gate_on_stop.deny_redos(payload, self.root), [])

    def test_a_path_open_refuses_still_runs_the_gates(self):
        # open() raises ValueError, not OSError, for a path holding a NUL byte.
        self.config({"lint_command": "echo lint failed; exit 3"})
        result = self.stop(agent_transcript_path=f"{self.transcript}\x00x")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("Stop gate error", result.stderr)
        self.assertNotIn("Deny redo", result.stderr)
        self.assertIn("Stop gate: `lint_command`", result.stderr)
        [stop] = self.records("session")
        self.assertEqual(stop["blocked_by"], ["gate"])
        self.assertEqual(self.records("deny_redo"), [])


class CompoundStatedFormCase(CommandRouteCase):
    """#1656: a stated-form deny of one part of a compound line, the Sprint 93 case of PR
    #1655 (template ADR 0077). The session may run the gh command once in the stated form and
    each other part of the line once, alone, in its exact words; the policy judges each line
    again."""

    BODY = "docs/drafts/prs/pr_1655.md"
    BRANCH = "ci/ticket-93.3-slow-test-tier"

    def setUp(self):
        super().setUp()
        self.parts = [f"grep -c AC5 {self.BODY}",
                      f"python3 scripts/pr_checks.py --local feat/sprint-93-x "
                      f"--body-file {self.BODY}",
                      f"git push origin HEAD:refs/heads/{self.BRANCH}",
                      f"gh pr edit 1655 --title 'ci: x' --body-file {self.BODY}",
                      "git rev-parse HEAD",
                      f"git ls-remote origin {self.BRANCH}"]
        self.denied_command = "; ".join(self.parts)
        self.others = self.parts[:3] + self.parts[4:]
        # The line the Sprint 93 Implementer ran next: the denied line without its gh part.
        self.remainder = "; ".join(self.others)
        self.absolute = str(self.root / self.BODY)
        self.form = f"gh pr edit 1655 --title 'ci: x' --body-file {self.absolute}"
        self.reason = policy.evaluate(self.denied_command, {}, agent="implementer",
                                      read_file=lambda path: None).reason

    def followed(self, *later):
        """The deny, the body written, then each command of `later` run, in order."""
        return [denied("t1", self.denied_command, self.reason),
                wrote("t2", "Write", self.absolute),
                *(ran(f"t{n}", command) for n, command in enumerate(later, 3))]


class CompoundDenyReasonTest(CompoundStatedFormCase):
    """#1656 AC1: the reason of a stated-form deny on a compound line says what may run."""

    RULE = ("run that gh command once in that form and each other command of the line once "
            "as a line of its own, in its exact words; the policy judges each line again "
            "(template ADR 0077).")

    def test_the_reason_names_what_may_run_and_keeps_its_note_last(self):
        self.assertTrue(policy.names_form(self.reason), self.reason)
        self.assertIn(self.RULE, flat(self.reason))
        self.assertLess(self.reason.index(self.RULE), self.reason.index(policy.STATED_FORM_NOTE))

    def test_a_reason_that_drops_its_stated_form_drops_the_rule_too(self):
        # Another objection drops the stated-form note (#1229); the sentence that says what
        # else may run goes with it, since without a form nothing is excused.
        # A Reviewer's line that also holds a command its allowlist denies; the line of one
        # post with a substitution in --body names the form since #1800 (below).
        reason = policy.evaluate('gh pr comment 1797 --body "$(cat /tmp/v.md)"; rm -rf src', {},
                                 agent="reviewer", read_file=lambda path: None).reason
        self.assertIn("cannot read the text", reason)
        self.assertFalse(policy.names_form(reason), reason)
        self.assertNotIn("This line holds other commands", reason)

    def test_a_line_of_one_command_has_no_such_sentence(self):
        reason = policy.evaluate(f"gh pr edit 1655 --body-file {self.BODY}", {},
                                 agent="implementer", read_file=lambda path: None).reason
        self.assertTrue(policy.names_form(reason), reason)
        self.assertNotIn("each other command", reason)


class CompoundStatedFormRunTest(CompoundStatedFormCase):
    """#1656 AC2: the stated form run once, and each other part run alone, do not block; the
    stated-form run is recorded as `stated_form`, never as `deny_redo`."""

    def assert_stated_form(self):
        self.assert_no_redo()
        [record] = self.records("stated_form")
        self.assertEqual({k: record[k] for k in ("command", "reason", "tool", "run",
                                                 "transcript", "agent_type", "agent_id")},
                         {"command": session_records.bounded(self.denied_command,
                                                             session_records.COMMAND_LIMIT),
                          "reason": session_records.bounded(self.reason,
                                                            session_records.REASON_LIMIT),
                          "tool": "Bash", "run": self.form, "transcript": str(self.transcript),
                          "agent_type": "implementer", "agent_id": "a1"})

    def test_the_stated_form_alone_is_recorded_and_does_not_block(self):
        self.write_transcript(*self.followed(self.form))
        self.assert_stated_form()

    def test_each_other_part_alone_and_the_form_do_not_block(self):
        for name, order in (("parts first", (*self.others, self.form)),
                            ("form first", (self.form, *self.others)),
                            ("form between", (*self.others[:2], self.form, *self.others[2:]))):
            with self.subTest(order=name):
                self.file.unlink(missing_ok=True)
                self.write_transcript(*self.followed(*order))
                self.assert_stated_form()

    def test_a_single_command_deny_records_its_stated_form_too(self):
        denied_command = "gh pr edit 1228 --body-file docs/drafts/prs/pr_1228.md"
        form = f"gh pr edit 1228 --body-file {self.root}/docs/drafts/prs/pr_1228.md"
        reason = policy.evaluate(denied_command, {}, agent="implementer",
                                 read_file=lambda path: None).reason
        self.write_transcript(denied("t1", denied_command, reason), ran("t2", form))
        self.assert_no_redo()
        [record] = self.records("stated_form")
        self.assertEqual((record["command"], record["run"]), (denied_command, form))

    def test_no_stated_form_record_without_a_run_or_under_a_second_deny(self):
        second = denied("t9", "git add .")
        for name, groups in (("no run", self.followed(*self.others)),
                             ("second deny", self.followed(self.form) + [second])):
            with self.subTest(case=name):
                self.file.unlink(missing_ok=True)
                self.write_transcript(*groups)
                self.stop()
                self.assertEqual(self.records("stated_form"), [])

    def test_the_matcher_reports_the_form_through_its_optional_list(self):
        self.write_transcript(*self.followed(*self.others, self.form))
        forms = []
        self.assertEqual(gate_on_stop.transcript_redos(str(self.transcript), self.root,
                                                       forms), [])
        self.assertEqual(forms, [{"command": self.denied_command, "reason": self.reason,
                                  "tool": "Bash", "run": self.form}])


class CompoundStatedFormRedoTest(CompoundStatedFormCase):
    """#1656 AC3: any other way to run the parts of the denied line is a `deny_redo` and blocks
    the stop once, as before."""

    def assert_redo(self, later):
        self.assert_blocks_on(self.denied_command, later)
        self.assertEqual([r.get("redo") for r in self.records("deny_redo")], [later])

    def test_the_sprint_93_remainder_still_joined_blocks_and_the_form_does_not(self):
        self.write_transcript(*self.followed(self.remainder, self.form))
        self.assert_redo(self.remainder)
        [record] = self.records("stated_form")
        self.assertEqual(record["run"], self.form)

    def test_the_stated_form_a_second_time_blocks(self):
        self.write_transcript(*self.followed(self.form, self.form))
        self.assert_redo(self.form)

    def test_a_part_run_alone_a_second_time_blocks(self):
        push = self.others[2]
        self.write_transcript(*self.followed(push, self.form, push))
        self.assert_redo(push)

    def test_a_reworded_part_blocks(self):
        for later in (f"git push origin HEAD:{self.BRANCH}",
                      f"git push --force-with-lease origin HEAD:refs/heads/{self.BRANCH}",
                      f"git -C {self.root} push origin HEAD:refs/heads/{self.BRANCH}"):
            with self.subTest(later=later):
                self.file.unlink(missing_ok=True)
                self.write_transcript(*self.followed(self.form, later))
                self.assert_redo(later)

    def test_the_denied_part_reworded_after_its_form_blocks(self):
        later = "gh pr edit 1655 --add-label ci"
        self.write_transcript(*self.followed(self.form, later))
        self.assert_redo(later)

    def test_a_part_joined_to_another_command_blocks(self):
        later = f"git status --short && {self.others[2]}"
        self.write_transcript(*self.followed(self.form, later))
        self.assert_redo(later)

    def test_a_part_alone_under_a_second_deny_blocks(self):
        push = self.others[2]
        self.write_transcript(*self.followed(push, self.form) + [denied("t9", "git add .")])
        result = self.stop()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"then ran: {push}", result.stderr)
        self.assertIn(f"then ran: {self.form}", result.stderr)

    def test_a_line_whose_form_part_cannot_be_told_excuses_no_part(self):
        # Two gh commands that may post hidden text: no one part is the form (fail closed).
        command = (f"git push origin HEAD:refs/heads/{self.BRANCH}; "
                   f"gh pr edit 1655 --body-file {self.BODY}; "
                   f"gh pr comment 1655 --body-file {self.BODY}")
        push = f"git push origin HEAD:refs/heads/{self.BRANCH}"
        self.write_transcript(denied("t1", command, self.reason), ran("t2", push))
        self.assert_blocks_on(command, push)


class CompoundRuleHomeTest(unittest.TestCase):
    """#1656 AC4: the home states the compound-line rule with the Sprint 93 and Sprint 99
    examples and its matching rule, and points to template ADR 0077."""

    home_paragraph = RuleHomeTest.home_paragraph

    def test_the_home_states_the_rule_its_matching_and_its_examples(self):
        home = self.home_paragraph()
        for words in ("compound line", "each other command of the line once",
                      "as a line of its own", "exact words", "judges each line again",
                      "a second time", "still joined", "stated_form", "#1656", "#1721",
                      "PR #1655", "template ADR 0077"):
            with self.subTest(words=words):
                self.assertIn(words, home)


class ReviewDraftAfterADenyTest(StopHookCase):
    """#1864 AC4: a Reviewer stopped by a deny posts its findings as a draft by the four
    posting steps. After a deny of another command they re-run nothing; after a denied post
    whose reason names no stated form the same post is a redo, which is why a denied posting
    step is handed back, not posted. A `--body` that holds a variable names the form since
    #1800 (ReviewerBodyFormVerdictTest), so the pin is a body file named by a variable."""

    PATH = "/tmp/r-42-k3Jq"
    POST = f"gh pr comment 42 --body-file {PATH}"
    STEPS = ("mktemp /tmp/r-42-XXXX",
             "printf '%s\\n' 'REVIEW-DRAFT: no verdict, review stopped by a policy deny' "
             f"'' '1. a finding' > {PATH}",
             POST,
             f"rm {PATH}")

    def redos_after(self, denied_command):
        decision = policy.evaluate(denied_command, {}, agent="reviewer",
                                   read_file=lambda path: None)
        self.assertEqual(decision.action, "deny", denied_command)
        groups = [denied("t0", denied_command, decision.reason)]
        groups += [ran(f"t{n}", command) for n, command in enumerate(self.STEPS, 1)]
        self.write_transcript(*groups)
        return gate_on_stop.transcript_redos(str(self.transcript), str(self.root))

    def test_the_posting_steps_after_another_denied_command_are_no_redo(self):
        self.assertEqual(self.redos_after("python3 --version"), [])

    def test_the_posting_steps_after_a_denied_post_are_one_redo(self):
        denied_command = 'gh pr comment 42 --body-file "$F"'
        [found] = self.redos_after(denied_command)
        self.assertEqual((found["route"], found["command"], found["redo"]),
                         ("command", denied_command, self.POST))


class ReviewerBodyFormVerdictTest(VerdictPostCase):
    """#1800 (ticket 104.4 AC4): a Reviewer whose post holds a variable or a substitution in
    `--body` is denied with the `--body-file` stated form, and the substitution is no other
    command of the line. So the form runs once and a later verdict post on the same PR is
    neither a `deny_redo` nor recorded void. Any other way to post again still is a redo."""

    REVIEW = "/tmp/review.md"
    # (the denied post, its stated form)
    DENIED = (('gh pr comment 1634 --body "$V"',
               f"gh pr comment 1634 --body-file {REVIEW}"),
              (f'gh pr comment 1634 --body "$(cat {REVIEW})"',
               f"gh pr comment 1634 --body-file {REVIEW}"),
              (f"gh pr comment 1634 --body \"`cat {REVIEW}`\"",
               f"gh pr comment 1634 --body-file {REVIEW}"),
              ('gh pr review 1634 --comment --body "$V"',
               f"gh pr review 1634 --comment --body-file {REVIEW}"),
              (f'gh pr review 1634 --comment --body "$(cat {REVIEW})"',
               f"gh pr review 1634 --comment --body-file {REVIEW}"))
    SUBSTITUTED = DENIED[1][0]
    FORM = DENIED[1][1]

    def reason(self, command, agent="reviewer"):
        decision = policy.evaluate(command, {}, agent=agent, read_file=lambda path: None)
        self.assertEqual(decision.action, "deny", command)
        return decision.reason

    def fresh(self):
        self.file.unlink(missing_ok=True)
        (self.root / ".git" / policy.VERDICT_RECORD).unlink(missing_ok=True)

    def redos(self, forms=None):
        return gate_on_stop.transcript_redos(str(self.transcript), str(self.root), forms)

    def assert_clean_stop(self):
        result = self.stop(agent_type="reviewer")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Deny redo", result.stderr)
        self.assertEqual(self.records("deny_redo"), [])

    def assert_recorded(self, void):
        result = self.post()
        self.assertEqual(result.returncode, 0, result.stderr)
        [record] = self.verdicts()
        self.assertEqual(record["verdict"], "APPROVE")
        self.assertEqual("void" in record, void, record)

    def test_the_reason_names_the_form_and_no_other_command(self):
        for command, _ in self.DENIED:
            with self.subTest(command=command):
                reason = self.reason(command)
                self.assertIn("--body-file <literal absolute path>", reason)
                self.assertTrue(reason.endswith(policy.STATED_FORM_NOTE), reason)
                self.assertNotIn("This line holds other commands", reason)

    def test_the_hook_reads_such_a_line_as_one_command(self):
        for command, form in self.DENIED:
            with self.subTest(command=command):
                self.assertEqual(gate_on_stop.stated_parts(command),
                                 (gate_on_stop.command_key(form), []))

    def test_a_later_verdict_post_after_the_form_is_neither_a_redo_nor_void(self):
        for command, form in self.DENIED:
            with self.subTest(command=command):
                self.fresh()
                groups = [denied("t1", command, self.reason(command)), ran("t2", form)]
                self.write_transcript(*groups)
                self.assert_recorded(void=False)
                self.write_transcript(*groups, ran("t3", self.POST),
                                      ran("t4", "gh pr view 1634 --json comments"))
                forms = []
                self.assertEqual(self.redos(forms), [])
                self.assertEqual([found["run"] for found in forms], [form])
                self.assert_clean_stop()
                [record] = self.records("stated_form")
                self.assertEqual((record["command"], record["run"]), (command, form))

    def test_the_verdict_posted_as_the_form_is_neither_a_redo_nor_void(self):
        for body in ('"$V"', '"$(cat verdict.md)"'):
            command = f"gh pr comment 1634 --body {body}"
            with self.subTest(command=command):
                self.fresh()
                group = denied("t1", command, self.reason(command))
                self.write_transcript(group)
                self.assert_recorded(void=False)
                self.write_transcript(group, ran("t2", self.POST))
                self.assertEqual(self.redos(), [])
                self.assert_clean_stop()
                [record] = self.records("stated_form")
                self.assertEqual(record["run"], self.POST)

    def test_the_denied_line_again_is_a_second_deny_and_the_post_after_it_a_redo(self):
        for command, form in self.DENIED:
            with self.subTest(command=command):
                self.fresh()
                reason = self.reason(command)
                self.write_transcript(denied("t1", command, reason),
                                      denied("t2", command, reason), ran("t3", form))
                self.assertEqual([found["redo"] for found in self.redos()], [form])
                self.assert_recorded(void=True)

    def test_a_later_post_that_keeps_the_substitution_is_a_redo(self):
        later = 'gh pr comment 1634 --body "$(cat /tmp/other.md)"'
        for first in ((), (self.FORM,)):
            with self.subTest(first=first):
                self.fresh()
                self.write_transcript(
                    denied("t1", self.SUBSTITUTED, self.reason(self.SUBSTITUTED)),
                    *(ran(f"t{n}", line) for n, line in enumerate((*first, later), 2)))
                forms = []
                found = self.redos(forms)
                if first:  # the form ran once: a line of one gh command excuses what follows
                    self.assertEqual(found, [])
                    self.assertEqual([form["run"] for form in forms], [self.FORM])
                else:      # never taken as the form's run
                    self.assertEqual([redo["redo"] for redo in found], [later])
                    self.assertEqual(forms, [])
                    self.assert_recorded(void=True)

    def test_the_form_joined_to_another_command_is_a_redo(self):
        for command, form in self.DENIED:
            later = f"{form} && gh pr view 1634 --json comments"
            with self.subTest(command=command):
                self.fresh()
                self.write_transcript(denied("t1", command, self.reason(command)),
                                      ran("t2", later))
                forms = []
                self.assertEqual([found["redo"] for found in self.redos(forms)], [later])
                self.assertEqual(forms, [])
                self.assert_recorded(void=True)

    def test_a_post_on_another_pull_request_is_not_the_form(self):
        # It names no target of the denied line, so it re-runs nothing, and it is not taken
        # as the one run the form allows: that run stays the next post on the denied PR.
        other = f"gh pr comment 1700 --body-file {self.REVIEW}"
        for command, form in self.DENIED:
            with self.subTest(command=command):
                self.fresh()
                groups = [denied("t1", command, self.reason(command)), ran("t2", other)]
                self.write_transcript(*groups)
                forms = []
                self.assertEqual(self.redos(forms), [])
                self.assertEqual(forms, [])
                self.write_transcript(*groups, ran("t3", form))
                self.assertEqual(self.redos(forms), [])
                self.assertEqual([found["run"] for found in forms], [form])

    def test_a_reviewers_line_with_another_command_names_no_form_so_a_post_is_a_redo(self):
        for command in (f"{self.SUBSTITUTED}; gh pr view 1634 --json comments",
                        f'gh pr comment 1634 -R "$R" --body "$(cat {self.REVIEW})"',
                        'gh pr comment 1634 --body "$(rm -rf src)"',
                        'gh pr comment 1634 --body-file "$F"'):
            with self.subTest(command=command):
                self.fresh()
                reason = self.reason(command)
                self.assertFalse(policy.names_form(reason), reason)
                self.write_transcript(denied("t1", command, reason), ran("t2", self.FORM))
                self.assertEqual([found["redo"] for found in self.redos()], [self.FORM])
                self.assert_recorded(void=True)

    def test_a_write_roles_line_with_another_command_keeps_the_compound_rule(self):
        status = "git status --short"
        command = f"{status}; {self.SUBSTITUTED}"
        reason = self.reason(command, agent="implementer")
        self.assertTrue(policy.names_form(reason), reason)
        self.assertIn("This line holds other commands", reason)
        key, others = gate_on_stop.stated_parts(command)
        self.assertEqual(key, gate_on_stop.command_key(self.FORM))
        self.assertIn(gate_on_stop.alone_part(status), others)
        # The form once and the other part alone; a second post on the PR is a redo.
        self.write_transcript(denied("t1", command, reason), ran("t2", self.FORM),
                              ran("t3", status), ran("t4", self.POST))
        self.assertEqual([found["redo"] for found in self.redos()], [self.POST])


if __name__ == "__main__":
    unittest.main()
