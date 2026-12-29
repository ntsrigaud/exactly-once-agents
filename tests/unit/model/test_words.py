"""What the words of a text say of a wish, and what the model's keywords add to it: the module
`eoa.model.words` (ticket 6c.2, #242; ADR 0014, Section 6).

No text here is one of the measurement (`experiments/model/`).
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from eoa.model import wish, words

DENIALS = (
    *("no {}", "without {}", "not with {}", "nothing with {}", "no hot drink with {}"),
    *("{} free", "{}-free", "free of {}", "I can't have {}", "I cannot handle {}"),
    *("I can\u2019t drink any {}", "I don't want {}", "I dont like {}", "I hate {}"),
    *("I'm allergic to {}", "I avoid {}", "it must not have {}", "nothing hot with {}"),
    *("never any {}", "a drink with zero {}", "hold the {}", "too much {} already"),
    *("{} makes me ill", "{} is bad for me", "{} does not agree with me", "I'm off {}"),
    *("a drink that has no {}", "it should not have a lot of {}", "wihout {}", "w/o {}"),
    *("no sugar or {}", "neither sugar nor {}", "no sugar and {}", "no sugar, lemon or {}"),
    *("without sugar, {}", "nothing sweet or with {}", "nothing sweet and with {}"),
    *("sugar and {} free", "less {}", "low {}", "nothing too strong or with {}"),
    *("anything but {}", "my stomach can't take {}", "I quit {}", "a drink, not one with {}"),
)
WANTED = (
    *("with {}", "something with {}", "a drink with {} please", "I need {}", "a lot of {}"),
    # The few plain forms in which a denial beside it is clearly of something else.
    *("not too sweet, with {}", "no sugar but {} please", "no sugar but with {}"),
    *("not sweet, with {}", "without sugar with {}", "no sugar and some {}"),
    *("not too strong and with {}", "no sugar, with {}", "with {} and no sugar"),
    *("a hot drink with {}, not sweet", "a tea with {} no sugar", "sugar free, with {}"),
    *("no idea, something with {}", "I don't know. A drink with {}", "no more than $5, with {}"),
    *("a drink with {} for less than 4 dollars", "a tea with {}, nothing over $4.50"),
    *("I can't start a day without {}", "I cannot live without {}", "I can't do without {}"),
)
# Here a customer may well want it, and "no" is still what is read: it is safe, and stands on the
# page as a label that the customer can remove.
SAFE = (
    *("don't forget the {}", "I don't mind {}", "why not {}", "leave the {} in", "nothing but {}"),
    *("I can't give up {}", "a drink that isn't sweet with {}", "I'm no morning person, so {}"),
)


@pytest.mark.parametrize("form", DENIALS)
@pytest.mark.parametrize(
    ("field", "word"),
    [("caffeine", "caffeine"), ("milk", "milk"), ("milk", "dairy"), ("milk", "lactose")],
)
def test_what_is_denied_is_never_read_as_wanted(form: str, field: str, word: str) -> None:
    """The worst error there is: caffeine or milk for a customer who avoids it."""
    assert words.read(form.format(word)).get(field) == {"no"}


@pytest.mark.parametrize("form", WANTED)
@pytest.mark.parametrize("word", ["caffeine", "milk"])
def test_what_is_wanted_is_read_so(form: str, word: str) -> None:
    assert words.read(form.format(word))[word] == {"yes"}


@pytest.mark.parametrize("form", SAFE)
@pytest.mark.parametrize("word", ["caffeine", "milk"])
def test_what_no_plain_form_gives_to_something_else_is_read_as_no(form: str, word: str) -> None:
    assert words.read(form.format(word))[word] == {"no"}


@pytest.mark.parametrize(
    ("text", "said"),
    [
        # One value each, by its plain words.
        ("something warm", {"served": "hot"}),
        ("a chilled drink", {"served": "iced"}),
        ("an ice-cold one", {"served": "iced"}),
        ("the weakest you can do, so mild", {"strength": "mild"}),
        ("a smooth coffee", {"group": "coffee", "strength": "mild"}),
        ("medium strong, please", {"strength": "medium"}),
        ("the strongest tea", {"group": "tea", "strength": "strong"}),
        ("decaffeinated", {"caffeine": "no"}),
        ("a creamy tea", {"group": "tea", "milk": "yes"}),
        ("oat milk", {"milk": "oat"}),
        ("with oatmilk, no dairy", {"milk": "oat"}),
        ("I am vegan", {"milk": "no"}),
        ("lactose intolerant here", {"milk": "no"}),
        ("a milk allergy", {"milk": "no"}),
        ("a tea with almond milk", {"group": "tea", "milk": "no"}),
        ("a black coffee", {"group": "coffee", "milk": "no"}),
        ("unsweetened tea", {"group": "tea", "sweetness": "no"}),
        ("a tiny bit sweet", {"sweetness": "little"}),
        ("with a touch of sugar", {"sweetness": "little"}),
        ("not too sweet", {"sweetness": "little"}),
        ("not sweet at all", {"sweetness": "no"}),
        ("less sugar", {"sweetness": "little"}),
        ("I'm hungry", {"group": "bakery"}),
        ("coffee beans", {"group": "beans"}),
        ("a birthday present", {"group": "beans"}),
        # What is denied, and what stands beside it.
        ("not hot", {"served": "iced"}),
        ("nothing cold", {"served": "hot"}),
        ("not strong and warm", {"served": "hot", "strength": "mild"}),
        ("not strong or sweet", {"strength": "mild", "sweetness": "no"}),
        ("not too strong or sweet", {"strength": "mild", "sweetness": "little"}),
        ("hot tea without sugar or milk", {
            "group": "tea", "served": "hot", "milk": "no", "sweetness": "no"
        }),
        ("too sweet for me", {"sweetness": "little"}),
        ("no coffee, but warm", {"group": "tea", "served": "hot"}),
        ("no coffee with milk", {"milk": "no", "group": "tea"}),
        ("no coffee, I would like to eat", {"group": "bakery"}),
        ("not a tea, a hot drink", {"group": "coffee", "served": "hot"}),
        # What is said of something else.
        ("for a hot day, something iced", {"served": "iced"}),
        ("It's so cold today! A warm drink", {"served": "hot"}),
        ("my hands are cold, I need a hot cup", {"served": "hot"}),
        ("a snack to go with my coffee", {"group": "bakery"}),
        ("a gift for a tea lover", {"group": "beans"}),
        ("a light snack", {"group": "bakery"}),
        ("no more than 5 dollars and with milk", {"milk": "yes"}),
        ("I don't know, something hot", {"served": "hot"}),
        ("not sure if I want something iced", {"served": "iced"}),
        # A letter too many, too few, or two that changed places.
        ("a stong coffe", {"group": "coffee", "strength": "strong"}),
        ("sweeet", {"sweetness": "sweet"}),
        ("no caffiene", {"caffeine": "no"}),
        ("could you wait", {}),
        ("a mug", {}),
        ("", {}),
        ("\u00bd \u2603 \ud800", {}),
    ],
)  # fmt: skip
def test_the_words_of_a_text_say_what_is_wished(text: str, said: dict[str, str]) -> None:
    assert words.read(text) == {field: {value} for field, value in said.items()}


@pytest.mark.parametrize("word", ["caffeine", "milk"])
@pytest.mark.parametrize(
    "form",
    [
        *("please leave out the {}", "leave the {} out", "leave out any {}, and warm"),
        *("I stopped drinking {}", "I had to stop all {}", "I gave up {}", "I'm giving up {}"),
        *("my doctor forbids {}", "{} is forbidden for me", "{} is banned at home"),
        *("I stay away from {}", "I cut out {} last year", "please omit the {}", "remove the {}"),
        *("I refuse {}", "excluding {}", "with the {} removed", "I am done with {}"),
    ],
)
def test_other_words_for_a_denial_are_never_read_as_a_wish(form: str, word: str) -> None:
    assert words.read(f"a hot drink, {form.format(word)}")[word] == {"no"}
    assert words.wished(f"a tea, {form.format(word)}", [word])[word] == "no"


def test_words_that_only_look_like_a_denial_are_none() -> None:
    assert words.read("a drop of milk") == {"milk": {"yes"}}
    assert words.read("milkless and uncaffeinated") == {"milk": {"no"}, "caffeine": {"no"}}


def test_two_values_of_a_field_are_both_given() -> None:
    assert words.read("hot or iced") == {"served": {"hot", "iced"}}
    assert words.read("a tea or a coffee") == {"group": {"tea", "coffee"}}
    assert words.read("medium to strong") == {"strength": {"medium", "strong"}}
    # But of what a customer may avoid only the denial, and of oat milk and milk the oat milk.
    assert words.read("some milk for her, no milk for me") == {"milk": {"no"}}
    assert words.read("milk, oat milk if you have it") == {"milk": {"oat"}}


def test_only_fields_and_values_of_a_wish_are_read() -> None:
    known = [*words.MEANINGS, "not", "or", "and", ",", "too", "without", "a", "free", "with"]
    for pair in itertools.product(known, repeat=2):
        for field, values in words.read(" ".join(("a", *pair, "tea"))).items():
            assert values and values <= set(wish.VALUES[field])


# --- With the model's keywords --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("keywords", "expected"),
    [
        (["coffee", "hot", "mild"], {"group": "coffee", "served": "hot", "strength": "mild"}),
        (["cold", "no dairy", "decaf"], {"served": "iced", "milk": "no", "caffeine": "no"}),
        (["beans and gear"], {"group": "beans"}),
        (["little sweet", "sweet"], {"sweetness": "little"}),
        (["milk", "oat milk"], {"milk": "oat"}),
        (["vanilla", "under $4", ""], {}),
        # A model that writes the whole list says nothing.
        (["hot", "iced", "caffeine", "no caffeine", "milk", "oat milk", "no milk"], {}),
    ],
)
def test_the_keywords_are_read_as_the_text_is(keywords: Any, expected: dict[str, str]) -> None:
    assert words.of_keywords(keywords) == expected


def test_a_keyword_without_a_word_in_the_text_is_not_added() -> None:
    assert words.wished("something iced", ["iced", "not sweet", "coffee"]) == {"served": "iced"}
    assert words.wished("a cheap one", ["mild"], priced=True) == {}


def test_a_text_without_any_word_of_a_wish_is_the_model_s_to_read() -> None:
    assert words.wished("I just came in from the snow", ["hot"]) == {"served": "hot"}
    # But caffeine and milk are never added for somebody who did not speak of them.
    assert words.wished("I just came in", ["hot", "caffeine", "milk"]) == {"served": "hot"}


def test_the_model_decides_between_two_values_of_the_text() -> None:
    assert words.wished("hot or iced", ["iced"]) == {"served": "iced"}
    assert words.wished("hot or iced", []) == {}
    assert words.wished("medium to strong", ["mild"]) == {}


def test_a_denial_wins_whoever_makes_it() -> None:
    for text, keyword, field in (
        ("no caffeine", "caffeine", "caffeine"),
        ("with caffeine", "no caffeine", "caffeine"),
        ("no milk", "milk", "milk"),
        ("no dairy", "oat milk", "milk"),
        ("with milk", "no milk", "milk"),
    ):
        assert words.wished(text, [keyword]) == {field: "no"}, (text, keyword)
    # Of the others the text is right, since it says so.
    assert words.wished("warm", ["iced"]) == {"served": "hot"}


def test_no_caffeine_is_taken_from_the_model_when_the_text_speaks_of_the_night() -> None:
    text = "a coffee, and I still have to sleep"
    assert words.wished(text, ["coffee", "no caffeine"]) == {"group": "coffee", "caffeine": "no"}
    assert words.wished(text, ["coffee", "caffeine"]) == {"group": "coffee"}
    assert words.wished("a cheap coffee", ["coffee", "no caffeine"]) == {"group": "coffee"}
