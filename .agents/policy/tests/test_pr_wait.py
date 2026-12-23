"""Tests for scripts/pr_wait.py, the bounded wait for a pull request's checks (#299).

A fake `gh` on PATH serves one `gh pr view` response per poll, so each exit code and the polling
loop run without GitHub. The sleep and the clock are injected, so no test waits.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import importlib.util
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from python_fake import write_python_fake
from script_harness import run_script

REPO_ROOT = Path(__file__).resolve().parents[3]
HELPER = REPO_ROOT / "scripts" / "pr_wait.py"
HEAD, NEW_HEAD = "a" * 40, "b" * 40
WORKFLOW, HYGIENE = "Quality Gate & CI/CD Pipeline", "PR Hygiene"
GATE_ID, HYGIENE_ID = 390154267, 390154266
PR_RUN, PUSH_RUN = 41953823593, 41953816635  # ntsrigaud/paddock #518, head e66f89d3
OLD_HYGIENE, NEW_HYGIENE = 41953823656, 41955656191  # its two PR Hygiene runs
THIRD_HYGIENE = 41955700000  # one more run of that key
EARLY, LATE, LATER = "2026-11-05T02:13:55Z", "2026-11-05T02:16:28Z", "2026-11-05T02:29:35Z"

FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    raw = sys.argv[1:]
    # The gh helper adds --include to a REST read; this fake prints no header block.
    args = [arg for arg in raw if arg != "--include"]
    responses = json.load(open(os.environ["FAKE_GH_SCENARIO"]))
    log = os.environ["FAKE_GH_LOG"]
    with open(log, "a") as f:
        f.write(json.dumps(raw) + "\\n")
    calls = [[arg for arg in json.loads(line) if arg != "--include"] for line in open(log)]
    if args[0] == "api" and args[1] != "--paginate":
        # A read of one run (--after-rerun): one run object per read, the last one repeats.
        reads = json.load(open(os.environ["FAKE_GH_RERUN"]))
        print(json.dumps(reads[min(sum(c[:2] == args[:2] for c in calls), len(reads)) - 1]))
        sys.exit(0)
    if args[0] == "api":
        # Each read of the head's runs is a list of pages; `null` is a failed read, a string
        # raw output. The last read repeats.
        reads = json.load(open(os.environ["FAKE_GH_RUNS"]))
        pages = reads[min(sum(c[:2] == ["api", "--paginate"] for c in calls), len(reads)) - 1]
        if pages is None:
            sys.exit("gh: Resource not accessible by integration (HTTP 403)")
        print(pages if isinstance(pages, str) else "".join(json.dumps(p) for p in pages))
        sys.exit(0)
    if args[:2] != ["pr", "view"]:
        sys.exit("fake gh: unexpected call " + " ".join(args))
    if not responses:
        sys.exit("fake gh: GraphQL error")
    polls = sum(c[:2] == ["pr", "view"] for c in calls)
    response = responses[min(polls, len(responses)) - 1]
    if response == "rate limited":
        sys.exit("GraphQL: API rate limit exceeded for user ID 1.")
    print(json.dumps(response))
''')


def run(name, status="COMPLETED", conclusion="SUCCESS", **fields):
    return {"__typename": "CheckRun", "name": name, "status": status,
            "conclusion": conclusion if status == "COMPLETED" else "", **fields}


def actions_run(run_id, job_id=127003854281, job="Universal Quality Gate", conclusion="SUCCESS",
                started=EARLY, completed=LATER, workflow=WORKFLOW, status="COMPLETED"):
    """One rollup entry of a GitHub Actions job, in the shape `statusCheckRollup` returns."""
    return run(job, status=status, conclusion=conclusion, startedAt=started, completedAt=completed,
               workflowName=workflow,
               detailsUrl=f"https://github.com/ntsrigaud/paddock/actions/runs/{run_id}/job/{job_id}")


def workflow_run(run_id, event="pull_request", workflow=WORKFLOW, workflow_id=GATE_ID):
    """One entry of REST `actions/runs?head_sha=`, as paddock e66f89d3 returns it."""
    return {"id": run_id, "check_suite_id": 113685014936 + run_id % 1000, "name": workflow,
            "workflow_id": workflow_id, "event": event, "status": "completed",
            "conclusion": "success", "run_attempt": 1}


# The runs behind the fixtures above: the Quality Gate as `pull_request` and as `push`.
GATE_RUNS = (workflow_run(PR_RUN), workflow_run(PUSH_RUN, "push"))


def page(*runs, total=None):
    return {"total_count": len(runs) if total is None else total, "workflow_runs": list(runs)}


def status(context, state="SUCCESS", **fields):
    return {"__typename": "StatusContext", "context": context, "state": state, **fields}


def view(*checks, head=HEAD):
    return {"headRefOid": head, "statusCheckRollup": list(checks)}


def load_helper():
    spec = importlib.util.spec_from_file_location("pr_wait", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def epoch(stamp):
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def stamp(base, seconds):
    """`base` moved by `seconds`, as a rollup timestamp."""
    return datetime.fromtimestamp(epoch(base) + seconds, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


class FakeTime:
    """A clock that moves only when the helper sleeps; `wall` starts at `wall_start` (epoch
    seconds) and moves with it."""

    def __init__(self, wall_start=None):
        self.now = 1000.0
        self.sleeps = []
        self.wall_start = wall_start

    def clock(self):
        return self.now

    def wall(self):
        return self.wall_start + self.now - 1000.0

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class PrWaitCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "bin").mkdir()
        write_python_fake(self.tmp / "bin" / "gh", FAKE_GH)
        self.log = self.tmp / "gh.log"
        self.log.write_text("")
        self.env = {**os.environ,
                    "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
                    "FAKE_GH_SCENARIO": str(self.tmp / "scenario.json"),
                    "FAKE_GH_RUNS": str(self.tmp / "runs.json"),
                    "FAKE_GH_RERUN": str(self.tmp / "rerun.json"),
                    "FAKE_GH_LOG": str(self.log)}

    def scenario(self, responses, runs=((),), rerun=()):
        (self.tmp / "scenario.json").write_text(json.dumps(responses))
        (self.tmp / "runs.json").write_text(json.dumps(runs))
        (self.tmp / "rerun.json").write_text(json.dumps(rerun))

    def wait(self, responses, *args, runs=((),), rerun=(), wall=None, rand=0.5):
        """Run main() in process with a fake clock: (exit code, stdout, stderr, FakeTime).
        `wall` (a timestamp) starts a fake wall clock; without it the real one runs, long after
        every fixture's timestamps. `rand` feeds the jitter: 0.5 is none."""
        self.scenario(responses, runs, rerun)
        helper, fake = load_helper(), FakeTime(None if wall is None else epoch(wall))
        out, err = io.StringIO(), io.StringIO()
        extra = {} if wall is None else {"now": fake.wall}
        with mock.patch.dict(os.environ, self.env, clear=True), \
                redirect_stdout(out), redirect_stderr(err):
            code = helper.main(["12", *args], sleep=fake.sleep, clock=fake.clock,
                               rand=lambda: rand, **extra)
        return code, out.getvalue(), err.getvalue(), fake

    def raw_calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def calls(self):
        """The calls without the --include the gh helper adds to a REST read."""
        return [[arg for arg in call if arg != "--include"] for call in self.raw_calls()]


