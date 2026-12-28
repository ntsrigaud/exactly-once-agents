"""What stands before every route (ticket 5.3, #167, AC3 and AC6; ADR 0012, Sections 3 and 6).

The `Host` allowlist with its one exemption, the three forgery checks of a state-changing
request, the reply headers, and the one handler of an unhandled exception. The requests go to
the application `create_app` builds; the routes a test adds to it show what a later route gets
from the guard. Ticket 5.5 (#169, AC10) adds the size of a body, the websocket scope, and that
the guard is outermost over every route of the whole application.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from app_fakes import HOST, Api
from fastapi import WebSocket
from starlette.types import ASGIApp, Message
from starlette.websockets import WebSocketDisconnect

from eoa.app import guard, proposals, server, sessions

MARKER = "marker-7f3a-in-the-message"
FORGERY = {"error": "forgery_check_failed"}


# --- EOA_APP_HOSTS ----------------------------------------------------------------------------


def test_without_the_variable_the_hosts_are_the_default_port_s() -> None:
    assert guard.allowed_hosts({}) == frozenset({"127.0.0.1:8000", "localhost:8000"})


def test_the_variable_is_a_comma_separated_list_of_host_port_entries() -> None:
    env = {"EOA_APP_HOSTS": "127.0.0.1:9000,LOCALHOST:9000,[::1]:9000"}
    assert guard.allowed_hosts(env) == frozenset({"127.0.0.1:9000", "localhost:9000", "[::1]:9000"})


@pytest.mark.parametrize(
    "value",
    ["", "127.0.0.1", "127.0.0.1:8000,localhost", "127.0.0.1:8000, localhost:8000", ",", ":8000"],
)
def test_an_empty_variable_or_an_entry_without_its_port_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match="EOA_APP_HOSTS"):
        guard.allowed_hosts({"EOA_APP_HOSTS": value})


# --- The Host allowlist -----------------------------------------------------------------------


@pytest.mark.parametrize("host", [HOST, "localhost:8000", "LocalHost:8000"])
def test_a_request_whose_host_is_in_the_list_is_served(api: Api, host: str) -> None:
    reply = api.request("GET", "/api/consent", headers={"Host": host})
    assert reply.status_code == 200


@pytest.mark.parametrize(
    "host",
    ["evil.example", "evil.example:8000", "127.0.0.1", "127.0.0.1:8001", "localhost"],
)
@pytest.mark.parametrize("method", ["GET", "POST", "HEAD", "DELETE"])
def test_a_request_whose_host_is_not_in_eoa_app_hosts_is_refused(
    api: Api, host: str, method: str
) -> None:
    reply = api.request(method, "/api/consent", headers={"Host": host})
    assert reply.status_code == 400
    if method != "HEAD":
        assert reply.json() == {"error": "bad_host"}


def test_a_host_without_a_port_is_compared_as_if_it_ended_with_80() -> None:
    api = Api(hosts=frozenset({"localhost:80"}))
    assert api.request("GET", "/api/consent", headers={"Host": "localhost"}).status_code == 200
    assert api.request("GET", "/api/consent", headers={"Host": "localhost:80"}).status_code == 200
    assert api.request("GET", "/api/consent", headers={"Host": HOST}).status_code == 400


@pytest.mark.parametrize("path", ["/health", "/health?x=1"])
def test_get_health_is_not_refused_for_its_host(api: Api, path: str) -> None:
    reply = api.request("GET", path, headers={"Host": "evil.example"})
    assert (reply.status_code, reply.json()) == (200, {"status": "ok"})
    # It reads no cookie and sets none: the body says the same to whoever asks.
    alice = api.user("alice")
    again = api.request("GET", path, user=alice, headers={"Host": "evil.example"})
    assert again.content == reply.content
    assert "set-cookie" not in again.headers


def test_get_health_is_503_when_the_store_does_not_answer(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api.store, "ready", lambda: False)
    reply = api.request("GET", "/health")
    assert (reply.status_code, reply.json()) == (503, {"error": "unavailable"})


@pytest.mark.parametrize("method", ["HEAD", "POST", "PUT", "DELETE"])
def test_health_by_any_other_method_is_refused_for_its_host(api: Api, method: str) -> None:
    reply = api.request(method, "/health", headers={"Host": "evil.example"})
    assert reply.status_code == 400


@pytest.mark.parametrize("path", ["/health/", "/healthz", "/api/health"])
def test_only_that_exact_path_is_exempt(api: Api, path: str) -> None:
    assert api.request("GET", path, headers={"Host": "evil.example"}).status_code == 400


# --- The forgery checks -----------------------------------------------------------------------


def changing_route(api: Api) -> list[str]:
    """A route of each state-changing method that records each request that reaches it."""
    reached: list[str] = []

    @api.app.api_route("/api/change", methods=["POST", "PUT", "PATCH", "DELETE"])
    def change() -> dict[str, str]:
        reached.append("change")
        return {"status": "changed"}

    return reached


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_a_state_changing_request_with_the_proof_is_served(api: Api, method: str) -> None:
    reached = changing_route(api)
    user = api.user("alice")
    assert api.request(method, "/api/change").status_code == 200
    assert api.request(method, "/api/change", user=user).status_code == 200
    with_origin = {"Origin": f"http://{HOST}", "Content-Type": "application/json; charset=utf-8"}
    assert api.request(method, "/api/change", user=user, headers=with_origin).status_code == 200
    assert len(reached) == 3


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    "content_type",
    ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data", ""],
)
def test_a_state_changing_request_whose_content_type_is_not_json_is_refused(
    api: Api, method: str, content_type: str
) -> None:
    reached = changing_route(api)
    reply = api.request(method, "/api/change", headers={"Content-Type": content_type})
    assert (reply.status_code, reply.json()) == (403, FORGERY)
    assert reached == []


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.example",
        "http://127.0.0.1:8001",
        "http://127.0.0.1",
        "https://127.0.0.1:8000.evil.example",
        "null",
        "",
    ],
)
def test_a_state_changing_request_whose_origin_is_not_its_host_is_refused(
    api: Api, origin: str
) -> None:
    reached = changing_route(api)
    reply = api.request("POST", "/api/change", headers={"Origin": origin})
    assert (reply.status_code, reply.json()) == (403, FORGERY)
    assert reached == []


def test_an_origin_of_the_other_allowed_name_is_not_the_request_s_host(api: Api) -> None:
    reached = changing_route(api)
    reply = api.request("POST", "/api/change", headers={"Origin": "http://localhost:8000"})
    assert reply.status_code == 403
    same = {"Origin": "http://localhost:8000", "Host": "localhost:8000"}
    assert api.request("POST", "/api/change", headers=same).status_code == 200
    assert reached == ["change"]


@pytest.mark.parametrize("header", [None, "", "0" * 64, "another"])
def test_a_state_changing_request_with_a_session_and_without_its_forgery_value_is_refused(
    api: Api, header: str | None
) -> None:
    reached = changing_route(api)
    user = api.user("alice")
    other = api.user("bob")
    headers = {"Cookie": f"{sessions.COOKIE}={user.token}"}
    if header is not None:
        headers[sessions.CSRF_HEADER] = other.csrf if header == "another" else header
    reply = api.request("POST", "/api/change", headers=headers)
    assert (reply.status_code, reply.json()) == (403, FORGERY)
    assert reached == []


def test_the_forgery_checks_refuse_before_anything_changes(api: Api) -> None:
    user = api.user("alice")
    cookie = {"Cookie": f"{sessions.COOKIE}={user.token}"}
    # Without the header the logout is refused, and the session is still there.
    assert api.request("POST", "/api/logout", headers=cookie).status_code == 403
    assert api.request("GET", "/api/session", user=user).status_code == 200
    # A registration sent as a form writes nothing.
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    assert api.request("POST", "/api/register", headers=form).status_code == 403
    assert [held.username for held in api.store.users.values()] == ["alice"]


def test_a_get_needs_no_proof(api: Api) -> None:
    user = api.user("alice")
    cookie = {"Cookie": f"{sessions.COOKIE}={user.token}", "Origin": "http://evil.example"}
    assert api.request("GET", "/api/session", headers=cookie).status_code == 200


def test_the_api_answers_no_preflight_and_sends_no_cors_header(api: Api) -> None:
    preflight = {"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"}
    reply = api.request("OPTIONS", "/api/login", headers=preflight)
    assert reply.status_code == 405
    assert not [name for name in reply.headers if name.lower().startswith("access-control-")]


# --- The size of a body (#169, AC10) ------------------------------------------------------------

TOO_LARGE = {"error": "too_large"}


def asgi_request(
    app: ASGIApp, chunks: list[bytes], headers: dict[str, str], method: str = "POST"
) -> tuple[int, bytes, int]:
    """One request given to `app` chunk by chunk: the status, the reply, the chunks read."""
    sent: list[Message] = []
    read = 0

    async def receive() -> Message:
        nonlocal read
        if read == len(chunks):
            return {"type": "http.disconnect"}
        read += 1
        more = read < len(chunks)
        return {"type": "http.request", "body": chunks[read - 1], "more_body": more}

    async def send(message: Message) -> None:
        sent.append(message)

    given = {"host": HOST, "content-type": "application/json", **headers}
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": "/api/login",
        "raw_path": b"/api/login",
        "query_string": b"",
        "headers": [(name.encode(), value.encode()) for name, value in given.items()],
    }
    asyncio.run(app(scope, receive, send))
    body = b"".join(message.get("body", b"") for message in sent)
    return sent[0]["status"], body, read


def test_a_body_whose_length_is_above_the_limit_is_refused_before_it_is_read(api: Api) -> None:
    chunks = [b"x" * guard.BODY_MAX, b"x"]
    length = {"content-length": str(guard.BODY_MAX + 1)}
    status, body, read = asgi_request(api.app, chunks, length)
    assert (status, json.loads(body), read) == (413, TOO_LARGE, 0)


def test_a_body_that_names_no_length_is_refused_once_it_is_above_the_limit(api: Api) -> None:
    chunk = b"x" * (guard.BODY_MAX // 4)
    status, body, read = asgi_request(api.app, [chunk] * 100, {"transfer-encoding": "chunked"})
    assert (status, json.loads(body)) == (413, TOO_LARGE)
    assert read == 5, "the rest of the body is not read"


def test_a_body_that_lies_about_its_length_is_held_to_the_limit_too(api: Api) -> None:
    chunk = b"x" * (guard.BODY_MAX // 4)
    status, _, read = asgi_request(api.app, [chunk] * 100, {"content-length": "10"})
    assert (status, read) == (413, 5)


def test_a_body_at_the_limit_reaches_its_route_whole(api: Api) -> None:
    alice = api.user("alice")
    head = json.dumps({"username": alice.username, "password": alice.password})[:-1]
    padded = head + " " * (guard.BODY_MAX - len(head) - 1) + "}"
    assert len(padded) == guard.BODY_MAX
    half = guard.BODY_MAX // 2
    chunks = [padded[:half].encode(), b"", padded[half:].encode()]
    length = {"content-length": str(guard.BODY_MAX)}
    status, body, read = asgi_request(api.app, chunks, length)
    assert (status, read) == (200, 3)
    assert json.loads(body)["username"] == "alice"


def test_the_limit_holds_the_largest_request_the_application_takes() -> None:
    # 500 characters of a request's text, each written as two escapes of 6 characters.
    largest = json.dumps({"text": "\U0001f600" * proposals.TEXT_MAX})
    assert len(largest) < guard.BODY_MAX == 16384


def test_a_length_that_is_no_number_is_refused(api: Api) -> None:
    for value in ("-1", "ten", "1e9", "\u00b2"):
        headers = {"content-length": value}
        status, body, read = asgi_request(api.app, [b"{}"], headers)
        assert (status, json.loads(body), read) == (413, TOO_LARGE, 0), value


def test_the_checks_before_a_body_come_first(api: Api) -> None:
    big = {"content-length": str(guard.BODY_MAX + 1)}
    assert asgi_request(api.app, [b"x"], {**big, "host": "evil.example"})[0] == 400
    assert asgi_request(api.app, [b"x"], {**big, "content-type": "text/plain"})[0] == 403
    # The body of a request that takes none is refused by its length as well.
    assert asgi_request(api.app, [b"x"], big, method="GET")[0] == 413


# --- The guard is outermost, and takes HTTP alone (#169, AC10) ----------------------------------


def paths(api: Api) -> list[tuple[str, str]]:
    """Every route of the whole application, as a method and a path to ask for."""
    found = []
    for route in api.app.routes:
        path = getattr(route, "path", "")
        for method in sorted(getattr(route, "methods", None) or []):
            ids = {"run_id": "app-1", "proposal_id": "0" * 32, "order_id": "0" * 32}
            found.append((method, path.format(**ids)))
    return found


def test_the_guard_is_the_one_and_outermost_middleware_of_the_whole_application(api: Api) -> None:
    assert [held.cls for held in api.app.user_middleware] == [guard.Guard]
    asked = paths(api)
    for route in (
        ("GET", "/health"),
        ("POST", "/api/proposals"),
        ("POST", f"/api/proposals/{'0' * 32}/confirm"),
        ("POST", "/api/assistant"),
        ("POST", "/api/orders"),
        ("POST", f"/api/orders/{'0' * 32}/confirm"),
        ("GET", "/api/statement"),
        ("PATCH", "/api/operations/settings"),
        ("GET", f"/api/operations/orders/{'0' * 32}/timeline"),
        ("GET", "/api/operations/comparison"),
        ("GET", "/api/runs"),
    ):
        assert route in asked
    for method, path in asked:
        reply = api.request(method, path, headers={"Host": "evil.example"})
        expected = 200 if (method, path) == ("GET", "/health") else 400
        assert reply.status_code == expected, (method, path)
        assert reply.headers["x-content-type-options"] == "nosniff", (method, path)


def test_a_websocket_is_refused_and_reaches_no_route(api: Api) -> None:
    reached: list[str] = []

    @api.app.websocket("/ws")
    async def socket_route(websocket: WebSocket) -> None:
        reached.append("ws")
        await websocket.accept()

    for path in ("/ws", "/api/session", "/"):
        with (
            pytest.raises(WebSocketDisconnect) as refused,
            api.client.websocket_connect(path, headers={"Host": HOST}),
        ):
            pass
        assert refused.value.code == 1008
    assert reached == []


# --- The reply headers ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "host", "status"),
    [
        ("GET", "/api/consent", HOST, 200),
        ("GET", "/api/session", HOST, 401),
        ("GET", "/api/nothing", HOST, 404),
        ("GET", "/api/consent", "evil.example", 400),
        ("POST", "/api/login", HOST, 401),
    ],
)
def test_every_reply_carries_the_headers_and_every_api_reply_no_store(
    api: Api, method: str, path: str, host: str, status: int
) -> None:
    reply = api.request(method, path, headers={"Host": host})
    assert reply.status_code == status
    assert reply.headers["content-security-policy"] == (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    assert reply.headers["x-content-type-options"] == "nosniff"
    assert reply.headers["referrer-policy"] == "no-referrer"
    assert reply.headers["cache-control"] == "no-store"


def test_a_reply_outside_the_api_carries_the_headers_without_no_store(api: Api) -> None:
    reply = api.request("GET", "/nothing")
    assert reply.status_code == 404
    assert reply.headers["x-content-type-options"] == "nosniff"
    assert "cache-control" not in reply.headers


# --- The one handler of an unhandled exception -------------------------------------------------


def failing_route(api: Api) -> None:
    @api.app.get("/api/fails")
    def fails() -> dict[str, str]:
        raise RuntimeError(f"the message holds {MARKER}")


def test_an_unhandled_exception_is_answered_500_internal_and_logged_by_class_and_route(
    api: Api, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    failing_route(api)
    with caplog.at_level(logging.DEBUG):
        reply = api.request("GET", "/api/fails")
    assert (reply.status_code, reply.json()) == (500, {"error": "internal"})
    assert reply.headers["cache-control"] == "no-store"
    captured = capsys.readouterr()
    output = caplog.text + captured.out + captured.err
    assert "unhandled RuntimeError in GET fails" in output
    assert MARKER not in output
    assert "Traceback" not in output
    assert MARKER not in reply.text


def test_an_exception_of_the_guard_s_own_checks_is_answered_the_same_way(
    api: Api, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(token: str, value: str | None) -> bool:
        raise RuntimeError(f"the message holds {MARKER}")

    user = api.user("alice")
    monkeypatch.setattr(sessions, "csrf_matches", fails)
    with caplog.at_level(logging.DEBUG):
        reply = api.request("POST", "/api/logout", user=user)
    assert (reply.status_code, reply.json()) == (500, {"error": "internal"})
    assert "unhandled RuntimeError in POST no route" in caplog.text
    assert MARKER not in caplog.text


def get_under_uvicorn(guarded: bool) -> httpx.Response:
    """`GET /api/fails` of an application served as the process serves it (`server.config`),
    on a port of this host; without the guard when `guarded` is false."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    api = Api(hosts=frozenset({f"127.0.0.1:{port}"}))
    failing_route(api)
    if not guarded:
        api.app.user_middleware.clear()
    running = uvicorn.Server(server.config(api.app, "127.0.0.1", port))
    thread = threading.Thread(target=running.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not running.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert running.started, "uvicorn did not start"
        return httpx.get(f"http://127.0.0.1:{port}/api/fails", timeout=10)
    finally:
        running.should_exit = True
        thread.join(timeout=10)
        listener.close()


def test_under_uvicorn_an_unhandled_exception_prints_no_traceback_and_no_message(
    capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        reply = get_under_uvicorn(guarded=True)
    assert (reply.status_code, reply.json()) == (500, {"error": "internal"})
    captured = capfd.readouterr()
    output = captured.out + captured.err + caplog.text
    assert "unhandled RuntimeError in GET fails" in output
    assert MARKER not in output
    assert "Traceback" not in output


def test_without_the_guard_the_server_would_print_the_traceback_with_the_message(
    capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """The fact the handler exists for: left alone, the server logs the traceback, whose last
    line is the message. ADR 0012 states it as recalled; this test is the evidence."""
    with caplog.at_level(logging.DEBUG):
        reply = get_under_uvicorn(guarded=False)
    assert reply.status_code == 500
    captured = capfd.readouterr()
    output = captured.out + captured.err + caplog.text
    assert MARKER in output
    assert "Traceback" in output
