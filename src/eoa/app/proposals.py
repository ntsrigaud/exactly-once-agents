"""From the text a user typed to a proposal, and what a confirmation may say (ADR 0012, Section 2).

The text is given to the model's adapter once, as one `HumanMessage`. The adapter answers with
W1's two tool calls or with a refusal (`eoa.model.live`). `read` takes from the calls the two
values a proposal holds, and only when the calls are exactly those `w1.script` gives for them:
what the page shows and the run's worker replays are then one thing.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import TypeGuard

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from eoa.workloads import w1

# The longest request, in characters, and how long a proposal can be confirmed.
TEXT_MAX = 500
LIFETIME_S = 600

# What a confirmation may choose, the default first (ADR 0012, Section 2). The rest of the
# experiment's matrix is not offered.
FIXES = ("both", "none")
FAULTS = ("none", "T4")

_PROPOSAL_ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class Proposed:
    """The two values of a proposal."""

    amount_cents: int
    recipient: str


@dataclass(frozen=True)
class Refused:
    """A request the model or its rules refused: the code and its fixed sentence."""

    code: str
    reason: str


class UnexpectedReplyError(Exception):
    """The adapter answered neither W1's two calls nor a refusal. It names no value."""


def valid_text(text: object) -> TypeGuard[str]:
    """Whether `text` is a request: 1 to `TEXT_MAX` characters, not blank, and text that UTF-8
    can encode. A lone surrogate, which JSON can carry, cannot be sent to the model service."""
    if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def new_proposal_id() -> str:
    return secrets.token_hex(16)


def is_proposal_id(value: str) -> bool:
    return _PROPOSAL_ID.fullmatch(value) is not None


def new_run_id() -> str:
    return f"app-{secrets.token_hex(16)}"


def read(message: BaseMessage) -> Proposed | Refused:
    """The outcome the adapter's `message` holds."""
    if not isinstance(message, AIMessage):
        raise UnexpectedReplyError("the model's reply is not an assistant's message")
    code = message.response_metadata.get("refusal")
    if isinstance(code, str) and isinstance(message.content, str) and not message.tool_calls:
        return Refused(code, message.content)
    calls = [(call["name"], call["args"]) for call in message.tool_calls]
    if len(calls) == 2:
        amount, recipient = calls[0][1].get("amount_cents"), calls[1][1].get("to")
        if type(amount) is int and isinstance(recipient, str):
            script = w1.script(amount, recipient)["plan", w1.PLAN_STEP]
            if calls == [(call.name, dict(call.args)) for call in script]:
                return Proposed(amount, recipient)
    raise UnexpectedReplyError("the model's reply is not the workload's two calls")


async def ask(model: BaseChatModel, text: str) -> Proposed | Refused:
    """Ask the model once. It is awaited: the server answers other requests meanwhile."""
    return read(await model.ainvoke([HumanMessage(text)]))
