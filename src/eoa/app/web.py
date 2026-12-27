"""The application object and its routes (ADR 0012, Section 3, The routes).

`create_app` returns the FastAPI application with `eoa.app.guard.Guard` around every route and
the handlers that make every error `{"error": "<code>"}`. Every route has the `Host` allowlist,
the forgery checks, the limit of a body, the reply headers and the handler of an unhandled
exception from the guard, and the caller's session from `authenticate`.

- `GET /api/consent`: 200 `{"version", "text"}`.
- `POST /api/register` `{"username", "password", "consent_version"}`: 201; 422
  `consent_required`, `invalid_username` or `invalid_password`; 409 `username_taken`.
- `POST /api/login` `{"username", "password"}`: 200 `{"username", "csrf", "expires_at"}` and
  the cookie; 401 `invalid_credentials`.
- `GET /api/session`: 200 `{"username", "csrf", "expires_at"}`; 401 `unauthenticated`.
- `POST /api/logout`: 204.
- `DELETE /api/account` `{"password"}`: 204; 401 `invalid_credentials`; 409 `run_in_flight`.
- `GET /api/runs`: 200 `{"runs": [...]}`, the caller's runs.
- `GET /api/runs/{run_id}`: 200, the run with its ledger entries; 404 `not_found`.
- `POST /api/proposals` `{"text"}`: 200 `{"proposal_id", "amount_cents", "recipient",
  "expires_at"}` or 200 `{"refusal", "reason"}`; 422 `invalid_text`. It starts nothing.
- `POST /api/proposals/{proposal_id}/confirm` `{"fix", "fault"}`: 202 `{"run_id"}`; 404
  `not_found`; 409 `not_confirmable`; 422 `invalid_fix` or `invalid_fault`; 503 `busy`.
- `GET /`, `GET /app.js`, `GET /app.css`: the page's three files (`static/`).
- `GET /health`: 200 `{"status": "ok"}`; 503 `warming_up` until the model's warm-up has ended,
  well or not, while every other route is served; 503 `unavailable` when Postgres does not answer.

A route that needs a session answers 401 `unauthenticated` without one, and removes the cookie
of a session that is unknown or has expired, so the next login is not refused for a forgery
value the page can no longer compute.

No reply repeats a value the request sent, other than the session's own username. A body that
is not what a route expects is answered by the route's own code, which names the field and the
rule (`invalid_username`), never by the framework's default reply, which repeats the value.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Annotated, Any

from fastapi import Body, Depends, FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from langchain_core.language_models import BaseChatModel
from starlette.exceptions import HTTPException

from eoa.app import consent, proposals, sessions
from eoa.app.guard import Guard
from eoa.app.passwords import Hasher, valid_password, valid_username
from eoa.app.runs import Events, look_up, look_up_all
from eoa.app.store import (
    BUSY,
    NOT_CONFIRMABLE,
    NOT_ENDED,
    NOT_FOUND,
    ConfirmRefusedError,
    Entry,
    Run,
    Store,
)
from eoa.services.contract import RunConfig, check_run_id

# The quiet period of the deletion (ADR 0012, Section 5): every run of the user has been ended
# for at least this long. It is read at each deletion, so a test sets it and waits for nothing.
DELETE_QUIET_S = 60.0

HTTP_CODES = {404: "not_found", 405: "method_not_allowed"}
# The page: these three files and no other, each read once when the application is made.
STATIC = Path(__file__).resolve().parent / "static"
PAGE = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/app.css": ("app.css", "text/css"),
}
CONFIRM_STATUS = {NOT_FOUND: 404, NOT_CONFIRMABLE: 409, BUSY: 503}

Start = Callable[[RunConfig], None]
"""`start(config)`: hand a confirmed run over to be sent, once, and return at once."""

log = logging.getLogger("eoa.app")


class ApiError(Exception):
    """A refusal a route answers with: its status and `{"error": code}`.

    `end_session` also removes the session cookie: the token it holds names no session.
    """

    def __init__(self, status: int, code: str, *, end_session: bool = False) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.end_session = end_session


@dataclass(frozen=True)
class Context:
    """What the routes work with: the store, the agent host's events, the password hasher, the
    model's adapter, what starts a confirmed run, and whether the model's warm-up has ended."""

    store: Store
    events: Events
    hasher: Hasher
    model: BaseChatModel
    start: Start
    warmed: Event


@dataclass(frozen=True)
class Caller:
    """The user a request's session names, with the token the request carried."""

    token: str
    user_id: int
    username: str
    expires_at: datetime


