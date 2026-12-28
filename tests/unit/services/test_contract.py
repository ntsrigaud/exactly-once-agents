"""The frozen interfaces of ADR 0005 (ticket 2.1, AC4): their values, and what they accept.

Every later ticket builds on these names: W1 (ticket 2.2) on the tool names, the runtime
(ticket 2.3) on the crash points, the run protocol and the run directory, the checker
(ticket 3.1) on the verdict fields. A change to any value here is a change to ADR 0005.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from eoa.services import contract
from eoa.services.contract import RunConfig, Variants, Verdict


def test_the_tool_names_are_those_w1_counts() -> None:
    assert contract.SERVICES == ("payments", "email")
    assert dict(contract.TOOLS) == {"payments": "payments.charge", "email": "email.send"}


def test_each_service_has_its_ledger_table_and_port() -> None:
    assert dict(contract.LEDGER_TABLES) == {"payments": "payments_ledger", "email": "email_ledger"}
    assert dict(contract.SERVICE_PORTS) == {"payments": 8001, "email": 8002}


def test_the_ledger_columns_are_frozen_in_order() -> None:
    assert contract.LEDGER_COLUMNS == (
        "effect_id",
        "tool",
        "args_hash",
        "idempotency_key",
        "run_id",
        "committed_at",
    )


def test_the_crash_points_are_those_of_plan_section_4_3() -> None:
    assert contract.WORKER_CRASH_POINTS == ("T2", "T4", "T5", "T6")
    assert contract.SERVICE_CRASH_POINTS == ("T3",)
    assert contract.CRASH_POINTS == ("T2", "T3", "T4", "T5", "T6")
    assert contract.FAULTS == ("none", "T2", "T3", "T4", "T5", "T6")
    # late_commit (L) is cut: plan Section 10.2, cut 2.
    assert "L" not in contract.FAULTS


def test_the_cell_axes_are_those_of_plan_section_4_5() -> None:
    assert contract.DURABILITIES == ("exit", "async", "sync")
    assert contract.FIXES == ("none", "client", "server", "both")


def test_the_service_api_paths_are_frozen() -> None:
    assert contract.HEALTH_PATH == "/health"
    assert contract.EFFECTS_PATH == "/effects"
    assert contract.VARIANTS_PATH == "/runs/{run_id}/variants"
    assert contract.IDEMPOTENCY_HEADER == "Idempotency-Key"


def test_the_run_directory_layout_is_frozen() -> None:
    assert contract.RUNS_ROOT == "experiments/runs"
    assert contract.RUN_DIR_FILES == (
        "config.json",
        "versions.json",
        "events.jsonl",
        "ledger.csv",
        # The agent's final state, which the checker's belief_mismatch reads (ticket 3.1, #11).
        "state.json",
        "verdict.json",
    )
    assert contract.run_dir(Path("/data"), "r-1") == Path("/data/experiments/runs/r-1")


@pytest.mark.parametrize("run_id", ["", "../x", "a/b", ".hidden", "x" * 65, "sp ace"])
def test_a_run_id_that_is_not_a_plain_directory_name_is_refused(run_id: str) -> None:
    with pytest.raises(ValueError, match="run_id"):
        contract.run_dir(Path("/data"), run_id)
    with pytest.raises(ValueError, match="run_id"):
        RunConfig(run_id=run_id, durability="async", fault="none")


def test_the_events_are_frozen() -> None:
    assert contract.EVENT_FIELDS == ("ts", "run_id", "event")
    assert contract.EVENTS == (
        "run_start",
        "worker_start",
        "crash",
        "restart",
        "run_complete",
        "run_failed",
    )


def test_the_verdict_fields_are_those_of_plan_section_4_2() -> None:
    assert contract.VERDICT_FIELDS == (
        "duplicates",
        "missing",
        "belief_mismatch",
        "restarts",
        "recovery_ms",
        "run_ms",
    )


def test_a_verdict_serialises_its_fields_in_order() -> None:
    verdict = Verdict(
        duplicates=1, missing=0, belief_mismatch=False, restarts=1, recovery_ms=812.5, run_ms=2405.0
    )
    assert list(verdict.to_json()) == list(contract.VERDICT_FIELDS)
    assert verdict.to_json()["recovery_ms"] == 812.5
    assert Verdict.from_json(verdict.to_json()) == verdict


def test_a_verdict_without_a_crash_has_no_recovery_time() -> None:
    verdict = Verdict(
        duplicates=0, missing=0, belief_mismatch=False, restarts=0, recovery_ms=None, run_ms=900.0
    )
    assert verdict.to_json()["recovery_ms"] is None


@pytest.mark.parametrize("field", ["duplicates", "missing", "restarts", "run_ms"])
def test_a_verdict_refuses_a_negative_count_or_time(field: str) -> None:
    fields = {
        "duplicates": 0,
        "missing": 0,
        "belief_mismatch": False,
        "restarts": 0,
        "recovery_ms": None,
        "run_ms": 1.0,
        field: -1,
    }
    with pytest.raises(ValueError, match=field):
        Verdict(**fields)  # type: ignore[arg-type]  # one dict holds the values of every type


def test_a_verdict_refuses_unknown_or_missing_fields() -> None:
    fields = Verdict(
        duplicates=0, missing=0, belief_mismatch=False, restarts=0, recovery_ms=None, run_ms=1.0
    ).to_json()
    with pytest.raises(ValueError, match="extra"):
        Verdict.from_json({**fields, "extra": 1})
    del fields["missing"]
    with pytest.raises(ValueError, match="missing"):
        Verdict.from_json(fields)


def test_a_run_config_round_trips_through_json() -> None:
    config = RunConfig(run_id="r-1", durability="sync", fault="T4", occurrence=2, seed=7)
    assert config.to_json() == {
        "run_id": "r-1",
        "workload": "w1",
        "durability": "sync",
        "fault": "T4",
        "occurrence": 2,
        "fix": "none",
        "seed": 7,
    }
    assert RunConfig.from_json(config.to_json()) == config


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("durability", "eventually"),
        ("fault", "L"),
        ("fault", "late_commit"),
        ("fix", "magic"),
        ("workload", "w9"),
        ("occurrence", 0),
    ],
)
def test_a_run_config_refuses_a_value_outside_its_axis(field: str, value: object) -> None:
    fields: dict[str, object] = {"run_id": "r-1", "durability": "async", "fault": "none"}
    fields[field] = value
    with pytest.raises(ValueError, match=field):
        RunConfig.from_json(fields)


def test_a_run_config_refuses_an_unknown_field() -> None:
    with pytest.raises(ValueError, match="colour"):
        RunConfig.from_json(
            {"run_id": "r-1", "durability": "async", "fault": "none", "colour": "red"}
        )


# --- The run's input (ADR 0005, amended 2026-12-26; ticket 5.2, #166) -------------------------

RECIPIENT = "ada.lovelace+receipt@example.org"
SEVEN = ["run_id", "workload", "durability", "fault", "occurrence", "fix", "seed"]
# Runs as the matrix names them, each with the body `AgentHostClient.run` sends for it and the
# text the supervisor puts on the worker's command line and the harness writes to `config.json`.
MATRIX_BODIES = [
    (
        {"run_id": "smoke-sync-T4-none-r0", "durability": "sync", "fault": "T4"},
        b'{"run_id":"smoke-sync-T4-none-r0","workload":"w1","durability":"sync","fault":"T4",'
        b'"occurrence":1,"fix":"none","seed":0}',
        '{"run_id": "smoke-sync-T4-none-r0", "workload": "w1", "durability": "sync",'
        ' "fault": "T4", "occurrence": 1, "fix": "none", "seed": 0}',
    ),
    (
        {
            "run_id": "m01-exit-T3-both-r7",
            "durability": "exit",
            "fault": "T3",
            "occurrence": 2,
            "fix": "both",
            "seed": 7,
        },
        b'{"run_id":"m01-exit-T3-both-r7","workload":"w1","durability":"exit","fault":"T3",'
        b'"occurrence":2,"fix":"both","seed":7}',
        '{"run_id": "m01-exit-T3-both-r7", "workload": "w1", "durability": "exit",'
        ' "fault": "T3", "occurrence": 2, "fix": "both", "seed": 7}',
    ),
]


@pytest.mark.parametrize(("fields", "body", "text"), MATRIX_BODIES)
def test_ac1_a_run_config_without_an_input_is_the_json_it_was_byte_for_byte(
    fields: dict[str, object], body: bytes, text: str
) -> None:
    config = RunConfig.from_json(fields)
    assert (config.amount_cents, config.recipient) == (None, None)
    assert list(config.to_json()) == SEVEN
    # The request body of the matrix, as the agent host's client makes it.
    request = httpx.Request("POST", "http://agent-host:8003/runs", json=config.to_json())
    assert request.content == body
    assert json.dumps(config.to_json()) == text
    assert RunConfig.from_json(json.loads(body)) == config


def with_input(amount_cents: object, recipient: object) -> RunConfig:
    return RunConfig.from_json(
        {
            "run_id": "app-1",
            "durability": "sync",
            "fault": "T4",
            "fix": "both",
            "amount_cents": amount_cents,
            "recipient": recipient,
        }
    )


def test_ac1_a_run_config_with_an_input_carries_it_after_the_seven_fields() -> None:
    config = with_input(4321, RECIPIENT)
    assert config == RunConfig(
        run_id="app-1",
        durability="sync",
        fault="T4",
        fix="both",
        amount_cents=4321,
        recipient=RECIPIENT,
    )
    data = config.to_json()
    assert list(data) == [*SEVEN, "amount_cents", "recipient"]
    assert list(data) == [*SEVEN, *contract.RUN_INPUT_FIELDS]
    assert (data["amount_cents"], data["recipient"]) == (4321, RECIPIENT)
    assert RunConfig.from_json(json.loads(json.dumps(data))) == config
    # The input changes nothing the harness sets on the services for the run.
    plain = RunConfig(run_id="app-1", durability="sync", fault="T4", fix="both")
    assert config.service_variants() == plain.service_variants()
    assert {name: data[name] for name in SEVEN} == plain.to_json()


def test_ac1_the_bounds_of_the_input_are_those_of_adr_0005() -> None:
    assert contract.AMOUNT_CENTS_MAX == 1000000
    assert contract.RECIPIENT_MAX_CHARS == 254
    assert contract.RECIPIENT_PATTERN == r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
    longest = "a" * (254 - len("@example.org")) + "@example.org"
    assert len(longest) == 254
    accepted = [(1, RECIPIENT), (1000000, RECIPIENT), (1250, longest), (1, "a@b.co")]
    for amount, recipient in accepted:
        config = with_input(amount, recipient)
        assert (config.amount_cents, config.recipient) == (amount, recipient)
    text = adr_0005()
    for value in (*contract.RUN_INPUT_FIELDS, contract.RECIPIENT_PATTERN):
        assert f"`{value}`" in text, value
    assert "an integer from 1 to 1000000, never a boolean" in text
    assert "at most 254 characters" in text


def test_a_run_config_with_both_fields_of_the_input_null_is_one_without_an_input() -> None:
    """#169, AC9: a JSON null is an absent field, so the seven names alone are written."""
    config = with_input(None, None)
    assert config == RunConfig(run_id="app-1", durability="sync", fault="T4", fix="both")
    assert (config.amount_cents, config.recipient) == (None, None)
    assert list(config.to_json()) == SEVEN


