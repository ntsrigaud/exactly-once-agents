"""The live chat model: a typed order or wish in, products of the menu or a refusal out (ADR 0012;
ADR 0014, Sections 5 and 6).

`LiveChatModel` asks the model service of the application's stack (llama.cpp's server, `eoa-llm`)
over its OpenAI-compatible HTTP interface, with `httpx`. It is asked for a customer's typed text,
before any run and outside any graph: a run is driven by `ScriptedChatModel` alone (ADR 0006).

`take_order` is the café's barista. `eoa.model.order` has the request sent and the
rules its reply must pass. This module adds the transport, the codes of a service that fails, and
the bounds: `CONNECT_TIMEOUT_S` to connect and `TOTAL_TIMEOUT_S` for the whole call, with no
retry. The whole call is bounded by a deadline of its own (`asyncio.timeout`), since a client's
read timeout starts again with each read.

`warm_up` sends the assistant's request once at the application's start, with a fixed text and
an answer of one token, so that the server has read the part all orders share before a user asks.

It logs the outcome (`basket`, `choice`, or the refusal's code) and the time taken, never the
request or the model's reply (ADR 0012, Section 6).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from eoa.model import order
from eoa.model.order import Basket, Refusal
from eoa.model.wish import Choice

# ADR 0012, Section 11: about three times the slowest first request measured on an idle laptop,
# 61.4 s. `docker/tests/test_model_eval.py` holds what else waits for the model to this value.
CONNECT_TIMEOUT_S = 2.0
TOTAL_TIMEOUT_S = 180.0
# The warm-up's own bound, and its text: fixed, with nothing of a user. What it is for is the
# part of the prompt before it, which every order shares (`order.request_body`).
WARM_UP_TIMEOUT_S = 150.0
WARM_UP_TEXT = "Say that you are ready."

log = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class LiveChatModel:
    """The adapter of the application's model service."""

    base_url: str
    """The model service, `EOA_LLM_URL` (`http://llm:8080` under Compose)."""
    connect_timeout_s: float = CONNECT_TIMEOUT_S
    total_timeout_s: float = TOTAL_TIMEOUT_S
    warm_up_timeout_s: float = WARM_UP_TIMEOUT_S
    transport: httpx.AsyncBaseTransport | None = None
    """What stands in place of the network: the tests' stub server."""

    async def take_order(self, text: str, shown: Sequence[str] = ()) -> Basket | Choice | Refusal:
        """What the barista makes of the customer's `text`, typed after the page has `shown`
        these products: a basket, products chosen for a wish, or a refusal.

        One request, never sent again.
        """
        started = time.monotonic()
        outcome = await self._ask(text, shown)
        if isinstance(outcome, Refusal):
            name = outcome.code
        else:
            name = "basket" if isinstance(outcome, Basket) else "choice"
        log.info("order %s seconds=%.3f", name, time.monotonic() - started)
        return outcome

    async def _ask(self, text: str, shown: Sequence[str]) -> Basket | Choice | Refusal:
        response = await self._send(order.request_body(text, shown), self.total_timeout_s)
        if isinstance(response, Refusal):
            return response
        try:
            body = response.json()
        except (ValueError, RecursionError):
            return Refusal("model_error")
        return order.decide(text, body, shown)

    async def warm_up(self) -> None:
        """Have the server read, before the first user asks, the prompt all orders share.

        It never raises: whatever becomes of it is one line of the log.
        """
        started = time.monotonic()
        body = {**order.request_body(WARM_UP_TEXT), "max_tokens": 1}
        try:
            response = await self._send(body, self.warm_up_timeout_s)
            outcome = response.code if isinstance(response, Refusal) else "done"
        except Exception as error:
            outcome = type(error).__name__
        log.info("warm-up %s seconds=%.3f", outcome, time.monotonic() - started)

    async def _send(self, body: dict[str, Any], total_s: float) -> httpx.Response | Refusal:
        """One request within `total_s`: the server's reply with status 200, or a refusal."""
        try:
            async with asyncio.timeout(total_s):
                response = await self._post(body, total_s)
        except (TimeoutError, httpx.TimeoutException):
            return Refusal("model_timeout")
        except httpx.ConnectError:
            return Refusal("model_unavailable")
        except httpx.HTTPError:
            return Refusal("model_error")
        return response if response.status_code == 200 else Refusal("model_error")

    async def _post(self, body: dict[str, Any], total_s: float) -> httpx.Response:
        timeout = httpx.Timeout(total_s, connect=min(self.connect_timeout_s, total_s))
        # trust_env off: a proxy named by the environment would carry the request off the stack.
        async with httpx.AsyncClient(
            transport=self.transport, timeout=timeout, trust_env=False
        ) as client:
            return await client.post(self.base_url.rstrip("/") + order.COMPLETIONS_PATH, json=body)
