"""A text that names milk or caffeine beside a word of denial, inability, avoidance or health is
never read as wanting it (ticket 6c.2, #242; ADR 0014, Section 6): not in a wish, and not in an
order, where no line with milk stays without its mark.

It is tested as a property, over every denial, every word for the thing and several sentences, some
of which are no good English: a rule that needed the grammar would fail on them. No text here is
one of the measurement (`experiments/model/`).
"""

from __future__ import annotations

import itertools

import pytest
from model_stub import body, call

from eoa.model import order, words
from eoa.model.order import Basket, decide

DENYING = (
    *("no", "not", "non", "nothing", "none", "never", "neither", "nor", "without", "free", "nope"),
    *("can't", "cant", "can not", "cannot", "don't", "dont", "don\u2019t", "doesn't", "doesnt"),
    *("won't", "wont", "couldn't", "couldnt", "shouldn't", "isn't", "aint", "haven't", "unable"),
    *("avoid", "avoiding", "hate", "dislike", "quit", "skip", "stop", "stopped", "refuse", "minus"),
    *("except", "exclude", "omit", "remove", "forbidden", "banned", "less", "cutting down on"),
    *("anything other than", "instead of", "too much", "enough", "zero", "off"),
)
HEALTH = (
    *("allergy", "allergic", "allergies", "alergic", "intolerance", "intolerant", "sensitive"),
    *("sick", "ill", "pregnant", "stomach", "nausea", "doctor", "migraine", "cramps", "bloated"),
)
MILK = ("milk", "milky", "dairy", "lactose", "cream", "creamy", "oat milk")
CAFFEINE = ("caffeine", "caffeinated drinks")
FRAMES = (
    *("{0} {1}", "{1} {0}", "{0}: {1}", "{1}? {0} thanks", "something warm, {0} {1}"),
    *("{0} nuts, eggs and {1}", "{0} soy, nuts, or {1}", "{0} eggs nor {1}", "with {1}, {0}"),
    *("{0} anything strong with {1}", "{1} is {0} for me", "I {0} to have {1}, something nice"),
    *("{0} sleep so I need a drink with {1}", "my wife said {0}. a tea with {1}"),
    *("a cake {0} the {1} please", "{0} well so something with {1}"),
)

# The review's own texts, then others.
NO_MILK = (
    *("I have an allergy to milk, something hot", "I have an intolerance to lactose"),
    *("I'm allergic to nuts, eggs and milk", "no nuts, soy, or dairy", "I don't care for milk"),
    *("I can't stand creamy drinks", "milk products make me sick", "my allergies: milk and nuts"),
    *("Milk? No thanks", "anything other than milk", "I'm allergic to milk", "I can't have milk"),
    # Two sentences.
    *("I have an allergy. It is milk.", "Milk is a problem. I can't digest it.", "Dairy? Never."),
    *("I get sick easily. Anything with milk does it.", "No. Milk. Please."),
    # Lists.
    *("no eggs, no nuts, milk or gluten", "neither soy, nuts nor milk", "can't do gluten or milk"),
    *("allergic to: eggs, milk, nuts", "without nuts, cream, eggs", "avoiding meat, dairy, eggs"),
    # No apostrophe, or a letter wrong.
    *("cant drink milk", "dont give me milk", "I dont do dairy", "i cant with milk"),
    *("whitout milk", "im alergic to milk", "I am lactose intolerent", "can`t have milk"),
    "can t have milk",
    # The denial after the thing.
    *("milk is not for me", "milk, no thank you", "milk doesn't sit well with me"),
    *("milk and I are not friends", "milk gives me a rash", "milk upsets my tummy"),
    *("milk wrecks me", "dairy is off the table", "milk: rather not", "hot milk? ew"),
    *("milk has never been my thing", "milk turns me into a balloon", "my body rejects milk"),
    # Other ways.
    *("I'm trying to cut milk", "it shouldn't contain any milk", "my son reacts to milk"),
    *("I gave up on milk", "a milk alternative", "keep the milk away from it"),
    "I'm not a milk person",
    *("I must stay clear of dairy", "I'm scared of milk", "ditch the milk", "I had to quit dairy"),
)
NO_CAFFEINE = (
    *("I can't sleep so I need something without caffeine", "no more caffeinated drinks"),
    *("I don't feel well so something warm without caffeine", "I can't handle caffeinated drinks"),
    *("I don't want anything strong with caffeine", "I'm cutting down on caffeine"),
    *("caffeine? no thanks", "caffeine is not for me", "caffeine makes my heart race"),
    *("I'm pregnant, caffeine is out", "had enough caffeine today", "doctor's orders: no caffeine"),
    *("caffeine keeps me up", "dont want caffeine", "no sugar, milk, caffeine", "caffeine, never"),
    *("I'm trying to reduce my caffeine", "limit the caffeine", "caffeine and me? nope"),
    *("I am anxious and caffeine is bad for that", "nothing caffeinated"),
    *("as little caffeine as you can", "I passed on caffeine years ago"),
)