class PrWaitTest(PrWaitCase):
    def test_all_checks_passed_exits_0_as_a_real_process(self):
        self.scenario([view(run("Quality Gate"), run("lint", conclusion="SKIPPED"),
                            run("docs", conclusion="NEUTRAL"), status("ci/legacy"))])
        result = subprocess.run([sys.executable, str(HELPER), "12"], env=self.env,
                                capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("4 passed", result.stdout)
        self.assertIn(HEAD, result.stdout)
        self.assertIn("skipped and neutral count as passed", result.stdout)

    def test_the_only_gh_call_is_a_read_of_the_pr(self):
        code, _, _, _ = self.wait([view(run("Quality Gate"))])
        self.assertEqual(code, 0)
        self.assertEqual(self.calls(), [["pr", "view", "12", "--json",
                                         "headRefOid,statusCheckRollup,mergeStateStatus"]])

    def test_a_dirty_merge_state_exits_1_at_once_naming_the_conflict(self):
        # #1418: a PR that conflicts with its base runs no pull_request check, so a green
        # rollup is no pass and a required check missing from it never comes.
        for name, checks in (("every reported check green", (run("Quality Gate"),)),
                             ("a check still pending", (run("Quality Gate", status="QUEUED"),)),
                             ("no check reported", ())):
            with self.subTest(case=name):
                self.log.write_text("")
                code, out, _, fake = self.wait([{**view(*checks), "mergeStateStatus": "DIRTY"}])
                self.assertEqual(code, 1, out)
                self.assertEqual(fake.sleeps, [])
                self.assertNotIn("PASSED", out)
                last = out.splitlines()[-1]
                self.assertIn("CONFLICT", last)
                self.assertIn("DIRTY", last)
                self.assertIn(HEAD, last)

    def test_another_merge_state_is_judged_by_its_checks(self):
        for state in ("CLEAN", "BLOCKED", "UNKNOWN", "BEHIND", "UNSTABLE"):
            with self.subTest(state=state):
                self.log.write_text("")
                code, out, _, _ = self.wait([{**view(run("Quality Gate")),
                                              "mergeStateStatus": state}])
                self.assertEqual(code, 0, out)
                self.assertIn("PASSED", out)

    def test_it_polls_until_the_pending_checks_pass(self):
        pending = view(run("Quality Gate", status="IN_PROGRESS"), status("ci/x", "PENDING"))
        code, out, _, fake = self.wait([pending, pending, view(run("Quality Gate"),
                                                               status("ci/x"))])
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.calls()), 3)
        self.assertEqual(fake.sleeps, [20, 30])  # nothing changed: the wait grew by half
        self.assertEqual(len(out.strip().splitlines()), 4, out)  # one line per poll, then result
        self.assertIn("Quality Gate", out.splitlines()[0])

    def test_a_failed_or_cancelled_check_exits_1_at_once(self):
        for bad in (run("Quality Gate", conclusion="FAILURE"),
                    run("Quality Gate", conclusion="CANCELLED"),
                    run("Quality Gate", conclusion="TIMED_OUT"),
                    status("Quality Gate", "ERROR"), status("Quality Gate", "FAILURE")):
            with self.subTest(check=bad):
                self.log.write_text("")
                code, out, _, fake = self.wait(
                    [view(bad, run("lint", status="QUEUED")), view(run("lint"))])
                self.assertEqual(code, 1, out)
                self.assertEqual(fake.sleeps, [])
                self.assertIn("Quality Gate", out.splitlines()[-1])

    def test_a_check_still_pending_at_the_timeout_exits_2_naming_it(self):
        pending = view(run("Quality Gate", status="IN_PROGRESS"), run("lint"))
        code, out, _, fake = self.wait([pending], "--timeout", "60", "--interval", "25")
        self.assertEqual(code, 2, out)
        self.assertEqual(fake.sleeps, [25, 35])  # 37.5, cut to the 35 s left
        self.assertEqual(len(self.calls()), 3)
        last = out.splitlines()[-1]
        self.assertIn("pending", last)
        self.assertIn("Quality Gate", last)
        self.assertNotIn("lint", last)

    def test_no_check_reported_yet_counts_as_pending(self):
        code, out, _, _ = self.wait([view()], "--timeout", "30")
        self.assertEqual(code, 2, out)
        self.assertIn("no checks", out)

    def test_a_gate_with_only_skipped_entries_exits_2_naming_it(self):
        skipped = view(actions_run(PR_RUN, conclusion="SKIPPED"))
        code, out, _, _ = self.wait([skipped], "--timeout", "40", runs=[[page(*GATE_RUNS)]])
        self.assertEqual(code, 2, out)
        self.assertIn("TIMEOUT", out)
        self.assertIn("Universal Quality Gate", out.splitlines()[-1])
        self.assertIn("no real run", out.splitlines()[-1])
        self.assertNotIn("PASSED", out)

    def test_it_passes_once_the_push_run_behind_a_skip_is_green(self):
        skipped = actions_run(PR_RUN, conclusion="SKIPPED", started=LATE)
        code, out, _, _ = self.wait(
            [view(skipped), view(actions_run(PUSH_RUN, status="IN_PROGRESS"), skipped),
             view(actions_run(PUSH_RUN), skipped)], runs=[[page(*GATE_RUNS)]])
        self.assertEqual(code, 0, out)
        self.assertIn("PASSED", out)

    def test_it_fails_once_the_push_run_behind_a_skip_is_red(self):
        skipped = actions_run(PR_RUN, conclusion="SKIPPED", started=LATE)
        code, out, _, _ = self.wait(
            [view(skipped), view(actions_run(PUSH_RUN, conclusion="FAILURE"), skipped)],
            runs=[[page(*GATE_RUNS)]])
        self.assertEqual(code, 1, out)
        self.assertIn("(push)", out.splitlines()[-1])

    def test_a_moved_head_exits_2_naming_both_heads(self):
        pending = view(run("Quality Gate", status="IN_PROGRESS"))
        code, out, _, _ = self.wait([pending, view(run("Quality Gate"), head=NEW_HEAD)])
        self.assertEqual(code, 2, out)
        last = out.splitlines()[-1]
        self.assertIn(HEAD, last)
        self.assertIn(NEW_HEAD, last)

    def test_a_gh_failure_exits_3(self):
        code, _, err, _ = self.wait([])
        self.assertEqual(code, 3)
        self.assertIn("gh", err)

    def test_argument_bounds(self):
        refused = (["12", "--timeout", "571"], ["12", "--timeout", "0"],
                   ["12", "--timeout", "-5"], ["12", "--timeout", "60.5"],
                   ["12", "--interval", "9"], ["12", "--interval", "x"], ["x12"], [],
                   ["12", "13"], ["12", "--since", "now"])
        for argv in refused:
            with self.subTest(argv=argv):
                self.scenario([view(run("Quality Gate"))])
                result = run_script(HELPER, argv, env=self.env)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(self.calls(), [])
        accepted = (["12", "--timeout", "570"], ["12", "--interval", "10"],
                    ["12", "--timeout", "1", "--interval", "600"])
        for argv in accepted:
            with self.subTest(argv=argv):
                result = run_script(HELPER, argv, env=self.env)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_only_the_latest_run_of_a_check_is_judged(self):
        # GitHub keeps earlier runs of a check on the same head: a cancelled run next to a
        # later success, the same check listed twice (#299).
        early, late = "2026-10-24T06:00:00Z", "2026-10-24T06:10:00Z"
        hygiene = {"workflowName": "PR Hygiene"}
        cases = [
            ("cancelled then success", 0,
             [run("PR Hygiene", conclusion="CANCELLED", startedAt=early, **hygiene),
              run("PR Hygiene", startedAt=late, **hygiene)]),
            ("success listed after a later cancel", 1,
             [run("PR Hygiene", startedAt=late, conclusion="CANCELLED", **hygiene),
              run("PR Hygiene", startedAt=early, **hygiene)]),
            ("success then failure", 1,
             [run("sync", startedAt=early, completedAt=early),
              run("sync", conclusion="FAILURE", startedAt=late, completedAt=late)]),
            ("listed twice", 0, [run("sync", startedAt=early), run("sync", startedAt=early)]),
            ("a queued rerun after a failure is pending", 2,
             [run("sync", conclusion="FAILURE", startedAt=early),
              run("sync", status="QUEUED", startedAt="0001-01-01T00:00:00Z")]),
            ("status error then success", 0,
             [status("ci/legacy", "ERROR", startedAt=early),
              status("ci/legacy", startedAt=late)]),
        ]
        for label, expected, checks in cases:
            with self.subTest(case=label):
                self.log.write_text("")
                code, out, _, _ = self.wait([view(*checks)], "--timeout", "10")
                self.assertEqual(code, expected, out)
                self.assertIn("1 passed" if expected == 0 else "0 passed", out.splitlines()[0])

    def test_a_failed_run_behind_a_passing_push_run_exits_1_naming_the_run(self):
        # paddock #518: `pr_wait.py 518` printed PASSED over this rollup (#541).
        for pr_started, push_started in ((EARLY, LATE), (LATE, EARLY)):
            with self.subTest(pr_started=pr_started):
                self.log.write_text("")
                checks = [actions_run(PR_RUN, conclusion="FAILURE", started=pr_started),
                          actions_run(PUSH_RUN, job_id=127003834291, started=push_started)]
                code, out, _, _ = self.wait([view(*checks)], runs=[[page(*GATE_RUNS)]])
                self.assertEqual(code, 1, out)
                self.assertIn("1 passed, 0 pending, 1 failed", out.splitlines()[0])
                self.assertEqual(out.splitlines()[-1],
                                 f"FAILED: {WORKFLOW} / Universal Quality Gate (pull_request) "
                                 f"in run {PR_RUN} on {HEAD}.")

    def test_a_newer_hygiene_run_passes_the_wait_over_an_old_failure(self):
        runs = [[page(workflow_run(OLD_HYGIENE, workflow=HYGIENE, workflow_id=HYGIENE_ID),
                      workflow_run(NEW_HYGIENE, workflow=HYGIENE, workflow_id=HYGIENE_ID))]]
        checks = [actions_run(OLD_HYGIENE, job=HYGIENE, workflow=HYGIENE, conclusion="FAILURE"),
                  actions_run(NEW_HYGIENE, job=HYGIENE, workflow=HYGIENE, started=LATE)]
        code, out, _, _ = self.wait([view(*checks)], runs=runs)
        self.assertEqual(code, 0, out)
        self.assertIn("1 passed, 0 pending, 0 failed", out.splitlines()[0])

    def test_a_newer_skipped_run_fails_the_wait_over_an_old_failure(self):
        runs = [[page(workflow_run(OLD_HYGIENE, workflow=HYGIENE, workflow_id=HYGIENE_ID),
                      workflow_run(NEW_HYGIENE, workflow=HYGIENE, workflow_id=HYGIENE_ID),
                      *GATE_RUNS)]]
        checks = [actions_run(OLD_HYGIENE, job=HYGIENE, workflow=HYGIENE, conclusion="FAILURE"),
                  actions_run(NEW_HYGIENE, job=HYGIENE, workflow=HYGIENE, conclusion="SKIPPED",
                              started=LATE),
                  actions_run(PUSH_RUN)]
        code, out, _, _ = self.wait([view(*checks)], runs=runs)
        self.assertEqual(code, 1, out)
        self.assertIn(f"FAILED: {HYGIENE} / {HYGIENE} (pull_request) in run {OLD_HYGIENE}", out)

    def test_checks_with_one_name_in_different_workflows_are_both_judged(self):
        checks = [run("build", workflowName="Release", startedAt="2026-10-24T06:00:00Z"),
                  run("build", workflowName="Quality", conclusion="FAILURE",
                      startedAt="2026-10-24T05:00:00Z")]
        code, out, _, _ = self.wait([view(*checks)])
        self.assertEqual(code, 1, out)
        self.assertIn("1 passed, 0 pending, 1 failed", out.splitlines()[0])
        self.assertIn("Quality / build", out.splitlines()[-1])
        code, out, _, _ = self.wait([view(*reversed(checks))])
        self.assertEqual(code, 1, out)

    def test_each_gh_call_has_a_timeout_and_a_timeout_exits_3(self):
        helper = load_helper()
        timed_out = subprocess.TimeoutExpired(["gh"], helper.GH_TIMEOUT)
        with mock.patch.object(helper.commands.subprocess, "run",
                               side_effect=timed_out) as called:
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                code = helper.main(["12"], sleep=FakeTime().sleep, clock=FakeTime().clock)
        self.assertEqual(code, 3)
        self.assertEqual(called.call_count, 1)
        self.assertEqual(called.call_args.kwargs["timeout"], 60)
        self.assertIn("timed out", err.getvalue())

    def test_the_default_timeout_stays_under_the_foreground_limit(self):
        # A shell call past about 180 s moves to the background, so the default wait ends
        # before it (agent-delivery Section 9, #585).
        pending = view(run("Quality Gate", status="QUEUED"))
        code, _, _, fake = self.wait([pending])
        self.assertEqual(code, 2)
        self.assertEqual(sum(fake.sleeps), 170)