def context(request: Request) -> Context:
    held: Context = request.app.state.eoa
    return held


def authenticate(request: Request) -> Caller:
    """The caller of `request`; 401 `unauthenticated` without a session that is known and has
    not expired."""
    token = request.cookies.get(sessions.COOKIE)
    if not token:
        raise ApiError(401, "unauthenticated")
    session = context(request).store.session(sessions.token_hash(token))
    if session is None:
        raise ApiError(401, "unauthenticated", end_session=True)
    return Caller(token, session.user_id, session.username, session.expires_at)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def _end_cookie(response: Response) -> None:
    response.delete_cookie(sessions.COOKIE, path="/", httponly=True, samesite="strict")


def _fields(body: object) -> dict[str, Any]:
    """The body as an object's fields; none when it is not a JSON object."""
    return body if isinstance(body, dict) else {}


def _is_run_id(value: str) -> bool:
    """Whether `value` has the form of a run id (`eoa.services.contract.check_run_id`)."""
    try:
        check_run_id(value)
    except ValueError:
        return False
    return True


def _session_reply(caller: Caller) -> dict[str, str]:
    return {
        "username": caller.username,
        "csrf": sessions.csrf_value(caller.token),
        "expires_at": _iso(caller.expires_at),
    }


def run_json(run: Run) -> dict[str, Any]:
    return {
        "run_id": run.run_id,
        "status": run.status,
        "fix": run.fix,
        "fault": run.fault,
        "restarts": run.restarts,
        "started_at": _iso(run.started_at),
        "ended_at": None if run.ended_at is None else _iso(run.ended_at),
        "amount_cents": run.amount_cents,
        "recipient": run.recipient,
        "proposal_id": run.proposal_id,
    }


def entry_json(entry: Entry) -> dict[str, Any]:
    return {
        "service": entry.service,
        "effect_id": entry.effect_id,
        "tool": entry.tool,
        "committed_at": _iso(entry.committed_at),
    }


JsonBody = Annotated[Any, Body()]
# For a route that is a coroutine: the session is read from the store in a thread.
AuthenticatedCaller = Annotated[Caller, Depends(authenticate)]


