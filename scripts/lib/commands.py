"""Run `gh` for the scripts: one helper that waits out GitHub's rate limits (#1620, #967, #1491).

Several agents polling CI share one login's 5,000 requests an hour. When that runs out, every
call fails until the hour resets, so a watcher that reads the failure as a `gh` error stops the
agent waiting on it. `Gh` is the one way the CI watchers (`scripts/pr_wait.py`,
`scripts/tip_status.py`, `scripts/agent_watch.py`) call `gh`:

    gh = Gh(deadline=clock() + timeout, clock=clock, sleep=sleep)
    text = gh("pr", "view", "12", "--json", "headRefOid")

It returns the call's standard output and raises `GhError` naming the call when it fails or
runs past its `timeout` (GH_TIMEOUT seconds by default).

**Rate limits.** A call meets the primary limit when GitHub answers 403 or 429 with
`x-ratelimit-remaining: 0`, and a secondary limit when it answers 403 or 429 naming a rate limit;
a call whose output carries no headers (`gh pr view`, GraphQL) meets one when gh's message names a
rate limit. The helper then waits for `Retry-After` seconds, else until `x-ratelimit-reset` (on
the primary limit, whose reset it is), else
for an exponential backoff from BACKOFF_START seconds, doubling on each limit in a row, plus up to
JITTER of itself, so it never retries within a minute (GitHub's advice for a secondary limit).
It waits only when the wait ends within the caller's deadline; otherwise, and always without a
deadline, it raises `RateLimited`, whose text is the line a script prints before it exits 4:
`RATE LIMITED: retry after <n> s`. `RateLimited` is a `GhError`, so a caller that knows only
`GhError` still stops on it as an error.

**Conditional requests** (`Gh(etags=True)`, the default; `etags=False` runs each call as given).
A REST `GET` (`gh api` with no method, field, or input option) runs with
`--include`, so the helper reads the status and the headers of each page. When a read of one page
answers 200 with an `ETag`, the helper stores the ETag and the body under the call's arguments,
and the next identical call of this `Gh` sends `If-None-Match` with it: a 304 (gh exits 1 on it)
returns the stored body, and GitHub does not count it against the primary limit. A read of more
than one page stores nothing, since an unchanged first page says nothing of the next ones.
Output without a header block (a test's fake `gh`) is returned as the body.

`PollInterval` is the watchers' wait between two polls: POLL_START seconds after the first poll
and after any change, half again after each poll that changed nothing, up to POLL_MAX, with
POLL_JITTER either way so agents started together do not poll together.
"""
import random
import re
import subprocess
import time

GH_TIMEOUT = 60
BACKOFF_START = 60  # seconds before the first retry when GitHub names no wait
JITTER = 0.2  # a backoff waits up to this much longer, so waiting agents spread out
POLL_START, POLL_MAX, POLL_GROWTH, POLL_JITTER = 20, 120, 1.5, 0.2
LIMIT_STATUSES = {403, 429}
NAMES_A_LIMIT = re.compile(r"rate limit", re.IGNORECASE)
STATUS_LINE = re.compile(r"HTTP/\d(?:\.\d)? (\d{3})[^\n]*\n")
NEXT_STATUS = re.compile(r"^HTTP/\d(?:\.\d)? \d{3} ", re.MULTILINE)
# Options after which `gh api` sends a request other than a plain GET, or already shows headers.
NOT_A_GET = re.compile(r"^(-X|--method|-f|-F|--field|--raw-field|--input|-i|--include|--slurp)"
                       r"(=.*)?$|^-[XfF].+$")


class GhError(Exception):
    """GitHub could not be read."""


