"""Workload W1, minimal (ticket 1.3): a LangGraph graph whose `charge` node calls payments once.

Ticket 2.2 grows it to the plan's `plan` -> `charge` -> `notify` -> `done` with the scripted
model and declares its expected-effect multiset; nothing here is a frozen interface yet.
"""

from __future__ import annotations

from collections.abc import Callable

from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from eoa.services import payments


class State(TypedDict, total=False):
    run_id: str
    amount_cents: int
    charge_id: int


def build(dsn: str, after_charge: Callable[[], None] | None = None) -> StateGraph:
    """The W1 graph, uncompiled; the caller compiles it with its checkpointer.

    `after_charge` runs inside the `charge` node once the payments reply has arrived and before
    the node returns: the T4 crash point (plan Section 4.3) hooks in there.
    """

    def charge(state: State) -> State:
        charge_id = payments.charge(dsn, state["run_id"], state["amount_cents"])
        if after_charge is not None:
            after_charge()
        return {"charge_id": charge_id}

    builder = StateGraph(State)
    builder.add_node("charge", charge)
    builder.add_edge(START, "charge")
    builder.add_edge("charge", END)
    return builder
