"""Size caps of the files every session loads (#1284).

`CLAUDE.md` and `AGENTS.md` load into every Claude Code session and every subagent, so each
states a rule in one line and leaves the mechanism at its home (`agent-delivery` Section 10 or
the template ADR the line cites). The caps keep them from growing back: a file over its cap
fails here, named with its size. The size is what `wc -c` prints, the file's bytes, which is
never less than its characters.

A project may hold its own edited `AGENTS.md` or `CLAUDE.md` (`scripts/install.sh --update`
stops on a locally edited file and keeps it unless `--force` is given), so the caps are checked
in the template repository only. So is the wording of the three `CLAUDE.md` lines the review of
PR #1360 asked for (#1188).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_adapter_size.py'
"""
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

# The most bytes each file may hold.
CAPS = {"CLAUDE.md": 11000, "AGENTS.md": 16000}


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
                            "(agent-delivery Section 10)")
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
        self.assertEqual(CAPS, {"CLAUDE.md": 11000, "AGENTS.md": 16000})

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
    def test_the_claude_adapter_states_the_three_reviewed_lines(self):
        text = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertEqual(wording_gaps(text), [])


if __name__ == "__main__":
    unittest.main()
