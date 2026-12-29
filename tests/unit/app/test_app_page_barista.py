"""The barista on the shop's page, as its files have it (`barista.js`, `barista.css` and their part
of `index.html`; ADR 0014, Sections 6 and 7). `test_app_page.py` has what holds for the whole page,
and `docker/tests/page/barista.js` what the talk does.
"""

from __future__ import annotations

import json
import re

from app_page import ADR, Page, scripts_of, sentences, styles_of, text_of

from eoa.app import web
from eoa.model import order, wish


def test_the_marks_are_the_assistants_word_for_word() -> None:
    # The reply carries the codes alone, and the page says each in the words of `MARKS`.
    said = sentences("shop.js", "MARKS")
    assert {code: said.get(code) for code in order.MARKS} == order.MARKS
    # And so do the records: the first three marks, and those the barista adds (#242).
    table = ADR.read_text(encoding="utf-8").partition("**Table 15,")[2].partition("\n\n- ")[0]
    first = dict(re.findall(r"^\| `(\w+)` \| (.+?) \|$", table, re.M))
    record = (ADR.parent / "0014-the-cafe.md").read_text(encoding="utf-8")
    table = record.partition("**Table 8,")[2].partition("\n\nThe page")[0]
    added = dict(re.findall(r"^\| `(\w+)` \| .+? \| (.+?) \|$", table, re.M))
    assert list(added) == ["which", "milk", "price"]
    assert said == {**first, **added}


def test_each_of_the_three_examples_has_an_answer_without_a_mark() -> None:
    block = text_of("barista.js").partition("\nconst EXAMPLES = [\n")[2].partition("\n];\n")[0]
    examples = re.findall(r'^  "(.*)",$', block, re.M)
    calls = (
        ("find_products", {"wants": ["hot", "mild"]}),
        (
            "fill_basket",
            {"lines": [{"product": "dark roast", "qty": 2}, {"product": "mug", "qty": 1}]},
        ),
        ("find_products", {"wants": ["iced", "no caffeine"]}),
    )
    # What the labels say of each: the price is the text's own, and the model gives none.
    understood = [{"served": "hot", "strength": "mild", "max_cents": 500}]
    understood += [{}, {"served": "iced", "caffeine": "no"}]
    assert len(examples) == len(calls) == 3
    for example, (tool, arguments), asked in zip(examples, calls, understood, strict=True):
        call = {"function": {"name": tool, "arguments": json.dumps(arguments)}}
        decided = order.decide(example, {"choices": [{"message": {"tool_calls": [call]}}]})
        if isinstance(decided, order.Choice):
            assert decided.wish.asked == asked, example
            assert decided.products and not decided.marks and decided.left_out is None, example
        else:
            assert isinstance(decided, order.Basket), example
            assert not decided.marked, example


def test_the_menu_has_words_for_every_value_that_a_label_can_show() -> None:
    # A label is written from the menu that the page reads: a fact's words, a group's or a milk's.
    menu = web.catalogue_json()
    words = {**menu["facts"], "group": {each["group_id"]: each["name"] for each in menu["groups"]}}
    options = [option for product in menu["products"] for option in product["options"]]
    milks = {each["option_id"]: each["option_name"] for each in options}
    for field, values in wish.VALUES.items():
        for value in values:
            assert words[field].get(value) or milks.get(value), (field, value)


def test_every_field_of_a_wish_that_can_be_left_out_has_words() -> None:
    assert set(sentences("barista.js", "LEFT_OUT")) == {
        "sweetness",
        "strength",
        "served",
        "group",
        "max_cents",
    }


def test_nothing_that_was_typed_to_the_barista_comes_back_with_the_page(shop: Page) -> None:
    # A browser may fill a field again when a page is loaded again, but for one that says so.
    assert shop.by_id()["assistant-text"].get("autocomplete") == "off"


def test_the_page_says_of_the_barista_what_it_is(shop: Page) -> None:
    part = text_of("index.html").partition('id="assistant-title"')[2].partition("<form")[0]
    for words in ("an AI", "runs on this computer", "can be wrong", "never pays"):
        assert words in part, words


def test_the_barista_s_notes_and_the_registration_share_no_look() -> None:
    # The notes stand on a ground that warns. The box for the consent must not.
    form = text_of("index.html").partition('id="register-form"')[2].partition("</form>")[0]
    of_form = {name for names in re.findall(r'class="([^"]+)"', form) for name in names.split()}
    script = scripts_of("index.html")
    notes = set(re.findall(r'make\("p", "([\w-]+)", (?:each|MARKS\[mark\])\)', script))
    assert "check" in of_form and len(notes) == 2 and "mark" in notes
    assert not notes & of_form
    rules = re.findall(r"^([^@{}\n]+) \{([^}]*)\}", styles_of("index.html"), re.M)
    warning = [names for names, look in rules if "background: var(--wait-ground)" in look]
    warned = {name for names in warning for name in re.findall(r"\.([\w-]+)", names)}
    assert notes <= warned
    assert not warned & of_form
