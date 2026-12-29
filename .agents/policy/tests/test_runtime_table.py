"""Tests for runtime_table.py: the runtimes a project lists and the files each owns (#745).

`.agents/config.json → runtimes` lists the runtimes a project uses; absent, it uses every one.
The runtime-to-files table lives in `scripts/install.sh` (RUNTIME_TABLE), the one place that
names every file each runtime owns: the installer writes a project file only for a listed
runtime, and the hook-file tests skip, naming the reason, for a runtime the config leaves out.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_runtime_table.py'
"""
import copy
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import runtime_table

POLICY_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = POLICY_DIR.parents[1]
NAMES = ["claude", "antigravity", "neo", "grok"]
# What `install.sh` needs to run from this checkout (#1080): a project that installed the
# template has neither, so the installer tests below skip there.
INSTALLER_SKIP = not all((REPO_ROOT / name).is_file()
                         for name in ("scripts/install_migrations.json", "VERSION"))
# The Grok project hook file and the commands of its entries (#1213), anchored on
# AGENTS_HOOK_ROOT since #1385; a project file from before #1385 runs the adapter from the
# workspace root.
GROK_HOOKS = ".grok/hooks/policy.json"
GROK_RULE = ".grok/rules/grok-adapter.md"
GROK_COMMAND = 'python3 "${AGENTS_HOOK_ROOT:-.}/.agents/policy/adapter_grok.py"'
GROK_FILE_TOOLS = GROK_COMMAND + " file-tools"
GROK_UNANCHORED = "python3 .agents/policy/adapter_grok.py"
# The file-tool command as the installer's warning prints it, inside the entries' JSON.
GROK_FILE_TOOLS_IN_JSON = json.dumps(GROK_FILE_TOOLS)[1:-1]
# The events the Grok hook file registers (#1127): the Grok user guide's Hook Events table
# lists `Stop` and `SubagentStop` as "Yes: can block the stop" and `SubagentStart` as "A
# subagent starts."
GROK_GATE_EVENTS = ("SubagentStart", "SubagentStop", "Stop")
# The turn-budget hook (#1220): `PostToolUse` runs `turn_budget.py`, the entry
# `.claude/settings.json` holds, so Grok runs it once.
GROK_EVENTS = {"PreToolUse", "PostToolUse", *GROK_GATE_EVENTS}


def handlers(hooks, event):
    return [handler for entry in hooks[event] for handler in entry["hooks"]]


@runtime_table.skip_unless_listed("grok")
class GrokStopHookTest(unittest.TestCase):
    """The template's `.grok/hooks/policy.json` runs the shared stop gate and records (#1127)."""

    def hooks(self, path):
        return json.loads((REPO_ROOT / path).read_text(encoding="utf-8"))["hooks"]

    def test_the_file_registers_each_event_with_a_shared_hook_and_a_timeout(self):
        hooks = self.hooks(GROK_HOOKS)
        self.assertEqual(set(hooks), GROK_EVENTS)
        for event in GROK_EVENTS:
            script = {"PreToolUse": "adapter_grok.py",
                      "PostToolUse": "turn_budget.py"}.get(event, "gate_on_stop.py")
            # A project's own handlers may sit beside the template's (#1344): each event needs
            # one handler that runs its script, and only those are checked.
            ours = [handler for handler in handlers(hooks, event)
                    if f".agents/policy/{script}" in handler["command"]]
            with self.subTest(event=event):
                self.assertTrue(ours, f"no {event} handler runs .agents/policy/{script}: "
                                      f"{hooks[event]}")
            for handler in ours:
                with self.subTest(event=event, command=handler["command"]):
                    self.assertGreater(handler["timeout"], 0)

    @unittest.skipUnless((REPO_ROOT / ".claude" / "settings.json").is_file(),
                         "no .claude/settings.json to compare with")
    def test_the_gate_entries_are_the_claude_entries_so_grok_runs_each_once(self):
        # Grok also loads the project's .claude/settings.json (Hook Locations), and "a handler
        # that several selected groups name runs once per call" when it runs "the same command
        # resolved the same way" (How a Hook Resolves): the same entries run the gate once.
        grok, claude = self.hooks(GROK_HOOKS), self.hooks(".claude/settings.json")
        # The turn-budget entry (#1220) runs once the same way.
        for event in (*GROK_GATE_EVENTS, "PostToolUse"):
            with self.subTest(event=event):
                self.assertEqual(grok[event], claude[event])

    def test_the_stop_gates_keep_the_grok_default_timeout(self):
        # "`Stop`, `SubagentStop`, and `PostToolUse` hooks default to a 600-second timeout
        # because these gates commonly run builds or test suites" (Stop Decision Control).
        hooks = self.hooks(GROK_HOOKS)
        for event in ("SubagentStop", "Stop"):
            with self.subTest(event=event):
                self.assertEqual({h["timeout"] for h in handlers(hooks, event)}, {600})


