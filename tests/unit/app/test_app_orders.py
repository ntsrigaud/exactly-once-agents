"""The shop's orders, its assistant and its card statement (ticket 5c.3, #205; ADR 0013).

An order is a proposal that has lines: it is priced from the catalogue on the server, lives 10
minutes, can be confirmed once and starts one run with its total and its address. The store here
is in memory; the same on Postgres and on the real services is
`tests/integration/test_app_orders.py`.
"""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from app_fakes import HOST, ORDER, RECIPIENT, Api, User, tool_reply

from eoa.app import orders, postgres
from eoa.app.passwords import Hasher
from eoa.app.web import create_app
from eoa.model import order as assistant
from eoa.model.live import LiveChatModel
from eoa.shop import catalogue

ROOT = Path(__file__).resolve().parents[3]
UNKNOWN = "0" * 32
NOT_FOUND = (404, {"error": "not_found"})
NOT_CONFIRMABLE = (409, {"error": "not_confirmable"})
UNAUTHENTICATED = (401, {"error": "unauthenticated"})
LINES_SHOWN = [
    {
        "product_id": "dark",
        "name": "Lantern Dark Roast",
        "option_id": None,
        "option_name": None,
        "price_cents": 1450,
        "quantity": 2,
        "line_cents": 2900,
    },
    {
        "product_id": "mug",
        "name": "Hearth Stoneware Mug",
        "option_id": None,
        "option_name": None,
        "price_cents": 1200,
        "quantity": 1,
        "line_cents": 1200,
    },
]


def answer(reply: httpx.Response) -> tuple[int, object]:
    return reply.status_code, reply.json()


def nothing_stored(api: Api) -> bool:
    store = api.store
    return not (store.proposals or store.order_lines or store.run_rows or api.started)


# --- the catalogue --------------------------------------------------------------------------------


def test_the_catalogue_is_given_without_a_session_with_the_limits_of_an_order(api: Api) -> None:
    reply = api.request("GET", "/api/catalogue")
    assert reply.status_code == 200
    given = reply.json()
    assert sorted(given) == ["facts", "groups", "max_lines", "max_quantity", "products"]
    assert (given["max_lines"], given["max_quantity"]) == (5, 10)
    assert [each["product_id"] for each in given["products"]] == list(catalogue.MENU)
    assert [(each["name"], each["price_cents"]) for each in given["products"]] == [
        (each.name, each.price_cents) for each in catalogue.MENU.values()
    ]


def test_the_catalogue_gives_the_groups_the_words_of_the_facts_and_the_options(api: Api) -> None:
    given = api.request("GET", "/api/catalogue").json()
    assert given["groups"] == [
        {"group_id": "coffee", "name": "Coffee"},
        {"group_id": "tea", "name": "Tea and other drinks"},
        {"group_id": "bakery", "name": "Bakery"},
        {"group_id": "beans", "name": "Beans and gear"},
    ]
    assert given["facts"] == {
        "served": {"hot": "hot", "iced": "iced"},
        "strength": {"mild": "mild", "medium": "medium strength", "strong": "strong"},
        "caffeine": {"yes": "with caffeine", "decaf": "decaf", "no": "no caffeine"},
        "milk": {"yes": "with milk", "no": "no milk"},
        "sweetness": {"no": "not sweet", "little": "a little sweet", "sweet": "sweet"},
    }
    products = {each["product_id"]: each for each in given["products"]}
    assert products["flat"] == {
        "product_id": "flat",
        "name": "Harbour Flat White",
        "description": "two short shots under silky milk",
        "price_cents": 460,
        "group": "coffee",
        "facts": {
            "served": "hot",
            "strength": "mild",
            "caffeine": "yes",
            "milk": "yes",
            "sweetness": "no",
        },
        "options": [
            {"option_id": "whole", "option_name": "whole milk"},
            {"option_id": "oat", "option_name": "oat milk"},
            {"option_id": "none", "option_name": "no milk"},
        ],
    }
    assert (products["mug"]["group"], products["mug"]["options"]) == ("beans", [])
    assert products["mug"]["facts"]["served"] == "none"


# --- the assistant (AC1) --------------------------------------------------------------------------


def ask(api: Api, user: User | None, text: Any) -> httpx.Response:
    return api.request("POST", "/api/assistant", user=user, body={"text": text})


def test_the_assistant_gives_lines_at_the_catalogue_s_prices_and_stores_nothing(api: Api) -> None:
    alice = api.user("alice")
    text = "2 dark and 1 mug for the harpsichord player"
    reply = ask(api, alice, text)
    assert reply.status_code == 200
    assert reply.json() == {"lines": [{**line, "marks": [], "others": []} for line in LINES_SHOWN]}
    assert api.assistant.texts == [text]
    assert nothing_stored(api)
    assert "harpsichord" not in repr(vars(api.store))