def create_app(
    store: Store,
    events: Events,
    hosts: frozenset[str],
    hasher: Hasher | None = None,
    *,
    model: BaseChatModel,
    start: Start,
    warmed: Event | None = None,
) -> FastAPI:
    """The application on `store`, reading runs' events with `events`, for the `Host` values
    `hosts` (`eoa.app.guard.allowed_hosts`), asking `model` for proposals and handing each
    confirmed run to `start`. `GET /health` answers 503 until `warmed` is set; without one there
    is no warm-up to wait for."""
    app = FastAPI(title="eoa app", docs_url=None, redoc_url=None, openapi_url=None)
    if warmed is None:
        warmed = Event()
        warmed.set()
    app.state.eoa = Context(store, events, hasher or Hasher(), model, start, warmed)

    @app.exception_handler(ApiError)
    async def refused(request: Request, error: ApiError) -> JSONResponse:
        response = JSONResponse({"error": error.code}, status_code=error.status)
        if error.end_session:
            _end_cookie(response)
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        code = HTTP_CODES.get(error.status_code, f"http_{error.status_code}")
        return JSONResponse({"error": code}, status_code=error.status_code)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, error: RequestValidationError) -> JSONResponse:
        # The default reply repeats the value received: this one names no value at all.
        return JSONResponse({"error": "invalid_request"}, status_code=422)

    @app.get("/api/consent")
    def get_consent() -> dict[str, str]:
        return {"version": consent.VERSION, "text": consent.TEXT}

    @app.post("/api/register", status_code=201)
    def register(request: Request, body: JsonBody = None) -> dict[str, str]:
        fields = _fields(body)
        # Consent first: before the username is looked at, a row written or a line logged.
        if fields.get("consent_version") != consent.VERSION:
            raise ApiError(422, "consent_required")
        username, password = fields.get("username"), fields.get("password")
        if not valid_username(username):
            raise ApiError(422, "invalid_username")
        if not valid_password(password):
            raise ApiError(422, "invalid_password")
        held = context(request)
        # The hash is computed before the insert, whether or not the username is taken.
        password_hash = held.hasher.hash(password)
        if not held.store.register(username, password_hash, consent.VERSION):
            raise ApiError(409, "username_taken")
        log.info("register: an account was created")
        return {"status": "registered"}

    @app.post("/api/login")
    def login(request: Request, response: Response, body: JsonBody = None) -> dict[str, str]:
        fields = _fields(body)
        username, password = fields.get("username"), fields.get("password")
        held = context(request)
        name = username if valid_username(username) else ""
        account = held.store.account(name) if name else None
        stored = None if account is None else account.password_hash
        # One hash in every case, and one answer for a wrong password and an unknown username.
        verified = held.hasher.verify(password if valid_password(password) else "", stored)
        if account is None or not verified:
            raise ApiError(401, "invalid_credentials")
        token = sessions.new_token()
        expires_at = held.store.open_session(
            account.user_id, sessions.token_hash(token), sessions.LIFETIME_S
        )
        if expires_at is None:
            # The account was deleted since it was read: its username is an unknown one now.
            raise ApiError(401, "invalid_credentials")
        response.set_cookie(
            sessions.COOKIE,
            token,
            max_age=sessions.LIFETIME_S,
            path="/",
            httponly=True,
            samesite="strict",
        )
        log.info("login: user %d", account.user_id)
        return _session_reply(Caller(token, account.user_id, name, expires_at))

    @app.get("/api/session")
    def get_session(request: Request) -> dict[str, str]:
        return _session_reply(authenticate(request))

    @app.post("/api/logout", status_code=204)
    def logout(request: Request) -> Response:
        token = request.cookies.get(sessions.COOKIE)
        if token:
            context(request).store.close_session(sessions.token_hash(token))
        response = Response(status_code=204)
        _end_cookie(response)
        return response

    @app.delete("/api/account", status_code=204)
    def delete_account(request: Request, body: JsonBody = None) -> Response:
        caller = authenticate(request)
        held = context(request)
        password = _fields(body).get("password")
        account = held.store.account_of(caller.user_id)
        stored = None if account is None else account.password_hash
        if not held.hasher.verify(password if valid_password(password) else "", stored):
            raise ApiError(401, "invalid_credentials")
        # Before the transaction: the end of each run the agent host shows ended is written.
        look_up_all(held.store, held.events, held.store.not_ended(caller.user_id))
        if not held.store.delete_account(caller.user_id, DELETE_QUIET_S):
            raise ApiError(409, "run_in_flight")
        log.info("delete: user %d was deleted with its data", caller.user_id)
        response = Response(status_code=204)
        _end_cookie(response)
        return response

    @app.get("/api/runs")
    def list_runs(request: Request) -> dict[str, Any]:
        caller = authenticate(request)
        held = context(request)
        look_up_all(held.store, held.events, held.store.not_ended(caller.user_id))
        return {"runs": [run_json(run) for run in held.store.runs(caller.user_id)]}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str, request: Request) -> dict[str, Any]:
        caller = authenticate(request)
        held = context(request)
        # An id no run can have is unknown before Postgres is asked, which refuses a NUL.
        if not _is_run_id(run_id):
            raise ApiError(404, "not_found")
        # Read with the session's user: another user's run is an id that does not exist.
        run = held.store.run(caller.user_id, run_id)
        if run is not None and run.status in NOT_ENDED:
            look_up(held.store, held.events, run_id)
            # Read again whoever wrote the end: the wait for the run's answer writes it too.
            run = held.store.run(caller.user_id, run_id)
        if run is None:
            raise ApiError(404, "not_found")
        entries = held.store.ledger(run_id)
        return {**run_json(run), "ledger": [entry_json(entry) for entry in entries]}

    @app.post("/api/proposals")
    async def propose(
        request: Request, caller: AuthenticatedCaller, body: JsonBody = None
    ) -> dict[str, Any]:
        text = _fields(body).get("text")
        # Before the adapter: a text UTF-8 cannot encode would fail in its client.
        if not proposals.valid_text(text):
            raise ApiError(422, "invalid_text")
        held = context(request)
        outcome = await proposals.ask(held.model, text)
        if isinstance(outcome, proposals.Refused):
            log.info("propose: user %d was refused, %s", caller.user_id, outcome.code)
            return {"refusal": outcome.code, "reason": outcome.reason}
        # The store's calls block, so they leave the event loop to the other requests.
        stored = await run_in_threadpool(
            held.store.propose,
            caller.user_id,
            proposals.new_proposal_id(),
            outcome.amount_cents,
            outcome.recipient,
            proposals.LIFETIME_S,
        )
        if stored is None:
            raise ApiError(401, "unauthenticated", end_session=True)
        log.info("propose: user %d has a proposal", caller.user_id)
        # What is shown is the row that was written, which is also what a confirmation sends.
        return {
            "proposal_id": stored.proposal_id,
            "amount_cents": stored.amount_cents,
            "recipient": stored.recipient,
            "expires_at": _iso(stored.expires_at),
        }

    @app.post("/api/proposals/{proposal_id}/confirm", status_code=202)
    def confirm(proposal_id: str, request: Request, body: JsonBody = None) -> dict[str, str]:
        caller = authenticate(request)
        held = context(request)
        if not proposals.is_proposal_id(proposal_id):
            raise ApiError(404, "not_found")
        # The amount and the recipient are the proposal's: any the body holds are not read.
        fields = _fields(body)
        fix = fields.get("fix", proposals.FIXES[0])
        fault = fields.get("fault", proposals.FAULTS[0])
        if fix not in proposals.FIXES:
            raise ApiError(422, "invalid_fix")
        if fault not in proposals.FAULTS:
            raise ApiError(422, "invalid_fault")
        # Before the transaction, which holds the run lock and must not wait for the agent host.
        look_up_all(held.store, held.events, held.store.not_ended())
        run_id = proposals.new_run_id()
        try:
            confirmed = held.store.confirm(caller.user_id, proposal_id, run_id, fix, fault)
        except ConfirmRefusedError as refusal:
            raise ApiError(CONFIRM_STATUS[refusal.code], refusal.code) from None
        # The row is committed. This is the only call that sends a run, and it is reached once
        # for a proposal: a second confirmation was refused above, by the store.
        held.start(
            RunConfig(
                run_id=run_id,
                durability="sync",
                fault=fault,
                fix=fix,
                amount_cents=confirmed.amount_cents,
                recipient=confirmed.recipient,
            )
        )
        log.info("confirm: user %d started run %s", caller.user_id, run_id)
        return {"run_id": run_id}

    def add_page_file(path: str, name: str, media_type: str) -> None:
        content = (STATIC / name).read_bytes()

        def page() -> Response:
            # `no-cache`: a browser asks again, so a new version is never shown with an old script.
            headers = {"Cache-Control": "no-cache"}
            return Response(content, media_type=media_type, headers=headers)

        app.get(path)(page)

    for path, (name, media_type) in PAGE.items():
        add_page_file(path, name, media_type)

    @app.get("/health")
    def health(request: Request) -> dict[str, str]:
        if not context(request).warmed.is_set():
            raise ApiError(503, "warming_up")
        if not context(request).store.ready():
            raise ApiError(503, "unavailable")
        return {"status": "ok"}

    # Added last, so it is the outermost middleware whatever is added above it.
    app.add_middleware(Guard, hosts=hosts)
    return app
