"""Tests for scripts/tip_status.py, the check of a branch tip's CI (#540).

A fake `gh` on PATH serves each REST read by its endpoint, so every exit code and the polling
loop run without GitHub. The sleep and the clock are injected, so no test waits, and every `gh`
call ends within GH_BOUND seconds, so a call that hangs fails its test instead of the run. The
fixtures hold the shapes GitHub returned for the sprint tip f63e926 of this repository.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[3]
HELPER = REPO_ROOT / "scripts" / "tip_status.py"
BRANCH = "feat/sprint-31-gate-evidence"
HEAD, OLD, NEW = "a" * 40, "b" * 40, "c" * 40
GATE, SETTINGS = "Universal Quality Gate", "CI Settings"
CI_NAME, CI_ID, HYGIENE_ID = "Quality Gate & CI/CD Pipeline", 362448359, 370842214
PUSH_RUN, PR_RUN, RERUN = 42143304661, 42143300000, 42143309999
OLDER_RUN, NEWER_RUN, NEXT_BRANCH = 42143310001, 42143310002, "feat/sprint-32-next"
SYNC_NAME, SYNC_ID, REPLACED_RUN = "Template Project Sync", 387322504, 42182670910
EARLY, LATE, LATER = "2026-11-06T01:21:37Z", "2026-11-06T01:30:00Z", "2026-11-06T01:40:00Z"
GH_BOUND = 10  # seconds one `gh` call may take in a test, in place of pr_wait's 60
HANG_SECONDS = 30  # how long the fake's "hang" answer sleeps: longer than any bound it tests

FAKE_GH = textwrap.dedent('''\
    import json, os, sys, time
    args = sys.argv[1:]
    scenario = json.load(open(os.environ["FAKE_GH_SCENARIO"]))
    log = os.environ["FAKE_GH_LOG"]
    if args[0] != "api":
        sys.exit("fake gh: unexpected call " + " ".join(args))
    url = args[-1]
    if "/git/ref/heads/" in url:
        kind = "ref"
    elif url.split("?")[0].endswith("/jobs"):
        kind = "jobs"
    elif url.split("?")[0].endswith("/annotations"):
        kind = "annotations"
    elif "/check-runs" in url:
        kind = "checks"
    elif "/status" in url:
        kind = "statuses"
    elif "/actions/workflows/" in url:
        kind = "gates"
    elif "/actions/runs" in url:
        kind = "runs"
    else:
        sys.exit("fake gh: unexpected endpoint " + url)
    with open(log, "a") as f:
        f.write(json.dumps({"kind": kind, "args": args}) + "\\n")
    calls = [json.loads(line) for line in open(log)]
    # Each kind holds one response per read, and the last one repeats. `null` is a failed read,
    # a string raw output, a list the pages of a paginated read, "hang" a call that never ends.
    reads = scenario[kind]
    response = reads[min(sum(c["kind"] == kind for c in calls), len(reads)) - 1]
    if response is None:
        sys.exit("gh: Resource not accessible by integration (HTTP 403)")
    if response == "hang":
        time.sleep(float(os.environ["FAKE_GH_HANG"]))
    if response == "rate limited":
        # The header block gh prints with --include (#1620): its status line ends in \\n.
        print("HTTP/2.0 403 Forbidden\\nRetry-After: 45\\r\\nX-Ratelimit-Remaining: 0\\r\\n\\r\\n"
              '{"message":"API rate limit exceeded for user ID 1."}', end="")
        sys.exit("gh: API rate limit exceeded for user ID 1. (HTTP 403)")
    if isinstance(response, dict) and "etag" in response:
        etag = response.pop("etag")
        if "If-None-Match: " + etag in args:
            print("HTTP/2.0 304 Not Modified\\nEtag: " + etag + "\\r\\n\\r\\n", end="")
            sys.exit("gh: HTTP 304")
        print("HTTP/2.0 200 OK\\nEtag: " + etag + "\\r\\n\\r\\n", end="")
    if isinstance(response, str):
        print(response)
    elif isinstance(response, list):
        print("".join(json.dumps(page) for page in response))
    else:
        print(json.dumps(response))
''')


def suite_of(run_id):
    return 114195000000 + run_id % 1000000


def check(name=GATE, run_id=PUSH_RUN, conclusion="success", status="completed", head=HEAD,
          started=EARLY, completed=LATE, check_id=127648689699, annotations=0):
    """One entry of REST `commits/<sha>/check-runs`."""
    return {"id": check_id, "name": name, "head_sha": head, "status": status,
            "conclusion": conclusion if status == "completed" else None,
            "started_at": started, "completed_at": completed if status == "completed" else None,
            "check_suite": {"id": suite_of(run_id)},
            "output": {"title": None, "summary": None, "annotations_count": annotations},
            "details_url": f"https://github.com/ntsrigaud/skills/actions/runs/{run_id}/job/1"}


def actions_run(run_id=PUSH_RUN, event="push", conclusion="success", status="completed",
                head=HEAD, workflow_id=CI_ID, name=CI_NAME, branch=BRANCH):
    """One entry of REST `actions/runs?head_sha=` and `actions/workflows/ci.yml/runs`."""
    return {"id": run_id, "check_suite_id": suite_of(run_id), "name": name,
            "workflow_id": workflow_id, "event": event, "status": status,
            "conclusion": conclusion if status == "completed" else None, "head_sha": head,
            "head_branch": branch, "run_attempt": 1, "created_at": EARLY,
            "html_url": f"https://github.com/ntsrigaud/skills/actions/runs/{run_id}"}


def sync_run(run_id=REPLACED_RUN, event="create", conclusion="cancelled", **fields):
    """A run of a workflow whose `concurrency` block keeps one waiting run, as 42182670910 of this
    repository: `create` on a new branch, replaced in the queue by a newer event."""
    return actions_run(run_id, event, conclusion, **{
        "workflow_id": SYNC_ID, "name": SYNC_NAME, "branch": "feat/sprint-0-scratch-base",
        **fields})


def job(run_id=REPLACED_RUN, name=SYNC_NAME, conclusion="cancelled", job_id=127775754222):
    """One entry of REST `actions/runs/<id>/jobs`, as run 42182700544 returned it: cancelled
    mid-job, so the job is listed with the run's conclusion."""
    return {"id": job_id, "run_id": run_id, "run_attempt": 1, "name": name,
            "status": "completed", "conclusion": conclusion, "head_sha": HEAD}


def jobs(*entries, total=None):
    """The job list: `jobs()` is what 42182670910 and 42182696345 return, total_count 0."""
    return [{"total_count": len(entries) if total is None else total, "jobs": list(entries)}]


def ref(sha=HEAD, branch=BRANCH, kind="commit"):
    return {"ref": f"refs/heads/{branch}", "object": {"sha": sha, "type": kind}}


def checks(*entries, total=None):
    return [{"total_count": len(entries) if total is None else total,
             "check_runs": list(entries)}]


def runs(*entries, total=None):
    return [{"total_count": len(entries) if total is None else total,
             "workflow_runs": list(entries)}]


def gates(*entries, total=None):
    return {"total_count": len(entries) if total is None else total,
            "workflow_runs": list(entries)}


def statuses(*entries, total=None):
    return [{"state": "pending", "total_count": len(entries) if total is None else total,
             "statuses": [{"context": context, "state": state} for context, state in entries]}]


def annotation(message, level="notice"):
    """One entry of REST `check-runs/<id>/annotations`, as check run 161145680807 of this
    repository returned it for a `::notice::` of its Universal Quality Gate job."""
    return {"path": ".github", "start_line": 31, "start_column": None, "end_line": 31,
            "end_column": None, "annotation_level": level, "title": "", "message": message,
            "raw_details": "",
            "blob_href": "https://github.com/ntsrigaud/skills/blob/ca36f1d/.github"}


def green(**overrides):
    """A tip every read proves: the push gate's two jobs passed on HEAD, and its gate job holds
    no annotation."""
    return {"ref": [ref()], "checks": [checks(check(), check(SETTINGS, check_id=2))],
            "runs": [runs(actions_run())], "statuses": [statuses()],
            "gates": [gates(actions_run())], "jobs": [jobs()], "annotations": [[[]]],
            **overrides}


