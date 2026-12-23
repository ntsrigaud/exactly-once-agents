"""Tests for scripts/lib/commands.py, the one `gh` helper of the CI watchers (#1620, #967, #1491).

A fake `run` stands in for `subprocess.run` and serves one scripted answer per call, and the
clock, the wall clock, the sleep, and the jitter are injected, so no test waits or reaches GitHub.
The header blocks copy the shape gh 2.99 prints for `gh api --include`: the status line ends in
`\\n`, each header and the blank line after them in `\\r\\n`, and a page's body follows.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_commands.py' -v
"""
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from lib import commands  # noqa: E402

REF = "repos/{owner}/{repo}/git/ref/heads/main"
BODY = '{"ref":"refs/heads/main","object":{"sha":"' + "a" * 40 + '"}}'
WALL = 1_797_919_000


def block(status, body="", **headers):
    """One page of `gh api --include` output: the status line, the headers, a blank line."""
    reason = {200: "OK", 304: "Not Modified", 403: "Forbidden", 429: "Too Many Requests"}
    lines = "".join(f"{name.replace('_', '-')}: {value}\r\n" for name, value in headers.items())
    return f"HTTP/2.0 {status} {reason[status]}\n{lines}\r\n{body}"


class FakeRun:
    """`subprocess.run` with one scripted (exit code, stdout, stderr) per call; the last repeats."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        code, out, err = self.answers[min(len(self.calls), len(self.answers)) - 1]
        if code == "hang":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, code, out, err)


class FakeTime:
    """A monotonic clock and a wall clock that move only when the helper sleeps."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def clock(self):
        return self.now

    def wall(self):
        return WALL + self.now - 1000.0

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def session(run, timeout=None, rand=0.0):
    """A helper whose deadline is `timeout` seconds away (None: no deadline)."""
    fake = FakeTime()
    deadline = None if timeout is None else fake.clock() + timeout
    gh = commands.Gh(deadline=deadline, clock=fake.clock, sleep=fake.sleep, now=fake.wall,
                     rand=lambda: rand, run=run)
    return gh, fake


PRIMARY = block(403, '{"message":"API rate limit exceeded for user ID 1."}',
                X_Ratelimit_Remaining=0, X_Ratelimit_Reset=WALL + 30)
PRIMARY_ERR = "gh: API rate limit exceeded for user ID 1. (HTTP 403)"
SECONDARY = block(403, '{"message":"You have exceeded a secondary rate limit."}',
                  X_Ratelimit_Remaining=4000, X_Ratelimit_Reset=WALL + 3000)
SECONDARY_ERR = "gh: You have exceeded a secondary rate limit. (HTTP 403)"
GRAPHQL_ERR = "GraphQL: API rate limit exceeded for user ID 1."


