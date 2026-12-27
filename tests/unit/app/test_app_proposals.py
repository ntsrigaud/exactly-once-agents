"""From a typed request to a proposal (ticket 5.5, #169, AC1, AC4 and AC11; ADR 0012, Section 2).

`POST /api/proposals` asks the model's adapter once, stores a proposal and shows it, or answers
with the refusal's fixed sentence and stores nothing. Nothing is charged and no run starts here.
The adapter is the real one (`LiveChatModel`), in front of a stand-in for the model service.
"""

from __future__ import annotations

import asyncio
import inspect
import re
from datetime import timedelta
from typing import Any

import app_fakes
import httpx
import pytest
from app_fakes import HOST, REQUEST, Api, copying, tool_reply
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from eoa.app import proposals
from eoa.app.passwords import Hasher
from eoa.app.web import create_app
from eoa.model import validate
from eoa.services import contract
from eoa.workloads import w1

ADDRESS = "ada@example.org"


def nothing_started(api: Api) -> bool:
    """No run row, no run handed over and no ledger entry."""
    return not api.store.run_rows and not api.started and not api.store.entries


# --- the proposal -----------------------------------------------------------------------------


def test_a_request_becomes_a_stored_proposal_that_is_shown_and_starts_nothing(api: Api) -> None:
    alice = api.user("alice")
    reply = api.propose(alice)
    assert reply.status_code == 200
    shown = reply.json()
    assert sorted(shown) == ["amount_cents", "expires_at", "proposal_id", "recipient"]
    assert (shown["amount_cents"], shown["recipient"]) == (1250, ADDRESS)
    assert re.fullmatch(r"[0-9a-f]{32}", shown["proposal_id"])
    assert shown["expires_at"] == (api.clock.now + timedelta(minutes=10)).isoformat()
    # What is shown is what is stored, under that id and for that user.
    stored = api.store.proposals[shown["proposal_id"]]
    assert (stored.user_id, stored.state) == (api.user_id(alice), "proposed")
    assert (stored.amount_cents, stored.recipient) == (1250, ADDRESS)
    assert nothing_started(api)
    assert api.assistant.texts == [REQUEST]


def test_each_request_asks_the_model_once_and_gives_an_id_of_its_own(api: Api) -> None:
    alice = api.user("alice")
    assert api.proposal(alice) != api.proposal(alice)
    assert len(api.assistant.texts) == 2


def test_the_text_of_the_request_is_not_stored(api: Api) -> None:
    alice = api.user("alice")
    api.proposal(alice, "Bill 40 dollars for the harpsichord, receipt to ada@example.org")
    assert "harpsichord" not in repr(vars(api.store))