def template_shaped_hooks():
    """The hooks of a file shaped like the template's `.grok/hooks/policy.json`, built here so
    the tests on it run whatever runtimes a project lists."""
    def entry(command, timeout, **matcher):
        return {**matcher, "hooks": [{"type": "command", "command": command,
                                      "timeout": timeout}]}
    gate = 'python3 "$CLAUDE_PROJECT_DIR/.agents/policy/gate_on_stop.py"'
    return {"PreToolUse": [entry(GROK_COMMAND, 10, matcher="Bash"),
                           entry(GROK_FILE_TOOLS, 10, matcher="Edit|Write")],
            "PostToolUse": [entry('python3 "$CLAUDE_PROJECT_DIR/.agents/policy/turn_budget.py"',
                                  10)],
            **{event: [entry(gate, 600)] for event in GROK_GATE_EVENTS}}


# A project's own handler, as NeoTDF's Bash entry runs a pre-check before the template adapter
# (ntsrigaud/NeoTDF#381).
PROJECT_HANDLER = {"type": "command", "command": "python3 .grok/hooks/adapter_grok_project.py",
                   "timeout": 5, "failClosed": True}


class GrokProjectHandlerStopHookTest(unittest.TestCase):
    """#1344: the registration test of GrokStopHookTest checks that the template's handlers
    are there, not that they are the only ones."""

    TEST = "test_the_file_registers_each_event_with_a_shared_hook_and_a_timeout"

    def run_registration_test(self, hooks):
        case = GrokStopHookTest(self.TEST)
        case.hooks = lambda path: copy.deepcopy(hooks)
        getattr(case, self.TEST)()

    def assert_registration_fails(self, hooks, named):
        with self.assertRaises(AssertionError) as caught:
            self.run_registration_test(hooks)
        self.assertIn(named, str(caught.exception))

    def test_a_template_shaped_file_passes(self):
        # AC3: the template's own shape passes as before.
        self.run_registration_test(template_shaped_hooks())

    def test_a_project_handler_before_the_adapter_passes(self):
        # AC1: a project handler before the template adapter in the Bash entry.
        hooks = template_shaped_hooks()
        hooks["PreToolUse"][0]["hooks"].insert(0, dict(PROJECT_HANDLER))
        self.run_registration_test(hooks)

    def test_a_file_without_the_adapter_fails(self):
        # AC2: the PreToolUse entries hold only the project's handler.
        hooks = template_shaped_hooks()
        hooks["PreToolUse"] = [{"matcher": "Bash", "hooks": [dict(PROJECT_HANDLER)]}]
        self.assert_registration_fails(hooks, ".agents/policy/adapter_grok.py")

    def test_a_gate_event_without_the_stop_gate_fails(self):
        # AC2: each gate event still needs the handler that runs the shared stop gate.
        for event in GROK_GATE_EVENTS:
            with self.subTest(event=event):
                hooks = template_shaped_hooks()
                hooks[event] = [{"hooks": [dict(PROJECT_HANDLER)]}]
                self.assert_registration_fails(hooks, ".agents/policy/gate_on_stop.py")