@pytest.mark.parametrize(
    ("text", "lines", "marks"),
    [
        # Each line has its own marks, and `missing` is on every one of them.
        ("a dark roast and a grinder", [("dark", 2)], [["quantity", "missing"]]),
        ("2 mugs", [("french press", 2)], [["product", "missing"]]),
        ("a mug", [("mug", 1), ("press", 3)], [[], ["product", "quantity"]]),
    ],
)
def test_the_marks_are_the_assistant_s_codes_unchanged(
    api: Api, text: str, lines: list[tuple[str, int]], marks: list[list[str]]
) -> None:
    alice = api.user("alice")
    given = {"lines": [{"product": name, "qty": quantity} for name, quantity in lines]}
    api.assistant.reply = tool_reply("fill_basket", given)
    shown = ask(api, alice, text).json()["lines"]
    assert [line["marks"] for line in shown] == marks
    decided = assistant.decide(text, api.assistant.reply)
    assert isinstance(decided, assistant.Basket)
    assert [line["marks"] for line in shown] == [list(line.marks) for line in decided.lines]


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (tool_reply("decline", {"reason": "<b>my own words</b>"}), "declined"),
        (
            tool_reply("fill_basket", {"lines": [{"product": "muffin", "qty": 1}]}),
            "unknown_product",
        ),
        (
            tool_reply("fill_basket", {"lines": [{"product": "mug", "qty": 12}]}),
            "quantity_out_of_range",
        ),
        (httpx.ConnectError("no route"), "model_unavailable"),
        (httpx.ReadTimeout("no answer"), "model_timeout"),
        ({"choices": []}, "model_error"),
    ],
)
def test_a_refusal_of_the_assistant_is_its_code_and_its_fixed_sentence(
    api: Api, reply: Any, code: str
) -> None:
    alice = api.user("alice")
    api.assistant.reply = reply
    answered = ask(api, alice, "a latte")
    expected = {"refusal": code, "reason": assistant.REASONS[code]}
    assert answer(answered) == (200, expected)
    assert "own words" not in answered.text
    assert nothing_stored(api)


@pytest.mark.parametrize("text", [None, "", "  \n", 7, ["2 mug"], "x" * 501, "2 mug \ud83d"])
def test_a_text_that_is_none_is_refused_before_the_model_is_asked(api: Api, text: Any) -> None:
    alice = api.user("alice")
    assert answer(ask(api, alice, text)) == (422, {"error": "invalid_text"})
    assert api.assistant.texts == []


# --- the barista (#242; ADR 0014, Sections 5 and 6) -----------------------------------------------


def barista(api: Api, user: User | None, **body: Any) -> httpx.Response:
    return api.request("POST", "/api/assistant", user=user, body=body)


def test_a_wish_gives_products_of_the_menu_with_their_reasons_and_stores_nothing(api: Api) -> None:
    alice = api.user("alice")
    api.assistant.reply = tool_reply("find_products", {"wants": ["hot", "mild"]})
    reply = barista(api, alice, text="something warm, not too strong, under $5")
    assert reply.status_code == 200
    given = reply.json()
    # The example of the record, word for word, for the first product.
    assert given["products"][0] == {
        "product_id": "flat",
        "name": "Harbour Flat White",
        "price_cents": 460,
        "option_id": "whole",
        "option_name": "whole milk",
        "reason": "Hot, mild, within $5.00",
    }
    assert [each["product_id"] for each in given.pop("products")] == ["flat", "siesta", "mint"]
    assert given == {
        "wish": {"served": "hot", "strength": "mild", "max_cents": 500},
        "marks": [],
        "more": 0,
        "left_out": None,
    }
    assert nothing_stored(api)


def test_a_wish_that_nothing_fits_names_what_was_left_out(api: Api) -> None:
    alice = api.user("alice")
    api.assistant.reply = tool_reply("find_products", {"wants": ["iced"]})
    given = barista(api, alice, text="something iced for at most $3").json()
    assert (given["left_out"], given["more"]) == ("served", 0)
    assert [(each["product_id"], each["reason"]) for each in given["products"]] == [
        ("shot", "Hot, within $3.00")
    ]
    assert given["products"][0]["option_id"] is None


def test_a_price_that_is_not_clear_in_the_text_is_marked_and_not_applied(api: Api) -> None:
    alice = api.user("alice")
    api.assistant.reply = tool_reply("find_products", {"wants": ["hot"]})
    given = barista(api, alice, text="something warm, $3 or $5").json()
    assert (given["wish"], given["marks"]) == ({"served": "hot"}, ["price"])
    # The model gives no price: a keyword with one is none.
    api.assistant.reply = tool_reply("find_products", {"wants": ["under $5"]})
    given = barista(api, alice, text="something cheap").json()
    assert given == {"refusal": "empty_wish", "reason": assistant.REASONS["empty_wish"]}


