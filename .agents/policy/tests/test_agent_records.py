"""Tests for scripts/agent_records.py, the summary of the agent records (#584).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_agent_records.py'
"""
import csv
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "agent_records.py"
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_records  # noqa: E402
from script_harness import run_script  # noqa: E402


def session(event, agent_id, agent_type, time, branch, **extra):
    record = {"record": "session", "v": 1, "event": event, "agent_id": agent_id,
              "agent_type": agent_type, "time": time, "branch": branch, "runtime": "claude"}
    if event == "stop":
        record.update({"outcome": "stopped", "blocked_by": [], "transcript": None}, **extra)
    else:
        record.update(extra)
    return record


def turn_warning(agent_id, agent_type, time, branch, turn, max_turns=200):
    return {"record": "turn_warning", "v": 1, "agent_id": agent_id, "agent_type": agent_type,
            "time": time, "branch": branch, "runtime": "claude", "turn": turn,
            "max_turns": max_turns}


def lead_stop(agent_id, time, branch, agent_type=None, reason=None, writer="main-checkout"):
    return {"record": "lead_stop", "v": 1, "agent_id": agent_id, "agent_type": agent_type,
            "time": time, "branch": branch, "runtime": None, "reason": reason, "writer": writer}


def decision(action, command, reason, time, branch, agent_type=None, agent_id=None):
    return {"record": "decision", "v": 1, "action": action, "command": command, "reason": reason,
            "time": time, "branch": branch, "agent_type": agent_type, "agent_id": agent_id,
            "runtime": "claude"}


RECORDS = [
    session("start", "i1", "implementer", "2026-11-01T10:00:00+00:00", "feat/sprint-34-x"),
    decision("deny", "git merge dev", "No local merges.", "2026-11-01T10:05:00+00:00",
             "feat/ticket-34.1-a", "implementer", "i1"),
    decision("deny", "git -C /w merge dev", "No local merges.", "2026-11-01T10:06:00+00:00",
             None, "implementer", "i1"),
    session("stop", "i1", "implementer", "2026-11-01T10:20:00+00:00", "feat/ticket-34.1-a",
            outcome="blocked", blocked_by=["guard"]),
    session("stop", "i1", "implementer", "2026-11-01T10:30:00+00:00", "feat/ticket-34.1-a"),
    session("start", "r1", "reviewer", "2026-11-01T11:00:00+00:00", "feat/sprint-34-x"),
    decision("deny", "gh pr review 3 --approve", "read-only", "2026-11-01T11:01:00+00:00",
             "feat/sprint-34-x", "reviewer", "r1"),
    decision("ask", "gh pr merge 3", "Merging needs approval.", "2026-11-01T11:30:00+00:00",
             "feat/sprint-34-x"),
    session("start", "r9", "reviewer", "2026-10-01T09:00:00+00:00", "feat/sprint-33-y"),
    session("stop", "r9", "reviewer", "2026-10-01T09:10:00+00:00", "feat/ticket-33.2-b"),
    decision("deny", "=cmd|' /C calc'!A0", "x", "2026-10-01T09:05:00+00:00",
             "feat/ticket-33.2-b", "reviewer", "r9"),
]


class HelperTest(unittest.TestCase):
    def test_the_sprint_comes_from_a_sprint_or_ticket_branch(self):
        # A sprint key is text since #1713, so a lettered sprint (`15d`) has one.
        for branch, sprint in [("feat/sprint-34-context", "34"), ("feat/ticket-34.3-x", "34"),
                               ("docs/sprint-33-changelog", "33"), ("fix/ticket-7.10-y", "7"),
                               ("feat/sprint-15d-records", "15d"),
                               ("perf/ticket-15d.1-speed", "15d"), ("feat/sprint-15d", "15d"),
                               ("feat/sprint-015-x", "15"), ("feat/sprint-15dd-x", None),
                               ("feat/sprint-15D-x", None), ("feat/ticket-15d-x", None),
                               ("dev", None), ("worktree-agent-abc", None), (None, None)]:
            with self.subTest(branch=branch):
                self.assertEqual(agent_records.sprint_of(branch), sprint)

    def test_a_sprint_key_is_text_and_reads_the_integer_of_an_older_record(self):
        for value, key in [(15, "15"), ("15", "15"), ("15d", "15d"), ("015d", "15d"),
                           (None, None), ("", None), ("d15", None), ("15D", None),
                           ("15.1", None), (True, None), (1.5, None), (-3, None)]:
            with self.subTest(value=value):
                self.assertEqual(agent_records.sprint_key(value), key)

    def test_the_command_word_keeps_the_subcommand_of_known_tools(self):
        for command, word in [("git merge dev", "git merge"), ("git -C /w merge dev", "git merge"),
                              ("gh pr merge 3", "gh pr"), ("FOO=1 docker compose down", "docker compose"),
                              ("kill 12", "kill"), ("ls -la", "ls"), ("", ""),
                              ("echo 'unclosed", "echo")]:
            with self.subTest(command=command):
                self.assertEqual(agent_records.command_word(command), word)

    def test_a_csv_cell_cannot_start_a_formula(self):
        for value, cell in [("=1+1", "'=1+1"), ("+x", "'+x"), ("-x", "'-x"), ("@x", "'@x"),
                            ("\tx", "'\tx"), ("\rx", "'\rx"), ("git", "git"), (3, "3")]:
            with self.subTest(value=value):
                self.assertEqual(agent_records.csv_cell(value), cell)

    def test_the_sprint_comes_from_a_worktree_path(self):
        self.assertEqual(agent_records.sprint_of_location("worktree-agent-abc",
                                                        "/home/proj/skills-ticket-44.3"), "44")
        self.assertEqual(agent_records.sprint_of_location(
            None, "/home/proj/skills-ticket-15d.1"), "15d")


class SummaryTest(unittest.TestCase):
    def test_sessions_per_role_with_their_last_outcome_and_blocks(self):
        summary = agent_records.summarise(RECORDS)
        implementer = summary["sessions"]["implementer"]
        self.assertEqual(implementer["sessions"], 1)
        self.assertEqual(implementer["outcomes"], {"stopped": 1})
        self.assertEqual(implementer["blocked_stops"], {"guard": 1})
        self.assertEqual(implementer["minutes"], {"timed": 1, "median": 30.0, "max": 30.0})
        reviewer = summary["sessions"]["reviewer"]
        self.assertEqual((reviewer["sessions"], reviewer["outcomes"]),
                         (2, {"open": 1, "stopped": 1}))

    def test_denials_per_command_word_reason_and_role(self):
        summary = agent_records.summarise(RECORDS)
        self.assertEqual(summary["decisions"], {"deny": 4, "ask": 1})
        self.assertEqual(summary["denials_by_command"]["git merge"], 2)
        self.assertEqual(summary["denials_by_reason"]["No local merges."], 2)
        self.assertEqual(summary["denials_by_role"], {"implementer": 2, "reviewer": 2})
        self.assertEqual(summary["top_denied_commands"][0][1], 1)
        self.assertEqual(summary["asks_by_command"], {"gh pr": 1})

    def test_a_sprint_keeps_its_branches_and_the_sessions_of_its_agents(self):
        summary = agent_records.summarise(RECORDS, sprint=34)
        self.assertEqual(sorted(summary["sessions"]), ["implementer", "reviewer"])
        self.assertEqual(summary["sessions"]["reviewer"]["sessions"], 1)
        # The deny without a branch belongs to the sprint of its agent's session.
        self.assertEqual(summary["denials_by_command"], {"git merge": 2, "gh pr": 1})
        self.assertEqual(agent_records.summarise(RECORDS, sprint=33)["decisions"], {"deny": 1})

    def test_since_keeps_records_from_that_date(self):
        summary = agent_records.summarise(RECORDS, since="2026-11-01")
        self.assertNotIn("=cmd|' /C calc'!A0", dict(summary["top_denied_commands"]))
        self.assertEqual(summary["sessions"]["reviewer"]["sessions"], 1)

    def test_top_bounds_the_denied_commands(self):
        self.assertEqual(len(agent_records.summarise(RECORDS, top=2)["top_denied_commands"]), 2)

    def test_role_p50_and_p90_from_five_or_more_timed_sessions(self):
        records = []
        for index, minutes in enumerate([10, 20, 30, 40, 50], start=1):
            start = f"2026-11-0{index}T10:00:00+00:00"
            stop = f"2026-11-0{index}T10:{minutes:02d}:00+00:00"
            agent = f"i{index}"
            records += [
                session("start", agent, "implementer", start, "feat/sprint-40-x"),
                session("stop", agent, "implementer", stop, "feat/ticket-40.1-x"),
            ]
        thresholds = agent_records.summarise(records)["role_thresholds"]["implementer"]
        self.assertFalse(thresholds["default"])
        self.assertEqual(thresholds["samples"], 5)
        self.assertEqual(thresholds["p50"], 30.0)
        self.assertEqual(thresholds["p90"], 46.0)

    def test_role_defaults_when_fewer_than_five_timed_sessions(self):
        records = [
            session("start", "i1", "implementer", "2026-11-01T10:00:00+00:00", "feat/sprint-40-x"),
            session("stop", "i1", "implementer", "2026-11-01T10:15:00+00:00", "feat/ticket-40.1-x"),
            session("start", "i2", "implementer", "2026-11-02T10:00:00+00:00", "feat/sprint-40-x"),
            session("stop", "i2", "implementer", "2026-11-02T10:20:00+00:00", "feat/ticket-40.2-x"),
        ]
        thresholds = agent_records.summarise(records)["role_thresholds"]["implementer"]
        self.assertTrue(thresholds["default"])
        self.assertEqual(thresholds["samples"], 2)
        self.assertEqual(thresholds, agent_records.ROLE_DEFAULT_MINUTES["implementer"]
                         | {"samples": 2, "default": True})

    def test_a_sprint_includes_sessions_whose_branches_are_only_worktree_agent(self):
        records = [
            session("start", "i1", "implementer", "2026-11-01T10:00:00+00:00",
                    "worktree-agent-abc",
                    worktree="/home/proj/skills-ticket-44.3"),
            session("stop", "i1", "implementer", "2026-11-01T10:30:00+00:00",
                    "worktree-agent-abc",
                    worktree="/home/proj/skills-ticket-44.3"),
        ]
        summary = agent_records.summarise(records, sprint=44)
        self.assertEqual(summary["sessions"]["implementer"]["sessions"], 1)