class AdaptivePollTest(PrWaitCase):
    """#1620 AC3: 20 s, half again per poll that changed nothing up to 120 s, +-20% jitter."""

    PENDING = view(run("Quality Gate", status="IN_PROGRESS"), run("lint", status="QUEUED"))

    def test_an_unchanged_poll_grows_the_wait_by_half(self):
        code, _, _, fake = self.wait([self.PENDING], "--timeout", "570")
        self.assertEqual(code, 2)
        self.assertEqual(fake.sleeps[:6], [20, 30, 45, 67.5, 101.25, 120])
        self.assertEqual(sum(fake.sleeps), 570)

    def test_a_change_returns_the_wait_to_20_s(self):
        one_done = view(run("Quality Gate", status="IN_PROGRESS"), run("lint"))
        code, _, _, fake = self.wait([self.PENDING, self.PENDING, one_done, one_done,
                                      view(run("Quality Gate"), run("lint"))])
        self.assertEqual(code, 0)
        self.assertEqual(fake.sleeps, [20, 30, 20, 30])

    def test_the_wait_carries_20_percent_of_jitter(self):
        for rand, first in ((0.0, 16), (1.0, 24)):
            with self.subTest(rand=rand):
                self.log.write_text("")
                _, _, _, fake = self.wait([self.PENDING, view(run("Quality Gate"))], rand=rand)
                self.assertEqual(fake.sleeps, [first])