@pytest.mark.parametrize(
    ("amount_cents", "recipient"), [(1250, None), (None, RECIPIENT), (None, "nobody@nowhere")]
)
def test_ac1_a_run_config_with_exactly_one_field_of_the_input_is_refused(
    amount_cents: object, recipient: object
) -> None:
    fields: dict[str, object] = {"run_id": "app-3", "durability": "sync", "fault": "none"}
    if amount_cents is not None:
        fields["amount_cents"] = amount_cents
    if recipient is not None:
        fields["recipient"] = recipient
    with pytest.raises(ValueError, match="amount_cents and recipient") as refused:
        RunConfig.from_json(fields)
    assert str(recipient) not in str(refused.value)
    # A JSON null is an absent field: the same refusal.
    with pytest.raises(ValueError, match="amount_cents and recipient") as refused:
        with_input(amount_cents, recipient)
    assert str(recipient) not in str(refused.value)


@pytest.mark.parametrize(
    ("field", "value", "distinct"),
    [
        ("amount_cents", True, False),
        ("amount_cents", 0, False),
        ("amount_cents", -7654, True),
        ("amount_cents", 7654321, True),
        ("amount_cents", 76.54, True),
        ("amount_cents", "7654", True),
        ("recipient", "", False),
        ("recipient", 424242, True),
        ("recipient", "not-an-address", True),
        ("recipient", "nobody@nowhere", True),
        ("recipient", "nobody@nowhere.x", True),
        ("recipient", " padded@example.org", True),
        ("recipient", "newline@example.org\n", True),
        ("recipient", "one@example.org,two@example.org", True),
        ("recipient", "Name <angle@example.org>", True),
        ("recipient", "b" * (255 - len("@example.org")) + "@example.org", True),
    ],
)
def test_ac1_a_refused_input_names_the_field_and_the_rule_and_never_the_value(
    field: str, value: object, distinct: bool
) -> None:
    fields: dict[str, object] = {
        "run_id": "app-4",
        "durability": "sync",
        "fault": "none",
        "amount_cents": 1250,
        "recipient": RECIPIENT,
    }
    fields[field] = value
    with pytest.raises(ValueError, match=field) as refused:
        RunConfig.from_json(fields)
    message = str(refused.value)
    # The agent host returns this message in its 422 (ADR 0012, Section 6).
    assert RECIPIENT not in message
    if distinct:
        assert str(value).strip() not in message and repr(value) not in message
    other = "recipient" if field == "amount_cents" else "amount_cents"
    assert other not in message


