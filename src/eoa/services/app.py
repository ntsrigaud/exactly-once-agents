"""The HTTP app of a tool service (plan Section 4.2, ADR 0005): payments or email.

- `POST /effects` performs the tool call: `{"run_id": ..., "args": {...}}`, with an optional
  `Idempotency-Key` header. It commits one ledger row and replies with it. With `dedup` on for
  the run (ADR 0007, Section 4) the key is required and the call is performed once per key: a
  duplicate gets the stored reply of the first call, byte for byte (`eoa.services.dedup`).
- `GET /effects?run_id=&key=` reads back the run's committed effects of a key (`readback`).
- `PUT /runs/{run_id}/variants` sets the run's contract variants; `GET` reads them.
- `GET /health` reports the service and whether its ledger answers.

The `lost_reply` fault (T3): the run's `occurrence`-th call is committed, then the service
resets the TCP connection instead of replying (`LostReply`), so the client sees a connection
error, never a reply or an HTTP error.
"""

from __future__ import annotations

import asyncio
import socket
import struct
import threading
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from eoa.services import dedup
from eoa.services.contract import (
    EFFECTS_PATH,
    HEALTH_PATH,
    IDEMPOTENCY_HEADER,
    SERVICES,
    TOOLS,
    VARIANTS_PATH,
    Variants,
    check_run_id,
)
from eoa.services.ledger import Ledger

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# The scope key under which `LostReply` hands each request its `ReplyControl`.
REPLY_CONTROL = "eoa.reply_control"


class ChargeArgs(BaseModel):
    """The arguments of `payments.charge`, as W1's `charge` tool declares them."""

    model_config = ConfigDict(extra="forbid", strict=True)
    amount_cents: int = Field(ge=1)


class SendArgs(BaseModel):
    """The arguments of `email.send`, as W1's `notify` tool declares them."""

    model_config = ConfigDict(extra="forbid", strict=True)
    to: str = Field(min_length=1)
    subject: str
    body: str


ARGS: dict[str, type[BaseModel]] = {"payments": ChargeArgs, "email": SendArgs}


class EffectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str
    args: dict[str, Any]

    @field_validator("run_id")
    @classmethod
    def _plain_run_id(cls, value: str) -> str:
        return check_run_id(value)


class VariantsBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dedup: str = "off"
    readback: str = "off"
    fault: str = "none"
    occurrence: int = 1


@dataclass
class ReplyControl:
    """Set by the endpoint when the reply of this request must be lost."""

    lose: bool = False


class LostReply:
    """ASGI middleware: drops a reply its endpoint marked lost and resets the connection.

    The reset needs the client's TCP connection, which ASGI does not expose: it is the
    transport of the uvicorn connection whose `send` this middleware receives, so the
    middleware wraps the whole app and is served by uvicorn's h11 server (`eoa.services.server`).
    Without that transport it raises instead of replying, so the fault is never silently off.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        control = ReplyControl()

        async def hold(message: Message) -> None:
            if not control.lose:
                await send(message)

        await self.app({**scope, REPLY_CONTROL: control}, receive, hold)
        if control.lose:
            await reset_connection(send)


async def reset_connection(send: Send) -> None:
    """Close the connection behind uvicorn's `send` with a TCP reset, sending nothing."""
    cycle = getattr(send, "__self__", None)
    transport = getattr(cycle, "transport", None)
    if not isinstance(transport, asyncio.Transport):
        raise RuntimeError(
            "lost_reply: no TCP connection to reset; serve the app with"
            " eoa.services.server (uvicorn, h11)"
        )
    sock = transport.get_extra_info("socket")
    if sock is not None:
        # SO_LINGER with a zero timeout: close() sends RST, not FIN.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    transport.abort()
    # Let the loop run the connection-lost callback, so uvicorn sees the client gone.
    await asyncio.sleep(0)


class RunVariants:
    """Each run's variants, set by the harness before the run; the default otherwise."""

    def __init__(self) -> None:
        self._runs: dict[str, Variants] = {}
        self._lock = threading.Lock()

    def get(self, run_id: str) -> Variants:
        with self._lock:
            return self._runs.get(run_id, Variants())

    def set(self, run_id: str, variants: Variants) -> None:
        with self._lock:
            self._runs[run_id] = variants


