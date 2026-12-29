"""Size caps of the files every session loads (#1284).

`CLAUDE.md` and `AGENTS.md` load into every Claude Code session and every subagent, so each
states a rule in one line and leaves the mechanism at its home (`agent-delivery` Sections 10,
12 and 13, or the template ADR the line cites). The caps keep them from growing back: a file over its cap
fails here, named with its size. The size is what `wc -c` prints, the file's bytes, which is
never less than its characters.

A project may hold its own edited `AGENTS.md` or `CLAUDE.md` (`scripts/install.sh --update`
stops on a locally edited file and keeps it unless `--force` is given), so the caps are checked
in the template repository only. So is the wording of the three lines the review of PR #1360
asked for (#1188), which moved with the Lead's procedure to `.claude/commands/lead.md` (#1855),
and what `CLAUDE.md` still states for a subagent after that move.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_adapter_size.py'
"""
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

# The most bytes each file may hold. #1855: the Lead's procedure left `CLAUDE.md` for
# `.claude/commands/lead.md`, and each role definition states its rules once, so the role
# definitions are capped too, the Reviewer's at its size on the base of that ticket.
CAPS = {"CLAUDE.md": 7000, "AGENTS.md": 16000, ".claude/agents/implementer.md": 10000,
        ".claude/agents/integrator.md": 12000, ".claude/agents/reviewer.md": 12975}
# The Lead's file (#1855 AC2): read by the main session before it starts a role, by no subagent.
LEAD_FILE = ".claude/commands/lead.md"


def in_template(root):
    """Whether `root` is the template repository: it holds its CI and README, an installed
    project holds neither (#949)."""
    return ((root / ".github" / "workflows" / "template-ci.yml").exists()
            and (root / "README.md").exists())


def oversized(root, caps):
    """One line per file of `caps` under `root` that is over its cap, naming the file, its
    size and the cap. A file `root` does not hold is not judged: its runtime is not installed."""
    problems = []
    for name, cap in sorted(caps.items()):
        path = root / name
        if not path.is_file():
            continue
        size = len(path.read_bytes())
        if size > cap:
            problems.append(f"{name} is {size} bytes, over its cap of {cap}: state each "
                            "rule in one line and move the mechanism to its home "
                            "(agent-delivery Sections 10, 12 and 13)")
    return problems


class OversizedTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_a_file_at_its_cap_passes(self):
        (self.root / "CLAUDE.md").write_text("x" * 50, encoding="utf-8")
        self.assertEqual(oversized(self.root, {"CLAUDE.md": 50}), [])

    def test_a_file_over_its_cap_is_named_with_its_size(self):
        (self.root / "CLAUDE.md").write_text("x" * 51, encoding="utf-8")
        [problem] = oversized(self.root, {"CLAUDE.md": 50})
        self.assertIn("CLAUDE.md", problem)
        self.assertIn("51", problem)
        self.assertIn("50", problem)

    def test_each_file_over_its_cap_is_reported(self):
        (self.root / "CLAUDE.md").write_text("x" * 51, encoding="utf-8")
        (self.root / "AGENTS.md").write_text("x" * 9, encoding="utf-8")
        problems = oversized(self.root, {"CLAUDE.md": 50, "AGENTS.md": 8})
        self.assertEqual(len(problems), 2)
        self.assertIn("AGENTS.md is 9 bytes", problems[0])

    def test_the_size_counts_bytes_as_wc_does(self):
        (self.root / "AGENTS.md").write_text("→" * 20, encoding="utf-8")
        # 20 characters of 3 bytes each: the message names the unit it counts (#1188).
        [problem] = oversized(self.root, {"AGENTS.md": 59})
        self.assertIn("AGENTS.md is 60 bytes", problem)
        self.assertNotIn("characters", problem)

    def test_a_file_the_project_does_not_hold_is_not_judged(self):
        self.assertEqual(oversized(self.root, {"CLAUDE.md": 50}), [])


class AdapterSizeTest(unittest.TestCase):
    def test_the_caps_are_those_of_the_ticket(self):
        self.assertEqual(CAPS, {"CLAUDE.md": 7000, "AGENTS.md": 16000,
                                ".claude/agents/implementer.md": 10000,
                                ".claude/agents/integrator.md": 12000,
                                ".claude/agents/reviewer.md": 12975})

    @unittest.skipUnless(in_template(REPO_ROOT), "not the template repository")
    def test_the_adapters_stay_within_their_caps(self):
        self.assertEqual(oversized(REPO_ROOT, CAPS), [])


# What three lines of CLAUDE.md say since the review of PR #1360 (#1188): the bullet each is in,
# and the words it holds.
WORDING = (
    ("- **PreToolUse (Edit|Write|NotebookEdit|MultiEdit)**",
     ("The main session is asked before it writes a settings or hook file",
      "a path with a `.git` component, or `.agents/state/`, and may write the main checkout's "
      "`.agents/policy/`, which is denied to subagents only")),
    ("- **ConfigChange**", ("a new hook also needs approval in `/hooks`", "after a restart")),
    ("- **Model tiers**",
     ("With routing off too, the Lead may pass a smaller mapped model per call for a mechanical "
      "round", "Routing off")),
)


def wording_gaps(text, wording=WORDING):
    """One line per bullet of `wording` that `text` lacks, and per phrase its bullet lacks."""
    gaps = []
    for start, phrases in wording:
        bullets = [line for line in text.splitlines() if line.startswith(start)]
        if len(bullets) != 1:
            gaps.append(f"{len(bullets)} lines start with {start!r}, not one")
            continue
        gaps += [f"the {start} line lacks {phrase!r}" for phrase in phrases
                 if phrase not in bullets[0]]
    return gaps


