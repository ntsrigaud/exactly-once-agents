"""A Grok Build Reviewer's verdict is voided after a deny redo, as a Claude Code one is (#1734).

Ticket 97.3 (#1638) voids a verdict whose session re-ran a denied command in two legs: the
recorder reads the session's transcript when the verdict is posted (verdict_recorder.redo_void),
and scripts/agent_merge.py `void_verdict` refuses a verdict whose `agent_id` has a `deny_redo`
record, which the stop hook writes (gate_on_stop.record_redos). Under Grok Build the stop
hook names a subagent by its `subagentId` (session_records.payload_identity), which the
subagent's own PreToolUse carries as its `sessionId` (tests/fixtures/grok/
subagent_payloads.json), so the verdict a spawned Reviewer posts is recorded under that id.
A Reviewer launched through scripts/agent_launch.py runs as the headless session's main
agent, with no subagent transcript: its verdict is recorded under its launch id, and the
recorder reads the session's own transcript, `<id>/<id>.jsonl`, the path its payload names.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_verdict_void_grok.py' -v
"""
import importlib.util
import io
import json
import os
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

import adapter_grok  # noqa: E402
import gate_on_stop  # noqa: E402
import policy  # noqa: E402
import session_records  # noqa: E402
# Every evaluation here judges the template's rules, never a project's own file (#1314).
from policy_isolation import setUpModule  # noqa: E402,F401
from test_gate_on_stop_deny_redo import denied, ran  # noqa: E402

CAPTURE = json.loads((Path(__file__).resolve().parent / "fixtures" / "grok" /
                      "subagent_payloads.json").read_text())["payloads"]
PARENT = CAPTURE["SubagentStart"]["sessionId"]
SUB = CAPTURE["SubagentStop"]["subagentId"]
LAUNCH = "0123456789abcdef"
SESSION = "5b0c7e4e-2f0a-4d43-9b8e-1f1d1c7a9e01"
HEAD = "7b618491abcd"
VERDICT = f"Findings: none.\n\nREVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: {HEAD}\n"
POST = "gh pr comment 1634 --body-file verdict.md"
# The Sprint 92 re-run (#1638): a denied line, then its `git diff` part run again.
DENIED = ("git diff origin/feat/sprint-92-fast-gates...HEAD -- scripts/install.sh README.md "
          "&& for f in a; do echo $f; done")
DENY_REASON = "for is not an allowed command"
LATER = "git diff origin/feat/sprint-92-fast-gates HEAD -- scripts/install.sh README.md"


