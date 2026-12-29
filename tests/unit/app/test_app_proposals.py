"""What an order takes from its proposal, and that no payment can be typed any more (tickets 5.5
and 5d.5, #169 and #211; ADR 0012, Section 12).

A proposal's id, its 10 minutes and the form of a typed text are those of an order and of the
assistant's text. The two routes that made and confirmed a typed payment are gone.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from app_fakes import Api

from eoa.app import proposals
from eoa.services import contract


def test_a_proposal_lives_10_minutes_and_an_id_has_128_random_bits() -> None:
    assert proposals.LIFETIME_S == 600
    assert proposals.TEXT_MAX == 500
    ids = {proposals.new_proposal_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(proposals.is_proposal_id(each) for each in ids)
    assert re.fullmatch(r"app-[0-9a-f]{32}", proposals.new_run_id())
    assert contract.check_run_id(proposals.new_run_id())


def test_a_text_of_500_characters_is_taken_whatever_its_characters(api: Api) -> None:
    alice = api.user("alice")
    text = "2 dark " + "\U0001f600" * 493
    assert len(text) == 500
    reply = api.request("POST", "/api/assistant", user=alice, body={"text": text})
    assert reply.status_code == 200
    assert api.assistant.texts == [text]


def test_what_was_shown_is_at_most_three_products_of_the_menu_each_once() -> None:
    for shown in ([], ["flat"], ["mint", "flat", "mug"]):
        assert proposals.valid_shown(shown)
    for shown in (None, ("flat",), "flat", ["Flat"], ["mug"] * 2, [None], [["mug"]], [*"abcd"]):
        assert not proposals.valid_shown(shown), shown


# --- the typed payment is gone (#211, AC1) --------------------------------------------------------


@pytest.mark.parametrize(
    "body", [{"text": "Charge 5 dollars to ada@example.org"}, {"text": ""}, {}]
)
def test_the_route_that_took_a_typed_payment_answers_404(api: Api, body: Any) -> None:
    alice = api.user("alice")
    for user in (alice, None):
        reply = api.request("POST", "/api/proposals", user=user, body=body)
        assert (reply.status_code, reply.json()) == (404, {"error": "not_found"})
    assert api.assistant.texts == []
    assert api.store.proposals == {}


def test_a_typed_payment_of_an_earlier_start_can_be_confirmed_by_no_route(api: Api) -> None:
    alice = api.user("alice")
    older = api.older_proposal(alice)
    for path in (f"/api/proposals/{older}/confirm", f"/api/orders/{older}/confirm"):
        reply = api.request("POST", path, user=alice)
        assert (reply.status_code, reply.json()) == (404, {"error": "not_found"}), path
    assert api.store.proposals[older].state == "proposed"
    assert api.started == [] and api.store.run_rows == {}