def load_helper():
    spec = importlib.util.spec_from_file_location("tip_status", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeTime:
    """A clock that moves only when the helper sleeps."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class TipStatusCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "bin").mkdir()
        (self.tmp / "fake_gh.py").write_text(FAKE_GH)
        # This interpreter, never the `python3` on PATH: see FakeGhTest.
        (self.tmp / "bin" / "gh").write_text(
            f"#!/bin/sh\nexec {shlex.quote(sys.executable)} "
            f"{shlex.quote(str(self.tmp / 'fake_gh.py'))} \"$@\"\n")
        (self.tmp / "bin" / "gh").chmod(0o755)
        self.log = self.tmp / "gh.log"
        self.log.write_text("")
        self.env = {**os.environ,
                    "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
                    "FAKE_GH_SCENARIO": str(self.tmp / "scenario.json"),
                    "FAKE_GH_LOG": str(self.log), "FAKE_GH_HANG": str(HANG_SECONDS)}

    def scenario(self, scenario):
        (self.tmp / "scenario.json").write_text(json.dumps(scenario))

    def tip(self, scenario, *args, branch=BRANCH, gh_timeout=GH_BOUND, rand=0.5):
        """Run main() in process with a fake clock: (exit code, stdout, stderr, FakeTime). Each
        `gh` call ends within `gh_timeout` seconds, so no test waits on a call that hangs.
        `rand` feeds the jitter: 0.5 is none."""
        self.scenario(scenario)
        helper, fake = load_helper(), FakeTime()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(helper.pr_wait, "GH_TIMEOUT", gh_timeout), \
                redirect_stdout(out), redirect_stderr(err):
            code = helper.main([branch, *args], sleep=fake.sleep, clock=fake.clock,
                               rand=lambda: rand)
        return code, out.getvalue(), err.getvalue(), fake

    def assert_hung_gh_ends_within_its_bound(self, scenario):
        """A `gh` that never answers fails within its bound, not after the fake's own sleep."""
        started = time.monotonic()
        code, out, err, _ = self.tip(scenario, gh_timeout=1)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, HANG_SECONDS / 2, f"the hung gh call ran {elapsed:.1f} s")
        self.assertEqual(code, 3, out + err)
        self.assertIn("timed out after 1 s", err)

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]


