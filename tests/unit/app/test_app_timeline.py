"""The timeline of an order (ticket 5d.1, #207, AC4, AC5 and AC7; ADR 0013, Section 8).

`eoa.app.timeline.tell` is a function of records alone: the run's row, its ledger entries, when
the intent of its charge was committed, and the text of its events or `None`. The tables below
hold every failure with and without the fix, and what is told when a record is missing, cut,
unknown or out of order. The route is tested after them, on a memory store. The real services
are in `tests/integration/test_app_operations.py`.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from app_fakes import RECIPIENT, Api, User

from eoa.app import postgres
from eoa.app.store import Entry, Run
from eoa.app.timeline import NOTES, TEXTS, Timeline, tell

ROOT = Path(__file__).resolve().parents[3]
UNKNOWN = "0" * 32
RUN_ID = "app-0123456789abcdef0123456789abcdef"
T0 = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
CONCLUDED = ("reply_lost", "result_known", "payment_found")


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def a_run(fault: str = "none", fix: str = "both", status: str = "run_complete") -> Run:
    ended = status.startswith("run_")
    return Run(
        run_id=RUN_ID,
        status=status,
        fix=fix,
        fault=fault,
        restarts=0 if ended else None,
        started_at=T0,
        ended_at=at(100) if ended else None,
        amount_cents=4100,
        recipient=RECIPIENT,
        proposal_id=UNKNOWN,
    )


def charge(seconds: float, effect_id: int = 1) -> Entry:
    return Entry("payments", effect_id, "payments.charge", at(seconds))


def email(seconds: float, effect_id: int = 1) -> Entry:
    return Entry("email", effect_id, "email.send", at(seconds))


def line(event: str, seconds: float, **fields: Any) -> str:
    record = {"ts": at(seconds).isoformat(), "run_id": RUN_ID, "event": event, **fields}
    return json.dumps(record) + "\n"


START = line("run_start", 1, durability="sync") + line("worker_start", 1.5, attempt=1, pid=4711)
CRASH = line("crash", 5, attempt=1, exit=-9, point="T4", node="charge", occurrence=1)
RESTART = line("restart", 6, attempt=2, restarts=1) + line("worker_start", 6.5, pid=4712)
COMPLETE = line("run_complete", 20, restarts=0)
FAILED = line("run_failed", 20, restarts=0)
PLAIN = START + COMPLETE
CRASHED = START + CRASH + RESTART + COMPLETE

ONE = [charge(3), email(12)]
TWO = [charge(3), charge(9, 2), email(12)]


def steps(told: Timeline) -> list[str]:
    return [step.step for step in told.steps]


def notes(told: Timeline) -> list[str]:
    return [note.code for note in told.notes]


# --- the two failures, with and without the fix (AC4; Table 8) ------------------------------------

TABLE_8 = [
    (
        "T4",
        "none",
        TWO,
        None,
        CRASHED,
        ["started", "charged", "crashed", "restarted", "charged_again", "receipt_sent"],
    ),
    (
        "T4",
        "both",
        ONE,
        at(4),
        CRASHED,
        ["started", "charged", "crashed", "restarted", "result_known", "receipt_sent"],
    ),
    ("T3", "none", TWO, None, PLAIN, ["started", "charged", "reply_lost", "charged_again"]),
    ("T3", "both", ONE, at(4), PLAIN, ["started", "charged", "reply_lost", "payment_found"]),
    ("none", "none", ONE, None, PLAIN, ["started", "charged"]),
    ("none", "both", ONE, at(4), PLAIN, ["started", "charged"]),
]


@pytest.mark.parametrize(("fault", "fix", "ledger", "known_at", "events", "expected"), TABLE_8)
def test_each_failure_is_told_step_by_step_with_and_without_the_fix(
    fault: str,
    fix: str,
    ledger: list[Entry],
    known_at: datetime | None,
    events: str,
    expected: list[str],
) -> None:
    told = tell(a_run(fault, fix), ledger, known_at, events)
    if expected[-1] != "receipt_sent":
        expected = [*expected, "receipt_sent"]
    assert steps(told) == [*expected, "completed"]
    assert notes(told) == []
    # AC4: a time where a record gives one, in order, and none where the step is concluded.
    for step in told.steps:
        assert (step.at is None) == (step.step in CONCLUDED)
        assert step.text == TEXTS[step.step]
    times = [step.at for step in told.steps if step.at is not None]
    assert times == sorted(times)


def test_the_two_ways_of_not_paying_again_have_two_sentences() -> None:
    assert TEXTS["result_known"] != TEXTS["payment_found"]
    assert "its own record" in TEXTS["result_known"]
    assert "asked the payment service" in TEXTS["payment_found"]


def test_every_sentence_and_source_is_table_9_s_byte_for_byte() -> None:
    adr = (ROOT / "docs" / "adr" / "0013-the-shop.md").read_text(encoding="utf-8")
    table = adr.partition("**Table 9,")[2].partition("- **The reply**")[0]
    rows = re.findall(r"^\| `(\w+)` \| `(\w+)`.* \| (.+?) \|$", table, re.M)
    assert len(rows) == 11
    told = {
        step.step: step.source
        for fault, fix, ledger, known_at, events, _ in TABLE_8
        for step in tell(a_run(fault, fix), ledger, known_at, events).steps
    }
    told["failed"] = tell(a_run(status="run_failed"), [], None, START + FAILED).steps[-1].source
    for step, source, sentence in rows:
        assert told[step] == source
        if step == "crashed":
            assert sentence == f"With `point` `T4`: {TEXTS[step]} Otherwise: {TEXTS['stopped']}"
        else:
            assert sentence == TEXTS[step]


def test_every_note_is_one_of_table_10_in_its_order() -> None:
    adr = (ROOT / "docs" / "adr" / "0013-the-shop.md").read_text(encoding="utf-8")
    table = adr.partition("**Table 10,")[2].partition("**The comparison**")[0]
    assert re.findall(r"^\| `(\w+)` \|", table, re.M) == list(NOTES)
    # The sentences stand in the amendment of 2026-12-28.
    said_there = adr.partition("**Table 14,")[2].partition("**Table 15,")[0]
    assert dict(re.findall(r"^\| `(\w+)` \| (.+?) \|$", said_there, re.M)) == NOTES


def test_the_first_step_says_only_what_the_row_of_the_run_proves() -> None:
    """The agent host may never have received the run of an order that was confirmed."""
    told = tell(a_run(status="interrupted"), [], None, None)
    assert [step.text for step in told.steps] == [
        "The order was confirmed and its run was recorded."
    ]


# --- each step's own condition --------------------------------------------------------------------


@pytest.mark.parametrize("status", ["started", "interrupted"])
@pytest.mark.parametrize("fix", ["none", "both"])
@pytest.mark.parametrize("fault", ["none", "T4", "T3"])
def test_a_run_that_goes_on_is_told_so_far_and_concludes_nothing(
    fault: str, fix: str, status: str
) -> None:
    run = a_run(fault, fix, status)
    told = tell(run, ONE, at(4), START + CRASH + RESTART)
    assert steps(told) == ["started", "charged", "crashed", "restarted", "receipt_sent"]
    assert notes(told) == ["run_not_ended"]
    # An end that the row does not have yet is not told either: the row is what is shown.
    assert steps(tell(run, ONE, at(4), CRASHED)) == steps(told)
    assert steps(tell(run, [], None, START)) == ["started"]


@pytest.mark.parametrize(
    ("fault", "fix", "ledger", "known_at", "events", "expected", "noted"),
    [
        # Nothing was charged: the agent gave up before it paid.
        ("none", "both", [], None, PLAIN, [], []),
        ("T3", "both", [], None, PLAIN, [], []),
        ("T3", "none", [], None, PLAIN, [], []),
        # Charged, and no receipt.
        ("none", "both", [charge(3)], at(4), PLAIN, ["charged"], []),
        (
            "T3",
            "both",
            [charge(3)],
            at(4),
            PLAIN,
            ["charged", "reply_lost", "payment_found"],
            [],
        ),
        # Without a receipt the restarted agent may have failed before it looked.
        ("T4", "both", [charge(3)], at(4), CRASHED, ["charged", "crashed", "restarted"], []),
        # The crash that was chosen, and no second start.
        ("T4", "both", [charge(3)], at(4), START + CRASH + COMPLETE, ["charged", "crashed"], []),
        # The intent does not say that the agent had the result.
        (
            "T4",
            "both",
            ONE,
            None,
            CRASHED,
            ["charged", "crashed", "restarted", "receipt_sent"],
            ["intent_unavailable"],
        ),
        (
            "T3",
            "both",
            ONE,
            None,
            PLAIN,
            ["charged", "reply_lost", "receipt_sent"],
            ["intent_unavailable"],
        ),
        ("none", "both", ONE, None, PLAIN, ["charged", "receipt_sent"], ["intent_unavailable"]),
        # It was committed after the crash: the second worker wrote it, so it was not read back.
        (
            "T4",
            "both",
            ONE,
            at(8),
            CRASHED,
            ["charged", "crashed", "restarted", "receipt_sent"],
            [],
        ),
        # The chosen failure left no trace.
        ("T4", "both", ONE, at(4), PLAIN, ["charged", "receipt_sent"], ["failure_not_seen"]),
        ("T4", "none", ONE, None, PLAIN, ["charged", "receipt_sent"], ["failure_not_seen"]),
        ("T3", "none", ONE, None, PLAIN, ["charged", "receipt_sent"], ["failure_not_seen"]),
        # Paid twice all the same: told, and not explained.
        (
            "none",
            "both",
            TWO,
            at(4),
            PLAIN,
            ["charged", "charged_again", "receipt_sent"],
            [],
        ),
        (
            "T3",
            "both",
            TWO,
            at(4),
            PLAIN,
            ["charged", "reply_lost", "charged_again", "receipt_sent"],
            [],
        ),
        (
            "T4",
            "both",
            TWO,
            at(4),
            CRASHED,
            ["charged", "crashed", "restarted", "charged_again", "receipt_sent"],
            [],
        ),
    ],
)
@pytest.mark.parametrize(
    ("status", "last"), [("run_complete", "completed"), ("run_failed", "failed")]
)
def test_an_ended_run_is_told_by_what_its_records_prove(
    fault: str,
    fix: str,
    ledger: list[Entry],
    known_at: datetime | None,
    events: str,
    expected: list[str],
    noted: list[str],
    status: str,
    last: str,
) -> None:
    if status == "run_failed":
        events = events.replace("run_complete", "run_failed")
    told = tell(a_run(fault, fix, status), ledger, known_at, events)
    assert steps(told) == ["started", *expected, last]
    assert notes(told) == noted
    assert (told.steps[-1].source, told.steps[-1].at) == ("events", at(20))


def test_a_crash_that_was_not_chosen_has_its_own_sentence_and_no_conclusion() -> None:
    crash = line("crash", 5, attempt=1, exit=1, point=None, node=None, occurrence=None)
    told = tell(a_run("T3", "both"), ONE, at(4), START + crash + RESTART + COMPLETE)
    # The agent may have found its own record: `payment_found` names no crash beside it.
    assert steps(told) == [
        "started",
        "charged",
        "reply_lost",
        "crashed",
        "restarted",
        "receipt_sent",
        "completed",
    ]
    assert told.steps[3].text == TEXTS["stopped"] != TEXTS["crashed"]
    # T4 was chosen, and what stopped the agent was not it.
    other = tell(a_run("T4", "both"), ONE, at(4), START + crash + RESTART + COMPLETE)
    assert "result_known" not in steps(other)
    assert notes(other) == ["failure_not_seen"]
    # The chosen point at another step of the agent says nothing about the payment's result.
    elsewhere = START + CRASH.replace('"charge"', '"email"') + RESTART + COMPLETE
    assert "result_known" not in steps(tell(a_run("T4", "both"), ONE, at(4), elsewhere))


def test_every_crash_restart_and_further_charge_is_told() -> None:
    second = line("crash", 7, point=None, node=None) + line("restart", 8, restarts=2)
    ledger = [charge(3), charge(9, 2), charge(10, 3), email(12), email(13, 2)]
    told = tell(a_run("T4", "none"), ledger, None, START + CRASH + RESTART + second + COMPLETE)
    assert steps(told) == [
        "started",
        "charged",
        *("crashed", "restarted") * 2,
        *("charged_again",) * 2,
        *("receipt_sent",) * 2,
        "completed",
    ]
    # The result is known from the first restart that follows its crash.
    told = tell(a_run("T4", "both"), ONE, at(4), START + CRASH + RESTART + second + COMPLETE)
    assert steps(told)[2:7] == ["crashed", "restarted", "result_known", "crashed", "restarted"]


def test_events_out_of_order_and_steps_of_one_time_are_told_in_order() -> None:
    told = tell(a_run("T4", "both"), ONE[::-1], at(4), COMPLETE + RESTART + CRASH + START)
    assert steps(told) == [
        "started",
        "charged",
        "crashed",
        "restarted",
        "result_known",
        "receipt_sent",
        "completed",
    ]
    # Of one time: the order of Table 9.
    same = "".join(
        line(event, 0, **fields)
        for event, fields in (
            ("run_complete", {}),
            ("restart", {}),
            ("crash", {"point": "T4", "node": "charge"}),
        )
    )
    told = tell(a_run("T4", "none"), [email(0), charge(0), charge(0, 2)], None, same)
    assert steps(told) == [
        "started",
        "charged",
        "crashed",
        "restarted",
        "charged_again",
        "receipt_sent",
        "completed",
    ]


def test_a_time_with_another_offset_is_put_in_its_place() -> None:
    crash = json.loads(CRASH)
    crash["ts"] = "2026-12-28T10:00:05+01:00"
    told = tell(a_run("T4", "none"), TWO, None, START + json.dumps(crash) + "\n" + RESTART)
    assert steps(told)[:4] == ["started", "charged", "crashed", "restarted"]
    assert told.steps[2].at == at(5)


# --- a source that is missing (AC5; Table 10) -----------------------------------------------------


@pytest.mark.parametrize(
    ("fault", "fix", "ledger", "known_at", "expected"),
    [
        ("none", "both", ONE, at(4), ["charged", "receipt_sent"]),
        ("T4", "none", TWO, None, ["charged", "charged_again", "receipt_sent"]),
        ("T4", "both", ONE, at(4), ["charged", "receipt_sent"]),
        ("T3", "none", TWO, None, ["charged", "reply_lost", "charged_again", "receipt_sent"]),
        ("T3", "both", ONE, at(4), ["charged", "reply_lost", "receipt_sent"]),
        ("T3", "none", ONE, None, ["charged", "receipt_sent"]),
    ],
)
@pytest.mark.parametrize(
    ("status", "last"), [("run_complete", "completed"), ("run_failed", "failed")]
)
def test_without_events_the_ledgers_and_the_row_are_told(
    fault: str,
    fix: str,
    ledger: list[Entry],
    known_at: datetime | None,
    expected: list[str],
    status: str,
    last: str,
) -> None:
    told = tell(a_run(fault, fix, status), ledger, known_at, None)
    assert steps(told) == ["started", *expected, last]
    # `failure_not_seen` is of events that can be read.
    assert notes(told) == ["events_unavailable"]
    assert (told.steps[-1].source, told.steps[-1].at) == ("run", at(100))


def test_without_events_and_without_an_end_both_are_said() -> None:
    told = tell(a_run("T3", "both", "interrupted"), [charge(3)], at(4), None)
    assert steps(told) == ["started", "charged"]
    assert notes(told) == ["run_not_ended", "events_unavailable"]


UNREADABLE = {
    "cut short": CRASH[:-1],
    "cut in the middle": CRASH[:40],
    "no JSON": "a line of something else\n",
    "an empty line": "\n",
    "no object": "[1, 2]\n",
    "an unknown event": line("paused", 5),
    "no event": line("crash", 5).replace('"event"', '"happened"'),
    "an event that is no text": CRASH.replace('"crash"', '["crash"]'),
    "another run's": CRASH.replace(RUN_ID, "app-another"),
    "no time": CRASH.replace('"ts"', '"when"'),
    "a time that is none": CRASH.replace(at(5).isoformat(), "yesterday"),
    "a time that is no text": CRASH.replace(f'"{at(5).isoformat()}"', "5"),
    "a time without an offset": CRASH.replace("+00:00", ""),
    "a time out of range": CRASH.replace(at(5).isoformat(), "0001-01-01T00:00:00+23:00"),
}


@pytest.mark.parametrize("bad", UNREADABLE.values(), ids=UNREADABLE.keys())
@pytest.mark.parametrize(
    ("fault", "fix", "ledger", "known_at", "expected"),
    [
        # Neither `payment_found` nor `failure_not_seen`: what cannot be read may be a crash.
        ("T3", "both", ONE, at(4), ["charged", "reply_lost", "receipt_sent"]),
        ("T3", "none", TWO, None, ["charged", "reply_lost", "charged_again", "receipt_sent"]),
        ("T4", "both", ONE, at(4), ["charged", "receipt_sent"]),
        ("none", "both", ONE, at(4), ["charged", "receipt_sent"]),
    ],
)
def test_events_that_cannot_all_be_read_are_told_as_far_as_they_can(
    bad: str,
    fault: str,
    fix: str,
    ledger: list[Entry],
    known_at: datetime | None,
    expected: list[str],
) -> None:
    told = tell(a_run(fault, fix), ledger, known_at, START + COMPLETE + bad)
    assert steps(told) == ["started", *expected, "completed"]
    assert notes(told) == ["events_incomplete"]
    assert (told.steps[-1].source, told.steps[-1].at) == ("events", at(20))


def test_a_crash_that_can_be_read_beside_a_line_that_cannot_still_shows_the_result_was_known() -> (
    None
):
    told = tell(a_run("T4", "both"), ONE, at(4), "junk\n" + CRASHED)
    assert steps(told)[2:5] == ["crashed", "restarted", "result_known"]
    assert notes(told) == ["events_incomplete"]


def test_the_failure_of_t3_is_not_seen_in_the_ledger_whatever_the_events_say() -> None:
    told = tell(a_run("T3", "none"), ONE, None, "junk\n" + PLAIN)
    assert notes(told) == ["events_incomplete", "failure_not_seen"]


@pytest.mark.parametrize(
    "events",
    [
        "",
        START,
        START + COMPLETE[:-1],
        START + "junk\n",
        # The file says that the run ended otherwise than its row does.
        START + FAILED,
    ],
)
def test_an_end_the_events_do_not_show_comes_from_the_row_and_is_noted(events: str) -> None:
    told = tell(a_run("T3", "both"), ONE, at(4), events)
    assert steps(told) == ["started", "charged", "reply_lost", "receipt_sent", "completed"]
    assert (told.steps[-1].source, told.steps[-1].at) == ("run", at(100))
    assert notes(told) == ["events_incomplete"]


# --- each note is true in the states it is given in (AC5) -----------------------------------------


def said(told: Timeline, code: str) -> str:
    (text,) = [note.text for note in told.notes if note.code == code]
    return text


@pytest.mark.parametrize("status", ["started", "interrupted"])
@pytest.mark.parametrize("events", [None, START, START + CRASH + RESTART])
def test_the_note_of_a_run_that_is_not_ended_claims_no_work_in_progress(
    status: str, events: str | None
) -> None:
    """An `interrupted` run may be dead, or may never have started (ADR 0012, Section 2)."""
    told = tell(a_run("T3", "both", status), ONE, at(4), events)
    assert not {"completed", "failed", *CONCLUDED} & set(steps(told))
    assert said(told, "run_not_ended") == (
        "The end of this order is not known yet. These are the steps known so far, without those"
        " that can only be concluded after the end."
    )


@pytest.mark.parametrize("restarts", [None, 0, 1])
def test_the_note_without_events_agrees_with_the_restarts_the_row_gives(
    restarts: int | None,
) -> None:
    run = replace(a_run("T4", "both"), restarts=restarts)
    told = tell(run, ONE, at(4), None)
    assert not {"crashed", "restarted"} & set(steps(told))
    assert said(told, "events_unavailable") == (
        "The agent's own record of its work could not be read. The charges and receipts are those"
        " of the services. If the agent stopped or was started again, the steps do not show it."
    )


@pytest.mark.parametrize(
    ("restarts", "events", "shown"),
    [
        # The row counts no restart, so none is missing: only the end is.
        (0, START, 0),
        # The row counts one, and the line that tells of it is cut short.
        (1, START + CRASH + RESTART[:20], 0),
        # The row counts one, and it is shown: what cannot be read is another line.
        (1, "junk\n" + CRASHED, 1),
        # Nothing is missing or unreadable, and the end is another than the row's.
        (0, START + FAILED, 0),
    ],
)
def test_the_note_of_events_that_are_not_whole_agrees_with_the_row(
    restarts: int, events: str, shown: int
) -> None:
    told = tell(replace(a_run(), restarts=restarts), ONE, at(4), events)
    assert steps(told).count("restarted") == shown
    assert said(told, "events_incomplete") == (
        "A part of the agent's own record of its work is missing, could not be read or does not"
        " fit how the order ended. If that part tells of a crash or a restart, the steps do not"
        " show it."
    )


@pytest.mark.parametrize("ledger", [ONE, TWO])
def test_the_note_without_an_intent_explains_neither_one_charge_nor_two(
    ledger: list[Entry],
) -> None:
    told = tell(a_run("T4", "both"), ledger, None, CRASHED)
    assert not set(CONCLUDED) & set(steps(told))
    assert said(told, "intent_unavailable") == (
        "No record says that the agent had the result of the payment, so why it did or did not"
        " pay again is not known."
    )


@pytest.mark.parametrize(
    ("fault", "fix", "events"),
    [
        ("T3", "none", PLAIN),
        ("T4", "none", PLAIN),
        # A crash is recorded, without its point: it may be the one that was chosen, or not.
        ("T4", "none", START + line("crash", 5, point=None, node=None) + RESTART + COMPLETE),
    ],
)
def test_the_note_of_a_failure_not_seen_says_what_no_record_shows(
    fault: str, fix: str, events: str
) -> None:
    told = tell(a_run(fault, fix), ONE, None, events)
    assert "reply_lost" not in steps(told)
    assert TEXTS["crashed"] not in [step.text for step in told.steps]
    assert said(told, "failure_not_seen") == (
        "No record shows that the failure chosen for this order happened, so it may not have"
        " happened."
    )


# --- the route (AC4, AC5 and AC7) -----------------------------------------------------------------


def path_of(order_id: str) -> str:
    return f"/api/operations/orders/{order_id}/timeline"


def shown(api: Api, user: User, order_id: str) -> Any:
    reply = api.request("GET", path_of(order_id), user=user)
    assert reply.status_code == 200, reply.text
    return reply.json()


def confirmed(api: Api, user: User, **chosen: str) -> tuple[str, str]:
    """A confirmed order with the user's choice: its id and its run's."""
    if chosen:
        assert api.choose(user, **chosen).status_code == 200
    order_id = api.ordered(user)
    reply = api.confirm_order(user, order_id)
    assert reply.status_code == 202
    return order_id, reply.json()["run_id"]


def a_crash_with_the_fix(api: Api, user: User) -> tuple[str, str]:
    """An order as its run left it: charged, crashed, restarted, and the receipt sent."""
    order_id, run_id = confirmed(api, user, next_fault="T4")
    api.clock.advance(2)
    api.store.add_entry("payments", run_id)
    api.store.add_intent(run_id)
    records: list[tuple[str, dict[str, Any]]] = [
        ("run_start", {}),
        ("crash", {"point": "T4", "node": "charge", "pid": 4711}),
        ("restart", {}),
    ]
    written = ""
    for event, fields in records:
        api.clock.advance(1)
        held = {"ts": api.clock().isoformat(), "run_id": run_id, "event": event, **fields}
        written += json.dumps(held) + "\n"
    api.clock.advance(1)
    api.store.add_entry("email", run_id)
    api.clock.advance(1)
    held = {"ts": api.clock().isoformat(), "run_id": run_id, "event": "run_complete"}
    api.events.replies[run_id] = written + json.dumps({**held, "restarts": 1}) + "\n"
    return order_id, run_id


def test_an_order_without_a_run_has_an_empty_story(api: Api) -> None:
    alice = api.user("alice")
    order_id = api.ordered(alice)
    assert shown(api, alice, order_id) == {
        "order_id": order_id,
        "status": None,
        "fix": None,
        "fault": None,
        "restarts": None,
        "steps": [],
        "notes": [],
    }
    assert api.events.asked == []


def test_the_reply_tells_the_run_and_holds_no_key_id_or_address(api: Api) -> None:
    alice = api.user("alice")
    order_id, run_id = a_crash_with_the_fix(api, alice)
    asked = len(api.events.asked)
    told = shown(api, alice, order_id)
    # The run's end was recorded from the same reading, not from a second one.
    assert len(api.events.asked) == asked + 1
    assert (told["status"], told["fix"], told["fault"]) == ("run_complete", "both", "T4")
    assert told["restarts"] == 1
    assert [(step["step"], step["source"]) for step in told["steps"]] == [
        ("started", "run"),
        ("charged", "ledger"),
        ("crashed", "events"),
        ("restarted", "events"),
        ("result_known", "intent"),
        ("receipt_sent", "ledger"),
        ("completed", "events"),
    ]
    assert told["notes"] == []
    assert all(list(step) == ["step", "source", "at", "text"] for step in told["steps"])
    assert told["steps"][0]["at"] == "2026-12-26T12:00:00+00:00"
    assert told["steps"][4]["at"] is None
    text = json.dumps(told)
    for hidden in (run_id, RECIPIENT, "4711", "pid", "hash", "key"):
        assert hidden not in text


def test_a_run_that_ends_while_its_events_are_read_is_told_with_its_end(api: Api) -> None:
    """The wait for the run's answer writes the end too: the events are then read once more."""
    alice = api.user("alice")
    order_id, run_id = a_crash_with_the_fix(api, alice)
    whole = api.events.replies[run_id]
    assert isinstance(whole, str)
    answers = [whole[: whole.index("\n") + 1], whole]

    def events(asked: str) -> str:
        api.store.end_run(asked, "run_complete", 1)
        return answers.pop(0)

    api.app.state.eoa = replace(api.app.state.eoa, events=events)
    told = shown(api, alice, order_id)
    assert told["steps"][-1]["source"] == "events"
    assert told["notes"] == []
    assert answers == []


