"""The shop's page and the operations page, as the application serves them (tickets 5.5, #169, AC4,
5c.4, #206, 5d.2, #208, 6c.3, #243, and 6c.4, #244; ADR 0013 and ADR 0014, Section 7).

These tests read the files: nothing outside the host is named, no value can become markup, and
every part the criteria name is there, the shop's in words a customer knows. What the pages do
(what a click sends, what is shown) is run by `docker/tests/test_app_page_script.py` where the
host has Node.js: the image and this suite have no browser and no JavaScript.
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from app_fakes import Api

from eoa.app import proposals, timeline, web
from eoa.app.operations import FAULTS, FIXES
from eoa.model import order, wish
from eoa.services import contract
from eoa.shop import catalogue

ADR = Path(__file__).resolve().parents[3] / "docs" / "adr" / "0013-the-shop.md"
# Each page and the scripts of its own, which it loads after `app.js`, in this order.
PAGES = {
    "index.html": ("menu.js", "barista.js", "checkout.js", "shop.js"),
    "operations.html": ("operations.js",),
}
SCRIPTS = ("app.js", *(name for own in PAGES.values() for name in own))
# The style sheets of each page, in the order that the look rests on.
STYLES = {
    "index.html": ("app.css", "menu.css", "barista.css", "checkout.css"),
    "operations.html": ("app.css",),
}
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/operations": ("operations.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/menu.js": ("menu.js", "text/javascript; charset=utf-8"),
    "/barista.js": ("barista.js", "text/javascript; charset=utf-8"),
    "/checkout.js": ("checkout.js", "text/javascript; charset=utf-8"),
    "/shop.js": ("shop.js", "text/javascript; charset=utf-8"),
    "/operations.js": ("operations.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/menu.css": ("menu.css", "text/css; charset=utf-8"),
    "/barista.css": ("barista.css", "text/css; charset=utf-8"),
    "/checkout.css": ("checkout.css", "text/css; charset=utf-8"),
}
# No element takes the focus before those the page begins with.
OWN = ("None", "0", "-1")


def text_of(name: str) -> str:
    return (web.STATIC / name).read_text(encoding="utf-8")


def scripts_of(page: str) -> str:
    """The scripts of a page's own, one after the other."""
    return "\n".join(text_of(name) for name in PAGES[page])


def styles_of(page: str) -> str:
    """The style sheets of a page, one after the other."""
    return "\n".join(text_of(name) for name in STYLES[page])


def sentences(name: str, block: str) -> dict[str, str]:
    """The entries of the object `const <block> = {...};` of a script, each on its own line."""
    body = text_of(name).partition(f"\nconst {block} = {{\n")[2].partition("\n};\n")[0]
    entries = re.findall(r'^  (\w+): "(.*)",$', body, re.M)
    return {key: json.loads(f'"{text}"') for key, text in entries}