class RateLimited(GhError):
    """A rate limit whose wait does not end within the caller's deadline."""

    def __init__(self, retry_after):
        self.retry_after = max(1, int(-(-retry_after // 1)))  # whole seconds, rounded up
        super().__init__(f"RATE LIMITED: retry after {self.retry_after} s")


class _Limit(Exception):
    """One answer that met a rate limit: `wait` is GitHub's wait in seconds, or None."""

    def __init__(self, wait):
        super().__init__(wait)
        self.wait = wait


def rest_get(args):
    """Whether `gh <args>` is a REST GET: `gh api` on a path with no option that sends another
    method or a body (GraphQL included), and not already showing headers."""
    if not args or args[0] != "api" or "graphql" in args[1:]:
        return False
    return not any(NOT_A_GET.match(arg) for arg in args[1:])


def pages_of(text):
    """The pages of `gh api --include` output as (status, headers, body), headers by lower-case
    name; [(None, {}, text)] when the output holds no header block."""
    match = STATUS_LINE.match(text)
    if not match:
        return [(None, {}, text)]
    pages = []
    while match:
        status, headers, index = int(match.group(1)), {}, match.end()
        while index < len(text):
            end = text.find("\n", index)
            end = len(text) if end < 0 else end
            line, index = text[index:end].rstrip("\r"), end + 1
            if not line:
                break
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        following = NEXT_STATUS.search(text, index)
        stop = following.start() if following else len(text)
        pages.append((status, headers, text[index:stop]))
        match = STATUS_LINE.match(text, stop) if following else None
    return pages


class Gh:
    """`gh` with rate-limit waits within `deadline` (a `clock` time; None: never wait) and, with
    `etags`, conditional REST GETs (without, each call runs as given and a limit is read from
    gh's message alone). `now` is the wall clock `x-ratelimit-reset` is read on, `rand` the
    jitter's source, `run` the call (subprocess.run when None)."""

    def __init__(self, deadline=None, clock=time.monotonic, sleep=time.sleep, now=time.time,
                 rand=random.random, run=None, etags=True):
        self.deadline, self.clock, self.sleep, self.now = deadline, clock, sleep, now
        self.rand, self.run, self.etags, self.conditional = rand, run, {}, etags

    def __call__(self, *args, timeout=GH_TIMEOUT):
        limits = 0
        while True:
            try:
                return self.once(args, timeout)
            except _Limit as limit:
                wait = limit.wait
                if wait is None:
                    wait = BACKOFF_START * 2 ** limits * (1 + JITTER * self.rand())
                limits += 1
                if self.deadline is None or self.clock() + wait > self.deadline:
                    raise RateLimited(wait) from None
                self.sleep(wait)

    def once(self, args, timeout):
        """One call: its body, or _Limit, or GhError."""
        name = " ".join(args[:2])
        conditional = self.conditional and rest_get(args)
        stored = self.etags.get(args) if conditional else None
        argv = ["gh", *args]
        if conditional:
            argv = ["gh", "api", "--include",
                    *(["-H", f"If-None-Match: {stored[0]}"] if stored else []), *args[1:]]
        run = self.run or subprocess.run
        try:
            result = run(argv, capture_output=True, text=True, check=False, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise GhError(f"`gh {name}` timed out after {timeout} s") from None
        pages = pages_of(result.stdout) if conditional else [(None, {}, result.stdout)]
        status, headers, _ = pages[-1]
        if status == 304:
            if stored is None:
                raise GhError(f"`gh {name}` answered 304 with no stored body")
            return stored[1]
        if result.returncode != 0:
            self.check_limit(status, headers, f"{pages[-1][2]}\n{result.stderr}")
            raise GhError(f"`gh {name}` failed: {result.stderr.strip()}")
        body = "".join(page[2] for page in pages)
        if (conditional and len(pages) == 1 and status == 200 and headers.get("etag")
                and 'rel="next"' not in headers.get("link", "")):
            self.etags[args] = (headers["etag"], body)
        return body

    def check_limit(self, status, headers, text):
        """Raise _Limit when a failed answer met a rate limit, with the wait GitHub names."""
        if status is None:
            if NAMES_A_LIMIT.search(text):
                raise _Limit(None)
            return
        if status not in LIMIT_STATUSES:
            return
        primary = headers.get("x-ratelimit-remaining") == "0"
        if not primary and not NAMES_A_LIMIT.search(text):
            return
        retry_after = headers.get("retry-after", "")
        if retry_after.isdigit():
            raise _Limit(int(retry_after))
        reset = headers.get("x-ratelimit-reset", "")
        if primary and reset.isdigit():  # the reset is the primary limit's, never a secondary's
            raise _Limit(max(1, int(reset) - self.now()))
        raise _Limit(None)


class PollInterval:
    """The seconds a watcher sleeps after each poll, from the state that poll saw."""

    def __init__(self, start=POLL_START, cap=POLL_MAX, rand=random.random):
        self.start, self.cap, self.rand = start, max(cap, start), rand
        self.base, self.last, self.seen = start, None, False

    def after(self, state):
        """The wait after a poll that saw `state`: the start on the first poll and on a change,
        else the last wait grown by half, at most the cap; then +-POLL_JITTER of it."""
        if self.seen and state == self.last:
            self.base = min(self.base * POLL_GROWTH, self.cap)
        else:
            self.base = self.start
        self.last, self.seen = state, True
        return self.base * (1 + POLL_JITTER * (2 * self.rand() - 1))