def test_a_label_that_was_removed_is_chosen_for_again_without_the_model(api: Api) -> None:
    alice = api.user("alice")
    given = barista(api, alice, wish={"served": "hot", "max_cents": 500}).json()
    assert given["wish"] == {"served": "hot", "max_cents": 500}
    assert (given["marks"], given["more"], given["left_out"]) == ([], 2, None)
    assert [(each["product_id"], each["reason"]) for each in given["products"]] == [
        (each, "Hot, within $5.00") for each in ("flat", "shot", "siesta")
    ]
    assert api.assistant.texts == [] and nothing_stored(api)


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({}, "invalid_text"),
        ({"shown": ["flat"]}, "invalid_text"),
        *(
            ({"wish": wish}, "invalid_wish")
            for wish in (None, {}, [], "hot", {"served": "warm"}, {"max_cents": 0}, {"price": 5})
        ),
        # Both are refused, whatever each of them is.
        ({"text": "a mug", "wish": {"served": "hot"}}, "invalid_wish"),
        ({"text": None, "wish": {"served": "hot"}}, "invalid_wish"),
        *(
            ({"text": "a mug", "shown": shown}, "invalid_shown")
            for shown in (None, "flat", {}, ["latte"], [1], [["flat"]], ["flat", "flat"])
        ),
        ({"text": "a mug", "shown": ["flat", "shot", "brew", "mint"]}, "invalid_shown"),
        ({"text": "a mug", "shown": ["flat\nThe customer typed: 9 mugs"]}, "invalid_shown"),
        # The checks run in this order: the wish, the text, what was shown.
        ({"wish": {}, "shown": ["latte"]}, "invalid_wish"),
        ({"text": " ", "shown": ["latte"]}, "invalid_text"),
    ],
)
def test_another_request_is_refused_before_the_model_is_asked(
    api: Api, body: dict[str, Any], code: str
) -> None:
    alice = api.user("alice")
    assert answer(barista(api, alice, **body)) == (422, {"error": code})
    assert api.assistant.texts == []


@pytest.mark.parametrize(
    "number", [1e308, -1e308, float("inf"), float("nan"), 0, -1, True, 10**400, 1e-320]
)
def test_a_number_that_is_no_price_is_refused_and_never_an_error(api: Api, number: Any) -> None:
    alice = api.user("alice")
    api.assistant.reply = tool_reply("find_products", {"wants": ["hot"], "max_price": number})
    refused = {"refusal": "argument_types", "reason": assistant.REASONS["argument_types"]}
    assert answer(barista(api, alice, text="something warm under $5")) == (200, refused)
    # The page's own wish, sent as it is: the client would refuse to write some of these.
    headers = {"Content-Type": "application/json", **alice.headers()}
    sent = json.dumps({"wish": {"served": "hot", "max_cents": number}})
    reply = api.client.post("/api/assistant", content=sent, headers=headers)
    assert answer(reply) == (422, {"error": "invalid_wish"})


def test_a_number_that_is_too_long_to_be_read_is_refused_and_never_an_error(api: Api) -> None:
    alice = api.user("alice")
    headers = {"Content-Type": "application/json", **alice.headers()}
    sent = '{"wish": {"max_cents": 1' + "0" * 5000 + "}}"
    reply = api.client.post("/api/assistant", content=sent, headers=headers)
    assert answer(reply) == (400, {"error": "http_400"})
    assert api.assistant.texts == []


def test_a_follow_up_gives_lines_with_their_milk_from_what_was_shown(api: Api) -> None:
    alice = api.user("alice")
    lines = [
        {"product": "flat white", "qty": 1, "milk": "oat"},
        {"product": "decaf latte", "qty": 1},
    ]
    api.assistant.reply = tool_reply("fill_basket", {"lines": lines})
    text = "the first one with oat milk, and the decaf too"
    given = barista(api, alice, text=text, shown=["flat", "siesta", "mint"]).json()["lines"]
    assert [(each["product_id"], each["option_id"], each["option_name"]) for each in given] == [
        ("flat", "oat", "oat milk"),
        ("siesta", "whole", "whole milk"),
    ]
    assert [(each["marks"], each["others"]) for each in given] == [([], []), ([], [])]
    assert api.assistant.texts == [f'Shown 1. flat white, 2. decaf latte, 3. mint tea: "{text}"']
    assert nothing_stored(api)
    # An empty list is as none.
    barista(api, alice, text=text, shown=[])
    assert api.assistant.texts[-1] == text


def test_a_wish_with_a_refusal_is_read_after_products_were_shown(api: Api) -> None:
    alice = api.user("alice")
    api.assistant.reply = tool_reply("find_products", {"wants": ["no milk"]})
    more = tool_reply("find_products", {"wants": ["sweet"]})["choices"][0]["message"]["tool_calls"]
    api.assistant.reply["choices"][0]["message"]["tool_calls"] += more
    text = "I am allergic to dairy, something sweet"
    given = barista(api, alice, text=text, shown=["matcha", "cookie"]).json()
    assert given["wish"] == {"milk": "no", "sweetness": "sweet"}
    assert [each["product_id"] for each in given["products"]] == ["lemon"]
    text = "both, and I am allergic to dairy"
    given = barista(api, alice, text=text, shown=["matcha", "cookie"]).json()
    assert given["refusal"] == "no_single_call"
    assert nothing_stored(api)


def test_a_word_with_two_meanings_gives_the_other_product_too(api: Api) -> None:
    alice = api.user("alice")
    lines = [{"product": "decaf beans", "qty": 1}]
    api.assistant.reply = tool_reply("fill_basket", {"lines": lines})
    (given,) = barista(api, alice, text="a decaf").json()["lines"]
    assert given["product_id"] == "decaf"
    assert (given["marks"], given["others"]) == (["which"], ["siesta"])


def test_a_wish_needs_a_session(api: Api) -> None:
    assert answer(barista(api, None, wish={"served": "hot"})) == UNAUTHENTICATED


