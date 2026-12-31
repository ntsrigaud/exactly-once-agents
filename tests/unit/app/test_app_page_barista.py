"""The barista on the shop's page, as its files have it (`barista.js`, `barista.css` and their part
of `index.html`; ADR 0014, Sections 6 and 7). `test_app_page.py` has what holds for the whole page,
and `docker/tests/page/barista.js` what the talk does.
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser

from app_page import ADR, Page, scripts_of, sentences, styles_of, text_of

from eoa.app import web
from eoa.model import order, wish, words
from eoa.shop import catalogue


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
        ("find_products", {"wants": ["iced", "no caffeine"]}),
        ("find_products", {"wants": ["sweet"]}),
    )
    # What the labels say of each: the price is the text's own, and the model gives none.
    understood = (
        {"served": "hot", "strength": "mild", "max_cents": 500},
        {"served": "iced", "caffeine": "no"},
        {"sweetness": "sweet"},
    )
    assert len(examples) == len(calls) == 3
    assert sum(len(each.split()) for each in examples) <= 15, "they are read at one glance"
    for example, (tool, arguments), asked in zip(examples, calls, understood, strict=True):
        call = {"function": {"name": tool, "arguments": json.dumps(arguments)}}
        decided = order.decide(example, {"choices": [{"message": {"tool_calls": [call]}}]})
        assert isinstance(decided, order.Choice), example
        assert decided.wish.asked == asked, example
        assert decided.products and not decided.marks and decided.left_out is None, example


def test_the_menu_has_words_for_every_value_that_a_label_can_show() -> None:
    # A label is written from the menu that the page reads: a fact's words, a group's or a milk's.
    menu = web.catalogue_json()
    words = {**menu["facts"], "group": {each["group_id"]: each["name"] for each in menu["groups"]}}
    options = [option for product in menu["products"] for option in product["options"]]
    milks = {each["option_id"]: each["option_name"] for each in options}
    for field, values in wish.VALUES.items():
        for value in values:
            assert words[field].get(value) or milks.get(value), (field, value)


def test_the_barista_s_own_words_for_a_wish_are_for_values_that_it_can_have() -> None:
    # The scenario `an_answer_is_one_short_sentence_whatever_was_asked` has all the sentences.
    script = text_of("barista.js")
    fields = re.search(r"^const FIELDS = \[(.*)\];$", script, re.M)
    assert fields and json.loads(f"[{fields[1]}]") == [*wish.VALUES, "max_cents"]
    block = script.partition("\nconst SPOKEN = {\n")[2].partition("\n};\n")[0]
    own = {
        field: re.findall(r'(\w+): "', values)
        for field, values in re.findall(r"^  (\w+): \{ (.*) \},$", block, re.M)
    }
    assert own["group"] == list(wish.VALUES["group"]), "its name on the menu is a heading's"
    for field, values in own.items():
        assert set(values) <= set(wish.VALUES[field]), field


def test_what_refuses_milk_or_caffeine_has_the_words_of_the_server() -> None:
    # `for_the_barista` in docker/tests/test_app_page_script.py holds what the page reads with them
    # to what the server reads. Here no word of the server's lists is missing, and none is added.
    script = text_of("barista.js")

    def listed(name: str) -> set[str]:
        block = re.search(rf"^const {name} = new Set\(`([^`]*)`", script, re.M)
        assert block, name
        return set(block[1].split())

    assert listed("REFUSING") == words._REFUSING
    assert listed("NOT_AGAINST") == words._NOT_AGAINST
    assert listed("OF_ME") == words._ME
    health = re.search(r"^const HEALTH = /\^\(\?:(.*)\)/;$", script, re.M)
    assert health and health[1] == words._HEALTH.pattern
    others = re.search(r"^const OTHER_MILKS = \"(.*)\";$", script, re.M)
    assert others and set(others[1].split("|")) == words.OTHER_MILKS


def test_what_a_no_can_be_said_of_beside_milk_has_the_words_of_the_server() -> None:
    script = text_of("barista.js")
    for name, fields in (
        ("MANNER", {"served", "strength", "sweetness"}),
        ("OF_CAFFEINE", {"caffeine"}),
        ("OF_MILK_ALONE", {"milk"}),
    ):
        block = re.search(rf"^const {name} = `([^`]*)`;$", script, re.M)
        assert block, name
        known = {word for word, (field, _) in words.MEANINGS.items() if field in fields}
        assert set(block[1].split()) == known, name


def test_what_is_left_out_for_the_whole_talk_stands_right_above_the_field() -> None:
    part = text_of("index.html").partition('<section class="card assistant"')[2]
    order_ = ("assistant-talk", "assistant-waiting", "assistant-refused", "assistant-form")
    places = [part.index(f'id="{each}"') for each in order_]
    assert places == sorted(places)
    # It is a part of the page, so it is there whatever the last answer is, and empty at first.
    tag = re.search(r'<div [^>]*id="assistant-refused"[^>]*>', part)
    assert tag and " hidden" in tag[0] and "aria-labelledby=" in tag[0]


def test_a_bag_and_a_pack_of_the_menu_are_said_so() -> None:
    # The page finds the word in the description: "two bags of Lantern Dark Roast".
    assert r"/\b(?:bag|pack)\b/" in text_of("barista.js")
    packed = {
        product_id: re.findall(r"\b(?:bag|pack)\b", product.description)
        for product_id, product in catalogue.MENU.items()
    }
    bags = {key: ["bag"] for key in ("dark", "medium", "decaf", "espresso", "ground")}
    assert {each: words for each, words in packed.items() if words} == {**bags, "filters": ["pack"]}


def test_something_sweet_is_found_whatever_was_refused() -> None:
    # What the page asks for behind "Something sweet": the bakery, or without milk what is sweet.
    assert {each.facts.milk for each in catalogue.MENU.values() if each.group == "bakery"} == {
        "yes"
    }
    for asked in (
        {"group": "bakery"},
        {"group": "bakery", "caffeine": "no"},
        {"sweetness": "sweet", "milk": "no"},
        {"sweetness": "sweet", "milk": "no", "caffeine": "no"},
    ):
        read = wish.read(asked)
        assert read is not None
        found = wish.choose(read)
        assert found.products and found.left_out is None, asked


def test_the_talk_has_the_height_of_the_window_and_scrolls_by_itself() -> None:
    # ADR 0014, Section 7, item 4, as #306 has it.
    css = text_of("barista.css")
    look = dict(re.findall(r"^([^@{}\n]+) \{([^}]*)\}", css, re.M))
    talking = ".assistant:has(.talk:not([hidden]))"
    # From below the header to the end of the window, also where the browser knows no `dvh`, which
    # a phone's own bars change. Before the first message the page is as long as what is on it.
    high = r"min-height: calc\(100vh - var\(--rest\)\); min-height: calc\(100dvh - var\(--rest\)\);"
    assert re.search(high, look[talking]) and "min-height" not in look[".assistant"]
    # The talk takes what the field and all that stands below it leave, so its own length does not
    # count: the field stays where it is, and neither the part nor the page grows with a message.
    assert re.search(r"flex: 1 0 \d+rem", look[f"{talking} > .talk-room"])
    assert "position: relative" in look[".talk-room"]
    talk = look[".talk"]
    assert "position: absolute; inset: 0" in talk and "overflow: hidden auto" in talk
    # At its end the wheel goes on to the page, or a phone would have no way to the menu.
    assert "overscroll-behavior" not in css
    # What the reader sees is held by the script alone, in every browser the same.
    assert "overflow-anchor: none" in talk
    # Below the header, and above the basket's bar where that is at the end of the window (48rem).
    header = re.search(r"^\.cafe \.top-inner \{[^}]*min-height: 4rem", text_of("app.css"), re.M)
    assert header and "--rest: 9.1rem" in look[talking]
    wide = css.partition("@media (min-width: 48rem) {\n")[2].partition("\n}")[0]
    assert "--rest: 5rem" in wide


def test_what_takes_the_focus_is_not_left_below_a_notice_on_the_page() -> None:
    # A notice stays in sight below the header and covers the head of the part. The browser scrolls to
    # what the keyboard reaches only when it is out of the window, so it has to be told of the notice.
    css = text_of("barista.css")
    noticed = ".cafe:has(#page-notices .notice:not([hidden]))"
    assert re.search(rf"^{re.escape(noticed)} \.talk-head button \{{ scroll-margin-top: 50vh; }}", css, re.M)
    assert re.search(rf"^{re.escape(noticed)} \.talk \{{ scroll-padding-top: min\(", css, re.M)
    page = text_of("index.html").partition('id="page-notices"')[2].partition("<main>")[0]
    assert 'id="left-out" hidden' in page and 'class="notice ' in page


def test_the_field_stands_below_the_talk_and_a_new_talk_above_it() -> None:
    part = text_of("index.html").partition('<section class="card assistant" id="assistant"')[2]
    part = part.partition("</section>")[0]
    order_ = ("title", "new", "talk-region", "newest", "waiting", "refused", "form", "examples")
    places = [part.index(f'id="assistant-{each}"') for each in order_]
    assert places == sorted(places)
    for name, said in (("new", "New talk"), ("newest", "Newest message")):
        tag = re.search(rf'<button type="button" [^>]*id="assistant-{name}" hidden>([^<]*)<', part)
        assert tag and tag[1] == said, name


def test_nothing_in_the_talk_glides_or_moves_the_page() -> None:
    script = text_of("barista.js")
    # `scrollIntoView` moves the page too: only the whole part of the barista is brought so.
    assert script.count("scrollIntoView(") == 1
    # "smooth" is also a word for a coffee, so only a way to scroll is looked for.
    gliding = re.compile(r"behavior\"?:\s*\"?smooth")
    assert gliding.search('{ behavior: "smooth" }') and gliding.search("scroll-behavior: smooth")
    assert not gliding.search(script + styles_of("index.html"))


def test_the_header_has_one_press_to_the_barista_and_one_to_the_menu(shop: Page) -> None:
    link = shop.by_id()["nav-barista"]
    assert link.get("href") == "#assistant-text", "it leads there without the script too"
    part = text_of("index.html").partition('aria-label="Main"')[2].partition("</nav>")[0]
    assert re.findall(r">(\w+)</(?:a|button)>", part) == ["Barista", "Menu", "Orders"]


def test_what_an_answer_holds_stands_apart_and_the_white_cup_on_a_ground() -> None:
    rules = re.findall(r"^([^@{}\n]+) \{([^}]*)\}", text_of("barista.css"), re.M)
    look = dict(rules)
    # The cards and the labels are lists, right in `.rest`, which gives each of its parts the gap.
    assert "margin: 1rem 0 0" in look[".rest > *"]
    lists = [body for names, body in rules if ".talk ul" in names.split(", ")]
    assert lists and not any("margin" in body for body in lists), "it would win over the gap"
    # The cup is white, as the card is that the greeting stands on.
    greeting = look[".greeting svg"]
    assert "background: var(--tint)" in greeting and "border-radius: 50%" in greeting


def test_the_dots_move_by_the_style_sheet_alone_and_stand_still_for_who_asks() -> None:
    css = text_of("barista.css")
    assert re.search(r"^\.dots span \{[^}]*animation: ", css, re.M)
    assert "@keyframes" in css
    script = text_of("barista.js")
    assert "requestAnimationFrame" not in script and ".animate(" not in script
    # `app.css` ends every animation for a reader who asks for less motion, and no rule of the
    # barista's says otherwise, so the dots are then dots that can be seen.
    assert "!important" not in css
    dot = re.search(r"^\.dots span \{([^}]*)\}", css, re.M)
    assert dot and "opacity" not in dot[1] and "background: var(--action)" in dot[1]


def test_nothing_that_was_typed_to_the_barista_comes_back_with_the_page(shop: Page) -> None:
    # A browser may fill a field again when a page is loaded again, but for one that says so.
    assert shop.by_id()["assistant-text"].get("autocomplete") == "off"


def test_the_page_says_of_the_barista_what_it_is(shop: Page) -> None:
    # Beside the field, so it is in sight whenever something can be typed.
    form = text_of("index.html").partition('id="assistant-form"')[2].partition("</form>")[0]
    about = form.partition('id="assistant-about">')[2].partition("</p>")[0]
    first, _, later = about.partition("<")
    for said in ("AI ", "on this computer", "can be wrong"):
        assert said in first, said
    # That it never pays is said once the talk has begun, when there is something to pay for.
    assert "It never pays." in later and "hidden" in shop.by_id()["assistant-never"]
    assert shop.by_id()["assistant-text"].get("aria-describedby") == "assistant-about"


class _First(HTMLParser):
    """The words of the barista's part that are seen before anything is said. They are counted as
    `test_app_page.py` counts those of the whole first screen (#269)."""

    def __init__(self, part: str) -> None:
        super().__init__()
        self.open: list[bool] = []
        self.words: list[str] = []
        self.feed(part)
        assert not self.open, "each element of the part is closed"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        seen = "hidden" not in given and "unseen" not in str(given.get("class")).split()
        self.open.append(seen and all(self.open))

    def handle_endtag(self, tag: str) -> None:
        self.open.pop()

    def handle_data(self, data: str) -> None:
        if all(self.open):
            self.words += [each for each in data.split() if re.search(r"\w", each)]


def test_the_talk_begins_with_one_question_and_few_words() -> None:
    part = text_of("index.html").partition('<section class="card assistant"')[2]
    part = part.partition(">")[2].partition("</section>")[0]
    # It takes the focus after a login, whose form is gone.
    title = '<h2 id="assistant-title" tabindex="-1">What are you in the mood for?</h2>'
    assert title in part
    block = text_of("barista.js").partition("\nconst EXAMPLES = [\n")[2].partition("\n];\n")[0]
    examples = " ".join(re.findall(r'^  "(.*)",$', block, re.M)).split()
    first = _First(part).words
    assert first[0] == "What" and first[6] == "for?" and "Send" in first
    # Of the 45 words of the first screen, the rest of the page has the others.
    assert len(examples) >= 6 and len(first + examples) <= 28, first + examples


def test_the_barista_s_notes_and_the_registration_share_no_look() -> None:
    # The notes stand on a ground that warns. The box for the consent must not.
    form = text_of("index.html").partition('id="register-form"')[2].partition("</form>")[0]
    of_form = {name for names in re.findall(r'class="([^"]+)"', form) for name in names.split()}
    script = scripts_of("index.html")
    notes = set(re.findall(r'make\("p", "([\w-]+)", (?:words|cut|MARKS\[mark\])\)', script))
    assert "check" in of_form and len(notes) == 2 and "mark" in notes
    assert not notes & of_form
    rules = re.findall(r"^([^@{}\n]+) \{([^}]*)\}", styles_of("index.html"), re.M)
    warning = [names for names, look in rules if "background: var(--wait-ground)" in look]
    warned = {name for names in warning for name in re.findall(r"\.([\w-]+)", names)}
    assert notes <= warned
    assert not warned & of_form
