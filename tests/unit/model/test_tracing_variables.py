"""The variables that switch LangChain's tracing on (ticket 5.4, #168; ADR 0012, Section 1).

`LiveChatModel` is a LangChain model, and LangChain's tracing sends a model's input, here the
user's request with the recipient's address, to a service outside the host. ADR 0012 keeps it
off by one rule: no variable whose name starts with `LANGSMITH_` or `LANGCHAIN_` is set in any
service of the application's Compose file. The ADR gives those two prefixes as recalled and
asks this ticket to check them against the pinned `langsmith` and `langchain-core`. These
tests run on the installed packages, so they hold for the versions `uv.lock` pins.

What they show: with no variable of either prefix, LangChain adds no tracer to a run; each of
the four names below, two of each prefix, adds one; and every variable LangChain asks the
environment for while it decides starts with one of the two prefixes, so the ADR's rule misses
none. What they do not show: what a hook another package registers would read.
"""

from __future__ import annotations

import os
from typing import Any

import pytest
from langchain_core.callbacks.manager import CallbackManager
from langchain_core.tracers.langchain import LangChainTracer
from langsmith import utils as langsmith_utils

PREFIXES = ("LANGSMITH_", "LANGCHAIN_")
SWITCHES = (
    "LANGSMITH_TRACING",
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING",
    "LANGCHAIN_TRACING_V2",
)


@pytest.fixture
def no_tracing_variable(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in list(os.environ):
        if name.startswith(PREFIXES):
            monkeypatch.delenv(name)
    return monkeypatch


def tracers() -> list[LangChainTracer]:
    """The tracers LangChain adds by itself to a run that names none."""
    # langsmith caches what it read from the environment.
    langsmith_utils.get_env_var.cache_clear()
    manager = CallbackManager.configure()
    return [each for each in manager.handlers if isinstance(each, LangChainTracer)]


def test_no_tracer_is_added_when_no_variable_of_the_two_prefixes_is_set(
    no_tracing_variable: pytest.MonkeyPatch,
) -> None:
    assert tracers() == []


class Recording(dict[str, str]):
    """An environment that records each name it is asked for."""

    def __init__(self, values: dict[str, str]) -> None:
        super().__init__(values)
        self.asked: set[str] = set()

    def __contains__(self, name: object) -> bool:
        self.asked.add(str(name))
        return super().__contains__(name)

    def __getitem__(self, name: str) -> str:
        self.asked.add(name)
        return super().__getitem__(name)

    def get(self, name: str, default: Any = None) -> Any:
        self.asked.add(name)
        return super().get(name, default)


def test_langchain_asks_for_no_variable_of_another_prefix_when_it_decides(
    no_tracing_variable: pytest.MonkeyPatch,
) -> None:
    """The names ADR 0012 gives as recalled, read from the pinned packages as they run."""
    environment = Recording(dict(os.environ))
    no_tracing_variable.setattr(os, "environ", environment)
    assert tracers() == []
    assert set(SWITCHES) <= environment.asked
    assert [name for name in environment.asked if not name.startswith(PREFIXES)] == []


@pytest.mark.parametrize("name", SWITCHES)
def test_a_tracing_variable_of_either_prefix_adds_a_tracer(
    no_tracing_variable: pytest.MonkeyPatch, name: str
) -> None:
    """The check above can see a tracer: each of these names switches one on."""
    assert name.startswith(PREFIXES)
    no_tracing_variable.setenv(name, "true")
    try:
        assert len(tracers()) == 1, name
    finally:
        no_tracing_variable.delenv(name)
        langsmith_utils.get_env_var.cache_clear()