def test_t3_loses_the_reply_of_the_selected_charge_only() -> None:
    config = RunConfig(run_id="r-1", durability="async", fault="T3", occurrence=2)
    assert config.service_variants() == {
        "payments": Variants(fault="lost_reply", occurrence=2),
        "email": Variants(),
    }


@pytest.mark.parametrize("fault", ["none", "T2", "T4", "T5", "T6"])
def test_a_worker_fault_leaves_the_services_at_their_defaults(fault: str) -> None:
    config = RunConfig(run_id="r-1", durability="exit", fault=fault)
    assert config.service_variants() == {"payments": Variants(), "email": Variants()}


@pytest.mark.parametrize(
    ("fix", "dedup", "readback"),
    [
        ("none", "off", "off"),
        ("client", "off", "on"),
        ("server", "on", "off"),
        ("both", "on", "on"),
    ],
)
def test_the_fix_selects_dedup_and_readback_on_both_services(
    fix: str, dedup: str, readback: str
) -> None:
    config = RunConfig(run_id="r-1", durability="sync", fault="none", fix=fix)
    expected = Variants(dedup=dedup, readback=readback)  # type: ignore[arg-type]  # str for Literal
    assert config.service_variants() == {"payments": expected, "email": expected}


def test_variants_default_to_the_plain_service() -> None:
    assert Variants().to_json() == {
        "dedup": "off",
        "readback": "off",
        "fault": "none",
        "occurrence": 1,
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("dedup", "maybe"),
        ("readback", "yes"),
        ("fault", "late_commit"),
        ("occurrence", 0),
    ],
)
def test_variants_refuse_a_value_outside_their_axis(field: str, value: object) -> None:
    fields: dict[str, object] = {field: value}
    with pytest.raises(ValueError, match=field):
        Variants.from_json(fields)