class Page(HTMLParser):
    """The elements of a page, each as its tag and its attributes, and the words a user reads."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name
        self.elements: list[tuple[str, dict[str, str | None]]] = []
        self.words: list[str] = []
        self.feed(text_of(name))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, dict(attrs)))

    def handle_data(self, data: str) -> None:
        self.words.append(data)

    def by_id(self) -> dict[str, dict[str, str | None]]:
        return {str(attrs["id"]): attrs for _, attrs in self.elements if attrs.get("id")}

    def text(self) -> str:
        return " ".join(" ".join(self.words).split())


@pytest.fixture(scope="module", params=PAGES)
def page(request: pytest.FixtureRequest) -> Page:
    """Each of the two pages."""
    return Page(request.param)


@pytest.fixture(scope="module")
def shop() -> Page:
    return Page("index.html")


@pytest.fixture(scope="module")
def operations() -> Page:
    return Page("operations.html")


@pytest.mark.parametrize("path", sorted(FILES))
def test_each_file_is_served_to_anyone_with_its_type_and_the_policy(api: Api, path: str) -> None:
    name, kind = FILES[path]
    reply = api.request("GET", path)
    assert reply.status_code == 200
    assert reply.text == text_of(name)
    assert reply.headers["content-type"] == kind
    assert reply.headers["cache-control"] == "no-cache"
    assert reply.headers["content-security-policy"].startswith("default-src 'self';")
    # The guard stands before the page as before every route.
    refused = api.request("GET", path, headers={"Host": "evil.example"})
    assert (refused.status_code, refused.json()) == (400, {"error": "bad_host"})


def test_every_script_and_every_style_that_a_page_names_is_served(api: Api, page: Page) -> None:
    # A file that the page names and no route has would leave a part of the page without its work.
    named = [str(attrs["src"]) for tag, attrs in page.elements if tag == "script"]
    named += [str(attrs["href"]) for tag, attrs in page.elements if tag == "link"]
    assert len(named) == len(set(named)) >= 3
    for path in named:
        reply = api.request("GET", path)
        assert (reply.status_code, reply.text) == (200, text_of(path.removeprefix("/"))), path


def test_no_other_file_of_the_directory_or_above_it_is_served(api: Api) -> None:
    for path in (
        "/index.html",
        "/operations.html",
        "/static/app.js",
        "/../server.py",
        "/%2e%2e/server.py",
        "/app.py",
    ):
        assert api.request("GET", path).status_code == 404, path


def test_the_page_names_nothing_outside_the_host(page: Page) -> None:
    for name in (page.name, *SCRIPTS, *STYLES["index.html"]):
        text = text_of(name)
        assert not re.search(r"(?:https?:)?//[A-Za-z0-9]", text), name
        assert "@import" not in text and "url(" not in text, name
    loaded = [
        attrs.get("src") or attrs.get("href")
        for tag, attrs in page.elements
        if tag in ("script", "link", "img", "iframe")
    ]
    # In this order: the page's own scripts use what `app.js` declares, and `defer` keeps the order.
    assert loaded == [f"/{name}" for name in (*STYLES[page.name], "app.js", *PAGES[page.name])]
    links = [str(attrs.get("href")) for tag, attrs in page.elements if tag == "a"]
    assert all(each.startswith("#") or each.partition("#")[0] in FILES for each in links), links


def test_each_page_links_to_the_other_in_a_tab_of_its_own(shop: Page, operations: Page) -> None:
    # A basket lives in the shop's page only: a link that left the page would lose it. With a
    # name for the tab and `#top`, a page that is open already is shown again as it is.
    for here, there, name in (
        (shop, "/operations#top", "eoa-operations"),
        (operations, "/#top", "eoa-shop"),
    ):
        links = [attrs for tag, attrs in here.elements if tag == "a"]
        across = [attrs for attrs in links if not str(attrs.get("href")).startswith("#")]
        assert across, here.name
        for attrs in across:
            assert (attrs.get("href"), attrs.get("target")) == (there, name)
        assert "opens in another tab" in here.text()
    assert 'window.name = "eoa-shop";' in text_of("shop.js")
    assert 'window.name = "eoa-operations";' in text_of("operations.js")


def test_the_page_needs_no_inline_exception_of_the_policy(page: Page) -> None:
    for tag, attrs in page.elements:
        assert tag != "style", "a style element is refused by the policy"
        assert "style" not in attrs
        assert not [name for name in attrs if name.startswith("on")], (tag, attrs)
        if tag == "script":
            assert attrs.get("src") in ("/app.js", *(f"/{name}" for name in PAGES[page.name]))
            assert "defer" in attrs


@pytest.mark.parametrize("name", SCRIPTS)
def test_the_script_writes_values_as_text_and_never_as_markup(name: str) -> None:
    script = text_of(name)
    assert "textContent" in script
    for forbidden in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "DOMParser",
        "createContextualFragment",
        "srcdoc",
        "eval(",
        "Function(",
        "javascript:",
        "setAttribute",
        "localStorage",
        "sessionStorage",
        "document.cookie",
        "console.",
        ".style",
    ):
        assert forbidden not in script, forbidden


@pytest.mark.parametrize("name", SCRIPTS)
def test_the_script_takes_no_name_of_the_browser_s_window(name: str) -> None:
    # A function of a classic script becomes the window's own: `scrollTo` here would be called by
    # `window.scrollTo(0, 0)`. The harness has no such window, so it cannot tell.
    declared = set(re.findall(r"^(?:async )?function (\w+)", text_of(name), re.M))
    used = set(re.findall(r"\bwindow\.(\w+)", "".join(text_of(each) for each in SCRIPTS)))
    built_in = {"scroll", "scrollBy", "focus", "blur", "stop", "open", "close", "find", "print"}
    assert declared and "scrollTo" in used
    assert not declared & (used | built_in)


def test_every_part_of_the_page_is_there(shop: Page) -> None:
    ids = shop.by_id()
    for part in (
        "consent-text",
        "register-form",
        "login-form",
        "products",
        "assistant-form",
        "assistant-examples",
        "assistant-talk",
        "assistant-stop",
        "basket-lines",
        "basket-total",
        "recipient",
        "order",
        "confirm-form",
        "result",
        "orders",
        "statement",
        "logout",
        "delete-form",
    ):
        assert part in ids, part


def test_every_element_the_scripts_ask_for_exists_once(page: Page) -> None:
    ids = [attrs["id"] for _, attrs in page.elements if attrs.get("id")]
    assert len(ids) == len(set(ids))
    for name in ("app.js", *PAGES[page.name]):
        asked = set(re.findall(r'\$\("([a-z-]+)"\)', text_of(name)))
        assert asked, "the script asks for its elements with $"
        assert asked - set(ids) == set(), name


def test_every_field_has_a_label_and_the_page_says_its_language(page: Page) -> None:
    labelled = {attrs.get("for") for tag, attrs in page.elements if tag == "label"}
    fields = [attrs for tag, attrs in page.elements if tag in ("input", "textarea", "select")]
    assert len(fields) >= 8
    for attrs in fields:
        assert attrs.get("id") in labelled, attrs
    html = next(attrs for tag, attrs in page.elements if tag == "html")
    assert html.get("lang") == "en"


def test_what_changes_is_announced_and_what_appears_can_take_the_focus(shop: Page) -> None:
    by_id = shop.by_id()
    for name in ("basket-status", "basket-region", "assistant-status", "assistant-said"):
        assert by_id[name].get("role") == "status", name
        # A region that is hidden when its text changes is not read out.
        assert "hidden" not in by_id[name], name
    # The barista's clock is a timer, which is not read out at each second, and the talk itself is
    # no live region: `assistant-said` says each answer once.
    assert by_id["assistant-clock"].get("role") == "timer"
    region = by_id["assistant-talk-region"]
    assert (region.get("role"), region.get("tabindex")) == ("region", "0"), "it can be scrolled"
    assert region.get("aria-label")
    part = text_of("index.html").partition('id="assistant-talk-region"')[2].partition("</div>")[0]
    assert "aria-live" not in part and "status" not in part
    assert by_id["message"].get("role") == "alert"
    for name in ("outcome", "result-steps"):
        assert by_id[name].get("aria-live") == "polite", name
    for name in ("products-title", "basket-title", "order-title", "result-title", "orders-title"):
        assert by_id[name].get("tabindex") == "-1", name


def test_the_deletion_says_beforehand_when_it_is_possible(shop: Page) -> None:
    part = text_of("index.html").partition('id="delete-title"')[2]
    before = part.partition('id="delete-form"')[0]
    assert "about a minute after its last payment has ended" in before
    # The refusal, and what is said of a read that a changed session has spoilt.
    said = sentences("app.js", "MESSAGES")
    assert "is still running" in said["run_in_flight"]
    assert "Nothing was" not in said["session_changed"]
    region = shop.by_id()["deleted-region"]
    assert region.get("role") == "status"
    assert "hidden" not in region


def test_the_consent_is_a_box_the_user_ticks_and_it_is_not_ticked(shop: Page) -> None:
    box = shop.by_id()["register-consent"]
    assert box.get("type") == "checkbox"
    assert "required" in box and "checked" not in box


def test_the_operations_page_offers_the_fix_and_each_failure_with_what_it_does(
    operations: Page,
) -> None:
    by_id = operations.by_id()
    offered = {
        (attrs["name"], attrs["value"]): attrs
        for tag, attrs in operations.elements
        if tag == "input" and attrs.get("type") == "radio"
    }
    # Every value the settings can have (`eoa.app.operations`), and no other.
    settings = {("fix", each) for each in FIXES} | {("next_fault", each) for each in FAULTS}
    assert set(offered) == settings
    for attrs in offered.values():
        assert "checked" not in attrs, "nothing is shown as chosen before the settings are read"
        about = str(attrs.get("aria-describedby"))
        told = text_of("operations.html").partition(f'id="{about}">')[2].partition("<")[0]
        assert about in by_id
        assert told.endswith("."), told
        assert told.count(".") == 1, "one sentence"
    # How long each choice counts stands beside it.
    text = operations.text()
    assert "This stays as chosen for every later order" in text
    assert "This is for one order only" in text
    assert by_id["next-order"].get("role") == "status"


def test_the_operations_page_says_in_plain_words_what_it_is_and_how_the_fix_works(
    operations: Page,
) -> None:
    text = operations.text()
    assert "Your orders, as the shop's operator sees them." in text
    assert "1. Choose what happens to the next order" in text
    for awkward in ("next order meets", "side of who"):
        assert awkward not in text
    # Both halves of the fix (ADR 0007): the agent's own record and its check, and the service.
    html = text_of("operations.html")
    how = html.partition('id="fix-how">')[2].partition("<")[0]
    assert how.startswith("How the fix works: ")
    assert "the agent writes down each payment before it makes it" in how
    assert "the payment service" in how
    assert how.endswith(".") and how.count(".") == 1, "one sentence"
    pair = html.partition('id="pair-title"')[2]
    assert "order the same products" in pair.partition('id="pair-missing"')[0]


def test_the_operations_page_has_the_orders_one_story_and_two_side_by_side(
    operations: Page,
) -> None:
    by_id = operations.by_id()
    for part in ("orders", "compared", "story", "pair", "story-off", "story-on", "read-again"):
        assert part in by_id, part
    said = ("compared-text", "difference", "reading", "story-status", "newer-order", "newer-pair")
    for name in said:
        assert by_id[name].get("role") == "status", name
        assert "hidden" not in by_id[name], name
    # Each button that shows what is newer goes away once it is used, and the focus to its title.
    for name in ("show-newer", "show-newer-pair"):
        assert "hidden" in by_id[name], name
    for name in ("story-title", "pair-title"):
        assert by_id[name].get("tabindex") == "-1", name
    # The words that name a choice, or send the user to it, are those it has on the page.
    script = text_of("operations.js")
    for tag, attrs in operations.elements:
        if tag == "input" and attrs.get("name") in ("fix", "next_fault"):
            label = text_of("operations.html").partition(f'<label for="{attrs["id"]}">')[2]
            words = label.partition("</label>")[0]
            assert f'"{words}"' in script, words


def test_a_user_of_the_operations_page_can_log_in_and_is_led_to_the_shop_for_an_account(
    operations: Page,
) -> None:
    by_id = operations.by_id()
    assert "hidden" in by_id["signed-in"]
    assert "login-form" in by_id
    assert "create one in the shop" in operations.text()


def test_the_customer_reads_nothing_of_how_the_shop_is_built(shop: Page) -> None:
    names = r"\b(?:fix|fault|crash\w*|keys?|agents?|ledger|runs?|proposals?|model)\b"
    built = re.compile(names, re.IGNORECASE)
    # The one other use of such a word: what ADR 0014, Section 7, has the page say of the AI.
    assert not built.findall(shop.text().replace("an AI that runs on this computer.", ""))
    assert not {"fix", "fault", "next_fault"} & {attrs.get("name") for _, attrs in shop.elements}
    said = {**sentences("app.js", "MESSAGES"), **sentences("shop.js", "ORDER_MESSAGES")}
    for code, sentence in said.items():
        assert not built.findall(sentence), code


def test_the_fields_hold_what_the_routes_take(shop: Page) -> None:
    by_id = shop.by_id()
    assert by_id["assistant-text"].get("maxlength") == str(proposals.TEXT_MAX)
    assert by_id["recipient"].get("maxlength") == str(contract.RECIPIENT_MAX_CHARS)
    assert by_id["recipient"].get("type") == "email"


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


def test_the_limits_before_the_catalogue_is_read_are_the_catalogues() -> None:
    script = text_of("menu.js")
    assert f"mostLines: {catalogue.LINES_MAX}," in script
    assert f"mostOfOne: {catalogue.QUANTITY_MAX}," in script


def test_every_code_an_order_is_refused_with_has_a_sentence() -> None:
    section = ADR.read_text(encoding="utf-8").partition("**Table 7,")[2].partition("\n\n- ")[0]
    codes = re.findall(r"^\| \d \| `(\w+)` \|", section, re.M)
    assert len(codes) == 9
    said = {**sentences("app.js", "MESSAGES"), **sentences("shop.js", "ORDER_MESSAGES")}
    # `unknown_option` is the one check that ADR 0014, Section 4, adds.
    others = ("invalid_text", "not_found", "not_confirmable", "busy", "unauthenticated")
    for code in (*codes, "unknown_option", *others):
        assert said.get(code), code


def test_the_scripts_do_not_copy_the_refusals_the_server_words() -> None:
    for name in SCRIPTS:
        script = text_of(name)
        worded = (*order.REASONS.values(), *timeline.TEXTS.values(), *timeline.NOTES.values())
        assert not [each for each in worded if each in script], name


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


def contrast(first: str, second: str) -> float:
    """The contrast ratio of two colours, by WCAG 2's formula."""

    def light(colour: str) -> float:
        parts = [int(colour[at : at + 2], 16) / 255 for at in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    high, low = sorted((light(first), light(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_each_product_of_the_menu_has_a_drawing_in_the_page(shop: Page) -> None:
    # The drawings are part of the page: a script copies them, and nothing is loaded for them.
    drawings = {name.removeprefix("art-") for name in shop.by_id() if name.startswith("art-")}
    assert drawings == {*catalogue.MENU, "any"}, "one for each, and one for what has none"
    assert [tag for tag, attrs in shop.elements if str(attrs.get("id")).startswith("art-")] == [
        "template"
    ] * len(drawings)
    pictures = [attrs for tag, attrs in shop.elements if tag == "svg"]
    shapes = [attrs for attrs in pictures if "hidden" in attrs]
    assert len(pictures) - len(shapes) == len(drawings)
    for attrs in pictures:
        assert attrs.get("aria-hidden") == "true", "the name beside it says what it is"
    used = {str(attrs.get("href")) for tag, attrs in shop.elements if tag == "use"}
    assert used and all(each.startswith("#") and each[1:] in shop.by_id() for each in used)


def test_the_menu_can_be_narrowed_and_says_how_much_of_it_is_shown(shop: Page) -> None:
    by_id = shop.by_id()
    for part in ("filter-groups", "filter-facts", "products-count", "nothing-fits", "show-all"):
        assert part in by_id, part
    assert by_id["products-count"].get("role") == "status"
    # The groups and the words of the facts are the server's (ADR 0014, Section 4).
    # `strong` is also the name of an element, which the script makes.
    script = scripts_of("index.html").replace('make("strong"', "")
    for words in catalogue.FACTS.values():
        assert not [each for each in words.values() if each and f'"{each}"' in script]


def test_the_basket_and_the_last_change_are_in_reach_on_every_part_of_the_page(shop: Page) -> None:
    header = text_of("index.html").partition("<header")[2].partition("</header>")[0]
    assert 'id="basket-link"' in header and 'id="undo"' in header
    assert "hidden" in shop.by_id()["undo"], "nothing can be undone yet"
    css = text_of("app.css")
    # On a wide window the header stays in sight, and on a narrow one the basket's bar does.
    assert re.search(r"\.top \{[^}]*position: sticky", css)
    assert re.search(r"\.bar \{[^}]*position: fixed", css)
    # What stands below or behind them can still be brought into sight with the keyboard.
    assert "scroll-padding" in css


def test_the_choice_of_a_milk_is_a_dialog_with_a_name(shop: Page) -> None:
    by_id = shop.by_id()
    assert ("dialog", by_id["choice"]) in shop.elements
    assert by_id["choice"].get("aria-labelledby") == "choice-title"
    assert "open" not in by_id["choice"]


def test_both_pages_are_the_cafe_s(shop: Page, operations: Page) -> None:
    for each in (shop, operations):
        assert "Exactly-Once Café" in each.text(), each.name
        assert "Exactly-Once Coffee" not in each.text(), each.name
        assert ("header", {"class": "top"}) in each.elements
        view = [attrs for tag, attrs in each.elements if attrs.get("name") == "viewport"]
        assert view[0].get("content") == "width=device-width, initial-scale=1", "it can be zoomed"
        assert [tag for tag, _ in each.elements].count("h1") == 1
        assert not [attrs for _, attrs in each.elements if str(attrs.get("tabindex")) not in OWN]


def test_the_shop_does_not_say_that_a_drink_is_made(shop: Page) -> None:
    # Nobody makes one: ADR 0014, Section 7.
    said = re.compile(r"\b(?:being made|made to order|at the counter|collect|pick up)\b", re.I)
    assert not said.search(shop.text())
    # What the scripts say, without their comments.
    script = re.sub(r"^\s*//.*$", "", scripts_of("index.html"), flags=re.M)
    assert not said.search(script.replace("payments are being made", ""))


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


def test_a_sign_with_no_words_is_also_there_for_a_browser_that_does_not_know_them() -> None:
    # A browser that does not know `content: "x" / ""` passes over the whole declaration.
    css = styles_of("index.html")
    silent = re.findall(r'content: ("[^"]*") / "";', css)
    assert len(silent) == 2
    for sign in silent:
        assert f'content: {sign}; content: {sign} / "";' in css, sign


def test_what_moves_stands_still_for_a_reader_who_asks_for_it() -> None:
    css = text_of("app.css")
    still = css.partition("@media (prefers-reduced-motion: reduce) {")[2].partition("\n}\n")[0]
    for each in ("animation: none", "transition: none", "scroll-behavior: auto"):
        assert f"{each} !important" in still, each


def test_the_focus_is_visible_everywhere() -> None:
    css = styles_of("index.html")
    colours = dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6});", css))
    assert ":focus-visible { outline: 3px solid var(--focus); outline-offset: 2px; }" in css
    assert not re.search(r"outline: (?:none|0)", css)
    for ground in ("paper", "card", "tint", "wait-ground", "good-ground", "bad-ground"):
        assert contrast(colours["focus"], colours[ground]) >= 3, ground
    # And the edge of what can be pressed or typed in, against what it stands on.
    for ground in ("paper", "card"):
        assert contrast(colours["edge"], colours[ground]) >= 3, ground


def test_the_text_colours_are_readable_on_their_grounds() -> None:
    colours = dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6});", styles_of("index.html")))
    for text, ground in (
        ("ink", "paper"),
        ("ink", "card"),
        ("ink", "tint"),
        ("quiet", "paper"),
        ("quiet", "card"),
        ("on-top", "top"),
        ("action", "paper"),
        ("action", "tint"),
        ("action", "card"),
        ("on-action", "action"),
        ("on-action", "action-dark"),
        ("bad", "card"),
        ("bad", "bad-ground"),
        ("good", "good-ground"),
        ("wait", "wait-ground"),
        ("on-bad", "bad"),
        ("on-good", "good"),
    ):
        assert contrast(colours[text], colours[ground]) >= 4.5, (text, ground)
