"""The application object and its routes (ADR 0012, Section 3, The routes; ADR 0013, Section 5).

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
- `GET /api/catalogue`: 200 `{"groups", "facts", "products": [product], "max_lines",
  "max_quantity"}`, without a session. The objects of the shop's replies are ADR 0013, Table 6,
  with what ADR 0014, Section 4, adds.
- `POST /api/assistant` `{"text"}`, `{"text", "shown"}` or `{"wish"}`: 200 `{"lines": [basket
  line]}`, 200 `{"wish", "marks", "products", "more", "left_out"}` or 200 `{"refusal", "reason"}`;
  422 `invalid_wish`, `invalid_text` or `invalid_shown` (ADR 0014, Sections 5 and 6). It stores
  nothing, and a `wish` is answered without the model.
- `POST /api/orders` `{"lines": [{"product_id", "option_id", "quantity"}], "recipient"}`: 201, the
  order; 422 with a code of ADR 0013, Table 7, or `unknown_option`. The prices are the menu's.
- `GET /api/orders`: 200 `{"orders": [order]}`, the caller's.
- `GET /api/orders/{order_id}`: 200, the order with its `ledger`; 404 `not_found`.
- `POST /api/orders/{order_id}/confirm`: 202 `{"run_id"}`; 404 `not_found`; 409
  `not_confirmable`; 503 `busy`. It reads nothing of its body: the fix and the failure are the
  user's settings, and the failure is used up.
- `GET /api/statement`: 200 `{"lines": [statement line], "total_cents"}`.
- `GET /` and `GET /operations`: the shop's page and the operations page (`static/`), with their
  files `GET /app.js`, `GET /menu.js`, `GET /barista.js`, `GET /checkout.js`, `GET /shop.js`,
  `GET /operations.js`, `GET /app.css`, `GET /menu.css`, `GET /barista.css` and
  `GET /checkout.css`.
- `GET /api/operations/settings`: 200 `{"fix", "next_fault"}`, the caller's.
- `PATCH /api/operations/settings` `{"fix"}`, `{"next_fault"}` or both: 200 as above; 422
  `consent_required`, `invalid_request`, `invalid_fix` or `invalid_fault`.
- `GET /api/operations/orders/{order_id}/timeline`: 200 `{"order_id", "status", "fix", "fault",
  "restarts", "steps", "notes"}`; 404 `not_found`.
- `GET /api/operations/comparison`: 200 `{"orders", "charges", "expected_cents",
  "charged_cents", "not_ended", "rows"}`, a row for each of the caller's confirmed orders.
- `GET /health`: 200 `{"status": "ok"}`; 503 `warming_up` until the model's warm-up has ended,
  well or not, while every other route is served; 503 `unavailable` when Postgres does not answer.

A route that needs a session answers 401 `unauthenticated` without one, and removes the cookie
of a session that is unknown or has expired, so the next login is not refused for a forgery
value the page can no longer compute.

No reply repeats a value the request sent, other than the session's own username and a wish, whose
values are those of ADR 0014, Table 7, and no others. A body that
is not what a route expects is answered by the route's own code, which names the field and the
rule (`invalid_username`), never by the framework's default reply, which repeats the value.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Annotated, Any

from fastapi import Body, Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from eoa.app import consent, operations, orders, proposals, sessions, timeline
from eoa.app.guard import Guard
from eoa.app.passwords import Hasher, valid_password, valid_username
from eoa.app.runs import Events, end_of, look_up, look_up_all, read_events, record_end
from eoa.app.store import (
    BUSY,
    NOT_CONFIRMABLE,
    NOT_ENDED,
    NOT_FOUND,
    Charge,
    ConfirmRefusedError,
    Entry,
    Order,
    OrderLine,
    Run,
    ShopSettings,
    Store,
)
from eoa.model import wish as wishes
from eoa.model.live import LiveChatModel
from eoa.model.order import Basket, BasketLine, Refusal
from eoa.model.wish import Choice
from eoa.services.contract import RunConfig, check_run_id
from eoa.shop.catalogue import (
    FACTS,
    GROUPS,
    LINES_MAX,
    MENU,
    QUANTITY_MAX,
    Product,
    option_of,
)

# The quiet period of the deletion (ADR 0012, Section 5): every run of the user has been ended
# for at least this long. It is read at each deletion, so a test sets it and waits for nothing.
DELETE_QUIET_S = 60.0

HTTP_CODES = {404: "not_found", 405: "method_not_allowed"}
# The pages: these files and no other, each read once when the application is made.
STATIC = Path(__file__).resolve().parent / "static"
PAGE = {
    "/": ("index.html", "text/html"),
    "/operations": ("operations.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/menu.js": ("menu.js", "text/javascript"),
    "/barista.js": ("barista.js", "text/javascript"),
    "/checkout.js": ("checkout.js", "text/javascript"),
    "/shop.js": ("shop.js", "text/javascript"),
    "/operations.js": ("operations.js", "text/javascript"),
    "/app.css": ("app.css", "text/css"),
    "/menu.css": ("menu.css", "text/css"),
    "/barista.css": ("barista.css", "text/css"),
    "/checkout.css": ("checkout.css", "text/css"),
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
    model: LiveChatModel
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


def check_consent(store: Store, caller: Caller) -> None:
    """The first check of a route that stores something new of the user (ADR 0013, Section 7): an
    account of another version stores nothing that its text does not name."""
    account = store.account_of(caller.user_id)
    if account is None:
        raise ApiError(401, "unauthenticated", end_session=True)
    if account.consent_version != consent.VERSION:
        raise ApiError(422, "consent_required")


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


# --- the objects of the shop (ADR 0013, Table 6) --------------------------------------------------


def product_json(product: Product) -> dict[str, Any]:
    return {
        "product_id": product.product_id,
        "name": product.name,
        "description": product.description,
        "price_cents": product.price_cents,
        "group": product.group,
        "facts": asdict(product.facts),
        "options": [
            {"option_id": each.option_id, "option_name": each.name} for each in product.options
        ],
    }


def catalogue_json() -> dict[str, Any]:
    """The menu, with the words of its groups and facts (ADR 0014, Section 4). A value that has no
    words, for a product the question does not apply to, is left out of `facts`."""
    return {
        "groups": [{"group_id": key, "name": name} for key, name in GROUPS.items()],
        "facts": {
            fact: {value: words for value, words in values.items() if words}
            for fact, values in FACTS.items()
        },
        "products": [product_json(each) for each in MENU.values()],
        "max_lines": LINES_MAX,
        "max_quantity": QUANTITY_MAX,
    }


def line_json(line: OrderLine) -> dict[str, Any]:
    return {
        "product_id": line.product_id,
        "name": line.name,
        "option_id": line.option_id,
        "option_name": line.option_name,
        "price_cents": line.price_cents,
        "quantity": line.quantity,
        "line_cents": line.line_cents,
    }


def basket_line_json(line: BasketLine) -> dict[str, Any]:
    """A line the barista proposes: its product, option and quantity, at the menu's price."""
    product = MENU[line.product_id]
    option = option_of(product, line.option_id)
    priced = OrderLine(
        product.product_id,
        product.name,
        product.price_cents,
        line.quantity,
        option.option_id if option else None,
        option.name if option else None,
    )
    return {**line_json(priced), "marks": list(line.marks), "others": list(line.others)}


