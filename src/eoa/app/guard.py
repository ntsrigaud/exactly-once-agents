"""What stands before every route (ADR 0012, Sections 3 and 6), as one ASGI middleware.

`Guard` does five things for every HTTP request, whatever route it reaches, so every route has
them without a line of its own. It lets no websocket through: the application has none.

1. **The `Host` allowlist.** A request whose `Host` is not an entry of `EOA_APP_HOSTS` is
   refused with 400 `bad_host`. `GET /health` alone is exempt, by that method and that exact
   path, whatever its query string.
2. **The forgery checks.** A `POST`, `PUT`, `PATCH` or `DELETE` is refused with 403
   `forgery_check_failed`, before it reaches a route, unless its `Content-Type` is
   `application/json`, its `Origin`, when it has one, names the request's `Host`, and, when it
   carries a session cookie, its `X-EOA-CSRF` header is that session's forgery value.
3. **The size of a body**: above `BODY_MAX` bytes a request is refused with 413 `too_large`, by
   its `Content-Length` before any of it is read, or as soon as what was read is above it.
4. **The reply headers**: the content security policy, `nosniff`, `no-referrer`, and
   `Cache-Control: no-store` on every `/api/` reply.
5. **The one handler of an unhandled exception.** It logs the exception's class and the
   route's name and nothing else, answers 500 `internal`, and does not raise it again, so
   neither the framework nor uvicorn prints a traceback, whose last line is the message.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from urllib.parse import urlsplit

from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from eoa.app import sessions

HOSTS_ENV = "EOA_APP_HOSTS"
# The value `deploy/compose.app.yaml` gives for the default published port.
DEFAULT_HOSTS = "127.0.0.1:8000,localhost:8000"
HEALTH_PATH = "/health"
STATE_CHANGING = ("POST", "PUT", "PATCH", "DELETE")
JSON_TYPE = "application/json"
API_PREFIX = "/api/"
# The largest body, in bytes. The largest request the page sends is a text of 500 characters,
# 6000 bytes when each is written as two JSON escapes.
BODY_MAX = 16384

HEADERS: tuple[tuple[str, str], ...] = (
    (
        "Content-Security-Policy",
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    ),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
)

# One entry of `EOA_APP_HOSTS`: a host, or an IPv6 address in brackets, and its port.
_ENTRY = re.compile(r"^(?:\[[0-9a-f:.]+\]|[a-z0-9.-]+):[0-9]{1,5}$")

log = logging.getLogger("eoa.app")


def allowed_hosts(env: Mapping[str, str]) -> frozenset[str]:
    """The `Host` values the application accepts: the entries of `EOA_APP_HOSTS`.

    A comma-separated list of `host:port` entries, each with its port, with no space. Unset,
    it is `DEFAULT_HOSTS`. Set and empty, or with an entry that has no port, it is refused
    with a `ValueError`, and the application does not start.
    """
    value = env.get(HOSTS_ENV)
    if value is None:
        value = DEFAULT_HOSTS
    entries = value.lower().split(",")
    for entry in entries:
        if not _ENTRY.fullmatch(entry):
            raise ValueError(
                f"{HOSTS_ENV} must be a comma-separated list of host:port entries, each with"
                " its port, with no space, and not empty"
            )
    return frozenset(entries)


def _with_port(host: str) -> str:
    """`host` in lower case, as if it ended with `:80` when it names no port."""
    host = host.lower()
    named = host.rsplit("]", 1)[-1] if host.startswith("[") else host
    return host if ":" in named else f"{host}:80"


def _origin_host(origin: str) -> str | None:
    """The `host:port` an `Origin` names; `None` when it names none (`null`, another scheme)."""
    try:
        parts = urlsplit(origin)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if port is None:
        port = 80 if parts.scheme == "http" else 443
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{host.lower()}:{port}"


def _route_name(scope: Scope) -> str:
    """The name of the route the request reached: its function's, never the request's path."""
    endpoint = scope.get("endpoint")
    return str(getattr(endpoint, "__name__", "no route"))


class _TooLargeError(Exception):
    """A body went past `BODY_MAX` bytes while it was read."""


def _length_refused(request: Request) -> bool:
    """Whether the request names a body above the limit, or a length that is no number."""
    for value in request.headers.getlist("content-length"):
        # Ten digits hold any length worth reading: a longer number is above the limit.
        if not (value.isascii() and value.isdigit() and len(value) <= 10):
            return True
        if int(value) > BODY_MAX:
            return True
    return False


async def _whole_body(receive: Receive) -> Receive:
    """Read the request's body, at most `BODY_MAX` bytes of it, and return the `receive` that
    gives it to the application. The limit is thus applied before any route runs, whatever
    length the request named, and no more than one message above it is ever held."""
    body = bytearray()
    more = True
    while more:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise ClientDisconnect
        body += message.get("body", b"")
        if len(body) > BODY_MAX:
            raise _TooLargeError
        more = message.get("more_body", False)
    given = False

    async def replay() -> Message:
        nonlocal given
        if given:
            return await receive()
        given = True
        return {"type": "http.request", "body": bytes(body), "more_body": False}

    return replay


class Guard:
    """The middleware of the module's docstring, around the application `app`."""

    def __init__(self, app: ASGIApp, hosts: frozenset[str]) -> None:
        self.app = app
        self.hosts = hosts

    def refusal(self, request: Request) -> tuple[int, str] | None:
        """The status and the code this request is refused with, before any route; or `None`."""
        hosts = request.headers.getlist("host")
        host = _with_port(hosts[0]) if len(hosts) == 1 else None
        # The path of the scope holds no query string, so `GET /health?x=1` is exempt too.
        exempt = request.method == "GET" and request.scope["path"] == HEALTH_PATH
        if not exempt and host not in self.hosts:
            return 400, "bad_host"
        if request.method not in STATE_CHANGING:
            return None
        content_type = request.headers.get("content-type", "")
        if content_type.split(";")[0].strip().lower() != JSON_TYPE:
            return 403, "forgery_check_failed"
        origin = request.headers.get("origin")
        if origin is not None and (host is None or _origin_host(origin) != host):
            return 403, "forgery_check_failed"
        token = request.cookies.get(sessions.COOKIE)
        if token and not sessions.csrf_matches(token, request.headers.get(sessions.CSRF_HEADER)):
            return 403, "forgery_check_failed"
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            # A websocket: the application has none, and a browser sends one without the checks
            # of a fetch. Closed before it is accepted, it is answered as a refused handshake.
            await send({"type": "websocket.close", "code": 1008})
            return
        request = Request(scope)
        started = False

        async def reply(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                for name, value in HEADERS:
                    headers[name] = value
                if str(scope["path"]).startswith(API_PREFIX):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        try:
            refused = self.refusal(request)
            if refused is None and _length_refused(request):
                refused = 413, "too_large"
            if refused is None and request.method in STATE_CHANGING:
                try:
                    receive = await _whole_body(receive)
                except _TooLargeError:
                    refused = 413, "too_large"
                except ClientDisconnect:
                    return
            if refused is None:
                await self.app(scope, receive, reply)
            else:
                status, code = refused
                await JSONResponse({"error": code}, status_code=status)(scope, receive, reply)
        except Exception as error:
            # The class and the route, never the message: it can hold a value (Section 6).
            log.error(
                "unhandled %s in %s %s", type(error).__name__, request.method, _route_name(scope)
            )
            if not started:
                await JSONResponse({"error": "internal"}, status_code=500)(scope, receive, reply)