class RateLimitTest(PrWaitCase):
    """#1620 AC1 and AC4: every gh call goes through scripts/lib/commands.py, and a rate limit is
    waited out within --timeout, else exit 4 with the `RATE LIMITED` line."""

    def test_a_limit_within_the_timeout_is_waited_out(self):
        code, out, _, fake = self.wait(["rate limited", view(run("Quality Gate"))])
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.sleeps, [66])  # 60 s and half the 20% jitter

    def test_a_limit_past_the_timeout_exits_4_naming_the_wait(self):
        code, out, err, fake = self.wait(["rate limited"])
        self.assertEqual(code, 4, out + err)
        self.assertEqual(out.splitlines()[-1], "RATE LIMITED: retry after 132 s")
        self.assertEqual(fake.sleeps, [66])
        self.assertNotIn("Error", err)

    def test_a_limit_after_a_poll_keeps_the_wait_bounded(self):
        pending = view(run("Quality Gate", status="IN_PROGRESS"))
        code, out, _, fake = self.wait([pending, "rate limited"], "--timeout", "60")
        self.assertEqual(code, 4, out)
        self.assertEqual(out.splitlines()[-1], "RATE LIMITED: retry after 66 s")
        self.assertEqual(fake.sleeps, [20])

    def test_every_gh_call_goes_through_the_helper(self):
        helper = load_helper()
        self.assertNotIn("subprocess", HELPER.read_text())
        self.assertIs(helper.GhError, helper.commands.GhError)
        code, out, _, _ = self.wait([view(actions_run(PR_RUN))], "--after-rerun", str(PR_RUN),
                                    runs=[[page(*GATE_RUNS)]],
                                    rerun=[{"run_attempt": 2, "run_started_at": EARLY,
                                            "head_sha": HEAD}])
        self.assertEqual(code, 0, out)
        reads = [call for call in self.raw_calls() if call[0] == "api"]
        self.assertEqual(len(reads), 2)
        for call in reads:  # a REST read runs with the helper's --include
            self.assertEqual(call[:2], ["api", "--include"])


class GateGraceTest(PrWaitCase):
    """A new head's gate registers after its first checks: no pass without it while the head is
    young (#577, seen on PR #595 right after a rebase)."""

    HYGIENE = run("PR Hygiene", startedAt=EARLY, completedAt=EARLY)

    def test_a_head_with_only_non_gate_checks_does_not_pass_within_the_grace(self):
        code, out, _, _ = self.wait([view(self.HYGIENE)], "--timeout", "60",
                                    wall=stamp(EARLY, 5))
        self.assertEqual(code, 2, out)
        self.assertNotIn("PASSED", out)
        self.assertIn("Universal Quality Gate: not reported on this head yet",
                      out.splitlines()[-1])

    def test_it_passes_once_the_gate_registers_and_passes(self):
        gate = actions_run(PR_RUN, started=stamp(EARLY, 30), completed=stamp(EARLY, 40))
        code, out, _, _ = self.wait([view(self.HYGIENE), view(self.HYGIENE, gate)],
                                    wall=stamp(EARLY, 5), runs=[[page(*GATE_RUNS)]])
        self.assertEqual(code, 0, out)
        self.assertIn("PASSED: all 2 checks passed", out)
        self.assertNotIn("reported", out.splitlines()[-1])

    def test_a_failed_check_still_fails_at_once_without_the_gate(self):
        failed = run("PR Hygiene", conclusion="FAILURE", startedAt=EARLY, completedAt=EARLY)
        code, out, _, fake = self.wait([view(failed)], wall=stamp(EARLY, 5))
        self.assertEqual(code, 1, out)
        self.assertEqual(fake.sleeps, [])

    def test_a_head_without_a_gate_passes_once_the_grace_ends(self):
        # A project may have no such job: the wait then costs at most the grace.
        helper = load_helper()
        code, out, _, fake = self.wait([view(self.HYGIENE)], wall=stamp(EARLY, 5))
        self.assertEqual(code, 0, out)
        self.assertGreaterEqual(5 + sum(fake.sleeps), helper.GATE_GRACE)
        self.assertLess(5 + sum(fake.sleeps[:-1]), helper.GATE_GRACE)  # the poll before
        self.assertIn(f"No {helper.GATE_JOB} reported", out.splitlines()[-1])

    def test_an_old_head_without_a_gate_passes_at_once(self):
        code, out, _, fake = self.wait([view(self.HYGIENE)], wall=stamp(EARLY, 600))
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.sleeps, [])

    def test_the_grace_counts_from_the_earliest_check_of_the_head(self):
        late = run("lint", startedAt=stamp(EARLY, 80), completedAt=stamp(EARLY, 85))
        code, out, _, fake = self.wait([view(self.HYGIENE, late)], wall=stamp(EARLY, 95))
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.sleeps, [])

    def settings(self, completed):
        return actions_run(PR_RUN, job_id=127003854280, job="CI Settings",
                           started=stamp(EARLY, completed - 10), completed=stamp(EARLY, completed))

    def test_the_grace_restarts_when_ci_settings_completes(self):
        # #629: the gate `needs: settings`, so it is created only once CI Settings completes. On
        # a head whose first check is past the grace, a poll between the two must not pass.
        settings = self.settings(150)
        gate = actions_run(PR_RUN, started=stamp(EARLY, 160), completed=stamp(EARLY, 170))
        code, out, _, fake = self.wait([view(self.HYGIENE, settings),
                                        view(self.HYGIENE, settings, gate)],
                                       wall=stamp(EARLY, 155), runs=[[page(*GATE_RUNS)]])
        self.assertEqual(code, 0, out)
        first = out.splitlines()[0]
        self.assertIn("Universal Quality Gate: not reported on this head yet", first)
        self.assertEqual(len(fake.sleeps), 1)
        self.assertIn("PASSED: all 3 checks passed", out)

    def test_a_gate_missing_a_grace_after_ci_settings_completed_passes(self):
        # A project whose CI Settings starts no gate waits at most the grace after it.
        code, out, _, fake = self.wait([view(self.HYGIENE, self.settings(150))],
                                       wall=stamp(EARLY, 150 + 95), runs=[[page(*GATE_RUNS)]])
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.sleeps, [])