class VerdictTest(TipStatusCase):
    def test_a_green_tip_exits_0_as_a_real_process_and_names_the_run(self):
        self.scenario(green())
        result = subprocess.run([sys.executable, str(HELPER), BRANCH], env=self.env,
                                capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(HEAD, result.stdout)
        self.assertIn(str(PUSH_RUN), result.stdout)
        self.assertIn(f"actions/runs/{PUSH_RUN}", result.stdout)
        self.assertIn("PASSED", result.stdout)

    def test_every_call_is_a_read(self):
        self.assertEqual(self.tip(green())[0], 0)
        for call in self.calls():
            self.assertEqual(call["args"][0], "api")
            self.assertNotIn("-X", call["args"])
            self.assertNotIn("--method", call["args"])
            self.assertNotIn("-f", call["args"])

    def test_the_gate_read_asks_for_push_runs_of_the_quality_gate_on_the_branch(self):
        self.tip(green())
        url = next(c["args"][-1] for c in self.calls() if c["kind"] == "gates")
        self.assertIn("actions/workflows/ci.yml/runs", url)
        self.assertIn("event=push", url)
        self.assertIn("branch=feat%2Fsprint-31-gate-evidence", url)

    def test_a_failed_check_on_the_tip_exits_1_and_names_the_run(self):
        code, out, _, fake = self.tip(green(
            checks=[checks(check(conclusion="failure"), check(SETTINGS, check_id=2))],
            runs=[runs(actions_run(conclusion="failure"))],
            gates=[gates(actions_run(conclusion="failure"))]), "--timeout", "60")
        self.assertEqual(code, 1, out)
        self.assertIn(f"{CI_NAME} / {GATE} (push) in run {PUSH_RUN}", out)
        self.assertIn("FAILED", out)
        self.assertEqual(fake.sleeps, [])

    def test_a_cancelled_check_counts_as_failed(self):
        code, out, _, _ = self.tip(green(
            checks=[checks(check(conclusion="cancelled"), check(SETTINGS, check_id=2))]))
        self.assertEqual(code, 1, out)

    def test_a_failed_check_of_another_event_on_the_tip_fails_it(self):
        # The incident's other half: the sprint PR's gate on the same commit counts too.
        code, out, _, _ = self.tip(green(
            checks=[checks(check(), check(SETTINGS, check_id=2),
                           check(run_id=PR_RUN, conclusion="failure", check_id=3))],
            runs=[runs(actions_run(), actions_run(PR_RUN, "pull_request", "failure"))]))
        self.assertEqual(code, 1, out)
        self.assertIn("(pull_request)", out)

    def test_a_failed_commit_status_fails_the_tip(self):
        for state in ("failure", "error"):
            with self.subTest(state=state):
                code, out, _, _ = self.tip(green(statuses=[statuses(("ci/legacy", state))]))
                self.assertEqual(code, 1, out)
                self.assertIn("ci/legacy", out)

    def test_a_run_that_failed_without_any_job_fails_the_tip(self):
        # An invalid workflow file ends the run with no check run to judge.
        code, out, _, _ = self.tip(green(
            runs=[runs(actions_run(), actions_run(PR_RUN, "pull_request", "startup_failure",
                                                  workflow_id=HYGIENE_ID, name="PR Hygiene"))]))
        self.assertEqual(code, 1, out)
        self.assertIn("PR Hygiene", out)

    def test_an_actions_run_sharing_the_gate_runs_suite_exits_3(self):
        # The Reviewer's shape: the startup_failure run comes first and the gate run, sharing its
        # check suite, replaced it, so the tip exited 0. Now the read refuses, as an error.
        clash = {**actions_run(PR_RUN, "pull_request", "startup_failure",
                               workflow_id=HYGIENE_ID, name="PR Hygiene"),
                 "check_suite_id": suite_of(PUSH_RUN)}
        code, out, err, _ = self.tip(green(runs=[runs(clash, actions_run())]))
        self.assertEqual(code, 3, out)
        self.assertIn(f"runs {PR_RUN} and {PUSH_RUN} share check suite", err)

    def test_a_pending_check_exits_2_and_names_it(self):
        code, out, _, _ = self.tip(green(
            checks=[checks(check(status="in_progress"), check(SETTINGS, check_id=2))],
            runs=[runs(actions_run(status="in_progress"))],
            gates=[gates(actions_run(status="in_progress"))]))
        self.assertEqual(code, 2, out)
        self.assertIn(GATE, out)
        self.assertIn("PENDING", out)

    def test_a_pending_commit_status_keeps_the_tip_pending(self):
        code, out, _, _ = self.tip(green(statuses=[statuses(("ci/legacy", "pending"))]))
        self.assertEqual(code, 2, out)
        self.assertIn("ci/legacy", out)

    def test_a_queued_run_with_no_job_yet_keeps_the_tip_pending(self):
        # Its check runs do not exist yet, so only the run list shows it.
        code, out, _, _ = self.tip(green(
            runs=[runs(actions_run(), actions_run(PR_RUN, "pull_request", status="queued",
                                                  workflow_id=HYGIENE_ID, name="PR Hygiene"))]))
        self.assertEqual(code, 2, out)
        self.assertIn("PR Hygiene", out)

    def test_a_stale_tip_exits_2_and_names_the_older_sha(self):
        # The newest push gate on the branch ran on an older commit: green there proves nothing.
        code, out, _, _ = self.tip(green(
            checks=[checks()], runs=[runs()],
            gates=[gates(actions_run(RERUN, head=OLD), actions_run(head=OLD))]))
        self.assertEqual(code, 2, out)
        self.assertIn(OLD[:12], out)
        self.assertIn("stale", out.lower())
        self.assertNotIn("PASSED", out)

    def test_a_tip_whose_own_run_is_older_than_the_newest_push_run_is_stale(self):
        code, out, _, _ = self.tip(green(
            gates=[gates(actions_run(), actions_run(RERUN, head=OLD))]))
        self.assertEqual(code, 2, out)
        self.assertIn(OLD[:12], out)

    def test_no_check_run_yet_is_not_green(self):
        code, out, _, _ = self.tip(green(checks=[checks()], runs=[runs()], gates=[gates()]))
        self.assertEqual(code, 2, out)
        self.assertNotIn("PASSED", out)

    def test_only_skipped_runs_are_not_green(self):
        code, out, _, _ = self.tip(green(
            checks=[checks(check(conclusion="skipped"),
                           check(SETTINGS, conclusion="skipped", check_id=2))],
            runs=[runs(actions_run(conclusion="skipped"))],
            gates=[gates(actions_run(conclusion="skipped"))]))
        self.assertEqual(code, 2, out)
        self.assertNotIn("PASSED", out)

    def test_a_skipped_gate_job_in_a_successful_run_is_not_green(self):
        # GitHub concludes a workflow run `success` although one of its jobs was skipped.
        code, out, _, _ = self.tip(green(
            checks=[checks(check(conclusion="skipped"), check(SETTINGS, check_id=2))]))
        self.assertEqual(code, 2, out)
        self.assertIn(GATE, out)

    def test_a_successful_run_without_the_gate_job_is_not_green(self):
        code, out, _, _ = self.tip(green(checks=[checks(check(SETTINGS, check_id=2))]))
        self.assertEqual(code, 2, out)
        self.assertIn(GATE, out)

    def test_a_pull_request_run_does_not_stand_in_for_the_push_gate(self):
        code, out, _, _ = self.tip(green(
            checks=[checks(check(run_id=PR_RUN), check(SETTINGS, run_id=PR_RUN, check_id=2))],
            runs=[runs(actions_run(PR_RUN, "pull_request"))], gates=[gates()]))
        self.assertEqual(code, 2, out)
        self.assertIn("push", out)
        self.assertNotIn("PASSED", out)

    def test_a_pull_request_gate_job_does_not_stand_in_for_the_push_gate_job(self):
        # The push run names no gate job of its own; the PR run's job has another key.
        code, out, _, _ = self.tip(green(
            checks=[checks(check(run_id=PR_RUN), check(SETTINGS, check_id=2))],
            runs=[runs(actions_run(), actions_run(PR_RUN, "pull_request"))]))
        self.assertEqual(code, 2, out)

    def skipped_pull_request_run(self, push_conclusion):
        """A tip with a PR whose run the skip condition skipped (#542): both of its jobs, and
        the run, beside a push run with this conclusion."""
        push = actions_run(conclusion=push_conclusion)
        return green(
            checks=[checks(check(conclusion=push_conclusion), check(SETTINGS, check_id=2),
                           check(run_id=PR_RUN, conclusion="skipped", started=LATE, check_id=3),
                           check(SETTINGS, run_id=PR_RUN, conclusion="skipped", started=LATE,
                                 check_id=4))],
            runs=[runs(push, actions_run(PR_RUN, "pull_request", "skipped"))],
            gates=[gates(push)])

    def test_a_skipped_pull_request_run_beside_a_green_push_gate_passes(self):
        code, out, _, _ = self.tip(self.skipped_pull_request_run("success"))
        self.assertEqual(code, 0, out)

    def test_a_skipped_pull_request_run_never_hides_a_red_push_gate(self):
        code, out, _, _ = self.tip(self.skipped_pull_request_run("failure"))
        self.assertEqual(code, 1, out)
        self.assertIn("(push)", out)
        self.assertNotIn("PASSED", out)

    def test_a_gate_job_of_an_older_push_run_does_not_prove_the_newest_one(self):
        code, out, _, _ = self.tip(green(
            checks=[checks(check(run_id=PR_RUN), check(SETTINGS, run_id=RERUN, check_id=2))],
            runs=[runs(actions_run(PR_RUN), actions_run(RERUN))],
            gates=[gates(actions_run(PR_RUN), actions_run(RERUN))]))
        self.assertEqual(code, 2, out)

    def test_a_newer_push_of_the_commit_to_another_branch_hides_no_job_of_this_one(self):
        # A sprint branch cut from dev starts at dev's tip: seen on 794b91f of this repository.
        # Both push runs have one key, and the sprint run is the newer one.
        code, out, _, _ = self.tip(green(
            checks=[checks(check(), check(run_id=RERUN, started=LATE, completed=LATER,
                                          check_id=2))],
            runs=[runs(actions_run(), actions_run(RERUN, branch="feat/sprint-32-next"))]))
        self.assertEqual(code, 0, out)

    def test_a_pending_push_run_is_not_green_whatever_its_jobs_show(self):
        code, out, _, _ = self.tip(green(gates=[gates(actions_run(status="in_progress"))]))
        self.assertEqual(code, 2, out)

    def test_a_skipped_newest_push_run_is_not_green(self):
        code, out, _, _ = self.tip(green(gates=[gates(actions_run(conclusion="skipped"))]))
        self.assertEqual(code, 2, out)

    def test_a_failed_newest_push_run_fails_the_tip_whatever_its_jobs_show(self):
        code, out, _, _ = self.tip(green(gates=[gates(actions_run(conclusion="failure"))]))
        self.assertEqual(code, 1, out)
        self.assertIn(str(PUSH_RUN), out)

    def test_a_newer_run_that_passed_supersedes_the_failed_run_of_its_key(self):
        # #541 identity: (workflow, event, job), and the newest entry wins.
        code, out, _, _ = self.tip(green(
            checks=[checks(check(run_id=PUSH_RUN, conclusion="failure", check_id=1),
                           check(run_id=RERUN, started=LATE, completed=LATER, check_id=2),
                           check(SETTINGS, run_id=RERUN, check_id=3))],
            runs=[runs(actions_run(PUSH_RUN, conclusion="failure"), actions_run(RERUN))],
            gates=[gates(actions_run(RERUN), actions_run(PUSH_RUN, conclusion="failure"))]))
        self.assertEqual(code, 0, out)

    def test_a_skipped_newer_run_never_supersedes_a_failed_entry_of_its_key(self):
        code, out, _, _ = self.tip(green(
            checks=[checks(check(run_id=PUSH_RUN, conclusion="failure", check_id=1),
                           check(run_id=RERUN, conclusion="skipped", started=LATE,
                                 completed=LATER, check_id=2),
                           check(SETTINGS, run_id=RERUN, check_id=3))],
            runs=[runs(actions_run(PUSH_RUN, conclusion="failure"), actions_run(RERUN))],
            gates=[gates(actions_run(RERUN), actions_run(PUSH_RUN, conclusion="failure"))]))
        self.assertEqual(code, 1, out)

    def test_a_skipped_check_beside_a_proven_gate_passes(self):
        code, out, _, _ = self.tip(green(
            checks=[checks(check(), check("optional", conclusion="skipped", check_id=2))]))
        self.assertEqual(code, 0, out)


class RerunTest(TipStatusCase):
    """A GitHub re-run keeps its run id and check suite: only the check run id differs."""

    def attempts(self, first, second, run="success", status="completed"):
        attempt = {"conclusion": second} if status == "completed" else {"status": status}
        return self.tip(green(
            checks=[checks(check(conclusion=first, check_id=1),
                           check(started=LATE, completed=LATER, check_id=2, **attempt),
                           check(SETTINGS, check_id=3))],
            runs=[runs(actions_run(conclusion=run, status=status))],
            gates=[gates(actions_run(conclusion=run, status=status))]))

    def test_a_second_attempt_that_passed_supersedes_the_failed_first(self):
        code, out, _, _ = self.attempts("failure", "success")
        self.assertEqual(code, 0, out)

    def test_a_second_attempt_that_failed_fails_the_tip(self):
        code, out, _, _ = self.attempts("success", "failure", run="failure")
        self.assertEqual(code, 1, out)

    def test_a_skipped_second_attempt_never_supersedes_the_failed_first(self):
        code, out, _, _ = self.attempts("failure", "skipped")
        self.assertEqual(code, 1, out)

    def test_a_skipped_second_attempt_does_not_keep_the_proof_of_the_first(self):
        # The gate job is judged on its newest attempt, not on any attempt that passed.
        code, out, _, _ = self.attempts("success", "skipped")
        self.assertEqual(code, 2, out)
        self.assertIn(GATE, out)

    def test_a_queued_second_attempt_keeps_the_tip_pending(self):
        code, out, _, _ = self.attempts("failure", None, status="queued")
        self.assertEqual(code, 2, out)
        self.assertNotIn("PASSED", out)


class OtherBranchTest(TipStatusCase):
    """A push of the same commit to another branch: each branch's entries are judged."""

    @staticmethod
    def second(run_id, **fields):
        return actions_run(run_id, workflow_id=HYGIENE_ID, name="Second workflow", **fields)

    def tip_with(self, jobs, *entries):
        """The green gate, plus the jobs and the runs of a second workflow on this commit."""
        return self.tip(green(
            checks=[checks(check(), check(SETTINGS, check_id=2), *jobs)],
            runs=[runs(actions_run(), *entries)]))

    @staticmethod
    def job(run_id, check_id, conclusion="success", **fields):
        return check("lint", run_id=run_id, conclusion=conclusion, check_id=check_id, **fields)

    def test_a_newer_green_run_elsewhere_hides_no_failed_job_of_this_branch(self):
        code, out, _, _ = self.tip_with(
            [self.job(OLDER_RUN, 3, "failure"),
             self.job(NEWER_RUN, 4, started=LATE, completed=LATER)],
            self.second(OLDER_RUN, conclusion="failure"),
            self.second(NEWER_RUN, branch=NEXT_BRANCH))
        self.assertEqual(code, 1, out)
        self.assertIn(f"Second workflow / lint (push) in run {OLDER_RUN}", out)

    def test_a_newer_green_run_elsewhere_hides_no_startup_failure_of_this_branch(self):
        code, out, _, _ = self.tip_with(
            [self.job(NEWER_RUN, 4, started=LATE, completed=LATER)],
            self.second(OLDER_RUN, conclusion="startup_failure"),
            self.second(NEWER_RUN, branch=NEXT_BRANCH))
        self.assertEqual(code, 1, out)
        self.assertIn(f"run {OLDER_RUN}", out)

    def test_a_newer_green_run_elsewhere_hides_no_pending_run_of_this_branch(self):
        code, out, _, _ = self.tip_with(
            [self.job(NEWER_RUN, 4, started=LATE, completed=LATER)],
            self.second(OLDER_RUN, status="in_progress"),
            self.second(NEWER_RUN, branch=NEXT_BRANCH))
        self.assertEqual(code, 2, out)
        self.assertIn(f"run {OLDER_RUN}", out)

    def test_a_red_run_elsewhere_blocks_a_green_tip_whichever_is_newer(self):
        # The accepted fail-closed cost (template ADR 0054): another branch is judged, not dropped.
        for here, there in ((OLDER_RUN, NEWER_RUN), (NEWER_RUN, OLDER_RUN)):
            with self.subTest(here=here):
                self.log.write_text("")
                code, out, _, _ = self.tip_with(
                    [self.job(here, 3, started=LATE if here == NEWER_RUN else EARLY,
                              completed=LATER if here == NEWER_RUN else LATE),
                     self.job(there, 4, "failure", started=LATE if there == NEWER_RUN else EARLY,
                              completed=LATER if there == NEWER_RUN else LATE)],
                    self.second(here), self.second(there, conclusion="failure",
                                                   branch=NEXT_BRANCH))
                self.assertEqual(code, 1, out)
                self.assertIn(f"run {there}", out)

    def test_a_pending_run_elsewhere_keeps_a_green_tip_pending(self):
        code, out, _, _ = self.tip_with(
            [self.job(OLDER_RUN, 3)], self.second(OLDER_RUN),
            self.second(NEWER_RUN, status="in_progress", branch=NEXT_BRANCH))
        self.assertEqual(code, 2, out)
        self.assertIn(f"run {NEWER_RUN}", out)

    def test_a_commit_green_on_both_branches_passes(self):
        # The false exit 2 seen on dev: a sprint branch cut from it pushed the same commit.
        code, out, _, _ = self.tip_with(
            [self.job(OLDER_RUN, 3), self.job(NEWER_RUN, 4, started=LATE, completed=LATER)],
            self.second(OLDER_RUN), self.second(NEWER_RUN, branch=NEXT_BRANCH))
        self.assertEqual(code, 0, out)

    def test_a_third_party_check_keeps_its_key(self):
        # No Actions run, so no branch: the newer entry of its check suite still supersedes.
        code, out, _, _ = self.tip_with(
            [self.job(OLDER_RUN, 3, "failure"),
             self.job(OLDER_RUN, 4, started=LATE, completed=LATER)])
        self.assertEqual(code, 0, out)

    def test_only_push_entries_are_split_by_branch(self):
        # A pull_request run's branch is the PR's head: the #541 identity still applies.
        code, out, _, _ = self.tip_with(
            [self.job(OLDER_RUN, 3, "failure"),
             self.job(NEWER_RUN, 4, started=LATE, completed=LATER)],
            self.second(OLDER_RUN, event="pull_request", conclusion="failure", branch="fix/a"),
            self.second(NEWER_RUN, event="pull_request", branch="fix/b"))
        self.assertEqual(code, 0, out)

    def test_a_push_run_without_a_branch_exits_3(self):
        for branch in (None, ""):
            with self.subTest(branch=branch):
                self.log.write_text("")
                code, out, err, _ = self.tip(green(runs=[runs(actions_run(branch=branch))]))
                self.assertEqual(code, 3, out + err)

    def test_a_pull_request_run_needs_no_branch(self):
        code, out, _, _ = self.tip_with(
            [], self.second(OLDER_RUN, event="pull_request", branch=None))
        self.assertEqual(code, 0, out)


class ReplacedCase(TipStatusCase):
    def tip_with(self, *entries, reads=None):
        """The green gate beside these Actions runs, with `reads` as the job lists they return."""
        return self.tip(green(runs=[runs(actions_run(), *entries)], jobs=reads or [jobs()]))

    def job_reads(self):
        return [call["args"] for call in self.calls() if call["kind"] == "jobs"]


class ReplacedRunTest(ReplacedCase):
    """A `cancelled` run with no jobs, outside the Quality Gate, is ignored (template ADR 0056)."""

    def test_a_cancelled_run_with_no_jobs_leaves_a_green_tip_green(self):
        for event in ("create", "pull_request_target"):
            with self.subTest(event=event):
                self.log.write_text("")
                code, out, _, _ = self.tip_with(sync_run(event=event))
                self.assertEqual(code, 0, out)
                self.assertIn("PASSED", out)

    def test_the_ignored_run_is_named_and_the_last_line_stays_the_verdict(self):
        code, out, _, _ = self.tip_with(sync_run())
        self.assertEqual(code, 0, out)
        self.assertIn(f"{SYNC_NAME} (create) run {REPLACED_RUN}", out)
        self.assertTrue(out.splitlines()[-1].startswith("PASSED"), out)

    def test_the_passed_line_carries_the_ignored_runs(self):
        # An Integrator that cites the PASSED line carries the limit: a non-gate run cancelled
        # before any job may mean that workflow never ran on the tip.
        code, out, _, _ = self.tip_with(sync_run(OLDER_RUN),
                                        sync_run(NEWER_RUN, event="pull_request_target"))
        self.assertEqual(code, 0, out)
        last = out.splitlines()[-1]
        self.assertTrue(last.startswith("PASSED"), out)
        self.assertIn("2 runs ignored", last)
        self.assertIn(f"{SYNC_NAME} (create) run {OLDER_RUN}", last)
        self.assertIn(f"{SYNC_NAME} (pull_request_target) run {NEWER_RUN}", last)

    def test_the_passed_line_counts_one_ignored_run_in_the_singular(self):
        code, out, _, _ = self.tip_with(sync_run())
        self.assertEqual(code, 0, out)
        self.assertIn("1 run ignored", out.splitlines()[-1])

    def test_the_passed_line_of_a_tip_with_no_ignored_run_says_nothing_of_it(self):
        code, out, _, _ = self.tip(green())
        self.assertEqual(code, 0, out)
        self.assertNotIn("ignored", out)

    def test_a_cancelled_run_with_a_job_fails_the_tip(self):
        code, out, _, _ = self.tip_with(sync_run(), reads=[jobs(job())])
        self.assertEqual(code, 1, out)
        self.assertIn(f"run {REPLACED_RUN}", out)

    def test_a_cancelled_run_whose_other_job_passed_fails_the_tip(self):
        # Run 41451227657 of this repository: one job succeeded, the next was cancelled.
        code, out, _, _ = self.tip_with(
            sync_run(), reads=[jobs(job(conclusion="success", job_id=1), job(job_id=2))])
        self.assertEqual(code, 1, out)

    def test_the_jobs_read_asks_for_every_attempt_of_that_run(self):
        # The default filter holds the latest attempt only: a re-run replaced in the queue would
        # read as no jobs although its first attempt ran.
        self.tip_with(sync_run())
        (args,) = self.job_reads()
        self.assertIn(f"actions/runs/{REPLACED_RUN}/jobs", args[-1])
        self.assertIn("filter=all", args[-1])
        self.assertIn("--paginate", args)

    def test_the_jobs_read_is_a_read(self):
        self.tip_with(sync_run())
        (args,) = self.job_reads()
        self.assertEqual(args[0], "api")
        for flag in ("-X", "--method", "-f", "-F", "--input"):
            self.assertNotIn(flag, args)

    def test_a_tip_without_a_cancelled_run_reads_no_jobs(self):
        self.assertEqual(self.tip_with(sync_run(conclusion="success"))[0], 0)
        self.assertEqual(self.job_reads(), [])

    def test_every_other_conclusion_with_no_jobs_still_fails_the_tip(self):
        for conclusion in ("startup_failure", "failure", "timed_out", "action_required"):
            with self.subTest(conclusion=conclusion):
                self.log.write_text("")
                code, out, _, _ = self.tip_with(sync_run(conclusion=conclusion))
                self.assertEqual(code, 1, out)
                self.assertEqual(self.job_reads(), [])

    def test_a_waiting_run_is_pending_and_reads_no_jobs(self):
        code, out, _, _ = self.tip_with(sync_run(status="queued"))
        self.assertEqual(code, 2, out)
        self.assertEqual(self.job_reads(), [])

    def test_a_rerun_still_running_is_pending_whatever_its_stale_conclusion(self):
        # A re-run shows the conclusion of its first attempt until it ends: only a completed run
        # can have been replaced, so this one is judged, and it is not done.
        for status in ("queued", "in_progress"):
            with self.subTest(status=status):
                self.log.write_text("")
                rerun = sync_run(status=status)
                rerun["conclusion"] = "cancelled"
                code, out, _, _ = self.tip_with(rerun)
                self.assertEqual(code, 2, out)
                self.assertNotIn("PASSED", out)
                self.assertEqual(self.job_reads(), [])

    def test_a_job_listed_beside_a_count_of_zero_still_fails_the_tip(self):
        # A job in the list proves the run ran, whatever total_count says.
        code, out, _, _ = self.tip_with(sync_run(), reads=[jobs(job(), total=0)])
        self.assertEqual(code, 1, out)
        self.assertIn(f"run {REPLACED_RUN}", out)

    def test_a_replaced_run_hides_no_older_failure_of_its_workflow_and_event(self):
        # judged_entry takes the newest entry that did not pass: left in the group, the replaced
        # run would be judged, ignored, and take this startup_failure with it.
        code, out, _, _ = self.tip_with(sync_run(OLDER_RUN, conclusion="startup_failure"),
                                        sync_run(NEWER_RUN))
        self.assertEqual(code, 1, out)
        self.assertIn(f"run {OLDER_RUN}", out)

    def test_a_replaced_run_hides_no_older_pending_run_of_its_workflow_and_event(self):
        code, out, _, _ = self.tip_with(sync_run(OLDER_RUN, status="in_progress"),
                                        sync_run(NEWER_RUN))
        self.assertEqual(code, 2, out)
        self.assertIn(f"run {OLDER_RUN}", out)

    def test_a_replaced_run_beside_a_passed_run_of_its_workflow_and_event_passes(self):
        code, out, _, _ = self.tip_with(sync_run(OLDER_RUN),
                                        sync_run(NEWER_RUN, conclusion="success"))
        self.assertEqual(code, 0, out)

    def test_each_cancelled_run_is_read_on_its_own(self):
        code, out, _, _ = self.tip_with(
            sync_run(OLDER_RUN), sync_run(NEWER_RUN, event="pull_request_target"),
            reads=[jobs(), jobs(job(NEWER_RUN))])
        self.assertEqual(code, 1, out)
        self.assertIn(f"run {NEWER_RUN}", out)
        self.assertNotIn(f"FAILED: {SYNC_NAME} (create) run {OLDER_RUN}", out)

    def test_a_check_run_of_a_run_with_no_jobs_is_still_judged(self):
        code, out, _, _ = self.tip(green(
            checks=[checks(check(), check(SETTINGS, check_id=2),
                           check("sync", REPLACED_RUN, "cancelled", check_id=3))],
            runs=[runs(actions_run(), sync_run())]))
        self.assertEqual(code, 1, out)
        self.assertIn(f"{SYNC_NAME} / sync (create) in run {REPLACED_RUN}", out)


class ReplacedGateRunTest(ReplacedCase):
    """The Quality Gate is never ignored: known by workflow id, whatever a run is called."""

    @staticmethod
    def gate_run(**fields):
        return actions_run(PR_RUN, "pull_request", "cancelled", **fields)

    def test_a_cancelled_push_gate_never_passes_with_or_without_jobs(self):
        for reads in ([jobs()], [jobs(job(PUSH_RUN, GATE))]):
            with self.subTest(reads=reads):
                self.log.write_text("")
                code, out, _, _ = self.tip(green(
                    runs=[runs(actions_run(conclusion="cancelled"))],
                    gates=[gates(actions_run(conclusion="cancelled"))], jobs=reads))
                self.assertEqual(code, 1, out)
                self.assertEqual(self.job_reads(), [])

    def test_a_cancelled_pull_request_gate_run_is_never_ignored(self):
        for reads in ([jobs()], [jobs(job(PR_RUN, GATE))]):
            with self.subTest(reads=reads):
                self.log.write_text("")
                code, out, _, _ = self.tip_with(self.gate_run(), reads=reads)
                self.assertEqual(code, 1, out)
                self.assertIn(f"run {PR_RUN}", out)
                self.assertEqual(self.job_reads(), [])

    def test_a_cancelled_push_gate_run_of_another_branch_is_never_ignored(self):
        code, out, _, _ = self.tip_with(
            actions_run(RERUN, conclusion="cancelled", branch=NEXT_BRANCH))
        self.assertEqual(code, 1, out)
        self.assertEqual(self.job_reads(), [])

    def test_the_gate_is_known_by_its_workflow_id_not_by_a_display_name(self):
        # `run-name` and a renamed workflow change the name a run carries, never its workflow id.
        code, out, _, _ = self.tip_with(self.gate_run(name=SYNC_NAME))
        self.assertEqual(code, 1, out)
        self.assertEqual(self.job_reads(), [])
        code, out, _, _ = self.tip_with(sync_run(name=CI_NAME))
        self.assertEqual(code, 0, out)

    def test_the_gate_workflow_is_known_from_a_stale_push_run(self):
        code, out, _, _ = self.tip(green(
            runs=[runs(actions_run(), self.gate_run())],
            gates=[gates(actions_run(RERUN, head=OLD), actions_run())]))
        self.assertEqual(code, 1, out)
        self.assertEqual(self.job_reads(), [])

    def test_a_branch_without_a_push_run_ignores_nothing(self):
        # No push run names the gate's workflow id, so any cancelled run could be the gate's.
        code, out, _, _ = self.tip(green(checks=[checks()], runs=[runs(sync_run())],
                                         gates=[gates()]))
        self.assertEqual(code, 1, out)
        self.assertEqual(self.job_reads(), [])


class ReplacedRunReadTest(TipStatusCase):
    """"No jobs" comes from a complete read: anything else refuses, never counts as none."""

    def assert_refused(self, reads, text=""):
        code, out, err, _ = self.tip(green(runs=[runs(actions_run(), sync_run())], jobs=reads),
                                     "--timeout", "60")
        self.assertEqual(code, 3, out + err)
        self.assertNotIn("PASSED", out)
        self.assertIn(text, err)

    def test_a_failed_read_exits_3(self):
        self.assert_refused([None])

    def test_a_failed_read_during_a_later_poll_exits_3(self):
        code, out, err, _ = self.tip(green(
            checks=[checks(check(status="in_progress"), check(SETTINGS, check_id=2)),
                    checks(check(), check(SETTINGS, check_id=2))],
            runs=[runs(actions_run(), sync_run())], jobs=[jobs(), None]), "--timeout", "60")
        self.assertEqual(code, 3, out + err)

    def test_malformed_json_exits_3(self):
        self.assert_refused(["{not json"])

    def test_an_empty_answer_exits_3(self):
        self.assert_refused([""], "job list")

    def test_a_list_shorter_than_its_count_exits_3(self):
        self.assert_refused([jobs(total=1)], "partial")
        self.log.write_text("")
        self.assert_refused([jobs(job(), total=2)], "partial")

    def test_a_repeated_job_does_not_fill_the_count(self):
        self.assert_refused([jobs(job(), job(), total=2)], "partial")

    def test_a_later_page_that_lowers_the_count_keeps_the_largest(self):
        self.assert_refused([jobs(total=1) + jobs(total=0)], "partial")

    def test_a_payload_without_a_count_or_a_list_exits_3(self):
        for payload in ([{"jobs": []}], [{"total_count": 0}], [{"total_count": "0", "jobs": []}],
                        [{"total_count": 0, "jobs": {}}], [[]]):
            with self.subTest(payload=payload):
                self.log.write_text("")
                self.assert_refused([payload])

    def test_a_job_of_another_run_exits_3(self):
        self.assert_refused([jobs(job(PUSH_RUN))], "not a job of run")

    def test_a_job_without_a_run_or_an_id_exits_3(self):
        for key in ("run_id", "id"):
            entry = job()
            del entry[key]
            with self.subTest(key=key):
                self.log.write_text("")
                self.assert_refused([jobs(entry)])

    def test_a_hung_gh_exits_3_within_its_own_bound(self):
        self.assert_hung_gh_ends_within_its_bound(
            green(runs=[runs(actions_run(), sync_run())], jobs=["hang"]))

    def test_jobs_over_two_pages_count_as_one_list(self):
        code, out, _, _ = self.tip(green(
            runs=[runs(actions_run(), sync_run())],
            jobs=[jobs(job(job_id=1), total=2) + jobs(job(job_id=2), total=2)]))
        self.assertEqual(code, 1, out)

    def test_a_head_that_moves_during_the_read_outranks_the_jobs(self):
        code, out, _, _ = self.tip(green(ref=[ref(), ref(NEW)],
                                         runs=[runs(actions_run(), sync_run())]))
        self.assertEqual(code, 2, out)
        self.assertIn("HEAD MOVED", out)


GATE_CHECK = 127648689699  # the id check() gives the gate job
SKIP_OPENING = "Agent policy tests skipped:"
# The two rules of skip_rule() in Gate 1b of ci.yml, as its notice writes them (#1866).
RULE_987 = ("every one of the 3 changed paths matches policy_skip_paths and none is a policy "
            "suite input (#987)")
RULE_1619 = ("none of the 3 changed paths is a governance path or in policy_test_paths, the "
             "default without policy_skip_paths; set it to [] to always run the suite (#1619)")
TIER = ("Test tier: slow, for the change since 23f131c3eada32f482f3fc7c0dc47602f861d0a6 "
        "touches a slow-tier path (.agents/policy/tests/test_agent_merge.py).")


def annotated(*entries, count=None, pages=None):
    """A green tip whose gate job carries these annotations, `count` of them by its output."""
    gate = check(annotations=len(entries) if count is None else count)
    return green(checks=[checks(gate, check(SETTINGS, check_id=2))],
                 annotations=[pages if pages is not None else [list(entries)]])


class SkippedSuiteTest(TipStatusCase):
    """The PASSED line names a policy suite Gate 1b skipped, from the notice annotation it writes
    on the gate job (#1866)."""

    def passed_line(self, scenario):
        code, out, err, _ = self.tip(scenario)
        self.assertEqual(code, 0, out + err)
        last = out.splitlines()[-1]
        self.assertTrue(last.startswith("PASSED"), out)
        return last

    def annotation_reads(self):
        return [call["args"] for call in self.calls() if call["kind"] == "annotations"]

    def test_a_skip_notice_on_the_gate_job_is_named_in_the_passed_line_with_its_rule(self):
        # AC2: either rule; the line still names the run and the exit code stays 0.
        for rule in (RULE_987, RULE_1619):
            with self.subTest(rule=rule[-7:]):
                self.log.write_text("")
                last = self.passed_line(annotated(annotation(TIER),
                                                  annotation(f"{SKIP_OPENING} {rule}.")))
                self.assertIn(f"push gate run {PUSH_RUN}", last)
                self.assertIn("policy suite", last)
                self.assertIn("skipped", last)
                self.assertIn(rule, last)
                self.assertIn("no proof", last)

    def test_a_gate_job_without_the_skip_notice_keeps_the_passed_line(self):
        # AC3 (holds on the base, pinned): no annotation, another notice, or the opening at
        # another level leaves the line as it was.
        expected = (f"PASSED: all 2 checks passed on {HEAD}, the tip of {BRANCH}; push gate run "
                    f"{PUSH_RUN}: https://github.com/ntsrigaud/skills/actions/runs/{PUSH_RUN}.")
        for scenario in (green(), annotated(annotation(TIER)),
                         annotated(annotation(f"{SKIP_OPENING} {RULE_987}.", level="warning")),
                         annotated(annotation(f"Note: {SKIP_OPENING} {RULE_987}."))):
            with self.subTest(scenario=scenario["annotations"]):
                self.log.write_text("")
                self.assertEqual(self.passed_line(scenario), expected)

    def test_the_read_asks_for_the_gate_jobs_annotations_and_is_a_read(self):
        # AC4: every page of the gate job's check run, nothing written.
        self.passed_line(annotated(annotation(TIER)))
        (args,) = self.annotation_reads()
        self.assertIn(f"check-runs/{GATE_CHECK}/annotations", args[-1])
        self.assertIn("--paginate", args)
        self.assertEqual(args[0], "api")
        for flag in ("-X", "--method", "-f", "-F", "--input"):
            self.assertNotIn(flag, args)

    def test_annotations_over_two_pages_count_as_one_list(self):
        last = self.passed_line(annotated(
            count=2, pages=[[annotation(TIER)], [annotation(f"{SKIP_OPENING} {RULE_987}.")]]))
        self.assertIn(RULE_987, last)

    def test_the_read_is_made_once_and_only_when_the_tip_would_pass(self):
        # AC4: a poll that waits reads them once, at the pass; a red or pending tip never.
        pending = checks(check(status="in_progress"), check(SETTINGS, check_id=2))
        scenario = annotated(annotation(TIER))
        scenario["checks"] = [pending, *scenario["checks"]]
        code, out, _, _ = self.tip(scenario, "--timeout", "60")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.annotation_reads()), 1)
        for checks_read, exit_code in ((checks(check(conclusion="failure")), 1), (pending, 2)):
            with self.subTest(exit_code=exit_code):
                self.log.write_text("")
                self.assertEqual(self.tip(green(checks=[checks_read]))[0], exit_code)
                self.assertEqual(self.annotation_reads(), [])

    def assert_refused(self, scenario, text=""):
        code, out, err, _ = self.tip(scenario, "--timeout", "60")
        self.assertEqual(code, 3, out + err)
        self.assertNotIn("PASSED", out)
        self.assertIn(text, err)

    def test_a_failed_or_malformed_read_exits_3(self):
        # AC4: as for the script's other reads.
        for response in (None, "{not json", ""):
            with self.subTest(response=response):
                self.log.write_text("")
                self.assert_refused(green(annotations=[response]))

    def test_a_partial_list_exits_3(self):
        # AC4: fewer annotations than the gate job's output counts.
        self.assert_refused(annotated(annotation(TIER), count=2), "partial")
        self.log.write_text("")
        self.assert_refused(annotated(count=1), "partial")

    def test_a_malformed_entry_or_page_exits_3(self):
        # AC4: an entry without a level or a message, or one that is not text, and a page that
        # is not a list.
        broken = []
        for key in ("annotation_level", "message"):
            for value in (None, 3, ""):
                entry = annotation(TIER)
                entry[key] = value
                broken.append([[entry]])
            entry = annotation(TIER)
            del entry[key]
            broken.append([[entry]])
        broken += [[["text"]], [{"annotations": []}]]
        for pages in broken:
            with self.subTest(pages=pages):
                self.log.write_text("")
                self.assert_refused(annotated(count=len(pages[0]) if isinstance(
                    pages[0], list) else 0, pages=pages))

    def test_a_gate_job_without_an_annotation_count_exits_3(self):
        # AC4: the count the read is held to comes from the gate job's own output.
        for output in (None, {}, {"annotations_count": "0"}):
            with self.subTest(output=output):
                gate = check()
                if output is None:
                    del gate["output"]
                else:
                    gate["output"] = output
                self.log.write_text("")
                self.assert_refused(green(checks=[checks(gate, check(SETTINGS, check_id=2))]))

    def test_a_hung_read_exits_3_within_its_own_bound(self):
        self.assert_hung_gh_ends_within_its_bound(green(annotations=["hang"]))

    def test_the_module_docstring_names_the_read(self):
        # AC4, and a gate that ran an older ci.yml without the notice reads as AC3.
        doc = " ".join(load_helper().__doc__.split())
        self.assertIn("annotations", doc)
        self.assertIn(SKIP_OPENING, doc)
        self.assertIn("older ci.yml", doc)