def test_a_proposal_lives_10_minutes_and_an_id_has_128_random_bits() -> None:
    assert proposals.LIFETIME_S == 600
    assert proposals.TEXT_MAX == 500
    ids = {proposals.new_proposal_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(proposals.is_proposal_id(each) for each in ids)
    assert re.fullmatch(r"app-[0-9a-f]{32}", proposals.new_run_id())
    assert contract.check_run_id(proposals.new_run_id())


def test_the_10_minutes_start_at_the_model_s_reply_not_at_the_request(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice, asked = api.user("alice"), api.clock.now

    def after_170_s(text: str) -> dict[str, Any]:
        api.clock.advance(170)
        return copying(text)

    monkeypatch.setattr(app_fakes, "copying", after_170_s)
    shown = api.propose(alice).json()
    assert shown["expires_at"] == (asked + timedelta(seconds=170 + 600)).isoformat()


def test_a_proposal_past_its_expiry_is_deleted_at_its_user_s_next_one(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    old, other = api.proposal(alice), api.proposal(bob)
    confirmed = api.proposal(alice)
    assert api.confirm(alice, confirmed).status_code == 202
    api.clock.advance(599)
    kept = api.proposal(alice)
    assert old in api.store.proposals
    api.clock.advance(1)
    new = api.proposal(alice)
    # The expired one is gone; a confirmed one, a live one and another user's are not.
    assert set(api.store.proposals) == {confirmed, kept, new, other}


def test_a_proposal_goes_with_its_account(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    api.proposal(alice)
    kept = api.proposal(bob)
    reply = api.request("DELETE", "/api/account", user=alice, body={"password": alice.password})
    assert reply.status_code == 204
    assert list(api.store.proposals) == [kept]


def test_a_proposal_for_an_account_deleted_meanwhile_is_answered_401(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The model may take seconds: the account can be deleted while it answers.
    alice = api.user("alice")
    user_id = api.user_id(alice)
    propose = api.store.propose

    def deleted_first(*args: Any) -> Any:
        assert api.store.delete_account(user_id, 60.0) is True
        return propose(*args)

    monkeypatch.setattr(api.store, "propose", deleted_first)
    reply = api.propose(alice)
    assert (reply.status_code, reply.json()) == (401, {"error": "unauthenticated"})
    assert api.store.proposals == {}


# --- the refusals -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("What is the weather today?", "declined"),
        ("Charge 12.50 or 13 dollars, receipt to ada@example.org", "amount_mismatch"),
        ("Charge 500 cents USD, receipt to ada@example.org", "unit_ambiguous"),
        ("Charge 20000 dollars, receipt to ada@example.org", "amount_out_of_range"),
    ],
)
def test_a_refusal_shows_its_fixed_reason_and_stores_nothing(
    api: Api, text: str, code: str
) -> None:
    alice = api.user("alice")
    reply = api.propose(alice, text)
    assert reply.status_code == 200
    assert reply.json() == {"refusal": code, "reason": validate.REASONS[code]}
    assert api.store.proposals == {}
    assert nothing_started(api)


def test_a_model_that_cannot_be_reached_is_a_refusal_too(api: Api) -> None:
    alice = api.user("alice")
    api.assistant.reply = httpx.ConnectError(f"no route for {ADDRESS}")
    reply = api.propose(alice)
    assert reply.json()["refusal"] == "model_unavailable"
    assert ADDRESS not in reply.text
    assert api.store.proposals == {}


def test_the_model_s_own_words_are_never_shown(api: Api) -> None:
    alice = api.user("alice")
    api.assistant.reply = tool_reply("decline", {"reason": "<b>my own words</b>"})
    reply = api.propose(alice)
    assert reply.json()["refusal"] == "declined"
    assert "my own words" not in reply.text


def test_a_request_holding_markup_reaches_no_reply_as_markup(api: Api) -> None:
    # AC4: the page writes every value as text (`test_app_page.py`); here, that no reply is one
    # a browser reads as HTML, and that a recipient cannot hold a markup character at all.
    alice = api.user("alice")
    # Markup that touches the address is part of what was written, and is not cut off (ADR 0012,
    # Section 10, rule 7).
    touching = api.propose(alice, "Charge 5 dollars to <b>ada@example.org</b>")
    assert touching.json()["refusal"] == "recipient_mismatch"
    assert "<" not in touching.text
    markup = "<img src=x onerror=alert()> Charge 5 dollars to ada@example.org <b>now</b>"
    reply = api.propose(alice, markup)
    assert reply.json()["recipient"] == ADDRESS
    assert reply.headers["content-type"] == "application/json"
    assert reply.headers["x-content-type-options"] == "nosniff"
    assert "<" not in reply.text and "onerror" not in reply.text
    # A model that hands the markup back proposes nothing.
    api.assistant.reply = tool_reply(
        "propose_payment",
        {"amount": "5", "unit": "dollars", "recipient": "<b>ada@example.org</b>"},
    )
    refused = api.propose(alice, markup)
    assert sorted(refused.json()) == ["reason", "refusal"]
    assert "<" not in refused.text


# --- what a request may be ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "   \n",
        7,
        ["Charge 5 dollars to ada@example.org"],
        "x" * 501,
        # A lone surrogate, which JSON can carry and UTF-8 cannot (AC11).
        "Charge 5 dollars to ada@example.org \ud83d",
        "\udc00",
    ],
)
def test_a_text_that_is_no_request_is_refused_before_the_model_is_asked(
    api: Api, text: object
) -> None:
    alice = api.user("alice")
    reply = api.propose(alice, text)
    assert (reply.status_code, reply.json()) == (422, {"error": "invalid_text"})
    assert api.assistant.texts == []
    assert api.store.proposals == {}


def test_a_text_of_500_characters_is_taken_whatever_its_characters(api: Api) -> None:
    alice = api.user("alice")
    start = "Charge 5 dollars, receipt to ada@example.org "
    text = start + "\U0001f600" * (500 - len(start))
    assert len(text) == 500
    assert api.propose(alice, text).status_code == 200
    assert api.assistant.texts == [text]


def test_without_a_session_nothing_is_asked(api: Api) -> None:
    reply = api.propose(None)
    assert (reply.status_code, reply.json()) == (401, {"error": "unauthenticated"})
    assert api.assistant.texts == []


# --- the adapter is awaited (AC11) --------------------------------------------------------------


class Waiting(BaseChatModel):
    """An adapter that answers once `released` is set, and only when it is awaited."""

    released: Any

    @property
    def _llm_type(self) -> str:
        return "waiting"

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        raise AssertionError("the route called the adapter's sync path")

    async def _agenerate(self, *args: Any, **kwargs: Any) -> ChatResult:
        await self.released.wait()
        message = AIMessage(content="no", response_metadata={"refusal": "declined"})
        return ChatResult(generations=[ChatGeneration(message=message)])


def test_the_route_awaits_the_adapter_and_the_server_answers_others_meanwhile(api: Api) -> None:
    alice = api.user("alice")

    async def scenario() -> list[str]:
        released = asyncio.Event()
        model = Waiting(released=released)
        app = create_app(
            api.store, api.events, frozenset({HOST}), Hasher(n=1024), model=model, start=print
        )
        transport = httpx.ASGITransport(app=app)
        order: list[str] = []
        async with httpx.AsyncClient(transport=transport, base_url=f"http://{HOST}") as client:

            async def ask() -> None:
                reply = await client.post(
                    "/api/proposals", json={"text": REQUEST}, headers=alice.headers()
                )
                assert reply.json()["refusal"] == "declined"
                order.append("proposal")

            asking = asyncio.create_task(ask())
            await asyncio.sleep(0.05)
            assert (await client.get("/api/consent")).status_code == 200
            order.append("consent")
            released.set()
            await asyncio.wait_for(asking, 10)
        return order

    assert asyncio.run(scenario()) == ["consent", "proposal"]
    assert inspect.iscoroutinefunction(proposals.ask)


# --- what the adapter returns is what the worker replays ----------------------------------------


def test_a_reply_that_is_not_w1_s_two_calls_is_never_shown_as_a_proposal() -> None:
    charge, notify = w1.script(500, ADDRESS)["plan", w1.PLAN_STEP]

    def message(*calls: tuple[str, dict[str, Any]]) -> AIMessage:
        made = [
            {"name": name, "args": dict(args), "id": f"c{index}", "type": "tool_call"}
            for index, (name, args) in enumerate(calls)
        ]
        return AIMessage(content="", tool_calls=made)

    good = message((charge.name, dict(charge.args)), (notify.name, dict(notify.args)))
    assert proposals.read(good) == proposals.Proposed(500, ADDRESS)
    other_body = {**notify.args, "body": "We charged 1 cents to your card."}
    for bad in (
        message(),
        message((charge.name, dict(charge.args))),
        message((notify.name, dict(notify.args)), (charge.name, dict(charge.args))),
        message((charge.name, dict(charge.args)), (notify.name, other_body)),
        message((charge.name, {"amount_cents": 501}), (notify.name, dict(notify.args))),
        message((charge.name, {}), (notify.name, dict(notify.args))),
    ):
        with pytest.raises(proposals.UnexpectedReplyError) as refused:
            proposals.read(bad)
        assert ADDRESS not in str(refused.value)


def test_the_bounds_of_the_model_s_rules_and_of_a_run_s_input_are_one() -> None:
    """ADR 0012, Section 9, The bound: the two modules state them apart, and a test of #169
    holds them equal, so a proposal is always an input a run takes."""
    assert validate.BOUND_CENTS == contract.AMOUNT_CENTS_MAX
    assert validate.ADDRESS_MAX == contract.RECIPIENT_MAX_CHARS
    assert validate.ADDRESS.pattern == contract.RECIPIENT_PATTERN
    assert validate.ADDRESS.flags == re.compile(contract.RECIPIENT_PATTERN).flags