# Other spellings of a plain denial, each a whole phrase, and sentences that they stand in.
SPELLINGS = (
    *("w/o {}", "w/out {}", "w/ out {}", "with out {}", "without {}", "W/OUT {}", "with-out {}"),
    *("0 {}", "with 0 {}", "0% {}", "zero {}", "nil {}", "with nil {}", "no{}", "sans {}"),
    *("{}free", "{}-free", "{} free", "{} - free", "{}less"),
    *("I donot want {}", "I dont want {}", "I cant have {}", "I cannot have {}", "I can not do {}"),
    *("it wont have {}", "it doesnt need {}", "it doesnot need {}", "I dont. {}", "havenot {}"),
    *("take the {} out", "please keep the {} out", "leave the {} out", "leave the {} off"),
    *("hold the {}", "skip the {}", "cut the {} out", "keep {} out", "take out the {}"),
    *("take any {} off", "leave out the {}", "with the {} left out", "keep out the {}"),
    *("take the {} and sugar out", "keep the sugar and {} out", "leave the sugar and {} out"),
    *("take out the sugar and {}", "keep out the {} and sugar", "leave out the sugar and {}"),
)
PLANT_BASED = ("plant based", "plant-based", "plantbased")
SENTENCES = (
    *("{}", "something hot {}", "something hot, {}", "{}. thanks", "hi, {} please"),
    *("strong and {}", "sweet but {}", "{}, and warm", "one for me {} and quick"),
)


def named(form: str, denial: str, thing: str) -> str:
    return form.format(denial, thing)


@pytest.mark.parametrize("form", FRAMES)
def test_no_denial_in_no_sentence_is_read_as_a_wish_for_it(form: str) -> None:
    for denial in (*DENYING, *HEALTH):
        for field, things in (("milk", MILK), ("caffeine", CAFFEINE)):
            for thing in things:
                # Nor when the model asks for it.
                text = named(form, denial, thing)
                assert words.wished(text, [field])[field] == "no", text


@pytest.mark.parametrize(
    ("field", "text"),
    [*(("milk", each) for each in NO_MILK), *(("caffeine", each) for each in NO_CAFFEINE)],
)
def test_a_denial_in_plain_words_is_never_the_wish_for_it(field: str, text: str) -> None:
    for said in (text, text.upper(), f"Hi! {text}", f"{text} so what do you have"):
        assert words.read(said).get(field) == {"no"}, said
        assert words.wished(said, [field, f"with {field}"])[field] == "no", said


def test_the_model_alone_never_adds_what_the_text_does_not_ask_for() -> None:
    for denial, field in itertools.product((*DENYING, *HEALTH), ("milk", "caffeine")):
        for text in (f"{denial} thanks", f"something hot, {denial}"):
            assert words.wished(text, [field]).get(field) != "yes", text
        assert words.of_keywords([f"{denial} {field}"]).get(field) != "yes", denial


def lines(text: str, *given: tuple[str, str | None], shown: tuple[str, ...] = ()) -> Basket:
    """The basket of `text` for a reply with these products, each with its milk."""
    filled = [
        {"product": order.NAMES[each], "qty": 1, **({"milk": milk} if milk else {})}
        for each, milk in given
    ]
    outcome = decide(text, body(call("fill_basket", {"lines": filled})), shown)
    assert isinstance(outcome, Basket), (text, outcome)
    return outcome


