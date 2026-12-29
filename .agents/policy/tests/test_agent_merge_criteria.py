"""`scripts/agent_merge.py <pr> --criteria`: the criteria check alone, in any mode (#1850 AC6).

Gate `criteria` runs only where the helper may merge, so a verdict's table was never compared
with the ticket in `supervised` mode or on a PR that changes protected paths (#1771 AC6). The
`--criteria` mode reads the PR and the tickets it closes, compares the newest verdict's table
with their ids, and exits 1 naming each omitted or unmet id, else 0, without the route, pause
and record gates, and writes nothing: no merge, no comment, no decision log. `agent-delivery`
Section 3 tells the Lead to run it before asking the maintainer to review or merge.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_agent_merge_criteria.py' -v
"""
import json
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import test_agent_merge as harness
# test_agent_merge reaches the policy, which judges the template's rules here (#1314).
from policy_isolation import setUpModule  # noqa: F401
from python_fake import write_python_fake
from script_harness import run_script

LOOP = (harness.REPO_ROOT / ".agents" / "skills" / "agent-delivery" / "references"
        / "3-the-reviewer-loop.md")
SUPERVISED = {"delivery_mode": "supervised"}
PROTECTED = [harness.changed(".agents/policy/policy.py", 40, 2)]


class CriteriaOnlyTest(unittest.TestCase):
    def run_criteria(self, data, config=SUPERVISED):
        """Run `agent_merge.py 12 --criteria` from a directory outside any repository, with
        the fake gh of test_agent_merge, an empty verdict record and no decision log path."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "bin").mkdir()
        write_python_fake(tmp / "bin" / "gh", harness.FAKE_GH)
        (tmp / "scenario.json").write_text(json.dumps(data))
        (tmp / "config.json").write_text(json.dumps(config))
        (tmp / "verdicts.jsonl").write_text("")
        log = tmp / "gh.log"
        log.write_text("")
        env = {**os.environ, **harness.GIT_ENV, "GIT_CEILING_DIRECTORIES": str(tmp.parent),
               "PATH": f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "FAKE_GH_SCENARIO": str(tmp / "scenario.json"), "FAKE_GH_LOG": str(log),
               "AGENT_RECORDS_FILE": str(tmp / "missing.jsonl")}
        work = tmp / "work"
        work.mkdir()
        result = run_script(harness.HELPER, ["12", "--criteria", "--config",
                                             str(tmp / "config.json"), "--verdict-record",
                                             str(tmp / "verdicts.jsonl")], env=env, cwd=work)
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(list(work.iterdir()), [], "the criteria check wrote a file")
        return result, calls

    def assert_read_only(self, calls):
        for call in calls:
            self.assertIn(call[:2], (["pr", "view"], ["issue", "view"]), call)

    def test_a_table_answering_every_id_passes_in_supervised_mode_on_protected_paths(self):
        data = harness.ticketed([harness.approve_table(*harness.STRICT_TABLE)], files=PROTECTED)
        result, calls = self.run_criteria(data)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    criteria: the approval answers AC1, AC2 of #7", result.stdout)
        self.assertNotIn("route", result.stdout)
        self.assert_read_only(calls)

    def test_an_omitted_or_unmet_id_exits_1_naming_each(self):
        ac1, ac2, story = harness.STRICT_TABLE[2:]
        for rows, named in (((ac1, story), ["omits AC2"]),
                            ((ac1, "| AC2 | PARTIAL | half |", story), ["marks AC2 PARTIAL"]),
                            ((ac1,), ["omits AC2", "lacks `STORY: MET`"])):
            with self.subTest(rows=rows):
                data = harness.ticketed([harness.approve_table(*harness.STRICT_HEADER, *rows)])
                result, calls = self.run_criteria(data)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED criteria:", result.stdout)
                for text in named:
                    self.assertIn(text, result.stdout)
                self.assert_read_only(calls)

    def test_the_newest_verdict_is_read_whatever_its_word(self):
        changes = {"body": "\n".join(("1. defect, blocking: x", "", *harness.STRICT_HEADER,
                                      "| AC1 | MET | a |", "| AC2 | NOT MET | finding 1 |",
                                      "| STORY | PARTIAL | finding 1 |", "",
                                      "REVIEW-VERDICT: CHANGES",
                                      f"REVIEWED-HEAD: {harness.HEAD}")),
                   "createdAt": "2026-09-28T13:00:00Z"}
        data = harness.ticketed([harness.approve_table(*harness.STRICT_TABLE), changes])
        result, _ = self.run_criteria(data)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("marks AC2 NOT MET", result.stdout)
        self.assertIn("marks STORY PARTIAL", result.stdout)

    def test_a_pr_without_a_verdict_exits_1(self):
        result, _ = self.run_criteria(harness.ticketed([]))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED criteria:", result.stdout)
        self.assertIn("no REVIEW-VERDICT", result.stdout)

    def test_no_route_pause_or_record_gate_runs(self):
        # A paused sprint, a route the mode refuses, and no verdict record: each refuses a
        # merge, and none is read here.
        data = harness.scenario(paused=[{"number": 3}],
                                tickets={"7": {"body": harness.TICKET_BODY}},
                                pr={"baseRefName": "dev", "headRefName": "feat/x",
                                    "comments": [harness.approve_table(*harness.STRICT_TABLE)]})
        result, calls = self.run_criteria(data, {"delivery_mode": "delegated"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_read_only(calls)

    def test_a_skipped_check_exits_0_with_its_note(self):
        result, _ = self.run_criteria(harness.scenario(pr={"body": "Refs #7"}))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    criteria: skipped:", result.stdout)


class CriteriaRuleHomeTest(unittest.TestCase):
    def test_section_3_tells_the_lead_to_run_it_before_asking_the_maintainer(self):
        text = re.sub(r"\s+", " ", LOOP.read_text(encoding="utf-8"))
        match = re.search(r"[^.]*`python3 scripts/agent_merge\.py <n> --criteria`[^.]*\.", text)
        self.assertIsNotNone(match, "Section 3 does not name the criteria check")
        self.assertIn("maintainer", match.group(0))
        self.assertIn("before", match.group(0))


if __name__ == "__main__":
    unittest.main()
