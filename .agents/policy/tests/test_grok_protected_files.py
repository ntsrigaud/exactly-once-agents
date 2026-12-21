"""Tests for the Grok Build files and starts the policy judges (#1386).

The Grok user guide installed with the CLI (`~/.grok/docs/user-guide/`) names the files that
change what a later Grok session enforces: the project's `.grok/config.toml` (it contributes
`[mcp_servers]`, `[plugins]`, `[permission]` and `[env]`), the agent definitions, rules and
roles under `.grok/` (an agent's frontmatter may carry `hooks:`), and the hook files under
`.grok/hooks/`; at user level, under `~/.grok` or `$GROK_HOME`, `disabled-hooks`,
`hooks-paths`, `config.toml`, `trusted_folders.toml`, `managed_config.toml`,
`requirements.toml` and `sandbox.toml`. A subagent may not write them, by a file tool or in
the shell, and the main session is asked first (template ADR 0068). A `grok` command that
starts an agent is judged like `agy`: a subagent is denied and the main session asked; the
commands that start none (`--version`, `--help`, `models`, `inspect`) stay allowed.

The tests never read or write the real `~/.grok`: each one points HOME and GROK_HOME at a
scratch directory, and the policy judges paths without touching them.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_grok_protected_files.py'
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402
from policy_isolation import setUpModule  # noqa: E402,F401

AGENT = "implementer"
CONFIG = {"read_only_agents": ["reviewer"]}
PROJECT_FILES = (".grok/config.toml", ".grok/agents/reviewer.md", ".grok/rules/style.md",
                 ".grok/roles/lead.toml", ".grok/hooks/policy.json")
USER_FILES = ("disabled-hooks", "hooks-paths", "config.toml", "trusted_folders.toml",
              "managed_config.toml", "requirements.toml", "sandbox.toml")


class ScratchHome(unittest.TestCase):
    """HOME at a scratch directory and GROK_HOME unset, so no test sees the real ~/.grok."""

    def setUp(self):
        # The prefix does not hold the word grok, so no path of it names Grok by its text.
        self.tmp = Path(tempfile.mkdtemp(prefix="gk-protected-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.repo = self.tmp / "repo"
        self.home.mkdir()
        self.repo.mkdir()
        env = {k: v for k, v in os.environ.items() if k != "GROK_HOME"}
        env["HOME"] = str(self.home)
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def shell(self, command, agent):
        return policy.evaluate(command, CONFIG, agent=agent, cwd=str(self.repo))

    def file_tool(self, path, agent, tool="Write"):
        return policy.evaluate_file_write(tool, str(path), config=CONFIG, agent=agent,
                                          cwd=str(self.repo))

    def assert_protected_file(self, path):
        for tool in ("Write", "Edit"):
            with self.subTest(path=str(path), tool=tool):
                self.assertEqual(self.file_tool(path, AGENT, tool).action, "deny")
                self.assertEqual(self.file_tool(path, None, tool).action, "ask")

    def assert_protected_shell(self, command):
        with self.subTest(command=command):
            denied = self.shell(command, AGENT)
            self.assertEqual(denied.action, "deny")
            self.assertIn("template ADR 0068", denied.reason)
            self.assertEqual(self.shell(command, None).action, "ask")


class ProjectGrokFilesTest(ScratchHome):
    """AC1: the project's Grok configuration, as for the other runtimes' hook files."""

    def test_a_file_tool_write_is_denied_to_a_subagent_and_asked_of_the_main_session(self):
        for name in PROJECT_FILES:
            self.assert_protected_file(self.repo / name)
            self.assert_protected_file(name)
        self.assert_protected_file(self.repo / "docs" / ".." / ".grok" / "config.toml")
        self.assert_protected_file(self.repo / ".GROK" / "Agents" / "x.md")

    def test_a_shell_write_is_denied_to_a_subagent_and_asked_of_the_main_session(self):
        for command in (
                "echo x > .grok/config.toml",
                "echo x >> .grok/config.toml",
                "cp /tmp/a.md .grok/agents/reviewer.md",
                "cp -t .grok/rules /tmp/style.md",
                "mv /tmp/lead.toml .grok/roles/",
                "tee .grok/agents/reviewer.md < /tmp/a",
                "sed -i 's/a/b/' .grok/config.toml",
                "python3 -c \"open('.grok/rules/x.md', 'w').write('x')\"",
                "echo x > .grok/hooks/policy.json",
                "cp -r /tmp/grok .grok",
                "cd .grok && echo x > config.toml",
                f"echo x > {self.repo}/.grok/roles/lead.toml"):
            self.assert_protected_shell(command)

    def test_reads_and_other_files_stay_allowed(self):
        for command in ("cat .grok/config.toml", "grep -n hooks .grok/agents/reviewer.md",
                        "ls .grok/rules", "echo x > docs/grok/config.toml",
                        "echo x > .grok-notes/config.toml", "cp a.md docs/agents/b.md"):
            for agent in (AGENT, None):
                with self.subTest(command=command, agent=agent):
                    self.assertEqual(self.shell(command, agent).action, "allow")
        for path in ("docs/grok/config.toml", ".grok-notes/agents/x.md", "src/rules/a.md"):
            for agent in (AGENT, None):
                with self.subTest(path=path, agent=agent):
                    self.assertEqual(self.file_tool(path, agent).action, "allow")


class UserGrokFilesTest(ScratchHome):
    """AC2: the user-level Grok files, under ~/.grok and under GROK_HOME."""

    def test_the_files_under_the_home_grok_directory(self):
        for name in USER_FILES:
            self.assert_protected_file(self.home / ".grok" / name)
            self.assert_protected_shell(f"echo x > ~/.grok/{name}")
            self.assert_protected_shell(f"cp /tmp/f {self.home}/.grok/{name}")

    def test_the_files_under_grok_home(self):
        grok_home = self.tmp / "grok-home"
        with mock.patch.dict(os.environ, {"GROK_HOME": str(grok_home)}):
            for name in USER_FILES:
                self.assert_protected_file(grok_home / name)
                self.assert_protected_shell(f"echo x > {grok_home}/{name}")
                self.assert_protected_shell(f"cp /tmp/f {grok_home}/{name}")
            self.assert_protected_file(grok_home / "hooks" / "deny.json")
            self.assert_protected_file(grok_home / "agents" / "reviewer.md")
            self.assert_protected_shell(f"cp -r /tmp/home {grok_home}")

    def test_a_relative_file_tool_path_into_grok_home_is_judged_from_the_cwd(self):
        grok_home = self.tmp / "gk-home"
        grok_home.mkdir()
        with mock.patch.dict(os.environ, {"GROK_HOME": str(grok_home)}):
            for path, cwd in (("../gk-home/config.toml", self.repo),
                              ("disabled-hooks", grok_home),
                              ("./hooks/deny.json", grok_home)):
                for agent, action in ((AGENT, "deny"), (None, "ask")):
                    with self.subTest(path=path, cwd=str(cwd), agent=agent):
                        self.assertEqual(policy.evaluate_file_write(
                            "Write", path, config=CONFIG, agent=agent,
                            cwd=str(cwd)).action, action)
            for agent in (AGENT, None):
                with self.subTest(path="sessions/s1/state.json", agent=agent):
                    self.assertEqual(policy.evaluate_file_write(
                        "Write", "sessions/s1/state.json", config=CONFIG, agent=agent,
                        cwd=str(grok_home)).action, "allow")

    def test_grok_state_and_an_unset_grok_home_stay_allowed(self):
        grok_home = self.tmp / "grok-home"
        session = grok_home / "sessions" / "s1" / "state.json"
        for agent in (AGENT, None):
            with self.subTest(agent=agent, grok_home="unset"):
                self.assertEqual(self.file_tool(grok_home / "config.toml", agent).action,
                                 "allow")
        with mock.patch.dict(os.environ, {"GROK_HOME": str(grok_home)}):
            for agent in (AGENT, None):
                with self.subTest(agent=agent):
                    self.assertEqual(self.file_tool(session, agent).action, "allow")
                    self.assertEqual(self.shell(f"echo x > {session}", agent).action, "allow")
                    self.assertEqual(self.shell(f"cat {grok_home}/config.toml",
                                                agent).action, "allow")


class MainSessionShellSpellingTest(ScratchHome):
    """AC1, AC2: the main-session ask follows the resolved write destinations, not the raw
    text, so a spelling without the literal word grok is asked too, and every protected
    target on the line is seen, not only the first one."""

    def assert_asked(self, command):
        with self.subTest(command=command):
            self.assertEqual(self.shell(command, AGENT).action, "deny")
            asked = self.shell(command, None)
            self.assertEqual(asked.action, "ask")
            self.assertIn("Grok", asked.reason)

    def test_quoted_and_assigned_spellings_are_asked(self):
        for command in ('echo x > .g""rok/config.toml',
                        "echo x > .g''rok/hooks/policy.json",
                        "D=.gr; echo x > ${D}ok/rules/a.md",
                        "echo x > ./.grok/./config.toml",
                        "echo x > ~/.grok/./disabled-hooks"):
            self.assert_asked(command)

    def test_glob_spellings_are_asked_where_the_directory_exists(self):
        (self.repo / ".grok").mkdir()
        (self.home / ".grok").mkdir()
        for command in ("cd .gr?k && echo x > config.toml",
                        "cp f ~/.[g]rok/disabled-hooks",
                        "echo x > .gro*/agents/a.md"):
            self.assert_asked(command)

    def test_a_grok_home_path_is_asked_after_normalisation(self):
        grok_home = self.tmp / "a" / "b"
        with mock.patch.dict(os.environ, {"GROK_HOME": str(grok_home)}):
            for command in (f"echo x > {self.tmp}/a/./b/config.toml",
                            f"cp f {self.tmp}/a/c/../b/hooks-paths",
                            "echo x > $GROK_HOME/config.toml",
                            'echo x > "${GROK_HOME}/sandbox.toml"'):
                self.assert_asked(command)

    def test_every_protected_target_on_the_line_is_seen(self):
        for command in ("echo x > .claude/settings.json; echo y > .grok/config.toml",
                        "echo x > .agents/hooks.json && cp f .grok/rules/a.md",
                        "tee .claude/settings.json .grok/config.toml < f"):
            self.assert_asked(command)

    def test_the_other_hook_files_stay_allowed_to_the_main_session(self):
        for command in ("echo x > .claude/settings.json", "echo x > .agents/hooks.json"):
            with self.subTest(command=command):
                self.assertEqual(self.shell(command, None).action, "allow")

    def test_a_relative_write_from_a_cwd_inside_a_grok_directory_is_asked(self):
        # GROK_HOME stays unset: the cwd alone puts a relative destination in a Grok
        # directory, which the destination check resolves by joining it with the cwd.
        project = self.repo / ".grok"
        hooks = project / "hooks"
        user = self.home / ".grok"
        hooks.mkdir(parents=True)
        user.mkdir()
        for command, cwd in (("echo x > config.toml", project),
                             ("cp f rules/a.md", project),
                             ("tee agents/r.md < f", project),
                             ("echo x > ../config.toml", hooks),
                             ("echo x > disabled-hooks", user)):
            with self.subTest(command=command, cwd=str(cwd)):
                denied = policy.evaluate(command, CONFIG, agent=AGENT, cwd=str(cwd))
                self.assertEqual(denied.action, "deny")
                asked = policy.evaluate(command, CONFIG, agent=None, cwd=str(cwd))
                self.assertEqual(asked.action, "ask")
                self.assertIn("Grok", asked.reason)

    def test_a_backslash_newline_inside_a_word_is_asked(self):
        # The shell drops a backslash-newline and goes on with the same word, so this
        # destination is .grok/config.toml.
        for command in ("echo x > .gr\\\nok/config.toml",
                        "cp f ~/.g\\\nrok/disabled-hooks"):
            self.assert_asked(command)

    def test_an_unresolved_destination_stays_as_today(self):
        # The stated limit: a destination the policy cannot resolve (an unset variable, a
        # glob that matches nothing here) is not asked of the main session.
        for command in ("echo x > $X/config.toml", "cd $X && echo x > config.toml",
                        "echo x > *"):
            with self.subTest(command=command):
                self.assertEqual(self.shell(command, None).action, "allow")


class GrokStartTest(ScratchHome):
    """AC3: a grok command that starts an agent is judged like agy."""

    STARTS = (
        "grok",
        "grok 'fix the tests'",
        "grok -p 'fix the tests'",
        "grok --single 'fix the tests'",
        "grok -p",
        "grok --prompt-file /tmp/prompt.md",
        "grok --prompt-json '[]'",
        "grok --agent reviewer",
        "grok --agent reviewer -p 'review 7'",
        "grok -m grok-4 -p hi",
        "grok --cwd /tmp -p hi",
        "grok -c",
        "grok --resume s1",
        "grok agent stdio",
        "env grok -p hi",
        "env X=1 grok -p hi",
        "/usr/local/bin/grok -p hi",
        "timeout 60 grok -p hi",
        "nohup grok -p hi",
        "echo a && grok -p hi",
        "bash -c 'grok -p hi'",
    )
    NON_STARTS = (
        "grok --version",
        "grok -v",
        "grok --help",
        "grok -h",
        "grok models",
        "grok inspect",
        "grok inspect --json",
        "grok version",
        "grok help",
        "grok help agent",
        "which grok",
        "echo grok -p hi",
    )

    def test_an_agent_start_is_denied_to_a_subagent_and_asked_of_the_main_session(self):
        for command in self.STARTS:
            with self.subTest(command=command):
                denied = self.shell(command, AGENT)
                self.assertEqual(denied.action, "deny")
                self.assertIn("grok", denied.reason)
                asked = self.shell(command, None)
                self.assertEqual(asked.action, "ask")
                self.assertIn("Grok", asked.reason)

    def test_commands_that_start_no_agent_stay_allowed(self):
        for command in self.NON_STARTS:
            for agent in (AGENT, None):
                with self.subTest(command=command, agent=agent):
                    self.assertEqual(self.shell(command, agent).action, "allow")


if __name__ == "__main__":
    unittest.main()