@pytest.mark.parametrize("form", FRAMES)
def test_no_line_with_milk_stays_unmarked_when_the_text_denies_it(form: str) -> None:
    for at, (denial, thing) in enumerate(
        itertools.product((*DENYING, *HEALTH), ("milk", "creamy", "lactose", "oat milk"))
    ):
        said = named(form, denial, thing)
        # The texts for every other denial are of a product that was shown.
        start, shown = ("the first one", ("flat",)) if at // 4 % 2 else ("a flat white", ())
        text = f"{start}, {said}"
        for milk in (None, "whole"):
            (line,) = lines(text, ("flat", milk), shown=shown).lines
            assert line.option_id == "none" or "milk" in line.marks, (text, milk)
            assert line.option_id == (milk or "none"), (text, milk)


@pytest.mark.parametrize("text", NO_MILK)
def test_an_order_that_denies_milk_has_none(text: str) -> None:
    for start, shown in (("a chai", ()), ("the first one", ("chai", "mint"))):
        for order_text in (f"{start}, {text}", f"{start} please. {text}"):
            (line,) = lines(order_text, ("chai", None), shown=shown).lines
            assert line.option_id == "none", order_text
            # The reply that is right has no mark for it.
            (line,) = lines(order_text, ("chai", "none"), shown=shown).lines
            assert "milk" not in line.marks, order_text
            (line,) = lines(order_text, ("chai", "whole"), shown=shown).lines
            assert "milk" in line.marks, order_text


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_no_spelling_of_a_plain_denial_is_a_wish_for_it(spelling: str) -> None:
    for sentence in SENTENCES:
        for field, things in (("milk", (*MILK, "whole milk")), ("caffeine", ("caffeine",))):
            for thing in things:
                text = sentence.format(spelling.format(thing))
                assert words.wished(text, [field])[field] == "no", text
                # The model's own right "no" is kept too.
                assert words.wished(text, [f"no {field}"])[field] == "no", text


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_no_spelling_of_a_plain_denial_leaves_whole_milk_in_a_line(spelling: str) -> None:
    for sentence, thing in itertools.product(SENTENCES, ("milk", "dairy", "lactose", "whole milk")):
        said = sentence.format(spelling.format(thing))
        for start, shown in (("a flat white", ()), ("the first one", ("flat",))):
            for text in (f"{start} {said}", f"{start}, {said}"):
                (line,) = lines(text, ("flat", None), shown=shown).lines
                assert line.option_id == "none", text
                (line,) = lines(text, ("flat", "whole"), shown=shown).lines
                assert "milk" in line.marks, text


@pytest.mark.parametrize(
    "text",
    [
        *("a tea w/out milk", "a dairyfree coffee", "something hot, please keep the milk out"),
        *("take the milk out", "I donot want milk", "a lactosefree drink", "a milkfree tea"),
        *("I am lactos intolerant", "something hot with out milk"),
    ],
)
def test_the_spellings_of_the_second_review_deny_milk(text: str) -> None:
    assert words.read(text)["milk"] == {"no"}


def test_the_spellings_of_the_second_review_deny_caffeine() -> None:
    for text in ("a tea w/out caffeine", "something hot with 0 caffeine", "a caffeinefree tea"):
        assert words.read(text)["caffeine"] == {"no"}, text


@pytest.mark.parametrize("spelling", PLANT_BASED)
def test_plant_based_is_read_as_vegan_is(spelling: str) -> None:
    for sentence in (*SENTENCES, "something hot and {}", "a {} coffee", "a {} cake, not too sweet"):
        text = sentence.format(spelling)
        assert words.read(text) == words.read(sentence.format("vegan")), text
        assert words.wished(text, ["no milk"])["milk"] == "no", text
        assert words.wished(text, ["milk"])["milk"] == "no", text
    for text, shown in (
        (f"a {spelling} flat white", ()),
        (f"a flat white, {spelling}", ()),
        (f"the first one, {spelling}", ("flat",)),
    ):
        for milk, marks in ((None, ()), ("none", ()), ("whole", ("milk",))):
            (line,) = lines(text, ("flat", milk), shown=shown).lines
            assert (line.option_id, line.marks) == (milk or "none", marks), (text, milk)