class AdapterWordingTest(unittest.TestCase):
    # The file-tool and ConfigChange lines as they read before #1188.
    BEFORE = ("- **PreToolUse (Edit|Write|NotebookEdit|MultiEdit)**, the file-tool hook: any "
              "other subagent never writes the main checkout's `.agents/policy/`; the main "
              "session is asked.\n"
              "- **ConfigChange**: a settings change applies only after the session restarts.\n")

    def test_the_earlier_wording_is_reported(self):
        gaps = wording_gaps(self.BEFORE)
        self.assertEqual(len(gaps), 5, gaps)
        self.assertIn("0 lines start with '- **Model tiers**', not one", gaps)

    @unittest.skipUnless(in_template(REPO_ROOT), "not the template repository")
    def test_the_lead_file_states_the_three_reviewed_lines(self):
        # #1855 AC2: what the main session is asked, the settings restart, and the model per
        # call are the Lead's, so the three lines moved with the Lead's procedure.
        text = (REPO_ROOT / LEAD_FILE).read_text(encoding="utf-8")
        self.assertEqual(wording_gaps(text), [])


# #1855 AC2: what a subagent must still find in `CLAUDE.md`, each by a phrase of its line.
SUBAGENT_RULES = (
    ("the deny rule", "A **deny** blocks the command"),
    ("the stop gate", "**Stop** and **SubagentStop** run `.agents/policy/gate_on_stop.py`"),
    ("the process guard", "independently of `stop_gate`"),
    ("the turn-budget notice", "runs `.agents/policy/turn_budget.py`"),
    ("git in another repository", "**Another repository**"),
    ("the configured commands", "## Configuration Values"),
    # What pointers elsewhere say `CLAUDE.md` states: `agent-delivery` Section 7 (isolation,
    # the ConfigChange hook), Section 8 and `README.md` (how the model is passed).
    ("the isolation Claude Code enforces",
     "Claude Code enforces each role definition's `isolation: worktree`"),
    ("the pointer to the per-call model", "states how the Lead passes a role's model"),
    ("the ConfigChange hook", "ConfigChange"),
    # `agent-delivery` Section 13 (the ConfigChange hook) and Section 12 (the agent records, the
    # permissions mirror: the adapter's Hooks and Permissions) and Sections 7 and 9 (the shell
    # timeout at its maximum: see the runtime adapter).
    ("the pointer to the records and the permissions mirror",
     "the agent records and the `permissions.ask` / `permissions.deny` mirror"),
    ("the shell timeout maximum", "600000 ms"),
)
# The one line that sends the main session to the Lead's file before it starts a role.
LEAD_POINTER = ("Before it starts a role, the main session (the Lead) reads "
                "`.claude/commands/lead.md`")
# #1855 AC5: no definition has a `skills:` key, so no skill is preloaded.
SESSION_START = ("a new Agent starts fresh from its definition, the brief, and the files the "
                 "runtime loads for every session")


def lead_split_gaps(claude, lead):
    """One line per thing the split of `CLAUDE.md` (#1855 AC2, AC5) lacks: a subagent rule
    `CLAUDE.md` no longer states, the pointer to the Lead's file not on one line, the Lead's
    procedure still in `CLAUDE.md`, or the stale preloaded-skills wording."""
    gaps = [f"CLAUDE.md lacks {name}" for name, phrase in SUBAGENT_RULES if phrase not in claude]
    if len([line for line in claude.splitlines() if LEAD_POINTER in line]) != 1:
        gaps.append("CLAUDE.md lacks the one line that points to the Lead's file")
    if "## Parallel Tickets in Worktrees" in claude or "`TaskStop`" in claude:
        gaps.append("CLAUDE.md still holds the Lead's procedure")
    for name, text in (("CLAUDE.md", claude), (LEAD_FILE, lead)):
        if "its preloaded skills" in text:
            gaps.append(f"{name} says a subagent starts from its preloaded skills")
    if SESSION_START not in lead:
        gaps.append(f"{LEAD_FILE} lacks what a new subagent starts from")
    return gaps


class LeadSplitTest(unittest.TestCase):
    def test_the_earlier_adapter_is_reported(self):
        before = ("- A **deny** blocks the command.\n## Parallel Tickets in Worktrees\n"
                  "- a new Agent starts fresh from its definition, the brief, CLAUDE.md, and "
                  "its preloaded skills\n")
        gaps = lead_split_gaps(before, "")
        self.assertIn("CLAUDE.md lacks the stop gate", gaps)
        self.assertIn("CLAUDE.md still holds the Lead's procedure", gaps)
        self.assertIn("CLAUDE.md says a subagent starts from its preloaded skills", gaps)
        self.assertIn(f"{LEAD_FILE} lacks what a new subagent starts from", gaps)
        self.assertNotIn("CLAUDE.md lacks the deny rule", gaps)

    @unittest.skipUnless(in_template(REPO_ROOT), "not the template repository")
    def test_claude_md_keeps_the_subagent_rules_and_points_to_the_lead_file(self):
        claude = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        lead = (REPO_ROOT / LEAD_FILE).read_text(encoding="utf-8")
        self.assertEqual(lead_split_gaps(claude, lead), [])


if __name__ == "__main__":
    unittest.main()
