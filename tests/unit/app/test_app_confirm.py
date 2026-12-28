"""The confirmation: one order starts at most one run (ticket 5.5, #169, AC1, AC2 and AC8; ADR
0012, Section 2).

`POST /api/orders/{order_id}/confirm` marks the order's proposal confirmed and writes the run's
row in one step of the store, then hands the run over once. What an order gives its run is
`test_app_orders.py`. The store here is in memory; the transaction on Postgres, with the run lock
and two confirmations at once, is `tests/integration/test_app.py`.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from app_fakes import RECIPIENT, Api, User

from eoa.app import postgres
from eoa.app.store import MAX_NOT_ENDED
from eoa.runtime import agent_host

NOT_FOUND = (404, {"error": "not_found"})
NOT_CONFIRMABLE = (409, {"error": "not_confirmable"})
BUSY = (503, {"error": "busy"})


def answer(reply: httpx.Response) -> tuple[int, object]:
    return reply.status_code, reply.json()


# --- one run, with what was shown ---------------------------------------------------------------


def test_a_run_names_the_order_it_was_started_from_to_its_owner_only(api: Api) -> None:
    # Two orders alike, as two tabs of one user hold them: only their ids tell them apart, and
    # a page whose confirmation was not answered finds its payment by that id (ticket 5.6).
    alice, bob = api.user("alice"), api.user("bob")
    first, second = api.ordered(alice), api.ordered(alice)
    run_ids = {each: api.confirm_order(alice, each).json()["run_id"] for each in (second, first)}
    listed = api.request("GET", "/api/runs", user=alice).json()["runs"]
    assert {run["proposal_id"]: run["run_id"] for run in listed} == run_ids
    for order_id, run_id in run_ids.items():
        run = api.request("GET", f"/api/runs/{run_id}", user=alice).json()
        assert run["proposal_id"] == order_id
        assert (run["status"], run["fix"], run["fault"]) == ("started", "both", "none")
        assert (run["amount_cents"], run["recipient"], run["ledger"]) == (4100, RECIPIENT, [])
        assert order_id not in api.request("GET", f"/api/runs/{run_id}", user=bob).text
    assert api.request("GET", "/api/runs", user=bob).json() == {"runs": []}


@pytest.mark.parametrize("fix", ["both", "none"])
@pytest.mark.parametrize("fault", ["none", "T3", "T4"])
def test_the_fix_and_the_fault_are_those_of_the_user_s_settings(
    api: Api, fix: str, fault: str
) -> None:
    # ADR 0013, Section 8: from #207 on no confirmation reads them from its request.
    alice = api.user("alice")
    assert api.choose(alice, fix=fix, next_fault=fault).status_code == 200
    reply = api.confirm_order(alice, api.ordered(alice), {"fix": "client", "fault": "T2"})
    assert reply.status_code == 202
    (config,) = api.started
    assert (config.fix, config.fault, config.occurrence) == (fix, fault, 1)
    (run,) = api.store.runs(api.user_id(alice))
    assert (run.fix, run.fault) == (fix, fault)


# --- the refusals ------------------------------------------------------------------------------


def test_a_second_confirmation_of_an_order_is_refused_and_starts_nothing(api: Api) -> None:
    alice = api.user("alice")
    order_id = api.ordered(alice)
    assert api.confirm_order(alice, order_id).status_code == 202
    for _ in range(3):
        assert answer(api.confirm_order(alice, order_id)) == NOT_CONFIRMABLE
    assert len(api.started) == len(api.store.run_rows) == 1
    # Also once its run has ended.
    api.store.end_run(api.started[0].run_id, "run_failed", 0)
    assert answer(api.confirm_order(alice, order_id)) == NOT_CONFIRMABLE
    assert len(api.started) == 1


def test_a_confirmation_needs_a_session_and_its_forgery_value(api: Api) -> None:
    alice = api.user("alice")
    order_id = api.ordered(alice)
    assert api.confirm_order(None, order_id).status_code == 401
    forged = User("alice")
    forged.token, forged.csrf = alice.token, "0" * 64
    refused = api.confirm_order(forged, order_id)
    assert answer(refused) == (403, {"error": "forgery_check_failed"})
    assert api.started == []


# --- at most 4 runs that are not ended -----------------------------------------------------------


def test_the_bound_is_the_agent_host_s_own() -> None:
    assert MAX_NOT_ENDED == agent_host.MAX_RUNS == 4


def in_flight(api: Api, count: int) -> list[str]:
    """`count` runs of another user that are not ended, in both of the states."""
    owner = api.user("other")
    names = [f"app-held-{index}" for index in range(count)]
    for index, name in enumerate(names):
        state = "interrupted" if index % 2 else "started"
        api.store.add_run(api.user_id(owner), name, status=state)
    return names


def tab(api: Api) -> Api:
    """The same application through a client of its own: `TestClient` is not for threads."""
    other = Api.__new__(Api)
    other.__dict__.update(api.__dict__)
    other.client = type(api.client)(api.app, base_url=str(api.client.base_url))
    return other


def test_a_fifth_confirmation_is_busy_and_leaves_its_proposal_proposed(api: Api) -> None:
    alice = api.user("alice")
    held = in_flight(api, 4)
    order_id = api.ordered(alice)
    assert answer(api.confirm_order(alice, order_id)) == BUSY
    assert api.store.proposals[order_id].state == "proposed"
    assert (len(api.store.run_rows), api.started) == (4, [])
    # Each run that is not ended was looked up, of whatever user, and none was shown ended.
    assert sorted(api.events.asked) == held
    # One of them ends on the agent host's evidence: the same order can be confirmed.
    api.events.ended(held[2])
    assert api.confirm_order(alice, order_id).status_code == 202
    assert len(api.started) == 1


def test_of_two_confirmations_at_once_with_3_runs_not_ended_one_starts(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    in_flight(api, 3)
    asked = [(alice, api.ordered(alice)), (bob, api.ordered(bob))]
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda each: tab(api).confirm_order(*each), asked))
    assert sorted(reply.status_code for reply in replies) == [202, 503]
    assert len(api.started) == 1


def test_an_order_that_cannot_be_confirmed_says_so_also_when_the_slots_are_taken(
    api: Api,
) -> None:
    alice = api.user("alice")
    confirmed = api.ordered(alice)
    assert api.confirm_order(alice, confirmed).status_code == 202
    in_flight(api, 4)
    assert answer(api.confirm_order(alice, confirmed)) == NOT_CONFIRMABLE
    assert answer(api.confirm_order(alice, "0" * 32)) == NOT_FOUND


# --- the statements on Postgres ------------------------------------------------------------------


def test_the_statements_carry_every_value_as_a_parameter() -> None:
    assert postgres.CONFIRM_PROPOSAL.count("%s") == 1
    assert "state = 'proposed'" in postgres.CONFIRM_PROPOSAL
    assert postgres.START_RUN.count("%s") == 5
    assert "'started'" in postgres.START_RUN
    assert postgres.PROPOSE.count("%s") == 5