class ReadRefusalTest(TipStatusCase):
    def assert_refused(self, overrides, text=""):
        code, out, err, _ = self.tip(green(**overrides), "--timeout", "60")
        self.assertEqual(code, 3, out + err)
        self.assertNotIn("PASSED", out)
        self.assertIn(text, err)

    def test_a_failed_read_of_any_endpoint_exits_3(self):
        for kind in ("ref", "checks", "runs", "statuses", "gates"):
            with self.subTest(kind=kind):
                self.log.write_text("")
                self.assert_refused({kind: [None]})

    def test_a_failed_read_during_a_later_poll_exits_3(self):
        pending = checks(check(status="in_progress"))
        code, _, err, _ = self.tip(green(checks=[pending, None]), "--timeout", "60")
        self.assertEqual(code, 3, err)

    def test_malformed_json_from_any_endpoint_exits_3(self):
        for kind in ("ref", "checks", "runs", "statuses", "gates"):
            with self.subTest(kind=kind):
                self.log.write_text("")
                self.assert_refused({kind: ["{not json"]})

    def test_a_partial_check_run_list_exits_3(self):
        self.assert_refused({"checks": [checks(check(), total=2)]}, "partial")

    def test_a_partial_run_list_exits_3(self):
        self.assert_refused({"runs": [runs(actions_run(), total=2)]}, "partial")

    def test_a_partial_status_list_exits_3(self):
        self.assert_refused({"statuses": [statuses(("ci/x", "success"), total=2)]}, "partial")

    def test_a_partial_push_run_list_exits_3(self):
        self.assert_refused({"gates": [gates(total=3)]}, "partial")

    def test_a_ref_that_is_not_the_branch_commit_exits_3(self):
        for payload in (ref(kind="tag"), ref(branch="feat/other"), ref(sha="short"),
                        {"ref": f"refs/heads/{BRANCH}"}, []):
            with self.subTest(payload=payload):
                self.log.write_text("")
                self.assert_refused({"ref": [payload]})

    def test_a_check_run_of_another_commit_exits_3(self):
        self.assert_refused({"checks": [checks(check(head=OLD))]})

    def test_a_check_run_without_a_status_exits_3(self):
        entry = check()
        del entry["status"]
        self.assert_refused({"checks": [checks(entry)]})

    def test_a_completed_check_run_without_a_conclusion_exits_3(self):
        entry = check()
        entry["conclusion"] = None
        self.assert_refused({"checks": [checks(entry)]})

    def test_a_run_of_another_commit_exits_3(self):
        self.assert_refused({"runs": [runs(actions_run(head=OLD))]})

    def test_a_run_without_a_status_exits_3(self):
        entry = actions_run()
        del entry["status"]
        self.assert_refused({"runs": [runs(entry)]})

    def test_a_push_list_holding_another_event_or_branch_exits_3(self):
        for entry in (actions_run(event="pull_request"), actions_run(branch="dev")):
            with self.subTest(entry=entry["event"] + entry["head_branch"]):
                self.log.write_text("")
                self.assert_refused({"gates": [gates(entry)]})

    def test_a_push_run_without_a_field_exits_3(self):
        for key in ("id", "head_sha", "status", "conclusion", "workflow_id", "check_suite_id"):
            entry = actions_run()
            del entry[key]
            with self.subTest(key=key):
                self.log.write_text("")
                self.assert_refused({"gates": [gates(entry)]})

    def test_a_status_without_a_context_or_with_an_unknown_state_exits_3(self):
        for entry in (("", "success"), ("ci/x", "green"), ("ci/x", None)):
            with self.subTest(entry=entry):
                self.log.write_text("")
                self.assert_refused({"statuses": [statuses(entry)]})

    def test_a_repeated_status_context_exits_3(self):
        # The combined status holds one entry per context, whatever was written to it: read
        # live on a350b0d of kubernetes/kubernetes, 4 writes to 2 contexts, 2 entries.
        last_wins = statuses(("ci/x", "failure"), ("ci/x", "success"), total=1)
        two_pages = statuses(("ci/x", "failure"), total=2) + statuses(("ci/x", "success"), total=2)
        for payload in (last_wins, two_pages):
            with self.subTest(payload=payload):
                self.log.write_text("")
                self.assert_refused({"statuses": [payload]}, "ci/x")

    def test_two_status_contexts_are_not_a_repeat(self):
        code, out, _, _ = self.tip(green(
            statuses=[statuses(("ci/x", "success"), ("ci/y", "success"))]))
        self.assertEqual(code, 0, out)

    def test_a_hung_gh_exits_3_within_its_own_bound(self):
        self.assert_hung_gh_ends_within_its_bound(green(checks=["hang"]))


