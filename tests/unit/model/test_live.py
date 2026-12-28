"""The live model's adapter, `eoa.model.live.LiveChatModel` (ticket 5.4, #168; ADR 0012,
Section 9), against a stub of the model service's HTTP interface: what it sends, what a
proposal is, its bounds, and what it logs. The refusals are `test_live_refusals.py`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import httpx
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from model_stub import URL, declining, proposing, serving

from eoa.model import live, order, validate
from eoa.model.live import LiveChatModel
from eoa.workloads import w1
from eoa.workloads.w1 import CHARGE_TOOL, NOTIFY_TOOL

TO = "grace.hopper@example.test"
TEXT = f"I need to charge 3.05; send confirmation to {TO}"
TOOLS = [CHARGE_TOOL, NOTIFY_TOOL]


def ask(model: LiveChatModel, text: str = TEXT) -> AIMessage:
    reply = model.bind_tools(TOOLS).invoke([HumanMessage(content=text)])
    assert isinstance(reply, AIMessage)
    return reply


def test_is_a_langchain_chat_model() -> None:
    assert isinstance(LiveChatModel(base_url=URL), BaseChatModel)


# --- bind_tools (AC2) ----------------------------------------------------------------------------


def test_bind_tools_takes_w1s_two_tools_in_either_order() -> None:
    model = serving(proposing("3.05", "dollars", TO))
    for tools in (TOOLS, TOOLS[::-1]):
        reply = model.bind_tools(tools).invoke([HumanMessage(content=TEXT)])
        assert isinstance(reply, AIMessage)
        assert [each["name"] for each in reply.tool_calls] == ["charge", "notify"]


def test_bind_tools_refuses_any_other_set() -> None:
    model = LiveChatModel(base_url=URL)
    other = json.loads(json.dumps(CHARGE_TOOL))
    other["function"]["parameters"]["properties"]["amount_cents"] = {"type": "number"}
    for tools in ([], [CHARGE_TOOL], [NOTIFY_TOOL], [*TOOLS, CHARGE_TOOL], [other, NOTIFY_TOOL]):
        with pytest.raises(ValueError, match="CHARGE_TOOL and NOTIFY_TOOL"):
            model.bind_tools(tools)
    with pytest.raises(ValueError, match="CHARGE_TOOL and NOTIFY_TOOL"):
        model.bind_tools([validate.PROPOSE_TOOL, validate.DECLINE_TOOL])


def test_bind_tools_refuses_a_tool_choice() -> None:
    with pytest.raises(ValueError, match="tool_choice"):
        LiveChatModel(base_url=URL).bind_tools(TOOLS, tool_choice="charge")


# --- A proposal (AC2) ----------------------------------------------------------------------------


def test_a_proposal_holds_the_two_calls_w1s_script_gives() -> None:
    """What the user confirms is what the worker replays: `w1.script(amount_cents, recipient)`."""
    reply = ask(serving(proposing("3.05", "dollars", TO)))
    scripted = w1.script(305, TO)["plan", w1.PLAN_STEP]
    assert [(each["name"], each["args"]) for each in reply.tool_calls] == [
        (each.name, dict(each.args)) for each in scripted
    ]
    assert [each["name"] for each in reply.tool_calls] == ["charge", "notify"]
    assert reply.tool_calls[0]["args"] == {"amount_cents": 305}
    assert set(reply.tool_calls[1]["args"]) == {"to", "subject", "body"}
    assert reply.tool_calls[1]["args"]["to"] == TO
    assert reply.content == ""
    assert "refusal" not in reply.response_metadata
    ids = [each["id"] for each in reply.tool_calls]
    assert all(ids) and len(set(ids)) == 2


def test_the_reply_is_the_same_without_bind_tools() -> None:
    reply = serving(proposing("3.05", "dollars", TO)).invoke([HumanMessage(content=TEXT)])
    assert [each["name"] for each in reply.tool_calls] == ["charge", "notify"]


def test_it_takes_exactly_one_human_message() -> None:
    model = serving(proposing("3.05", "dollars", TO))
    human = HumanMessage(content=TEXT)
    for messages in (
        [SystemMessage(content="be brief"), human],
        [human, human],
        [AIMessage(content=TEXT)],
        [HumanMessage(content=[{"type": "text", "text": TEXT}])],
    ):
        with pytest.raises(ValueError, match="one HumanMessage"):
            model.invoke(messages)


# --- What is sent --------------------------------------------------------------------------------


class Recorder:
    """A stub server that records each request and answers every one with `reply`."""

    def __init__(self, reply: Any, status: int = 200) -> None:
        self.reply, self.status = reply, status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.reply)


def test_it_sends_one_extraction_request_to_the_servers_chat_route() -> None:
    server = Recorder(proposing("3.05", "dollars", TO))
    ask(serving(server))
    (request,) = server.requests
    assert request.method == "POST"
    assert str(request.url) == URL + "/v1/chat/completions"
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == validate.request_body(TEXT)
    sent = json.loads(request.content)
    # The model is never given W1's tools: it extracts, and code validates.
    assert [tool["function"]["name"] for tool in sent["tools"]] == ["propose_payment", "decline"]


def test_a_base_url_with_a_trailing_slash_is_the_same_route() -> None:
    server = Recorder(proposing("3.05", "dollars", TO))
    ask(LiveChatModel(base_url=URL + "/", transport=httpx.MockTransport(server)))
    assert str(server.requests[0].url) == URL + "/v1/chat/completions"


def test_a_failed_request_is_never_sent_again() -> None:
    """ADR 0012, Time: no retry."""
    for status in (500, 503):
        server = Recorder({"error": "busy"}, status=status)
        assert ask(serving(server)).response_metadata["refusal"] == "model_error"
        assert len(server.requests) == 1


# --- Time (AC4) ----------------------------------------------------------------------------------


def test_the_bounds_are_two_seconds_to_connect_and_180_in_all() -> None:
    assert live.CONNECT_TIMEOUT_S == 2.0
    assert live.TOTAL_TIMEOUT_S == 180.0
    model = LiveChatModel(base_url=URL)
    assert (model.connect_timeout_s, model.total_timeout_s) == (2.0, 180.0)
    server = Recorder(proposing("3.05", "dollars", TO))
    ask(serving(server))
    assert server.requests[0].extensions["timeout"] == {
        "connect": 2.0,
        "read": 180.0,
        "write": 180.0,
        "pool": 180.0,
    }


def test_the_connect_bound_is_never_longer_than_the_whole_calls() -> None:
    server = Recorder(proposing("3.05", "dollars", TO))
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


# --- The async path, and a caller that already runs an event loop ---------------------------------


def test_ainvoke_gives_the_same_reply() -> None:
    model = serving(proposing("3.05", "dollars", TO))
    reply = asyncio.run(model.bind_tools(TOOLS).ainvoke([HumanMessage(content=TEXT)]))
    assert [each["name"] for each in reply.tool_calls] == ["charge", "notify"]
    refusal = asyncio.run(serving(declining()).ainvoke([HumanMessage(content=TEXT)]))
    assert refusal.response_metadata["refusal"] == "declined"


def test_invoke_works_inside_a_running_event_loop() -> None:
    model = serving(proposing("3.05", "dollars", TO))

    async def caller() -> AIMessage:
        return ask(model)

    assert [each["name"] for each in asyncio.run(caller()).tool_calls] == ["charge", "notify"]


# --- What is logged (ADR 0012, Section 6) ---------------------------------------------------------


def test_the_log_holds_the_code_and_the_time_and_never_the_request_or_the_reply(
    caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    secret = "the model's own words about Grace"
    replies = {
        "proposal": proposing("3.05", "dollars", TO),
        "declined": declining(secret),
        "recipient_mismatch": proposing("3.05", "dollars", "other.person@example.test"),
        "amount_mismatch": proposing("777.77", "dollars", TO),
        "model_error": {"error": f"cannot parse {TEXT}"},
    }
    for outcome, reply in replies.items():
        got = ask(serving(reply))
        assert got.response_metadata.get("refusal", "proposal") == outcome
    printed = capfd.readouterr()
    logged = caplog.text + printed.out + printed.err
    for value in (TEXT, TO, "grace", "confirmation", secret, "Grace", "other.person", "777.77"):
        assert value not in logged, value
    ours = [record for record in caplog.records if record.name == "eoa.model.live"]
    assert len(ours) == len(replies)
    for record, outcome in zip(ours, replies, strict=True):
        assert outcome in record.getMessage()
        assert "seconds=" in record.getMessage()