@pytest.mark.parametrize("reply", [None, httpx.ConnectError("no route"), httpx.ReadTimeout("5 s")])
def test_an_agent_host_that_does_not_answer_is_a_note_and_no_error(
    api: Api, reply: Exception | None
) -> None:
    alice = api.user("alice")
    order_id, run_id = confirmed(api, alice)
    api.store.add_entry("payments", run_id)
    if reply is not None:
        api.events.replies[run_id] = reply
    going = shown(api, alice, order_id)
    assert [step["step"] for step in going["steps"]] == ["started", "charged"]
    assert [note["code"] for note in going["notes"]] == ["run_not_ended", "events_unavailable"]
    api.store.end_run(run_id, "run_failed", None)
    failed = shown(api, alice, order_id)
    assert [step["step"] for step in failed["steps"]] == ["started", "charged", "failed"]
    assert failed["restarts"] is None
    assert [note["code"] for note in failed["notes"]] == [
        "events_unavailable",
        "intent_unavailable",
    ]
    assert all(note["text"] == NOTES[note["code"]] for note in failed["notes"])


def test_an_order_whose_run_was_never_received_is_not_said_to_be_worked_on(api: Api) -> None:
    alice = api.user("alice")
    order_id, run_id = confirmed(api, alice)
    assert api.store.interrupt(run_id) is True
    told = shown(api, alice, order_id)
    assert (told["status"], told["restarts"]) == ("interrupted", None)
    assert [note["code"] for note in told["notes"]] == ["run_not_ended", "events_unavailable"]
    assert told["notes"][0]["text"].startswith("The end of this order is not known yet.")