def choice_json(choice: Choice) -> dict[str, Any]:
    """What the barista understood of a wish, and the products that code chose for it."""
    return {
        "wish": choice.wish.asked,
        "marks": list(choice.marks),
        "products": [
            {
                "product_id": each.product.product_id,
                "name": each.product.name,
                "price_cents": each.product.price_cents,
                "option_id": each.option.option_id if each.option else None,
                "option_name": each.option.name if each.option else None,
                "reason": each.reason,
            }
            for each in choice.products
        ],
        "more": choice.more,
        "left_out": choice.left_out,
    }


def order_json(order: Order) -> dict[str, Any]:
    """An order names no fix and no failure: the customer's side knows none."""
    run = order.run
    return {
        "order_id": order.order_id,
        "state": order.state,
        "created_at": _iso(order.created_at),
        "expires_at": _iso(order.expires_at),
        "total_cents": order.total_cents,
        "recipient": order.recipient,
        "lines": [line_json(line) for line in order.lines],
        "run": None
        if run is None
        else {
            "run_id": run.run_id,
            "status": run.status,
            "started_at": _iso(run.started_at),
            "ended_at": None if run.ended_at is None else _iso(run.ended_at),
        },
    }


def charge_json(charge: Charge) -> dict[str, Any]:
    return {
        "effect_id": charge.effect_id,
        "order_id": charge.order_id,
        "amount_cents": charge.amount_cents,
        "charged_at": _iso(charge.charged_at),
    }


def settings_json(settings: ShopSettings) -> dict[str, str]:
    return {"fix": settings.fix, "next_fault": settings.next_fault}


