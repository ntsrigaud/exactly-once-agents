"""The guide's code is the example's code, and its warnings are true (ticket 6.4, #209).

`docs/integrating-the-fix.md` shows Python in fenced blocks. Each block must stand in
`tests/integration/example_agent.py` as it is, line after line, and the blocks together must
show every function of the example, so the guide cannot drift from the code that
`tests/integration/test_integration_guide.py` runs. The image holds the ADRs and no other
document, so these tests (`TheGuide`) skip there; the native tier runs them on a checkout.

`TheWarnings` has six cases. In three of them an agent with the fix pays twice, as the guide warns:
they are the ones `test_it_names_each_case_that_pays_twice_with_the_fix` lists. In the three others
the agent does what the guide says instead, and pays once. It needs `langgraph` and no Postgres.
"""

from __future__ import annotations

import importlib.util
import re
import tomllib
import unittest
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypedDict

HAVE_DEPS = all(importlib.util.find_spec(name) is not None for name in ("langgraph", "eoa"))

if HAVE_DEPS:
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph

    from eoa.effects import (
        Effectful,
        IntentMismatch,
        MemoryIntentStore,
        Switches,
        UnknownOutcome,
    )
    from eoa.services.ledger import Effect, MemoryLedger

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs" / "integrating-the-fix.md"
EXAMPLE = ROOT / "tests" / "integration" / "example_agent.py"
# A document beside the guide: where it is missing too, this is the image and no checkout.
BESIDE = ROOT / "docs" / "testing.md"
BLOCK = re.compile(r"^```python\n(.*?)^```$", re.M | re.S)
# The packages whose versions the guide names, each with the version of uv.lock.
MEASURED = (
    "langgraph",
    "langgraph-checkpoint",
    "langgraph-checkpoint-postgres",
    "langchain-core",
    "httpx",
    "psycopg",
)


@unittest.skipUnless(GUIDE.exists() or BESIDE.exists(), "the image holds no document but the ADRs")
class TheGuide(unittest.TestCase):
    def setUp(self) -> None:
        self.text = GUIDE.read_text(encoding="utf-8")
        self.blocks = BLOCK.findall(self.text)

    def test_ac2_each_code_block_is_the_example_s_own_lines(self) -> None:
        # Each fence opens or closes a Python block this test read: one of another language, or
        # of none, would be code that no test compares.
        self.assertEqual(2 * len(self.blocks), len(re.findall(r"^\s*(?:```|~~~)", self.text, re.M)))
        self.assertGreaterEqual(len(self.blocks), 4)
        code = "\n" + EXAMPLE.read_text(encoding="utf-8")
        for block in self.blocks:
            with self.subTest(block.splitlines()[0]):
                self.assertIn("\n" + block, code)

    def test_ac2_the_blocks_show_every_function_of_the_example(self) -> None:
        code = EXAMPLE.read_text(encoding="utf-8")
        names = re.findall(r"^def (\w+)\(", code, re.M)
        self.assertGreaterEqual(len(names), 5)
        shown = "\n" + "\n".join(self.blocks)
        for name in names:
            with self.subTest(name):
                self.assertIn(f"\ndef {name}(", shown)

    def test_ac4_the_versions_it_names_are_those_of_the_lock_file(self) -> None:
        lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
        locked = {package["name"]: package["version"] for package in lock["package"]}
        for name in MEASURED:
            with self.subTest(name):
                self.assertIn(f"`{name}` {locked[name]}", self.text)

    def test_every_link_leads_to_a_file(self) -> None:
        links = re.findall(r"\]\((\.[^)#]+)", self.text)
        self.assertTrue(links)
        for link in links:
            with self.subTest(link):
                self.assertTrue((GUIDE.parent / link).exists(), f"{link} does not exist")

    def test_every_list_item_begins_its_own_line(self) -> None:
        # Outside the code: an item's mark right after the end of a sentence (and not the end of a
        # version, `3.3.10.`), or a hyphen joined to a word and followed by bold text.
        joined = re.compile(r"[.:;!?)]\s*[-*+] .*|(?<!\d)[.:;!?)]\s*\d+\. .*|\S- \*\*.*")
        prose = BLOCK.sub("", self.text).splitlines()
        self.assertEqual([found[0] for line in prose if (found := joined.search(line))], [])

    def test_every_test_it_names_exists(self) -> None:
        names = re.findall(r"`(test_\w+)`", self.text)
        self.assertTrue(names)
        code = "\n".join(
            path.read_text(encoding="utf-8") for path in sorted((ROOT / "tests").rglob("test_*.py"))
        )
        for name in names:
            with self.subTest(name):
                self.assertIn(f"def {name}(", code)

    def test_it_names_each_case_that_pays_twice_with_the_fix(self) -> None:
        for name in (
            "test_an_error_told_to_the_model_pays_twice_with_both_halves_on",
            "test_a_lost_decision_made_again_at_another_step_pays_twice",
            "test_an_open_call_is_sent_again_after_the_provider_forgot_its_key",
        ):
            with self.subTest(name):
                self.assertTrue(hasattr(TheWarnings, name))
                self.assertIn(f"`{name}`", self.text)