class AfterRerunTest(PrWaitCase):
    """--after-rerun <run id>: neither a pass nor a failure comes from the attempt a rerun
    replaces (#577, Astro #1067)."""

    RUN_READ = ["api", f"repos/{{owner}}/{{repo}}/actions/runs/{PR_RUN}"]
    RERUN = {"id": PR_RUN, "head_sha": HEAD, "run_attempt": 2, "run_started_at": LATE,
             "status": "queued"}
    FIRST = {**RERUN, "run_attempt": 1, "run_started_at": EARLY, "status": "completed"}
    OLD_PASS = actions_run(PR_RUN, job_id=1, started=EARLY, completed=EARLY)
    OLD_FAIL = actions_run(PR_RUN, job_id=1, conclusion="FAILURE", started=EARLY, completed=EARLY)
    NEW_PASS = actions_run(PR_RUN, job_id=2, started=LATER, completed=LATER)

    def rerun_wait(self, responses, *args, rerun=(RERUN,)):
        return self.wait(responses, "--after-rerun", str(PR_RUN), *args,
                         runs=[[page(*GATE_RUNS)]], rerun=list(rerun))

    def test_a_rerun_not_yet_registered_does_not_pass(self):
        code, out, _, _ = self.rerun_wait([view(self.OLD_PASS)], "--timeout", "40")
        self.assertEqual(code, 2, out)
        self.assertNotIn("PASSED", out)
        self.assertIn(f"run {PR_RUN}: rerun attempt 2 not reported", out.splitlines()[-1])

    def test_the_failure_a_rerun_replaces_does_not_fail_the_wait(self):
        code, out, _, _ = self.rerun_wait([view(self.OLD_FAIL)], "--timeout", "40")
        self.assertEqual(code, 2, out)
        self.assertNotIn("FAILED", out)

    def test_it_passes_once_the_rerun_registers_and_passes(self):
        queued = actions_run(PR_RUN, job_id=2, status="QUEUED", conclusion="", started=None,
                             completed=None)
        code, out, _, _ = self.rerun_wait(
            [view(self.OLD_FAIL), view(self.OLD_FAIL, queued), view(self.OLD_FAIL, self.NEW_PASS)])
        self.assertEqual(code, 0, out)
        self.assertIn("1 pending", out.splitlines()[1])
        self.assertIn("PASSED", out)

    def test_a_failed_rerun_fails_the_wait(self):
        new_fail = actions_run(PR_RUN, job_id=2, conclusion="FAILURE", started=LATER,
                               completed=LATER)
        code, out, _, _ = self.rerun_wait([view(self.OLD_PASS, new_fail)])
        self.assertEqual(code, 1, out)

    def test_a_run_still_on_its_first_attempt_does_not_pass(self):
        code, out, _, _ = self.rerun_wait([view(self.OLD_PASS)], "--timeout", "40",
                                          rerun=[self.FIRST])
        self.assertEqual(code, 2, out)
        self.assertNotIn("PASSED", out)

    def test_the_run_is_read_again_on_each_poll(self):
        code, out, _, _ = self.rerun_wait(
            [view(self.OLD_PASS), view(self.OLD_PASS, self.NEW_PASS)],
            rerun=[self.FIRST, self.RERUN])
        self.assertEqual(code, 0, out)
        self.assertEqual([c for c in self.calls() if c[:2] == self.RUN_READ],
                         [self.RUN_READ, self.RUN_READ])

    def test_a_run_of_another_head_exits_3(self):
        code, _, err, _ = self.rerun_wait([view(self.OLD_PASS)],
                                          rerun=[{**self.RERUN, "head_sha": NEW_HEAD}])
        self.assertEqual(code, 3)
        self.assertIn(NEW_HEAD, err)

    def test_a_malformed_run_exits_3(self):
        for broken in ({"run_attempt": "2"}, {"run_started_at": None}, {"head_sha": 7}):
            with self.subTest(broken=broken):
                code, _, _, _ = self.rerun_wait([view(self.OLD_PASS)],
                                                rerun=[{**self.RERUN, **broken}])
                self.assertEqual(code, 3)

    def test_the_run_id_must_be_a_number(self):
        self.scenario([view(self.OLD_PASS)])
        result = run_script(HELPER, ["12", "--after-rerun", "x1"], env=self.env)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(self.calls(), [])


