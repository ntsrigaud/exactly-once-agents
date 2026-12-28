"""The ordering assistant over the live model's transport, `LiveChatModel.take_order` (ticket
5c.1, #203, AC5): the route, the bounds, the codes of a service that fails and the log of a
payment request hold for an order, and the payment request is unchanged.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from typing import Any

import httpx
import pytest
from langchain_core.messages import HumanMessage
from model_stub import URL, body, call, declining, proposing, serving

from eoa.model import order, validate
from eoa.model.live import LiveChatModel
from eoa.model.order import Basket, BasketLine, Refusal

TEXT = "two bags of dark roast and a stoneware mug"
FILLED = body(
    call("fill_basket", {"lines": [{"id": "dark", "qty": 2}, {"id": "mug", "qty": 1}]}),
)


def take(model: LiveChatModel, text: str = TEXT) -> Basket | Refusal:
    return asyncio.run(model.take_order(text))


def recorder(requests: list[httpx.Request], reply: Any = FILLED, status: int = 200) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json=reply)

    return handler


def test_a_typed_order_becomes_lines() -> None:
    assert take(serving(FILLED)) == Basket((BasketLine("dark", 2, ()), BasketLine("mug", 1, ())))


def test_it_sends_the_orders_request_once_to_the_same_route_within_the_same_bounds() -> None:
    requests: list[httpx.Request] = []
    take(serving(recorder(requests)))
    (request,) = requests
    assert (request.method, str(request.url)) == ("POST", URL + "/v1/chat/completions")
    assert json.loads(request.content) == order.request_body(TEXT)
    assert request.extensions["timeout"] == {
        "connect": 2.0,
        "read": 180.0,
        "write": 180.0,
        "pool": 180.0,
    }


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ConnectError, "model_unavailable"),
        (httpx.ConnectTimeout, "model_timeout"),
        (httpx.ReadTimeout, "model_timeout"),
        (httpx.RemoteProtocolError, "model_error"),
    ],
)
def test_a_service_that_fails_is_refused_with_the_codes_of_a_payment(
    error: type[httpx.TransportError], code: str
) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise error("the driver's words", request=request)

    assert take(serving(broken)) == Refusal(code)


def test_the_whole_call_ends_at_its_bound() -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        raise AssertionError("the bound did not end the call")

    started = time.monotonic()
    assert take(serving(slow, total_timeout_s=0.05)) == Refusal("model_timeout")
    assert time.monotonic() - started < 5


def test_an_error_of_the_service_is_refused_and_never_sent_again() -> None:
    for status in (201, 400, 404, 500, 503):
        requests: list[httpx.Request] = []
        assert take(serving(recorder(requests, status=status))) == Refusal("model_error")
        assert len(requests) == 1


def test_a_body_that_cannot_be_read_is_refused() -> None:
    for reply in (b"", b"<html>busy</html>", b"\xff\xfe", b"[]", b"[" * 100_000):
        assert take(serving(reply)) == Refusal("model_error")


def test_the_log_holds_the_outcome_and_the_time_and_never_the_text_or_the_reply(
    caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    text = "dark roast for the red house in Example Street"
    replies = {
        "basket": body(call("fill_basket", {"lines": [{"id": "dark", "qty": 7}]})),
        "declined": declining("the model's own words"),
        "unknown_product": body(call("fill_basket", {"lines": [{"id": "latte", "qty": 1}]})),
        "model_error": {"error": f"cannot parse {text}"},
    }
    for reply in replies.values():
        take(serving(reply), text)
    printed = capfd.readouterr()
    logged = caplog.text + printed.out + printed.err
    for value in (text, "red house", "Street", "dark", "latte", "own words", "cannot parse"):
        assert value not in logged, value
    ours = [each.getMessage() for each in caplog.records if each.name == "eoa.model.live"]
    assert len(ours) == len(replies)
    for line, outcome in zip(ours, replies, strict=True):
        assert re.fullmatch(rf"order {outcome} seconds=\d+\.\d{{3}}", line), line


# The SHA-256 of the payment's request for the text below, before the ordering assistant came: the
# recorded tables of `experiments/model/results/` are evidence for this request and no other.
PAYMENT_TEXT = "charge 12.50 and email the receipt to a@example.test"
PAYMENT_SHA256 = "744269b6d8dc94d1fb56cb3972b41ed3c083ae951c7bf8205d11a934128802e0"


def test_the_payment_request_is_unchanged() -> None:
    requests: list[httpx.Request] = []
    model = serving(recorder(requests, proposing("12.50", "dollars", "a@example.test")))
    reply = model.invoke([HumanMessage(content=PAYMENT_TEXT)])
    assert [each["name"] for each in reply.tool_calls] == ["charge", "notify"]
    sent = json.loads(requests[0].content)
    assert sent == validate.request_body(PAYMENT_TEXT)
    canonical = json.dumps(sent, sort_keys=True).encode()
    assert hashlib.sha256(canonical).hexdigest() == PAYMENT_SHA256


def test_the_warm_up_is_the_assistants() -> None:
    """Ticket 5c.3 (#205, AC8): the server has read what all orders share before the first one."""
    requests: list[httpx.Request] = []
    asyncio.run(serving(recorder(requests, declining())).warm_up())
    sent = json.loads(requests[0].content)
    assert sent["tools"] == list(order.TOOLS)