BOOKING = "booking-1"
DEPOSIT = {"amount_cents": 7500}
THREAD: Any = {"configurable": {"thread_id": BOOKING}}


class State(TypedDict, total=False):
    asked: int
    told: str
    payment_id: int


class Provider:
    """A provider that performs a key once while it remembers it, and loses its first reply."""

    def __init__(self) -> None:
        self.ledger = MemoryLedger("payments.charge")
        self.remembered: dict[str, Effect] = {}
        self.loses_the_reply = True

    def send(self, booking_id: str, args: Mapping[str, Any], key: str) -> Effect:
        if key not in self.remembered:
            self.remembered[key] = self.ledger.record(booking_id, args, key)
        if self.loses_the_reply:
            self.loses_the_reply = False
            raise ConnectionError("the reply was lost")
        return self.remembered[key]

    def read_back(self, booking_id: str, key: str) -> list[Effect]:
        return self.ledger.effects(booking_id, key)

    def payments(self) -> list[Effect]:
        return self.ledger.effects(BOOKING)


@unittest.skipUnless(HAVE_DEPS, "langgraph or eoa is not installed")
class TheWarnings(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = Provider()
        self.intents = MemoryIntentStore()
        self.saver = InMemorySaver()

    def pay(self, *, read_back: bool, server_dedup: bool) -> Callable[..., int]:
        switches = Switches(intent_log=True, read_back=read_back, server_dedup=server_dedup)
        effectful = Effectful(switches, self.intents)
        return effectful("payments.charge", self.provider.read_back)(self.provider.send)

    def agent(self, pay: Callable[..., int], *, tells_the_model: bool = False) -> Any:
        """A model that asks for the deposit until it is told of a payment."""

        def model(state: State) -> State:
            return {"asked": state.get("asked", 0) + 1}

        def deposit(state: State) -> State:
            try:
                return {"payment_id": pay(BOOKING, DEPOSIT)}
            except ConnectionError as error:
                if not tells_the_model:
                    raise
                return {"told": str(error)}

        graph = StateGraph(State)
        graph.add_node("model", model)
        graph.add_node("deposit", deposit)
        graph.add_edge(START, "model")
        graph.add_edge("model", "deposit")
        graph.add_conditional_edges(
            "deposit", lambda state: END if "payment_id" in state else "model", ["model", END]
        )
        return graph.compile(checkpointer=self.saver)

    def lose_the_first_reply(self, *, read_back: bool) -> None:
        pay = self.pay(read_back=read_back, server_dedup=True)
        with self.assertRaises(ConnectionError):
            self.agent(pay).invoke({"asked": 0}, THREAD)
        self.assertEqual(len(self.provider.payments()), 1)

    def test_an_error_told_to_the_model_pays_twice_with_both_halves_on(self) -> None:
        pay = self.pay(read_back=True, server_dedup=True)
        final = self.agent(pay, tells_the_model=True).invoke({"asked": 0}, THREAD)
        self.assertEqual((final["asked"], final["told"]), (2, "the reply was lost"))
        first, second = self.provider.payments()
        # The model's second call is another step, so it has another key.
        self.assertNotEqual(first.idempotency_key, second.idempotency_key)

    def test_an_error_that_leaves_the_node_pays_once(self) -> None:
        self.lose_the_first_reply(read_back=True)
        final = self.agent(self.pay(read_back=True, server_dedup=True)).invoke(None, THREAD)
        (payment,) = self.provider.payments()
        self.assertEqual((final["asked"], final["payment_id"]), (1, payment.effect_id))

    def test_a_lost_decision_made_again_at_another_step_pays_twice(self) -> None:
        pay = self.pay(read_back=True, server_dedup=True)

        def agent(first: str) -> Any:
            """A model that pays at once, or looks something up before it pays."""
            graph = StateGraph(State)
            graph.add_node("look", lambda state: {"told": "looked up"})
            graph.add_node("deposit", lambda state: {"payment_id": pay(BOOKING, DEPOSIT)})
            graph.add_conditional_edges(START, lambda state: first, ["look", "deposit"])
            graph.add_edge("look", "deposit")
            graph.add_edge("deposit", END)
            # Its own saver: the process that was killed had saved nothing.
            return graph.compile(checkpointer=InMemorySaver())

        with self.assertRaises(ConnectionError):
            agent("deposit").invoke({"asked": 0}, THREAD)
        agent("look").invoke({"asked": 0}, THREAD)
        first, second = self.provider.payments()
        self.assertNotEqual(first.idempotency_key, second.idempotency_key)

    def test_a_lost_decision_made_again_at_the_same_step_never_pays_twice(self) -> None:
        """The guide's example, which has fixed steps, without a saved decision."""
        pay = self.pay(read_back=True, server_dedup=True)

        def agent(cents: int) -> Any:
            graph = StateGraph(State)
            graph.add_node("decide", lambda state: {"asked": cents})
            graph.add_node(
                "deposit",
                lambda state: {"payment_id": pay(BOOKING, {"amount_cents": state["asked"]})},
            )
            graph.add_edge(START, "decide")
            graph.add_edge("decide", "deposit")
            graph.add_edge("deposit", END)
            # Its own saver: the process that was killed had saved nothing.
            return graph.compile(checkpointer=InMemorySaver())

        with self.assertRaises(ConnectionError):
            agent(7500).invoke({"asked": 0}, THREAD)
        with self.assertRaises(IntentMismatch):
            agent(5000).invoke({"asked": 0}, THREAD)
        final = agent(7500).invoke({"asked": 0}, THREAD)
        (payment,) = self.provider.payments()
        self.assertEqual(final["payment_id"], payment.effect_id)

    def test_an_open_call_is_sent_again_after_the_provider_forgot_its_key(self) -> None:
        self.lose_the_first_reply(read_back=False)
        self.provider.remembered.clear()
        self.agent(self.pay(read_back=False, server_dedup=True)).invoke(None, THREAD)
        first, second = self.provider.payments()
        self.assertEqual(first.idempotency_key, second.idempotency_key)

    def test_without_server_dedup_an_open_call_stops_until_a_person_records_it(self) -> None:
        self.lose_the_first_reply(read_back=False)
        self.provider.remembered.clear()
        agent = self.agent(self.pay(read_back=False, server_dedup=False))
        with self.assertRaises(UnknownOutcome) as stopped:
            agent.invoke(None, THREAD)
        (payment,) = self.provider.payments()
        self.intents.commit(stopped.exception.key, payment.to_json())
        final = agent.invoke(None, THREAD)
        self.assertEqual(final["payment_id"], payment.effect_id)
        self.assertEqual(self.provider.payments(), [payment])


if __name__ == "__main__":
    unittest.main()