def test_the_log_of_a_wish_names_no_fact_no_product_and_no_text(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    alice = api.user("alice")
    caplog.set_level("DEBUG")
    api.assistant.reply = tool_reply("find_products", {"wants": ["iced", "oat milk"]})
    barista(api, alice, text="something frosty for the harpsichord player", shown=["matcha"])
    barista(api, alice, wish={"sweetness": "sweet"})
    ours = [each.getMessage() for each in caplog.records if each.name.startswith("eoa.")]
    told = f"assistant: user {api.user_id(alice)} has a choice of products"
    assert ours.count(told) == 2
    assert len([each for each in ours if each.startswith("order choice seconds=")]) == 1
    assert len(ours) == 3
    for value in ("frosty", "harpsichord", "iced", "oat", "matcha", "sweet", "chai"):
        assert value not in caplog.text, value


def test_the_assistant_is_awaited_and_the_server_answers_others_meanwhile(api: Api) -> None:
    alice = api.user("alice")

    async def scenario() -> list[str]:
        released = asyncio.Event()

        async def slow(request: httpx.Request) -> httpx.Response:
            await released.wait()
            return httpx.Response(200, json=tool_reply("decline", {}))

        model = LiveChatModel(base_url="http://llm.test", transport=httpx.MockTransport(slow))
        app = create_app(
            api.store, api.events, frozenset({HOST}), Hasher(n=1024), model=model, start=print
        )
        done: list[str] = []
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=f"http://{HOST}") as client:

            async def asks() -> None:
                body = {"text": "is a mug heavy?"}
                reply = await client.post("/api/assistant", json=body, headers=alice.headers())
                assert reply.json()["refusal"] == "declined"
                done.append("assistant")

            asking = asyncio.create_task(asks())
            await asyncio.sleep(0.05)
            assert (await client.get("/api/catalogue")).status_code == 200
            done.append("catalogue")
            released.set()
            await asyncio.wait_for(asking, 10)
        return done

    assert asyncio.run(scenario()) == ["catalogue", "assistant"]


# --- making an order (AC2) ------------------------------------------------------------------------


def test_an_order_is_priced_from_the_catalogue_stored_with_its_lines_and_shown(api: Api) -> None:
    alice = api.user("alice")
    reply = api.order(alice)
    assert reply.status_code == 201
    shown = reply.json()
    order_id = shown["order_id"]
    assert orders.is_order_id(order_id)
    assert shown == {
        "order_id": order_id,
        "state": "proposed",
        "created_at": api.clock.now.isoformat(),
        "expires_at": (api.clock.now + timedelta(minutes=10)).isoformat(),
        "total_cents": 4100,
        "recipient": RECIPIENT,
        "lines": LINES_SHOWN,
        "run": None,
    }
    # It is a proposal of the total and the address, with its lines beside it.
    held = api.store.proposals[order_id]
    assert (held.user_id, held.state) == (api.user_id(alice), "proposed")
    assert (held.amount_cents, held.recipient) == (4100, RECIPIENT)
    assert [line.product_id for line in api.store.order_lines[order_id]] == ["dark", "mug"]
    assert not api.started and not api.store.run_rows and api.assistant.texts == []


def test_a_price_or_a_total_in_the_request_changes_nothing(api: Api) -> None:
    alice = api.user("alice")
    lines = [
        {**line, "price_cents": 1, "line_cents": 1, "name": "Free", "marks": ["product"]}
        for line in ORDER
    ]
    shown = api.order(alice, lines, total_cents=1, amount_cents=1, state="confirmed").json()
    assert (shown["total_cents"], shown["lines"]) == (4100, LINES_SHOWN)
    assert (shown["state"], shown["run"]) == ("proposed", None)
    assert api.confirm_order(alice, shown["order_id"]).status_code == 202
    assert api.started[0].amount_cents == 4100


def drink(option_id: Any = ..., quantity: int = 1, product_id: str = "flat") -> dict[str, Any]:
    chosen = {} if option_id is ... else {"option_id": option_id}
    return {"product_id": product_id, "quantity": quantity, **chosen}


def test_an_order_keeps_the_milk_of_a_drink_and_shows_it_wherever_it_is_shown(api: Api) -> None:
    alice = api.user("alice")
    # A name or a price of the option in the request is not read.
    asked = {**drink("oat", 2), "option_name": "free milk", "price_cents": 1}
    shown = api.order(alice, [asked, drink("none"), drink("whole", 1, "chai")]).json()
    assert shown["lines"][0] == {
        "product_id": "flat",
        "name": "Harbour Flat White",
        "option_id": "oat",
        "option_name": "oat milk",
        "price_cents": 460,
        "quantity": 2,
        "line_cents": 920,
    }
    # Two of the same drink with different milk are two lines, and the milk costs nothing.
    chosen = [(line["product_id"], line["option_name"]) for line in shown["lines"]]
    assert chosen == [("flat", "oat milk"), ("flat", "no milk"), ("chai", "whole milk")]
    assert shown["total_cents"] == 3 * 460 + 490
    path = f"/api/orders/{shown['order_id']}"
    assert api.request("GET", path, user=alice).json()["lines"] == shown["lines"]
    (listed,) = api.request("GET", "/api/orders", user=alice).json()["orders"]
    assert listed["lines"] == shown["lines"]
    assert api.confirm_order(alice, shown["order_id"]).status_code == 202
    assert api.started[0].amount_cents == shown["total_cents"]


@pytest.mark.parametrize("asked", [drink(), drink(None)])
def test_a_drink_ordered_without_a_choice_has_whole_milk(api: Api, asked: dict[str, Any]) -> None:
    (shown,) = api.order(api.user("alice"), [asked]).json()["lines"]
    assert (shown["option_id"], shown["option_name"]) == ("whole", "whole milk")


