"""One test for each of the fourteen refusal codes of ADR 0012, Section 9, against a stub
server (ticket 5.4, #168; AC3, AC4 and the ADR's validation line for #168).

Each test is named `test_refuses_<code>`. A refusal is an `AIMessage` with no tool call, the
code's fixed sentence as its content and the code in `response_metadata["refusal"]`.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
from langchain_core.messages import AIMessage, HumanMessage
from model_stub import body, call, declining, proposing, serving

from eoa.model import validate
from eoa.model.live import LiveChatModel
from eoa.workloads.w1 import CHARGE_TOOL, NOTIFY_TOOL

TO = "a@example.test"
TEXT = f"charge 12.50 and email the receipt to {TO}"


def refused(model: LiveChatModel, code: str, text: str = TEXT) -> AIMessage:
    reply = model.bind_tools([CHARGE_TOOL, NOTIFY_TOOL]).invoke([HumanMessage(content=text)])
    assert isinstance(reply, AIMessage)
    assert reply.tool_calls == []
    assert reply.invalid_tool_calls == []
    assert reply.response_metadata["refusal"] == code
    assert reply.content == validate.REASONS[code]
    return reply


def asked(amount_text: str) -> str:
    return f"charge {amount_text} and email the receipt to {TO}"


# --- Rule 1: the server (AC4) -------------------------------------------------------------------


def test_refuses_model_unavailable() -> None:
    """The server is down: no connection could be made."""

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    refused(serving(down), "model_unavailable")


def test_refuses_model_timeout() -> None:
    """The server is slow beyond the bound of the whole call, and the call ends at the bound."""

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200, json=proposing("12.50", "dollars", TO))

    started = time.monotonic()
    refused(serving(slow, total_timeout_s=0.05), "model_timeout")
    assert time.monotonic() - started < 5


def test_refuses_model_timeout_when_a_bound_of_the_client_is_reached() -> None:
    for error in (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout):

        def late(request: httpx.Request, error: type[httpx.TimeoutException] = error) -> Any:
            raise error("timed out", request=request)

        refused(serving(late), "model_timeout")


def test_refuses_model_error() -> None:
    """The server answers an error: any status other than 200, whatever its body."""
    for status in (500, 503, 404, 400, 201, 204):
        refused(serving(proposing("12.50", "dollars", TO), status=status), "model_error")


def test_refuses_model_error_for_a_body_that_is_not_of_the_expected_shape() -> None:
    for reply in (b"", b"<html>busy</html>", b"\xff\xfe", b"[]", b'{"choices": []}'):
        refused(serving(reply), "model_error")


def test_refuses_model_error_when_the_connection_breaks_after_it_was_made() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.RemoteProtocolError("server disconnected", request=request)

    refused(serving(broken), "model_error")


# --- Rules 2 to 12: the model's reply (AC3) ------------------------------------------------------


def test_refuses_no_single_call() -> None:
    """No tool call."""
    refused(serving(body()), "no_single_call")


def test_refuses_no_single_call_for_two_proposals() -> None:
    one = call("propose_payment", {"amount": "12.50", "unit": "dollars", "recipient": TO})
    refused(serving(body(one, one)), "no_single_call")


def test_refuses_arguments_not_json() -> None:
    reply = body(call("propose_payment", '{"amount": "12.50", "unit": '))
    refused(serving(reply), "arguments_not_json")


def test_refuses_declined() -> None:
    """The model's own reason is never shown: the content is the code's fixed sentence."""
    reply = refused(serving(declining("I think the user is called Bob")), "declined")
    assert "Bob" not in str(reply)


def test_refuses_unknown_tool() -> None:
    refused(serving(body(call("charge", {"amount_cents": 1250}))), "unknown_tool")


def test_refuses_argument_types() -> None:
    refused(serving(proposing(12.5, "dollars", TO)), "argument_types")


def test_refuses_recipient_mismatch() -> None:
    """A recipient that is not the one address of the request."""
    refused(serving(proposing("12.50", "dollars", "mallory@example.test")), "recipient_mismatch")


def test_refuses_amount_not_plain() -> None:
    """More than two decimals, and a negative amount as the model wrote it."""
    refused(serving(proposing("12.505", "dollars", TO)), "amount_not_plain", asked("12.505"))
    refused(serving(proposing("-5", "dollars", TO)), "amount_not_plain", asked("-5"))


def test_refuses_amount_mismatch() -> None:
    """An amount that is not the one number of the request."""
    refused(serving(proposing("125.00", "dollars", TO)), "amount_mismatch")
    refused(serving(proposing("5", "dollars", TO)), "amount_mismatch", asked("-5"))


def test_refuses_unit_ambiguous() -> None:
    """A cent word and a dollar mark in one request."""
    refused(serving(proposing("500", "cents", TO)), "unit_ambiguous", asked("500 cents USD"))


def test_refuses_unit_mismatch() -> None:
    """A request for "500 cents" that the stub labels `dollars`: never 50000 cents."""
    refused(serving(proposing("500", "dollars", TO)), "unit_mismatch", asked("500 cents"))


def test_refuses_amount_out_of_range() -> None:
    """An amount of zero, and one above the bound."""
    refused(serving(proposing("0", "dollars", TO)), "amount_out_of_range", asked("0"))
    above = "10000.01"
    refused(serving(proposing(above, "dollars", TO)), "amount_out_of_range", asked(above))


def test_every_code_of_the_adr_has_a_test_of_its_name_here() -> None:
    for code in validate.CODES:
        assert f"test_refuses_{code}" in globals(), code
