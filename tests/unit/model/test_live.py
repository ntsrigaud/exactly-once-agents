"""The live model's adapter, `eoa.model.live.LiveChatModel` (ticket 5.4, #168; ADR 0012,
Section 9), against a stub of the model service's HTTP interface: its route, its bounds and its
warm-up. What becomes of a typed order is `test_live_order.py`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import httpx
import pytest
from model_stub import URL, declining, serving

from eoa.model import live, order
from eoa.model.live import LiveChatModel

TEXT = "is the dark roast fresh?"  # a plain order would be read although the model declines


def ask(model: LiveChatModel) -> None:
    assert asyncio.run(model.take_order(TEXT)) == order.Refusal("declined")


class Recorder:
    """A stub server that records each request and answers every one with `reply`."""

    def __init__(self, reply: Any) -> None:
        self.reply = reply
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json=self.reply)


def test_a_base_url_with_a_trailing_slash_is_the_same_route() -> None:
    server = Recorder(declining())
    ask(LiveChatModel(base_url=URL + "/", transport=httpx.MockTransport(server)))
    assert str(server.requests[0].url) == URL + "/v1/chat/completions"


# --- Time (AC4) ----------------------------------------------------------------------------------


def test_the_bounds_are_two_seconds_to_connect_and_180_in_all() -> None:
    assert live.CONNECT_TIMEOUT_S == 2.0
    assert live.TOTAL_TIMEOUT_S == 180.0
    model = LiveChatModel(base_url=URL)
    assert (model.connect_timeout_s, model.total_timeout_s) == (2.0, 180.0)


def test_the_connect_bound_is_never_longer_than_the_whole_calls() -> None:
    server = Recorder(declining())
    ask(serving(server, total_timeout_s=1.5))
    assert server.requests[0].extensions["timeout"]["connect"] == 1.5


# --- The warm-up (#190) ---------------------------------------------------------------------------


def warm_up(model: LiveChatModel, caplog: pytest.LogCaptureFixture) -> str:
    """Warm `model` up: the one line it logged."""
    caplog.clear()
    caplog.set_level(logging.INFO, logger="eoa.model.live")
    asyncio.run(model.warm_up())
    (record,) = [each for each in caplog.records if each.name == "eoa.model.live"]
    return record.getMessage()


def test_the_warm_up_is_the_assistants_own_request_with_an_answer_of_one_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    server = Recorder(declining())
    assert re.fullmatch(r"warm-up done seconds=\d+\.\d{3}", warm_up(serving(server), caplog))
    (request,) = server.requests
    assert str(request.url) == URL + "/v1/chat/completions"
    sent = json.loads(request.content)
    user_s = order.request_body("two bags of dark roast")
    # All that comes before the user's own text is the same, so the server can reuse it.
    assert (sent["messages"][0], sent["tools"]) == (user_s["messages"][0], user_s["tools"])
    assert sent == {**order.request_body(live.WARM_UP_TEXT), "max_tokens": 1}
    # The text is fixed: it holds nothing that looks like a user's quantity or address.
    assert not re.search(r"[\d@]", live.WARM_UP_TEXT)


def test_the_warm_up_has_a_bound_of_its_own() -> None:
    assert live.WARM_UP_TIMEOUT_S == 150.0
    server = Recorder(declining())
    asyncio.run(serving(server).warm_up())
    assert server.requests[0].extensions["timeout"] == {
        "connect": 2.0,
        "read": 150.0,
        "write": 150.0,
        "pool": 150.0,
    }


def test_a_warm_up_that_fails_is_one_line_and_raises_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        raise AssertionError("the bound did not end the warm-up")

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("the driver's words", request=request)

    for model, outcome in (
        (serving({"error": "the server's words"}, status=500), "model_error"),
        (serving(refused), "model_unavailable"),
        (serving(slow, warm_up_timeout_s=0.05), "model_timeout"),
        # An address that is none is not a transport's failure: named by its class alone.
        (LiveChatModel(base_url="http://llm.test:port"), "InvalidURL"),
    ):
        line = warm_up(model, caplog)
        assert re.fullmatch(rf"warm-up {outcome} seconds=\d+\.\d{{3}}", line), line