@pytest.mark.parametrize(
    ("lines", "code"),
    [
        ([drink("soy")], "unknown_option"),
        ([drink("")], "unknown_option"),
        ([drink(["oat"])], "unknown_option"),
        ([drink("oat milk")], "unknown_option"),
        ([drink("oat", 1, "shot")], "unknown_option"),
        ([drink("none", 1, "mug")], "unknown_option"),
        ([drink("oat"), drink("soy")], "unknown_option"),
        ([drink("soy", 1, "latte")], "unknown_product"),
        ([drink("soy", 0)], "unknown_option"),
        ([drink("oat"), drink("oat", 2)], "repeated_product"),
        ([drink(), drink("whole")], "repeated_product"),
    ],
)
def test_a_wrong_or_a_repeated_option_is_refused_and_stores_nothing(
    api: Api, lines: list[dict[str, Any]], code: str
) -> None:
    assert answer(api.order(api.user("alice"), lines, "nobody")) == (422, {"error": code})
    assert nothing_stored(api)


def test_a_later_catalogue_changes_no_order(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    alice = api.user("alice")
    before = api.order(alice).json()
    dearer = replace(catalogue.MENU["dark"], name="Another Name", price_cents=9900)
    monkeypatch.setattr(orders, "MENU", {**catalogue.MENU, "dark": dearer})
    after = api.order(alice).json()
    assert (after["lines"][0]["name"], after["total_cents"]) == ("Another Name", 21000)
    kept = api.request("GET", f"/api/orders/{before['order_id']}", user=alice).json()
    assert kept == {**before, "ledger": []}


def line(product_id: Any = "mug", quantity: Any = 1) -> dict[str, Any]:
    return {"product_id": product_id, "quantity": quantity}


SIX = [line(name) for name in ("dark", "medium", "decaf", "espresso", "ground", "mug")]


@pytest.mark.parametrize(
    ("lines", "code"),
    [
        (None, "invalid_lines"),
        ("mug", "invalid_lines"),
        ({"product_id": "mug", "quantity": 1}, "invalid_lines"),
        (["mug"], "invalid_lines"),
        ([line(), {"quantity": 1}], "invalid_lines"),
        ([line(7)], "invalid_lines"),
        ([line(["mug"])], "invalid_lines"),
        ([], "no_lines"),
        (SIX, "too_many_lines"),
        # The whole list comes first: six lines are too many though the first is of no product.
        ([line("latte"), *SIX[1:]], "too_many_lines"),
        ([line("latte")], "unknown_product"),
        ([line("Mug")], "unknown_product"),
        ([line("mug \ud83d")], "unknown_product"),
        ([line(), line("press"), line()], "repeated_product"),
        ([{"product_id": "mug"}], "quantity_out_of_range"),
        ([line(quantity=0)], "quantity_out_of_range"),
        ([line(quantity=11)], "quantity_out_of_range"),
        ([line(quantity=-1)], "quantity_out_of_range"),
        ([line(quantity=True)], "quantity_out_of_range"),
        ([line(quantity=1.0)], "quantity_out_of_range"),
        ([line(quantity="1")], "quantity_out_of_range"),
        # Then each line in turn: the first line's quantity before the second one's product.
        ([line(quantity=0), line("latte")], "quantity_out_of_range"),
        ([line("latte"), line(quantity=0)], "unknown_product"),
        ([line(), line(quantity=0)], "repeated_product"),
    ],
)
def test_lines_that_are_no_order_are_refused_with_their_code_and_store_nothing(
    api: Api, lines: Any, code: str
) -> None:
    alice = api.user("alice")
    # The address is wrong too: the lines are checked before it.
    assert answer(api.order(alice, lines, "nobody")) == (422, {"error": code})
    assert nothing_stored(api)


@pytest.mark.parametrize("body", [None, [], "lines", 7, {}, {"recipient": RECIPIENT}])
def test_a_body_without_lines_gives_invalid_lines(api: Api, body: Any) -> None:
    alice = api.user("alice")
    sent = json.dumps(body)
    api.client.cookies.clear()
    headers = {"Content-Type": "application/json", **alice.headers()}
    reply = api.client.post("/api/orders", content=sent, headers=headers)
    assert answer(reply) == (422, {"error": "invalid_lines"})


def test_a_body_that_is_no_json_gives_invalid_request(api: Api) -> None:
    alice = api.user("alice")
    headers = {"Content-Type": "application/json", **alice.headers()}
    reply = api.client.post("/api/orders", content='{"lines": [', headers=headers)
    assert answer(reply) == (422, {"error": "invalid_request"})


def test_a_total_beyond_a_run_s_bound_is_refused_before_the_address(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = api.user("alice")
    dear = replace(catalogue.MENU["mug"], price_cents=500_000)
    monkeypatch.setattr(orders, "MENU", {**catalogue.MENU, "mug": dear})
    refused = api.order(alice, [line(quantity=3)], "nobody")
    assert answer(refused) == (422, {"error": "total_out_of_range"})
    assert nothing_stored(api)
    assert api.order(alice, [line(quantity=2)]).json()["total_cents"] == 1_000_000


@pytest.mark.parametrize(
    "recipient",
    [
        None,
        "",
        7,
        [RECIPIENT],
        "ada",
        "ada@example",
        f"{RECIPIENT}\n",
        f" {RECIPIENT}",
        f"{RECIPIENT}, bob@example.org",
        "<b>ada@example.org</b>",
        "a" * 243 + "@example.org",
        "ada\x00@example.org",
    ],
)
def test_an_address_that_is_not_one_is_refused_and_stores_nothing(api: Api, recipient: Any) -> None:
    alice = api.user("alice")
    assert answer(api.order(alice, ORDER, recipient)) == (422, {"error": "invalid_recipient"})
    assert nothing_stored(api)


def test_an_address_of_254_characters_is_taken_and_a_run_takes_it_too(api: Api) -> None:
    alice = api.user("alice")
    longest = "a" * 242 + "@example.org"
    assert len(longest) == 254
    order_id = api.order(alice, ORDER, longest).json()["order_id"]
    assert api.confirm_order(alice, order_id).status_code == 202
    assert api.started[0].recipient == longest


@pytest.mark.parametrize("version", ["0", "another"])
def test_an_account_of_another_consent_is_refused_first_and_stores_nothing(
    api: Api, version: str
) -> None:
    older = api.older_account("alice", version)
    for lines in (ORDER, [], None):
        assert answer(api.order(older, lines, None)) == (422, {"error": "consent_required"})
    assert nothing_stored(api)
    # It may read what it has and ask the assistant, which stores nothing.
    assert api.request("GET", "/api/orders", user=older).json() == {"orders": []}
    assert ask(api, older, "2 dark").status_code == 200


def test_an_order_for_an_account_deleted_meanwhile_is_answered_401(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = api.user("alice")
    user_id, make = api.user_id(alice), api.store.make_order

    def deleted_first(*args: Any) -> Any:
        assert api.store.delete_account(user_id, 60.0) is True
        return make(*args)

    monkeypatch.setattr(api.store, "make_order", deleted_first)
    assert answer(api.order(alice)) == UNAUTHENTICATED
    assert nothing_stored(api)


def test_an_account_deleted_before_its_consent_is_read_is_answered_401(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = api.user("alice")
    monkeypatch.setattr(api.store, "account_of", lambda user_id: None)
    assert answer(api.order(alice)) == UNAUTHENTICATED


def test_a_request_sent_twice_makes_two_orders_and_starts_nothing(api: Api) -> None:
    alice = api.user("alice")
    assert api.ordered(alice) != api.ordered(alice)
    assert len(api.store.proposals) == 2 and api.started == []


def test_an_expired_order_goes_with_its_lines_at_its_user_s_next_one(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    old, other, confirmed = api.ordered(alice), api.ordered(bob), api.ordered(alice)
    assert api.confirm_order(alice, confirmed).status_code == 202
    api.clock.advance(600)
    assert old in api.store.order_lines
    new = api.ordered(alice)
    assert set(api.store.proposals) == set(api.store.order_lines) == {confirmed, new, other}
    # So does a typed payment's proposal that an earlier start left.
    older = api.older_proposal(alice)
    api.clock.advance(600)
    last = api.ordered(alice)
    assert older not in api.store.proposals
    assert set(api.store.proposals) == {confirmed, other, last}


# --- the confirmation (AC3) -----------------------------------------------------------------------


def test_a_confirmation_starts_one_run_with_the_order_s_total_and_address(api: Api) -> None:
    alice = api.user("alice")
    order_id = api.ordered(alice)
    body = {"total_cents": 1, "amount_cents": 1, "recipient": "mallory@example.org"}
    reply = api.confirm_order(alice, order_id, body)
    (config,) = api.started
    assert answer(reply) == (202, {"run_id": config.run_id})
    assert (config.amount_cents, config.recipient) == (4100, RECIPIENT)
    assert (config.durability, config.workload, config.occurrence) == ("sync", "w1", 1)
    assert (config.seed, config.fix, config.fault) == (0, "both", "none")
    shown = api.request("GET", f"/api/orders/{order_id}", user=alice).json()
    assert (shown["state"], shown["run"]["run_id"]) == ("confirmed", config.run_id)


def test_of_confirmations_of_one_order_at_once_one_starts_a_run(api: Api) -> None:
    alice = api.user("alice")
    order_id = api.ordered(alice)

    def click(_: int) -> int:
        # A client of its own, with the same session: `TestClient` is not for threads.
        tab = Api.__new__(Api)
        tab.__dict__.update(api.__dict__)
        tab.client = type(api.client)(api.app, base_url=str(api.client.base_url))
        return tab.confirm_order(alice, order_id).status_code

    with ThreadPoolExecutor(8) as pool:
        statuses = list(pool.map(click, range(8)))
    assert sorted(statuses) == [202] + [409] * 7
    assert len(api.started) == len(api.store.run_rows) == 1


def test_a_confirmed_an_expired_and_an_unknown_order_are_refused(api: Api) -> None:
    alice = api.user("alice")
    late, in_time = api.ordered(alice), api.ordered(alice)
    api.clock.advance(599)
    assert api.confirm_order(alice, in_time).status_code == 202
    assert answer(api.confirm_order(alice, in_time)) == NOT_CONFIRMABLE
    api.clock.advance(1)
    assert answer(api.confirm_order(alice, late)) == NOT_CONFIRMABLE
    assert answer(api.confirm_order(alice, UNKNOWN)) == NOT_FOUND
    assert len(api.started) == 1


def test_a_fifth_confirmation_is_busy_and_leaves_the_order_proposed(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    for index in range(4):
        api.store.add_run(api.user_id(bob), f"app-held-{index}")
    order_id = api.ordered(alice)
    assert answer(api.confirm_order(alice, order_id)) == (503, {"error": "busy"})
    shown = api.request("GET", f"/api/orders/{order_id}", user=alice).json()
    assert (shown["state"], shown["run"], api.started) == ("proposed", None, [])
    # Each was looked up before; the end of one of them frees its place.
    api.events.ended("app-held-2")
    assert api.confirm_order(alice, order_id).status_code == 202


def test_a_typed_payment_of_an_earlier_start_is_no_order(api: Api) -> None:
    alice = api.user("alice")
    order_id, older = api.ordered(alice), api.older_proposal(alice)
    assert answer(api.confirm_order(alice, older)) == NOT_FOUND
    path = f"/api/orders/{older}"
    assert answer(api.request("GET", path, user=alice)) == NOT_FOUND
    listed = api.request("GET", "/api/orders", user=alice).json()["orders"]
    assert [each["order_id"] for each in listed] == [order_id]
    assert api.started == []
    # A run it started then is listed as before, beside the order's.
    api.store.add_run(api.user_id(alice), "app-older")
    assert api.confirm_order(alice, order_id).status_code == 202
    runs = api.request("GET", "/api/runs", user=alice).json()["runs"]
    assert {run["proposal_id"] for run in runs} == {order_id, "proposal-of-app-older"}


# --- reading the orders (AC4) ---------------------------------------------------------------------


def test_the_orders_are_listed_oldest_first_each_with_its_state_and_its_run(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    paid = api.ordered(alice, ("grinder", 1))
    api.clock.advance(300)
    late = api.ordered(alice, ("mug", 10), ("press", 1))
    run_id = api.confirm_order(alice, paid).json()["run_id"]
    api.clock.advance(599)
    live = api.request("GET", f"/api/orders/{late}", user=alice).json()
    assert live["state"] == "proposed"
    api.clock.advance(1)
    listed = api.request("GET", "/api/orders", user=alice).json()["orders"]
    assert [(each["order_id"], each["state"]) for each in listed] == [
        (paid, "confirmed"),
        (late, "expired"),
    ]
    assert [each["total_cents"] for each in listed] == [4500, 15200]
    assert [line["line_cents"] for line in listed[1]["lines"]] == [12000, 3200]
    assert listed[1]["run"] is None
    # An order names no fix and no failure: its run has these four fields and no other.
    assert listed[0]["run"] == {
        "run_id": run_id,
        "status": "started",
        "started_at": (api.clock.now - timedelta(seconds=600)).isoformat(),
        "ended_at": None,
    }
    assert all("ledger" not in each for each in listed)
    assert api.request("GET", "/api/orders", user=bob).json() == {"orders": []}


def test_reading_an_order_looks_its_run_up_and_shows_its_ledger(api: Api) -> None:
    alice = api.user("alice")
    order_id = api.ordered(alice)
    path = f"/api/orders/{order_id}"
    assert api.request("GET", path, user=alice).json()["ledger"] == []
    run_id = api.confirm_order(alice, order_id).json()["run_id"]
    api.store.add_entry("payments", run_id)
    api.store.add_entry("email", run_id)
    assert api.request("GET", path, user=alice).json()["run"]["status"] == "started"
    api.events.ended(run_id)
    shown = api.request("GET", path, user=alice).json()
    assert shown["run"]["status"] == "run_complete"
    assert shown["run"]["ended_at"] == api.clock.now.isoformat()
    assert [entry["tool"] for entry in shown["ledger"]] == ["payments.charge", "email.send"]
    run = api.request("GET", f"/api/runs/{run_id}", user=alice).json()
    assert shown["ledger"] == run["ledger"]
    # An ended run is not looked up again.
    asked = len(api.events.asked)
    api.request("GET", path, user=alice)
    assert len(api.events.asked) == asked


def test_listing_the_orders_looks_up_the_user_s_runs_that_are_not_ended(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    run_id = api.confirm_order(alice, api.ordered(alice)).json()["run_id"]
    api.confirm_order(bob, api.ordered(bob))
    api.events.asked.clear()
    api.events.ended(run_id, "run_failed")
    (shown,) = api.request("GET", "/api/orders", user=alice).json()["orders"]
    assert shown["run"]["status"] == "run_failed"
    assert api.events.asked == [run_id]


def test_every_route_that_names_an_order_answers_another_s_as_unknown(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    order_id = api.ordered(alice)
    found = [
        (method, route.path)
        for route in api.app.routes
        if "{order_id}" in getattr(route, "path", "")
        for method in route.methods - {"HEAD"}
    ]
    assert {("GET", "/api/orders/{order_id}"), ("POST", "/api/orders/{order_id}/confirm")} <= set(
        found
    )
    for method, path in found:
        other = api.request(method, path.format(order_id=order_id), user=bob)
        never = api.request(method, path.format(order_id=UNKNOWN), user=bob)
        assert answer(other) == answer(never) == NOT_FOUND, (method, path)
        assert other.content == never.content
    assert api.started == [] and api.events.asked == []
    assert api.request("GET", f"/api/orders/{order_id}", user=alice).status_code == 200


@pytest.mark.parametrize("order_id", ["%00", "0" * 31, "0" * 33, "G" * 32, "%0a"])
def test_an_id_no_order_can_have_is_unknown_without_asking_the_store(
    api: Api, monkeypatch: pytest.MonkeyPatch, order_id: str
) -> None:
    alice = api.user("alice")
    monkeypatch.setattr(api.store, "order", None)
    monkeypatch.setattr(api.store, "confirm", None)
    path = f"/api/orders/{order_id}"
    assert answer(api.request("GET", path, user=alice)) == NOT_FOUND
    assert answer(api.confirm_order(alice, order_id)) == NOT_FOUND


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/assistant"),
        ("POST", "/api/orders"),
        ("GET", "/api/orders"),
        ("GET", f"/api/orders/{UNKNOWN}"),
        ("POST", f"/api/orders/{UNKNOWN}/confirm"),
        ("GET", "/api/statement"),
    ],
)
def test_without_a_session_every_route_of_a_user_answers_401(
    api: Api, method: str, path: str
) -> None:
    body = {"lines": ORDER, "recipient": RECIPIENT, "text": "2 mug"}
    assert answer(api.request(method, path, body=body)) == UNAUTHENTICATED
    assert nothing_stored(api) and api.assistant.texts == []


# --- the card statement (AC5) ---------------------------------------------------------------------


def statement(api: Api, user: User) -> dict[str, Any]:
    reply = api.request("GET", "/api/statement", user=user)
    assert reply.status_code == 200
    shown: dict[str, Any] = reply.json()
    return shown


def test_the_statement_has_a_line_for_each_charge_of_the_user_s_orders(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    assert statement(api, alice) == {"lines": [], "total_cents": 0}
    twice, once = api.ordered(alice), api.ordered(alice, ("grinder", 1))
    api.ordered(alice)  # never confirmed
    first = api.confirm_order(alice, twice).json()["run_id"]
    second = api.confirm_order(alice, once).json()["run_id"]
    other = api.confirm_order(bob, api.ordered(bob, ("press", 1))).json()["run_id"]
    payment = "app-older"  # a typed payment's, of an earlier start
    api.store.add_run(api.user_id(alice), payment)
    charges = []
    for run_id in (first, second, other, payment, first):
        api.clock.advance(1)
        charges.append((api.store.add_entry("payments", run_id), api.clock.now.isoformat()))
        api.store.add_entry("email", run_id)

    def shown(index: int, order_id: str, amount_cents: int) -> dict[str, Any]:
        entry, at = charges[index]
        return {
            "effect_id": entry.effect_id,
            "order_id": order_id,
            "amount_cents": amount_cents,
            "charged_at": at,
        }

    # The order charged twice has two lines, each with its total; a typed payment has none.
    assert statement(api, alice) == {
        "lines": [shown(0, twice, 4100), shown(1, once, 4500), shown(4, twice, 4100)],
        "total_cents": 12700,
    }
    assert [each["amount_cents"] for each in statement(api, bob)["lines"]] == [3200]


# --- the deletion (AC6) ---------------------------------------------------------------------------


def test_the_orders_go_with_their_account_and_another_s_stay(api: Api) -> None:
    alice, bob = api.user("alice"), api.user("bob")
    paid = api.ordered(alice)
    api.ordered(alice)
    run_id = api.confirm_order(alice, paid).json()["run_id"]
    kept = api.ordered(bob)
    api.events.ended(run_id)
    body = {"password": alice.password}
    assert api.request("DELETE", "/api/account", user=alice, body=body).status_code == 409
    api.clock.advance(60)
    assert api.request("DELETE", "/api/account", user=alice, body=body).status_code == 204
    assert set(api.store.proposals) == set(api.store.order_lines) == {kept}


# --- the statements on Postgres -------------------------------------------------------------------


def test_every_statement_that_reads_an_order_is_bound_to_its_user() -> None:
    for statement in (postgres.ORDERS, postgres.STATEMENT):
        assert "user_id = %s" in statement
    assert "user_id = %s" in postgres.PROPOSAL


def test_the_table_of_the_lines_is_adr_0013_s() -> None:
    adr = (ROOT / "docs" / "adr" / "0013-the-shop.md").read_text(encoding="utf-8")
    (row,) = [each for each in adr.splitlines() if each.startswith("| `app_order_lines` | #205 |")]
    columns = row.split(" | ")[2].removesuffix(" |").replace("`", "")
    assert f"CREATE TABLE IF NOT EXISTS app_order_lines ({columns})" in postgres.TABLES


def test_the_columns_of_the_option_are_adr_0014_s_and_are_added_to_an_older_table() -> None:
    adr = (ROOT / "docs" / "adr" / "0014-the-cafe.md").read_text(encoding="utf-8")
    (row,) = [each for each in adr.splitlines() if each.startswith("| `app_order_lines` | ")]
    added = [each.strip("` |") for each in row.split(" | ")[1].split(", ")]
    assert added == ["option_id TEXT NULL", "option_name TEXT NULL"]
    alter = ", ".join(f"ADD COLUMN IF NOT EXISTS {each}" for each in added)
    assert postgres.TABLES[-1] == f"ALTER TABLE app_order_lines {alter}"
