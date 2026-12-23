"""Unit tests of workload W1, its tools injected as in-process recording doubles (ticket 2.2)."""

from __future__ import annotations

from collections import Counter
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from eoa.model.scripted import ScriptedChatModel
from eoa.workloads import w1

RUN_ID = "run-1"
AMOUNT_CENTS = 1250
EMAIL = "customer@example.test"


class Recorder:
    """In-process doubles of the two tools: each call that returns is one recorded effect."""

    def __init__(self, charge_failures: list[Exception] | None = None) -> None:
        self.effects: list[tuple[str, dict[str, Any]]] = []
        self.charge_attempts = 0
        self.charge_failures = list(charge_failures or [])

    def charge(self, run_id: str, amount_cents: int) -> int:
        self.charge_attempts += 1
        if self.charge_failures:
            raise self.charge_failures.pop(0)
        self.effects.append(("payments.charge", {"run_id": run_id, "amount_cents": amount_cents}))
        return 100 + len(self.effects)

    def notify(self, run_id: str, to: str, subject: str, body: str) -> int:
        self.effects.append(
            ("email.send", {"run_id": run_id, "to": to, "subject": subject, "body": body})
        )
        return 200 + len(self.effects)

    def tools(self) -> w1.Tools:
        return w1.Tools(charge=self.charge, notify=self.notify)

    def counts(self) -> Counter[str]:
        return Counter(name for name, _ in self.effects)


def run_w1(
    recorder: Recorder,
    *,
    seed: int = 0,
    amount_cents: int = AMOUNT_CENTS,
    crashpoint: w1.CrashPoint | None = None,
) -> dict[str, Any]:
    model = ScriptedChatModel(script=w1.script(amount_cents=amount_cents, email=EMAIL), seed=seed)
    graph = w1.build(model, recorder.tools(), crashpoint=crashpoint)
    compiled = graph.compile(checkpointer=InMemorySaver())
    result: dict[str, Any] = compiled.invoke(
        {"run_id": RUN_ID, "amount_cents": AMOUNT_CENTS, "email": EMAIL},
        {"configurable": {"thread_id": RUN_ID}},
    )
    return result


def decision(result: dict[str, Any]) -> AIMessage:
    replies = [m for m in result["messages"] if isinstance(m, AIMessage)]
    assert len(replies) == 1, replies
    return replies[0]


def test_w1_runs_end_to_end_with_one_charge_and_one_email() -> None:
    """AC1: without a fault, W1 records exactly one charge and one email."""
    recorder = Recorder()
    result = run_w1(recorder)
    assert recorder.effects == [
        ("payments.charge", {"run_id": RUN_ID, "amount_cents": AMOUNT_CENTS}),
        (
            "email.send",
            {
                "run_id": RUN_ID,
                "to": EMAIL,
                "subject": "Payment received",
                "body": f"We charged {AMOUNT_CENTS} cents to your card.",
            },
        ),
    ]
    assert result["charge_id"] == 101
    assert result["email_id"] == 202
    assert result["done"] is True


def test_the_tool_nodes_execute_the_models_decisions() -> None:
    """`plan` asks the model; `charge` and `notify` run the calls it decided, with its args."""
    recorder = Recorder()
    result = run_w1(recorder, amount_cents=999)
    assert recorder.effects[0] == ("payments.charge", {"run_id": RUN_ID, "amount_cents": 999})
    calls = decision(result).tool_calls
    assert [call["name"] for call in calls] == ["charge", "notify"]
    replies = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert [(m.name, m.tool_call_id, m.content) for m in replies] == [
        ("charge", calls[0]["id"], "101"),
        ("notify", calls[1]["id"], "202"),
    ]


def test_the_graph_has_the_four_nodes_in_order() -> None:
    graph = w1.build(ScriptedChatModel(script=w1.script(), seed=0), Recorder().tools())
    assert set(graph.nodes) == {"plan", "charge", "notify", "done"}
    assert graph.edges == {
        ("__start__", "plan"),
        ("plan", "charge"),
        ("charge", "notify"),
        ("notify", "done"),
        ("done", "__end__"),
    }


def test_same_seed_gives_identical_decisions_across_runs() -> None:
    """AC2, through the graph: two runs with one seed decide the same tool calls, ids included."""
    first = decision(run_w1(Recorder(), seed=11))
    second = decision(run_w1(Recorder(), seed=11))
    assert first.tool_calls == second.tool_calls
    assert first.id == second.id


def test_expected_effects_are_one_charge_and_one_email() -> None:
    """AC3: the expected-effect multiset is declared next to the graph and matches a clean run."""
    # The literal, not `eoa.services.payments.TOOL`: that module imports psycopg, which needs
    # libpq, absent on a native runner; the integration test pins the two names together.
    assert dict(w1.EXPECTED_EFFECTS) == {"payments.charge": 1, "email.send": 1}
    with pytest.raises(TypeError):
        w1.EXPECTED_EFFECTS["email.send"] = 2  # type: ignore[index]  # a Mapping refuses the write
    recorder = Recorder()
    run_w1(recorder)
    assert recorder.counts() == Counter(w1.EXPECTED_EFFECTS)


def test_crashpoint_hook_fires_before_and_after_each_tool_call() -> None:
    """T2 before the request is sent, T4 after the reply arrived and before the node returns."""
    recorder = Recorder()
    seen: list[tuple[str, str, int]] = []

    def hook(point: str, node: str) -> None:
        seen.append((point, node, len(recorder.effects)))

    run_w1(recorder, crashpoint=hook)
    assert seen == [
        ("T2", "charge", 0),
        ("T4", "charge", 1),
        ("T2", "notify", 1),
        ("T4", "notify", 2),
    ]


@pytest.mark.parametrize(
    "error",
    [
        ConnectionResetError("connection reset by peer"),
        httpx.RemoteProtocolError("Server disconnected without sending a response."),
        httpx.ReadError("read failed"),
    ],
    ids=["reset", "remote-protocol", "read"],
)
def test_a_connection_error_is_retried_and_the_run_completes(error: Exception) -> None:
    """AC5: a tool call that fails with a connection error once is made again; the run finishes."""
    recorder = Recorder(charge_failures=[error])
    result = run_w1(recorder)
    assert recorder.charge_attempts == 2
    assert recorder.counts() == Counter(w1.EXPECTED_EFFECTS)
    assert result["done"] is True


def test_retries_are_bounded() -> None:
    attempts = w1.TOOL_RETRY.max_attempts
    recorder = Recorder(charge_failures=[ConnectionResetError("reset")] * attempts)
    with pytest.raises(ConnectionResetError):
        run_w1(recorder)
    assert recorder.charge_attempts == attempts
    assert 1 < attempts <= 5


def test_other_errors_are_not_retried() -> None:
    recorder = Recorder(charge_failures=[ValueError("card declined")])
    with pytest.raises(ValueError, match="card declined"):
        run_w1(recorder)
    assert recorder.charge_attempts == 1


def test_the_retry_policy_is_declared_on_the_tool_nodes_only() -> None:
    graph = w1.build(ScriptedChatModel(script=w1.script(), seed=0), Recorder().tools())
    assert graph.nodes["charge"].retry_policy == w1.TOOL_RETRY
    assert graph.nodes["notify"].retry_policy == w1.TOOL_RETRY
    assert graph.nodes["plan"].retry_policy is None
    assert graph.nodes["done"].retry_policy is None
    assert w1.is_connection_error(ConnectionRefusedError())
    assert w1.is_connection_error(httpx.ConnectError("refused"))
    assert not w1.is_connection_error(TimeoutError())
    assert not w1.is_connection_error(RuntimeError())