def test_service_url_prefers_the_environment() -> None:
    env = {"EOA_PAYMENTS_URL": "http://127.0.0.1:9001", "EOA_LAUNCHER": "compose"}
    assert contract.service_url("payments", env) == "http://127.0.0.1:9001"


def test_service_url_names_the_compose_service_under_compose() -> None:
    env = {"EOA_LAUNCHER": "compose"}
    assert contract.service_url("payments", env) == "http://payments:8001"
    assert contract.service_url("email", env) == "http://email:8002"


ADR_DIR = Path(__file__).resolve().parents[3] / "docs" / "adr"


def adr_0005() -> str:
    found = sorted(ADR_DIR.glob("0005-*.md"))
    assert len(found) == 1, found
    return found[0].read_text(encoding="utf-8")


def test_adr_0005_records_every_frozen_value() -> None:
    text = adr_0005()
    frozen = [
        *contract.SERVICES,
        *contract.TOOLS.values(),
        *contract.LEDGER_TABLES.values(),
        *contract.LEDGER_COLUMNS,
        *(str(port) for port in contract.SERVICE_PORTS.values()),
        contract.HEALTH_PATH,
        contract.EFFECTS_PATH,
        contract.VARIANTS_PATH,
        contract.IDEMPOTENCY_HEADER,
        *contract.FAULTS,
        *contract.DURABILITIES,
        *contract.FIXES,
        contract.RUNS_ROOT,
        *contract.RUN_DIR_FILES,
        *contract.EVENT_FIELDS,
        *contract.EVENTS,
        *contract.VERDICT_FIELDS,
        *Variants().to_json(),
        *RunConfig(run_id="r", durability="async", fault="none").to_json(),
        "lost_reply",
        "readback",
        "dedup",
    ]
    missing = [value for value in frozen if f"`{value}`" not in text]
    assert not missing, missing


def test_adr_0005_is_amended_with_the_final_state_file() -> None:
    text = adr_0005()
    amended = [line for line in text.splitlines() if line.startswith("**Amended**: ")]
    assert any("#11" in line and "`state.json`" in line for line in amended), amended
    row = next(line for line in text.splitlines() if line.startswith("| `state.json` |"))
    assert "| harness |" in row
    assert "final checkpoint" in row
    assert "`messages`" in row


def test_adr_0005_is_accepted_and_indexed() -> None:
    assert "\n**Status**: Accepted\n" in adr_0005()
    index = (ADR_DIR / "README.md").read_text(encoding="utf-8")
    row = next(line for line in index.splitlines() if line.startswith("| 0005 | ["))
    # The row's one form (`tests/unit/test_adr_index.py`, which derives the whole cell from
    # the header): ADR 0007 amends this ADR, and its latest dated amendment closes the cell.
    assert "| Accepted (amended by 0007; amended " in row


def test_service_url_fails_without_an_address() -> None:
    with pytest.raises(LookupError, match="EOA_EMAIL_URL"):
        contract.service_url("email", {"EOA_LAUNCHER": "allinone"})
    with pytest.raises(ValueError, match="ledger"):
        contract.service_url("ledger", {"EOA_LAUNCHER": "compose"})