class CheckKeyTest(unittest.TestCase):
    """A check is one job of one workflow for one event; its newest run wins (#541)."""

    GATE = f"{WORKFLOW} / Universal Quality Gate"
    HYGIENE_JOB = {"job": HYGIENE, "workflow": HYGIENE}
    HYGIENE_RUNS = (workflow_run(OLD_HYGIENE, workflow=HYGIENE, workflow_id=HYGIENE_ID),
                    workflow_run(NEW_HYGIENE, workflow=HYGIENE, workflow_id=HYGIENE_ID))
    HYGIENE_NAME = f"{HYGIENE} / {HYGIENE} (pull_request)"

    def setUp(self):
        self.helper = load_helper()

    def classify(self, checks, runs=GATE_RUNS):
        return self.helper.classify(list(checks), {str(run["id"]): run for run in runs})

    def named(self, event):
        return f"{self.GATE} ({event})"

    def test_push_and_pull_request_runs_are_two_checks(self):
        # paddock #518: the pull_request run failed, the push run on the same commit passed.
        for pr_started, push_started in ((EARLY, LATE), (LATE, EARLY)):
            pair = [actions_run(PR_RUN, conclusion="FAILURE", started=pr_started),
                    actions_run(PUSH_RUN, job_id=127003834291, started=push_started)]
            for checks in (pair, pair[::-1]):
                with self.subTest(pr_started=pr_started, first=checks[0]["conclusion"]):
                    self.assertEqual(self.classify(checks),
                                     ([self.named("push")], [],
                                      [f"{self.named('pull_request')} in run {PR_RUN}"]))

    def test_a_passing_rerun_supersedes_its_failed_attempt(self):
        # Both attempts share the run id; only the job id in the URL differs.
        first = actions_run(PR_RUN, 127003854281, conclusion="FAILURE", started=EARLY,
                            completed=LATE)
        second = actions_run(PR_RUN, 127007134242, started=LATE, completed=LATER)
        passed = ([self.named("pull_request")], [], [])
        self.assertEqual(self.classify([first, second]), passed)
        self.assertEqual(self.classify([second, first]), passed)

    def test_a_failed_rerun_supersedes_a_passing_attempt(self):
        first = actions_run(PR_RUN, 127003854281, started=EARLY, completed=LATE)
        second = actions_run(PR_RUN, 127007134242, conclusion="FAILURE", started=LATE,
                             completed=LATER)
        self.assertEqual(self.classify([first, second]),
                         ([], [], [f"{self.named('pull_request')} in run {PR_RUN}"]))

    def test_a_queued_rerun_of_a_failed_attempt_is_pending(self):
        first = actions_run(PR_RUN, 127003854281, conclusion="FAILURE")
        queued = actions_run(PR_RUN, 127007134242, status="QUEUED", conclusion="",
                             started="0001-01-01T00:00:00Z", completed="0001-01-01T00:00:00Z")
        self.assertEqual(self.classify([first, queued]), ([], [self.named("pull_request")], []))

    def test_same_named_jobs_of_two_workflows_are_two_checks(self):
        runs = (workflow_run(PUSH_RUN, workflow="Release", workflow_id=1),
                workflow_run(PR_RUN, workflow="Quality", workflow_id=2))
        release = actions_run(PUSH_RUN, job="build", workflow="Release", started=LATE)
        quality = actions_run(PR_RUN, job="build", workflow="Quality", conclusion="FAILURE")
        self.assertEqual(self.classify([release, quality], runs),
                         (["Release / build (pull_request)"], [],
                          [f"Quality / build (pull_request) in run {PR_RUN}"]))

    def test_a_newer_run_of_the_key_supersedes_an_old_failed_or_cancelled_one(self):
        # An edited PR body or a reopened PR starts a new run on the same head.
        newer = actions_run(NEW_HYGIENE, started=LATE, **self.HYGIENE_JOB)
        for conclusion in ("FAILURE", "CANCELLED", "TIMED_OUT"):
            older = actions_run(OLD_HYGIENE, conclusion=conclusion, **self.HYGIENE_JOB)
            for checks in ([older, newer], [newer, older]):
                with self.subTest(conclusion=conclusion, first=checks[0]["conclusion"]):
                    self.assertEqual(self.classify(checks, self.HYGIENE_RUNS),
                                     ([self.HYGIENE_NAME], [], []))

    def test_a_newer_failed_run_of_the_key_supersedes_an_old_pass(self):
        older = actions_run(OLD_HYGIENE, **self.HYGIENE_JOB)
        newer = actions_run(NEW_HYGIENE, conclusion="FAILURE", started=LATE, **self.HYGIENE_JOB)
        self.assertEqual(self.classify([newer, older], self.HYGIENE_RUNS),
                         ([], [], [f"{self.HYGIENE_NAME} in run {NEW_HYGIENE}"]))

    def test_a_newer_run_still_queued_keeps_the_check_pending(self):
        older = actions_run(OLD_HYGIENE, **self.HYGIENE_JOB)
        queued = actions_run(NEW_HYGIENE, status="QUEUED", conclusion="",
                             started="0001-01-01T00:00:00Z", completed="0001-01-01T00:00:00Z",
                             **self.HYGIENE_JOB)
        self.assertEqual(self.classify([older, queued], self.HYGIENE_RUNS),
                         ([], [self.HYGIENE_NAME], []))

    def test_a_run_cancelled_before_it_started_is_not_the_latest(self):
        # cancel-in-progress can end a job still queued: it finished, but never started.
        cancelled = actions_run(OLD_HYGIENE, conclusion="CANCELLED", completed=EARLY,
                                started="0001-01-01T00:00:00Z", **self.HYGIENE_JOB)
        newer = actions_run(NEW_HYGIENE, started=LATE, **self.HYGIENE_JOB)
        for checks in ([cancelled, newer], [newer, cancelled]):
            self.assertEqual(self.classify(checks, self.HYGIENE_RUNS),
                             ([self.HYGIENE_NAME], [], []))

    def test_a_skipped_same_named_pull_request_run_never_hides_a_failed_push_run(self):
        for failed_started, skipped_started in ((EARLY, LATE), (LATE, EARLY)):
            with self.subTest(failed_started=failed_started):
                failed = actions_run(PUSH_RUN, conclusion="FAILURE", started=failed_started)
                skipped = actions_run(PR_RUN, conclusion="SKIPPED", started=skipped_started)
                self.assertEqual(self.classify([failed, skipped]),
                                 ([self.named("pull_request")], [],
                                  [f"{self.named('push')} in run {PUSH_RUN}"]))

    def test_a_skipped_pull_request_run_beside_a_green_push_run_passes(self):
        # #542: the push run gates a PR whose head the push filter covers.
        checks = [actions_run(PUSH_RUN, started=EARLY),
                  actions_run(PR_RUN, conclusion="SKIPPED", started=LATE)]
        self.assertEqual(self.classify(checks),
                         ([self.named("push"), self.named("pull_request")], [], []))

    def test_a_skipped_pull_request_run_beside_a_running_push_run_is_pending(self):
        # The head is not proven until the push run ends, however early the skip reports.
        running = actions_run(PUSH_RUN, status="IN_PROGRESS", started=EARLY)
        skipped = actions_run(PR_RUN, conclusion="SKIPPED", started=LATE)
        self.assertEqual(self.classify([running, skipped]),
                         ([self.named("pull_request")], [self.named("push")], []))

    def test_a_gate_with_only_skipped_entries_is_pending_not_passed(self):
        # Decision 22 on #542: a skip proves nothing, and the push run may not have started.
        for unproven in ("SKIPPED", "NEUTRAL"):
            with self.subTest(conclusion=unproven):
                passed, pending, failed = self.classify(
                    [actions_run(PR_RUN, conclusion=unproven)])
                self.assertEqual((passed, failed), ([], []))
                self.assertEqual(len(pending), 1)
                self.assertIn("no real run", pending[0])
                self.assertIn("Universal Quality Gate", pending[0])

    def test_two_skipped_gate_entries_count_as_one_pending_gate(self):
        checks = [actions_run(PR_RUN, conclusion="SKIPPED"),
                  actions_run(PUSH_RUN, conclusion="SKIPPED", started=LATE)]
        passed, pending, failed = self.classify(checks)
        self.assertEqual((passed, len(pending), failed), ([], 1, []))

    def test_a_skipped_gate_leaves_every_other_check_as_it_was(self):
        hygiene = actions_run(NEW_HYGIENE, **self.HYGIENE_JOB)
        passed, pending, failed = self.classify(
            [actions_run(PR_RUN, conclusion="SKIPPED"), hygiene],
            (*GATE_RUNS, *self.HYGIENE_RUNS))
        self.assertEqual((passed, len(pending), failed), ([self.HYGIENE_NAME], 1, []))

    def test_a_real_gate_run_older_than_a_skip_of_its_key_still_passes(self):
        # The entry that ran is on this head: as today, the newest entry stands for the key.
        checks = [actions_run(PR_RUN, started=EARLY),
                  actions_run(PR_RUN, conclusion="SKIPPED", started=LATE, job_id=127003854282)]
        self.assertEqual(self.classify(checks), ([self.named("pull_request")], [], []))

    def test_a_skipped_check_other_than_the_gate_still_passes(self):
        checks = [actions_run(PR_RUN),
                  actions_run(NEW_HYGIENE, conclusion="SKIPPED", **self.HYGIENE_JOB)]
        self.assertEqual(self.classify(checks, (*GATE_RUNS, *self.HYGIENE_RUNS)),
                         ([self.named("pull_request"), self.HYGIENE_NAME], [], []))

    def test_a_head_with_no_gate_entry_stays_as_today(self):
        # A project without the job: nothing on the head names it, so nothing is awaited.
        checks = [actions_run(NEW_HYGIENE, conclusion="SKIPPED", **self.HYGIENE_JOB)]
        self.assertEqual(self.classify(checks, self.HYGIENE_RUNS), ([self.HYGIENE_NAME], [], []))

    def test_a_skipped_or_neutral_run_never_supersedes_a_red_one_of_its_key(self):
        # A job with an `if:` reports skipped on the newer run: that is no proof the code passed.
        for unproven in ("SKIPPED", "NEUTRAL"):
            for red in ("FAILURE", "CANCELLED", "TIMED_OUT"):
                older = actions_run(OLD_HYGIENE, conclusion=red, **self.HYGIENE_JOB)
                newer = actions_run(NEW_HYGIENE, conclusion=unproven, started=LATE,
                                    **self.HYGIENE_JOB)
                for checks in ([older, newer], [newer, older]):
                    with self.subTest(unproven=unproven, red=red, first=checks[0]["conclusion"]):
                        self.assertEqual(self.classify(checks, self.HYGIENE_RUNS),
                                         ([], [], [f"{self.HYGIENE_NAME} in run {OLD_HYGIENE}"]))

    def test_a_skipped_run_never_supersedes_an_unfinished_one(self):
        running = actions_run(OLD_HYGIENE, status="IN_PROGRESS", completed="", **self.HYGIENE_JOB)
        skipped = actions_run(NEW_HYGIENE, conclusion="SKIPPED", started=LATE, **self.HYGIENE_JOB)
        self.assertEqual(self.classify([running, skipped], self.HYGIENE_RUNS),
                         ([], [self.HYGIENE_NAME], []))

    def test_a_later_run_after_a_skipped_one_judges_as_today(self):
        runs = (*self.HYGIENE_RUNS,
                workflow_run(THIRD_HYGIENE, workflow=HYGIENE, workflow_id=HYGIENE_ID))
        skipped = actions_run(NEW_HYGIENE, conclusion="SKIPPED", started=LATE, **self.HYGIENE_JOB)
        checks = [actions_run(OLD_HYGIENE, conclusion="FAILURE", **self.HYGIENE_JOB), skipped,
                  actions_run(THIRD_HYGIENE, started=LATER, **self.HYGIENE_JOB)]
        self.assertEqual(self.classify(checks, runs), ([self.HYGIENE_NAME], [], []))
        checks = [actions_run(OLD_HYGIENE, **self.HYGIENE_JOB), skipped,
                  actions_run(THIRD_HYGIENE, conclusion="FAILURE", started=LATER,
                              **self.HYGIENE_JOB)]
        self.assertEqual(self.classify(checks, runs),
                         ([], [], [f"{self.HYGIENE_NAME} in run {THIRD_HYGIENE}"]))

    def test_a_skipped_run_stays_as_today_when_nothing_of_its_key_is_red(self):
        newer = actions_run(NEW_HYGIENE, conclusion="SKIPPED", started=LATE, **self.HYGIENE_JOB)
        for older in ("SKIPPED", "SUCCESS", "NEUTRAL"):
            pair = [actions_run(OLD_HYGIENE, conclusion=older, **self.HYGIENE_JOB), newer]
            for checks in (pair, pair[::-1]):
                with self.subTest(older=older, first=checks[0]["conclusion"]):
                    self.assertEqual(self.classify(checks, self.HYGIENE_RUNS),
                                     ([self.HYGIENE_NAME], [], []))
        self.assertEqual(self.classify([newer], self.HYGIENE_RUNS), ([self.HYGIENE_NAME], [], []))

    def test_a_tie_goes_to_the_newer_job_id_in_both_list_orders(self):
        # Same second on both: the rollup's order is neither oldest nor newest first.
        older = actions_run(OLD_HYGIENE, job_id=127003854281, **self.HYGIENE_JOB)
        newer = actions_run(NEW_HYGIENE, job_id=127007134242, conclusion="FAILURE",
                            **self.HYGIENE_JOB)
        for checks in ([older, newer], [newer, older]):
            with self.subTest(first=checks[0]["conclusion"]):
                self.assertEqual(self.classify(checks, self.HYGIENE_RUNS),
                                 ([], [], [f"{self.HYGIENE_NAME} in run {NEW_HYGIENE}"]))
        older, newer = dict(older, conclusion="FAILURE"), dict(newer, conclusion="SUCCESS")
        for checks in ([older, newer], [newer, older]):
            with self.subTest(first=checks[0]["conclusion"]):
                self.assertEqual(self.classify(checks, self.HYGIENE_RUNS),
                                 ([self.HYGIENE_NAME], [], []))

    def test_a_tie_goes_to_the_job_id_over_the_run_id(self):
        # A re-run of the older run keeps its low run id, and its job gets the higher id.
        rerun = actions_run(OLD_HYGIENE, job_id=127009999999, conclusion="FAILURE",
                            **self.HYGIENE_JOB)
        newer_run = actions_run(NEW_HYGIENE, job_id=127007134242, **self.HYGIENE_JOB)
        for checks in ([rerun, newer_run], [newer_run, rerun]):
            with self.subTest(first=checks[0]["conclusion"]):
                self.assertEqual(self.classify(checks, self.HYGIENE_RUNS),
                                 ([], [], [f"{self.HYGIENE_NAME} in run {OLD_HYGIENE}"]))

    def test_the_job_id_is_read_from_the_forms_of_an_actions_url(self):
        base = f"https://github.com/o/r/actions/runs/{PR_RUN}"
        for url in (f"{base}/job/7", f"{base}/job/7?pr=518", f"{base}/attempts/2/job/7"):
            with self.subTest(url=url):
                older = run("gate", conclusion="FAILURE", detailsUrl=f"{base}/job/5",
                            startedAt=EARLY, completedAt=LATE)
                newer = run("gate", detailsUrl=url, startedAt=EARLY, completedAt=LATE)
                self.assertEqual(self.classify([newer, older])[2], [])

    def test_a_tie_without_a_job_id_keeps_the_position(self):
        url = f"https://github.com/o/r/actions/runs/{PR_RUN}"
        failed = run("gate", conclusion="FAILURE", detailsUrl=url, startedAt=EARLY,
                     completedAt=LATE)
        passed = run("gate", detailsUrl=url, startedAt=EARLY, completedAt=LATE)
        self.assertEqual(self.classify([failed, passed])[2], [])
        self.assertEqual(len(self.classify([passed, failed])[2]), 1)

    def test_a_run_the_list_does_not_hold_stays_its_own_check(self):
        unknown = 41999999999
        name = f"{self.GATE} (run {unknown})"
        known = actions_run(PR_RUN, started=LATE)
        failed = actions_run(unknown, conclusion="FAILURE", started=EARLY)
        for checks in ([known, failed], [failed, known]):
            self.assertEqual(self.classify(checks), ([self.named("pull_request")], [], [name]))
        passing = actions_run(unknown, started=LATE)
        known_failed = actions_run(PR_RUN, conclusion="FAILURE", started=EARLY)
        self.assertEqual(self.classify([known_failed, passing]),
                         ([name], [], [f"{self.named('pull_request')} in run {PR_RUN}"]))
        other = 41999999998
        self.assertEqual(self.classify([failed, actions_run(other, started=LATE)])[2], [name])

    def test_a_check_outside_actions_falls_back_to_workflow_and_name(self):
        def third_party(url, **fields):
            return run("GitGuardian Security Checks", workflowName="", detailsUrl=url,
                       startedAt=EARLY, **fields)
        for url in ("https://dashboard.gitguardian.com", "", None,
                    "https://ci.example.com/job/41953823593",
                    "https://github.com/o/r/actions/runs/latest/job/1"):
            with self.subTest(url=url):
                failed = third_party(url, conclusion="FAILURE", completedAt=EARLY)
                rerun = third_party(url, completedAt=LATE)
                self.assertEqual(self.classify([failed, rerun]),
                                 (["GitGuardian Security Checks"], [], []))

    def test_the_run_id_is_read_from_each_form_of_an_actions_url(self):
        for url in (f"https://github.com/o/r/actions/runs/{PR_RUN}",
                    f"https://github.com/o/r/actions/runs/{PR_RUN}/job/1",
                    f"https://github.com/o/r/actions/runs/{PR_RUN}/attempts/2",
                    f"https://github.com/o/r/actions/runs/{PR_RUN}?pr=518",
                    f"https://ghe.example.com/o/r/actions/runs/{PR_RUN}/job/1"):
            with self.subTest(url=url):
                check = run("gate", workflowName="Quality", detailsUrl=url)
                self.assertEqual(self.classify([check])[0], [f"{WORKFLOW} / gate (pull_request)"])

    def test_a_commit_status_stays_keyed_by_its_context(self):
        url = {"targetUrl": f"https://github.com/o/r/actions/runs/{PR_RUN}/job/1"}
        self.assertEqual(self.classify([status("ci/legacy", "ERROR", startedAt=EARLY, **url),
                                        status("ci/legacy", startedAt=LATE)]),
                         (["ci/legacy"], [], []))


