"""Tests for the Claude Code agent definitions in .claude/agents/: implementer.md, reviewer.md,
integrator.md, and researcher.md.

Each definition runs in its own worktree, bounds its session (`maxTurns` in the frontmatter), and
states the short report it returns to the Lead (`agent-delivery` Section 8), so a delegation
never hands back a transcript. The reviewer also states how it reviews a new head after a verdict
(the delta). The integrator lands the sprint changelog through a PR into the sprint branch
(template ADR 0011), so it works under the sprint-branch rulesets. Each role is also a Grok Build
agent type, generated into `.grok/agents/` by scripts/sync-claude-skills.sh (#1232).

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import copy
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import runtime_table
from policy_isolation import setUpModule  # noqa: F401
from skill_text import skill_text

AGENTS_DIR = Path(__file__).resolve().parents[3] / ".claude" / "agents"
POLICY_DIR = Path(__file__).resolve().parents[1]
SKILL = AGENTS_DIR.parents[1] / ".agents" / "skills" / "agent-delivery" / "SKILL.md"
DEFINITIONS = ("implementer", "reviewer", "integrator")
# The read-only research session write roles ask the Lead for (#1017, template ADR 0069): it
# holds web tools, so it holds no tool that writes, runs a shell, or pushes.
RESEARCHER = "researcher"
RESEARCHER_TOOLS = ("Read", "Grep", "Glob", "WebFetch", "WebSearch")
# The definitions the shared checks cover: max turns, worktree, report contract.
SHARED_DEFINITIONS = DEFINITIONS + (RESEARCHER,)
# The roles that push (template ADR 0069): the tools their steps use, and the web tools they never hold.
WRITE_ROLES = ("implementer", "integrator")
WRITE_ROLE_TOOLS = ("Bash", "Read", "Edit", "Write", "Grep", "Glob")
WEB_TOOLS = ("WebFetch", "WebSearch")
FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n(.*)\Z", re.DOTALL)
# The Grok Build adapter rule (#1390).
GROK_ADAPTER = ".grok/rules/grok-adapter.md"
# #1284: `CLAUDE.md` states what is specific to Claude Code and points here for the Lead's
# procedure (the dispatch, the wait for CI, the Integrator), which Sections 7 to 9 state.
LEAD_PROCEDURE_POINTER = "The Lead's procedure (the dispatch, the wait for CI, the reviews, " \
                         "the merges, the cleanup, the Integrator) is `agent-delivery` Sections 7 to 9"
# #1855 AC2: the Claude Code part of the Lead's procedure left `CLAUDE.md`, which every subagent
# loads, for this file, which the main session reads before it starts a role.
LEAD_FILE = AGENTS_DIR.parents[1] / ".claude" / "commands" / "lead.md"
# #1854: the sprint tip, changelog, acceptance review and retrospective left Section 2 for this.
CLOSING = "14. Closing a Sprint"


def lead_text():
    """The text of the Lead's file."""
    return LEAD_FILE.read_text(encoding="utf-8")
# #1579: the four conditions under which an Implementer changes a path outside its ticket's
# `**Owns**:` line, stated once, in step 4 of `implementer.md`.
OUTSIDE_OWNS_CONDITIONS = (
    "direct consequence of the ticket's change",
    "a test that copies or pins the changed value",
    "a caller a criterion's \"every\" covers",
    "a doc that restates the changed rule",
    "no other open ticket of the sprint owns it",
    "in `protected_paths` only if the ticket already changes protected paths",
    "not generated, a settings file, or a hook file",
)
STALE_VERDICT_DENIAL = re.compile(
    r"Grok[^\n]*(?:posts no|no agent posts a)[^\n]*REVIEW-VERDICT", re.IGNORECASE)
# The template's own README and Template CI: an installed project has neither (#949).
TEMPLATE_README = AGENTS_DIR.parents[1] / "README.md"
TEMPLATE_CI = AGENTS_DIR.parents[1] / ".github" / "workflows" / "template-ci.yml"
# What marks a template checkout (#1080): scripts/install.sh runs from one only with its
# migrations table and root VERSION, and an installed project has neither.
TEMPLATE_SOURCES = ("scripts/install_migrations.json", "VERSION")
MISSING_TEMPLATE_SOURCES = [name for name in TEMPLATE_SOURCES
                            if not (AGENTS_DIR.parents[1] / name).is_file()]
# #1232: scripts/sync-claude-skills.sh writes `.grok/agents/<role>.md` from each
# `.claude/agents/<role>.md` for a project whose `runtimes` lists grok (or has none).
GROK_AGENTS_DIR = AGENTS_DIR.parents[1] / ".grok" / "agents"
SYNC = AGENTS_DIR.parents[1] / "scripts" / "sync-claude-skills.sh"
GROK_MARKER = "Generated from .claude/agents/"
# The frontmatter a generated Grok Build role carries, each field with the guide line that
# documents it (G = ~/.grok/docs/user-guide/, grok 2.0.15): `subagent_type` takes the agents'
# names (G/16-subagents.md:71), and the guide's agent example sets `description` and `tools`
# (G/16-subagents.md:242-243). Nothing else: the guide gives an agent no isolation, turn limit,
# or capability field, and an unset model is the parent's (G/16-subagents.md:287).
GROK_FIELDS = {"name": "16-subagents.md:71", "description": "16-subagents.md:242",
               "tools": "16-subagents.md:243"}
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# The live capture of a project agent, `.grok/agents/scribe.md` with `name: scribe` (#1387).
GROK_SUBAGENT_FIXTURE = POLICY_DIR / "tests" / "fixtures" / "grok" / "subagent_payloads.json"


def parse(name, directory=AGENTS_DIR):
    """The (frontmatter fields, body) of one agent definition."""
    text = (directory / f"{name}.md").read_text(encoding="utf-8")
    match = FRONTMATTER.match(text)
    if match is None:
        raise AssertionError(f"{name}.md has no frontmatter block")
    fields = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and not line.startswith((" ", "\t")):
            fields[key.strip()] = value.strip()
    return fields, match.group(2)


def section(body, heading):
    """The text under a `## <heading>` line, up to the next `## ` heading, or None."""
    match = re.search(rf"^## {re.escape(heading)}\s*\n(.*?)(?=^## |\Z)", body, re.MULTILINE | re.DOTALL)
    return None if match is None else match.group(1)


def part(body, title):
    """The text under a `### <title>` line (any case), up to the next `##` heading, or None
    (#1854: the sections a role loads are cut into titled parts)."""
    match = re.search(rf"^### {re.escape(title)}\s*\n(.*?)(?=^##|\Z)", body,
                      re.MULTILINE | re.DOTALL | re.IGNORECASE)
    return None if match is None else match.group(1)


def step(body, number):
    """The text of one numbered step of a definition, up to the next step."""
    return re.search(rf"^{number}\. (.*?)(?=^{number + 1}\. )", body, re.MULTILINE | re.DOTALL).group(1)