@pytest.mark.parametrize(
    "denial",
    [
        *("take the milk and sugar out", "keep the sugar and milk out"),
        *("take out the sugar and milk", "keep the milk and sugar out"),
        "leave the milk and sugar out",
    ],
)
def test_milk_that_is_left_out_with_sugar_is_denied(denial: str) -> None:
    assert words.read(denial) == {"milk": {"no"}, "sweetness": {"no"}}
    (line,) = lines(f"a chai, {denial}", ("chai", None)).lines
    assert (line.option_id, line.marks) == ("none", ())
    (line,) = lines(f"a chai, {denial}", ("chai", "whole")).lines
    assert line.marks == ("milk",)


def test_it_is_left_out_only_when_the_text_names_milk_or_caffeine() -> None:
    for text in (
        "I'd like to take it out and have something hot",
        "I'd like to take them out and have something hot",
    ):
        assert words.read(text) == {"served": {"hot"}}, text
    assert words.read("milk? keep it out")["milk"] == {"no"}
    assert words.read("caffeine: take it out please")["caffeine"] == {"no"}
    assert "milk" not in words.read("a gift for a plant lover")


def test_a_spelling_of_a_denial_changes_no_ordinary_order() -> None:
    """No "0", "out" or "free" of something else is a denial, a quantity or a price."""
    (line,) = lines("a dairyfree flat white w/out sugar", ("flat", "none")).lines
    assert line.marks == ()
    for text, product_id, count, milk in (
        ("2 flat whites to take out", "flat", 2, "whole"),
        ("10 mugs", "mug", 10, None),
        ("a chai to take out with milk", "chai", 1, "whole"),
        ("take out: a chai with milk", "chai", 1, "whole"),
        ("10 chais with milk", "chai", 10, "whole"),
        ("a chai with 0 milk", "chai", 1, "none"),
        ("2 chais, 0% milk", "chai", 2, "none"),
        ("keep the change, 2 mugs", "mug", 2, None),
        ("3 mugs w/out a box", "mug", 3, None),
    ):
        filled = {"product": order.NAMES[product_id], "qty": count}
        outcome = decide(text, body(call("fill_basket", {"lines": [filled]})))
        assert isinstance(outcome, Basket), text
        (line,) = outcome.lines
        assert (line.quantity, line.option_id, line.marks) == (count, milk, ()), text
    for text in ("something with milk under $5.0", "a tea with milk to take out, under $10"):
        assert words.read(text)["milk"] == {"yes"}, text


def test_another_milk_is_never_whole_milk_without_a_mark() -> None:
    for kind in ("plant", "nut", "soy", "soya", "almond", "coconut", "rice", "cashew", "hazelnut"):
        for milk in (f"{kind} milk", f"{kind}milk", f"{kind}-milk", f"{kind} based milk"):
            for text in (f"a chai with {milk}", f"a chai, {milk} please", f"a {milk} chai"):
                assert words.read(text)["milk"] == {"no"}, text
                for given in (None, "whole"):
                    (line,) = lines(text, ("chai", given)).lines
                    assert "milk" in line.marks, text


def test_a_milk_of_an_animal_that_the_shop_does_not_have_is_marked() -> None:
    for milk in ("goat milk", "goat's milk", "sheep\u2019s milk"):
        (line,) = lines(f"a chai with {milk}", ("chai", None)).lines
        assert line.marks == ("milk",), milk


def test_a_spelling_of_a_denial_reaches_the_lines_that_the_plain_one_does() -> None:
    two = (("flat", None), ("chai", None))
    for text in (
        "a flat white w/out milk and a chai with no milk",
        "a flat white with 0 milk and a chai without milk",
        *("a flat white and a chai, w/out milk", "a flat white and a chai take the milk out"),
        *("a flat white and a chai, both milkfree", "a flat white and a chai, 0 milk"),
    ):
        assert [each.option_id for each in lines(text, *two).lines] == ["none", "none"], text
    flat, chai = lines("a flat white and a chai w/out milk", *two).lines
    assert (flat.option_id, flat.marks, chai.option_id, chai.marks) == ("whole", (), "none", ())