def timeline_json(order_id: str, run: Run | None, told: timeline.Timeline) -> dict[str, Any]:
    """The story of an order; it names no run id, no key, no hash and no address."""
    return {
        "order_id": order_id,
        "status": None if run is None else run.status,
        "fix": None if run is None else run.fix,
        "fault": None if run is None else run.fault,
        "restarts": None if run is None else run.restarts,
        "steps": [
            {
                "step": step.step,
                "source": step.source,
                "at": None if step.at is None else _iso(step.at),
                "text": step.text,
            }
            for step in told.steps
        ],
        "notes": [{"code": note.code, "text": note.text} for note in told.notes],
    }


def comparison_json(compared: operations.Comparison) -> dict[str, Any]:
    return {
        "orders": compared.orders,
        "charges": compared.charges,
        "expected_cents": compared.expected_cents,
        "charged_cents": compared.charged_cents,
        "not_ended": compared.not_ended,
        "rows": [
            {
                "order_id": row.order_id,
                "started_at": _iso(row.run.started_at),
                "status": row.run.status,
                "fix": row.run.fix,
                "fault": row.run.fault,
                "total_cents": row.total_cents,
                "charges": row.charges,
                "over_cents": row.over_cents,
                "as_expected": row.as_expected,
            }
            for row in compared.rows
        ],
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
    model: LiveChatModel,
    start: Start,
    warmed: Event | None = None,
) -> FastAPI:
    """The application on `store`, reading runs' events with `events`, for the `Host` values
    `hosts` (`eoa.app.guard.allowed_hosts`), asking `model` for baskets and handing each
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

    # --- the shop (ADR 0013, Section 5) -------------------------------------------------------

    @app.get("/api/catalogue")
    def get_catalogue() -> dict[str, Any]:
        return catalogue_json()

    @app.post("/api/assistant")
    async def ask_assistant(
        request: Request, caller: AuthenticatedCaller, body: JsonBody = None
    ) -> dict[str, Any]:
        fields = _fields(body)
        text, shown = fields.get("text"), fields.get("shown", [])
        outcome: Basket | Choice | Refusal
        if "wish" in fields:
            wish = None if "text" in fields else wishes.read(fields["wish"])
            if wish is None:
                raise ApiError(422, "invalid_wish")
            outcome = wishes.choose(wish)
        # Before the adapter: a text UTF-8 cannot encode would fail in its client.
        elif not proposals.valid_text(text):
            raise ApiError(422, "invalid_text")
        elif not proposals.valid_shown(shown):
            raise ApiError(422, "invalid_shown")
        else:
            outcome = await context(request).model.take_order(text, shown)
        if isinstance(outcome, Choice):
            log.info("assistant: user %d has a choice of products", caller.user_id)
            return choice_json(outcome)
        if isinstance(outcome, Refusal):
            log.info("assistant: user %d was refused, %s", caller.user_id, outcome.code)
            return {"refusal": outcome.code, "reason": outcome.reason}
        log.info("assistant: user %d has a basket", caller.user_id)
        return {"lines": [basket_line_json(line) for line in outcome.lines]}

    @app.post("/api/orders", status_code=201)
    def make_order(request: Request, body: JsonBody = None) -> dict[str, Any]:
        caller = authenticate(request)
        held = context(request)
        check_consent(held.store, caller)
        try:
            lines, recipient = orders.read(_fields(body))
        except orders.OrderRefusedError as refusal:
            raise ApiError(422, refusal.code) from None
        order = held.store.make_order(
            caller.user_id, proposals.new_proposal_id(), lines, recipient, proposals.LIFETIME_S
        )
        if order is None:
            raise ApiError(401, "unauthenticated", end_session=True)
        log.info("order: user %d has an order", caller.user_id)
        return order_json(order)

    @app.get("/api/orders")
    def list_orders(request: Request) -> dict[str, Any]:
        caller = authenticate(request)
        held = context(request)
        look_up_all(held.store, held.events, held.store.not_ended(caller.user_id))
        return {"orders": [order_json(order) for order in held.store.orders(caller.user_id)]}

    @app.get("/api/orders/{order_id}")
    def get_order(order_id: str, request: Request) -> dict[str, Any]:
        caller = authenticate(request)
        held = context(request)
        # As for a run: an id no order can have is unknown before Postgres is asked, and the
        # order is read with the session's user.
        if not orders.is_order_id(order_id):
            raise ApiError(404, "not_found")
        order = held.store.order(caller.user_id, order_id)
        if order is not None and order.run is not None and order.run.status in NOT_ENDED:
            look_up(held.store, held.events, order.run.run_id)
            order = held.store.order(caller.user_id, order_id)
        if order is None:
            raise ApiError(404, "not_found")
        entries = [] if order.run is None else held.store.ledger(order.run.run_id)
        return {**order_json(order), "ledger": [entry_json(entry) for entry in entries]}

    @app.post("/api/orders/{order_id}/confirm", status_code=202)
    def confirm_order(order_id: str, request: Request) -> dict[str, str]:
        """Nothing of the request's body is read: the amount and the recipient are the order's,
        the fix and the failure the user's settings."""
        caller = authenticate(request)
        held = context(request)
        if not orders.is_order_id(order_id):
            raise ApiError(404, "not_found")
        # Before the transaction, which holds the run lock and must not wait for the agent host.
        look_up_all(held.store, held.events, held.store.not_ended())
        run_id = proposals.new_run_id()
        try:
            confirmed = held.store.confirm(caller.user_id, order_id, run_id)
        except ConfirmRefusedError as refusal:
            raise ApiError(CONFIRM_STATUS[refusal.code], refusal.code) from None
        # The row is committed. This is the only call that sends a run, and it is reached once
        # for an order: a second confirmation was refused above, by the store.
        held.start(
            RunConfig(
                run_id=run_id,
                durability="sync",
                fault=confirmed.fault,
                fix=confirmed.fix,
                amount_cents=confirmed.amount_cents,
                recipient=confirmed.recipient,
            )
        )
        log.info("confirm: user %d started run %s", caller.user_id, run_id)
        return {"run_id": run_id}

    @app.get("/api/statement")
    def get_statement(request: Request) -> dict[str, Any]:
        caller = authenticate(request)
        charges = context(request).store.statement(caller.user_id)
        return {
            "lines": [charge_json(charge) for charge in charges],
            "total_cents": sum(charge.amount_cents for charge in charges),
        }

    # --- the operations page (ADR 0013, Section 8) --------------------------------------------

    @app.get("/api/operations/settings")
    def get_settings(request: Request) -> dict[str, str]:
        caller = authenticate(request)
        return settings_json(context(request).store.settings(caller.user_id))

    @app.patch("/api/operations/settings")
    def change_settings(request: Request, body: JsonBody = None) -> dict[str, str]:
        caller = authenticate(request)
        held = context(request)
        check_consent(held.store, caller)
        try:
            fix, next_fault = operations.read(body)
        except operations.ChangeRefusedError as refusal:
            raise ApiError(422, refusal.code) from None
        changed = held.store.change_settings(caller.user_id, fix, next_fault)
        if changed is None:
            raise ApiError(401, "unauthenticated", end_session=True)
        log.info("settings: user %d changed them", caller.user_id)
        return settings_json(changed)

    @app.get("/api/operations/orders/{order_id}/timeline")
    def get_timeline(order_id: str, request: Request) -> dict[str, Any]:
        caller = authenticate(request)
        held = context(request)
        if not orders.is_order_id(order_id):
            raise ApiError(404, "not_found")
        order = held.store.order(caller.user_id, order_id)
        if order is None:
            raise ApiError(404, "not_found")
        run = order.run
        if run is None:
            return timeline_json(order_id, None, timeline.Timeline((), ()))
        run_id = run.run_id
        events = read_events(held.events, run_id)
        if run.status in NOT_ENDED:
            # One reading serves the lookup and the story. The order is read again whoever wrote
            # the end; when it was the wait for the run's answer, these events are too old.
            if events is not None:
                record_end(held.store, run_id, events)
            order = held.store.order(caller.user_id, order_id)
            if order is None or order.run is None:
                raise ApiError(404, "not_found")
            run = order.run
            stale = events is not None and end_of(events) is None
            if stale and run.status not in NOT_ENDED:
                events = read_events(held.events, run_id)
        entries, known_at = held.store.ledger(run_id), held.store.charge_known_at(run_id)
        return timeline_json(order_id, run, timeline.tell(run, entries, known_at, events))

    @app.get("/api/operations/comparison")
    def get_comparison(request: Request) -> dict[str, Any]:
        caller = authenticate(request)
        store = context(request).store
        look_up_all(store, context(request).events, store.not_ended(caller.user_id))
        # The orders first: a run that has ended by then has all the charges it will get.
        confirmed = store.orders(caller.user_id)
        return comparison_json(operations.compare(confirmed, store.statement(caller.user_id)))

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