@unittest.skipUnless(AGENTS_DIR.is_dir(), "project has no .claude/agents directory")
class AgentDefinitionTest(unittest.TestCase):
    def test_each_definition_declares_a_positive_max_turns(self):
        for name in SHARED_DEFINITIONS:
            with self.subTest(agent=name):
                fields, _ = parse(name)
                self.assertIn("maxTurns", fields, f"{name}.md must declare maxTurns")
                self.assertRegex(fields["maxTurns"], r"^[1-9][0-9]*$")

    def test_each_definition_runs_in_its_own_worktree(self):
        for name in SHARED_DEFINITIONS:
            with self.subTest(agent=name):
                fields, _ = parse(name)
                self.assertEqual(fields.get("isolation"), "worktree")

    def test_each_definition_states_the_report_contract(self):
        # #1857 AC2: the contract, its length and its common fields, is `agent-delivery`
        # Section 8's; each definition points there (test_skill_index_lines.py).
        for name in SHARED_DEFINITIONS:
            with self.subTest(agent=name):
                _, body = parse(name)
                report = section(body, "Report")
                self.assertIsNotNone(report, f"{name}.md needs a '## Report' section")
                self.assertIn("`agent-delivery` Section 8, The report contract", report)

    def test_each_definition_ends_with_no_running_children(self):
        # #444, template ADR 0040: gates in the foreground, split to fit the shell's limit, no
        # background work, no kill by pattern, and a report that says nothing still runs. Each
        # role keeps this core and points to agent-delivery Section 9 for the rest (#586).
        for name in DEFINITIONS:
            with self.subTest(agent=name):
                _, body = parse(name)
                lifecycle = section(body, "Session Lifecycle")
                self.assertIsNotNone(lifecycle, f"{name}.md needs a '## Session Lifecycle' section")
                for phrase in ("template ADR 0040", "foreground", "600000", "180 s", "parts",
                               "no background work", "`pkill`", "`agent-delivery` Section 9"):
                    self.assertIn(phrase, lifecycle)
                self.assertIn("still running", lifecycle)

    def test_the_implementer_stays_within_ticket_ownership(self):
        # #824: the PR contract matches the ticket's `**Owns**:` line (template ADR 0064).
        _, body = parse("implementer")
        self.assertIn("**Owns**:", step(body, 4))
        self.assertIn("**Owns**:", step(body, 8))

    def test_one_rule_for_edits_outside_owns(self):
        # #1579 AC1, AC5: step 4 is the one home of the rule for a path outside the ticket's
        # `**Owns**:` line: its four conditions, the `## Outside Owns` listing, and a stop for
        # anything else. Step 8 points to it, so no step stops on every outside path any more.
        _, body = parse("implementer")
        rule = step(body, 4)
        for phrase in OUTSIDE_OWNS_CONDITIONS + (
                "under `## Outside Owns`", "with its reason", "Otherwise stop and report",
                "a deny still stops the unit"):
            with self.subTest(definition="implementer", phrase=phrase):
                self.assertIn(phrase, rule)
        self.assertNotIn("If the ticket needs anything else, stop and report", body)
        self.assertIn("step 4", step(body, 8))
        self.assertNotIn("says why not", body)
        # AC2: the Reviewer judges each reason against those conditions, at their home, and a
        # path that fails one is a blocking finding.
        _, review = parse("reviewer")
        scope = step(review, 5)
        for phrase in ("`## Outside Owns`", "the Implementer's role definition, step 4",
                       "blocking finding"):
            with self.subTest(definition="reviewer", phrase=phrase):
                self.assertIn(phrase, scope)
        for phrase in OUTSIDE_OWNS_CONDITIONS:
            with self.subTest(definition="reviewer", restated=phrase):
                self.assertNotIn(phrase, review)

    def test_the_verifier_ends_with_no_running_children(self):
        # #585: the verifier runs the long gates, so it keeps the same lifecycle rules, and its
        # reply says what still runs.
        text = (AGENTS_DIR / "verifier.md").read_text(encoding="utf-8")
        lifecycle = section(text, "Session Lifecycle")
        self.assertIsNotNone(lifecycle, "verifier.md needs a '## Session Lifecycle' section")
        # #1855: the runner form reached the verifier only through a `CLAUDE.md` line that
        # moved to the Lead's file, so the verifier states it in the file it loads.
        for phrase in ("template ADR 0040", "foreground", "600000", "180 s", "parts",
                       "no background work", "`pkill`", "`agent-delivery` Section 9",
                       "`python3 scripts/run_tests.py -s .agents/policy/tests --timeout 170`",
                       "`python3 scripts/run_tests.py -s tests --timeout 170`"):
            self.assertIn(phrase, lifecycle)
        self.assertRegex(text, r"(?m)^RUNNING: ")

    def test_the_skills_define_the_lifecycle_and_the_sessions_table(self):
        skills = SKILL.parents[1]
        delivery = section(skill_text("agent-delivery"), "9. Session Lifecycle")
        self.assertIsNotNone(delivery, "agent-delivery needs '## 9. Session Lifecycle'")
        for phrase in ("template ADR 0040", "foreground", "Sessions", "dispatch", "hand-back",
                       "phase boundary", "scripts/agents_clean.py", "stale lock", "`pkill`",
                       "failed hand-back"):
            self.assertIn(phrase, delivery)
        state = (skills / "agent-task-state" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("| Agent id | Role | Model | Ticket / PR | Worktree | Started | State |",
                      state)
        for value in ("`running`", "`handed back`", "`stopped`"):
            self.assertIn(value, state)

    def test_the_skills_guard_test_strength_and_the_premise(self):
        # #767: a test must survive a behaviour-keeping refactor and fail on a behaviour change,
        # an assertion is never weakened to pass, and a tripped circuit breaker tests the premise.
        tdd = section(skill_text("tdd-discipline"), "3. Behaviour Check")
        self.assertIsNotNone(tdd, "tdd-discipline needs '## 3. Behaviour Check'")
        for phrase in ("refactor", "stay green", "turn red", "weaken", "assertion"):
            with self.subTest(skill="tdd-discipline", phrase=phrase):
                self.assertIn(phrase, tdd)
        state = section(skill_text("agent-task-state"), "6. Anti-Loop Guardrails")
        self.assertIsNotNone(state, "agent-task-state needs '## 6. Anti-Loop Guardrails'")
        self.assertIn("### Test the Premise", state)
        for phrase in ("premise", "`AGENTS.md` Section 4"):
            with self.subTest(skill="agent-task-state", phrase=phrase):
                self.assertIn(phrase, state)
        _, reviewer = parse("reviewer")
        self.assertIn("weakened assertion", step(reviewer, 5))

    def test_reviewer_step_5_cites_the_behaviour_check_section(self):
        # #794: a renumbered tdd-discipline would leave step 5 pointing at another section.
        _, reviewer = parse("reviewer")
        cited = re.findall(r"`tdd-discipline` Section (\d+)", step(reviewer, 5))
        self.assertEqual(len(cited), 1, "reviewer.md step 5 must cite one tdd-discipline Section")
        heading = f"{cited[0]}. Behaviour Check"
        self.assertIsNotNone(section(skill_text("tdd-discipline"), heading),
                             f"tdd-discipline has no '## {heading}' for step 5 to cite")

    def test_the_claude_adapter_names_the_lifecycle_tools(self):
        # #1855 AC2: what a subagent runs into stays in `CLAUDE.md`; the tools the Lead stops
        # its subagents with moved to the Lead's file.
        text = (AGENTS_DIR.parents[1] / "CLAUDE.md").read_text(encoding="utf-8")
        for phrase in ("template ADR 0040", "180 s", "--timeout 170", "session_guard.py"):
            with self.subTest(file="CLAUDE.md", phrase=phrase):
                self.assertIn(phrase, text)
        for phrase in ("template ADR 0040", "`ListAgents`", "`TaskStop`", "180 s",
                       "--timeout 170"):
            with self.subTest(file="lead.md", phrase=phrase):
                self.assertIn(phrase, lead_text())

    def test_no_role_rereads_the_shared_contract_its_session_holds(self):
        # #1855 AC1: `CLAUDE.md` imports `AGENTS.md` (`@AGENTS.md`) and Grok Build loads it as a
        # project rule, so step 1 says it is loaded instead of sending the role to read it.
        for name, issue in (("implementer", "ticket"), ("integrator", "sprint")):
            with self.subTest(definition=name):
                first = step(parse(name)[1], 1)
                self.assertNotRegex(first, rf"Read the {issue} issue, `AGENTS\.md`")
                self.assertIn("`AGENTS.md` is already loaded", first)
        claude = (AGENTS_DIR.parents[1] / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("\n@AGENTS.md\n", claude)

    def test_the_shared_contract_states_the_lifecycle_rules_without_tool_names(self):
        text = (AGENTS_DIR.parents[1] / "AGENTS.md").read_text(encoding="utf-8")
        deny = next(l for l in text.splitlines() if l.startswith("- **deny**"))
        self.assertRegex(deny, r"(kill|signal).*subagent")
        match = re.search(r"^### Background Task Lifecycle\s*\n(.*?)(?=^#|\Z)", text,
                          re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(match)
        body = match.group(1)
        for phrase in ("template ADR 0040", "subagent", "main session"):
            self.assertIn(phrase, body)
        for name in ("TaskStop", "ListAgents"):
            self.assertNotIn(name, text)

    def test_reviewer_reviews_the_delta_after_a_verdict(self):
        _, body = parse("reviewer")
        delta = section(body, "Re-review After a Verdict")
        self.assertIsNotNone(delta, "reviewer.md needs a '## Re-review After a Verdict' section")
        self.assertIn("REVIEWED-HEAD", delta)
        self.assertIn("git diff", delta)

    def test_a_delta_re_review_rechecks_the_criteria_not_yet_met(self):
        # #1172 AC2: a delta re-review rechecks on the new head every criterion the previous
        # verdict did not mark MET, not only the delta, and its table still answers every id.
        # Step 8 is the home of "every id": the delta section points to it and never restates it.
        # #1372 AC1: the recheck rule's home is `agent-delivery` Section 3, step 3; the delta
        # section's step 3 points to it and never states it twice.
        _, body = parse("reviewer")
        delta = section(body, "Re-review After a Verdict")
        self.assertNotIn("Review the delta, not the whole PR", delta)
        steps = dict(re.findall(r"(?m)^(\d+)\. (.*)$", delta))
        recheck = steps["3"]
        self.assertIn("`agent-delivery` Section 3, step 3", recheck)
        self.assertNotIn("did not mark `MET`", body, "reviewer.md points to the recheck rule")
        loop = section(skill_text("agent-delivery"), "3. The Reviewer Loop")
        self.assertIsNotNone(loop, "agent-delivery needs '## 3. The Reviewer Loop'")
        rule = step(loop, 3)
        for phrase in ("rechecks on the new head every criterion and the story",
                       "did not mark `MET`", "not only the delta", "its own evidence",
                       "answers every id"):
            with self.subTest(skill="agent-delivery Section 3 step 3", phrase=phrase):
                self.assertIn(phrase, rule)
        post = steps[max(steps, key=int)]
        for phrase in ("step 8", "every id", "new head"):
            with self.subTest(step="last", phrase=phrase):
                self.assertIn(phrase, post)
        self.assertIn("every id", step(body, 8))
        self.assertNotIn("`(doc)`", delta, "step 8 says which ids the table answers")

    def test_the_implementer_reports_the_gaps_it_saw_outside_owns(self):
        # #1172 AC1: the report lists each inconsistency seen outside the ticket's `**Owns**:`
        # line, or `none`; the Implementer reports it and never fixes it. The rule has one home,
        # `agile-workflow` Section 2. #1857 AC2: the list is a field of the one report contract,
        # `agent-delivery` Section 8, which points to that home; the definition points to the
        # contract and no longer names the list. `Outside Owns` is the name of a PR-body section
        # (#964, step 4's rule since #1579), never of this list.
        _, body = parse("implementer")
        report = section(body, "Report")
        self.assertIn("`agent-delivery` Section 8, The report contract", report)
        self.assertNotIn("Outside Owns", report)
        self.assertNotIn("Gaps seen", body)
        contract = next(line for line in skill_text("agent-delivery").splitlines()
                        if line.startswith("- **The report contract**"))
        for phrase in ("`Gaps seen`", "`Gaps seen: none`", "outside its own work",
                       "`agile-workflow` Section 2"):
            with self.subTest(contract=phrase):
                self.assertIn(phrase, contract)
        rule = section(skill_text("agile-workflow"), "2. Ticket Decomposition Rule")
        self.assertIsNotNone(rule, "agile-workflow needs '## 2. Ticket Decomposition Rule'")
        homes = [line for line in rule.splitlines() if line.startswith("**Gaps seen**")]
        self.assertEqual(len(homes), 1, "agile-workflow Section 2 states the rule in one paragraph")
        for phrase in ("`**Owns**:`", "`Gaps seen`", "`Gaps seen: none`", "never fixes",
                       "stale", "stated twice"):
            with self.subTest(skill="agile-workflow", phrase=phrase):
                self.assertIn(phrase, homes[0])
        ownership = [line for line in rule.splitlines() if line.startswith("**")]
        self.assertEqual(ownership.index(homes[0]) - 1,
                         next(i for i, line in enumerate(ownership)
                              if line.startswith("**Ticket ownership**")),
                         "the rule follows the Ticket ownership paragraph")
        skills = SKILL.parents[1]
        elsewhere = [str(path.relative_to(skills)) for path in sorted(skills.rglob("*.md"))
                     if "**Gaps seen**" in path.read_text(encoding="utf-8")]
        self.assertEqual(elsewhere, ["agile-workflow/references/2-ticket-decomposition-rule.md"])

    def test_every_role_reports_the_gaps_it_saw(self):
        # #1372 AC2: the Reviewer and the Integrator also see inconsistencies outside their work,
        # so their reports carry the list too, pointing to its one home, and that home names
        # every role. #1857 AC2: the one report contract carries it for every role.
        contract = next(line for line in skill_text("agent-delivery").splitlines()
                        if line.startswith("- **The report contract**"))
        for name in ("reviewer", "integrator", "researcher"):
            _, body = parse(name)
            with self.subTest(definition=name):
                self.assertIn("`agent-delivery` Section 8, The report contract",
                              section(body, "Report"))
                self.assertNotIn("Gaps seen", body)
                self.assertIn(name.capitalize(), contract)
        rule = section(skill_text("agile-workflow"), "2. Ticket Decomposition Rule")
        self.assertIsNotNone(rule, "agile-workflow needs '## 2. Ticket Decomposition Rule'")
        home = next(line for line in rule.splitlines() if line.startswith("**Gaps seen**"))
        for role in ("Implementer", "Reviewer", "Integrator"):
            with self.subTest(skill="agile-workflow", role=role):
                self.assertIn(role, home)

    def test_the_lead_waits_for_ci_before_it_starts_a_reviewer(self):
        # #299, template ADR 0057 (#578): the Lead runs the bounded wait, starts the Reviewer
        # only once CI finished on the head (exit 0 or 1), and names that head in the brief.
        skill = skill_text("agent-delivery")
        loop = section(skill, "3. The Reviewer Loop")
        waiting = section(skill, "4. Waiting for Human Feedback")
        # #1284: the Claude Code adapter no longer restates the wait; it points to the skill,
        # from the Lead's file since #1855.
        adapter = (AGENTS_DIR.parents[1] / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn(LEAD_PROCEDURE_POINTER, lead_text())
        self.assertNotIn("python3 scripts/pr_wait.py <n>", adapter + lead_text())
        for name, text in (("Section 3", loop), ("Section 4", waiting)):
            with self.subTest(text=name):
                self.assertIsNotNone(text)
                self.assertIn("python3 scripts/pr_wait.py <n>", text)
                self.assertIn("exit 0 or 1", text)
                self.assertRegex(text, r"names? that head in the (handoff )?brief")
                self.assertIn("template ADR 0057", text)
        # #586: Section 4 gives each exit code and its answer; Section 3 points there.
        self.assertIn("Section 4, Waiting for CI checks, gives each exit code", loop)
        for name, text in (("Section 4", waiting),):
            with self.subTest(text=name):
                self.assertRegex(text, r"[Ee]xit 1[^.]*CHANGES")
                self.assertRegex(text, r"[Ee]xit 2[^.]*pending[^.]*`ci_timeout_minutes` / 3 calls")
                self.assertRegex(text, r"`HEAD MOVED:`[^.]*new head")
                self.assertIn("scripts/agent_merge.py", text)
        parallel = section(skill, "7. Running Tickets in Parallel (Worktrees)")
        self.assertRegex(parallel, r"starts? (a|the) Reviewer[^.]*CI (has )?finished")

    def test_the_reviewer_reads_the_checks_and_never_waits_on_them(self):
        # template ADR 0057 (#578): the verdict judges the code; the Reviewer reads the checks
        # once, never approves over a red or pending one, and reports a pending one at once.
        _, body = parse("reviewer")
        loop = section(skill_text("agent-delivery"), "3. The Reviewer Loop")
        for name, text in (("reviewer.md", body), ("Section 3", loop)):
            with self.subTest(text=name):
                self.assertIn("gh pr checks <n>", text)
                self.assertRegex(text, r"[Nn]ever approve[^.]*(failing|red)")
                self.assertRegex(text, r"CHANGES[^.]*nam\w+ (that|the failed) check")
                self.assertRegex(text, r"pending[^.]*post nothing[^.]*report[^.]*Lead")
                self.assertRegex(text, r"(no|never) (retry|loop|wait)")
                self.assertIn("template ADR 0057", text)
                self.assertNotRegex(text, r"[Ww]ait (for (it|a pending check|a pending one) )?once")
                self.assertNotIn("pr_wait.py <n> --timeout", text)

    def test_a_reviewer_stopped_by_a_deny_keeps_its_findings_in_a_draft(self):
        # #1864 AC1: the rule's home is the role definition, Posting the Verdict; Section 3
        # names the draft comment and points there, and never restates its first line.
        first_line = "`REVIEW-DRAFT: no verdict, review stopped by a policy deny`"
        _, body = parse("reviewer")
        posting = " ".join(section(body, "Budget and Posting the Verdict").split())
        for phrase in ("If a posting step is denied, do not retry or rephrase it: post nothing "
                       "and return the verdict text to the Lead in full",
                       "After a deny of any other command, run no other check: post once, by "
                       "this method", f"a comment whose first line is {first_line}",
                       "the denied command and its reason", "the head you tested",
                       "your numbered findings so far", "the criteria you checked",
                       "neither verdict line of step 8",
                       "then return the same text to the Lead"):
            with self.subTest(text="reviewer.md", phrase=phrase):
                self.assertIn(phrase, posting)
        self.assertEqual(body.count("REVIEW-DRAFT:"), 1, "the rule is stated once")
        self.assertRegex(body, r"policy blocks a command, stop and report it to the Lead "
                               r"\([^)]*\), as Posting the Verdict says\.")
        self.assertEqual(re.findall(r"(?m)^\s*(REVIEW-VERDICT|REVIEWED-HEAD):", step(body, 8)),
                         ["REVIEW-VERDICT", "REVIEWED-HEAD"], "step 8 holds the verdict lines")
        loop = section(skill_text("agent-delivery"), "3. The Reviewer Loop")
        self.assertIn("A `REVIEW-DRAFT:` comment (the Reviewer's role definition, Posting the "
                      "Verdict)", loop)
        self.assertNotIn(first_line, loop, "Section 3 points to the role definition")
        # AC2: what the Lead does with a draft.
        self.assertRegex(loop, r"`REVIEW-DRAFT:` comment [^.]*is no verdict and no round of the "
                               r"review: the Lead records the deny and starts a new Reviewer "
                               r"for the same head\.")

    @staticmethod
    def numbered_step_problems(name, text):
        """One line per numbered step of `text`, the file `name`, that does not start its own
        line, or whose number does not follow the step above it (a list starts at 1)."""
        problems = []
        previous = 0
        for number, line in enumerate(text.splitlines(), 1):
            for joined in re.finditer(r"(?<=[^\d\s][.:)])(\d+)\. \S", line):
                problems.append(f"{name}:{number}: step {joined.group(1)} does not start a line")
            marker = re.match(r"(\d+)\. ", line)
            if marker is None:
                continue
            step_number = int(marker.group(1))
            if step_number not in (1, previous + 1):
                problems.append(f"{name}:{number}: step {step_number} follows step {previous}")
            previous = step_number
        return problems

    def test_each_numbered_step_starts_its_own_line_and_no_number_is_skipped(self):
        # #1864, review of PR #1882: a shortening joined step 4 of the Reviewer's re-review
        # list to the end of step 3, so the list ran 1, 2, 3, 5 and step 4 was no list item.
        for name in SHARED_DEFINITIONS:
            with self.subTest(definition=name):
                text = (AGENTS_DIR / f"{name}.md").read_text(encoding="utf-8")
                self.assertRegex(text, r"(?m)^1\. ", "the definition has a numbered list")
                self.assertEqual(self.numbered_step_problems(f"{name}.md", text), [])

    def test_a_joined_or_skipped_numbered_step_is_named(self):
        steps = "1. One (`a` Section 3).\n2. Two: v0.37.0. Done.\n3. Three.\n\n1. Again.\n2. End.\n"
        self.assertEqual(self.numbered_step_problems("x.md", steps), [])
        joined = steps.replace(".\n2. Two", ".2. Two")
        self.assertEqual(self.numbered_step_problems("x.md", joined),
                         ["x.md:1: step 2 does not start a line", "x.md:2: step 3 follows step 1"])
        skipped = steps.replace("2. End.", "3. End.")
        self.assertEqual(self.numbered_step_problems("x.md", skipped),
                         ["x.md:6: step 3 follows step 1"])

    def test_the_rule_for_local_gates_in_parts_is_stated_once(self):
        # template ADR 0057 (#578): a gate longer than the shell's foreground limit runs as the
        # project's named parts, also where CI cannot be cited; Section 7 states it, the other
        # files point there.
        skill = skill_text("agent-delivery")
        parallel = section(skill, "7. Running Tickets in Parallel (Worktrees)")
        rule = part(parallel, "Local gates in parts")
        self.assertIsNotNone(rule, "Section 7 needs a '### Local Gates in Parts' part")
        for phrase in ("`review_commands`", "`.github/`", "template ADR 0057",
                       "python3 -m unittest", "exactly once"):
            self.assertIn(phrase.lower(), rule.lower())
        self.assertRegex(rule, r"never (cites CI|moves? it to the background)")
        self.assertRegex(rule, r"not run, never as passed")
        _, body = parse("reviewer")
        loop = section(skill, "3. The Reviewer Loop")
        lifecycle = section(skill, "9. Session Lifecycle")
        for name, text in (("reviewer.md step 4", step(body, 4)), ("Section 3", loop),
                           ("Section 9", lifecycle), ("lead.md", lead_text())):
            with self.subTest(text=name):
                self.assertRegex(text, r"[Ll]ocal gates in parts")
                self.assertIn("Section 7", text)
        self.assertEqual(skill.count("### Local Gates in Parts"), 1)
        for name in ("implementer", "integrator"):
            with self.subTest(text=f"{name}.md Session Lifecycle"):
                _, role = parse(name)
                lifecycle_role = section(role, "Session Lifecycle")
                self.assertIn("`agent-delivery` Section 7, Local gates in parts", lifecycle_role)
                self.assertNotIn("listed in `README.md`", lifecycle_role)

    def test_the_implementer_and_integrator_run_each_suite_through_the_runner(self):
        # #1614 AC1, AC6: one runner command per suite, with a `--timeout` under the shell's
        # foreground limit, in place of the part loops. The Reviewer runs the runner too since
        # #1641, through the allowlist line `test_reviewer_check_forms.py` pins, with the parts
        # as its fallback, so its definition is not pinned here. #1855 AC4: the definitions are
        # the commands' one home; `CLAUDE.md` no longer repeats them (test_one_home_markers.py).
        texts = [(f"{name}.md Session Lifecycle", section(parse(name)[1], "Session Lifecycle"))
                 for name in ("implementer", "integrator")]
        for name, text in texts:
            for suite in (".agents/policy/tests", "tests"):
                with self.subTest(text=name, suite=suite):
                    timeouts = re.findall(rf"`python3 scripts/run_tests\.py -s {re.escape(suite)}"
                                          r" --timeout (\d+)(?: --quiet)?`", text)
                    self.assertEqual(len(timeouts), 1, text)
                    self.assertLess(int(timeouts[0]), 180)

    def test_the_roles_bound_their_output_and_the_lead_names_the_verifier(self):
        # #1857 AC3: each write or review role names `token-efficiency` once, where it runs
        # gates or investigates; the gate lines and Section 7 run the runner in its quiet mode
        # (#1915); the Lead's file names the verifier where the main session runs gates itself.
        for name in DEFINITIONS:
            _, body = parse(name)
            lines = [line for line in body.splitlines() if "`token-efficiency`" in line]
            with self.subTest(definition=name):
                self.assertEqual(len(lines), 1, lines)
                self.assertRegex(lines[0], r"\b(gates?|evidence|investigat\w*)\b")
        suites = (".agents/policy/tests", "tests")
        quiet = [f"`python3 scripts/run_tests.py -s {suite} --timeout 170 --quiet`"
                 for suite in suites]
        for name in ("implementer", "integrator"):
            lifecycle = section(parse(name)[1], "Session Lifecycle")
            for command in quiet:
                with self.subTest(definition=name, command=command):
                    self.assertIn(command, lifecycle)
        self.assertIn("`scripts/run_tests.py --quiet`",
                      section(parse("reviewer")[1], "Session Lifecycle"))
        rule = part(section(skill_text("agent-delivery"),
                            "7. Running Tickets in Parallel (Worktrees)"), "Local gates in parts")
        for command in quiet:
            with self.subTest(text="Section 7", command=command):
                self.assertIn(command, rule)
        # The Reviewer's runner options name the quiet flag its allowlist accepts (PR #1920).
        self.assertIn("`--exclude` and `--quiet` as a whole line", rule)
        verifier = [line for line in lead_text().splitlines() if "verifier" in line]
        self.assertEqual(len(verifier), 1, verifier)
        self.assertIn("`.claude/agents/verifier.md`", verifier[0])
        self.assertRegex(verifier[0], r"main session runs a gate itself")

    def test_template_adr_0057_amends_0050_and_is_indexed(self):
        decisions = AGENTS_DIR.parents[1] / ".agents" / "decisions"
        record = next(decisions.glob("0057-*.md")).read_text(encoding="utf-8")
        self.assertRegex(record, r"(?m)^\*\*Status\*\*: Accepted — Amends \[0050\]")
        old = next(decisions.glob("0050-*.md")).read_text(encoding="utf-8")
        self.assertRegex(old, r"(?m)^\*\*Amended by\*\*: .*\[0057\]")
        index = (decisions / "README.md").read_text(encoding="utf-8")
        self.assertRegex(index, r"(?m)^\| 0057 \|.*\| Accepted \(amends 0050\) \|")
        self.assertRegex(index, r"(?m)^\| 0050 \|.*amended by 0054, 0057")

    def test_the_local_gates_switch_is_read_from_the_base_where_the_reviewer_runs_gates(self):
        # template ADR 0050 (#507): with reviewer_local_gates false the Reviewer skips the full
        # local gate runs only on a head CI passed, reads the switch from the base, and still
        # runs the targeted checks CI does not.
        _, body = parse("reviewer")
        skill = skill_text("agent-delivery")
        loop = section(skill, "3. The Reviewer Loop")
        for name, text in (("reviewer.md", body), ("Section 3", loop)):
            with self.subTest(text=name):
                self.assertIsNotNone(text)
                self.assertIn("reviewer_local_gates", text)
                self.assertIn("git show origin/<base>:.agents/config.json", text)
                self.assertIn("template ADR 0050", text)
                self.assertIn("review_base.py", text)
        delta = section(body, "Re-review After a Verdict")
        self.assertIn("reviewer_local_gates", delta)

    def test_the_integrator_verifies_the_tip_from_ci_and_stops_on_a_red_one(self):
        # template ADR 0054 (#540): the tip check runs in every mode; the switch, read from the
        # sprint PR's base, only decides whether a gate is cited or also run locally.
        _, body = parse("integrator")
        skill = skill_text("agent-delivery")
        step3 = re.search(r"^3\. (.*?)(?=^4\. )", body, re.MULTILINE | re.DOTALL).group(1)
        roles = section(skill, CLOSING)
        # #1855 AC4: Section 14 (#1854) states the three conditions; step 3 points to their home.
        self.assertIn("step summary", roles)
        self.assertIn("`.github/`", roles)
        self.assertIn("`agent-delivery` Section 3, step 1", step3)
        self.assertNotIn("step summary", step3)
        for name, text in (("step 3", step3), ("Section 14", roles)):
            with self.subTest(text=name):
                self.assertIn("python3 scripts/tip_status.py <sprint-branch>", text)
                self.assertIn("reviewer_local_gates", text)
                self.assertIn("git show origin/<base>:.agents/config.json", text)
                self.assertIn("template ADR 0054", text)
                self.assertRegex(text, r"whatever `reviewer_local_gates`")
                self.assertRegex(text, r"[Ee]xit 1")
                self.assertRegex(text, r"[Ee]xit 2")
                self.assertRegex(text, r"(neither|never)[^.]*changelog PR[^.]*sprint PR")

    def test_the_sprint_pr_waits_for_the_gate_of_the_new_tip_and_cites_it(self):
        _, body = parse("integrator")
        skill = skill_text("agent-delivery")
        step6 = re.search(r"^6\. (.*?)(?=^7\. )", body, re.MULTILINE | re.DOTALL).group(1)
        self.assertIn("python3 scripts/tip_status.py <sprint-branch> --timeout 170", step6)
        self.assertRegex(step6, r"before opening the sprint PR|then open the sprint PR")
        self.assertRegex(step6, r"cit\w+ that run|that run's id")
        roles = section(skill, CLOSING)
        self.assertIn("--timeout 170", roles)
        self.assertRegex(roles, r"sprint PR body cites")

    def test_the_integrator_runs_sprint_integrate_preflight_and_verify(self):
        _, body = parse("integrator")
        self.assertIn("python3 scripts/sprint_integrate.py --preflight", body)
        step7 = re.search(r"^7\. (.*?)(?=^PR bodies)", body, re.MULTILINE | re.DOTALL).group(1)
        self.assertIn("python3 scripts/sprint_integrate.py --verify", step7)
        roles = section(skill_text("agent-delivery"), "2. Roles")
        self.assertIn("scripts/sprint_integrate.py --preflight", roles)
        self.assertIn("scripts/sprint_integrate.py --verify", roles)

    def test_a_gate_that_cannot_run_is_reported_as_not_run(self):
        # #563: a placeholder gate is never evidence, the template repository keeps its
        # placeholders on purpose, and a project with one has not finished setup.
        _, body = parse("integrator")
        roles = section(skill_text("agent-delivery"), CLOSING)
        for name, text in (("step 3", step(body, 3)), ("Section 14", roles)):
            with self.subTest(text=name):
                self.assertIn("{{PLACEHOLDER}}", text)
                self.assertRegex(text, r"as not run, never as passed")
                self.assertIn("whatever the switch says", text)
                self.assertRegex(text, r"[Ii]n the template repository \(it has "
                                       r"`scripts/install_migrations\.json`\)")
                self.assertIn("`README.md` lists under Template Integrity CI", text)
                self.assertRegex(text, r"[Ii]n a project, a placeholder means setup is unfinished"
                                       r"[^.]*(stop|stops) here")
                self.assertRegex(text, r"[Aa]n empty command is the project's choice")

    @unittest.skipIf(MISSING_TEMPLATE_SOURCES,
                     f"not a template checkout: {' and '.join(MISSING_TEMPLATE_SOURCES)} "
                     "missing, so README.md is the project's own")
    def test_the_template_readme_lists_template_integrity_ci(self):
        # #563: the gates a template-repository gate step points to; #1080: only a template
        # checkout has them, and a skip names the template source that is missing.
        readme = (AGENTS_DIR.parents[1] / "README.md").read_text(encoding="utf-8")
        self.assertIn("Template Integrity CI", readme)

    def test_the_integrator_reaches_the_tip_from_any_checkout(self):
        # #563: `pull` fails from the changelog branch or a detached worktree, the Lead's
        # checkout holds the sprint branch, and `gh pr create` needs a head when detached.
        _, body = parse("integrator")
        step6 = step(body, 6)
        roles = section(skill_text("agent-delivery"), CLOSING)
        self.assertNotIn("pull the sprint branch", step6)
        for name, text in (("step 6", step6), ("Section 14", roles)):
            with self.subTest(text=name):
                self.assertIn("git fetch origin <sprint-branch>", text)
                self.assertIn("git switch --detach origin/<sprint-branch>", text)
                self.assertIn("git rev-parse HEAD origin/<sprint-branch>", text)
                self.assertRegex(text, r"never `git pull`[^.]*`git switch <sprint-branch>`")
        self.assertIn("--head <sprint-branch>", step6)

    def test_each_exit_2_case_has_its_own_bounded_answer(self):
        # #563: the words the text keys on are the ones the script prints, a repeat is counted,
        # and a call reports a move only during its own read.
        _, body = parse("integrator")
        skill = skill_text("agent-delivery")
        roles = section(skill, CLOSING)
        for name, text in (("step 6", step(body, 6)), ("Section 14", roles)):
            with self.subTest(text=name):
                self.assertRegex(text, r"`PENDING:`[^.]*`ci_timeout_minutes` / 3 calls")
                self.assertRegex(text, r"`stale:`[^.]*repeat[^.]*once")
                self.assertRegex(text, r"`HEAD MOVED:`[^.]*(stop|stops)[^.]*no repeat")
                self.assertRegex(text, r"only during its own read")
                self.assertIn("`no push run`", text)
                self.assertRegex(text, r"`holds no successful`[^.]*stops? at once[^.]*no repeat")
                self.assertNotRegex(text, r"repeating the (foreground )?call while it exits 2")
        script = AGENTS_DIR.parents[1] / "scripts" / "tip_status.py"
        source = script.read_text(encoding="utf-8")
        for printed in ('print(f"PENDING: ', 'print(f"HEAD MOVED: ', 'f"stale: the newest ',
                        'print(f"PASSED: ',
                        'no push run of the Quality Gate on the branch yet',
                        'which proves nothing', 'holds no successful'):
            with self.subTest(printed=printed):
                self.assertIn(printed, source)
        # The Integrator's green tip moved from Section 7 to Section 11 (#1673).
        merging = section(skill, "11. Merging Ticket PRs and the Sprint Tip")
        self.assertRegex(merging, r"on exit 2 it runs it again with `--timeout 170`[^.]*bound")

    def test_the_sprint_pr_cites_where_the_closing_keyword_rules_are(self):
        # #563: the rules are in agile-workflow Section 3, not in git-orchestration Section 5.
        _, body = parse("integrator")
        skill = skill_text("agent-delivery")
        rules = section(skill_text("agile-workflow"), "3. Sprint Planning & Hierarchical Branching")
        self.assertRegex(rules, r"GitHub only acts on closing keywords[^.]*sprint PR into `dev`")
        self.assertIn("Board Status Flow", rules)
        for name, text in (("step 6", step(body, 6)), ("agent-delivery", skill)):
            with self.subTest(text=name):
                self.assertRegex(text, r"closing keyword rules[^.]{0,40}`agile-workflow` Section 3")
                self.assertNotRegex(text, r"closing keyword rules[^.]{0,40}`git-orchestration`")
        self.assertIn("Closes #<sprint issue>", step(body, 6))

    def test_the_ignored_runs_travel_with_the_tip_evidence(self):
        # template ADR 0056: the exception to "every other run passed", its limit, and the
        # PASSED line's ignored runs carried into the sprint PR.
        _, body = parse("integrator")
        roles = section(skill_text("agent-delivery"), CLOSING)
        for name, text in (("step 3", step(body, 3)), ("Section 14", roles)):
            with self.subTest(text=name):
                self.assertIn("template ADR 0056", text)
                self.assertRegex(text, r"non-gate run[^.]*`cancelled` with no jobs")
                self.assertRegex(text, r"may[^.]*that workflow never ran on the tip")
                self.assertRegex(text, r"`PASSED` line[^.]*ignored|ignored[^.]*`PASSED` line")
        self.assertRegex(step(body, 3), r"carry[^.]*sprint PR evidence")
        self.assertRegex(roles, r"carries[^.]*sprint PR evidence")
        self.assertRegex(step(body, 6), r"ignored runs of its `PASSED` line")

    def test_the_lead_starts_the_integrator_only_on_a_green_tip(self):
        skill = skill_text("agent-delivery")
        # The Integrator's green tip moved from Section 7 to Section 11 (#1673).
        parallel = section(skill, "11. Merging Ticket PRs and the Sprint Tip")
        lifecycle = section(skill, "9. Session Lifecycle")
        # #1284: the Claude Code adapter no longer restates the tip check; it points to the skill,
        # from the Lead's file since #1855.
        adapter = (AGENTS_DIR.parents[1] / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn(LEAD_PROCEDURE_POINTER, lead_text())
        self.assertNotIn("python3 scripts/tip_status.py <sprint-branch>", adapter + lead_text())
        for name, text in (("Section 11", parallel), ("Section 9", lifecycle)):
            with self.subTest(text=name):
                self.assertIn("python3 scripts/tip_status.py <sprint-branch>", text)
        self.assertRegex(parallel, r"re-runs? the failed job once")
        self.assertRegex(parallel, r"second failure stops the sprint[^.]*fixed or quarantined")

    def test_the_dispatch_pushes_the_ticket_branch(self):
        # #782: the board shows a ticket In progress once its branch is on origin, so the
        # Lead's dispatch creates it before the Implementer starts.
        parallel = section(skill_text("agent-delivery"), "7. Running Tickets in Parallel (Worktrees)")
        lead = re.search(r"^1\. \*\*The Lead\*\*.*?(?=^2\. )", parallel,
                         re.MULTILINE | re.DOTALL).group(0)
        # #1284: the Claude Code adapter no longer restates the dispatch; it points to the skill,
        # from the Lead's file since #1855.
        adapter = (AGENTS_DIR.parents[1] / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn(LEAD_PROCEDURE_POINTER, lead_text())
        self.assertNotIn("scripts/sprint_sync.py", adapter + lead_text())
        for name, text in (("Section 7 step 1", lead),):
            with self.subTest(text=name):
                self.assertIn("--ticket <n>", text)
                self.assertIn("python3 scripts/sprint_sync.py --issue <sprint-issue>", text)
                self.assertIn("In progress", text)

    def test_the_working_tree_rule_and_the_integrator_agree(self):
        text = (AGENTS_DIR.parents[1] / "AGENTS.md").read_text(encoding="utf-8")
        rule = next(l for l in text.splitlines() if l.startswith("- **Working tree state**"))
        self.assertIn("Integrator", rule)
        self.assertIn("template ADRs 0050 and 0054", rule)
        # #1854: the Integrator's sprint tip moved to Section 14.
        self.assertIn("`agent-delivery` Section 14", rule)
        self.assertIn("never limits an Implementer's local runs", rule)

    def test_integrator_lands_the_changelog_through_a_pr(self):
        _, body = parse("integrator")
        self.assertIn("docs/sprint-<N>-changelog", body)
        self.assertIn("docs(changelog)", body)
        self.assertIn("## [Unreleased]", body)
        self.assertRegex(body, r"[Nn]ever merge")
        self.assertRegex(body, r"never push to the sprint branch, `dev`,?\s+or `main`")

    def test_the_changelog_pr_switch_is_named_where_it_applies(self):
        # template ADR 0011 amendment (#227): `sprint_changelog_pr: false` skips step 4, and the
        # changelog is then written at release time from the PR bodies' `## Changelog` sections.
        _, body = parse("integrator")
        step4 = re.search(r"^4\. (.*?)(?=^5\. )", body, re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(step4, "integrator.md needs a step 4")
        self.assertIn("sprint_changelog_pr", step4.group(1))
        self.assertIn("release time", step4.group(1))
        skill = skill_text("agent-delivery")
        flow = section(skill, "5. Flow per Mode")
        self.assertIsNotNone(flow, "agent-delivery needs a '## 5. Flow per Mode' section")
        self.assertIn("sprint_changelog_pr", flow)
        self.assertIn("release time", flow)
        self.assertIn("## Changelog", flow)

    def test_integrator_names_the_issue_reference_and_the_project_fallback(self):
        # #459: PR Hygiene needs an issue line in the changelog PR body, and a token without
        # `read:project` cannot set the project.
        _, body = parse("integrator")
        skill = skill_text("agent-delivery")
        for name, text in (("integrator.md", body), ("agent-delivery", skill)):
            with self.subTest(text=name):
                self.assertIn("Refs #<sprint issue>", text)
                self.assertIn("read:project", text)
        step4 = re.search(r"^4\. (.*?)(?=^5\. )", body, re.MULTILINE | re.DOTALL).group(1)
        self.assertIn("Refs #<sprint issue>", step4)
        self.assertRegex(body, r"(?s)read:project.*Lead must add")

    def test_the_covering_scope_rule_is_pinned_in_the_skills_and_roles(self):
        # #458: reuse a covering scope; add one only with a reason, through the Lead.
        skills = SKILL.parents[1]
        git = skill_text("git-orchestration")
        for phrase in ("A scope names the area a change concerns, not the file",
                       "Reuse first: pick the listed scope whose meaning covers the area",
                       "`git log --format=%s -- <file>`",
                       "no synonym and no narrower duplicate",
                       "with the reason stated in the PR that adds it",
                       "Never substitute a scope with a different meaning just to pass the check",
                       "the Implementer stops and reports the scope it needs",
                       "(`git_scopes` is protected)",
                       "a PR that adds a duplicate scope, as findings"):
            with self.subTest(skill="git-orchestration", phrase=phrase):
                self.assertIn(phrase, git)
        delivery = skill_text("agent-delivery")
        self.assertIn("an Implementer reports that no listed scope covers its area", delivery)
        self.assertIn("Never add a synonym or a narrower duplicate", delivery)
        _, implementer = parse("implementer")
        self.assertIn("stop and report the scope you need with its reason", implementer)
        _, reviewer = parse("reviewer")
        self.assertIn("a PR that adds a scope duplicating a listed one, are findings", reviewer)

    def test_the_changelog_pr_changes_only_unreleased_in_changelog_md(self):
        # #460: the changelog PR changes CHANGELOG.md only, its entries go under
        # `## [Unreleased]` only, and a roadmap or other document update is a separate PR.
        _, body = parse("integrator")
        step4 = re.search(r"^4\. (.*?)(?=^5\. )", body, re.MULTILINE | re.DOTALL).group(1)
        skill = skill_text("agent-delivery")
        for name, text in (("integrator.md step 4", step4), ("agent-delivery", skill)):
            with self.subTest(text=name):
                self.assertIn("The changelog PR changes `CHANGELOG.md` only", text)
                self.assertIn("under `## [Unreleased]` only", text)
                self.assertRegex(text, r"roadmap or other document update goes in a separate PR")
                self.assertIn("scripts/pr_checks.py", text)

    def test_integrator_step4_checks_the_changelog_commit_for_base_conflicts(self):
        # #1418: the conflict with the sprint PR's base is caught on the local
        # changelog commit, before the branch is pushed; the route is the Lead's.
        _, body = parse("integrator")
        step4 = re.search(r"^4\. (.*?)(?=^5\. )", body, re.MULTILINE | re.DOTALL).group(1)
        bullets = re.findall(r"^   - (.*)$", step4, re.MULTILINE)
        commit = next(i for i, b in enumerate(bullets) if "`docs(changelog)` commit" in b)
        push = next(i for i, b in enumerate(bullets) if b.startswith("push the branch"))
        check = [b for b in bullets[commit + 1:push] if "sprint_integrate.py --conflicts" in b]
        self.assertEqual(len(check), 1, "step 4 needs a --conflicts bullet between the commit and the push")
        self.assertIn("python3 scripts/sprint_integrate.py --conflicts --base origin/<base>", check[0])
        self.assertRegex(check[0], r"exit 1")
        self.assertRegex(check[0], r"report[^.]*Lead")
        self.assertIn("`git-orchestration` Section 6", check[0])

    def test_the_signal_denial_is_named_in_full_and_the_guard_is_independent(self):
        root = AGENTS_DIR.parents[1]
        agents = (root / "AGENTS.md").read_text(encoding="utf-8")
        claude = (root / "CLAUDE.md").read_text(encoding="utf-8")
        for phrase in ("`skill`", "`killall5`", "privilege runners"):
            with self.subTest(text="AGENTS.md", phrase=phrase):
                self.assertIn(phrase, agents)
        # #1855 AC4: `AGENTS.md` Section 9 is the list's one home; `CLAUDE.md` points there.
        self.assertNotIn("`killall5`", claude)
        self.assertRegex(claude, r"signal commands[^.]*`AGENTS\.md` Section 9")
        self.assertRegex(claude, r"independently of `stop_gate`")

    def test_the_worktree_fallback_is_stated_once_with_its_check_and_enforcer(self):
        root = AGENTS_DIR.parents[1]
        refs = root / ".agents" / "skills" / "agent-delivery" / "references"
        rule = (refs / "7-running-tickets-in-parallel.md").read_text(encoding="utf-8")
        paragraph = part(rule, "Isolation the runtime does not enforce")
        self.assertIsNotNone(paragraph, "Section 7 needs an 'Isolation the runtime does not enforce' part")
        for phrase in ("git worktree add", "absolute path", "git worktree list", "Before it records the session",
                       "rev-parse --abbrev-ref HEAD", "runtime adapter", "one worktree per ticket"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, paragraph)
        table = (refs / "13-session-rules-and-their-enforcers.md").read_text(encoding="utf-8")
        self.assertRegex(table, r"\| Two agents never share a checkout[^\n]*Section 7[^\n]*\|")
        implementer = (AGENTS_DIR / "implementer.md").read_text(encoding="utf-8")
        self.assertIn("isolation: worktree", implementer)

    def test_the_cleanup_has_one_path_that_deletes_the_runtime_branch(self):
        # #744, #750: `git worktree remove <path>` leaves `worktree-agent-<id>` behind.
        root = AGENTS_DIR.parents[1]
        refs = root / ".agents" / "skills" / "agent-delivery" / "references"
        # #1854: Section 7 step 6 says when and points to Section 9, the commands' one home.
        texts = {
            "lead.md": lead_text(),
            "agent-delivery Section 9": (refs / "9-session-lifecycle.md").read_text(encoding="utf-8"),
            "agile-workflow Section 3": section(skill_text("agile-workflow"),
                                                "3. Sprint Planning & Hierarchical Branching"),
        }
        for name, text in texts.items():
            with self.subTest(text=name):
                self.assertIn("python3 scripts/agents_clean.py --apply", text)
                self.assertNotIn("git worktree remove <path>", text)
        lifecycle = texts["agent-delivery Section 9"]
        self.assertRegex(lifecycle, r"`git worktree remove`[^.]*`worktree-agent-<id>`")
        self.assertIn("phase boundary", lifecycle)
        start = texts["agile-workflow Section 3"]
        self.assertLess(start.index("python3 scripts/agents_clean.py --apply"),
                        start.index("python3 scripts/sprint_preflight.py <sprint-issue>"))
        self.assertIn("agents_clean.py --check", start)
        self.assertIn("git worktree unlock", start)

    def test_who_runs_the_cleanup_depends_on_the_claude_code_sandbox(self):
        # #1721, template ADR 0076: the sandbox block ships off, and the Lead runs --apply from
        # the main checkout as before; with the block on, `.git/worktrees/` is read-only and
        # --apply half-removes worktrees, so the maintainer runs it outside Claude Code and
        # the Lead runs the dry run and --check and asks for it.
        root = AGENTS_DIR.parents[1]
        refs = root / ".agents" / "skills" / "agent-delivery" / "references"
        lifecycle = (refs / "9-session-lifecycle.md").read_text(encoding="utf-8")
        home = part(lifecycle, "One cleanup path")
        for phrase in ("template ADR 0076", "With the template's block off",
                       "the Lead runs it from the main checkout", "With the block on",
                       "half-removes", "the maintainer runs it from the main checkout in a "
                       "terminal outside Claude Code, never in a sandboxed session",
                       "the Lead runs only the dry run", "phase-boundary message"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, home)
        self.assertNotIn("never an agent", home)
        # The Claude Code pointers name both cases; Antigravity's adapter has no such sandbox.
        texts = {
            "lead.md": lead_text(),
            "agent-delivery Section 9": lifecycle,
            "agile-workflow Section 3": section(skill_text("agile-workflow"),
                                                "3. Sprint Planning & Hierarchical Branching"),
        }
        for name, text in texts.items():
            with self.subTest(text=name):
                first = text.index("agents_clean.py --apply")
                near = text[max(0, first - 300):first + 300]
                for word in ("Lead", "maintainer"):
                    self.assertIn(word, near)
        gemini = (root / "GEMINI.md").read_text(encoding="utf-8")
        self.assertNotIn("maintainer's `python3 scripts/agents_clean.py --apply`", gemini)

    def test_the_lead_cleans_up_after_each_merge_and_lists_the_merged_heads(self):
        # #786: after each merge, each recorded stop and before the Integrator, the Lead runs
        # --apply (or asks the maintainer for it under the Claude Code sandbox, #1721) then
        # --check; the merged ticket heads on origin are only ever listed.
        # #1854: Section 7 step 6 says when and points to Section 9, which states the commands.
        refs = SKILL.parent / "references"
        texts = {"Section 7": (refs / "7-running-tickets-in-parallel.md").read_text(encoding="utf-8"),
                 "Section 9": (refs / "9-session-lifecycle.md").read_text(encoding="utf-8")}
        apply, check = "python3 scripts/agents_clean.py --apply", "python3 scripts/agents_clean.py --check"
        for name, text in texts.items():
            with self.subTest(section=name):
                for moment in ("after each merge", "each recorded stop", "before the Integrator"):
                    self.assertIn(moment, text)
        self.assertIn("Section 9, One cleanup path", texts["Section 7"])
        lifecycle = texts["Section 9"]
        self.assertIn(apply, lifecycle)
        self.assertIn(check, lifecycle[lifecycle.index(apply):], "--check runs after --apply")
        self.assertIn("agents_clean.py --remote", lifecycle)
        merge = part(lifecycle, "Remote ticket heads")
        self.assertIn("leased at the merged commit", merge)
        self.assertIn("--force-with-lease", merge)
        self.assertIn("--remote --delete --sprint", merge)
        self.assertNotIn("git push origin --delete", merge)
        self.assertIn("AGENTS.md` Section 5", merge)

    FINAL_LISTING = "python3 scripts/agents_clean.py --remote --sprint <sprint issue>"
    FINAL_DELETE = "python3 scripts/agents_clean.py --remote --delete --sprint <sprint issue>"

    @staticmethod
    def final_cleanup_problems(name, text, phrases):
        """One line per phrase of `phrases` that `text`, the file `name`, lacks."""
        return [f"{name} lacks {phrase!r}" for phrase in phrases if phrase not in text]

    def final_cleanup_texts(self):
        """{file: (text, phrases)}: the Integrator's definition and `agent-delivery` Section 9,
        Remote ticket heads (Section 7 item 6 until #1854), each with what its final cleanup must
        name (#1192, #1317)."""
        root = AGENTS_DIR.parents[1]
        section_9 = SKILL.parent / "references" / "9-session-lifecycle.md"
        remote = part(section_9.read_text(encoding="utf-8"), "Remote ticket heads")
        integrator = AGENTS_DIR / "integrator.md"
        return {
            str(integrator.relative_to(root)): (integrator.read_text(encoding="utf-8"),
                                                (self.FINAL_LISTING, "### Final cleanup")),
            f"{section_9.relative_to(root)} Remote ticket heads": (
                remote or "", (self.FINAL_LISTING, "### Final cleanup", self.FINAL_DELETE)),
        }

    def test_the_final_cleanup_lists_the_sprint_heads_in_each_file(self):
        # #1192, #1317 AC11: the Integrator lists the sprint's merged heads with --sprint into
        # `### Final cleanup`, and Section 7 item 6 also names the delete the Lead runs (AC13).
        for name, (text, phrases) in self.final_cleanup_texts().items():
            with self.subTest(file=name):
                self.assertEqual(self.final_cleanup_problems(name, text, phrases), [])

    def test_a_file_without_the_final_cleanup_is_named(self):
        for name, (text, phrases) in self.final_cleanup_texts().items():
            for phrase in phrases:
                with self.subTest(file=name, phrase=phrase):
                    problems = self.final_cleanup_problems(name, text.replace(phrase, ""), phrases)
                    self.assertEqual(problems, [f"{name} lacks {phrase!r}"])

    def test_the_parallel_implementer_limit_is_a_setting_with_its_basis(self):
        root = AGENTS_DIR.parents[1]
        rule = (root / ".agents" / "skills" / "agent-delivery" / "references"
                / "7-running-tickets-in-parallel.md").read_text(encoding="utf-8")
        for phrase in ("`max_parallel_implementers`", "at most", "CI runner capacity", "review capacity",
                       "token budget", "arXiv 2607.04697", "41.7%", "19.8%",
                       "Start with 3-5 teammates", "https://code.claude.com/docs/en/agent-teams",
                       "one ticket through review"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase.lower(), rule.lower())
        # The template ships 3; an installed project sets its own limit (#1618).
        limit = json.loads((root / ".agents" / "config.json").read_text())["max_parallel_implementers"]
        self.assertIsInstance(limit, int)
        self.assertGreaterEqual(limit, 1)
        if not MISSING_TEMPLATE_SOURCES:
            self.assertEqual(limit, 3)
        # The rule is stated once: no other rules file hard-codes a count (ADRs keep their history).
        files = [root / "AGENTS.md", root / "CLAUDE.md", LEAD_FILE, *AGENTS_DIR.glob("*.md"),
                 *(root / ".agents" / "skills").glob("*/SKILL.md"),
                 *(root / ".agents" / "skills").glob("*/references/*.md")]
        for path in files:
            with self.subTest(path=str(path.relative_to(root))):
                text = path.read_text(encoding="utf-8")
                self.assertNotRegex(text, r"(?i)up to (three|3)\b[^.\n]*(at once|in parallel|tickets|implementers)")
                self.assertNotRegex(text, r"(?i)at most (three|3) tickets")
        capacity = section(skill_text("agile-workflow"), "3. Sprint Planning & Hierarchical Branching")
        line = next(l for l in capacity.splitlines() if l.startswith("Capacity rule:"))
        self.assertIn("`max_parallel_implementers`", line)
        self.assertNotRegex(line, r"(?i)\b(three|3) tickets")
        for path in (LEAD_FILE, AGENTS_DIR / "implementer.md"):
            self.assertIn("max_parallel_implementers", path.read_text(encoding="utf-8"))

    def test_every_round_is_detached_and_creates_no_branch(self):
        # #747 item 4: `git switch -c <branch> origin/<branch>` fails while round 1's local ref
        # exists, and the improvised branches it led to outlived their worktrees. #937 item 4:
        # round 1 kept the ticket branch checked out, a stale ref the janitor could not judge,
        # so round 1 is detached too (template ADR 0067).
        _, body = parse("implementer")
        roles = section(skill_text("agent-delivery"), "8. Sessions per Unit of Work")
        self.assertNotIn("Check out the existing ticket branch", body)
        self.assertNotIn("Create the ticket branch", body)
        self.assertRegex(step(body, 3), r"`git switch --detach origin/<branch>`")
        self.assertRegex(step(body, 3), r"HEAD:refs/heads/<branch>")
        for name, text in (("implementer.md", body), ("Section 8", roles)):
            with self.subTest(text=name):
                self.assertRegex(text, r"[Ee]very (Implementer )?round, round 1 included,[^.]*"
                                       r"`git switch --detach origin/<branch>`")
                self.assertRegex(text, r"never create[s]? a (local )?(ticket )?branch")
                self.assertNotRegex(text, r"git switch -c <type>/ticket")
                for command in ("git switch -c", "git checkout -b"):
                    self.assertIn(command, text)
        # The push and its check live in Section 8; the definition points there (#586).
        self.assertIn("git push origin HEAD:refs/heads/<branch>", roles)
        self.assertRegex(body, r"push with the explicit ref of `agent-delivery` Section 8")

    def test_the_implementer_pushes_each_green_slice(self):
        # #936: five of 13 downstream sessions hit the turn cap before their PR, two with
        # nothing pushed; commits and the push came last (template ADR 0067).
        _, body = parse("implementer")
        atomic = (SKILL.parents[1] / "git-orchestration" / "references"
                  / "1-atomic-commit-principle.md").read_text(encoding="utf-8")
        for name, text in (("implementer.md", body), ("git-orchestration Section 1", atomic)):
            with self.subTest(text=name):
                self.assertRegex(text, r"commit[^.]*each file once its red-green cycle passes")
                self.assertRegex(text, r"push[^.]*ticket branch after each green slice")
                self.assertRegex(text, r"[Bb]isectability[^.]*per green slice")

    def test_the_implementer_turn_budget_is_200(self):
        fields, _ = parse("implementer")
        self.assertEqual(fields["maxTurns"], "200")
        record = next((AGENTS_DIR.parents[1] / ".agents" / "decisions").glob("0067-*.md"))
        text = record.read_text(encoding="utf-8")
        for needle in ("maxTurns", "200", "160", "push", "green slice"):
            self.assertIn(needle, text)
        index = (record.parent / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"./{record.name}", index)

    def test_the_reviewer_turn_budget_is_75(self):
        # #1849 AC6: the red-on-base run and the claims table are must-do work, so the cap
        # grows from 60 to 75, and CLAUDE.md names the same cap.
        fields, _ = parse("reviewer")
        self.assertEqual(fields["maxTurns"], "75")
        adapter = (AGENTS_DIR.parents[1] / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertRegex(adapter, r"`maxTurns` \(the reviewer's: 75\)")

    def test_section_8_states_how_a_capped_implementer_is_finished(self):
        # #936 item 3: resume once with a fixed message when work is uncommitted; a fresh
        # session from the branch when everything is pushed; the Lead checks the worktree.
        roles = section(skill_text("agent-delivery"), "8. Sessions per Unit of Work")
        self.assertRegex(roles, r"stopped at its (turn )?cap[^.]*uncommitted[^.]*resume[sd]? "
                                r"(it )?once")
        self.assertRegex(roles, r"checkpoint-then-finish")
        self.assertRegex(roles, r"everything pushed[^.]*fresh session[^.]*branch")
        self.assertRegex(roles, r"Lead checks the worktree's status after every Implementer report")

    def test_the_disproof_path_and_its_exclusions(self):
        # #766, template ADR 0066: an Implementer may answer a finding with a disproof; the
        # Reviewer re-runs the command on the head and the pasted output is never evidence;
        # security, data-loss and protected-path findings stay fix-or-escalate; a mismatch counts.
        _, implementer = parse("implementer")
        _, reviewer = parse("reviewer")
        loop = section(skill_text("agent-delivery"), "3. The Reviewer Loop")
        delta = section(reviewer, "Re-review After a Verdict")
        table = (SKILL.parent / "references" / "10-rules-and-their-enforcers.md").read_text(encoding="utf-8")
        record = next((AGENTS_DIR.parents[1] / ".agents" / "decisions").glob("0066-*.md")).read_text(encoding="utf-8")
        self.assertRegex(record, r"(?m)^\*\*Status\*\*: Accepted")
        for name, text in (("Section 3", loop), ("implementer.md", implementer), ("reviewer delta", delta),
                           ("decision record", record)):
            with self.subTest(text=name):
                self.assertIn("disproof", text.lower())
                self.assertRegex(text, r"(?i)security.*data-loss.*protected-path")
                self.assertRegex(text, r"re-run[s]? the disproof command")
                self.assertRegex(text, r"pasted output is never evidence")
        for name, text in (("Section 3", loop), ("reviewer delta", delta)):
            with self.subTest(text=name):
                self.assertRegex(text, r"withdraw[s]? the finding")
                self.assertRegex(text, r"differs when the Reviewer runs it")
        self.assertIn("max_review_iterations", loop)
        self.assertRegex(table, r"\|.*[Dd]isproof.*Section 3.*\|.*None")
        self.assertIn("template ADR 0066", loop)

    def test_the_write_roles_declare_their_tools_without_web_tools(self):
        # #950, template ADR 0069: a role that can push holds no tool that reads the web, so a
        # prompt injection from a web page never reaches a session that writes to the
        # repository (Meta's Agents Rule of Two). An omitted `tools` inherits every tool.
        for name in WRITE_ROLES:
            with self.subTest(definition=name):
                fields, _ = parse(name)
                self.assertIn("tools", fields, f"{name}.md declares no tool list")
                tools = [tool.strip() for tool in fields["tools"].split(",")]
                self.assertTrue(set(WRITE_ROLE_TOOLS) <= set(tools),
                                f"{name}.md lacks a tool its steps use")
                for tool in tools:
                    self.assertNotIn(tool, WEB_TOOLS)
                    self.assertFalse(tool.startswith("mcp__"), f"{name}.md lists {tool}")
                    self.assertNotIn("*", tool)

    def test_a_write_role_asks_the_lead_for_research(self):
        # #950: research reaches a role that can push only as a brief from a read-only session,
        # and #1017: that session is the shipped `researcher` definition.
        roles = section(skill_text("agent-delivery"), "2. Roles")
        self.assertIn("template ADR 0069", roles)
        self.assertRegex(roles, r"write-capable role[^.]*asks the Lead for (the )?research")
        self.assertRegex(roles, r"Lead runs it in a read-only session[^.]*passes [^.]*in a brief")
        self.assertRegex(roles, r"read-only session, the `researcher` agent")

    def test_the_researcher_holds_web_and_read_tools_only(self):
        # #1017: the research session reads the web, so it lists no tool that writes a file,
        # runs a shell, starts another session, or pushes. With no shell it needs no
        # `read_only_agents` entry. An omitted `tools` inherits every tool.
        fields, body = parse(RESEARCHER)
        self.assertEqual(fields.get("name"), RESEARCHER)
        self.assertIn("tools", fields, "researcher.md declares no tool list")
        tools = [tool.strip() for tool in fields["tools"].split(",")]
        self.assertEqual(sorted(tools), sorted(RESEARCHER_TOOLS))
        for needle in ("untrusted", "template ADR 0069", "source URL"):
            with self.subTest(needle=needle):
                self.assertIn(needle, body)

    def test_setup_offers_a_sandbox_allowlist_and_states_its_limits(self):
        # #950: an opt-in network allowlist for the shell of write roles, with what it misses;
        # #1017: a reference file the index lists and Section 2 points to, and every item of
        # what it does not cover cites the sandboxing page.
        setup = SKILL.parents[1] / "setup"
        reference = setup / "references" / "11-sandbox-network-allowlist.md"
        self.assertTrue(reference.is_file(), "setup has no sandbox allowlist reference file")
        text = reference.read_text(encoding="utf-8")
        self.assertRegex(text, r"\A## 11\. Optional Sandbox Network Allowlist for Write Roles\n")
        for needle in ("opt-in", "template ADR 0069", '"enabled": true', '"allowedDomains"',
                       '"allowUnsandboxedCommands": false', '"failIfUnavailable": true',
                       "What it does not cover", "WebFetch", "per subagent", "MCP servers",
                       "Windows"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        index = (setup / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Section 11, Optional sandbox network allowlist for write roles: "
                      "`references/11-sandbox-network-allowlist.md`.", index)
        self.assertNotIn("## Optional Sandbox Network Allowlist", index)
        section_2 = (setup / "references" / "2-write-agents-config.md").read_text(encoding="utf-8")
        self.assertIn("`setup` Section 11", section_2)
        limits = text.split("**What it does not cover**:", 1)[1]
        items = re.findall(r"(?m)^- (.*)$", limits)
        self.assertTrue(items, "the sandbox reference lists nothing it does not cover")
        for item in items:
            with self.subTest(item=item[:40]):
                self.assertIn("https://code.claude.com/docs/en/sandboxing", item)

    def test_template_adr_0069_records_the_write_role_tools_and_is_indexed(self):
        decisions = AGENTS_DIR.parents[1] / ".agents" / "decisions"
        record = next(decisions.glob("0069-*.md"))
        text = record.read_text(encoding="utf-8")
        # #1392 AC4: accepted from its merged code, with the date.
        self.assertRegex(text, r"(?m)^\*\*Status\*\*: Accepted \(2026-12-15\b")
        for needle in ("Rule of Two", "prompt injection", "WebFetch", "WebSearch",
                       "implementer.md", "integrator.md", "research"):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        index = (decisions / "README.md").read_text(encoding="utf-8")
        # The index row carries the status the ADR file gives (#1392 AC4).
        self.assertRegex(index, rf"(?m)^\| 0069 \| \[[^]]+\]\(\./{record.name}\) \| Accepted \| ")

    def test_template_adr_index_rows_carry_the_status_of_their_files(self):
        decisions = AGENTS_DIR.parents[1] / ".agents" / "decisions"
        """Every ADR file has exactly one index row, and every row has a file (#1004).

        The comparison rule: the first word of the file's `**Status**:` line
        (`Accepted`, `Proposed`; the rest is a note such as `Accepted -- Amends
        ...` or a date) must be the first word of the row's Status cell, whose
        own notes (`amended by 0061`) are free text; and each ADR the file's
        `**Amended by**:` line links must appear in the row after `amended by`.
        """
        index = (decisions / "README.md").read_text(encoding="utf-8")
        rows = re.findall(r"(?m)^\| (\d{4}) \|", index)
        files = sorted(p.name[:4] for p in decisions.glob("[0-9][0-9][0-9][0-9]-*.md"))
        for number in sorted(set(rows) | set(files)):
            with self.subTest(adr=number):
                self.assertEqual(rows.count(number), 1,
                                 f"ADR {number} has {rows.count(number)} index rows, expected 1")
                self.assertIn(number, files, f"index row {number} has no file in {decisions}")
        for number in files:
            record = next(decisions.glob(f"{number}-*.md"))
            text = record.read_text(encoding="utf-8")
            status = re.search(r"(?m)^\*\*Status\*\*: (\w+)", text)
            amended_by = re.search(r"(?m)^\*\*Amended by\*\*: (.+)$", text)
            row = re.search(rf"(?m)^\| {number} \|.*$", index)
            with self.subTest(record=record.name):
                self.assertIsNotNone(status)
                self.assertIsNotNone(row)
                self.assertRegex(row.group(0), rf"\| {status.group(1)}\b")
                if amended_by:
                    for later in re.findall(r"\[(\d{4})\]", amended_by.group(1)):
                        self.assertIn(later, row.group(0).split("amended by", 1)[-1])

    @runtime_table.skip_unless_listed("grok")
    @unittest.skipUnless((AGENTS_DIR.parents[1] / GROK_ADAPTER).is_file(),
                         "no Grok adapter rule in this project yet")
    def test_grok_adapter_keeps_no_stale_verdict_denial(self):
        adapter = (AGENTS_DIR.parents[1] / GROK_ADAPTER).read_text(encoding="utf-8")
        self.assertIn("## Role definitions and the launch route", adapter)
        self.assertIsNone(STALE_VERDICT_DENIAL.search(adapter),
                          f"stale verdict denial in {GROK_ADAPTER}")

    def test_docs_describe_the_launcher_and_do_not_deny_launched_verdicts(self):
        root = AGENTS_DIR.parents[1]
        stale = STALE_VERDICT_DENIAL
        for rel in (".agents/skills/agent-delivery/references/2-roles.md",
                    ".agents/skills/agent-delivery/references/3-the-reviewer-loop.md",
                    ".agents/skills/agent-delivery/references/7-running-tickets-in-parallel.md",
                    ".agents/skills/agent-delivery/references/8-sessions-per-unit-of-work.md",
                    ".agents/skills/agent-delivery/references/9-session-lifecycle.md",
                    ".agents/skills/agent-delivery/references/10-rules-and-their-enforcers.md",
                    ".agents/skills/agent-delivery/references/13-session-rules-and-their-enforcers.md"):
            with self.subTest(path=rel):
                text = (root / rel).read_text(encoding="utf-8")
                self.assertIsNone(stale.search(text), f"stale verdict denial in {rel}")
        reviewer_loop = (root / ".agents" / "skills" / "agent-delivery" / "references"
                         / "3-the-reviewer-loop.md").read_text(encoding="utf-8")
        self.assertIn("recorded `REVIEW-VERDICT`", reviewer_loop)
        self.assertIn("scripts/agent_launch.py", reviewer_loop)

    @unittest.skipUnless(TEMPLATE_CI.exists() and TEMPLATE_README.exists(),
                         "not the template repository")
    def test_the_template_readme_does_not_deny_launched_verdicts(self):
        text = TEMPLATE_README.read_text(encoding="utf-8")
        self.assertIsNone(STALE_VERDICT_DENIAL.search(text), "stale verdict denial in README.md")


def grok_rules(body):
    """The `- **<Key>**: <text>` lines of a generated Grok role's `## Under Grok Build` section."""
    under = section(body, "Under Grok Build")
    if under is None:
        raise AssertionError("no '## Under Grok Build' section")
    return dict(re.findall(r"(?m)^- \*\*([^*]+)\*\*: (.*)$", under))


def tool_list(fields):
    """The tool names of a `tools` value, or None when the definition sets none (every tool)."""
    if "tools" not in fields:
        return None
    return [tool.strip() for tool in fields["tools"].split(",")]


@unittest.skipUnless(AGENTS_DIR.is_dir(), "project has no .claude/agents directory")
@runtime_table.skip_unless_listed("grok")
class GrokAgentDefinitionTest(unittest.TestCase):
    """#1232: each role is a Grok Build agent type, generated from its Claude Code definition."""

    def roles(self):
        return sorted(path.stem for path in AGENTS_DIR.glob("*.md"))

    def test_each_role_has_a_generated_grok_definition(self):
        # AC1: the role's prompt body under a generated header, never edited by hand.
        self.assertIn("reviewer", self.roles())
        for name in self.roles():
            with self.subTest(role=name):
                path = GROK_AGENTS_DIR / f"{name}.md"
                self.assertTrue(path.is_file(), f".grok/agents/{name}.md is not generated")
                fields, body = parse(name, GROK_AGENTS_DIR)
                source, source_body = parse(name)
                self.assertEqual(fields["name"], source["name"])
                self.assertEqual(fields["description"], source["description"])
                self.assertEqual(fields.get("tools"), source.get("tools"))
                self.assertIn(f"{GROK_MARKER}{name}.md", body)
                self.assertTrue(body.endswith(source_body), f"{name}: the prompt body differs")

    def test_the_frontmatter_holds_only_documented_fields_each_citing_the_guide(self):
        # AC1: each field cites the guide line that documents it.
        for name in self.roles():
            with self.subTest(role=name):
                fields, body = parse(name, GROK_AGENTS_DIR)
                self.assertLessEqual(set(fields), set(GROK_FIELDS))
                frontmatter = grok_rules(body)["Frontmatter"]
                self.assertIn("~/.grok/docs/user-guide/", frontmatter)
                for key in fields:
                    self.assertIn(f"`{key}` (G/{GROK_FIELDS[key]}", frontmatter)

    def test_the_reviewer_and_the_verifier_run_commands_but_edit_no_file(self):
        # AC1: the Reviewer and the Verifier read and run shell commands but cannot edit files.
        for name in ("reviewer", "verifier"):
            with self.subTest(role=name):
                fields, body = parse(name, GROK_AGENTS_DIR)
                tools = tool_list(fields)
                self.assertIsNotNone(tools, f"{name}: no tools list gives every tool")
                self.assertTrue({"Bash", "Read"} <= set(tools))
                self.assertFalse(set(EDIT_TOOLS) & set(tools))
                read_only = grok_rules(body)["Read-only"]
                self.assertIn("no file-edit tool", read_only)
                self.assertIn("never change a file", read_only)

    def test_the_write_roles_are_told_how_they_get_their_worktree(self):
        # AC1: no agent definition sets a default isolation in the guide (`default_isolation` is
        # a persona field), so the rule tells the Lead to pass `isolation: worktree`, and to make
        # the worktree itself where the spawn tool offers no such parameter (grok 2.0.15).
        for name in WRITE_ROLES:
            with self.subTest(role=name):
                fields, body = parse(name, GROK_AGENTS_DIR)
                self.assertTrue(set(WRITE_ROLE_TOOLS) <= set(tool_list(fields)))
                worktree = grok_rules(body)["Worktree"]
                for phrase in ("`default_isolation`", "G/16-subagents.md:109",
                               "`isolation: worktree`", "G/16-subagents.md:155",
                               "git worktree add", "check that `git worktree list` shows that path",
                               "`agent-delivery` Section 7, Isolation the runtime does not enforce",
                               ".grok/rules/grok-adapter.md"):
                    self.assertIn(phrase, worktree)
                # #1392 AC8: the spawn tool grok 2.0.15 offers is `Task` (#1429 live check).
                self.assertIn("`Task`", worktree)
                self.assertIn("`Task`", grok_rules(body)["Frontmatter"])

    def test_the_researcher_holds_no_shell(self):
        # AC1: the Researcher gets no shell, and its worktree rule asks for no command.
        fields, body = parse(RESEARCHER, GROK_AGENTS_DIR)
        tools = tool_list(fields)
        self.assertIsNotNone(tools)
        self.assertNotIn("Bash", tools)
        self.assertFalse(set(EDIT_TOOLS) & set(tools))
        rules = grok_rules(body)
        self.assertIn("no shell", rules["Worktree"])
        self.assertNotIn("check that `git worktree list`", rules["Worktree"])
        self.assertIn("run no shell command", rules["Read-only"])

    def test_each_definition_states_its_turn_limit(self):
        # The guide has a turn limit only for a headless run (G/14-headless-mode.md:62).
        for name in self.roles():
            with self.subTest(role=name):
                source, _ = parse(name)
                _, body = parse(name, GROK_AGENTS_DIR)
                turns = grok_rules(body)["Turn limit"]
                self.assertIn("G/14-headless-mode.md:62", turns)
                if "maxTurns" in source:
                    self.assertIn(f"{source['maxTurns']} turns", turns)
                    # #1392 AC7: in the unit the turn-budget hook counts, and what the guide's
                    # `--max-turns` counts, said truthfully (G/14-headless-mode.md:315-318).
                    self.assertIn("one assistant message", turns)
                    self.assertIn(".agents/policy/turn_budget.py", turns)
                    self.assertIn("G/14-headless-mode.md:315-318", turns)
                    self.assertNotIn("tool calls", turns)

    def test_each_definition_points_to_the_grok_rule(self):
        for name in self.roles():
            with self.subTest(role=name):
                _, body = parse(name, GROK_AGENTS_DIR)
                self.assertIn(".grok/rules/grok-adapter.md", grok_rules(body)["Adapter"])

    def test_the_check_passes_on_this_checkout(self):
        result = subprocess.run([str(SYNC), "--check"], capture_output=True, text=True,
                                timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(".grok/agents/ matches .claude/agents/", result.stdout)

    def test_the_generated_reviewer_is_the_type_grok_names_in_its_payloads(self):
        # AC2: a project agent's `subagentType` is its frontmatter name, bare: the live capture
        # spawned `.grok/agents/scribe.md` (`name: scribe`) and every payload of that subagent
        # says `scribe`. So the generated Reviewer's calls carry `reviewer`, which is in
        # review_agents (its verdict is recorded) and read_only_agents (the allowlist holds).
        payloads = json.loads(GROK_SUBAGENT_FIXTURE.read_text(encoding="utf-8"))["payloads"]
        spawned = payloads["spawn_subagent PreToolUse"]["toolInput"]["subagent_type"]
        self.assertEqual(spawned, "scribe")
        for event in ("SubagentStart", "subagent PreToolUse", "SubagentStop"):
            with self.subTest(event=event):
                self.assertEqual(payloads[event]["subagentType"], spawned)
        name = parse("reviewer", GROK_AGENTS_DIR)[0]["name"]
        config = json.loads((AGENTS_DIR.parents[1] / ".agents" / "config.json")
                            .read_text(encoding="utf-8"))
        self.assertIn(name, config["review_agents"])
        self.assertIn(name, config["read_only_agents"])
        sys.path.insert(0, str(POLICY_DIR))
        import adapter_grok
        root = str(AGENTS_DIR.parents[1])
        decisions = {}
        for agent in (name, spawned):
            payload = copy.deepcopy(payloads["subagent PreToolUse"])
            target = {"file_path": os.path.join(root, "notes-a.txt"), "content": "alpha\n"}
            payload.update(subagentType=agent, cwd=root, workspaceRoot=root, toolInput=target,
                           tool_input=target)
            with mock.patch.dict(os.environ):  # an unlaunched session: no launch marker
                for key in ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT"):
                    os.environ.pop(key, None)
                judged, _, failure = adapter_grok.call_agent(payload, root)
                self.assertIsNone(failure)
                self.assertEqual(judged, agent)
                decision, _ = adapter_grok.file_decision(payload, config, root, judged)
            decisions[agent] = decision
        self.assertEqual(decisions[name].action, "deny")
        self.assertIn("read-only", decisions[name].reason)
        self.assertNotEqual(decisions[spawned].action, "deny")

    def test_each_role_is_offered_under_one_name(self):
        # AC3: Grok Build reads `.claude/agents/` today (`grok inspect --json`, 2026-12-13) and
        # documents `.grok/agents/` (G/16-subagents.md:17); a project's `.grok/config.toml` cannot
        # set `compat.claude.agents` (G/26-config-reference.md:22). So every directory Grok may
        # scan names each role by the same name, in a file of that name, and no generated file
        # adds a second name: whichever copy Grok lists, the type is the role's name.
        root = AGENTS_DIR.parents[1]
        roles = self.roles()
        self.assertTrue(GROK_AGENTS_DIR.is_dir(), ".grok/agents/ is not generated")
        for directory in (AGENTS_DIR, GROK_AGENTS_DIR):
            if not directory.is_dir():
                continue
            with self.subTest(directory=str(directory.relative_to(root))):
                names = {}
                for path in sorted(directory.glob("*.md")):
                    if directory != AGENTS_DIR and GROK_MARKER not in path.read_text(
                            encoding="utf-8"):
                        continue  # the project's own agent, not a role
                    fields, _ = parse(path.stem, directory)
                    names.setdefault(fields["name"], []).append(path.stem)
                self.assertEqual(sorted(names), roles)
                for role, stems in names.items():
                    self.assertEqual(stems, [role])


class GrokGeneratorTest(unittest.TestCase):
    """#1232 AC1: the generator on a scratch project root; `--check` fails on drift."""

    SOURCE = ("---\nname: reviewer\ndescription: Reviews one PR.\ntools: Bash, Read, Grep\n"
              "isolation: worktree\nmaxTurns: 60\n---\n\nYou are the Reviewer.\n")

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        skill = self.root / ".agents" / "skills" / "demo"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: demo\ndescription: Demo.\n---\n")
        agents = self.root / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / "reviewer.md").write_text(self.SOURCE)
        installer = self.root / "scripts" / "install.sh"
        installer.parent.mkdir()
        shutil.copyfile(runtime_table.INSTALLER, installer)
        self.out = self.root / ".grok" / "agents"

    def sync(self, *args):
        return subprocess.run([str(SYNC), "--root", str(self.root), *args],
                              capture_output=True, text=True, timeout=60)

    def set_runtimes(self, value):
        (self.root / ".agents" / "config.json").write_text(json.dumps({"runtimes": value}))

    def test_it_generates_the_role_and_check_fails_on_drift(self):
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = (self.out / "reviewer.md").read_text()
        self.assertTrue(text.startswith("---\nname: reviewer\ndescription: Reviews one PR.\n"
                                        "tools: Bash, Read, Grep\n---\n"), text)
        self.assertTrue(text.endswith("\nYou are the Reviewer.\n"))
        # The installer ships the rule, which --check reads (#1392 AC9).
        rule = self.root / ".grok" / "rules" / "grok-adapter.md"
        rule.parent.mkdir(parents=True)
        rule.write_text("`.grok/agents/reviewer.md`\n\nDelivery preflight: load agent-delivery "
                        "Section 1 and agile-workflow Section 3 before acting.\n")
        self.assertEqual(self.sync("--check").returncode, 0)
        (self.out / "reviewer.md").write_text("edited\n")
        result = self.sync("--check")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(".grok/agents/reviewer.md", result.stderr)
        self.assertEqual(self.sync().returncode, 0)
        (self.root / ".claude" / "agents" / "reviewer.md").write_text(self.SOURCE + "More.\n")
        self.assertEqual(self.sync("--check").returncode, 1)

    def test_runtimes_without_grok_writes_and_checks_none(self):
        self.set_runtimes(["claude", "neo"])
        for args in ((), ("--check",)):
            with self.subTest(args=args):
                result = self.sync(*args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse((self.root / ".grok").exists())
        self.set_runtimes(["claude", "grok"])
        self.assertEqual(self.sync().returncode, 0)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["reviewer.md"])

    def outside(self):
        """A directory outside the project root, removed with it."""
        path = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, path)
        return path

    def assert_refused(self, kept):
        """The generator writes nothing through the link and exits 0, so the installer that
        runs it goes on; `--check` exits 1 and names the link; `kept` is left as it was."""
        before = {p: p.read_bytes() for p in kept.rglob("*") if p.is_file()}
        result = self.sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("symbolic link", result.stdout)
        self.assertIn("--check fails", result.stdout)
        self.assertEqual({p: p.read_bytes() for p in kept.rglob("*") if p.is_file()}, before)
        result = self.sync("--check")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("symbolic link", result.stderr)
        self.assertNotIn("out of sync", result.stderr)

    def test_a_linked_grok_or_agents_directory_is_never_written_through(self):
        for linked in (".grok", ".grok/agents"):
            with self.subTest(linked=linked):
                elsewhere = self.outside()
                link = self.root / linked
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(elsewhere)
                self.assert_refused(elsewhere)
                self.assertEqual(list(elsewhere.iterdir()), [])
                link.unlink()
                if (self.root / ".grok").exists():
                    shutil.rmtree(self.root / ".grok")

    def test_a_linked_role_file_is_never_written_through(self):
        self.assertEqual(self.sync().returncode, 0)
        elsewhere = self.outside()
        (elsewhere / "reviewer.md").write_text("theirs\n")
        role = self.out / "reviewer.md"
        role.unlink()
        role.symlink_to(elsewhere / "reviewer.md")
        self.assert_refused(elsewhere)
        self.assertTrue(role.is_symlink())

    def test_a_linked_grok_rule_is_never_read(self):
        elsewhere = self.outside()
        (elsewhere / "grok-adapter.md").write_text("theirs\n")
        rule = self.root / ".grok" / "rules" / "grok-adapter.md"
        rule.parent.mkdir(parents=True)
        rule.symlink_to(elsewhere / "grok-adapter.md")
        self.assert_refused(elsewhere)


def with_runtimes(config):
    """A fresh copy of this module whose skip decorators read `config` as the project's (#887)."""
    spec = importlib.util.spec_from_file_location("agent_definitions_copy", __file__)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(runtime_table, "project_config", return_value=config):
        spec.loader.exec_module(module)
    return module


def run_one(module, name):
    result = unittest.TestResult()
    module.AgentDefinitionTest(name).run(result)
    return result


class RuntimesTest(unittest.TestCase):
    """The Grok checks skip when a valid `runtimes` leaves Grok out, and run otherwise (#887)."""

    GROK = "test_grok_adapter_keeps_no_stale_verdict_denial"
    REST = "test_docs_describe_the_launcher_and_do_not_deny_launched_verdicts"

    def test_grok_checks_skip_when_runtimes_leaves_grok_out(self):
        module = with_runtimes({"runtimes": ["claude", "antigravity"]})
        grok = run_one(module, self.GROK)
        self.assertEqual(len(grok.skipped), 1)
        self.assertIn("runtimes", grok.skipped[0][1])
        rest = run_one(module, self.REST)
        self.assertTrue(rest.wasSuccessful(), rest.failures + rest.errors)
        self.assertEqual(rest.skipped, [])

    def test_grok_checks_run_when_runtimes_is_absent_or_lists_grok(self):
        # Not skipped for `runtimes`: whether it passes is the Grok check's own result, not this
        # one's. An installed project has no Grok rule until the installer ships it (79d.2,
        # #1391), and the check then skips for that reason, which is not this test's.
        for config in ({}, {"runtimes": ["claude", "grok"]}):
            with self.subTest(config=config):
                result = run_one(with_runtimes(config), self.GROK)
                self.assertEqual(result.testsRun, 1)
                self.assertEqual([why for _, why in result.skipped if "runtimes" in why], [])


if __name__ == "__main__":
    unittest.main()
