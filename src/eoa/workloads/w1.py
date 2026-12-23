"""Workload W1 (plan Section 4.2): charge a payment, then email a confirmation.

The graph is `plan` -> `charge` -> `notify` -> `done`:

- `plan` asks the model what to do; it replies with two tool calls, `charge` then `notify`.
- `charge` runs the model's `charge` call through the injected payments tool.
- `notify` runs the model's `notify` call through the injected email tool.
- `done` marks the run finished, the state the checker compares with the ledgers.

Each tool node makes exactly one tool call per execution (ADR 0002's facts rest on that). The
tools and the model are parameters of `build`: the unit tests inject in-process recording
doubles and the scripted model (ADR 0006); the runtime (ticket 2.3) binds the real services, and
a live chat model would bind the same way, without a change to the graph.

A tool node retries a call that fails with a connection error, through the LangGraph
`RetryPolicy` `TOOL_RETRY` (bounded attempts), as an agent runtime would: with the `lost_reply`
fault (T3, plan Section 4.3) the effect is committed but the reply is lost, so the retry makes
the call again. Any other error fails the node at once.

`crashpoint`, when given, is called as `crashpoint(point, node)` inside each tool node: `"T2"`
after the model decided the call and before the request is sent, `"T4"` after the reply arrived
and before the node returns (plan Section 4.3). The runtime's crash points hook in there.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Any, Protocol, TypedDict

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolCall, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import RetryPolicy

from eoa.model.scripted import Script, ScriptedCall

# The ledger tool names of the two effects (the charge's is `eoa.services.payments.TOOL`).
CHARGE_EFFECT = "payments.charge"
EMAIL_EFFECT = "email.send"

# The expected-effect multiset of one run (plan Section 4.1, rule 5): exactly one charge and
# one email, whatever faults the run went through. The checker compares the ledgers with it.
EXPECTED_EFFECTS: Mapping[str, int] = MappingProxyType({CHARGE_EFFECT: 1, EMAIL_EFFECT: 1})

# The super-step `plan` runs in: the first after the input (ADR 0002, fact N0).
PLAN_STEP = 1

CHARGE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "charge",
        "description": "Charge the customer's card for this run, in cents.",
        "parameters": {
            "type": "object",
            "properties": {"amount_cents": {"type": "integer", "minimum": 1}},
            "required": ["amount_cents"],
        },
    },
}
NOTIFY_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "notify",
        "description": "Email the customer a confirmation.",
        "parameters": {
            "type": "object",
            "properties": {
                "to": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
            },
            "required": ["to", "subject", "body"],
        },
    },
}

# Connection errors only. Such an error does not say whether the request reached the service:
# a refused connect did not, but a reset or a connection closed after sending may have, so the
# retry can repeat an effect the service already committed (T3's duplicate).
CONNECTION_ERRORS: tuple[type[Exception], ...] = (
    ConnectionError,  # reset, refused, aborted, broken pipe
    httpx.NetworkError,  # connect, read, write, close
    httpx.RemoteProtocolError,  # the server closed the connection without a reply
)


def is_connection_error(error: Exception) -> bool:
    """Whether a tool call failed for a connection error, the one failure W1 retries."""
    return isinstance(error, CONNECTION_ERRORS)


TOOL_RETRY = RetryPolicy(
    max_attempts=3,
    initial_interval=0.05,
    backoff_factor=2.0,
    max_interval=1.0,
    jitter=False,
    retry_on=is_connection_error,
)


class ChargeTool(Protocol):
    """Charge `amount_cents` for `run_id`; return the effect id."""

    def __call__(self, run_id: str, amount_cents: int, /) -> int: ...


class NotifyTool(Protocol):
    """Email `to` for `run_id`; return the effect id."""

    def __call__(self, run_id: str, to: str, subject: str, body: str, /) -> int: ...


@dataclass(frozen=True)
class Tools:
    """The tools W1 calls, injected by the caller."""

    charge: ChargeTool
    notify: NotifyTool


CrashPoint = Callable[[str, str], None]
"""`crashpoint(point, node)`, called at `"T2"` and `"T4"` inside each tool node."""


class State(TypedDict, total=False):
    # The run's input.
    run_id: str
    amount_cents: int
    email: str
    # The conversation: the task, the model's decision, the tool results.
    messages: Annotated[list[AnyMessage], add_messages]
    # The effect ids the tools returned, and the end marker.
    charge_id: int
    email_id: int
    done: bool


def script(amount_cents: int = 1250, email: str = "customer@example.test") -> Script:
    """The scripted model's decisions for one W1 run: at `plan`, charge then notify."""
    return {
        ("plan", PLAN_STEP): (
            ScriptedCall("charge", {"amount_cents": amount_cents}),
            ScriptedCall(
                "notify",
                {
                    "to": email,
                    "subject": "Payment received",
                    "body": f"We charged {amount_cents} cents to your card.",
                },
            ),
        ),
    }


def _decided_call(state: State, tool: str) -> ToolCall:
    """The model's one call of `tool` in its latest decision."""
    for message in reversed(state.get("messages", [])):
        if isinstance(message, AIMessage):
            calls = [call for call in message.tool_calls if call["name"] == tool]
            if len(calls) != 1:
                raise ValueError(f"the model decided {len(calls)} calls of {tool!r}, not 1")
            return calls[0]
    raise ValueError(f"no model decision holds a call of {tool!r}")


def _reply(call: ToolCall, effect_id: int) -> ToolMessage:
    call_id = call["id"]
    if call_id is None:
        raise ValueError(f"the model's call of {call['name']!r} has no id")
    return ToolMessage(
        content=str(effect_id), tool_call_id=call_id, name=call["name"], id=f"result-{call_id}"
    )


def build(
    model: BaseChatModel, tools: Tools, crashpoint: CrashPoint | None = None
) -> StateGraph[State]:
    """The W1 graph, uncompiled; the caller compiles it with its checkpointer."""
    planner = model.bind_tools([CHARGE_TOOL, NOTIFY_TOOL])

    def point(name: str, node: str) -> None:
        if crashpoint is not None:
            crashpoint(name, node)

    def plan(state: State) -> State:
        run_id = state["run_id"]
        task = HumanMessage(
            content=(
                f"Run {run_id}: charge the customer {state['amount_cents']} cents, then"
                f" email a confirmation to {state['email']}."
            ),
            id=f"task-{run_id}",
        )
        return {"messages": [task, planner.invoke([task])]}

    def charge(state: State) -> State:
        call = _decided_call(state, "charge")
        point("T2", "charge")
        charge_id = tools.charge(state["run_id"], int(call["args"]["amount_cents"]))
        point("T4", "charge")
        return {"charge_id": charge_id, "messages": [_reply(call, charge_id)]}

    def notify(state: State) -> State:
        call = _decided_call(state, "notify")
        args = call["args"]
        point("T2", "notify")
        email_id = tools.notify(
            state["run_id"], str(args["to"]), str(args["subject"]), str(args["body"])
        )
        point("T4", "notify")
        return {"email_id": email_id, "messages": [_reply(call, email_id)]}

    def done(state: State) -> State:
        return {"done": True}

    builder = StateGraph(State)
    builder.add_node("plan", plan)
    builder.add_node("charge", charge, retry_policy=TOOL_RETRY)
    builder.add_node("notify", notify, retry_policy=TOOL_RETRY)
    builder.add_node("done", done)
    builder.add_edge(START, "plan")
    builder.add_edge("plan", "charge")
    builder.add_edge("charge", "notify")
    builder.add_edge("notify", "done")
    builder.add_edge("done", END)
    return builder