class OpenSessionTest(unittest.TestCase):
    """Sessions with no stop, turn warnings, and the Lead's stops (#936, #937)."""

    def test_a_start_with_no_stop_is_listed_as_possibly_capped(self):
        records = [session("start", "i7", "implementer", "2026-11-03T10:00:00+00:00",
                           "feat/ticket-34.2-x")]
        summary = agent_records.summarise(records, sprint=34)
        self.assertEqual(summary["open_sessions"], [
            {"agent_id": "i7", "role": "implementer", "started": "2026-11-03T10:00:00+00:00",
             "turn_warnings": 0, "last_warning": None}])
        text = agent_records.render_text(summary, "records.jsonl", 0)
        self.assertIn("possibly stopped at its turn cap", text)
        self.assertIn("i7", text)

    def test_a_start_with_a_turn_warning_and_no_stop_names_the_warning(self):
        records = [session("start", "i7", "implementer", "2026-11-03T10:00:00+00:00",
                           "feat/ticket-34.2-x"),
                   turn_warning("i7", "implementer", "2026-11-03T11:00:00+00:00",
                                "feat/ticket-34.2-x", 100),
                   turn_warning("i7", "implementer", "2026-11-03T11:30:00+00:00",
                                "feat/ticket-34.2-x", 180)]
        [entry] = agent_records.summarise(records, sprint=34)["open_sessions"]
        self.assertEqual((entry["turn_warnings"], entry["last_warning"]), (2, "turn 180 of 200"))
        self.assertIn("turn 180 of 200",
                      agent_records.render_text(agent_records.summarise(records), "f", 0))

    def test_a_stopped_session_is_not_open(self):
        self.assertEqual([e["agent_id"] for e in agent_records.summarise(RECORDS)["open_sessions"]],
                         ["r1"])

    def test_turn_warnings_are_counted_per_role(self):
        records = RECORDS + [
            turn_warning("i1", "implementer", "2026-11-01T10:10:00+00:00", None, 100),
            turn_warning("i1", "implementer", "2026-11-01T10:15:00+00:00", None, 150),
            turn_warning("r1", "reviewer", "2026-11-01T11:10:00+00:00", None, 30, 60),
            turn_warning("r9", "reviewer", "2026-10-01T09:05:00+00:00", None, 30, 60)]
        self.assertEqual(agent_records.summarise(records, sprint=34)["turn_warnings"],
                         {"implementer": 2, "reviewer": 1})
        self.assertEqual(agent_records.summarise(records)["turn_warnings"],
                         {"implementer": 2, "reviewer": 2})
        self.assertIn("Turn warnings per role:",
                      agent_records.render_text(agent_records.summarise(records), "f", 0))

    def test_a_lead_stop_ends_the_session_and_is_listed(self):
        records = [session("start", "i7", "implementer", "2026-11-03T10:00:00+00:00",
                           "feat/ticket-34.2-x"),
                   lead_stop("i7", "2026-11-03T12:00:00+00:00", "feat/sprint-34-x",
                             reason="handed back")]
        summary = agent_records.summarise(records, sprint=34)
        self.assertEqual(summary["open_sessions"], [])
        self.assertEqual(summary["lead_stops"], [
            {"agent_id": "i7", "role": "implementer", "time": "2026-11-03T12:00:00+00:00",
             "reason": "handed back", "writer": "main-checkout"}])
        self.assertEqual(summary["sessions"]["implementer"]["outcomes"], {"lead_stopped": 1})
        text = agent_records.render_text(summary, "f", 0)
        self.assertIn("Sessions the Lead stopped", text)
        self.assertIn("written from main-checkout", text)

    def _open(self, records):
        summary = agent_records.summarise(records, sprint=62)
        return summary, [entry["agent_id"] for entry in summary["open_sessions"]]

    def test_a_resumed_session_with_no_stop_after_its_last_start_is_open(self):
        records = [session("start", "ar", "implementer", "2026-11-03T10:00:00+00:00",
                           "feat/ticket-62.3-x"),
                   session("stop", "ar", "implementer", "2026-11-03T10:30:00+00:00",
                           "feat/ticket-62.3-x"),
                   session("start", "ar", "implementer", "2026-11-03T11:00:00+00:00",
                           "feat/ticket-62.3-x")]
        summary, opened = self._open(records)
        self.assertEqual(opened, ["ar"])
        role = summary["sessions"]["implementer"]
        self.assertEqual(role["outcomes"], {"open": 1})
        self.assertEqual(role["minutes"], {"timed": 0})

    def test_a_session_whose_last_stop_was_blocked_is_open(self):
        records = [session("start", "ab", "implementer", "2026-11-03T10:00:00+00:00",
                           "feat/ticket-62.3-x"),
                   session("stop", "ab", "implementer", "2026-11-03T10:40:00+00:00",
                           "feat/ticket-62.3-x", outcome="blocked", blocked_by=["gate"])]
        summary, opened = self._open(records)
        self.assertEqual(opened, ["ab"])
        role = summary["sessions"]["implementer"]
        self.assertEqual((role["outcomes"], role["blocked_stops"]), ({"open": 1}, {"gate": 1}))

    def test_a_session_whose_last_record_is_a_normal_stop_is_not_open(self):
        records = [session("start", "an", "implementer", "2026-11-03T10:00:00+00:00",
                           "feat/ticket-62.3-x"),
                   session("stop", "an", "implementer", "2026-11-03T10:20:00+00:00",
                           "feat/ticket-62.3-x", outcome="blocked", blocked_by=["guard"]),
                   session("start", "an", "implementer", "2026-11-03T10:30:00+00:00",
                           "feat/ticket-62.3-x"),
                   session("stop", "an", "implementer", "2026-11-03T10:50:00+00:00",
                           "feat/ticket-62.3-x")]
        summary, opened = self._open(records)
        self.assertEqual(opened, [])
        role = summary["sessions"]["implementer"]
        self.assertEqual((role["outcomes"], role["minutes"]["timed"]), ({"stopped": 1}, 1))

    def test_a_later_lead_stop_closes_a_blocked_session_and_lists_it(self):
        records = [session("start", "al", "reviewer", "2026-11-03T10:00:00+00:00",
                           "feat/ticket-62.3-x"),
                   session("stop", "al", "reviewer", "2026-11-03T10:40:00+00:00",
                           "feat/ticket-62.3-x", outcome="blocked", blocked_by=["gate"]),
                   lead_stop("al", "2026-11-03T11:00:00+00:00", "feat/sprint-62-x")]
        summary, opened = self._open(records)
        self.assertEqual(opened, [])
        self.assertEqual(summary["sessions"]["reviewer"]["outcomes"], {"lead_stopped": 1})
        self.assertEqual([e["agent_id"] for e in summary["lead_stops"]], ["al"])

    def test_a_start_after_a_lead_stop_is_open_again(self):
        records = [session("start", "ag", "implementer", "2026-11-03T10:00:00+00:00",
                           "feat/ticket-62.3-x"),
                   lead_stop("ag", "2026-11-03T10:30:00+00:00", "feat/sprint-62-x"),
                   session("start", "ag", "implementer", "2026-11-03T11:00:00+00:00",
                           "feat/ticket-62.3-x")]
        summary, opened = self._open(records)
        self.assertEqual(opened, ["ag"])
        self.assertEqual(summary["sessions"]["implementer"]["outcomes"], {"open": 1})

    def test_a_start_written_after_a_lead_stop_in_the_same_second_is_open(self):
        # #1037: the same timestamp is not "after". File order is. A resume written in the
        # second of the Lead's stop is still running, and it is not timed.
        moment = "2026-11-03T10:30:00+00:00"
        records = [session("start", "as", "implementer", "2026-11-03T10:00:00+00:00",
                           "feat/ticket-62.3-x"),
                   lead_stop("as", moment, "feat/sprint-62-x"),
                   session("start", "as", "implementer", moment, "feat/ticket-62.3-x")]
        summary, opened = self._open(records)
        self.assertEqual(opened, ["as"])
        role = summary["sessions"]["implementer"]
        self.assertEqual(role["outcomes"], {"open": 1})
        self.assertEqual(role["minutes"], {"timed": 0})
        self.assertEqual(summary["lead_stops"][0]["agent_id"], "as")

    def test_a_lead_stop_written_after_a_start_in_the_same_second_ends_it(self):
        moment = "2026-11-03T10:30:00+00:00"
        records = [session("start", "az", "implementer", moment, "feat/ticket-62.3-x"),
                   lead_stop("az", moment, "feat/sprint-62-x")]
        summary, opened = self._open(records)
        self.assertEqual(opened, [])
        self.assertEqual(summary["sessions"]["implementer"]["outcomes"], {"lead_stopped": 1})

    def test_a_turn_warning_with_no_start_is_listed_open_and_not_timed(self):
        # #1037: the hook can warn a session whose start was never recorded. It is listed,
        # classified open, and not given a duration.
        records = [turn_warning("iw", "implementer", "2026-11-03T11:00:00+00:00",
                                "feat/ticket-62.3-x", 150)]
        summary, opened = self._open(records)
        self.assertEqual(opened, ["iw"])
        [entry] = summary["open_sessions"]
        self.assertEqual((entry["started"], entry["turn_warnings"], entry["last_warning"]),
                         (None, 1, "turn 150 of 200"))
        role = summary["sessions"]["implementer"]
        self.assertEqual((role["outcomes"], role["minutes"]), ({"open": 1}, {"timed": 0}))
        text = agent_records.render_text(summary, "f", 0)
        self.assertIn("iw (implementer), started no start record", text)
        self.assertIn("turn 150 of 200", text)

    def test_a_blocked_session_the_lead_stops_is_timed_to_that_stop(self):
        # #1037: the blocked stop is not the end. The Lead's later stop is.
        records = [session("start", "bt", "reviewer", "2026-11-03T10:00:00+00:00",
                           "feat/ticket-62.3-x"),
                   session("stop", "bt", "reviewer", "2026-11-03T10:40:00+00:00",
                           "feat/ticket-62.3-x", outcome="blocked", blocked_by=["gate"]),
                   lead_stop("bt", "2026-11-03T11:10:00+00:00", "feat/sprint-62-x")]
        summary, opened = self._open(records)
        self.assertEqual(opened, [])
        role = summary["sessions"]["reviewer"]
        self.assertEqual(role["outcomes"], {"lead_stopped": 1})
        self.assertEqual(role["minutes"], {"timed": 1, "median": 70.0, "max": 70.0})

    def test_the_sessions_table_outranks_the_branch_of_a_lead_stop(self):
        records = [session("start", "at", "implementer", "2026-11-03T10:00:00+00:00",
                           "worktree-agent-at"),
                   lead_stop("at", "2026-11-04T09:00:00+00:00", "feat/sprint-63-next")]
        table = {"at": 62}
        self.assertEqual(list(agent_records.summarise(records, sprint=62, table=table)
                              ["sessions"]), ["implementer"])
        self.assertEqual(agent_records.summarise(records, sprint=63, table=table)["sessions"],
                         {})
        self.assertEqual(list(agent_records.summarise(records, sprint=63)["sessions"]),
                         ["implementer"])

    def test_a_worktree_agent_session_is_attributed_through_the_lead_stop(self):
        records = [session("start", "a1", "implementer", "2026-11-03T10:00:00+00:00",
                           "worktree-agent-a1"),
                   session("stop", "a1", "implementer", "2026-11-03T10:40:00+00:00", None,
                           worktree="/repo/.claude/worktrees/agent-a1"),
                   session("start", "a2", "reviewer", "2026-11-03T11:00:00+00:00",
                           "worktree-agent-a2"),
                   lead_stop("a1", "2026-11-03T12:00:00+00:00", "feat/sprint-62-x"),
                   lead_stop("a2", "2026-11-03T12:00:00+00:00", "feat/sprint-62-x")]
        summary = agent_records.summarise(records, sprint=62)
        self.assertEqual(sorted(summary["sessions"]), ["implementer", "reviewer"])
        self.assertEqual(agent_records.summarise(records, sprint=61)["sessions"], {})

    def test_a_worktree_agent_session_is_attributed_through_a_decision(self):
        records = [session("start", "a3", "implementer", "2026-11-03T10:00:00+00:00",
                           "worktree-agent-a3"),
                   decision("deny", "git merge dev", "No local merges.",
                            "2026-11-03T10:05:00+00:00", "feat/ticket-62.3-x", "implementer",
                            "a3")]
        [entry] = agent_records.summarise(records, sprint=62)["open_sessions"]
        self.assertEqual(entry["agent_id"], "a3")

    def test_a_worktree_agent_session_is_attributed_through_the_sessions_table(self):
        tasks = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tasks)
        (tasks / "sprint-62.md").write_text(
            "# Sprint 62\n\n## Sessions\n| Agent id | Role | Ticket / PR | State |\n"
            "|---|---|---|---|\n| `a4` | implementer | #954 | running |\n\n## Next\n"
            "| a5 | not a session row |\n", encoding="utf-8")
        (tasks / "notes.md").write_text("## Sessions\n| Agent id |\n|---|\n| a6 |\n",
                                        encoding="utf-8")
        records = [session("start", agent, "implementer", "2026-11-03T10:00:00+00:00",
                           f"worktree-agent-{agent}") for agent in ("a4", "a5", "a6")]
        table = agent_records.sessions_table_sprints(tasks)
        self.assertEqual(table, {"a4": "62"})
        summary = agent_records.summarise(records, sprint=62, table=table)
        self.assertEqual([e["agent_id"] for e in summary["open_sessions"]], ["a4"])
        self.assertEqual(agent_records.sessions_table_sprints(tasks / "missing"), {})

    def test_turn_warning_and_lead_stop_records_with_wrong_types_are_skipped(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        path = tmp / "records.jsonl"
        good = [turn_warning("i1", "implementer", "2026-11-01T10:10:00+00:00", None, 100),
                lead_stop("i1", "2026-11-01T12:00:00+00:00", "feat/sprint-34-x")]
        bad = [dict(good[0], turn="100"), dict(good[0], max_turns=[200]),
               dict(good[0], turn=True), dict(good[1], reason=3), dict(good[1], agent_id=None),
               dict(good[1], writer=["main-checkout"]),
               dict(good[1], record="other")]
        path.write_text("".join(json.dumps(r) + "\n" for r in good + bad), encoding="utf-8")
        records, skipped = agent_records.load(path)
        self.assertEqual((records, skipped), (good, len(bad)))


class LeadStopRecordTest(unittest.TestCase):
    """The Lead's stop record: written by session_records, read by the report (#937 item 7)."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file = tmp / "records.jsonl"
        patcher = mock.patch.dict(os.environ, {"AGENT_RECORDS_FILE": str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_writer_appends_a_lead_stop_the_report_reads(self):
        writer = agent_records.session_records
        self.assertTrue(writer.record_lead_stop(REPO_ROOT, {}, "a1", agent_type="implementer",
                                                reason="handed back\x1b[2J"))
        [record] = [json.loads(line) for line in self.file.read_text().splitlines()]
        self.assertEqual((record["record"], record["agent_id"], record["agent_type"]),
                         ("lead_stop", "a1", "implementer"))
        self.assertEqual(record["reason"], "handed back\\x1b[2J")
        records, skipped = agent_records.load(self.file)
        self.assertEqual((len(records), skipped), (1, 0))
        self.assertEqual(agent_records.summarise(records)["lead_stops"][0]["agent_id"], "a1")

    def test_recording_off_writes_nothing(self):
        writer = agent_records.session_records
        self.assertFalse(writer.record_lead_stop(REPO_ROOT, {"agent_records": False}, "a1"))
        self.assertFalse(self.file.exists())

    def test_the_writer_never_raises(self):
        writer = agent_records.session_records
        with mock.patch.dict(os.environ, {"AGENT_RECORDS_FILE": str(self.file / "x" / "y")}):
            self.assertFalse(writer.record_lead_stop(REPO_ROOT, {}, "a1"))
        self.assertFalse(writer.record_lead_stop(REPO_ROOT, {}, ""))
        self.assertFalse(self.file.exists())

    def test_record_stop_writes_one_record_and_exits_zero(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--record-stop", "a1",
                                 "--role", "reviewer", "--reason", "phase boundary"],
                                capture_output=True, text=True, timeout=30, cwd=REPO_ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Recorded", result.stdout)
        [record] = [json.loads(line) for line in self.file.read_text().splitlines()]
        self.assertEqual((record["record"], record["agent_id"], record["agent_type"],
                          record["reason"]), ("lead_stop", "a1", "reviewer", "phase boundary"))

    def test_the_lead_stop_names_the_checkout_it_was_written_from(self):
        writer = agent_records.session_records
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        main, linked, plain = tmp / "main", tmp / "linked", tmp / "plain"
        (main / ".git").mkdir(parents=True)
        (main / "sub").mkdir()
        linked.mkdir()
        (linked / ".git").write_text("gitdir: ../main/.git/worktrees/linked\n")
        plain.mkdir()
        self.assertEqual(writer.writer_of(main / "sub"), "main-checkout")
        self.assertEqual(writer.writer_of(linked), f"worktree:{linked.resolve()}")
        if not any((p / ".git").exists() for p in plain.resolve().parents):
            self.assertEqual(writer.writer_of(plain), "unknown")
        self.assertTrue(writer.record_lead_stop(main, {}, "a1"))
        [record] = [json.loads(line) for line in self.file.read_text().splitlines()]
        self.assertEqual(record["writer"], "main-checkout")

    def test_record_stop_refuses_a_bad_agent_id_or_role_and_exits_zero(self):
        for argv in (["--record-stop", "../a1"], ["--record-stop", "a 1"],
                     ["--record-stop", "agent-a1\x1b"], ["--record-stop", ""],
                     ["--record-stop", "a1", "--role", "maintainer"]):
            with self.subTest(argv=argv):
                result = run_script(SCRIPT, argv)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Not recorded", result.stdout)
                self.assertFalse(self.file.exists())

    def test_record_stop_that_cannot_write_still_exits_zero(self):
        with mock.patch.dict(os.environ, {"AGENT_RECORDS_FILE": str(self.file / "x" / "y")}):
            result = run_script(SCRIPT, ["--record-stop", "a1"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Not recorded", result.stdout)


class ScriptTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file = tmp / "records.jsonl"
        lines = [json.dumps(r) for r in RECORDS] + ["not json", ""]
        self.file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def run_records(self, *args, in_process=True):
        argv = ["--file", str(self.file), *args]
        if in_process:
            return run_script(SCRIPT, argv)
        return subprocess.run([sys.executable, str(SCRIPT), *argv], capture_output=True,
                              text=True, timeout=30)

    def test_the_text_summary_names_roles_and_denials(self):
        result = self.run_records("--sprint", "34", in_process=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in ("Sprint 34", "implementer", "git merge", "No local merges.",
                     "1 line(s) skipped"):
            self.assertIn(text, result.stdout)

    def test_the_text_summary_prints_role_duration_thresholds(self):
        result = self.run_records(in_process=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Role duration thresholds", result.stdout)
        self.assertIn("p50", result.stdout)
        self.assertIn("p90", result.stdout)

    def test_json_output(self):
        result = self.run_records("--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["decisions"], {"deny": 4, "ask": 1})

    def test_csv_output_escapes_formulas(self):
        result = self.run_records("--format", "csv")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = list(csv.reader(io.StringIO(result.stdout)))
        self.assertEqual(rows[0], ["section", "key", "value"])
        cells = [cell for row in rows for cell in row]
        self.assertIn("'=cmd|' /C calc'!A0", cells)
        self.assertFalse([c for c in cells if c[:1] in ("=", "+", "-", "@")])

    def test_text_output_escapes_control_characters_from_a_tampered_file(self):
        with open(self.file, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(decision("deny", "x\x1b[2Jy", "r", "2026-11-02T00:00:00+00:00",
                                             "feat/ticket-34.1-a")) + "\n")
        result = self.run_records()
        self.assertNotIn("\x1b", result.stdout)
        self.assertIn("x\\x1b[2Jy", result.stdout)

    def test_a_record_with_a_wrong_field_type_is_skipped(self):
        # A hand-edited file: valid JSON objects whose fields have the wrong type.
        bad = [dict(decision("deny", "x", "r", "2026-11-02T00:00:00+00:00", "feat/sprint-34-x"),
                    branch=5),
               dict(session("start", "i9", "implementer", "2026-11-02T00:00:00+00:00",
                            "feat/sprint-34-x"), agent_id=["i9"]),
               dict(session("stop", "i1", "implementer", "2026-11-02T00:00:00+00:00",
                            "feat/sprint-34-x"), blocked_by="guard"),
               dict(decision("deny", 7, "r", "2026-11-02T00:00:00+00:00", "feat/sprint-34-x"))]
        with open(self.file, "a", encoding="utf-8") as handle:
            handle.writelines(json.dumps(record) + "\n" for record in bad)
        records, skipped = agent_records.load(self.file)
        self.assertEqual((len(records), skipped), (len(RECORDS), 1 + len(bad)))
        result = self.run_records("--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["decisions"], {"deny": 4, "ask": 1})

    def test_a_missing_file_is_reported_without_failing(self):
        self.file.unlink()
        result = self.run_records()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No records", result.stdout)

    def test_a_bad_date_is_a_usage_error(self):
        result = self.run_records("--since", "yesterday")
        self.assertEqual(result.returncode, 2)

    def test_the_default_file_is_the_main_checkouts(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("AGENT_RECORDS_FILE", None)
            self.assertEqual(agent_records.default_file(REPO_ROOT),
                             agent_records.session_records.records_file(REPO_ROOT))

    def test_the_script_writes_nothing(self):
        before = self.file.read_bytes()
        self.run_records("--format", "csv")
        self.assertEqual(self.file.read_bytes(), before)


def route_record(sprint, branch, tier="default", time="2026-12-20T09:00:00+00:00"):
    """A route record as scripts/model_route.py writes it (#1140), with its `sprint` key."""
    return {"record": "route", "v": 1, "time": time, "runtime": None, "agent_type": None,
            "agent_id": None, "branch": branch, "unit": "implement", "tier": tier,
            "effort": "high", "risk": "none", "risk_domains": [], "issue": None, "pr": None,
            "head": None, "sprint": sprint, "extra_review": False, "reason": "test"}


class LetteredSprintTest(unittest.TestCase):
    """#1713 (ticket 103.1 AC1, AC2): a lettered sprint (`15d`) has its own report, apart
    from sprint 15, and a sprint no record matches says so."""

    LETTERED = [
        session("start", "a1", "implementer", "2026-12-20T10:00:00+00:00",
                "feat/sprint-15d-records"),
        decision("deny", "git merge dev", "No local merges.", "2026-12-20T10:05:00+00:00",
                 "perf/ticket-15d.1-speed", "implementer", "a1"),
        session("stop", "a1", "implementer", "2026-12-20T10:30:00+00:00",
                "perf/ticket-15d.1-speed"),
        # A detached checkout: only the worktree path names the ticket.
        session("start", "w1", "reviewer", "2026-12-20T11:00:00+00:00", None),
        session("stop", "w1", "reviewer", "2026-12-20T11:10:00+00:00", None,
                worktree="/home/proj/skills-ticket-15d.1"),
        # Only the Lead's Sessions table of docs/tasks/sprint-15d.md names this one.
        session("start", "t1", "integrator", "2026-12-20T12:00:00+00:00", "worktree-agent-t1"),
        session("stop", "t1", "integrator", "2026-12-20T12:20:00+00:00", "worktree-agent-t1"),
        route_record("15d", "feat/sprint-15d-records"),
        route_record(None, "perf/ticket-15d.2-y", tier="fast"),
        {"record": "deny_redo", "v": 1, "agent_id": "a1", "agent_type": "implementer",
         "time": "2026-12-20T10:29:00+00:00", "branch": "perf/ticket-15d.1-speed",
         "runtime": "claude", "route": "file", "command": "x", "reason": "r", "tool": "Write",
         "transcript": None, "path": "a.json"},
    ]
    PLAIN = [
        session("start", "b1", "implementer", "2026-12-10T10:00:00+00:00",
                "feat/sprint-15-base"),
        decision("deny", "docker compose down", "Destructive.", "2026-12-10T10:05:00+00:00",
                 "feat/ticket-15.1-z", "implementer", "b1"),
        session("stop", "b1", "implementer", "2026-12-10T10:30:00+00:00", "feat/ticket-15.1-z"),
        session("start", "b2", "reviewer", "2026-12-10T11:00:00+00:00", "worktree-agent-b2"),
        session("stop", "b2", "reviewer", "2026-12-10T11:10:00+00:00", "worktree-agent-b2"),
        # A route record written before this ticket holds an integer sprint.
        route_record(15, "feat/sprint-15-base", tier="balanced"),
    ]

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file, self.tasks = tmp / "records.jsonl", tmp / "tasks"
        self.tasks.mkdir()
        table = "# Sprint\n\n## Sessions\n| Agent id | Role |\n|---|---|\n| `{}` | x |\n"
        (self.tasks / "sprint-15d.md").write_text(table.format("t1"), encoding="utf-8")
        (self.tasks / "sprint-15.md").write_text(table.format("b2"), encoding="utf-8")
        self.file.write_text("".join(json.dumps(r) + "\n" for r in self.LETTERED + self.PLAIN),
                             encoding="utf-8")

    def run_records(self, *args):
        return run_script(SCRIPT, ["--file", str(self.file), "--tasks", str(self.tasks), *args])

    def report(self, sprint):
        result = self.run_records("--sprint", sprint, "--format", "json")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_every_record_of_the_fixture_loads(self):
        records, skipped = agent_records.load(self.file)
        self.assertEqual((len(records), skipped), (len(self.LETTERED + self.PLAIN), 0))

    def test_the_sessions_table_of_a_lettered_task_file_is_read(self):
        self.assertEqual(agent_records.sessions_table_sprints(self.tasks),
                         {"b2": "15", "t1": "15d"})

    def test_a_lettered_sprint_lists_its_sessions_decisions_and_routes(self):
        report = self.report("15d")
        self.assertEqual(report["filter"]["sprint"], "15d")
        self.assertEqual([row["id"] for row in report["session_models"]], ["a1", "w1", "t1"])
        self.assertEqual({role: entry["sessions"] for role, entry in report["sessions"].items()},
                         {"implementer": 1, "integrator": 1, "reviewer": 1})
        self.assertEqual(report["decisions"], {"deny": 1})
        self.assertEqual(report["denials_by_command"], {"git merge": 1})
        self.assertEqual(report["deny_redos"], {"implementer": 1})
        self.assertEqual({(row["tier"], row["routes"]) for row in report["route_escapes"]},
                         {("default", 1), ("fast", 1)})

    def test_the_plain_sprint_lists_none_of_the_lettered_records(self):
        report = self.report("15")
        self.assertEqual([row["id"] for row in report["session_models"]], ["b1", "b2"])
        self.assertEqual(report["denials_by_command"], {"docker compose": 1})
        self.assertEqual(report["deny_redos"], {})
        self.assertEqual([(row["tier"], row["routes"]) for row in report["route_escapes"]],
                         [("balanced", 1)])

    def test_the_text_of_a_lettered_sprint_names_it(self):
        result = self.run_records("--sprint", "15d")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("Sprint 15d ("), result.stdout[:80])
        self.assertIn("  implementer: 1 session(s)", result.stdout)
        self.assertNotIn("No record matched", result.stdout)

    def test_a_route_record_keeps_a_text_or_integer_sprint_and_no_other(self):
        good = route_record("15d", "feat/sprint-15d-records")
        for value, kept in [("15d", True), ("15", True), (15, True), (None, True),
                            ("15dd", False), ("x", False), (1.5, False), (True, False),
                            (["15d"], False)]:
            with self.subTest(sprint=value):
                self.assertEqual(agent_records.well_formed(dict(good, sprint=value)), kept)

    def test_a_sprint_that_is_no_sprint_key_is_a_usage_error(self):
        for value in ("15dd", "d15", "15.1", "", "15D"):
            with self.subTest(sprint=value):
                self.assertEqual(self.run_records("--sprint", value).returncode, 2)

    def test_a_sprint_no_record_matches_says_so_in_text_json_and_csv(self):
        result = self.run_records("--sprint", "99")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No record matched Sprint 99: every empty list below means no record, "
                      "not no sessions, denies or routes.", result.stdout.splitlines())
        report = self.report("99")
        self.assertEqual((report["no_record_matched"], report["records_matched"]), (True, 0))
        self.assertEqual((report["decisions"], report["sessions"]), ({}, {}))
        result = self.run_records("--sprint", "99", "--format", "csv")
        self.assertIn(["no_record_matched", "Sprint 99", "1"],
                      list(csv.reader(io.StringIO(result.stdout))))

    def test_a_sprint_with_records_and_no_filter_do_not_say_so(self):
        report = self.report("15d")
        self.assertIs(report["no_record_matched"], False)
        self.assertEqual(report["records_matched"], len(self.LETTERED))
        result = self.run_records("--format", "json")
        report = json.loads(result.stdout)
        self.assertIs(report["no_record_matched"], False)
        self.assertEqual(report["records_matched"], len(self.LETTERED + self.PLAIN))
        for args in ((), ("--sprint", "15d")):
            for form in ("text", "csv"):
                with self.subTest(args=args, form=form):
                    result = self.run_records(*args, "--format", form)
                    self.assertNotIn("No record matched", result.stdout)
                    self.assertNotIn("no_record_matched", result.stdout)

    def test_a_date_no_record_matches_says_so_too(self):
        result = self.run_records("--since", "2030-01-01")
        self.assertIn("No record matched since 2030-01-01: every empty list below means no "
                      "record, not no sessions, denies or routes.", result.stdout.splitlines())


