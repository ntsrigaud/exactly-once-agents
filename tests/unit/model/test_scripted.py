"""Unit tests of the scripted chat model (ticket 2.2, ADR 0006)."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from eoa.model.scripted import ScriptedCall, ScriptedChatModel, ScriptError

CHARGE = {
    "type": "function",
    "function": {
        "name": "charge",
        "description": "Charge the customer.",
        "parameters": {
            "type": "object",
            "properties": {"amount_cents": {"type": "integer"}},
            "required": ["amount_cents"],
        },
    },
}
NOTIFY = {
    "type": "function",
    "function": {
        "name": "notify",
        "description": "Email the customer.",
        "parameters": {
            "type": "object",
            "properties": {"to": {"type": "string"}},
            "required": ["to"],
        },
    },
}

SCRIPT = {
    ("plan", 1): (
        ScriptedCall("charge", {"amount_cents": 1250}),
        ScriptedCall("notify", {"to": "a@example.test"}),
    ),
    ("plan", 2): (ScriptedCall("notify", {"to": "b@example.test"}),),
}
TASK = [HumanMessage(content="Charge the customer, then email them.", id="task")]


def at(node: str, step: int) -> RunnableConfig:
    """The config LangGraph gives a model invoked inside `node` at super-step `step`."""
    return {"metadata": {"langgraph_node": node, "langgraph_step": step}}


def decide(model: ScriptedChatModel, node: str = "plan", step: int = 1) -> AIMessage:
    reply = model.bind_tools([CHARGE, NOTIFY]).invoke(TASK, at(node, step))
    assert isinstance(reply, AIMessage)
    return reply


def test_is_a_langchain_chat_model() -> None:
    """The graph codes against the chat-model interface, so a live model could replace it."""
    assert isinstance(ScriptedChatModel(script=SCRIPT, seed=1), BaseChatModel)


def test_returns_the_scripted_tool_calls_for_the_node_and_step() -> None:
    reply = decide(ScriptedChatModel(script=SCRIPT, seed=1))
    assert [(call["name"], call["args"]) for call in reply.tool_calls] == [
        ("charge", {"amount_cents": 1250}),
        ("notify", {"to": "a@example.test"}),
    ]
    assert reply.content == ""


def test_the_step_selects_the_decision() -> None:
    reply = decide(ScriptedChatModel(script=SCRIPT, seed=1), step=2)
    assert [(call["name"], call["args"]) for call in reply.tool_calls] == [
        ("notify", {"to": "b@example.test"}),
    ]


def test_same_seed_gives_identical_decisions() -> None:
    """AC2: given a seed, two runs of the model make identical tool-call decisions."""
    first = decide(ScriptedChatModel(script=SCRIPT, seed=7))
    second = decide(ScriptedChatModel(script=SCRIPT, seed=7))
    assert first.tool_calls == second.tool_calls
    assert first.id == second.id
    assert all(call["id"] for call in first.tool_calls)
    assert len({call["id"] for call in first.tool_calls}) == len(first.tool_calls)


def test_another_seed_changes_only_the_call_ids() -> None:
    first = decide(ScriptedChatModel(script=SCRIPT, seed=7))
    other = decide(ScriptedChatModel(script=SCRIPT, seed=8))
    assert [c["id"] for c in first.tool_calls] != [c["id"] for c in other.tool_calls]
    assert [(c["name"], c["args"]) for c in first.tool_calls] == [
        (c["name"], c["args"]) for c in other.tool_calls
    ]


def test_returned_args_do_not_alias_the_script() -> None:
    model = ScriptedChatModel(script=SCRIPT, seed=1)
    decide(model).tool_calls[0]["args"]["amount_cents"] = 1
    assert decide(model).tool_calls[0]["args"] == {"amount_cents": 1250}


def test_an_unscripted_node_or_step_raises() -> None:
    model = ScriptedChatModel(script=SCRIPT, seed=1)
    with pytest.raises(ScriptError, match="'charge' at step 1"):
        decide(model, node="charge")
    with pytest.raises(ScriptError, match="'plan' at step 3"):
        decide(model, step=3)


def test_a_call_outside_a_graph_node_raises() -> None:
    with pytest.raises(ScriptError, match="outside a LangGraph node"):
        ScriptedChatModel(script=SCRIPT, seed=1).invoke(TASK)


def test_a_scripted_call_to_an_unbound_tool_raises() -> None:
    """As a provider API would reject it, the model never calls a tool it was not given."""
    model = ScriptedChatModel(script=SCRIPT, seed=1)
    with pytest.raises(ScriptError, match=r"'charge'.*not bound"):
        model.bind_tools([NOTIFY]).invoke(TASK, at("plan", 1))


def test_tool_choice_is_refused() -> None:
    with pytest.raises(ValueError, match="tool_choice"):
        ScriptedChatModel(script=SCRIPT, seed=1).bind_tools([CHARGE], tool_choice="charge")


class _State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]


def test_reads_node_and_step_from_langgraph() -> None:
    """Inside a graph the model keys its decision by the node and super-step LangGraph runs."""
    model = ScriptedChatModel(script=SCRIPT, seed=3)

    def plan(state: _State) -> dict[str, Any]:
        return {"messages": [model.bind_tools([CHARGE, NOTIFY]).invoke(TASK)]}

    builder = StateGraph(_State)
    builder.add_node("plan", plan)
    builder.add_edge(START, "plan")
    builder.add_edge("plan", END)
    result = builder.compile().invoke({"messages": []})
    reply = result["messages"][-1]
    assert isinstance(reply, AIMessage)
    assert reply.tool_calls == decide(ScriptedChatModel(script=SCRIPT, seed=3)).tool_calls