class HeadRunsReadTest(PrWaitCase):
    """The runs of the head are read once, and never judged from a partial or failed read."""

    IN_PROGRESS = actions_run(PR_RUN, status="IN_PROGRESS", conclusion="")
    RUNS_READ = ["api", "--paginate",
                 f"repos/{{owner}}/{{repo}}/actions/runs?head_sha={HEAD}&per_page=100"]

    def runs_reads(self):
        return [call for call in self.calls() if call[0] == "api"]

    def test_the_runs_are_read_once_per_head_not_on_every_poll(self):
        code, out, _, _ = self.wait(
            [view(self.IN_PROGRESS), view(self.IN_PROGRESS), view(actions_run(PR_RUN))],
            runs=[[page(*GATE_RUNS)]])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.runs_reads(), [self.RUNS_READ])

    def test_a_check_naming_a_new_run_reads_the_runs_again(self):
        code, out, _, _ = self.wait(
            [view(self.IN_PROGRESS),
             view(self.IN_PROGRESS, actions_run(PUSH_RUN, conclusion="FAILURE"))],
            runs=[[page(GATE_RUNS[0])], [page(*GATE_RUNS)]])
        self.assertEqual(code, 1, out)
        self.assertEqual(len(self.runs_reads()), 2)
        self.assertIn(f"Universal Quality Gate (push) in run {PUSH_RUN}", out.splitlines()[-1])

    def test_a_check_outside_actions_needs_no_read_of_the_runs(self):
        code, out, _, _ = self.wait([view(run("GitGuardian"), status("ci/legacy"))], runs=[None])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.runs_reads(), [])

    def test_a_failed_read_of_the_runs_exits_3(self):
        code, out, err, _ = self.wait([view(actions_run(PR_RUN))], runs=[None])
        self.assertEqual(code, 3, out)
        self.assertIn("HTTP 403", err)
        self.assertNotIn("PASSED", out)

    def test_a_malformed_read_of_the_runs_exits_3(self):
        missing_event = {k: v for k, v in GATE_RUNS[0].items() if k != "event"}
        for pages in ("not json", "", [{"workflow_runs": []}], [{"total_count": 0}],
                      [page(missing_event)], [[GATE_RUNS[0]]]):
            with self.subTest(pages=pages):
                self.log.write_text("")
                code, out, _, _ = self.wait([view(actions_run(PR_RUN))], runs=[pages])
                self.assertEqual(code, 3, out)
                self.assertNotIn("PASSED", out)

    def test_a_run_without_a_usable_identity_exits_3(self):
        cases = {"event": (None, "", 7), "workflow_id": (None, "390154267", True),
                 "check_suite_id": (None, "113685014936"), "id": ("41953823593",)}
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.log.write_text("")
                    broken = dict(GATE_RUNS[0], **{key: value})
                    code, out, err, _ = self.wait([view(actions_run(PR_RUN))],
                                                  runs=[[page(broken, GATE_RUNS[1])]])
                    self.assertEqual(code, 3, out + err)
                    self.assertNotIn("PASSED", out)

    def test_the_518_pair_exits_3_when_the_runs_lack_their_event_and_workflow(self):
        runs = [dict(entry, event=None, workflow_id=None) for entry in GATE_RUNS]
        code, out, err, _ = self.wait(
            [view(actions_run(PR_RUN, conclusion="FAILURE"), actions_run(PUSH_RUN, started=LATE))],
            runs=[[page(*runs)]])
        self.assertEqual(code, 3, out + err)
        self.assertNotIn("PASSED", out)

    def test_every_page_of_the_runs_is_read(self):
        code, out, _, _ = self.wait(
            [view(actions_run(PR_RUN), actions_run(PUSH_RUN))],
            runs=[[page(GATE_RUNS[0], total=2), page(GATE_RUNS[1], total=2)]])
        self.assertEqual(code, 0, out)
        self.assertIn("2 passed", out)

    def test_a_partial_list_of_the_runs_exits_3(self):
        code, out, err, _ = self.wait([view(actions_run(PR_RUN))],
                                      runs=[[page(*GATE_RUNS, total=3)]])
        self.assertEqual(code, 3, out)
        self.assertIn("2 of 3", err)
        self.assertNotIn("PASSED", out)

    def test_a_run_the_list_never_holds_fails_the_wait_when_it_failed(self):
        unknown = actions_run(41999999999, conclusion="FAILURE")
        code, out, _, _ = self.wait([view(unknown, actions_run(PR_RUN, started=LATE))],
                                    runs=[[page(*GATE_RUNS)]])
        self.assertEqual(code, 1, out)
        self.assertIn("(run 41999999999)", out.splitlines()[-1])

    def test_the_read_passes_the_reviewer_policy(self):
        spec = importlib.util.spec_from_file_location(
            "policy_under_test", REPO_ROOT / ".agents" / "policy" / "policy.py")
        policy = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = policy
        self.addCleanup(sys.modules.pop, spec.name)
        spec.loader.exec_module(policy)
        command = shlex.join(["gh", *self.RUNS_READ])
        # No project policy: this copy of the module is not the one a project's Rules come from.
        decision = policy.evaluate(command, {}, agent="reviewer", project=None)
        self.assertEqual(decision.action, "allow", decision)