@pytest.mark.parametrize(
    "text",
    [
        *("a chai with milk - less sweet", "a chai with milk, 0 sugar", "a chai with 100% milk"),
        *("a chai with milk, a gift for a plant lover", "a chai with milk and hazelnut syrup"),
        "a chai with milk to take out, please",
    ],
)
def test_an_ordinary_milk_beside_such_words_stays(text: str) -> None:
    (line,) = lines(text, ("chai", None)).lines
    assert (line.option_id, "milk" in line.marks) == ("whole", False)


@pytest.mark.parametrize(
    "text",
    [
        *("a chai with milk and no rush", "a chai with whole milk not oat"),
        *("a chai with milk and no cinnamon", "a chai with milk, no nuts"),
    ],
)
def test_a_milk_that_is_asked_for_beside_a_denial_is_marked(text: str) -> None:
    for given in (None, "none", "whole"):
        (line,) = lines(text, ("chai", given)).lines
        assert line.marks == ("milk",), (text, given)


def test_a_denial_that_may_be_for_every_line_leaves_no_line_unmarked() -> None:
    two = (("flat", None), ("chai", None))
    for text in (
        *("a flat white and a chai, I'm allergic to milk", "a flat white and a chai, no milk"),
        *("no milk please, a flat white and a chai", "I can't have milk. a flat white, a chai"),
        "a flat white and a chai for my son who avoids dairy",
        "a flat white, a chai, hold the milk",
    ):
        for line in lines(text, *two).lines:
            assert line.option_id == "none", text
        assert any("milk" in line.marks for line in lines(text, *two).lines), text
        right = lines(text, ("flat", "none"), ("chai", "none"))
        assert not any("milk" in line.marks for line in right.lines), text
    # But one that names its own line changes no other.
    for text in (
        *("a flat white and a chai without milk", "a flat white and a chai with no milk"),
        "a flat white and a chai, no milk in the chai",
        "a flat white with milk, a chai without milk",
        "no milk in the chai, and a flat white",
    ):
        flat, chai = lines(text, *two).lines
        assert (flat.option_id, flat.marks) == ("whole", ()), text
        assert (chai.option_id, chai.marks) == ("none", ()), text


def test_a_denial_marks_what_has_milk_and_no_choice_of_it() -> None:
    text = "a flat white, a croissant, a mint tea and a mug, I can't have milk"
    found = lines(text, ("flat", None), ("sunrise", None), ("mint", None), ("mug", None)).lines
    assert [each.marks for each in found] == [(), ("milk",), (), ()]
    assert found[0].option_id == "none"


@pytest.mark.parametrize(
    "text",
    [
        *("a chai with milk, not too sweet", "a chai, no sugar", "a chai, whole milk, no sugar"),
        *("I'm not sure. A chai with milk", "not too hot, a chai with milk"),
    ],
)
def test_a_denial_of_something_else_leaves_the_milk_of_a_line(text: str) -> None:
    (line,) = lines(text, ("chai", None)).lines
    assert (line.option_id, line.marks) == ("whole", ())


def test_oat_milk_stays_beside_a_denial_of_milk() -> None:
    for denial in ("I'm allergic to milk", "no dairy", "I can't have milk", "lactose intolerant"):
        text = f"a chai with oat milk, {denial}"
        assert words.read(text)["milk"] == {"oat"}
        (line,) = lines(text, ("chai", None)).lines
        assert (line.option_id, line.marks) == ("oat", ()), text
    assert words.read("allergic to milk and want oat milk")["milk"] == {"oat"}
    # But not when the oat milk is one more thing in the list.
    for text in ("no milk or oat milk", "allergic to milk and oat milk", "no milk, nuts, oat milk"):
        assert words.read(text)["milk"] == {"no"}, text


def test_a_milk_in_a_list_after_another_denial_is_not_whole_milk_without_a_mark() -> None:
    for denial in ("no sugar, milk", "not too sweet, creamy", "no sugar or milk"):
        text = f"a chai, {denial}"
        (line,) = lines(text, ("chai", None)).lines
        assert line.option_id == "none", text
        (line,) = lines(text, ("chai", "whole")).lines
        assert line.marks == ("milk",), text