class HeadMovedTest(TipStatusCase):
    def test_a_head_that_moves_during_one_read_exits_2_with_both_heads(self):
        code, out, _, _ = self.tip(green(ref=[ref(), ref(NEW)]))
        self.assertEqual(code, 2, out)
        self.assertIn("HEAD MOVED", out)
        self.assertIn(HEAD, out)
        self.assertIn(NEW, out)
        self.assertNotIn("PASSED", out)

    def test_a_moved_head_outranks_a_failure_read_on_the_old_one(self):
        code, out, _, _ = self.tip(green(
            ref=[ref(), ref(NEW)], checks=[checks(check(conclusion="failure"))]))
        self.assertEqual(code, 2, out)
        self.assertIn("HEAD MOVED", out)

    def test_a_head_that_moves_between_polls_exits_2(self):
        code, out, _, _ = self.tip(green(
            ref=[ref(), ref(), ref(NEW)],
            checks=[checks(check(status="in_progress"))]), "--timeout", "60")
        self.assertEqual(code, 2, out)
        self.assertIn("HEAD MOVED", out)
        self.assertIn(NEW, out)


class WaitTest(TipStatusCase):
    def test_without_a_timeout_it_reads_once(self):
        code, out, _, fake = self.tip(green(checks=[checks()], runs=[runs()], gates=[gates()]))
        self.assertEqual(code, 2, out)
        self.assertEqual(fake.sleeps, [])

    def test_it_polls_until_the_new_tip_gate_passes(self):
        pending = checks(check(status="in_progress"))
        done = checks(check(), check(SETTINGS, check_id=2))
        code, out, _, fake = self.tip(green(
            checks=[checks(), pending, done],
            gates=[gates(actions_run(RERUN, head=OLD)),
                   gates(actions_run(status="in_progress"), actions_run(RERUN - 1, head=OLD)),
                   gates(actions_run())],
            runs=[runs(), runs(actions_run(status="in_progress")), runs(actions_run())]),
            "--timeout", "60")
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.sleeps, [20, 20])

    def test_a_failure_during_the_wait_ends_it_at_once(self):
        code, out, _, fake = self.tip(green(
            checks=[checks(check(status="in_progress")), checks(check(conclusion="failure"))]),
            "--timeout", "60")
        self.assertEqual(code, 1, out)
        self.assertEqual(fake.sleeps, [20])

    def test_the_wait_ends_at_its_timeout_with_exit_2(self):
        code, out, _, fake = self.tip(green(checks=[checks(check(status="in_progress"))]),
                                      "--timeout", "50", "--interval", "20")
        self.assertEqual(code, 2, out)
        self.assertEqual(fake.sleeps, [20, 30])  # nothing changed: the wait grew by half
        self.assertIn("PENDING", out)