class UnfinishedRunOrderTest(unittest.TestCase):
    """An unfinished rerun counts as the latest of runs started in the same second (#327).

    A run still in progress reports no `completedAt`, or the placeholder `0001-01-01T00:00:00Z`.
    """

    SAME_SECOND = "2026-10-24T06:00:00Z"
    NOT_STARTED = "0001-01-01T00:00:00Z"

    def setUp(self):
        self.helper = load_helper()

    def finished(self, conclusion, completed="2026-10-24T06:03:00Z"):
        return run("gate", conclusion=conclusion, workflowName="Quality",
                   startedAt=self.SAME_SECOND, completedAt=completed)

    def running(self, **completed):
        return run("gate", status="IN_PROGRESS", workflowName="Quality",
                   startedAt=self.SAME_SECOND, **completed)

    def classify(self, *checks):
        return self.helper.classify(list(checks), {})

    def test_a_same_second_running_rerun_is_pending(self):
        unfinished = [("placeholder", {"completedAt": self.NOT_STARTED}),
                      ("empty", {"completedAt": ""}), ("none", {"completedAt": None}),
                      ("missing", {})]
        for conclusion in ("SUCCESS", "CANCELLED"):
            for label, completed in unfinished:
                for order in ("finished first", "running first"):
                    with self.subTest(conclusion=conclusion, completed=label, order=order):
                        pair = [self.finished(conclusion), self.running(**completed)]
                        if order == "running first":
                            pair.reverse()
                        self.assertEqual(self.classify(*pair), ([], ["Quality / gate"], []))

    def test_finished_runs_still_order_by_completion_then_position(self):
        early = self.finished("CANCELLED", completed="2026-10-24T06:01:00Z")
        late = self.finished("SUCCESS", completed="2026-10-24T06:02:00Z")
        self.assertEqual(self.classify(late, early), (["Quality / gate"], [], []))
        self.assertEqual(self.classify(early, late), (["Quality / gate"], [], []))
        tie = self.finished("CANCELLED", completed=late["completedAt"])
        self.assertEqual(self.classify(late, tie), ([], [], ["Quality / gate"]))

    def test_a_later_start_still_wins_over_an_unfinished_run(self):
        later = dict(self.finished("SUCCESS"), startedAt="2026-10-24T06:05:00Z")
        self.assertEqual(self.classify(later, self.running(completedAt=self.NOT_STARTED)),
                         (["Quality / gate"], [], []))


if __name__ == "__main__":
    unittest.main()
