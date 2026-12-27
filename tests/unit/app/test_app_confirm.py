"""The confirmation: one proposal starts at most one run (ticket 5.5, #169, AC1, AC2 and AC8; ADR
0012, Section 2).

`POST /api/proposals/{proposal_id}/confirm` marks the proposal confirmed and writes the run's
row in one step of the store, then hands the run over once. The store here is in memory; the
transaction on Postgres, with the run lock and two confirmations at once, is
`tests/integration/test_app.py`.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from app_fakes import Api, User

from eoa.app import postgres
from eoa.app.store import MAX_NOT_ENDED
from eoa.runtime import agent_host

ADDRESS = "ada@example.org"
NOT_FOUND = (404, {"error": "not_found"})
NOT_CONFIRMABLE = (409, {"error": "not_confirmable"})
BUSY = (503, {"error": "busy"})


def answer(reply: httpx.Response) -> tuple[int, object]:
    return reply.status_code, reply.json()


# --- one run, with what was shown ---------------------------------------------------------------


def test_a_confirmation_starts_exactly_one_run_with_what_was_shown(api: Api) -> None:
    alice = api.user("alice")
    shown = api.propose(alice).json()
    assert (api.started, api.store.run_rows) == ([], {})

    reply = api.confirm(alice, shown["proposal_id"])

    assert reply.status_code == 202
    (config,) = api.started
    assert reply.json() == {"run_id": config.run_id}
    assert (config.amount_cents, config.recipient) == (shown["amount_cents"], shown["recipient"])
    assert (config.durability, config.workload) == ("sync", "w1")
    assert (config.fix, config.fault, config.occurrence, config.seed) == ("both", "none", 1, 0)
    # The run's row was there before the run was handed over, and the page reads it.
    run = api.request("GET", f"/api/runs/{config.run_id}", user=alice).json()
    assert (run["status"], run["fix"], run["fault"]) == ("started", "both", "none")
    assert (run["amount_cents"], run["recipient"], run["ledger"]) == (1250, ADDRESS, [])
    # The model is not asked again for the run.
    assert len(api.assistant.texts) == 1


def test_a_run_names_the_proposal_it_was_started_from_to_its_owner_only(api: Api) -> None:
    # Two proposals alike, as two tabs of one user hold them: only their ids tell them apart, and
    # a page whose confirmation was not answered finds its payment by that id (ticket 5.6).
    alice, bob = api.user("alice"), api.user("bob")
    first, second = api.proposal(alice), api.proposal(alice)
    run_ids = {each: api.confirm(alice, each).json()["run_id"] for each in (second, first)}
    listed = api.request("GET", "/api/runs", user=alice).json()["runs"]
    assert {run["proposal_id"]: run["run_id"] for run in listed} == run_ids
    for proposal_id, run_id in run_ids.items():
        run = api.request("GET", f"/api/runs/{run_id}", user=alice).json()
        assert run["proposal_id"] == proposal_id
        assert proposal_id not in api.request("GET", f"/api/runs/{run_id}", user=bob).text
    assert api.request("GET", "/api/runs", user=bob).json() == {"runs": []}


@pytest.mark.parametrize("fix", ["both", "none"])
@pytest.mark.parametrize("fault", ["none", "T4"])
def test_the_fix_and_the_fault_are_those_chosen_at_the_confirmation(
    api: Api, fix: str, fault: str
) -> None:
    alice = api.user("alice")
    reply = api.confirm(alice, api.proposal(alice), {"fix": fix, "fault": fault})
    assert reply.status_code == 202
    (config,) = api.started
    assert (config.fix, config.fault, config.occurrence) == (fix, fault, 1)
    (run,) = api.store.runs(api.user_id(alice))
    assert (run.fix, run.fault) == (fix, fault)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"fix": "client"}, "invalid_fix"),
        ({"fix": None}, "invalid_fix"),
        ({"fix": ["both"]}, "invalid_fix"),
        ({"fault": "T2"}, "invalid_fault"),
        ({"fix": "none", "fault": True}, "invalid_fault"),
    ],
)
def test_a_value_of_the_matrix_the_page_does_not_offer_is_refused(
    api: Api, body: dict[str, object], code: str
) -> None:
    alice = api.user("alice")
    proposal_id = api.proposal(alice)
    assert answer(api.confirm(alice, proposal_id, body)) == (422, {"error": code})
    assert api.started == []
    # Nothing was written: the proposal can still be confirmed.
    assert api.confirm(alice, proposal_id).status_code == 202


def test_an_amount_or_a_recipient_in_the_confirmation_changes_nothing(api: Api) -> None:
    alice = api.user("alice")
    body = {"amount_cents": 999999, "recipient": "mallory@example.org", "text": "Charge 7"}
    assert api.confirm(alice, api.proposal(alice), body).status_code == 202
    (config,) = api.started
    assert (config.amount_cents, config.recipient) == (1250, ADDRESS)


# --- the refusals ------------------------------------------------------------------------------


def test_a_second_confirmation_of_a_proposal_is_refused_and_starts_nothing(api: Api) -> None:
    alice = api.user("alice")
    proposal_id = api.proposal(alice)
    assert api.confirm(alice, proposal_id).status_code == 202
    for _ in range(3):
        assert answer(api.confirm(alice, proposal_id)) == NOT_CONFIRMABLE
    assert len(api.started) == len(api.store.run_rows) == 1
    # Also once its run has ended.
    api.store.end_run(api.started[0].run_id, "run_failed", 0)
    assert answer(api.confirm(alice, proposal_id)) == NOT_CONFIRMABLE
    assert len(api.started) == 1


def test_of_confirmations_of_one_proposal_at_once_one_starts_a_run(api: Api) -> None:
    alice = api.user("alice")
    proposal_id = api.proposal(alice)

    def click(_: int) -> int:
        # A tab of its own, with the same session.
        return Api.confirm(tab(api), alice, proposal_id).status_code

    with ThreadPoolExecutor(8) as pool:
        statuses = list(pool.map(click, range(8)))
    assert sorted(statuses) == [202] + [409] * 7
    assert len(api.started) == len(api.store.run_rows) == 1


def tab(api: Api) -> Api:
    """The same application through a client of its own: `TestClient` is not for threads."""
    other = Api.__new__(Api)
    other.__dict__.update(api.__dict__)
    other.client = type(api.client)(api.app, base_url=str(api.client.base_url))
    return other


def test_another_user_s_proposal_is_answered_as_unknown(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    proposal_id = api.proposal(alice)
    other, never = api.confirm(bob, proposal_id), api.confirm(bob, "0" * 32)
    assert answer(other) == answer(never) == NOT_FOUND
    assert other.content == never.content
    assert api.started == []
    assert api.confirm(alice, proposal_id).status_code == 202


@pytest.mark.parametrize("proposal_id", ["%00", "0" * 31, "0" * 33, "G" * 32, "A" * 32, "%0a"])
def test_an_id_no_proposal_can_have_is_unknown_without_asking_the_store(
    api: Api, monkeypatch: pytest.MonkeyPatch, proposal_id: str
) -> None:
    alice = api.user("alice")
    monkeypatch.setattr(api.store, "confirm", None)
    assert answer(api.confirm(alice, proposal_id)) == NOT_FOUND


def test_an_expired_proposal_is_refused(api: Api) -> None:
    alice = api.user("alice")
    late, in_time = api.proposal(alice), api.proposal(alice)
    api.clock.advance(599)
    assert api.confirm(alice, in_time).status_code == 202
    api.clock.advance(1)
    assert answer(api.confirm(alice, late)) == NOT_CONFIRMABLE
    assert len(api.started) == 1


def test_a_confirmation_needs_a_session_and_its_forgery_value(api: Api) -> None:
    alice = api.user("alice")
    proposal_id = api.proposal(alice)
    assert api.confirm(None, proposal_id).status_code == 401
    forged = User("alice")
    forged.token, forged.csrf = alice.token, "0" * 64
    assert answer(api.confirm(forged, proposal_id)) == (403, {"error": "forgery_check_failed"})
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


def test_a_fifth_confirmation_is_busy_and_leaves_its_proposal_proposed(api: Api) -> None:
    alice = api.user("alice")
    held = in_flight(api, 4)
    proposal_id = api.proposal(alice)
    assert answer(api.confirm(alice, proposal_id)) == BUSY
    assert api.store.proposals[proposal_id].state == "proposed"
    assert (len(api.store.run_rows), api.started) == (4, [])
    # Each run that is not ended was looked up, of whatever user, and none was shown ended.
    assert sorted(api.events.asked) == held
    # One of them ends on the agent host's evidence: the same proposal can be confirmed.
    api.events.ended(held[2])
    assert api.confirm(alice, proposal_id).status_code == 202
    assert len(api.started) == 1


def test_of_two_confirmations_at_once_with_3_runs_not_ended_one_starts(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    in_flight(api, 3)
    asked = [(alice, api.proposal(alice)), (bob, api.proposal(bob))]
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda each: Api.confirm(tab(api), *each), asked))
    assert sorted(reply.status_code for reply in replies) == [202, 503]
    assert len(api.started) == 1


def test_a_proposal_that_cannot_be_confirmed_says_so_also_when_the_slots_are_taken(
    api: Api,
) -> None:
    alice = api.user("alice")
    confirmed = api.proposal(alice)
    assert api.confirm(alice, confirmed).status_code == 202
    in_flight(api, 4)
    assert answer(api.confirm(alice, confirmed)) == NOT_CONFIRMABLE
    assert answer(api.confirm(alice, "0" * 32)) == NOT_FOUND


# --- the statements on Postgres ------------------------------------------------------------------


def test_the_statements_carry_every_value_as_a_parameter() -> None:
    assert postgres.CONFIRM_PROPOSAL.count("%s") == 1
    assert "state = 'proposed'" in postgres.CONFIRM_PROPOSAL
    assert postgres.START_RUN.count("%s") == 5
    assert "'started'" in postgres.START_RUN
    assert postgres.PROPOSE.count("%s") == 5