def load_agent_merge():
    spec = importlib.util.spec_from_file_location("agent_merge_1734",
                                                  REPO / "scripts" / "agent_merge.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


AGENT_MERGE = load_agent_merge()


class GrokVerdictCase(unittest.TestCase):
    """A git checkout holding the verdict, the Grok transcripts outside it, and the agent
    records in a temporary file."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "checkout"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "verdict.md").write_text(VERDICT)
        transcripts = base / "agent-transcripts"
        # Where the capture shows each transcript: a subagent's under its parent's.
        self.sub_transcript = transcripts / PARENT / "subagents" / SUB / f"{SUB}.jsonl"
        self.own_transcript = transcripts / SESSION / f"{SESSION}.jsonl"
        for path in (self.sub_transcript, self.own_transcript):
            path.parent.mkdir(parents=True)
            path.write_text("")
        self.records_file = base / "records.jsonl"
        # A main checkout's records file, empty until a hook appends: the merge helper refuses
        # a verdict when the file is missing (#1735, #1771 AC5).
        self.records_file.write_text("")
        patcher = mock.patch.dict(os.environ, {session_records.ENV_FILE: str(self.records_file)})
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def write(path, *groups):
        path.write_text("".join(json.dumps(row) + "\n" for group in groups for row in group))

    def payload(self, session, transcript, **fields):
        """The verdict post as Grok Build sends it, in the captured shape."""
        tool_input = {"command": POST}
        payload = {"hookEventName": "pre_tool_use", "hook_event_name": "PreToolUse",
                   "sessionId": session, "session_id": session, "cwd": str(self.root),
                   "workspaceRoot": str(self.root), "transcriptPath": str(transcript),
                   "transcript_path": str(transcript), "permissionMode": "default",
                   "permission_mode": "default", "toolName": "run_terminal_command",
                   "tool_name": "run_terminal_command", "toolInput": tool_input,
                   "tool_input": tool_input, "toolUseId": "call-0", "tool_use_id": "call-0",
                   "toolInputTruncated": False, "timestamp": "2026-12-24T12:00:00Z"}
        payload.update(fields)
        return payload

    def respond(self, payload, launch_id=None):
        """The adapter's answer to `payload`, bound to a launched reviewer when `launch_id`
        is given (call_agent, as role_binding binds a launch record's role)."""
        out = io.StringIO()
        bound = mock.patch.object(adapter_grok, "call_agent",
                                  return_value=("reviewer", launch_id, None))
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", io.StringIO()):
            if launch_id is None:
                code = adapter_grok.respond(payload)
            else:
                with bound:
                    code = adapter_grok.respond(payload)
        self.assertEqual((code, out.getvalue()), (0, ""))

    def post_spawned(self):
        """A spawned Reviewer posts its verdict: `subagentType`, its own id as `sessionId`."""
        self.respond(self.payload(SUB, self.sub_transcript, subagentType="reviewer"))

    def post_launched(self, transcript=None):
        """A launched Reviewer posts its verdict as the headless session's main agent."""
        self.respond(self.payload(SESSION, transcript or self.own_transcript), LAUNCH)

    def stop_spawned(self):
        """The spawned Reviewer's SubagentStop, as captured, naming its own transcript; the
        stop hook appends a `deny_redo` record per finding (gate_on_stop.record_redos)."""
        stop = dict(CAPTURE["SubagentStop"], subagentType="reviewer", cwd=str(self.root),
                    workspaceRoot=str(self.root), transcriptPath=str(self.sub_transcript),
                    transcript_path=str(self.sub_transcript))
        found = gate_on_stop.deny_redos(stop, self.root)
        gate_on_stop.record_redos(stop, self.root, {}, found)
        return found

    def verdicts(self):
        path = self.root / ".git" / policy.VERDICT_RECORD
        return [json.loads(line) for line in path.read_text().splitlines()]

    def void(self):
        return AGENT_MERGE.void_verdict("APPROVE", HEAD, self.root / ".git" / policy.VERDICT_RECORD,
                                        self.records_file)

    def check_review(self):
        pr = {"comments": [{"createdAt": "2026-12-24T00:00:00Z", "body": VERDICT}],
              "reviews": []}
        return AGENT_MERGE.check_review(pr, HEAD, {"verdict_provenance": True},
                                        self.root / ".git" / policy.VERDICT_RECORD)


class SpawnedReviewerRedoTest(GrokVerdictCase):
    """AC1: a Grok Build Reviewer session with a `deny_redo` record has its verdict refused,
    naming the record, as on Claude Code."""

    def test_the_verdict_is_recorded_under_the_id_the_stop_names(self):
        self.post_spawned()
        [record] = self.verdicts()
        self.assertEqual((record["agent_type"], record["agent_id"], record["runtime"]),
                         ("reviewer", SUB, "grok"))

    def test_a_deny_redo_record_of_the_session_voids_its_verdict(self):
        self.post_spawned()  # nothing re-run yet: the record is clean at the post
        self.assertNotIn("void", self.verdicts()[0])
        self.write(self.sub_transcript, denied("t1", DENIED, DENY_REASON), ran("t2", LATER))
        self.assertTrue(self.stop_spawned())
        [redo] = [json.loads(line) for line in self.records_file.read_text().splitlines()
                  if json.loads(line).get("record") == "deny_redo"]
        self.assertEqual(redo["agent_id"], SUB)
        reason = self.void()
        self.assertIsNotNone(reason)
        self.assertIn(f"its session {SUB} has a deny_redo record", reason)
        self.assertIn(DENIED, reason)
        with self.assertRaises(AGENT_MERGE.Refused) as refused:
            self.check_review()
        self.assertIn("re-ran a denied command", str(refused.exception))


class LaunchedReviewerRedoTest(GrokVerdictCase):
    """AC2: a Reviewer launched through scripts/agent_launch.py that re-ran a denied command
    before its verdict has the verdict recorded void, under its launch id."""

    def test_a_verdict_after_a_rerun_is_recorded_void_under_the_launch_id(self):
        self.write(self.own_transcript, denied("t1", DENIED, DENY_REASON), ran("t2", LATER))
        self.post_launched()
        [record] = self.verdicts()
        self.assertEqual((record["agent_type"], record["agent_id"], record["runtime"]),
                         ("reviewer", LAUNCH, "grok"))
        self.assertIn(DENIED, record["void"])
        self.assertIn(LATER, record["void"])
        self.assertIn(DENY_REASON, record["void"])
        self.assertIn("its record is void", self.void())
        with self.assertRaises(AGENT_MERGE.Refused):
            self.check_review()

    def test_a_transcript_that_names_another_session_is_not_read(self):
        other = self.own_transcript.parent.parent / "other" / f"{SESSION}.jsonl"
        other.parent.mkdir()
        self.write(other, denied("t1", DENIED, DENY_REASON), ran("t2", LATER))
        self.post_launched(other)
        self.assertNotIn("void", self.verdicts()[0])


class NoRedoTest(GrokVerdictCase):
    """AC3: a Grok Build Reviewer session with no re-run has its verdict recorded and
    accepted as before."""

    def test_a_spawned_reviewer_without_a_rerun_is_accepted(self):
        self.write(self.sub_transcript, denied("t1", DENIED, DENY_REASON),
                   ran("t2", "gh pr checks 1634"))
        self.post_spawned()
        self.assertEqual(self.stop_spawned(), [])
        self.assertNotIn("void", self.verdicts()[0])
        self.assertIsNone(self.void())
        self.assertIn("approved at", self.check_review())

    def test_a_launched_reviewer_without_a_rerun_is_accepted(self):
        self.write(self.own_transcript, ran("t1", LATER))
        self.post_launched()
        [record] = self.verdicts()
        self.assertEqual(record["agent_id"], LAUNCH)
        self.assertNotIn("void", record)
        self.assertIsNone(self.void())
        self.assertIn("approved at", self.check_review())

    def test_another_sessions_deny_redo_record_does_not_void_the_verdict(self):
        self.post_spawned()
        session_records.record_deny_redo(self.root, {}, "command", DENIED, DENY_REASON, "Bash",
                                         redo=LATER, agent_type="reviewer", agent_id="other",
                                         runtime="grok")
        self.assertIsNone(self.void())
        self.assertIn("approved at", self.check_review())


if __name__ == "__main__":
    unittest.main()
