"""What the unit tests of `eoa.app` share (tickets 5.3 and 5.5, #167 and #169): the application
on a memory store, stand-ins for the agent host's events and for the model service, the runs it
started, a clock a test moves, and a user's requests.

No test here needs Postgres or libpq: the store is `MemoryStore`, and the requests go through
Starlette's in-process test client to the application `create_app` builds.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from typing import Any

import httpx
from fastapi.testclient import TestClient

from eoa.app import consent, sessions
from eoa.app.passwords import Hasher
from eoa.app.store import MemoryStore
from eoa.app.web import create_app
from eoa.model.live import LiveChatModel
from eoa.services.contract import RunConfig
from eoa.shop.catalogue import CATALOGUE

HOST = "127.0.0.1:8000"
REQUEST = "Charge 12.50 dollars and send the receipt to ada@example.org"
# An order: 2 x 1450 and 1 x 1200 cents, 4100 in all.
ORDER = [{"product_id": "dark", "quantity": 2}, {"product_id": "mug", "quantity": 1}]
RECIPIENT = "ada@example.org"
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


class ModelService:
    """A stand-in for the model service behind the real adapter (`LiveChatModel`).

    Unless a test sets `reply`, it answers as a model that copies well: `propose_payment` with
    the number, the unit and the address it finds in the request, or `decline` without them; and
    for the shop's assistant `fill_basket` with each `<number> <id>` it finds, or `decline`.
    `texts` is every request it was asked, so a test counts the calls of the model.
    """

    def __init__(self) -> None:
        self.reply: dict[str, Any] | Exception | None = None
        self.texts: list[str] = []
        self.model = LiveChatModel(
            base_url="http://llm.test:8080", transport=httpx.MockTransport(self._answer)
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        text = sent["messages"][-1]["content"]
        self.texts.append(text)
        if isinstance(self.reply, Exception):
            raise self.reply
        shop = sent["tools"][0]["function"]["name"] == "fill_basket"
        return httpx.Response(200, json=self.reply or (filling if shop else copying)(text))


def tool_reply(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The server's reply body with one tool call, as llama.cpp's server gives it."""
    call = {
        "id": "c0",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }
    message = {"role": "assistant", "content": None, "tool_calls": [call]}
    return {"choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}]}


def copying(text: str) -> dict[str, Any]:
    """The reply of a model that copies the request's amount and address as written."""
    address = re.search(r"[\w.+-]+@[\w.-]+\w", text)
    amount = re.search(r"\d+(?:\.\d+)?", text)
    if address is None or amount is None:
        return tool_reply("decline", {"reason": "the model's own words"})
    unit = "cents" if "cents" in text else "dollars"
    found = {"amount": amount.group(), "unit": unit, "recipient": address.group()}
    return tool_reply("propose_payment", found)


def filling(text: str) -> dict[str, Any]:
    """The assistant's reply with a line for each `<number> <product id>` of the text."""
    found = re.findall(r"(\d+) (\w+)", text)
    lines = [{"id": name, "qty": int(number)} for number, name in found if name in CATALOGUE]
    return tool_reply("fill_basket", {"lines": lines}) if lines else tool_reply("decline", {})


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
        self.assistant = ModelService()
        # Each run the application starts, as the configuration it hands over: none is sent.
        self.started: list[RunConfig] = []
        # A small `n` keeps the suite fast; the stored form says which, and the ADR's own
        # parameters are the default of `create_app`, which the tests of AC2 use.
        self.app = create_app(
            self.store,
            self.events,
            hosts,
            hasher or Hasher(n=1024),
            model=self.assistant.model,
            start=self.started.append,
        )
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

    def register(self, user: User, consent_version: Any = consent.VERSION) -> httpx.Response:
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

    def propose(self, user: User | None, text: Any = REQUEST) -> httpx.Response:
        return self.request("POST", "/api/proposals", user=user, body={"text": text})

    def proposal(self, user: User, text: str = REQUEST) -> str:
        """The id of a new proposal of `user`, not confirmed yet."""
        reply = self.propose(user, text)
        assert reply.status_code == 200, reply.text
        proposal_id: str = reply.json()["proposal_id"]
        return proposal_id

    def confirm(self, user: User | None, proposal_id: str, body: Any = None) -> httpx.Response:
        return self.request("POST", f"/api/proposals/{proposal_id}/confirm", user=user, body=body)

    def order(
        self, user: User | None, lines: Any = ORDER, recipient: Any = RECIPIENT, **more: Any
    ) -> httpx.Response:
        body = {"lines": lines, "recipient": recipient, **more}
        return self.request("POST", "/api/orders", user=user, body=body)

    def ordered(self, user: User, *lines: tuple[str, int]) -> str:
        """The id of a new order of `user`, not confirmed yet."""
        given = [{"product_id": name, "quantity": quantity} for name, quantity in lines]
        reply = self.order(user, given or ORDER)
        assert reply.status_code == 201, reply.text
        order_id: str = reply.json()["order_id"]
        return order_id

    def confirm_order(self, user: User | None, order_id: str, body: Any = None) -> httpx.Response:
        return self.request("POST", f"/api/orders/{order_id}/confirm", user=user, body=body)

    def choose(self, user: User | None, **chosen: Any) -> httpx.Response:
        """Set the fix, the failure of the next order (`next_fault`), or both."""
        return self.request("PATCH", "/api/operations/settings", user=user, body=chosen)

    def older_account(self, username: str, version: str) -> User:
        """A logged-in user who agreed to `version` of the consent, as a start before left it."""
        user = User(username)
        password_hash = self.app.state.eoa.hasher.hash(user.password)
        assert self.store.register(username, password_hash, version)
        assert self.login(user).status_code == 200
        return user

    def older_proposal(self, user: User) -> str:
        """The id of a typed payment's proposal, as a start before left it: it has no lines."""
        proposal_id = self.ordered(user)
        del self.store.order_lines[proposal_id]
        return proposal_id

    def user_id(self, user: User) -> int:
        account = self.store.account(user.username)
        assert account is not None
        return account.user_id