class AdaptivePollTest(TipStatusCase):
    """#1620 AC3: 20 s, half again per poll that changed nothing up to 120 s, +-20% jitter, and
    20 s again on any change."""

    PENDING = checks(check(status="in_progress"), check(SETTINGS, check_id=2))
    QUEUED = checks(check(status="queued"), check(SETTINGS, check_id=2, status="in_progress"))

    def test_an_unchanged_poll_grows_the_wait_by_half_up_to_120_s(self):
        code, _, _, fake = self.tip(green(checks=[self.PENDING]), "--timeout", "570")
        self.assertEqual(code, 2)
        self.assertEqual(fake.sleeps[:6], [20, 30, 45, 67.5, 101.25, 120])
        self.assertEqual(sum(fake.sleeps), 570)

    def test_a_change_returns_the_wait_to_20_s(self):
        code, _, _, fake = self.tip(green(checks=[self.QUEUED, self.QUEUED, self.PENDING,
                                                  self.PENDING, checks(check(), check(
                                                      SETTINGS, check_id=2))]),
                                    "--timeout", "570")
        self.assertEqual(code, 0)
        self.assertEqual(fake.sleeps, [20, 30, 20, 30])

    def test_the_wait_carries_20_percent_of_jitter(self):
        for rand, first in ((0.0, 16), (1.0, 24)):
            with self.subTest(rand=rand):
                self.log.write_text("")
                _, _, _, fake = self.tip(green(checks=[self.PENDING, checks(
                    check(), check(SETTINGS, check_id=2))]), "--timeout", "60", rand=rand)
                self.assertEqual(fake.sleeps, [first])


