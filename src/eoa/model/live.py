"""The live chat model: a typed request in, a proposed payment or a refusal out (ADR 0012).

`LiveChatModel` is a LangChain `BaseChatModel`, as `ScriptedChatModel` is (ADR 0006), and its
`bind_tools` takes W1's `CHARGE_TOOL` and `NOTIFY_TOOL`. It is called once for a user's request,
before any run and outside any graph, with one `HumanMessage`. It asks the model service of
the application's stack (llama.cpp's server, `eoa-llm`) over its OpenAI-compatible HTTP
interface, with `httpx`, and returns one `AIMessage`:

- a **proposal** holds exactly two tool calls, `charge` then `notify`, whose arguments are
  those `w1.script(amount_cents, recipient)` gives, so what the user confirms is what the
  worker replays;
- a **refusal** holds no tool call, the code's fixed sentence as its content, and the code in
  `response_metadata["refusal"]`.

The model is not given W1's tools. It is asked to extract, and `eoa.model.validate` decides:
the request sent and the twelve rules are there. This module adds the transport's part of
rule 1 and its bounds: `CONNECT_TIMEOUT_S` to connect and `TOTAL_TIMEOUT_S` for the whole
call, with no retry. The whole call is bounded by a deadline of its own (`asyncio.timeout`),
since a client's read timeout starts again with each read.

`warm_up` sends the same request once at the application's start, with a fixed text and an
answer of one token, so that the server has read the part all requests share before a user asks.

`take_order` asks the same service for the shop's ordering assistant: a typed order in, lines of
the catalogue or a refusal out (`eoa.model.order` has its request and its rules). It shares the
transport, the bounds and the codes of a service that fails with the payment's request.

It logs the outcome (`proposal` or `basket`, or the refusal's code) and the time taken, never
the request or the model's reply (ADR 0012, Section 6).
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
import uuid
from collections.abc import Callable, Coroutine, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolCall
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool

from eoa.model import order, validate
from eoa.model.order import Basket
from eoa.model.validate import Proposal, Refusal
from eoa.workloads import w1

# ADR 0012, Section 11: about three times the slowest first request measured on an idle laptop,
# 61.4 s. `docker/tests/test_model_eval.py` holds what else waits for the model to this value.
CONNECT_TIMEOUT_S = 2.0
TOTAL_TIMEOUT_S = 180.0
# The warm-up's own bound, and its text: fixed, with nothing of a user. What it is for is the
# part of the prompt before it, which every request shares (`validate.request_body`).
WARM_UP_TIMEOUT_S = 150.0
WARM_UP_TEXT = "Say that you are ready."

log = logging.getLogger(__name__)


def _run[T](coroutine: Coroutine[Any, Any, T]) -> T:
    """Run `coroutine` to its end from sync code, also when this thread already runs a loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coroutine).result()


def _request_text(messages: list[BaseMessage]) -> str:
    if len(messages) == 1 and isinstance(messages[0], HumanMessage):
        content = messages[0].content
        if isinstance(content, str):
            return content
    raise ValueError("the live model takes exactly one HumanMessage, the user's request as text")


def _result(outcome: Proposal | Refusal) -> ChatResult:
    if isinstance(outcome, Refusal):
        message = AIMessage(content=outcome.reason, response_metadata={"refusal": outcome.code})
    else:
        calls = w1.script(outcome.amount_cents, outcome.recipient)["plan", w1.PLAN_STEP]
        message = AIMessage(
            content="",
            tool_calls=[
                ToolCall(
                    name=call.name,
                    args=copy.deepcopy(dict(call.args)),
                    id=f"call_{uuid.uuid4().hex}",
                    type="tool_call",
                )
                for call in calls
            ],
        )
    return ChatResult(generations=[ChatGeneration(message=message)])


class LiveChatModel(BaseChatModel):
    """The adapter of the application's model service."""

    base_url: str
    """The model service, `EOA_LLM_URL` (`http://llm:8080` under Compose)."""
    connect_timeout_s: float = CONNECT_TIMEOUT_S
    total_timeout_s: float = TOTAL_TIMEOUT_S
    warm_up_timeout_s: float = WARM_UP_TIMEOUT_S
    transport: Any = None
    """An `httpx.AsyncBaseTransport` in place of the network: the tests' stub server."""

    @property
    def _llm_type(self) -> str:
        return "eoa-live"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"base_url": self.base_url}

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        """Bind exactly W1's two tools, in either order; any other set is refused."""
        if tool_choice is not None:
            raise ValueError("the live model proposes both calls or none and takes no tool_choice")
        given = [convert_to_openai_tool(tool) for tool in tools]
        if len(given) != 2 or not all(tool in given for tool in (w1.CHARGE_TOOL, w1.NOTIFY_TOOL)):
            raise ValueError("the live model binds exactly W1's CHARGE_TOOL and NOTIFY_TOOL")
        return self.bind(tools=given, **kwargs)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return _result(_run(self._decide(_request_text(messages))))

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return _result(await self._decide(_request_text(messages)))

    async def _decide(self, text: str) -> Proposal | Refusal:
        started = time.monotonic()
        outcome = await self._ask(text)
        name = outcome.code if isinstance(outcome, Refusal) else "proposal"
        log.info("%s seconds=%.3f", name, time.monotonic() - started)
        return outcome

    async def _ask(self, text: str) -> Proposal | Refusal:
        """One request, never sent again: rule 1 here, rules 2 to 12 in `validate.decide`."""
        response = await self._send(validate.request_body(text), self.total_timeout_s)
        if isinstance(response, Refusal):
            return response
        try:
            body = response.json()
        except ValueError:
            return Refusal("model_error")
        return validate.decide(text, body)

    async def take_order(self, text: str) -> Basket | order.Refusal:
        """The basket the ordering assistant proposes for the customer's `text`, or a refusal.

        One request, never sent again, over the transport and within the bounds of a payment's.
        """
        started = time.monotonic()
        outcome = await self._ask_for_lines(text)
        name = outcome.code if isinstance(outcome, order.Refusal) else "basket"
        log.info("order %s seconds=%.3f", name, time.monotonic() - started)
        return outcome

    async def _ask_for_lines(self, text: str) -> Basket | order.Refusal:
        response = await self._send(order.request_body(text), self.total_timeout_s)
        if isinstance(response, Refusal):
            return order.Refusal(response.code)
        try:
            body = response.json()
        except (ValueError, RecursionError):
            return order.Refusal("model_error")
        return order.decide(text, body)

    async def warm_up(self) -> None:
        """Have the server read, before the first user does, the prompt all requests share.

        It never raises: whatever becomes of it is one line of the log.
        """
        started = time.monotonic()
        body = {**validate.request_body(WARM_UP_TEXT), "max_tokens": 1}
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
            return await client.post(
                self.base_url.rstrip("/") + validate.COMPLETIONS_PATH, json=body
            )