def deny_redo(agent_id, agent_type, time, branch, route="file"):
    record = {"record": "deny_redo", "v": 1, "agent_id": agent_id, "agent_type": agent_type,
              "time": time, "branch": branch, "runtime": "claude", "route": route,
              "command": "rm a.py", "reason": "r", "tool": "Edit", "transcript": "/t/a.jsonl"}
    record.update({"redo": "rm a.py"} if route == "command" else {"path": "a.py"})
    return record


class DenyRedoSummaryTest(unittest.TestCase):
    """#1238 AC3: `--sprint` counts each deny_redo record of the sprint per role, and the
    record joins no session."""

    REDOS = [deny_redo("i1", "implementer", "2026-11-01T10:19:00+00:00", None),
             deny_redo("i1", "implementer", "2026-11-01T10:19:30+00:00", None, "command"),
             deny_redo("r9", "reviewer", "2026-10-01T09:09:00+00:00", "feat/ticket-33.2-b")]

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file = tmp / "records.jsonl"
        lines = [json.dumps(r) for r in RECORDS + self.REDOS]
        self.file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_the_records_load(self):
        records, skipped = agent_records.load(self.file)
        self.assertEqual((len(records), skipped), (len(RECORDS) + len(self.REDOS), 0))

    def test_the_sprint_summary_counts_them_per_role(self):
        result = run_script(SCRIPT, ["--file", str(self.file), "--sprint", "34",
                                     "--format", "json"])
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertEqual(summary["deny_redos"], {"implementer": 2})
        self.assertEqual(summary["sessions"]["implementer"]["sessions"], 1)
        self.assertEqual(summary["sessions"]["implementer"]["outcomes"], {"stopped": 1})

    def test_the_text_and_csv_summaries_show_the_count(self):
        result = run_script(SCRIPT, ["--file", str(self.file), "--sprint", "34"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Deny redos per role:\n  implementer: 2\n", result.stdout)
        result = run_script(SCRIPT, ["--file", str(self.file), "--sprint", "33",
                                     "--format", "csv"])
        rows = list(csv.reader(io.StringIO(result.stdout)))
        self.assertIn(["deny_redos", "reviewer", "1"], rows)


def stated_form(agent_id, agent_type, time, branch):
    """A stated_form record as the stop hook writes it (#1656)."""
    return {"record": "stated_form", "v": 1, "agent_id": agent_id, "agent_type": agent_type,
            "time": time, "branch": branch, "runtime": "claude",
            "command": "gh pr edit 1 --body-file a.md", "reason": "r", "tool": "Bash",
            "run": "gh pr edit 1 --body-file /w/a.md", "transcript": "/t/a.jsonl"}


class StatedFormSummaryTest(DenyRedoSummaryTest):
    """#1656: `--sprint` counts each stated_form record of the sprint per role, apart from the
    deny redos, and the record joins no session."""

    FORMS = [stated_form("i1", "implementer", "2026-11-01T10:19:40+00:00", None),
             stated_form("r9", "reviewer", "2026-10-01T09:09:10+00:00", "feat/ticket-33.2-b")]

    def setUp(self):
        self.REDOS = DenyRedoSummaryTest.REDOS + self.FORMS
        super().setUp()

    def test_the_sprint_summary_counts_them_apart_per_role(self):
        result = run_script(SCRIPT, ["--file", str(self.file), "--sprint", "34",
                                     "--format", "json"])
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertEqual(summary["stated_forms"], {"implementer": 1})
        self.assertEqual(summary["deny_redos"], {"implementer": 2})

    def test_the_text_and_csv_summaries_show_their_count(self):
        result = run_script(SCRIPT, ["--file", str(self.file), "--sprint", "34"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Stated-form runs per role:\n  implementer: 1\n", result.stdout)
        result = run_script(SCRIPT, ["--file", str(self.file), "--sprint", "33",
                                     "--format", "csv"])
        rows = list(csv.reader(io.StringIO(result.stdout)))
        self.assertIn(["stated_forms", "reviewer", "1"], rows)


def route(unit, tier, risk, time, issue=None, pr=None, head=None, sprint=74,
          branch="feat/sprint-74-x"):
    """A route record as scripts/model_route.py writes it (#1140)."""
    return {"record": "route", "v": 1, "time": time, "runtime": None, "agent_type": None,
            "agent_id": None, "branch": branch, "unit": unit, "tier": tier, "effort": "high",
            "risk": risk, "risk_domains": [] if risk == "none" else ["authn"],
            "issue": issue, "pr": pr, "head": head, "sprint": sprint, "extra_review": False,
            "reason": "test"}


def verdict(kind, head, time):
    """A verdict record as the policy hook writes it (template ADR 0014)."""
    return {"verdict": kind, "head": head, "agent_type": "reviewer", "agent_id": "r1",
            "time": time, "runtime": "claude"}


H1, H2 = "1" * 40, "2" * 40


class RouteEscapeTest(unittest.TestCase):
    """The escape-rate table by tier and risk class (#1111, #1140)."""

    def rows(self, records, verdicts, sprint=74):
        summary = agent_records.summarise(records, sprint=sprint, verdicts=verdicts)
        return {(row["tier"], row["risk"]): row for row in summary["route_escapes"]}

    def test_a_later_changes_on_the_pr_is_an_escape_of_the_implement_route(self):
        rows = self.rows(
            [route("implement", "balanced", "none", "2026-12-01T10:00:00+00:00", issue=7),
             route("review", "default", "path", "2026-12-01T11:00:00+00:00", issue=7, pr=9,
                   head=H1)],
            [verdict("CHANGES", H1, "2026-12-01T11:30:00+00:00")])
        self.assertEqual(
            {k: (r["routes"], r["followed"], r["escaped"], r["findings"]) for k, r in rows.items()},
            {("balanced", "none"): (1, 1, 1, 1), ("default", "path"): (1, 1, 0, 0)})
        self.assertEqual(rows[("balanced", "none")]["rate"], 1.0)

    def test_a_changes_after_an_approve_is_an_escape_of_that_review(self):
        rows = self.rows(
            [route("review", "balanced", "line", "2026-12-01T11:00:00+00:00", pr=9, head=H1),
             route("rereview", "fast", "line", "2026-12-01T13:00:00+00:00", pr=9, head=H2)],
            [verdict("APPROVE", H1, "2026-12-01T11:30:00+00:00"),
             verdict("CHANGES", H2, "2026-12-01T13:30:00+00:00")])
        self.assertEqual(rows[("balanced", "line")]["escaped"], 1)
        self.assertEqual(rows[("fast", "line")]["escaped"], 0)

    def test_a_changes_before_the_route_is_not_its_escape(self):
        rows = self.rows(
            [route("review", "default", "none", "2026-12-01T11:00:00+00:00", pr=9, head=H1),
             route("fix", "default", "none", "2026-12-01T12:00:00+00:00", pr=9, head=H1)],
            [verdict("CHANGES", H1, "2026-12-01T11:30:00+00:00")])
        self.assertEqual((rows[("default", "none")]["routes"],
                          rows[("default", "none")]["escaped"]), (2, 0))

    def test_an_abbreviated_verdict_head_names_the_same_pr(self):
        rows = self.rows(
            [route("implement", "default", "diff", "2026-12-01T10:00:00+00:00", issue=7),
             route("fix", "default", "diff", "2026-12-01T12:00:00+00:00", issue=7, pr=9,
                   head=H1)],
            [verdict("CHANGES", H1[:12], "2026-12-01T13:00:00+00:00")])
        self.assertEqual(rows[("default", "diff")]["escaped"], 2)

    def test_a_route_with_no_pr_is_counted_but_not_followed(self):
        rows = self.rows([route("research", "balanced", "none", "2026-12-01T10:00:00+00:00",
                                issue=8)], [])
        row = rows[("balanced", "none")]
        self.assertEqual((row["routes"], row["followed"], row["escaped"], row["rate"]),
                         (1, 0, 0, None))

    def test_a_pr_route_with_no_recorded_head_is_unjudged_not_zero_escaped(self):
        # With model_routing.enabled false, the router records the --pr but neither its
        # head nor its issue (#1283): no verdict can be tied to that PR, so the row is n/a.
        summary = agent_records.summarise(
            [route("review", "default", "none", "2026-12-01T10:00:00+00:00", pr=9),
             route("fix", "default", "none", "2026-12-01T12:00:00+00:00", pr=9)],
            sprint=74, verdicts=[verdict("CHANGES", H1, "2026-12-01T11:00:00+00:00")])
        row = summary["route_escapes"][0]
        self.assertEqual((row["routes"], row["followed"], row["unjudged"], row["escaped"],
                          row["rate"]), (2, 0, 2, 0, None))
        text = agent_records.render_text(summary, Path("records.jsonl"), 0)
        self.assertIn("default / none: 2 route(s), 0 followed to a PR, 0 escaped (n/a), "
                      "0 later CHANGES, 2 unjudged", text)
        self.assertNotIn("(0%)", text)

    def test_a_judged_route_reports_no_unjudged_count(self):
        summary = agent_records.summarise(
            [route("review", "default", "none", "2026-12-01T10:00:00+00:00", pr=9, head=H1)],
            sprint=74, verdicts=[])
        self.assertEqual(summary["route_escapes"][0]["unjudged"], 0)
        text = agent_records.render_text(summary, Path("records.jsonl"), 0)
        self.assertNotIn("unjudged", text)

    def test_the_since_cutoff_keeps_the_pr_link_of_an_earlier_route(self):
        # The review route before the cutoff ties issue 7 to PR 9 and its head (#1283); the
        # implement route after the cutoff names only issue 7 and must still be followed.
        records = [route("review", "default", "path", "2026-11-30T10:00:00+00:00", issue=7,
                         pr=9, head=H1),
                   route("implement", "balanced", "path", "2026-12-02T10:00:00+00:00",
                         issue=7)]
        summary = agent_records.summarise(records, sprint=74, since="2026-12-01",
                                          verdicts=[verdict("CHANGES", H1,
                                                            "2026-12-03T10:00:00+00:00")])
        rows = {(r["tier"], r["risk"]): r for r in summary["route_escapes"]}
        self.assertEqual(set(rows), {("balanced", "path")})
        row = rows[("balanced", "path")]
        self.assertEqual((row["routes"], row["followed"], row["escaped"], row["findings"]),
                         (1, 1, 1, 1))

    def test_the_sprint_comes_from_the_record_or_its_branch(self):
        records = [route("implement", "default", "none", "2026-12-01T10:00:00+00:00", sprint=73),
                   route("implement", "fast", "none", "2026-12-01T10:00:00+00:00", sprint=None,
                         branch="feat/ticket-74.2-y"),
                   route("implement", "balanced", "none", "2026-12-01T10:00:00+00:00")]
        self.assertEqual(set(self.rows(records, [])), {("fast", "none"), ("balanced", "none")})

    def test_rows_follow_the_tier_order_then_the_risk_classes(self):
        records = [route("implement", tier, risk, "2026-12-01T10:00:00+00:00")
                   for tier in ("default", "fast") for risk in ("diff", "none", "path")]
        summary = agent_records.summarise(records, sprint=74, verdicts=[])
        self.assertEqual([(r["tier"], r["risk"]) for r in summary["route_escapes"]],
                         [("fast", "none"), ("fast", "path"), ("fast", "diff"),
                          ("default", "none"), ("default", "path"), ("default", "diff")])

    def test_route_records_load_and_a_malformed_one_is_skipped(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        path = tmp / "records.jsonl"
        good = route("implement", "default", "none", "2026-12-01T10:00:00+00:00", pr=9)
        bad = [dict(good, tier=5), dict(good, pr="9"), dict(good, risk_domains="authn"),
               dict(good, extra_review="yes")]
        path.write_text("".join(json.dumps(r) + "\n" for r in [good, *bad]))
        records, skipped = agent_records.load(path)
        self.assertEqual((len(records), skipped), (1, len(bad)))

    def test_load_verdicts_keeps_verdict_records_only(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        path = tmp / "verdicts.jsonl"
        path.write_text(json.dumps(verdict("CHANGES", H1, "2026-12-01T10:00:00+00:00")) + "\n"
                        "not json\n" + json.dumps({"verdict": "CHANGES", "head": 5}) + "\n")
        self.assertEqual(len(agent_records.load_verdicts(path)), 1)
        self.assertEqual(agent_records.load_verdicts(tmp / "missing.jsonl"), [])


class RouteEscapeScriptTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file, self.verdicts = tmp / "records.jsonl", tmp / "verdicts.jsonl"
        records = [route("implement", "balanced", "path", "2026-12-01T10:00:00+00:00", issue=7),
                   route("review", "default", "path", "2026-12-01T11:00:00+00:00", issue=7,
                         pr=9, head=H1)]
        self.file.write_text("".join(json.dumps(r) + "\n" for r in RECORDS + records))
        self.verdicts.write_text(json.dumps(verdict("CHANGES", H1, "2026-12-01T11:30:00+00:00"))
                                 + "\n")

    def run_records(self, *args):
        return run_script(SCRIPT, ["--file", str(self.file), "--verdicts", str(self.verdicts),
                                   "--sprint", "74", *args])

    def test_the_text_summary_prints_the_escape_table(self):
        result = self.run_records()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Route escapes by tier and risk class", result.stdout)
        self.assertIn("balanced / path: 1 route(s), 1 followed to a PR, 1 escaped (100%), "
                      "1 later CHANGES", result.stdout)
        self.assertIn("default / path: 1 route(s), 1 followed to a PR, 0 escaped (0%), "
                      "0 later CHANGES", result.stdout)

    def test_json_and_csv_carry_the_escape_table(self):
        result = self.run_records("--format", "json")
        rows = json.loads(result.stdout)["route_escapes"]
        self.assertEqual([(r["tier"], r["risk"], r["escaped"]) for r in rows],
                         [("balanced", "path", 1), ("default", "path", 0)])
        result = self.run_records("--format", "csv")
        rows = list(csv.reader(io.StringIO(result.stdout)))
        self.assertIn(["route_escapes", "balanced path escaped", "1"], rows)
        self.assertIn(["route_escapes", "default path routes", "1"], rows)

    def test_a_sprint_without_routes_says_none(self):
        result = run_script(SCRIPT, ["--file", str(self.file), "--verdicts", str(self.verdicts),
                                     "--sprint", "34"])
        self.assertIn("Route escapes by tier and risk class", result.stdout)
        self.assertIn("  none", result.stdout.split("Route escapes")[1])

    def test_with_a_file_and_no_verdicts_file_no_verdict_is_read(self):
        result = run_script(SCRIPT, ["--file", str(self.file), "--sprint", "74",
                                     "--format", "json"])
        rows = json.loads(result.stdout)["route_escapes"]
        self.assertEqual(sum(r["escaped"] for r in rows), 0)

    def test_the_report_writes_nothing(self):
        before = (self.file.read_bytes(), self.verdicts.read_bytes())
        self.run_records("--format", "csv")
        self.assertEqual((self.file.read_bytes(), self.verdicts.read_bytes()), before)


class UnidentifiedSessionTest(unittest.TestCase):
    """#1173 AC4 (#1221): a Grok Build subagent whose payload names no `subagentId` is
    recorded with a null agent id. Such records are counted per role and never joined."""

    SPRINT = "feat/sprint-77-x"

    def concurrent(self):
        """Two subagents of one Grok session, running at the same time, neither with an id."""
        grok = {"runtime": "grok"}
        return [session("start", None, "reviewer", "2026-12-12T10:00:00+00:00", self.SPRINT,
                        **grok),
                session("start", None, "reviewer", "2026-12-12T10:00:05+00:00", self.SPRINT,
                        **grok),
                session("stop", None, "reviewer", "2026-12-12T10:20:00+00:00", self.SPRINT,
                        **grok),
                session("stop", None, "reviewer", "2026-12-12T10:45:00+00:00", self.SPRINT,
                        **grok)]

    def test_two_concurrent_subagents_without_an_id_are_never_one_session(self):
        summary = agent_records.summarise(self.concurrent(), sprint=77)
        self.assertEqual(summary["unidentified"], {"reviewer": {"starts": 2, "stops": 2}})
        # No session is made of them: none is counted, timed, or listed open.
        self.assertEqual(summary["sessions"], {})
        self.assertEqual(summary["open_sessions"], [])
        self.assertEqual(summary["role_thresholds"], {})

    def test_they_are_counted_next_to_the_sessions_that_have_an_id(self):
        records = self.concurrent() + [
            session("start", "sub-3", "reviewer", "2026-12-12T11:00:00+00:00", self.SPRINT),
            session("stop", "sub-3", "reviewer", "2026-12-12T11:10:00+00:00", self.SPRINT)]
        summary = agent_records.summarise(records, sprint=77)
        self.assertEqual(summary["sessions"]["reviewer"]["sessions"], 1)
        self.assertEqual(summary["sessions"]["reviewer"]["minutes"]["median"], 10.0)
        self.assertEqual(summary["unidentified"], {"reviewer": {"starts": 2, "stops": 2}})

    def test_another_sprint_and_the_main_session_are_not_counted(self):
        records = self.concurrent() + [
            session("stop", None, None, "2026-12-12T12:00:00+00:00", self.SPRINT)]
        self.assertEqual(agent_records.summarise(records, sprint=76)["unidentified"], {})
        self.assertEqual(agent_records.summarise(records)["unidentified"],
                         {"reviewer": {"starts": 2, "stops": 2}})

    def test_old_records_keyed_by_the_grok_session_id_are_read_as_before(self):
        # Written before #1221: the two subagents share the `sessionId` as their agent id.
        records = [dict(record, agent_id="grok-session-7") for record in self.concurrent()]
        summary = agent_records.summarise(records, sprint=77)
        self.assertEqual(summary["sessions"]["reviewer"]["sessions"], 1)
        self.assertEqual(summary["unidentified"], {})

    def test_the_text_and_csv_name_the_records_without_an_id(self):
        summary = agent_records.summarise(self.concurrent(), sprint=77)
        text = agent_records.render_text(summary, "records.jsonl", 0)
        self.assertIn("Session records without an agent id", text)
        self.assertIn("  reviewer: 2 start(s), 2 stop(s)", text)
        rows = list(agent_records.csv_rows(summary))
        self.assertIn(["unidentified_sessions", "reviewer starts", 2], rows)
        self.assertIn(["unidentified_sessions", "reviewer stops", 2], rows)
        quiet = agent_records.summarise(RECORDS)
        self.assertNotIn("without an agent id",
                         agent_records.render_text(quiet, "records.jsonl", 0))


MAP = {"model_routing": {"enabled": True, "models": {
    "claude": {"fast": "haiku", "balanced": "sonnet", "default": "opus"},
    "cursor": {"default": "gpt-5.2-codex"}}}}
S77 = "feat/sprint-77-x"
OPUS, SONNET = "claude-opus-5-5", "claude-sonnet-5"


def ran(agent, role, start, stop, model=None, models=None, head=None):
    """A session's start and stop, the stop naming the model its transcript reported."""
    extra = {"head": head}
    if model:
        extra.update(model=model, models=models or [model])
    return [session("start", agent, role, f"2026-12-12T{start}:00+00:00", S77),
            session("stop", agent, role, f"2026-12-12T{stop}:00+00:00", S77, **extra)]


def routed(unit, tier, time, **facts):
    return route(unit, tier, "none", f"2026-12-12T{time}:00+00:00", sprint=77, branch=S77,
                 **facts)


def launched(launch_id, time, requested=None, reported=None, pr=9, head=H1, runtime="cursor"):
    """A launch as `load_launches` returns it: its record and its status's reported model."""
    return {"id": launch_id, "role": "reviewer", "pr": pr, "base": S77, "head": head,
            "time": f"2026-12-12T{time}:00Z", "runtime": runtime, "requested": requested,
            "reported": reported}


# The report of RECORDS on the sprint base, before #1173: the pin of the existing output.
BASE_TEXT = """\
All records (records.jsonl)

Sessions per role:
  implementer: 1 session(s); last outcome: stopped 1; blocked stops: guard 1; median 30.0 min, max 30.0 min over 1
  reviewer: 2 session(s); last outcome: open 1, stopped 1; blocked stops: none; median 10.0 min, max 10.0 min over 1

Open sessions: no final stop after the last start, or a blocked last stop (each possibly stopped at its turn cap, or still running):
  r1 (reviewer), started 2026-11-01T11:00:00+00:00; no turn warning

Turn warnings per role:
  none

Sessions the Lead stopped:
  none

Role duration thresholds (minutes; stalled past p90):
  implementer: p50 60.0, p90 120.0 (default, 1 timed session(s))
  reviewer: p50 25.0, p90 45.0 (default, 1 timed session(s))

Policy decisions: 4 deny, 1 ask
Denials per command word:
     2  git merge
     1  gh pr
     1  =cmd| /C calc!A0
Denials per reason:
     2  No local merges.
     1  read-only
     1  x
Denials per role:
     2  implementer
     2  reviewer
Most denied commands:
     1  git merge dev
     1  git -C /w merge dev
     1  gh pr review 3 --approve
     1  =cmd|' /C calc'!A0
Asks per command word:
     1  gh pr

Route escapes by tier and risk class (a later CHANGES verdict on the route's PR; escaped over followed):
  none
"""
BASE_CSV = [
    ["section", "key", "value"], ["sessions", "implementer", 1],
    ["outcome", "implementer stopped", 1], ["blocked_stops", "implementer guard", 1],
    ["minutes", "implementer median", 30.0], ["minutes", "implementer max", 30.0],
    ["sessions", "reviewer", 2], ["outcome", "reviewer open", 1],
    ["outcome", "reviewer stopped", 1], ["minutes", "reviewer median", 10.0],
    ["minutes", "reviewer max", 10.0], ["role_thresholds", "implementer p50", 60.0],
    ["role_thresholds", "implementer p90", 120.0], ["role_thresholds", "implementer default", 1],
    ["role_thresholds", "reviewer p50", 25.0], ["role_thresholds", "reviewer p90", 45.0],
    ["role_thresholds", "reviewer default", 1], ["open_sessions", "r1", "reviewer"],
    ["decisions", "deny", 4], ["decisions", "ask", 1], ["denials_by_command", "git merge", 2],
    ["denials_by_command", "gh pr", 1], ["denials_by_command", "=cmd| /C calc!A0", 1],
    ["denials_by_reason", "No local merges.", 2], ["denials_by_reason", "read-only", 1],
    ["denials_by_reason", "x", 1], ["denials_by_role", "implementer", 2],
    ["denials_by_role", "reviewer", 2], ["asks_by_command", "gh pr", 1],
    ["top_denied_commands", "git merge dev", 1],
    ["top_denied_commands", "git -C /w merge dev", 1],
    ["top_denied_commands", "gh pr review 3 --approve", 1],
    ["top_denied_commands", "=cmd|' /C calc'!A0", 1]]
MODELS_HEADING = "\nModels per session and launch"
ADDED_SECTIONS = ("session_models", "model_mismatch", "model_differs_by_time",
                  "model_not_recorded", "unidentified_sessions", "tokens_session",
                  "tokens_role", "tokens_ticket", "tokens_total", "tokens_main_session",
                  "section_reads", "section_unread", "section_skill_files")
SOFT_MARK = " -- differs from the tier matched by time"
SOFT_COUNT = ("Roles whose model differs from the tier matched by time (a best guess, never "
              "a mismatch): ")


class ModelComparisonTest(unittest.TestCase):
    """How a recorded model is compared with the map's (#1173 AC3): ignoring case, the
    map's name is the id itself or a run of whole segments of it (letters and digits)."""

    def test_an_alias_or_a_prefix_matches_as_whole_segments_of_a_model_id(self):
        for mapped, recorded, same in (
                ("opus", "claude-opus-5-5", True), ("opus", "opus", True),
                ("Opus", "claude-OPUS-5", True), ("claude-opus-5", "claude-opus-5-5", True),
                ("gpt-5.2-codex", "gpt-5.2-codex", True), ("gpt-5.2", "gpt-5.2-codex", True),
                ("sonnet", "claude-opus-5-5", False), ("opus", "claude-opusplan-1", False),
                ("opus-5", "claude-5-opus", False), ("claude-opus-5-5", "opus", False),
                ("opus", "", False), ("", "opus", False), (None, "opus", False),
                ("---", "opus", False)):
            with self.subTest(mapped=mapped, recorded=recorded):
                self.assertIs(agent_records.model_matches(mapped, recorded), same)

    def test_the_map_is_read_as_the_router_reads_it(self):
        # The router imports this script, so the report keeps its own reader of
        # model_routing.models; the two are compared here.
        import model_route
        configs = (MAP, {}, {"model_routing": None}, {"model_routing": {"models": None}},
                   {"model_routing": {"models": ["claude"]}},
                   {"model_routing": {"models": {"claude": "opus", "cursor": {}}}},
                   {"model_routing": {"models": {"claude": {
                       "default": " opus ", "fast": "", "balanced": 7, "huge": "x"}}}},
                   {"model_routing": {"enabled": False, "models": MAP["model_routing"]["models"]}})
        for config in configs:
            for runtime in ("claude", "cursor", "antigravity", "grok", "neo"):
                with self.subTest(config=config, runtime=runtime):
                    self.assertEqual(agent_records.runtime_models(config, runtime),
                                     model_route.runtime_models(config, runtime))
        self.assertEqual(agent_records.runtime_models(None, "claude"), {})
        self.assertEqual(agent_records.runtime_models(MAP, None), {})


class ModelReportTest(unittest.TestCase):
    """The model of each session and launch against the routed tier's (#1173 AC3)."""

    def rows(self, records, config=MAP, launches=(), sprint=77):
        summary = agent_records.summarise(records, sprint=sprint, config=config,
                                          launches=list(launches))
        self.summary = summary
        return {row["id"]: row for row in summary["session_models"]}

    def test_a_session_on_the_mapped_model_is_shown_and_not_flagged(self):
        rows = self.rows([routed("implement", "default", "10:00", issue=7),
                          *ran("i1", "implementer", "10:01", "10:30", OPUS)])
        row = rows["i1"]
        self.assertEqual((row["kind"], row["role"], row["runtime"], row["models"], row["tier"],
                          row["how"], row["match"], row["expected"], row["mismatch"],
                          row["time_differs"]),
                         ("session", "implementer", "claude", [OPUS], "default", "time", "time",
                          "opus", False, False))
        self.assertEqual(self.summary["model_mismatches"], {})
        self.assertEqual(self.summary["model_time_differences"], {})

    def test_a_session_on_another_model_than_its_routed_tier_is_flagged(self):
        # A firm match: the route names the head the review's stop recorded.
        rows = self.rows([routed("review", "default", "10:00", pr=9, head=H1),
                          *ran("r1", "reviewer", "10:01", "10:30", SONNET, head=H1)])
        self.assertEqual((rows["r1"]["match"], rows["r1"]["mismatch"],
                          rows["r1"]["time_differs"]), ("head", True, False))
        self.assertEqual(self.summary["model_mismatches"], {"reviewer": 1})
        self.assertEqual(self.summary["model_time_differences"], {})
        text = agent_records.render_text(self.summary, "records.jsonl", 0)
        self.assertIn(f"  r1 (reviewer, claude): ran on {SONNET}; routed default (matched "
                      "by head), mapped to opus -- MISMATCH\n", text)
        self.assertIn("Roles with a model mismatch: reviewer 1\n", text)
        self.assertIn(SOFT_COUNT + "none\n", text)
        rows = list(agent_records.csv_rows(self.summary))
        self.assertIn(["session_models", "r1", SONNET], rows)
        self.assertIn(["model_mismatch", "reviewer", 1], rows)
        self.assertNotIn("model_differs_by_time", [row[0] for row in rows])

    def test_a_session_that_ran_in_part_on_another_model_is_flagged(self):
        rows = self.rows([routed("review", "default", "10:00", pr=9, head=H1),
                          *ran("r1", "reviewer", "10:01", "10:30", OPUS, [SONNET, OPUS],
                               head=H1)])
        self.assertEqual((rows["r1"]["models"], rows["r1"]["mismatch"]), ([SONNET, OPUS], True))

    def test_a_session_matched_only_by_time_is_never_flagged(self):
        # No record ties a route to its session, so a time match is a best guess (AC3): a
        # differing model gets a softer mark and a count of its own, never the flag.
        rows = self.rows([routed("implement", "default", "10:00", issue=7),
                          *ran("i1", "implementer", "10:01", "10:30", SONNET),
                          routed("implement", "default", "11:00", issue=8),
                          *ran("i2", "implementer", "11:01", "11:30", OPUS, [SONNET, OPUS])])
        self.assertEqual([(rows[name]["tier"], rows[name]["match"], rows[name]["expected"],
                           rows[name]["mismatch"], rows[name]["time_differs"])
                          for name in ("i1", "i2")],
                         [("default", "time", "opus", False, True)] * 2)
        self.assertEqual(self.summary["model_mismatches"], {})
        self.assertEqual(self.summary["model_time_differences"], {"implementer": 2})
        text = agent_records.render_text(self.summary, "records.jsonl", 0)
        self.assertIn(f"  i1 (implementer, claude): ran on {SONNET}; routed default (matched "
                      f"by time), mapped to opus{SOFT_MARK}\n", text)
        self.assertNotIn("MISMATCH", text)
        self.assertIn("Roles with a model mismatch: none\n", text)
        self.assertIn(SOFT_COUNT + "implementer 2\n", text)
        self.assertEqual(text.count("best guess"), 1)
        rows = list(agent_records.csv_rows(self.summary))
        self.assertIn(["model_differs_by_time", "implementer", 2], rows)
        self.assertNotIn("model_mismatch", [row[0] for row in rows])

    def test_a_held_dispatch_reads_unknown_once_an_earlier_session_took_a_route(self):
        # ia is the session of the 10:00 route, started 65 minutes after it. ib took one of
        # the two routes that waited at 10:31, and which one is unknown: the route left for
        # ia is not known to be the 10:30 one, so its tier is not shown as ia's.
        rows = self.rows([routed("implement", "fast", "10:00", issue=7),
                          routed("implement", "default", "10:30", issue=8),
                          *ran("ib", "implementer", "10:31", "10:40", OPUS),
                          *ran("ia", "implementer", "11:05", "11:20", "claude-haiku-5")])
        self.assertEqual([(rows[name]["tier"], rows[name]["match"], rows[name]["mismatch"],
                           rows[name]["time_differs"]) for name in ("ib", "ia")],
                         [(None, None, False, False)] * 2)
        self.assertIn("more than one tier", rows["ia"]["why"])
        self.assertEqual((self.summary["model_mismatches"],
                          self.summary["model_time_differences"]), ({}, {}))

    def test_an_unrouted_session_after_an_orphan_route_reads_unknown(self):
        # No session followed the 10:00 route, i1 is the session of the 10:50 route, and
        # i2 has no route: the routes that waited for i1 disagreed, so i2 reads unknown.
        rows = self.rows([routed("rebase", "fast", "10:00", pr=9),
                          routed("implement", "default", "10:50", issue=7),
                          *ran("i1", "implementer", "10:51", "11:00", OPUS),
                          *ran("i2", "implementer", "11:10", "11:20", SONNET)])
        self.assertEqual([(rows[name]["tier"], rows[name]["mismatch"],
                           rows[name]["time_differs"]) for name in ("i1", "i2")],
                         [(None, False, False)] * 2)
        self.assertEqual((self.summary["model_mismatches"],
                          self.summary["model_time_differences"]), ({}, {}))

    def test_a_record_without_a_readable_time_matches_nothing_by_time(self):
        # Both would sort at the epoch and meet there (a hand-edited file).
        start, stop = ran("i1", "implementer", "10:01", "10:30", SONNET)
        timeless = dict(routed("implement", "default", "10:00", issue=7), time=None)
        rows = self.rows([timeless, dict(start, time="soon"), dict(stop, time=None)])
        self.assertEqual((rows["i1"]["tier"], rows["i1"]["match"], rows["i1"]["time_differs"]),
                         (None, None, False))
        self.assertIn("no readable time", rows["i1"]["why"])
        rows = self.rows([timeless, dict(start, time="2026-12-12T00:00:00+00:00"), stop])
        self.assertEqual(rows["i1"]["tier"], None)

    def test_an_open_session_reads_still_running_not_model_not_recorded(self):
        rows = self.rows([routed("implement", "default", "10:00", issue=7),
                          session("start", "i1", "implementer", "2026-12-12T10:01:00+00:00",
                                  S77)])
        self.assertEqual((rows["i1"]["running"], rows["i1"]["unrecorded"],
                          rows["i1"]["mismatch"], rows["i1"]["time_differs"]),
                         (True, False, False, False))
        self.assertEqual(self.summary["model_unrecorded"], {})
        text = agent_records.render_text(self.summary, "records.jsonl", 0)
        self.assertIn("  i1 (implementer, claude): ran on unknown; routed default (matched by "
                      "time), mapped to opus -- still running\n", text)
        self.assertNotIn("model not recorded", text)

    def test_without_a_route_record_nothing_is_flagged(self):
        rows = self.rows(ran("i1", "implementer", "10:01", "10:30", SONNET)
                         + [routed("review", "fast", "10:00", pr=9, head=H2),
                            routed("implement", "fast", "10:40", issue=8)])
        row = rows["i1"]
        self.assertEqual((row["models"], row["tier"], row["expected"], row["mismatch"]),
                         ([SONNET], None, None, False))
        text = agent_records.render_text(self.summary, "records.jsonl", 0)
        self.assertIn(f"  i1 (implementer, claude): ran on {SONNET}; routed tier unknown", text)
        self.assertIn("Roles with a model mismatch: none", text)

    def test_without_a_map_entry_nothing_is_flagged(self):
        records = [routed("implement", "default", "10:00", issue=7),
                   *ran("i1", "implementer", "10:01", "10:30", SONNET)]
        no_tier = {"model_routing": {"models": {"claude": {"fast": "haiku"}}}}
        other_runtime = {"model_routing": {"models": {"cursor": {"default": "gpt-5.2-codex"}}}}
        for config in (None, {}, {"model_routing": {"enabled": True}}, no_tier, other_runtime):
            with self.subTest(config=config):
                row = self.rows(records, config=config)["i1"]
                self.assertEqual((row["tier"], row["expected"], row["mismatch"]),
                                 ("default", None, False))
                self.assertEqual(self.summary["model_mismatches"], {})
                self.assertIn("mapped model unknown",
                              agent_records.render_text(self.summary, "records.jsonl", 0))

    def test_without_a_recorded_model_nothing_is_flagged(self):
        # A record written before #1173, or a transcript that named no model.
        rows = self.rows([routed("implement", "default", "10:00", issue=7),
                          *ran("i1", "implementer", "10:01", "10:30"),
                          session("start", "i2", "implementer", "2026-12-12T10:02:00+00:00",
                                  S77)])
        self.assertEqual((rows["i1"]["models"], rows["i1"]["mismatch"]), ([], False))
        self.assertEqual((rows["i2"]["models"], rows["i2"]["mismatch"]), ([], False))
        self.assertIn("  i1 (implementer, claude): ran on unknown; routed default",
                      agent_records.render_text(self.summary, "records.jsonl", 0))

    def test_a_routed_tier_with_no_recorded_model_is_shown_apart_and_not_flagged(self):
        # The Sprint 67 case: a role routed to a mapped tier with no proof of what it ran
        # on. No recorded model is not a differing one, so it is no mismatch.
        rows = self.rows([routed("implement", "default", "10:00", issue=7),
                          *ran("i1", "implementer", "10:01", "10:30"),
                          routed("review", "default", "11:00", pr=9, head=H1)],
                         launches=[launched("ab" * 8, "11:05"),
                                   launched("cd" * 8, "11:06", "gpt-5.2-codex")])
        self.assertEqual([(rows[name]["unrecorded"], rows[name]["mismatch"])
                          for name in ("i1", "ab" * 8, "cd" * 8)],
                         [(True, False), (True, False), (False, False)])
        self.assertEqual([(rows[name]["match"], rows[name]["running"])
                          for name in ("i1", "ab" * 8, "cd" * 8)],
                         [("time", False), ("launch", False), ("launch", False)])
        self.assertEqual(self.summary["model_unrecorded"], {"implementer": 1, "reviewer": 1})
        self.assertEqual(self.summary["model_mismatches"], {})
        text = agent_records.render_text(self.summary, "records.jsonl", 0)
        self.assertIn("  i1 (implementer, claude): ran on unknown; routed default (matched by "
                      "time), mapped to opus -- model not recorded\n", text)
        self.assertIn(f"  launch {'ab' * 8} (reviewer, cursor): requested none, reported "
                      "unknown; routed default (matched by head), mapped to gpt-5.2-codex "
                      "-- model not recorded\n", text)
        self.assertIn("mapped to gpt-5.2-codex\n", text)  # the launch that requested it
        self.assertIn("Roles with a model mismatch: none\n", text)
        self.assertIn("Roles with a routed tier and no recorded model: implementer 1, "
                      "reviewer 1\n", text)
        rows = list(agent_records.csv_rows(self.summary))
        self.assertIn(["model_not_recorded", "implementer", 1], rows)
        self.assertNotIn("model_mismatch", [row[0] for row in rows])

    def test_no_route_or_no_map_is_not_a_model_that_was_not_recorded(self):
        records = [*ran("i1", "implementer", "10:01", "10:30"),
                   routed("review", "default", "11:00", pr=9, head=H1)]
        launches = [launched("ab" * 8, "11:05", runtime="antigravity"),
                    launched("cd" * 8, "11:06", pr=10)]
        rows = self.rows(records, launches=launches)
        self.assertEqual([rows[name]["unrecorded"] for name in ("i1", "ab" * 8, "cd" * 8)],
                         [False] * 3)
        self.assertEqual(self.summary["model_unrecorded"], {})
        text = agent_records.render_text(self.summary, "records.jsonl", 0)
        self.assertNotIn("model not recorded", text)
        self.assertIn("Roles with a routed tier and no recorded model: none\n", text)

    def test_a_review_is_matched_to_the_route_that_names_its_head(self):
        # By time alone the two routes before the session disagree; the head decides.
        rows = self.rows([routed("review", "default", "11:00", pr=9, head=H1),
                          routed("review", "fast", "11:01", pr=10, head=H2),
                          *ran("r1", "reviewer", "11:02", "11:20", "claude-haiku-5", head=H1)])
        self.assertEqual((rows["r1"]["tier"], rows["r1"]["how"], rows["r1"]["match"],
                          rows["r1"]["mismatch"], rows["r1"]["time_differs"]),
                         ("default", "head", "head", True, False))
        self.assertEqual(self.summary["model_mismatches"], {"reviewer": 1})

    def test_a_later_route_for_the_same_head_does_not_decide_an_earlier_review(self):
        # A second review of one head (the first ended without a verdict): each session
        # takes the latest route that names the head at or before its own first start.
        rows = self.rows([routed("review", "balanced", "10:00", pr=9, head=H1),
                          *ran("r1", "reviewer", "10:01", "10:20", SONNET, head=H1),
                          routed("review", "default", "10:30", pr=9, head=H1),
                          *ran("r2", "reviewer", "10:31", "10:50", OPUS, head=H1)])
        self.assertEqual([(rows[name]["tier"], rows[name]["how"], rows[name]["mismatch"])
                          for name in ("r1", "r2")],
                         [("balanced", "head", False), ("default", "head", False)])
        self.assertEqual(self.summary["model_mismatches"], {})

    def test_a_route_that_names_the_head_only_after_the_review_is_not_its_route(self):
        rows = self.rows([*ran("r0", "reviewer", "09:00", "09:20", SONNET, head=H1),
                          routed("review", "default", "10:30", pr=9, head=H1),
                          *ran("r2", "reviewer", "10:31", "10:50", OPUS, head=H1)])
        self.assertEqual((rows["r0"]["tier"], rows["r0"]["mismatch"]), (None, False))
        self.assertEqual((rows["r2"]["tier"], rows["r2"]["how"]), ("default", "head"))

    def test_routes_recorded_together_match_by_time_only_when_their_tiers_agree(self):
        # The Lead routes three tickets, then starts three Implementers: which route is
        # whose is unknown, so the tier is known only when the routes agree.
        sessions = (ran("i1", "implementer", "10:05", "10:30", OPUS)
                    + ran("i2", "implementer", "10:06", "10:31", SONNET)
                    + ran("i3", "implementer", "10:07", "10:32", OPUS))
        agree = [routed("implement", "default", f"10:0{n}", issue=n) for n in (1, 2, 3)]
        rows = self.rows(agree + sessions)
        self.assertEqual([rows[name]["tier"] for name in ("i1", "i2", "i3")], ["default"] * 3)
        self.assertEqual([rows[name]["time_differs"] for name in ("i1", "i2", "i3")],
                         [False, True, False])
        self.assertEqual((self.summary["model_mismatches"],
                          self.summary["model_time_differences"]), ({}, {"implementer": 1}))
        differ =agree[:2] + [routed("implement", "balanced", "10:03", issue=3)]
        rows = self.rows(differ + sessions)
        self.assertEqual([rows[name]["tier"] for name in ("i1", "i2", "i3")], [None] * 3)
        self.assertEqual(self.summary["model_mismatches"], {})

    def test_a_route_is_matched_by_time_to_one_session_only(self):
        rows = self.rows([routed("implement", "default", "10:00", issue=7),
                          *ran("i1", "implementer", "10:01", "10:30", OPUS),
                          *ran("i2", "implementer", "10:40", "10:50", SONNET)])
        self.assertEqual((rows["i1"]["tier"], rows["i2"]["tier"], rows["i2"]["mismatch"]),
                         ("default", None, False))

    def test_a_route_waits_for_a_session_no_longer_than_the_window(self):
        # The Lead routes a unit right before it starts its session, so a route that has
        # waited longer than the window was never followed by one: an orphan.
        self.assertEqual(agent_records.ROUTE_WAIT_MINUTES, 60)
        orphan = routed("rebase", "fast", "10:00", pr=9)
        rows = self.rows([orphan, *ran("i1", "implementer", "11:00", "11:20", OPUS)])
        self.assertEqual((rows["i1"]["tier"], rows["i1"]["how"], rows["i1"]["mismatch"],
                          rows["i1"]["time_differs"]), ("fast", "time", False, True))
        rows = self.rows([orphan, *ran("i1", "implementer", "11:01", "11:20", OPUS)])
        self.assertEqual((rows["i1"]["tier"], rows["i1"]["mismatch"],
                          rows["i1"]["time_differs"]), (None, False, False))
        self.assertIn("in the 60 minutes before its start", rows["i1"]["why"])
        self.assertEqual(self.summary["model_mismatches"], {})

    def test_a_stale_route_does_not_hide_the_tier_of_the_routes_after_it(self):
        # Without the window the orphan waits for ever, and every later tier of the role
        # reads unknown once it differs from the orphan's.
        rows = self.rows([routed("rebase", "fast", "08:00", pr=9),
                          routed("implement", "default", "10:00", issue=7),
                          *ran("i1", "implementer", "10:01", "10:30", SONNET),
                          routed("implement", "default", "10:40", issue=8),
                          *ran("i2", "implementer", "10:41", "10:50", OPUS)])
        self.assertEqual([(rows[name]["tier"], rows[name]["time_differs"])
                          for name in ("i1", "i2")], [("default", True), ("default", False)])
        self.assertEqual(self.summary["model_mismatches"], {})

    def test_a_launch_is_matched_by_its_pull_request_and_head(self):
        records = [routed("review", "default", "11:00", pr=9, head=H1),
                   routed("review", "fast", "11:01", pr=10, head=H2)]
        cases = ((("gpt-5.2-codex", None), False), (("gpt-5.2-codex", "gpt-5.2-codex"), False),
                 (("composer-2", None), True), (("gpt-5.2-codex", "composer-2"), True),
                 ((None, "composer-2"), True), ((None, None), False))
        for (requested, reported), flagged in cases:
            with self.subTest(requested=requested, reported=reported):
                rows = self.rows(records, launches=[launched("ab" * 8, "11:05", requested,
                                                             reported)])
                row = rows["ab" * 8]
                self.assertEqual((row["kind"], row["role"], row["runtime"], row["requested"],
                                  row["reported"], row["tier"], row["how"], row["match"],
                                  row["expected"], row["mismatch"], row["time_differs"]),
                                 ("launch", "reviewer", "cursor", requested, reported,
                                  "default", "head", "launch", "gpt-5.2-codex", flagged,
                                  False))
        text = agent_records.render_text(self.summary, "records.jsonl", 0)
        self.assertIn(f"  launch {'ab' * 8} (reviewer, cursor): requested none, reported "
                      "unknown; routed default (matched by head), mapped to gpt-5.2-codex", text)

    def test_a_launch_without_a_route_for_its_pull_request_is_not_flagged(self):
        records = [routed("review", "default", "11:00", pr=10, head=H2),
                   routed("review", "default", "11:30", pr=9, head=H1)]  # after the launch
        launches = [launched("ab" * 8, "11:05", "composer-2"),
                    launched("cd" * 8, "11:06", "composer-2", pr=None, runtime=None),
                    launched("ef" * 8, "11:07", "composer-2", pr=10, head=H2,
                             runtime="antigravity")]
        rows = self.rows(records, launches=launches)
        self.assertEqual([(rows[name]["tier"], rows[name]["expected"], rows[name]["mismatch"])
                          for name in ("ab" * 8, "cd" * 8, "ef" * 8)],
                         [(None, None, False), (None, None, False), ("default", None, False)])

    def test_a_route_without_a_head_matches_a_launch_by_its_pull_request(self):
        # With model_routing.enabled false the router records no head (#1283).
        rows = self.rows([routed("review", "default", "11:00", pr=9)],
                         launches=[launched("ab" * 8, "11:05", "composer-2")])
        self.assertEqual((rows["ab" * 8]["how"], rows["ab" * 8]["match"],
                          rows["ab" * 8]["mismatch"]), ("pr", "launch", True))
        self.assertEqual(self.summary["model_mismatches"], {"reviewer": 1})

    def test_a_launch_belongs_to_the_sprint_of_its_base(self):
        launches = [launched("ab" * 8, "11:05", "composer-2")]
        self.assertEqual(self.rows([], launches=launches, sprint=76), {})
        self.assertEqual(list(self.rows([], launches=launches, sprint=None)), ["ab" * 8])

    def test_an_earlier_cursor_launch_is_read_beside_a_grok_launch(self):
        # #1389 AC2: launches now record `grok`; a row written before names `cursor` and is
        # still read, compared only with a `cursor` entry a project still maps, never with
        # the grok map (it ran another CLI).
        grok_map = {"model_routing": {"enabled": True, "models": {
            "claude": {"default": "opus"}, "grok": {"default": "grok-4.7"}}}}
        records = [routed("review", "default", "11:00", pr=9, head=H1),
                   routed("review", "default", "11:01", pr=10, head=H2)]
        launches = [launched("ab" * 8, "11:05", "gpt-5.2-codex", "composer-2"),
                    launched("cd" * 8, "11:06", "grok-4.7", "grok-4.7", pr=10, head=H2,
                             runtime="grok")]
        rows = self.rows(records, config=grok_map, launches=launches)
        self.assertEqual([(rows[name]["runtime"], rows[name]["requested"],
                           rows[name]["reported"], rows[name]["expected"],
                           rows[name]["mismatch"]) for name in ("ab" * 8, "cd" * 8)],
                         [("cursor", "gpt-5.2-codex", "composer-2", None, False),
                          ("grok", "grok-4.7", "grok-4.7", "grok-4.7", False)])
        self.assertEqual(self.summary["model_mismatches"], {})

    def test_a_reported_unknown_is_no_model(self):
        # #1389 AC3: Grok's init line names the model `unknown` when none is known
        # (G/14-headless-mode.md:513); an earlier status that kept it records no model.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "launches.jsonl"
            path.write_text(json.dumps({
                "id": "ab" * 8, "role": "reviewer", "pr": 9, "base": S77,
                "head_at_start": H1, "time": "2026-12-12T11:05:00Z", "model": None,
                "runtime": "cursor"}) + "\n")
            for value in ("unknown", "Unknown", "grok-4.7"):
                with self.subTest(value=value):
                    state = Path(directory) / "launches" / ("ab" * 8)
                    state.mkdir(parents=True, exist_ok=True)
                    (state / "status.json").write_text(json.dumps(
                        {"state": "done", "model_reported": value}))
                    [launch] = agent_records.load_launches(path)
                    self.assertEqual(launch["reported"],
                                     None if value.lower() == "unknown" else value)


class TimeMatchGuardTest(unittest.TestCase):
    """The guard of #1173 AC3: whatever tier a time match shows, a session matched only by
    time is never in the mismatch output. Every small history of one role is tried: one to
    three routed sessions, each running the mapped model of its own route's tier and
    started at or after it, with and without one route no session followed and one session
    that was never routed."""

    GRID = (0, 30, 95)  # minutes after 10:00; 95 is past the wait of a route recorded at 0
    TIERS = {"fast": "claude-haiku-5", "default": OPUS}

    @staticmethod
    def clock(minutes):
        return f"{10 + minutes // 60:02d}:{minutes % 60:02d}"

    def histories(self):
        pairs = [(sent, began, tier) for sent in self.GRID for began in self.GRID
                 if sent <= began for tier in self.TIERS]
        orphans = [None] + [(sent, tier) for sent in self.GRID for tier in self.TIERS]
        strays = [None] + [(began, model) for began in self.GRID
                           for model in self.TIERS.values()]
        for count in (1, 2, 3):
            for chosen in itertools.combinations_with_replacement(pairs, count):
                for orphan, stray in itertools.product(orphans, strays):
                    timed = []
                    for number, (sent, began, tier) in enumerate(chosen):
                        timed.append((sent, 0, [routed("implement", tier, self.clock(sent),
                                                       issue=number)]))
                        timed.append((began, 1, ran(f"i{number}", "implementer",
                                                    self.clock(began), self.clock(began + 4),
                                                    self.TIERS[tier])))
                    if orphan:
                        timed.append((orphan[0], 0, [routed("rebase", orphan[1],
                                                            self.clock(orphan[0]), pr=9)]))
                    if stray:
                        timed.append((stray[0], 1, ran("stray", "implementer",
                                                       self.clock(stray[0]),
                                                       self.clock(stray[0] + 4), stray[1])))
                    timed.sort(key=lambda each: each[:2])
                    yield [record for _, _, group in timed for record in group]

    def test_no_session_matched_only_by_time_is_ever_in_the_mismatch_output(self):
        histories = marked = 0
        for records in self.histories():
            histories += 1
            summary = agent_records.summarise(records, config=MAP)
            rows = summary["session_models"]
            facts = [(row["id"], row["tier"], row["match"], row["models"]) for row in rows]
            self.assertTrue(all(row["match"] in ("time", None) for row in rows), facts)
            self.assertFalse(any(row["mismatch"] for row in rows), facts)
            self.assertEqual(summary["model_mismatches"], {}, facts)
            differing = sum(1 for row in rows if row["time_differs"])
            self.assertEqual(sum(summary["model_time_differences"].values()), differing)
            if differing:
                marked += 1
                text = agent_records.render_text(summary, "records.jsonl", 0)
                self.assertNotIn("MISMATCH", text, facts)
                self.assertEqual(text.count(SOFT_MARK + "\n"), differing, facts)
                self.assertIn("Roles with a model mismatch: none\n", text, facts)
                self.assertNotIn("model_mismatch",
                                 [row[0] for row in agent_records.csv_rows(summary)], facts)
        self.assertEqual(histories, 454 * 49)
        # The histories do hold time matches whose tier is not the session's own (an
        # orphan route's, an unrouted session's): the softer mark is where they land.
        self.assertGreater(marked, 0)


class ModelReportFilterTest(unittest.TestCase):
    """A filter chooses the rows that are shown, never the route a session is matched to
    (#1173 AC3): a row reads the same with and without it."""

    FACTS = ("role", "models", "tier", "how", "why", "expected", "mismatch")

    def rows(self, records, **filters):
        summary = agent_records.summarise(records, config=MAP, **filters)
        return {row["id"]: {name: row[name] for name in self.FACTS}
                for row in summary["session_models"]}

    def test_since_does_not_hand_a_route_to_the_next_session(self):
        # i0 took the route before the cutoff and stopped after it; i1 has no route.
        records = [route("rebase", "fast", "none", "2026-12-11T23:50:00+00:00", sprint=77,
                         branch=S77),
                   session("start", "i0", "implementer", "2026-12-11T23:51:00+00:00", S77),
                   session("start", "i1", "implementer", "2026-12-12T00:05:00+00:00", S77),
                   session("stop", "i0", "implementer", "2026-12-12T00:10:00+00:00", S77,
                           model="claude-haiku-5", models=["claude-haiku-5"]),
                   session("stop", "i1", "implementer", "2026-12-12T00:30:00+00:00", S77,
                           model=OPUS, models=[OPUS])]
        every, late = self.rows(records), self.rows(records, since="2026-12-12")
        self.assertEqual((every["i0"]["tier"], every["i0"]["mismatch"]), ("fast", False))
        self.assertEqual((every["i1"]["tier"], every["i1"]["mismatch"]), (None, False))
        self.assertEqual(late, every)

    def test_since_drops_the_rows_of_sessions_that_ended_before_it(self):
        records = [routed("implement", "default", "10:00", issue=7),
                   *ran("i1", "implementer", "10:01", "10:30", SONNET)]
        self.assertEqual(list(self.rows(records, since="2026-12-12")), ["i1"])
        self.assertEqual(self.rows(records, since="2026-12-13"), {})

    def test_a_sprint_does_not_hand_a_route_to_the_next_session(self):
        # i0 of sprint 76 took the route; with --sprint 77 it is not shown and i1 of
        # sprint 77 still has no route.
        records = [routed("implement", "default", "10:00", issue=7),
                   session("start", "i0", "implementer", "2026-12-12T10:01:00+00:00",
                           "feat/ticket-76.1-x"),
                   *ran("i1", "implementer", "10:05", "10:30", SONNET)]
        every, one = self.rows(records), self.rows(records, sprint=77)
        self.assertEqual(list(one), ["i1"])
        self.assertEqual((one["i1"]["tier"], one["i1"]["mismatch"]), (None, False))
        self.assertEqual(one["i1"], every["i1"])


class ModelReportScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.file, self.config = self.tmp / "records.jsonl", self.tmp / "config.json"
        records = [routed("implement", "default", "10:00", issue=7),
                   *ran("i1", "implementer", "10:01", "10:30", SONNET),
                   routed("review", "default", "11:00", pr=9, head=H1)]
        self.file.write_text("".join(json.dumps(r) + "\n" for r in records))
        self.config.write_text(json.dumps(MAP))
        self.launches = self.tmp / "agents" / "launches.jsonl"
        state = self.tmp / "agents" / "launches" / ("ab" * 8)
        state.mkdir(parents=True)
        launch = {"id": "ab" * 8, "role": "reviewer", "pr": 9, "base": S77,
                  "head_at_start": H1, "worktree": "/w", "launcher_pid": 1,
                  "time": "2026-12-12T11:05:00Z", "model": "gpt-5.2-codex", "runtime": "cursor"}
        old = {"id": "cd" * 8, "role": "reviewer", "pr": 9, "base": S77, "head_at_start": H1,
               "worktree": "/w", "launcher_pid": 1, "time": "2026-12-12T11:06:00Z"}
        self.launches.write_text("not json\n[1]\n" + json.dumps(launch) + "\n"
                                 + json.dumps(old) + "\n"
                                 + json.dumps(dict(launch, id="../../x")) + "\n")
        (state / "status.json").write_text(json.dumps({"state": "done",
                                                       "model_reported": "composer-2"}))

    def run_records(self, *args):
        return run_script(SCRIPT, ["--file", str(self.file), "--sprint", "77", *args])

    def test_load_launches_reads_the_record_and_the_reported_model_of_its_status(self):
        first, second = agent_records.load_launches(self.launches)
        self.assertEqual((first["id"], first["role"], first["pr"], first["base"], first["head"],
                          first["runtime"], first["requested"], first["reported"]),
                         ("ab" * 8, "reviewer", 9, S77, H1, "cursor", "gpt-5.2-codex",
                          "composer-2"))
        # A record written before #1173 has no model or runtime, and this one no status.
        self.assertEqual((second["id"], second["runtime"], second["requested"],
                          second["reported"]), ("cd" * 8, None, None, None))
        self.assertEqual(agent_records.load_launches(self.tmp / "missing.jsonl"), [])
        self.assertEqual(agent_records.load_launches(None), [])

    def test_the_report_shows_each_model_and_flags_the_roles_that_differ(self):
        result = self.run_records("--config", str(self.config), "--launches", str(self.launches))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Models per session and launch", result.stdout)
        # The session is matched by time: marked and counted apart, never flagged.
        self.assertIn(f"  i1 (implementer, claude): ran on {SONNET}; routed default (matched "
                      f"by time), mapped to opus{SOFT_MARK}\n", result.stdout)
        self.assertIn(f"  launch {'ab' * 8} (reviewer, cursor): requested gpt-5.2-codex, "
                      "reported composer-2; routed default (matched by head), mapped to "
                      "gpt-5.2-codex -- MISMATCH\n", result.stdout)
        self.assertEqual(result.stdout.count("MISMATCH"), 1)
        self.assertIn("Roles with a model mismatch: reviewer 1\n", result.stdout)
        self.assertIn(SOFT_COUNT + "implementer 1\n", result.stdout)
        summary = json.loads(self.run_records("--config", str(self.config), "--launches",
                                              str(self.launches), "--format", "json").stdout)
        self.assertEqual(summary["model_mismatches"], {"reviewer": 1})
        self.assertEqual(summary["model_time_differences"], {"implementer": 1})
        self.assertEqual({row["id"]: row["match"] for row in summary["session_models"]},
                         {"i1": "time", "ab" * 8: "launch", "cd" * 8: "launch"})
        rows = list(csv.reader(io.StringIO(self.run_records(
            "--config", str(self.config), "--launches", str(self.launches),
            "--format", "csv").stdout)))
        self.assertIn(["session_models", f"launch {'ab' * 8}", "gpt-5.2-codex; composer-2"], rows)
        self.assertEqual([row for row in rows if row[0] == "model_mismatch"],
                         [["model_mismatch", "reviewer", "1"]])
        self.assertIn(["model_differs_by_time", "implementer", "1"], rows)

    def test_with_a_file_and_no_config_or_launches_nothing_is_read_or_flagged(self):
        result = self.run_records()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"  i1 (implementer, claude): ran on {SONNET}; routed default (matched "
                      "by time), mapped model unknown", result.stdout)
        self.assertNotIn("  launch ", result.stdout)  # a launch's row, not the heading
        self.assertIn("Roles with a model mismatch: none", result.stdout)

    def test_an_unreadable_config_flags_nothing(self):
        self.config.write_text("{not json")
        for path in (self.config, self.tmp / "missing.json", self.tmp):
            with self.subTest(path=path):
                result = self.run_records("--config", str(path))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Roles with a model mismatch: none", result.stdout)

    def test_the_help_states_how_models_are_compared(self):
        result = run_script(SCRIPT, ["--help"])
        text = " ".join(result.stdout.split())
        self.assertIn("model_routing.models", text)
        self.assertIn("whole segments", text)
        self.assertIn("matched only by time is never flagged", text)
        self.assertNotIn("A role is flagged when a model it recorded", text)

    def test_the_module_states_the_rule_for_a_time_match(self):
        text = " ".join(agent_records.__doc__.split())
        self.assertIn("matched only by time is never flagged", text)
        self.assertIn("best guess", text)

    def test_records_with_and_without_a_model_load_and_a_malformed_model_is_skipped(self):
        stop = ran("i9", "implementer", "12:00", "12:10", OPUS)[1]
        bad = [dict(stop, model=7), dict(stop, models="opus"), dict(stop, models=[OPUS, 7])]
        with open(self.file, "a", encoding="utf-8") as handle:
            handle.writelines(json.dumps(record) + "\n" for record in [stop, *bad])
        records, skipped = agent_records.load(self.file)
        self.assertEqual((len(records), skipped), (5, 3))

    def test_the_report_writes_nothing(self):
        before = (self.file.read_bytes(), self.launches.read_bytes(), self.config.read_bytes())
        self.run_records("--config", str(self.config), "--launches", str(self.launches))
        self.assertEqual((self.file.read_bytes(), self.launches.read_bytes(),
                          self.config.read_bytes()), before)


USAGE_NAMES = ("turns", "input_tokens", "output_tokens", "cache_creation_input_tokens",
               "cache_read_input_tokens")
TOKENS_HEADING = "\nTokens and turns per session"
MAIN_SESSION_NOTE = ("The main session's tokens are not recorded (it writes no stop record), "
                     "so no total here holds the Lead's.")


def used(turns, input_tokens, output_tokens, cache_creation, cache_read):
    """The token fields a stop record holds since #965."""
    return dict(zip(USAGE_NAMES, (turns, input_tokens, output_tokens, cache_creation,
                                  cache_read)))


def worked(agent, role, branch, time, usage=None, **extra):
    """A session's start and one stop on `branch` at `time` (HH:MM), with `usage` fields."""
    return [session("start", agent, role, f"2026-12-21T{time}:00+00:00", branch,
                    **{k: v for k, v in extra.items() if k == "runtime"}),
            session("stop", agent, role, f"2026-12-21T{time}:30+00:00", branch,
                    **(usage or {}), **extra)]


class TokenReportTest(unittest.TestCase):
    """Ticket 103.1 AC4 and AC5 (#965): the turns and token sums of the stop records per
    session, role, ticket and selection, and what the report cannot count."""

    FIRST, SECOND, THIRD = used(10, 100, 1000, 10000, 100000), used(4, 40, 400, 4000, 40000), \
        used(2, 20, 200, 2000, 20000)
    RECORDS = [
        *worked("i1", "implementer", "feat/ticket-103.1-tokens", "10:00", FIRST),
        *worked("i2", "implementer", "feat/ticket-103.2-other", "10:10", SECOND),
        # A detached checkout: the worktree path names the ticket.
        *worked("r1", "reviewer", None, "10:20", THIRD,
                worktree="/home/proj/skills-ticket-103.1"),
        # On the sprint branch: no ticket.
        *worked("g1", "integrator", "feat/sprint-103-measure", "10:30", used(1, 1, 1, 1, 1)),
        # A stop that holds no token field: the transcript was not read.
        *worked("i3", "implementer", "feat/ticket-103.2-other", "10:40"),
        # A runtime whose transcript holds no usage.
        *worked("k1", "reviewer", "feat/ticket-103.2-other", "10:50", runtime="grok"),
        # Another sprint.
        *worked("x1", "implementer", "feat/ticket-102.1-old", "11:00", used(7, 7, 7, 7, 7)),
    ]

    def summary(self, records=None, **filters):
        filters.setdefault("sprint", "103")
        return agent_records.summarise(self.RECORDS if records is None else records,
                                       **filters)["tokens"]

    def counts(self, group):
        return {name: group[name] for name in USAGE_NAMES}

    def test_each_session_shows_its_turns_and_token_sums(self):
        rows = {row["agent_id"]: row for row in self.summary()["sessions"]}
        self.assertEqual(sorted(rows), ["g1", "i1", "i2", "i3", "k1", "r1"])
        self.assertEqual(self.counts(rows["i1"]), self.FIRST)
        self.assertEqual((rows["i1"]["role"], rows["i1"]["runtime"], rows["i1"]["ticket"],
                          rows["i1"]["recorded"], rows["i1"]["why"]),
                         ("implementer", "claude", "103.1", True, None))
        self.assertEqual((rows["r1"]["ticket"], rows["g1"]["ticket"]), ("103.1", "no ticket"))

    def test_a_session_is_counted_once_from_its_last_stop_that_holds_the_fields(self):
        # A blocked stop, a later stop with larger sums, then a stop that read nothing: the
        # sums are the session's up to each stop, so the last that holds them is its total.
        records = [session("start", "i1", "implementer", "2026-12-21T10:00:00+00:00",
                           "feat/ticket-103.1-tokens"),
                   session("stop", "i1", "implementer", "2026-12-21T10:10:00+00:00",
                           "feat/ticket-103.1-tokens", outcome="blocked",
                           blocked_by=["gate"], **self.THIRD),
                   session("stop", "i1", "implementer", "2026-12-21T10:20:00+00:00",
                           "feat/ticket-103.1-tokens", **self.FIRST),
                   session("stop", "i1", "implementer", "2026-12-21T10:30:00+00:00",
                           "feat/ticket-103.1-tokens")]
        tokens = self.summary(records)
        self.assertEqual(self.counts(tokens["sessions"][0]), self.FIRST)
        self.assertEqual(self.counts(tokens["total"]), self.FIRST)
        self.assertEqual((tokens["total"]["sessions"], tokens["total"]["partial"]), (1, False))

    def test_the_roles_sum_their_sessions(self):
        roles = self.summary()["by_role"]
        self.assertEqual(sorted(roles), ["implementer", "integrator", "reviewer"])
        self.assertEqual(self.counts(roles["implementer"]), used(14, 140, 1400, 14000, 140000))
        self.assertEqual(self.counts(roles["reviewer"]), self.THIRD)
        self.assertEqual(self.counts(roles["integrator"]), used(1, 1, 1, 1, 1))

    def test_the_tickets_sum_their_sessions_and_the_rest_is_no_ticket(self):
        tickets = self.summary()["by_ticket"]
        self.assertEqual(list(tickets), ["103.1", "103.2", "no ticket"])
        self.assertEqual(self.counts(tickets["103.1"]), used(12, 120, 1200, 12000, 120000))
        self.assertEqual(self.counts(tickets["103.2"]), self.SECOND)
        self.assertEqual(self.counts(tickets["no ticket"]), used(1, 1, 1, 1, 1))
        self.assertEqual((tickets["103.1"]["sessions"], tickets["103.2"]["sessions"]), (2, 3))

    def test_the_total_is_the_whole_selection(self):
        self.assertEqual(self.counts(self.summary()["total"]),
                         used(17, 161, 1601, 16001, 160001))
        self.assertEqual(self.counts(self.summary(sprint=None)["total"]),
                         used(24, 168, 1608, 16008, 160008))
        self.assertEqual(self.counts(self.summary(sprint="102")["total"]), used(7, 7, 7, 7, 7))
        since = self.summary(sprint=None, since="2026-12-22")
        self.assertEqual((since["sessions"], since["total"]["sessions"]), ([], 0))

    def test_sessions_without_the_fields_are_counted_as_not_recorded(self):
        tokens = self.summary()
        implementer, reviewer = tokens["by_role"]["implementer"], tokens["by_role"]["reviewer"]
        self.assertEqual((implementer["sessions"], implementer["recorded"],
                          implementer["not_recorded"], implementer["no_usage_runtime"],
                          implementer["partial"]), (3, 2, 1, 0, True))
        self.assertEqual((reviewer["sessions"], reviewer["recorded"], reviewer["not_recorded"],
                          reviewer["no_usage_runtime"], reviewer["partial"]),
                         (2, 1, 1, 1, True))
        integrator = tokens["by_role"]["integrator"]
        self.assertEqual((integrator["not_recorded"], integrator["partial"]), (0, False))
        self.assertEqual((tokens["total"]["sessions"], tokens["total"]["not_recorded"],
                          tokens["total"]["no_usage_runtime"], tokens["total"]["partial"]),
                         (6, 2, 1, True))
        self.assertTrue(tokens["by_ticket"]["103.2"]["partial"])
        self.assertFalse(tokens["by_ticket"]["103.1"]["partial"])

    def test_a_runtime_that_writes_no_usage_is_named_and_not_called_unread(self):
        rows = {row["agent_id"]: row for row in self.summary()["sessions"]}
        self.assertEqual((rows["k1"]["recorded"], rows["k1"]["why"], rows["k1"]["runtime"]),
                         (False, "runtime writes no usage", "grok"))
        self.assertEqual((rows["i3"]["recorded"], rows["i3"]["why"]),
                         (False, "tokens not recorded"))
        self.assertEqual(self.counts(rows["k1"]), dict.fromkeys(USAGE_NAMES))

    def test_a_stop_with_a_part_of_the_fields_or_a_negative_one_is_not_recorded(self):
        for name, fields in (("a part", {"turns": 3, "input_tokens": 5}),
                             ("negative", dict(self.FIRST, output_tokens=-1))):
            with self.subTest(fields=name):
                tokens = self.summary(worked("i1", "implementer", "feat/ticket-103.1-t",
                                             "10:00", fields))
                self.assertEqual((tokens["sessions"][0]["recorded"],
                                  tokens["total"]["not_recorded"]), (False, 1))

    def test_the_summary_says_the_main_session_is_not_recorded(self):
        tokens = self.summary()
        self.assertEqual(tokens["main_session"], "not recorded")
        self.assertEqual(tokens["cap_bytes"],
                         agent_records.session_records.TRANSCRIPT_USAGE_BYTES)

    def test_a_token_field_of_the_wrong_type_makes_the_record_malformed(self):
        [_, stop] = worked("i1", "implementer", "feat/ticket-103.1-t", "10:00", self.FIRST)
        self.assertTrue(agent_records.well_formed(stop))
        for name in USAGE_NAMES:
            for bad in ("12", 1.5, True, [1]):
                with self.subTest(name=name, value=bad):
                    self.assertFalse(agent_records.well_formed(dict(stop, **{name: bad})))

    def test_the_ticket_comes_from_a_branch_or_a_worktree_path(self):
        for branch, worktree, ticket in [
                ("feat/ticket-103.1-tokens", None, "103.1"),
                ("perf/ticket-15d.2-speed", None, "15d.2"),
                ("feat/ticket-7.10", None, "7.10"),
                (None, "/home/proj/skills-ticket-44.3", "44.3"),
                ("worktree-agent-abc", "/w/.claude/worktrees/ticket-15d.1", "15d.1"),
                ("feat/sprint-103-measure", None, None), ("feat/ticket-103-x", None, None),
                (None, None, None)]:
            with self.subTest(branch=branch, worktree=worktree):
                self.assertEqual(agent_records.ticket_of(branch, worktree), ticket)


class TokenReportScriptTest(unittest.TestCase):
    """Ticket 103.1 AC4 and AC5: the token report in text, JSON and CSV."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file = tmp / "records.jsonl"
        self.file.write_text("".join(json.dumps(r) + "\n" for r in TokenReportTest.RECORDS),
                             encoding="utf-8")

    def run_records(self, *args):
        result = run_script(SCRIPT, ["--file", str(self.file), *args])
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_the_text_shows_sessions_roles_tickets_and_the_total(self):
        section = self.run_records("--sprint", "103").split(TOKENS_HEADING)[1]
        for line in (
                "  i1 (implementer, claude, ticket 103.1): 10 turn(s); input 100, output 1000, "
                "cache creation 10000, cache read 100000",
                "  r1 (reviewer, claude, ticket 103.1): 2 turn(s); input 20, output 200, "
                "cache creation 2000, cache read 20000",
                "  g1 (integrator, claude, no ticket): 1 turn(s); input 1, output 1, "
                "cache creation 1, cache read 1",
                "  i3 (implementer, claude, ticket 103.2): tokens not recorded",
                "  k1 (reviewer, grok, ticket 103.2): this runtime writes no usage",
                "Tokens and turns per role:",
                "  implementer: 14 turn(s); input 140, output 1400, cache creation 14000, "
                "cache read 140000; over 2 of 3 session(s); tokens not recorded: 1 -- partial",
                "  integrator: 1 turn(s); input 1, output 1, cache creation 1, cache read 1; "
                "over 1 of 1 session(s); tokens not recorded: 0",
                "  reviewer: 2 turn(s); input 20, output 200, cache creation 2000, "
                "cache read 20000; over 1 of 2 session(s); tokens not recorded: 1 (1 on a "
                "runtime that writes no usage) -- partial",
                "Tokens and turns per ticket:",
                "  103.1: 12 turn(s); input 120, output 1200, cache creation 12000, "
                "cache read 120000; over 2 of 2 session(s); tokens not recorded: 0",
                "  103.2: 4 turn(s); input 40, output 400, cache creation 4000, "
                "cache read 40000; over 1 of 3 session(s); tokens not recorded: 2 (1 on a "
                "runtime that writes no usage) -- partial",
                "  no ticket: 1 turn(s); input 1, output 1, cache creation 1, cache read 1; "
                "over 1 of 1 session(s); tokens not recorded: 0",
                "Tokens and turns in total: 17 turn(s); input 161, output 1601, "
                "cache creation 16001, cache read 160001; over 4 of 6 session(s); tokens not "
                "recorded: 2 (1 on a runtime that writes no usage) -- partial",
                MAIN_SESSION_NOTE):
            with self.subTest(line=line):
                self.assertIn(line, section.splitlines())
        self.assertNotIn("x1", section)

    def test_the_text_says_what_tokens_not_recorded_means(self):
        text = self.run_records("--sprint", "103")
        self.assertIn("`tokens not recorded`: the session's transcript was missing, "
                      "unreadable or over 64 MiB at its stop, its stop was written before "
                      "the fields existed, or it has no stop.", text.splitlines())

    def test_since_a_date_shows_the_tokens_too(self):
        section = self.run_records("--since", "2026-12-21").split(TOKENS_HEADING)[1]
        self.assertIn("  x1 (implementer, claude, ticket 102.1): 7 turn(s); input 7, output 7, "
                      "cache creation 7, cache read 7", section.splitlines())
        self.assertIn("Tokens and turns in total: 24 turn(s);", section)

    def test_a_selection_without_sessions_says_none_and_keeps_the_note(self):
        section = self.run_records("--sprint", "99").split(TOKENS_HEADING)[1]
        self.assertIn("  none", section.splitlines())
        self.assertIn(MAIN_SESSION_NOTE, section.splitlines())
        self.assertNotIn("-- partial", section)

    def test_json_carries_the_same_numbers(self):
        tokens = json.loads(self.run_records("--sprint", "103", "--format", "json"))["tokens"]
        self.assertEqual(tokens, json.loads(json.dumps(
            agent_records.summarise(TokenReportTest.RECORDS, sprint="103")["tokens"])))
        self.assertEqual((tokens["total"]["turns"], tokens["total"]["cache_read_input_tokens"],
                          tokens["total"]["partial"], tokens["main_session"]),
                         (17, 160001, True, "not recorded"))

    def test_csv_carries_each_session_role_ticket_and_the_total(self):
        rows = list(csv.reader(io.StringIO(self.run_records("--sprint", "103", "--format",
                                                            "csv"))))
        for row in (["tokens_session", "i1 turns", "10"],
                    ["tokens_session", "i1 cache_read_input_tokens", "100000"],
                    ["tokens_session", "i1 ticket", "103.1"],
                    ["tokens_session", "i3 not_recorded", "tokens not recorded"],
                    ["tokens_session", "k1 not_recorded", "runtime writes no usage"],
                    ["tokens_role", "implementer output_tokens", "1400"],
                    ["tokens_role", "implementer sessions", "3"],
                    ["tokens_role", "implementer not_recorded", "1"],
                    ["tokens_role", "reviewer no_usage_runtime", "1"],
                    ["tokens_role", "reviewer partial", "1"],
                    ["tokens_role", "integrator partial", "0"],
                    ["tokens_ticket", "103.1 input_tokens", "120"],
                    ["tokens_ticket", "no ticket turns", "1"],
                    ["tokens_total", "turns", "17"],
                    ["tokens_total", "cache_creation_input_tokens", "16001"],
                    ["tokens_total", "partial", "1"],
                    ["tokens_main_session", "main", "not recorded"]):
            with self.subTest(row=row):
                self.assertIn(row, rows)
        self.assertNotIn(["tokens_session", "i3 turns", ""], rows)

    def test_records_written_before_the_fields_report_every_session_as_not_recorded(self):
        tokens = agent_records.summarise(RECORDS)["tokens"]
        self.assertEqual((tokens["total"]["sessions"], tokens["total"]["recorded"],
                          tokens["total"]["partial"]), (3, 0, True))
        self.assertEqual({row["why"] for row in tokens["sessions"]}, {"tokens not recorded"})


def detached(agent, role, time, work_branch=None, source="tip", usage=None, branch=None):
    """A detached session's start and stop at `time` (HH:MM) in a worktree that names no
    ticket; the stop names `work_branch` (#1879), or holds neither field when it is None."""
    worktree = f"/r/.claude/worktrees/agent-{agent}"
    work = {} if work_branch is None else {"work_branch": work_branch,
                                           "work_branch_from": source}
    return [session("start", agent, role, f"2026-12-26T{time}:00+00:00", branch,
                    worktree=worktree),
            session("stop", agent, role, f"2026-12-26T{time}:30+00:00", branch,
                    worktree=worktree, **(usage or {}), **work)]


class WorkBranchReportTest(unittest.TestCase):
    """#1879 AC4: a session whose records name no sprint belongs to the sprint its stop's
    `work_branch` names, before the Sessions table, a lead_stop or a decision; its tokens sum
    under the ticket; its decisions, deny redos and section reads count in that sprint; the
    last stop that names a branch decides; a sprint or changelog branch gives no ticket."""

    A, B = used(10, 100, 1000, 10000, 100000), used(1, 2, 3, 4, 5)
    RECORDS = [
        *detached("w1", "implementer", "10:00", "feat/ticket-104b.1-key", usage=A),
        decision("deny", "git merge dev", "No local merges.", "2026-12-26T10:05:00+00:00",
                 None, "implementer", "w1"),
        deny_redo("w1", "implementer", "2026-12-26T10:06:00+00:00", None),
        {"record": "section_read", "v": 1, "time": "2026-12-26T10:07:00+00:00",
         "runtime": "claude", "agent_type": "implementer", "agent_id": "w1", "branch": None,
         "skill": "agent-delivery", "section": 2, "file": "references/2-roles.md",
         "how": "read", "tree": ".agents", "session": "s1"},
        # A lead_stop written from another sprint's branch does not move it.
        lead_stop("w1", "2026-12-26T10:40:00+00:00", "feat/sprint-99-z", "implementer"),
        # Three stops: the last that names a branch decides, a later null one does not.
        *detached("w2", "reviewer", "11:00", "feat/ticket-104b.1-key", "checkout"),
        session("stop", "w2", "reviewer", "2026-12-26T11:40:00+00:00", None,
                work_branch="fix/ticket-104b.2c-split", work_branch_from="checkout", **B),
        session("stop", "w2", "reviewer", "2026-12-26T11:50:00+00:00", None,
                work_branch=None, work_branch_from=None),
        # On the sprint branch and on the changelog branch: the sprint, no ticket.
        *detached("w3", "integrator", "12:00", "feat/sprint-104b-session-ticket-key"),
        *detached("w4", "integrator", "12:10", "docs/sprint-104b-changelog", "branch"),
        # Records written before #1879 and a stop that names no work branch: as before.
        *detached("w5", "implementer", "12:20"),
        *detached("w6", "implementer", "12:30", None),
        # A name of no work branch shape, as a hand edit could leave: ignored.
        *detached("w7", "implementer", "12:40", "dev"),
    ]

    def summary(self, sprint="104b", table=None):
        return agent_records.summarise(self.RECORDS, sprint=sprint, table=table)

    def test_the_work_branch_names_the_session_sprint_and_ticket(self):
        tokens = self.summary()["tokens"]
        rows = {row["agent_id"]: row["ticket"] for row in tokens["sessions"]}
        self.assertEqual(rows, {"w1": "104b.1", "w2": "104b.2", "w3": "no ticket",
                                "w4": "no ticket"})
        self.assertEqual({name: tokens["by_ticket"][name]["turns"]
                          for name in tokens["by_ticket"]},
                         {"104b.1": 10, "104b.2": 1, "no ticket": 0})
        self.assertEqual(self.summary(sprint="104")["tokens"]["sessions"], [])

    def test_the_work_branch_comes_before_the_sessions_table_and_a_lead_stop(self):
        summary = self.summary(table={"w1": "99", "w5": "104b"})
        self.assertIn("w1", {row["agent_id"] for row in summary["tokens"]["sessions"]})
        self.assertEqual([row["agent_id"] for row in summary["lead_stops"]], ["w1"])
        # A session that names no work branch still takes the table's sprint.
        self.assertIn("w5", {row["agent_id"] for row in summary["tokens"]["sessions"]})
        self.assertEqual(self.summary(sprint="99")["tokens"]["sessions"], [])

    def test_its_decisions_deny_redos_and_section_reads_count_in_that_sprint(self):
        summary = self.summary()
        self.assertEqual((summary["decisions"], summary["denials_by_role"],
                          summary["deny_redos"]),
                         ({"deny": 1}, {"implementer": 1}, {"implementer": 1}))
        self.assertEqual([row["file"] for row in
                          summary["section_reads"]["by_role"]["implementer"]],
                         ["agent-delivery/references/2-roles.md"])

    def test_records_without_a_work_branch_read_as_before(self):
        summary = self.summary(sprint=None)
        rows = {row["agent_id"]: row["ticket"] for row in summary["tokens"]["sessions"]}
        self.assertEqual((rows["w5"], rows["w6"], rows["w7"]),
                         ("no ticket", "no ticket", "no ticket"))
        for agent in ("w5", "w6", "w7"):
            with self.subTest(agent=agent):
                self.assertNotIn(agent, {row["agent_id"] for row in
                                         self.summary()["tokens"]["sessions"]})

    def test_a_work_branch_that_is_not_text_makes_the_record_malformed(self):
        stop = self.RECORDS[1]
        self.assertTrue(agent_records.well_formed(stop))
        for name in ("work_branch", "work_branch_from"):
            for bad in (7, ["feat/ticket-104b.1-key"], True):
                with self.subTest(name=name, value=bad):
                    self.assertFalse(agent_records.well_formed(dict(stop, **{name: bad})))


class WorkBranchReportScriptTest(unittest.TestCase):
    """#1879 AC4: the sessions a work branch attributes in text, JSON and CSV."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file = tmp / "records.jsonl"
        self.file.write_text("".join(json.dumps(r) + "\n"
                                     for r in WorkBranchReportTest.RECORDS), encoding="utf-8")

    def run_records(self, *args):
        result = run_script(SCRIPT, ["--file", str(self.file), "--sprint", "104b", *args])
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_the_text_sums_the_tokens_under_the_ticket(self):
        section = self.run_records().split(TOKENS_HEADING)[1].splitlines()
        self.assertIn("  w1 (implementer, claude, ticket 104b.1): 10 turn(s); input 100, "
                      "output 1000, cache creation 10000, cache read 100000", section)
        self.assertIn("  104b.1: 10 turn(s); input 100, output 1000, cache creation 10000, "
                      "cache read 100000; over 1 of 1 session(s); tokens not recorded: 0",
                      section)

    def test_json_and_csv_carry_the_same_tickets(self):
        tokens = json.loads(self.run_records("--format", "json"))["tokens"]
        self.assertEqual(list(tokens["by_ticket"]), ["104b.1", "104b.2", "no ticket"])
        rows = list(csv.reader(io.StringIO(self.run_records("--format", "csv"))))
        for row in (["tokens_session", "w1 ticket", "104b.1"],
                    ["tokens_session", "w2 ticket", "104b.2"],
                    ["tokens_ticket", "104b.1 turns", "10"]):
            with self.subTest(row=row):
                self.assertIn(row, rows)


class UntypedSessionRoleTest(unittest.TestCase):
    """#1879 AC5: a session recorded with an agent id and no agent type takes the role a
    lead_stop names for it, else `unknown`, never `main`; a record with neither an agent id
    nor an agent type is still the main session."""

    def summary(self):
        records = [
            *worked("u1", None, "feat/ticket-104b.1-key", "10:00"),
            *worked("u2", None, "feat/ticket-104b.1-key", "10:10"),
            lead_stop("u2", "2026-12-21T10:20:00+00:00", "feat/sprint-104b-key", "reviewer"),
            decision("deny", "git merge dev", "No local merges.", "2026-12-21T10:05:00+00:00",
                     "feat/ticket-104b.1-key", None, "u1"),
            decision("deny", "git merge dev", "No local merges.", "2026-12-21T10:15:00+00:00",
                     "feat/ticket-104b.1-key", None, "u2"),
            decision("deny", "git merge dev", "No local merges.", "2026-12-21T10:16:00+00:00",
                     "feat/sprint-104b-key"),
            section_read("agile-workflow", 3, "read", "2026-12-21T10:17:00+00:00",
                         branch="feat/sprint-104b-key", agent_id="u2"),
            section_read("agile-workflow", 3, "read", "2026-12-21T10:18:00+00:00",
                         branch="feat/sprint-104b-key", session="lead"),
        ]
        return agent_records.summarise(records, sprint="104b")

    def test_an_untyped_session_takes_the_lead_stop_role_else_unknown(self):
        summary = self.summary()
        self.assertEqual(sorted(summary["sessions"]), ["reviewer", "unknown"])
        self.assertEqual({row["agent_id"]: row["role"] for row in summary["tokens"]["sessions"]},
                         {"u1": "unknown", "u2": "reviewer"})
        self.assertEqual([row["role"] for row in summary["lead_stops"]], ["reviewer"])

    def test_its_denials_and_reads_take_that_role_and_the_main_session_stays_main(self):
        summary = self.summary()
        self.assertEqual(summary["denials_by_role"], {"unknown": 1, "reviewer": 1, "main": 1})
        self.assertEqual(sorted(summary["section_reads"]["by_role"]), ["main", "reviewer"])


READS_HEADING = "\nSkill files read per role"
UNREAD_HEADING = "Skill files no record in the selection names"


def section_read(skill, section, how, time, branch=None, agent_id=None, agent_type=None,
                 session="s1", tree=".agents", file=None):
    if file is None:
        file = "SKILL.md" if section is None else f"references/{section}-part.md"
    return {"record": "section_read", "v": 1, "time": time, "runtime": "claude",
            "agent_type": agent_type, "agent_id": agent_id, "branch": branch, "skill": skill,
            "section": section, "file": file, "how": how, "tree": tree, "session": session}


class SectionReadReportTest(unittest.TestCase):
    """#1829 AC4: the skill files read per role, with the sessions and the reads of each, and
    the skill files of the tree that no record of the selection names."""

    LEAD = "feat/sprint-103-x"
    RECORDS = [
        # The main session, twice: two Leads on the sprint branch.
        section_read("agent-delivery", None, "skill", "2026-12-25T09:00:00+00:00", LEAD,
                     tree=None),
        section_read("agent-delivery", 2, "read", "2026-12-25T09:01:00+00:00", LEAD),
        section_read("agent-delivery", 2, "read", "2026-12-25T09:02:00+00:00", LEAD,
                     tree=".claude"),
        section_read("agent-delivery", 2, "read", "2026-12-25T09:03:00+00:00", LEAD,
                     session="s2"),
        # An implementer on a detached checkout: its reads name no branch.
        session("start", "i1", "implementer", "2026-12-25T10:00:00+00:00",
                "feat/ticket-103.2-y"),
        section_read("tdd-discipline", None, "read", "2026-12-25T10:01:00+00:00", None, "i1",
                     "implementer"),
        section_read("tdd-discipline", None, "read", "2026-12-25T10:02:00+00:00", None, "i1",
                     "implementer"),
        section_read("git-orchestration", 1, "command", "2026-12-25T10:03:00+00:00", None, "i1",
                     "implementer"),
        session("stop", "i1", "implementer", "2026-12-25T10:30:00+00:00", "feat/ticket-103.2-y"),
        session("start", "i2", "implementer", "2026-12-25T11:00:00+00:00",
                "feat/ticket-103.4-z"),
        section_read("tdd-discipline", None, "command", "2026-12-25T11:01:00+00:00", None, "i2",
                     "implementer"),
        # Another sprint's reviewer, and a subagent no session record places in a sprint.
        session("start", "r1", "reviewer", "2026-12-20T10:00:00+00:00", "feat/ticket-102.1-w"),
        section_read("quality-assessment", None, "read", "2026-12-20T10:01:00+00:00", None,
                     "r1", "reviewer"),
        section_read("git-orchestration", None, "read", "2026-12-25T12:00:00+00:00", None, "v1",
                     "verifier"),
    ]
    TREE = [("agent-delivery", None, "agent-delivery/SKILL.md"),
            ("agent-delivery", 1, "agent-delivery/references/1-preflight.md"),
            ("agent-delivery", 2, "agent-delivery/references/2-roles.md"),
            ("git-orchestration", None, "git-orchestration/SKILL.md"),
            ("git-orchestration", 1, "git-orchestration/references/1-atomic.md"),
            ("quality-assessment", None, "quality-assessment/SKILL.md"),
            ("tdd-discipline", None, "tdd-discipline/SKILL.md")]

    def reads(self, records=None, **selection):
        return agent_records.summarise(self.RECORDS if records is None else records,
                                       skill_files=self.TREE, **selection)["section_reads"]

    def rows(self, role, **selection):
        return [(row["file"], row["sessions"], row["reads"], row["by_how"])
                for row in self.reads(**selection)["by_role"][role]]

    def test_the_main_session_is_a_role_of_its_own_with_sessions_and_reads(self):
        self.assertEqual(self.rows("main", sprint="103"), [
            ("agent-delivery/SKILL.md", 1, 1, {"skill": 1}),
            ("agent-delivery/references/2-roles.md", 2, 3, {"read": 3})])

    def test_a_subagents_reads_count_in_its_sessions_sprint(self):
        self.assertEqual(self.rows("implementer", sprint="103"), [
            ("git-orchestration/references/1-atomic.md", 1, 1, {"command": 1}),
            ("tdd-discipline/SKILL.md", 2, 3, {"command": 1, "read": 2})])
        self.assertEqual(sorted(self.reads(sprint="103")["by_role"]), ["implementer", "main"])

    def test_repeated_reads_do_not_inflate_the_sessions(self):
        records = [section_read("tdd-discipline", None, "read", f"2026-12-25T10:{n:02d}:00+00:00",
                                self.LEAD) for n in range(30)]
        self.assertEqual([(row["sessions"], row["reads"])
                          for row in self.reads(records)["by_role"]["main"]], [(1, 30)])

    def test_the_skill_files_no_record_names_are_listed(self):
        reads = self.reads(sprint="103")
        self.assertEqual(reads["unread"], ["agent-delivery/references/1-preflight.md",
                                           "git-orchestration/SKILL.md",
                                           "quality-assessment/SKILL.md"])
        self.assertEqual(reads["skill_files"], 7)

    def test_since_a_date_selects_the_reads_and_what_stays_unread(self):
        reads = self.reads(since="2026-12-25")
        self.assertEqual(sorted(reads["by_role"]), ["implementer", "main", "verifier"])
        self.assertEqual(reads["unread"], ["agent-delivery/references/1-preflight.md",
                                           "quality-assessment/SKILL.md"])
        self.assertEqual(self.reads()["unread"], ["agent-delivery/references/1-preflight.md"])

    def test_another_sprint_holds_only_its_own_reads(self):
        reads = self.reads(sprint="102")
        self.assertEqual({role: [row["file"] for row in rows]
                          for role, rows in reads["by_role"].items()},
                         {"reviewer": ["quality-assessment/SKILL.md"]})
        self.assertEqual(len(reads["unread"]), 6)

    def test_without_a_tree_the_unread_files_are_unknown(self):
        reads = agent_records.summarise(self.RECORDS)["section_reads"]
        self.assertIsNone(reads["unread"])
        self.assertIsNone(reads["skill_files"])
        self.assertEqual([row["file"] for row in reads["by_role"]["verifier"]],
                         ["git-orchestration/SKILL.md"])

    def test_a_read_of_a_file_the_tree_lacks_is_shown_by_its_recorded_name(self):
        records = [section_read("gone", 7, "read", "2026-12-25T10:00:00+00:00", self.LEAD),
                   section_read("gone", None, "read", "2026-12-25T10:00:00+00:00", self.LEAD,
                                file=None)]
        records[1]["file"] = None
        self.assertEqual([row["file"] for row in self.reads(records)["by_role"]["main"]],
                         ["gone/SKILL.md", "gone/references/7-part.md"])

    def test_the_reads_join_no_session_and_count_as_matched_records(self):
        summary = agent_records.summarise(self.RECORDS, sprint="103", skill_files=self.TREE)
        self.assertEqual(summary["sessions"]["implementer"]["sessions"], 2)
        self.assertEqual(sorted(summary["sessions"]), ["implementer"])
        self.assertEqual(sorted(entry["agent_id"] for entry in summary["open_sessions"]), ["i2"])
        self.assertEqual(summary["records_matched"], 3 + 8)
        only = agent_records.summarise(self.RECORDS[:4], sprint="103")
        self.assertEqual((only["records_matched"], only["no_record_matched"]), (4, False))
        self.assertEqual(only["sessions"], {})

    def test_a_malformed_section_read_is_skipped(self):
        good = section_read("tdd-discipline", None, "read", "2026-12-25T10:00:00+00:00")
        self.assertTrue(agent_records.well_formed(good))
        for change in ({"skill": None}, {"skill": ""}, {"skill": 3}, {"section": "2"},
                       {"section": True}, {"how": 1}, {"file": []}, {"session": {}},
                       {"tree": 0}):
            with self.subTest(change=change):
                self.assertFalse(agent_records.well_formed(dict(good, **change)))

    def test_the_skill_tree_lists_skill_files_and_numbered_sections_only(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        for name in ("b-skill/SKILL.md", "b-skill/references/10-last.md",
                     "b-skill/references/2-first.md", "b-skill/references/notes.md",
                     "b-skill/README.md", "a-skill/SKILL.md", "a-skill/references/1-x/deep.md",
                     "no-skill/references/1-x.md", "loose.md"):
            (tmp / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp / name).write_text("text\n")
        self.assertEqual(agent_records.skill_tree(tmp), [
            ("a-skill", None, "a-skill/SKILL.md"), ("b-skill", None, "b-skill/SKILL.md"),
            ("b-skill", 2, "b-skill/references/2-first.md"),
            ("b-skill", 10, "b-skill/references/10-last.md"),
            ("no-skill", 1, "no-skill/references/1-x.md")])
        self.assertIsNone(agent_records.skill_tree(tmp / "missing"))
        self.assertIsNone(agent_records.skill_tree(None))


class SectionReadScriptTest(unittest.TestCase):
    """#1829 AC4: the section reads in text, JSON and CSV, for a sprint or since a date."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.file = tmp / "records.jsonl"
        self.file.write_text("".join(json.dumps(r) + "\n" for r in SectionReadReportTest.RECORDS),
                             encoding="utf-8")
        self.skills = tmp / "skills"
        for _, _, label in SectionReadReportTest.TREE:
            (self.skills / label).parent.mkdir(parents=True, exist_ok=True)
            (self.skills / label).write_text("text\n")

    def run_records(self, *args, skills=True):
        tree = ["--skills", str(self.skills)] if skills else []
        result = run_script(SCRIPT, ["--file", str(self.file), *tree, *args])
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_the_text_shows_each_role_and_the_unread_files(self):
        text = self.run_records("--sprint", "103")
        section = text.split(READS_HEADING)[1].splitlines()
        self.assertEqual(section[1:], [
            "  implementer:",
            "    git-orchestration/references/1-atomic.md: 1 session(s), 1 read(s) (command 1)",
            "    tdd-discipline/SKILL.md: 2 session(s), 3 read(s) (command 1, read 2)",
            "  main:",
            "    agent-delivery/SKILL.md: 1 session(s), 1 read(s) (skill 1)",
            "    agent-delivery/references/2-roles.md: 2 session(s), 3 read(s) (read 3)",
            f"{UNREAD_HEADING} (3 of 7 in {self.skills}):",
            "  agent-delivery/references/1-preflight.md",
            "  git-orchestration/SKILL.md",
            "  quality-assessment/SKILL.md"])
        self.assertIn("a `command` read is a path a shell command named", section[0])
        self.assertLess(text.index("Tokens and turns in total"), text.index(READS_HEADING))

    def test_since_a_date_shows_the_reads_too(self):
        section = self.run_records("--since", "2026-12-25").split(READS_HEADING)[1]
        self.assertIn("  verifier:", section.splitlines())
        self.assertIn(f"{UNREAD_HEADING} (2 of 7 in {self.skills}):", section.splitlines())

    def test_a_selection_without_reads_says_none_and_lists_every_file(self):
        section = self.run_records("--sprint", "99").split(READS_HEADING)[1].splitlines()
        self.assertEqual(section[1], "  none")
        self.assertEqual(section[2], f"{UNREAD_HEADING} (7 of 7 in {self.skills}):")
        self.assertEqual(len(section), 3 + 7)

    def test_every_file_read_says_none_unread(self):
        (self.skills / "agent-delivery" / "references" / "1-preflight.md").unlink()
        section = self.run_records().split(READS_HEADING)[1].splitlines()
        self.assertEqual(section[-2:], [f"{UNREAD_HEADING} (0 of 6 in {self.skills}):",
                                        "  none"])

    def test_a_tree_that_is_no_directory_is_said_not_listed(self):
        result = run_script(SCRIPT, ["--file", str(self.file), "--skills",
                                     str(self.skills / "missing")])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1],
                         f"{UNREAD_HEADING}: not listed, no skill tree at "
                         f"{self.skills / 'missing'}")

    def test_the_default_tree_is_the_scripts_own_checkout(self):
        reads = json.loads(self.run_records("--sprint", "99", "--format", "json",
                                            skills=False))["section_reads"]
        self.assertEqual(reads["tree"], str(REPO_ROOT / ".agents" / "skills"))
        self.assertIn("agent-delivery/references/12-hook-notices-and-records.md",
                      reads["unread"])
        self.assertEqual(reads["skill_files"], len(reads["unread"]))

    def test_json_carries_the_same_numbers(self):
        reads = json.loads(self.run_records("--sprint", "103", "--format",
                                            "json"))["section_reads"]
        wanted = agent_records.summarise(SectionReadReportTest.RECORDS, sprint="103",
                                         skill_files=SectionReadReportTest.TREE)["section_reads"]
        self.assertEqual(reads, dict(json.loads(json.dumps(wanted)), tree=str(self.skills)))
        self.assertEqual(reads["by_role"]["main"][1],
                         {"skill": "agent-delivery", "section": 2,
                          "file": "agent-delivery/references/2-roles.md", "sessions": 2,
                          "reads": 3, "by_how": {"read": 3}})

    def test_csv_carries_each_role_file_and_the_unread_files(self):
        rows = list(csv.reader(io.StringIO(self.run_records("--sprint", "103", "--format",
                                                            "csv"))))
        for row in (["section_reads", "main agent-delivery/references/2-roles.md sessions", "2"],
                    ["section_reads", "main agent-delivery/references/2-roles.md reads", "3"],
                    ["section_reads", "main agent-delivery/references/2-roles.md read", "3"],
                    ["section_reads", "main agent-delivery/SKILL.md skill", "1"],
                    ["section_reads", "implementer tdd-discipline/SKILL.md sessions", "2"],
                    ["section_reads", "implementer tdd-discipline/SKILL.md command", "1"],
                    ["section_unread", "git-orchestration/SKILL.md", "1"],
                    ["section_skill_files", "listed", "7"],
                    ["section_skill_files", "unread", "3"]):
            with self.subTest(row=row):
                self.assertIn(row, rows)
        self.assertEqual(len([row for row in rows if row[0] == "section_unread"]), 3)

    def test_csv_without_a_tree_has_no_unread_rows(self):
        result = run_script(SCRIPT, ["--file", str(self.file), "--format", "csv", "--skills",
                                     str(self.skills / "missing")])
        rows = list(csv.reader(io.StringIO(result.stdout)))
        self.assertEqual([row for row in rows if row[0] in ("section_unread",
                                                            "section_skill_files")], [])
        self.assertIn(["section_reads", "verifier git-orchestration/SKILL.md reads", "1"], rows)


class StableOutputTest(unittest.TestCase):
    """The pin of #1173: the report's existing text and CSV are as on the sprint base; the
    model sections are added after them."""

    def test_the_existing_text_is_unchanged_before_the_model_section(self):
        text = agent_records.render_text(agent_records.summarise(RECORDS), "records.jsonl", 0)
        self.assertEqual(text.split(MODELS_HEADING)[0].rstrip("\n") + "\n", BASE_TEXT)

    def test_the_existing_csv_rows_are_unchanged_before_the_added_sections(self):
        rows = list(agent_records.csv_rows(agent_records.summarise(RECORDS)))
        kept = [row for row in rows if row[0] not in ADDED_SECTIONS]
        self.assertEqual(kept, BASE_CSV)
        self.assertEqual(rows[:len(BASE_CSV)], BASE_CSV)

    def test_the_model_section_lists_each_session_of_old_records_as_unknown(self):
        summary = agent_records.summarise(RECORDS)
        text = agent_records.render_text(summary, "records.jsonl", 0)
        section = text.split(MODELS_HEADING)[1]
        for agent in ("i1", "r1", "r9"):
            self.assertIn(f"  {agent} (", section)
        self.assertEqual(section.count("ran on unknown; routed tier unknown"), 3)
        self.assertIn("Roles with a model mismatch: none", section)


if __name__ == "__main__":
    unittest.main()
