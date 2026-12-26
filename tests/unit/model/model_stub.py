"""A stand-in for the model service's HTTP interface (ticket 5.4, #168, AC6).

The replies are the bodies llama.cpp's server gives for `POST /v1/chat/completions`, as the
spike of 2026-12-26 read them: `choices[0].message.tool_calls`, each with a `function` whose
`arguments` is a JSON string. No test of this suite needs the weights or the `eoa-llm` image:
`serving` gives the adapter an `httpx.MockTransport`, so no socket is opened.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from eoa.model.live import LiveChatModel

Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]

URL = "http://llm.test:8080"


def call(name: str, arguments: Any) -> dict[str, Any]:
    """One tool call of a reply; `arguments` that is not a string is encoded as JSON."""
    text = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": "c0", "type": "function", "function": {"name": name, "arguments": text}}


def body(*calls: dict[str, Any]) -> dict[str, Any]:
    """The server's reply body with these tool calls."""
    message: dict[str, Any] = {"role": "assistant", "content": None}
    if calls:
        message["tool_calls"] = list(calls)
    return {"choices": [{"index": 0, "finish_reason": "tool_calls", "message": message}]}


def proposing(amount: Any, unit: Any, recipient: Any) -> dict[str, Any]:
    """The reply of a model that calls `propose_payment` with these arguments."""
    return body(call("propose_payment", {"amount": amount, "unit": unit, "recipient": recipient}))


def declining(reason: str = "the model's own words") -> dict[str, Any]:
    return body(call("decline", {"reason": reason}))


def serving(reply: Any, status: int = 200, **fields: Any) -> LiveChatModel:
    """The adapter in front of a stub: `reply` is a handler, raw bytes or a JSON body."""
    if callable(reply):
        handler: Handler = reply
    elif isinstance(reply, bytes):

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, content=reply)

    else:

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, json=reply)

    return LiveChatModel(base_url=URL, transport=httpx.MockTransport(handler), **fields)