class RateLimitTest(unittest.TestCase):
    """AC1: a rate limit waits within the caller's deadline, then raises RateLimited."""

    def test_a_primary_limit_waits_until_the_reset(self):
        run = FakeRun((1, PRIMARY, PRIMARY_ERR), (0, block(200, BODY), ""))
        gh, fake = session(run, timeout=170)
        self.assertEqual(gh("api", REF), BODY)
        self.assertEqual(fake.sleeps, [30])
        self.assertEqual(len(run.calls), 2)

    def test_a_429_with_retry_after_waits_that_long_over_the_reset(self):
        limited = block(429, "", Retry_After=7, X_Ratelimit_Remaining=0,
                        X_Ratelimit_Reset=WALL + 30)
        run = FakeRun((1, limited, "gh: HTTP 429"), (0, block(200, BODY), ""))
        gh, fake = session(run, timeout=170)
        self.assertEqual(gh("api", REF), BODY)
        self.assertEqual(fake.sleeps, [7])

    def test_a_secondary_limit_backs_off_from_60_s_doubling_with_jitter(self):
        run = FakeRun((1, SECONDARY, SECONDARY_ERR), (1, SECONDARY, SECONDARY_ERR),
                      (0, block(200, BODY), ""))
        gh, fake = session(run, timeout=570)
        self.assertEqual(gh("api", REF), BODY)
        self.assertEqual(fake.sleeps, [60, 120])
        run = FakeRun((1, SECONDARY, SECONDARY_ERR), (0, block(200, BODY), ""))
        gh, fake = session(run, timeout=570, rand=1.0)
        gh("api", REF)
        self.assertEqual(fake.sleeps, [72])  # 60 s plus at most 20%: never under a minute

    def test_a_limit_named_only_on_stderr_backs_off(self):
        # `gh pr view` reads GraphQL: no header block, only gh's message.
        for err in (GRAPHQL_ERR, PRIMARY_ERR, SECONDARY_ERR):
            with self.subTest(err=err):
                run = FakeRun((1, "", err), (0, '{"number": 12}', ""))
                gh, fake = session(run, timeout=170)
                self.assertEqual(gh("pr", "view", "12", "--json", "number"), '{"number": 12}')
                self.assertEqual(fake.sleeps, [60])

    def test_a_wait_past_the_deadline_raises_rate_limited_naming_the_wait(self):
        run = FakeRun((1, PRIMARY, PRIMARY_ERR))
        gh, fake = session(run, timeout=20)
        with self.assertRaises(commands.RateLimited) as raised:
            gh("api", REF)
        self.assertEqual(raised.exception.retry_after, 30)
        self.assertEqual(str(raised.exception), "RATE LIMITED: retry after 30 s")
        self.assertEqual(fake.sleeps, [])
        self.assertEqual(len(run.calls), 1)

    def test_a_backoff_past_the_deadline_names_the_backoff(self):
        run = FakeRun((1, "", GRAPHQL_ERR))
        gh, fake = session(run, timeout=100)
        with self.assertRaises(commands.RateLimited) as raised:
            gh("pr", "view", "12", "--json", "number")
        self.assertEqual(raised.exception.retry_after, 120)
        self.assertEqual(fake.sleeps, [60])

    def test_without_a_deadline_a_limit_raises_at_once(self):
        gh, fake = session(FakeRun((1, PRIMARY, PRIMARY_ERR)))
        with self.assertRaises(commands.RateLimited):
            gh("api", REF)
        self.assertEqual(fake.sleeps, [])

    def test_rate_limited_is_a_gh_error_for_callers_that_know_only_that(self):
        # scripts/sprint_integrate.py catches pr_wait.GhError: a limit stays an error there.
        self.assertTrue(issubclass(commands.RateLimited, commands.GhError))

    def test_another_403_is_a_gh_error_and_is_not_retried(self):
        denied = block(403, '{"message":"Resource not accessible by integration"}',
                       X_Ratelimit_Remaining=4000)
        for out, err in ((denied, "gh: Resource not accessible by integration (HTTP 403)"),
                         ("", "gh: Resource not accessible by integration (HTTP 403)")):
            with self.subTest(out=out):
                run = FakeRun((1, out, err))
                gh, fake = session(run, timeout=170)
                with self.assertRaises(commands.GhError) as raised:
                    gh("api", REF)
                self.assertNotIsInstance(raised.exception, commands.RateLimited)
                self.assertIn("Resource not accessible", str(raised.exception))
                self.assertEqual(fake.sleeps, [])
                self.assertEqual(len(run.calls), 1)

    def test_a_success_with_no_requests_left_is_returned(self):
        run = FakeRun((0, block(200, BODY, X_Ratelimit_Remaining=0, X_Ratelimit_Reset=WALL), ""))
        gh, fake = session(run, timeout=170)
        self.assertEqual(gh("api", REF), BODY)
        self.assertEqual(fake.sleeps, [])

    def test_each_call_is_bounded_and_a_hung_call_is_a_gh_error(self):
        run = FakeRun(("hang", "", ""))
        gh, _ = session(run, timeout=170)
        with self.assertRaises(commands.GhError) as raised:
            gh("api", "user", timeout=60)
        self.assertEqual(str(raised.exception), "`gh api user` timed out after 60 s")
        self.assertEqual(run.calls[0][1]["timeout"], 60)
        self.assertNotIsInstance(raised.exception, commands.RateLimited)