class TableTest(unittest.TestCase):
    def test_the_table_names_each_runtime_once_in_order(self):
        self.assertEqual(runtime_table.names(), NAMES)

    def test_each_row_is_a_runtime_a_kind_and_a_path(self):
        for runtime, kind, path in runtime_table.rows():
            with self.subTest(path=path):
                self.assertIn(runtime, NAMES)
                self.assertIn(kind, ("template", "project", "generated"))
                self.assertFalse(path.startswith("/"))

    def test_no_runtime_has_a_generated_row(self):
        # The Cursor agents were the one generated row (#761) until Cursor support was removed
        # (#1390); scripts/sync-claude-skills.sh writes .grok/agents/ whatever the list says.
        generated = [(runtime, path) for runtime, kind, path in runtime_table.rows()
                     if kind == "generated"]
        self.assertEqual(generated, [])

    def test_cursor_is_not_a_runtime(self):
        # #1390: Cursor support is removed; Grok Build is that runtime's one interface.
        self.assertEqual([row for row in runtime_table.rows() if row[0] == "cursor"], [])

    def test_the_project_files_are_the_files_the_installer_writes_once(self):
        self.assertEqual(runtime_table.files("neo", "project"), [".neo/config.toml"])
        # The sandbox profile of template ADR 0070, decision 2 (#1722).
        self.assertEqual(runtime_table.files("grok", "project"),
                         [".grok/hooks/policy.json", ".grok/sandbox.toml"])
        self.assertEqual(runtime_table.files("claude", "project"), [])
        self.assertEqual(runtime_table.files("antigravity", "project"), [])

    def test_the_grok_adapter_rule_is_a_template_row(self):
        # #1274 AC3: the README's Grok Build row names the rule, so the table lists it.
        self.assertIn(GROK_RULE, runtime_table.files("grok", "template"))
        text = (REPO_ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn("#1392 rewrites the README", text)

    def test_the_readme_grok_row_names_each_script_the_hook_file_runs(self):
        # #1274 AC1 and AC2: the row names every script `.grok/hooks/policy.json` runs. Only a
        # template checkout has the template's README.md; an installed project keeps its own
        # (#1618). The check returns, not skips, so the shipped skip count of
        # tests/test_shipped_files.py holds.
        if INSTALLER_SKIP or not (REPO_ROOT / GROK_HOOKS).is_file():
            return
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        [row] = [line for line in readme.splitlines() if line.startswith("| Grok Build | ")]
        hooks = json.loads((REPO_ROOT / GROK_HOOKS).read_text(encoding="utf-8"))["hooks"]
        scripts = {Path(token.strip('"')).name for event in ("PreToolUse", *GROK_GATE_EVENTS)
                   for handler in handlers(hooks, event)
                   for token in handler["command"].split() if token.endswith(".py\"")
                   or token.endswith(".py")}
        self.assertEqual(scripts, {"adapter_grok.py", "gate_on_stop.py"})
        for script in scripts:
            with self.subTest(script=script):
                self.assertIn(script, row)
        self.assertIn("/hooks-trust", row)
        self.assertIn("#shared-policy-native-enforcement", row)

    def test_every_adapter_belongs_to_exactly_one_runtime(self):
        owned = [path for _, _, path in runtime_table.rows()]
        for adapter in sorted(POLICY_DIR.glob("adapter_*.py")):
            with self.subTest(adapter=adapter.name):
                self.assertEqual(owned.count(f".agents/policy/{adapter.name}"), 1)

    def test_every_template_file_of_a_runtime_is_installed(self):
        for runtime in NAMES:
            for path in runtime_table.files(runtime, "template"):
                with self.subTest(path=path):
                    # The Grok rule is the one template file installed only while grok is
                    # listed (#1274), so a project that leaves grok out lacks it.
                    if path == GROK_RULE and runtime not in runtime_table.listed():
                        continue
                    self.assertTrue((REPO_ROOT / path).exists())

    def test_the_table_is_read_from_the_installer(self):
        text = (REPO_ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
        self.assertIn("RUNTIME_TABLE=", text)
        rows = runtime_table.rows("RUNTIME_TABLE=\"$(cat << 'TABLE'\n"
                                  "neo  project  .neo/config.toml\nTABLE\n)\"\n")
        self.assertEqual(rows, [("neo", "project", ".neo/config.toml")])


@unittest.skipIf(INSTALLER_SKIP, "not a template checkout: install.sh cannot run from it")
@runtime_table.skip_unless_listed("grok")
class GrokHookFileInstallTest(unittest.TestCase):
    """The installer writes `.grok/hooks/policy.json` once, and `--update` adds each template
    hook entry the project's copy lacks, keeping the project's own hooks (#1213 AC1)."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.target = tmp / "project"
        self.hook_file = self.target / GROK_HOOKS
        self.install("--non-interactive")

    def install(self, *args):
        result = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "install.sh"), "--target", str(self.target),
             *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
            check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def template(self):
        return json.loads((REPO_ROOT / GROK_HOOKS).read_text(encoding="utf-8"))

    def template_entry(self, command):
        entries = [entry for entry in self.template()["hooks"]["PreToolUse"]
                   if entry["hooks"][0]["command"] == command]
        self.assertEqual(len(entries), 1, self.template())
        return entries[0]

    def old_bash_entry(self):
        """The template's command entry as a project file from before #1385 holds it."""
        entry = json.loads(json.dumps(self.template_entry(GROK_COMMAND)))
        entry["hooks"][0]["command"] = GROK_UNANCHORED
        return entry

    def project(self):
        return json.loads(self.hook_file.read_text(encoding="utf-8"))

    def write_project(self, hooks):
        self.hook_file.write_text(json.dumps({"hooks": hooks}, indent=2) + "\n",
                                  encoding="utf-8")

    def custom_hooks(self):
        return {"PreToolUse": [{"matcher": "read_file", "hooks": [
                    {"type": "command", "command": "./audit-reads.sh", "timeout": 5}]}],
                "PostToolUse": [{"hooks": [{"type": "command", "command": "./log.sh"}]}]}

    def test_a_fresh_install_writes_the_file_tool_entry(self):
        self.assertEqual(self.project(), self.template())
        self.template_entry(GROK_FILE_TOOLS)

    def test_a_fresh_install_registers_the_stop_and_subagent_hooks(self):
        hooks = self.project()["hooks"]
        self.assertEqual(set(hooks), GROK_EVENTS)
        for event in GROK_GATE_EVENTS:
            with self.subTest(event=event):
                self.assertTrue(handlers(hooks, event))
                for handler in handlers(hooks, event):
                    self.assertIn(".agents/policy/gate_on_stop.py", handler["command"])
                    self.assertGreater(handler["timeout"], 0)
        [budget] = handlers(hooks, "PostToolUse")
        self.assertIn(".agents/policy/turn_budget.py", budget["command"])
        self.assertGreater(budget["timeout"], 0)

    def test_the_subagent_start_hook_records_the_grok_subagent(self):
        # #1127 AC3. The guide's Input: every event carries `sessionId` and `cwd`, and "The
        # `hook_event_name` (snake_case key) carries Claude's PascalCase value"; a subagent's
        # events name it in `subagentType`. Grok runs the command in the workspace root with
        # `CLAUDE_PROJECT_DIR` set to it (Environment Variables).
        subprocess.run(["git", "init", "-q"], cwd=self.target, check=True)
        records = self.target.parent / "records.jsonl"
        [handler] = handlers(self.project()["hooks"], "SubagentStart")
        payload = {"hookEventName": "subagent_start", "hook_event_name": "SubagentStart",
                   "sessionId": "grok-child-7", "subagentType": "implementer",
                   "cwd": str(self.target), "workspaceRoot": str(self.target)}
        env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", ""),
               "CLAUDE_PROJECT_DIR": str(self.target), "AGENT_RECORDS_FILE": str(records)}
        result = subprocess.run(["bash", "-c", handler["command"]], input=json.dumps(payload),
                                cwd=self.target, env=env, capture_output=True, text=True,
                                timeout=handler["timeout"], check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        [record] = [json.loads(line) for line in records.read_text().splitlines()]
        # Without a `subagentId` the agent id is unknown, never the `sessionId` (#1221).
        self.assertEqual((record["event"], record["agent_type"], record["agent_id"],
                          record["runtime"]), ("start", "implementer", None, "grok"))

    def test_an_update_adds_the_file_tool_entry_to_a_project_with_the_old_bash_entry(self):
        hooks = self.custom_hooks()
        hooks["PreToolUse"].insert(0, self.old_bash_entry())
        self.write_project(hooks)
        result = self.install("--update", "--non-interactive")
        project = self.project()["hooks"]
        # The project's own entry stays first; the turn-budget entry is added (#1220).
        self.assertEqual(project["PostToolUse"],
                         hooks["PostToolUse"] + self.template()["hooks"]["PostToolUse"])
        # The old entry takes the anchored command in place (#1385).
        self.assertEqual(project["PreToolUse"],
                         [self.template_entry(GROK_COMMAND), *hooks["PreToolUse"][1:],
                          self.template_entry(GROK_FILE_TOOLS)])
        self.assertIn(GROK_HOOKS, result.stdout)

    def test_an_update_adds_each_missing_template_entry_and_keeps_the_projects_own(self):
        hooks = self.custom_hooks()
        self.write_project(hooks)
        self.install("--update", "--non-interactive")
        project = self.project()["hooks"]
        self.assertEqual(project["PostToolUse"],
                         hooks["PostToolUse"] + self.template()["hooks"]["PostToolUse"])
        self.assertEqual(project["PreToolUse"],
                         hooks["PreToolUse"] +self.template()["hooks"]["PreToolUse"])

    def test_an_update_adds_the_gate_events_to_a_project_with_only_the_old_entry(self):
        # #1127 AC2: a project file from before #1213 holds only the Bash entry.
        hooks = self.custom_hooks()
        hooks["PreToolUse"].insert(0, self.old_bash_entry())
        self.write_project(hooks)
        result = self.install("--update", "--non-interactive")
        project, template = self.project()["hooks"], self.template()["hooks"]
        self.assertEqual(set(project), GROK_EVENTS)
        for event in GROK_GATE_EVENTS:
            with self.subTest(event=event):
                self.assertEqual(project[event], template[event])
                self.assertIn(event, result.stdout)
        self.assertEqual(project["PostToolUse"],
                         hooks["PostToolUse"] + template["PostToolUse"])
        self.assertIn("PostToolUse", result.stdout)
        self.assertEqual(project["PreToolUse"],
                         [self.template_entry(GROK_COMMAND), *hooks["PreToolUse"][1:],
                          self.template_entry(GROK_FILE_TOOLS)])
        before = self.hook_file.read_bytes()  # a second update finds nothing to add
        self.install("--update", "--non-interactive")
        self.assertEqual(self.hook_file.read_bytes(), before)

    def test_an_update_leaves_a_file_with_every_entry_as_it_is(self):
        hooks = self.custom_hooks()
        hooks = {**self.template()["hooks"],
                 "PostToolUse": hooks["PostToolUse"] + self.template()["hooks"]["PostToolUse"],
                 "PreToolUse": self.template()["hooks"]["PreToolUse"] + hooks["PreToolUse"]}
        self.write_project(hooks)
        before = self.hook_file.read_bytes()
        self.install("--update", "--non-interactive")
        self.assertEqual(self.hook_file.read_bytes(), before)

    def test_an_update_leaves_a_file_it_cannot_read_and_says_so(self):
        self.hook_file.write_text("{not json", encoding="utf-8")
        result = self.install("--update", "--non-interactive")
        self.assertEqual(self.hook_file.read_text(encoding="utf-8"), "{not json")
        self.assertIn(GROK_HOOKS, result.stdout + result.stderr)
        self.assertIn(GROK_FILE_TOOLS_IN_JSON, result.stdout + result.stderr)

    def test_an_update_leaves_a_file_with_an_entry_without_a_hook_list_and_says_so(self):
        # #1228 review: an entry whose "hooks" is not a list cannot be compared, so the file
        # takes the warning path instead of stopping --update.
        for value in (None, "python3 x.py", {"command": "x"}):
            with self.subTest(value=value):
                hooks = self.custom_hooks()
                hooks["PreToolUse"].append({"matcher": "Bash", "hooks": value})
                self.write_project(hooks)
                before = self.hook_file.read_bytes()
                result = self.install("--update", "--non-interactive")
                self.assertEqual(self.hook_file.read_bytes(), before)
                self.assertIn(GROK_FILE_TOOLS_IN_JSON, result.stdout + result.stderr)


class ListedTest(unittest.TestCase):
    def test_an_absent_key_lists_every_runtime(self):
        self.assertEqual(runtime_table.listed({}), NAMES)

    def test_the_key_lists_its_runtimes(self):
        self.assertEqual(runtime_table.listed({"runtimes": ["antigravity", "claude"]}),
                         ["antigravity", "claude"])

    def test_an_invalid_value_lists_every_runtime_so_no_test_is_skipped(self):
        for value in ([], "claude", ["claude", "vscode"], [1], None):
            with self.subTest(value=value):
                self.assertEqual(runtime_table.listed({"runtimes": value}), NAMES)

    def test_the_project_config_holds_a_valid_value_or_none(self):
        config = json.loads((REPO_ROOT / ".agents" / "config.json").read_text(encoding="utf-8"))
        self.assertIsNone(runtime_table.problem(config))

    def test_the_problem_names_the_valid_runtimes(self):
        self.assertIsNone(runtime_table.problem({}))
        self.assertIsNone(runtime_table.problem({"runtimes": ["claude"]}))
        for value in ([], "claude", ["vscode"], [1], None):
            with self.subTest(value=value):
                problem = runtime_table.problem({"runtimes": value})
                self.assertIn("claude, antigravity, neo, grok", problem)

    def test_a_list_naming_cursor_is_a_problem(self):
        # #1390: a project that still lists cursor is told the valid runtimes.
        problem = runtime_table.problem({"runtimes": ["claude", "cursor"]})
        self.assertIn("claude, antigravity, neo, grok", problem)
        self.assertIn('"cursor"', problem)


class SkipTest(unittest.TestCase):
    def test_a_listed_runtime_runs(self):
        decorator = runtime_table.skip_unless_listed("neo", {"runtimes": ["neo"]})
        self.assertFalse(getattr(decorator(type("Probe", (unittest.TestCase,), {})),
                                 "__unittest_skip__", False))

    def test_an_unlisted_runtime_skips_with_the_reason(self):
        decorator = runtime_table.skip_unless_listed("neo", {"runtimes": ["claude"]})
        skipped = decorator(type("Probe", (unittest.TestCase,), {}))
        self.assertTrue(skipped.__unittest_skip__)
        self.assertEqual(skipped.__unittest_skip_why__,
                         "neo is not listed in .agents/config.json → runtimes")


if __name__ == "__main__":
    unittest.main()