class HelperTest(TipStatusCase):
    """#1620 AC1, AC2 and AC4: every read goes through scripts/lib/commands.py."""

    def test_every_read_runs_through_the_helper(self):
        self.assertEqual(self.tip(green())[0], 0)
        self.assertNotIn("subprocess", HELPER.read_text(encoding="utf-8"))
        for call in self.calls():  # a REST read runs with the helper's --include
            self.assertEqual(call["args"][:2], ["api", "--include"])

    def test_the_second_read_of_the_ref_in_a_poll_sends_its_etag(self):
        code, out, err, _ = self.tip(green(ref=[dict(ref(), etag='W/"r1"')]))
        self.assertEqual(code, 0, out + err)
        reads = [call["args"] for call in self.calls() if call["kind"] == "ref"]
        self.assertEqual(len(reads), 2)
        self.assertNotIn("-H", reads[0])
        self.assertEqual(reads[1][2:4], ["-H", 'If-None-Match: W/"r1"'])

    def test_a_limit_within_the_timeout_is_waited_out(self):
        code, out, _, fake = self.tip(green(ref=["rate limited", ref()]), "--timeout", "60")
        self.assertEqual(code, 0, out)
        self.assertEqual(fake.sleeps, [45])  # Retry-After

    def test_a_limit_past_the_timeout_exits_4_naming_the_wait(self):
        for args in ((), ("--timeout", "30")):
            with self.subTest(args=args):
                self.log.write_text("")
                code, out, err, fake = self.tip(green(ref=["rate limited"]), *args)
                self.assertEqual(code, 4, out + err)
                self.assertEqual(out.splitlines()[-1], "RATE LIMITED: retry after 45 s")
                self.assertEqual(fake.sleeps, [])
                self.assertNotIn("Error", err)