def create_app(service: str, ledger: Ledger, dedup_wait_s: float = dedup.DEDUP_WAIT_S) -> ASGIApp:
    """The app of service `service` (`payments` or `email`), recording into `ledger`.

    `dedup_wait_s` bounds the wait of a duplicate for a key in flight; the services run with
    the default, and only a test gives another.
    """
    if service not in SERVICES:
        raise ValueError(f"no service {service!r}; the services are {SERVICES}")
    tool = TOOLS[service]
    args_model = ARGS[service]
    runs = RunVariants()
    app = FastAPI(title=f"eoa {service}", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get(HEALTH_PATH)
    def health() -> JSONResponse:
        try:
            ledger.ping()
        except Exception as error:  # any failure to reach the ledger makes the service unhealthy
            return JSONResponse(
                status_code=503,
                content={
                    "service": service,
                    "tool": tool,
                    "status": "unavailable",
                    "error": str(error),
                },
            )
        return JSONResponse(content={"service": service, "tool": tool, "status": "ok"})

    def lose_reply(request: Request) -> None:
        control = request.scope.get(REPLY_CONTROL)
        if not isinstance(control, ReplyControl):
            raise RuntimeError("lost_reply: the app is not wrapped in LostReply")
        control.lose = True

    def perform_once(
        request: Request, run_id: str, args: dict[str, Any], key: str | None, variants: Variants
    ) -> Response:
        """`dedup` on: the answers of ADR 0007 that follow the two 422 of validation."""
        if not key:
            raise HTTPException(status_code=400, detail={"error": "missing_key"})
        try:
            outcome = dedup.perform(ledger, run_id, args, key, variants, dedup_wait_s)
        except dedup.InFlightError:
            raise HTTPException(status_code=409, detail={"error": "in_flight"}) from None
        except dedup.KeyReusedError:
            raise HTTPException(status_code=422, detail={"error": "key_reused"}) from None
        # The transaction has committed: the key is done when a lost reply resets the connection.
        if outcome.lost:
            lose_reply(request)
        return Response(content=outcome.reply, media_type="application/json")

    # The model of the reply is the one v0.1.0's return type gave; a stored reply is sent as is.
    @app.post(EFFECTS_PATH, response_model=dict[str, Any])
    def perform(
        body: EffectRequest,
        request: Request,
        key: Annotated[str | None, Header(alias=IDEMPOTENCY_HEADER)] = None,
    ) -> dict[str, Any] | Response:
        try:
            args = args_model.model_validate(body.args).model_dump()
        except ValidationError as error:
            raise HTTPException(status_code=422, detail=error.errors(include_url=False)) from None
        variants = runs.get(body.run_id)
        if variants.dedup == "on":
            return perform_once(request, body.run_id, args, key, variants)
        effect = ledger.record(body.run_id, args, key)
        if variants.fault == "lost_reply" and ledger.count(body.run_id) == variants.occurrence:
            lose_reply(request)
        return effect.to_json()

    @app.get(EFFECTS_PATH)
    def read_back(run_id: str, key: str) -> dict[str, Any]:
        if runs.get(run_id).readback != "on":
            raise HTTPException(status_code=404, detail=f"readback is off for run {run_id}")
        return {"effects": [effect.to_json() for effect in ledger.effects(run_id, key)]}

    @app.get(VARIANTS_PATH)
    def get_variants(run_id: str) -> dict[str, Any]:
        return runs.get(check_path_run_id(run_id)).to_json()

    @app.put(VARIANTS_PATH)
    def put_variants(run_id: str, body: VariantsBody) -> dict[str, Any]:
        try:
            variants = Variants.from_json(body.model_dump())
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        runs.set(check_path_run_id(run_id), variants)
        return variants.to_json()

    return LostReply(app)


def check_path_run_id(run_id: str) -> str:
    try:
        return check_run_id(run_id)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
