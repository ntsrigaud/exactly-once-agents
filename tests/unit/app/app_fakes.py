"""What the unit tests of `eoa.app` share (ticket 5.3, #167): the application on a memory
store, a stand-in for the agent host's events, a clock a test moves, and a user's requests.

No test here needs Postgres or libpq: the store is `MemoryStore`, and the requests go through
Starlette's in-process test client to the application `create_app` builds.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from typing import Any

import httpx
from fastapi.testclient import TestClient

from eoa.app import sessions
from eoa.app.passwords import Hasher
from eoa.app.store import MemoryStore
from eoa.app.web import create_app

HOST = "127.0.0.1:8000"
HOSTS = frozenset({HOST, "localhost:8000"})
PASSWORD = "a long enough password"
STATE_CHANGING = ("POST", "PUT", "PATCH", "DELETE")


class Clock:
    """The store's time: it stands still until a test moves it."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class AgentHostEvents:
    """A stand-in for `AgentHostClient.events`: what the agent host answers for each run.

    A run with no reply set is one the agent host never saw: a 404, as `raise_for_status`
    raises it. A reply that is an exception is raised: a broken connection, no answer.
    """

    def __init__(self) -> None:
        self.replies: dict[str, str | Exception] = {}
        self.asked: list[str] = []

    def __call__(self, run_id: str) -> str:
        self.asked.append(run_id)
        reply = self.replies.get(run_id)
        if reply is None:
            request = httpx.Request("GET", f"http://agent-host:8003/runs/{run_id}/events")
            raise httpx.HTTPStatusError(
                "404", request=request, response=httpx.Response(404, request=request)
            )
        if isinstance(reply, Exception):
            raise reply
        return reply

    def ended(self, run_id: str, status: str = "run_complete", restarts: int = 0) -> None:
        """The run's events hold its end event from now on."""
        self.replies[run_id] = (
            f'{{"ts": "t", "run_id": "{run_id}", "event": "run_start"}}\n'
            f'{{"ts": "t", "run_id": "{run_id}", "event": "{status}", "restarts": {restarts}}}\n'
        )


class User:
    """A registered user: the name and the password, and after a login the session."""

    def __init__(self, username: str, password: str = PASSWORD) -> None:
        self.username = username
        self.password = password
        self.token = ""
        self.csrf = ""

    def headers(self) -> dict[str, str]:
        if not self.token:
            return {}
        return {
            "Cookie": f"{sessions.COOKIE}={self.token}",
            sessions.CSRF_HEADER: self.csrf,
        }


def cookie_of(response: httpx.Response) -> Any:
    """The `eoa_session` cookie a reply sets, with its attributes; `None` when it sets none."""
    for value in response.headers.get_list("set-cookie"):
        cookie = SimpleCookie(value)
        if sessions.COOKIE in cookie:
            return cookie[sessions.COOKIE]
    return None


class Api:
    """The application on a memory store, and the requests a test sends it."""

    def __init__(
        self, hasher: Hasher | None = None, hosts: frozenset[str] = HOSTS, host: str = HOST
    ) -> None:
        self.clock = Clock()
        self.store = MemoryStore(self.clock)
        self.events = AgentHostEvents()
        # A small `n` keeps the suite fast; the stored form says which, and the ADR's own
        # parameters are the default of `create_app`, which the tests of AC2 use.
        self.app = create_app(self.store, self.events, hosts, hasher or Hasher(n=1024))
        self.client = TestClient(self.app, base_url=f"http://{host}")

    def request(
        self,
        method: str,
        path: str,
        *,
        user: User | None = None,
        body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """One request, with the proof of ADR 0012 unless `headers` says otherwise.

        The client keeps no cookie between requests: a request carries the session of `user`
        and no other, so a test says who asks.
        """
        self.client.cookies.clear()
        sent: dict[str, str] = {}
        if method in STATE_CHANGING:
            sent["Content-Type"] = "application/json"
        if user is not None:
            sent.update(user.headers())
        sent.update(headers or {})
        content = None
        if method in STATE_CHANGING:
            content = json.dumps({} if body is None else body)
        return self.client.request(method, path, headers=sent, content=content)

    def register(self, user: User, consent_version: Any = "1") -> httpx.Response:
        return self.request(
            "POST",
            "/api/register",
            body={
                "username": user.username,
                "password": user.password,
                "consent_version": consent_version,
            },
        )

    def login(self, user: User, password: str | None = None) -> httpx.Response:
        reply = self.request(
            "POST",
            "/api/login",
            body={"username": user.username, "password": password or user.password},
        )
        if reply.status_code == 200:
            user.token = cookie_of(reply).value
            user.csrf = reply.json()["csrf"]
        return reply

    def user(self, username: str) -> User:
        """A registered and logged-in user."""
        user = User(username)
        assert self.register(user).status_code == 201
        assert self.login(user).status_code == 200
        return user

    def user_id(self, user: User) -> int:
        account = self.store.account(user.username)
        assert account is not None
        return account.user_id
