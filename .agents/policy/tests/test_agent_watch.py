"""Tests for scripts/agent_watch.py, the pull request feedback watcher (template ADR 0008).

A fake `gh` on PATH serves a sequence of `gh pr view` responses per pull request, one per poll,
so each event and the polling loop can be exercised without GitHub.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from python_fake import write_python_fake
from script_harness import run_script

REPO_ROOT = Path(__file__).resolve().parents[3]
WATCHER = REPO_ROOT / "scripts" / "agent_watch.py"
SINCE = "2026-09-29T10:00:00Z"
BEFORE, AFTER, LATER = "2026-09-29T09:00:00Z", "2026-09-29T11:00:00Z", "2026-09-29T12:00:00Z"

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    raw = sys.argv[1:]
    # The gh helper adds --include to a REST read; this fake prints no header block.
    args = [arg for arg in raw if arg != "--include"]
    scenario = json.load(open(os.environ["FAKE_GH_SCENARIO"]))
    log = os.environ["FAKE_GH_LOG"]
    with open(log, "a") as f:
        f.write(json.dumps(raw) + "\\n")
    if args[:2] == ["api", "user"]:
        print(scenario["user"])
    elif args[:2] == ["pr", "view"]:
        polls = [json.loads(line) for line in open(log)].count(args)
        responses = scenario["prs"][args[2]]
        response = responses[min(polls, len(responses)) - 1]
        if response == "rate limited":
            sys.exit("GraphQL: API rate limit exceeded for user ID 1.")
        print(json.dumps(response))
    else:
        sys.exit("fake gh: unexpected call " + " ".join(args))
''')


def load_watcher():
    spec = importlib.util.spec_from_file_location("agent_watch", WATCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pr(number=12, state="OPEN", reviews=(), comments=(), merged_at=None, closed_at=None):
    return {"number": number, "state": state, "mergedAt": merged_at, "closedAt": closed_at,
            "reviews": list(reviews), "comments": list(comments)}


def review(state, login="maintainer", when=AFTER, body="See the threads."):
    return {"author": {"login": login}, "state": state, "body": body, "submittedAt": when}


def comment(body, login="maintainer", when=AFTER):
    return {"author": {"login": login}, "body": body, "createdAt": when}


class AgentWatchTest(unittest.TestCase):
    def run_watcher(self, prs, *args, user="agent-bot", in_process=True):
        """Run the watcher; in process (script_harness) unless `in_process` is False."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "bin").mkdir()
        write_python_fake(tmp / "bin" / "gh", FAKE_GH)
        (tmp / "scenario.json").write_text(json.dumps(
            {"user": user, "prs": {str(k): v for k, v in prs.items()}}))
        log = tmp / "gh.log"
        log.write_text("")
        env = {**os.environ, "PATH": f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "FAKE_GH_SCENARIO": str(tmp / "scenario.json"), "FAKE_GH_LOG": str(log)}
        numbers = [str(n) for n in prs]
        argv = [*numbers, "--since", SINCE, "--interval", "0", *args]
        if in_process:
            result = run_script(WATCHER, argv, env=env)
        else:
            result = subprocess.run([sys.executable, str(WATCHER), *argv], env=env,
                                    capture_output=True, text=True, timeout=60, check=False)
        self.log = log
        events = [json.loads(line) for line in result.stdout.splitlines()
                  if not line.startswith("RATE LIMITED")]
        polls = sum(1 for line in log.read_text().splitlines() if json.loads(line)[:2] == ["pr", "view"])
        return result, events, polls

    def test_requested_changes_wake_the_agent_with_the_next_step(self):
        # A real interpreter and a real `gh` process, end to end.
        result, events, _ = self.run_watcher({12: [pr(reviews=[review("CHANGES_REQUESTED")])]},
                                             in_process=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual((event["pr"], event["event"], event["state"], event["author"], event["at"]),
                         (12, "review", "CHANGES_REQUESTED", "maintainer", AFTER))
        self.assertIn("reply on each review thread", event["next"])

    def test_own_old_and_pending_activity_is_ignored(self):
        quiet = pr(reviews=[review("CHANGES_REQUESTED", login="agent-bot"),
                            review("APPROVED", when=BEFORE), review("PENDING")],
                   comments=[comment("REVIEW-VERDICT: APPROVE", login="agent-bot"),
                             comment("old", when=BEFORE), comment("CI summary", login="ci-bot")])
        result, events, polls = self.run_watcher({12: [quiet]}, "--once", "--ignore-author", "ci-bot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(events, [])
        self.assertEqual(polls, 1)

    def test_it_polls_until_something_happens(self):
        result, events, polls = self.run_watcher(
            {12: [pr(), pr(), pr(comments=[comment("Why a new dependency?")])]})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([(e["event"], e["body"]) for e in events],
                         [("comment", "Why a new dependency?")])
        self.assertEqual(polls, 3)

    def test_merge_and_close_end_the_watch(self):
        for state, key, expected in (("MERGED", "merged_at", "start the next"),
                                     ("CLOSED", "closed_at", "stop work")):
            with self.subTest(state=state):
                result, events, _ = self.run_watcher({12: [pr(state=state, **{key: LATER})]})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([(e["event"], e["at"]) for e in events],
                                 [(state.lower(), LATER)])
                self.assertIn(expected, events[0]["next"])

    def test_events_are_reported_in_time_order_across_pull_requests(self):
        result, events, _ = self.run_watcher({
            12: [pr(comments=[comment("second", when=LATER)])],
            14: [pr(number=14, reviews=[review("APPROVED", when=AFTER)])],
        })
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([(e["pr"], e["event"]) for e in events], [(14, "review"), (12, "comment")])

    def test_a_timeout_reports_that_nothing_happened(self):
        result, events, polls = self.run_watcher({12: [pr()]}, "--timeout", "0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([e["event"] for e in events], ["timeout"])
        self.assertEqual(polls, 1)

    def test_an_invalid_since_is_rejected(self):
        result, _, polls = self.run_watcher({12: [pr()]}, "--since", "yesterday")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(polls, 0)

    def test_a_timeout_above_the_foreground_cap_is_a_usage_error_naming_it(self):
        # A shell call past about 180 s moves to the background (agent-delivery Section 9).
        result, _, polls = self.run_watcher({12: [pr()]}, "--timeout", "540")
        self.assertEqual(result.returncode, 2)
        self.assertIn("170", result.stderr)
        self.assertEqual(polls, 0)

    def test_the_default_timeout_and_the_last_sleep_end_within_the_cap(self):
        watcher = load_watcher()
        quiet = json.dumps(pr())
        replies = {("api", "user"): "agent-bot\n", ("pr", "view"): quiet}
        clock = [0.0]
        sleeps = []

        def sleep(seconds):
            if len(sleeps) > 20:
                raise AssertionError("the watch did not end at its default timeout")
            sleeps.append(seconds)
            clock[0] += seconds

        with mock.patch.object(watcher, "gh", side_effect=lambda *a: replies[a[:2]]), \
                mock.patch.object(watcher.time, "sleep", side_effect=sleep), \
                mock.patch.object(watcher.time, "monotonic", side_effect=lambda: clock[0]):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                code = watcher.main(["12", "--since", SINCE])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["event"], "timeout")
        self.assertAlmostEqual(sum(sleeps), 170, places=6)  # jittered sleeps are floats

    def test_each_gh_call_has_a_timeout_and_a_timeout_exits_1_naming_the_call(self):
        watcher = load_watcher()
        timed_out = subprocess.TimeoutExpired(["gh"], watcher.GH_TIMEOUT)
        with mock.patch.object(watcher.commands.subprocess, "run",
                               side_effect=timed_out) as called:
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                code = watcher.main(["12", "--since", SINCE, "--interval", "0"])
        self.assertEqual(code, 1)
        self.assertEqual(called.call_count, 1)
        self.assertEqual(called.call_args.kwargs["timeout"], 60)
        self.assertIn("`gh api user` timed out", err.getvalue())


class AdaptivePollTest(unittest.TestCase):
    """#1620 AC3: 20 s, half again per poll that changed nothing up to 120 s, +-20% jitter, and
    20 s again on any change."""

    def watch(self, *answers, rand=0.5, args=()):
        """Run main() on scripted `gh pr view` answers (the last repeats) with a fake clock:
        (exit code, sleeps)."""
        watcher = load_watcher()
        polls, clock, sleeps = [], [0.0], []

        def gh(*call):
            if call[:2] == ("api", "user"):
                return "agent-bot\n"
            polls.append(call)
            return json.dumps(answers[min(len(polls), len(answers)) - 1])

        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        with mock.patch.object(watcher, "gh", side_effect=gh), \
                mock.patch.object(watcher.time, "sleep", side_effect=sleep), \
                mock.patch.object(watcher.time, "monotonic", side_effect=lambda: clock[0]), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = watcher.main(["12", "--since", SINCE, *args], rand=lambda: rand)
        return code, sleeps

    def test_an_unchanged_poll_grows_the_wait_by_half(self):
        code, sleeps = self.watch(pr())
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [20, 30, 45, 67.5, 7.5])  # the last one ends at 170 s

    def test_a_change_without_an_event_returns_the_wait_to_20_s(self):
        own = pr(comments=[comment("pushed the fix", login="agent-bot")])
        code, sleeps = self.watch(pr(), pr(), own, own, pr(state="MERGED", merged_at=LATER))
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [20, 30, 20, 30])

    def test_the_wait_carries_20_percent_of_jitter(self):
        for rand, first in ((0.0, 16), (1.0, 24)):
            with self.subTest(rand=rand):
                _, sleeps = self.watch(pr(), pr(state="MERGED", merged_at=LATER), rand=rand)
                self.assertEqual(sleeps, [first])

    def test_an_interval_option_sets_the_first_wait(self):
        _, sleeps = self.watch(pr(), args=("--interval", "100"))
        self.assertEqual(sleeps, [100, 70])


class HelperTest(unittest.TestCase):
    """#1620 AC1 and AC4: every gh call goes through scripts/lib/commands.py, and a rate limit
    past the watch's timeout exits 4 with the `RATE LIMITED` line."""

    run_watcher = AgentWatchTest.run_watcher

    def test_every_gh_call_goes_through_the_helper(self):
        self.assertNotIn("subprocess", WATCHER.read_text())
        result, _, _ = self.run_watcher({12: [pr(state="MERGED", merged_at=LATER)]})
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(calls[0], ["api", "--include", "user", "--jq", ".login"])

    def test_a_limit_past_the_timeout_exits_4_naming_the_wait(self):
        result, events, _ = self.run_watcher({12: ["rate limited"]}, "--timeout", "30")
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertRegex(result.stdout.splitlines()[-1], r"^RATE LIMITED: retry after \d+ s$")
        self.assertEqual(events, [])
        self.assertNotIn("Error", result.stderr)


if __name__ == "__main__":
    unittest.main()
