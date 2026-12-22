"""The scripted chat model: fixed tool-call decisions keyed by node and step (ADR 0006).

It is a LangChain `BaseChatModel`, the interface a LangGraph node calls, so a workload binds its
tools and invokes it exactly as it would a live model (`model.bind_tools(tools).invoke(...)`).
Instead of reading the messages it looks up its reply in a script, keyed by the LangGraph node
that invokes it and the super-step that node runs in (`langgraph_node` and `langgraph_step`,
which LangGraph passes to every model call as run metadata; ADR 0002, fact N0, shows both stay
the same when a crashed node re-runs). The reply is an `AIMessage` whose tool calls are the
script's, with ids derived from the seed, node, step and call index: the same script and seed
give the same decisions, ids included, in every run and every process.

A lookup that fails raises `ScriptError`: the model never improvises a decision.
"""

from __future__ import annotations

import copy
import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage, ToolCall
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool

NODE_KEY = "langgraph_node"
STEP_KEY = "langgraph_step"


class ScriptError(LookupError):
    """The script holds no decision for this call, or the decision names an unbound tool."""


@dataclass(frozen=True)
class ScriptedCall:
    """One tool call the model decides: the tool's name and its arguments."""

    name: str
    args: Mapping[str, Any] = field(default_factory=dict)


Script = Mapping[tuple[str, int], Sequence[ScriptedCall]]
"""The decisions, keyed by (node, step): the tool calls of the reply, in order."""


class ScriptedChatModel(BaseChatModel):
    """A deterministic chat model that replies with the scripted tool calls."""

    script: Script
    seed: int = 0

    @property
    def _llm_type(self) -> str:
        return "eoa-scripted"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"seed": self.seed}

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        """Bind the tools the model may call; a scripted call to any other tool raises."""
        if tool_choice is not None:
            raise ValueError("the scripted model follows its script and takes no tool_choice")
        return self.bind(tools=[convert_to_openai_tool(tool) for tool in tools], **kwargs)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        metadata = run_manager.metadata if run_manager is not None else {}
        node, step = metadata.get(NODE_KEY), metadata.get(STEP_KEY)
        if not isinstance(node, str) or not isinstance(step, int):
            raise ScriptError(
                "the scripted model was invoked outside a LangGraph node: no node and step"
            )
        calls = self.script.get((node, step))
        if calls is None:
            raise ScriptError(f"the script holds no decision for node {node!r} at step {step}")
        bound = kwargs.get("tools")
        if bound is not None:
            names = {tool["function"]["name"] for tool in bound}
            for call in calls:
                if call.name not in names:
                    raise ScriptError(
                        f"the script calls {call.name!r} at node {node!r}, step {step},"
                        f" but that tool is not bound (bound: {sorted(names)})"
                    )
        tool_calls = [
            ToolCall(
                name=call.name,
                args=copy.deepcopy(dict(call.args)),
                id=f"call_{self._digest(node, step, str(index))}",
                type="tool_call",
            )
            for index, call in enumerate(calls)
        ]
        message = AIMessage(
            content="", tool_calls=tool_calls, id=f"scripted-{self._digest(node, step, 'msg')}"
        )
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _digest(self, node: str, step: int, part: str) -> str:
        text = f"{self.seed}\x1f{node}\x1f{step}\x1f{part}"
        return hashlib.blake2b(text.encode(), digest_size=8).hexdigest()