class ConditionalRequestTest(unittest.TestCase):
    """AC2: a repeated REST GET sends the stored ETag and reuses the stored body on a 304."""

    ETAG = 'W/"2b6c1f4121048c3ce4f125d84d6cb171"'

    def test_the_second_read_sends_the_etag_and_a_304_reuses_the_body(self):
        run = FakeRun((0, block(200, BODY, Etag=self.ETAG), ""),
                      (1, block(304, "", Etag=self.ETAG), "gh: HTTP 304"))
        gh, _ = session(run, timeout=170)
        self.assertEqual(gh("api", REF), BODY)
        self.assertEqual(gh("api", REF), BODY)
        self.assertEqual(run.calls[0][0], ["gh", "api", "--include", REF])
        self.assertEqual(run.calls[1][0], ["gh", "api", "--include", "-H",
                                           f"If-None-Match: {self.ETAG}", REF])

    def test_a_new_body_replaces_the_stored_one_and_its_etag(self):
        newer = BODY.replace("a" * 40, "b" * 40)
        run = FakeRun((0, block(200, BODY, Etag=self.ETAG), ""),
                      (0, block(200, newer, Etag='"new"'), ""),
                      (1, block(304, "", Etag='"new"'), "gh: HTTP 304"))
        gh, _ = session(run, timeout=170)
        self.assertEqual([gh("api", REF) for _ in range(3)], [BODY, newer, newer])
        self.assertEqual(run.calls[2][0][3:5], ["-H", 'If-None-Match: "new"'])

    def test_the_etag_is_kept_per_call(self):
        run = FakeRun((0, block(200, BODY, Etag=self.ETAG), ""))
        gh, _ = session(run, timeout=170)
        gh("api", REF)
        gh("api", REF, "--jq", ".object.sha")
        self.assertNotIn("-H", run.calls[1][0])

    def test_only_a_rest_get_is_conditional(self):
        for args in (("pr", "view", "12", "--json", "number"),
                     ("api", "graphql", "-f", "query={viewer{login}}"),
                     ("api", "-X", "POST", "repos/{owner}/{repo}/issues/1/comments"),
                     ("api", "--method", "PATCH", "repos/{owner}/{repo}/pulls/1"),
                     ("api", "repos/{owner}/{repo}/issues/1/labels", "-f", "labels[]=x")):
            with self.subTest(args=args):
                run = FakeRun((0, "{}", ""))
                gh, _ = session(run, timeout=170)
                self.assertEqual(gh(*args), "{}")
                self.assertEqual(gh(*args), "{}")
                self.assertEqual([call[0] for call in run.calls], [["gh", *args]] * 2)

    def test_without_etags_a_rest_get_runs_as_given_and_still_meets_a_limit(self):
        # A script that imports pr_wait (sprint_integrate.py) keeps its plain calls (#967).
        run = FakeRun((1, "", PRIMARY_ERR), (0, BODY, ""), (0, BODY, ""))
        fake = FakeTime()
        gh = commands.Gh(deadline=fake.clock() + 170, clock=fake.clock, sleep=fake.sleep,
                         now=fake.wall, rand=lambda: 0.0, run=run, etags=False)
        self.assertEqual([gh("api", REF), gh("api", REF)], [BODY, BODY])
        self.assertEqual([call[0] for call in run.calls], [["gh", "api", REF]] * 3)
        self.assertEqual(fake.sleeps, [60])

    def test_every_page_of_a_paginated_read_is_returned_and_a_multi_page_read_sends_no_etag(self):
        first = block(200, '{"total_count":2,"workflow_runs":[1]}', Etag='"p1"',
                      Link='<https://api.github.com/x?page=2>; rel="next"')
        second = block(200, '{"total_count":2,"workflow_runs":[2]}', Etag='"p2"')
        run = FakeRun((0, f"{first}\n{second}", ""))
        gh, _ = session(run, timeout=170)
        args = ("api", "--paginate", "repos/{owner}/{repo}/actions/runs?per_page=1")
        pages = gh(*args)
        self.assertEqual(pages.split(), ['{"total_count":2,"workflow_runs":[1]}',
                                         '{"total_count":2,"workflow_runs":[2]}'])
        gh(*args)
        self.assertEqual(run.calls[1][0], ["gh", "api", "--include", *args[1:]])

    def test_a_one_page_paginated_read_is_conditional(self):
        run = FakeRun((0, block(200, BODY, Etag=self.ETAG), ""),
                      (1, block(304, "", Etag=self.ETAG), "gh: HTTP 304"))
        gh, _ = session(run, timeout=170)
        args = ("api", "--paginate", "repos/{owner}/{repo}/commits/x/check-runs?per_page=100")
        self.assertEqual([gh(*args), gh(*args)], [BODY, BODY])
        self.assertIn(f"If-None-Match: {self.ETAG}", run.calls[1][0])

    def test_a_304_without_a_stored_body_is_a_gh_error(self):
        run = FakeRun((1, block(304, ""), "gh: HTTP 304"))
        gh, _ = session(run, timeout=170)
        with self.assertRaises(commands.GhError):
            gh("api", REF)

    def test_output_without_a_header_block_is_the_body(self):
        # A fake gh, or one that prints no headers: nothing is stored, the body is returned.
        run = FakeRun((0, BODY, ""))
        gh, _ = session(run, timeout=170)
        self.assertEqual([gh("api", REF), gh("api", REF)], [BODY, BODY])
        self.assertNotIn("-H", run.calls[1][0])


class PollIntervalTest(unittest.TestCase):
    """AC3: 20 s, half again per poll without change up to 120 s, +-20% jitter, 20 s on change."""

    def test_it_grows_by_half_up_to_120_and_returns_to_20_on_a_change(self):
        interval = commands.PollInterval(rand=lambda: 0.5)
        waits = [interval.after("pending") for _ in range(7)]
        self.assertEqual(waits, [20, 30, 45, 67.5, 101.25, 120, 120])
        self.assertEqual(interval.after("one passed"), 20)
        self.assertEqual(interval.after("one passed"), 30)

    def test_the_jitter_is_20_percent_either_way(self):
        self.assertEqual(commands.PollInterval(rand=lambda: 0.0).after("x"), 16)
        self.assertEqual(commands.PollInterval(rand=lambda: 1.0).after("x"), 24)

    def test_a_start_above_the_cap_does_not_grow(self):
        interval = commands.PollInterval(start=600, rand=lambda: 0.5)
        self.assertEqual([interval.after("x") for _ in range(3)], [600, 600, 600])


if __name__ == "__main__":
    unittest.main()