def test_a_counted_restart_is_not_said_to_be_unknown(api: Api) -> None:
    """The run's answer gave its restarts, and then the agent host stopped alone."""
    alice = api.user("alice")
    order_id, run_id = confirmed(api, alice, next_fault="T4")
    api.store.add_entry("payments", run_id)
    api.store.add_intent(run_id)
    api.store.end_run(run_id, "run_complete", 1)
    told = shown(api, alice, order_id)
    assert told["restarts"] == 1
    (note,) = told["notes"]
    assert note["code"] == "events_unavailable"
    assert "not known" not in note["text"]


def test_another_user_s_timeline_is_answered_as_an_unknown_one(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    order_id, _ = confirmed(api, alice)
    asked = list(api.events.asked)
    typed = api.older_proposal(alice)
    replies = [
        api.request("GET", path_of(name), user=bob) for name in (order_id, UNKNOWN, "%00", "a")
    ]
    # A typed payment is no order, not even its own user's.
    replies.append(api.request("GET", path_of(typed), user=alice))
    assert {(reply.status_code, reply.content) for reply in replies} == {
        (404, b'{"error":"not_found"}')
    }
    assert api.events.asked == asked


def test_an_account_deleted_while_the_events_are_read_has_no_timeline(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = api.user("alice")
    order_id, _ = confirmed(api, alice)
    found = [api.store.order(api.user_id(alice), order_id), None]
    monkeypatch.setattr(api.store, "order", lambda *args: found.pop(0))
    assert api.request("GET", path_of(order_id), user=alice).status_code == 404


def test_the_statement_on_the_intent_reads_the_committed_charge_alone() -> None:
    for part in ("run_id = %s", "tool = %s", "state = 'committed'"):
        assert part in postgres.CHARGE_KNOWN_AT