class UsageTest(TipStatusCase):
    def test_the_bounds_are_those_of_pr_wait(self):
        helper = load_helper()
        self.assertEqual(helper.pr_wait.MAX_TIMEOUT, 570)
        for args in (["--timeout", "571"], ["--timeout", "x"], ["--interval", "9"]):
            with self.subTest(args=args):
                code, _, err, _ = self.tip(green(), *args)
                self.assertEqual(code, 3, err)
        self.assertEqual(self.calls(), [])

    def test_a_branch_that_cannot_be_a_ref_exits_3_before_any_read(self):
        for branch in ("", "-x", "--help-me", "a b", "a..b", "a?b", "a{b}", "/a", "a/", "a//b"):
            with self.subTest(branch=branch):
                code, _, err, _ = self.tip(green(), branch=branch)
                self.assertEqual(code, 3, err)
        self.assertEqual(self.calls(), [])

    def test_a_missing_branch_argument_exits_3(self):
        helper, err = load_helper(), io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(helper.main([]), 3)


class FakeGhTest(TipStatusCase):
    """The fake `gh` runs on this interpreter: a `python3` found on PATH can be a version
    manager's shim that takes most of a second to start, so a test making hundreds of calls ran
    for minutes on macOS (#727)."""

    def test_the_fake_gh_never_runs_the_python3_found_on_path(self):
        shadow = self.tmp / "shadow"
        shadow.mkdir()
        (shadow / "python3").write_text("#!/bin/sh\nexit 97\n")
        (shadow / "python3").chmod(0o755)
        self.env["PATH"] = f"{self.tmp / 'bin'}{os.pathsep}{shadow}{os.pathsep}" \
                           f"{os.environ['PATH']}"
        code, out, err, _ = self.tip(green())
        self.assertEqual(code, 0, out + err)


class SharedCodeTest(unittest.TestCase):
    def test_the_reads_and_the_identity_come_from_the_merge_helper_not_its_verdict(self):
        text = HELPER.read_text(encoding="utf-8")
        for name in ("head_check_runs", "head_runs", "latest_per_check", "judged_entry"):
            self.assertIn(f"agent_merge.{name}", text)
        self.assertNotIn("agent_merge.check_tip", text)
        self.assertNotIn("agent_merge.check_runs", text)

    def test_the_gate_job_is_the_job_name_in_the_quality_gate_workflow(self):
        helper = load_helper()
        workflow = REPO_ROOT / ".github" / "workflows" / helper.agent_merge.CI_WORKFLOW
        match = re.search(r"^  quality-gate:\n    name: (.+)$",
                          workflow.read_text(encoding="utf-8"), re.MULTILINE)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), helper.GATE_JOB)


if __name__ == "__main__":
    unittest.main()
