"""The shop's page, as the application serves it (tickets 5.5, #169, AC4, and 5c.4, #206; ADR 0013).

These tests read the files: nothing outside the host is named, no value can become markup, and
every part the criteria name is there, in words a customer knows. The page's behaviour (what a
click sends, what is shown) is run by `docker/tests/test_app_page_script.py` where the host has
Node.js: the image and this suite have no browser and no JavaScript.
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from app_fakes import Api

from eoa.app import proposals, web
from eoa.model import order
from eoa.services import contract
from eoa.shop import catalogue

ADR = Path(__file__).resolve().parents[3] / "docs" / "adr" / "0013-the-shop.md"
SCRIPTS = ("app.js", "shop.js")
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/shop.js": ("shop.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}
# `web.PAGE` names the page's files, and follows once #205 is merged. Strict: this fails as soon
# as the file is served, so the mark cannot stay.
NOT_SERVED_YET = pytest.mark.xfail(strict=True, reason="web.PAGE gets /shop.js after #205")
SERVED = [
    pytest.param(path, marks=NOT_SERVED_YET if path == "/shop.js" else ()) for path in sorted(FILES)
]


def text_of(name: str) -> str:
    return (web.STATIC / name).read_text(encoding="utf-8")


def sentences(name: str, block: str) -> dict[str, str]:
    """The entries of the object `const <block> = {...};` of a script, each on its own line."""
    body = text_of(name).partition(f"\nconst {block} = {{\n")[2].partition("\n};\n")[0]
    entries = re.findall(r'^  (\w+): "(.*)",$', body, re.M)
    return {key: json.loads(f'"{text}"') for key, text in entries}


class Page(HTMLParser):
    """The elements of the page, each as its tag and its attributes, and the words a customer
    reads: those outside the demonstration's own controls."""

    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, dict[str, str | None]]] = []
        self.words: list[str] = []
        self.aside = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, dict(attrs)))
        self.aside = self.aside or dict(attrs).get("id") == "demonstration"

    def handle_endtag(self, tag: str) -> None:
        self.aside = self.aside and tag != "details"

    def handle_data(self, data: str) -> None:
        if not self.aside:
            self.words.append(data)


@pytest.fixture(scope="module")
def page() -> Page:
    parsed = Page()
    parsed.feed(text_of("index.html"))
    return parsed


@pytest.mark.parametrize("path", SERVED)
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


def test_no_other_file_of_the_directory_or_above_it_is_served(api: Api) -> None:
    for path in ("/index.html", "/static/app.js", "/../server.py", "/%2e%2e/server.py", "/app.py"):
        assert api.request("GET", path).status_code == 404, path


def test_the_page_names_nothing_outside_the_host(page: Page) -> None:
    for name in ("index.html", *SCRIPTS, "app.css"):
        text = text_of(name)
        assert not re.search(r"(?:https?:)?//[A-Za-z0-9]", text), name
        assert "@import" not in text and "url(" not in text, name
    loaded = [
        attrs.get("src") or attrs.get("href")
        for tag, attrs in page.elements
        if tag in ("script", "link", "img", "iframe")
    ]
    # In this order: `shop.js` uses what `app.js` declares, and `defer` keeps the order.
    assert loaded == ["/app.css", "/app.js", "/shop.js"]
    links = [attrs.get("href") for tag, attrs in page.elements if tag == "a"]
    assert all(str(each).startswith("#") for each in links), links


def test_the_page_needs_no_inline_exception_of_the_policy(page: Page) -> None:
    for tag, attrs in page.elements:
        assert tag != "style", "a style element is refused by the policy"
        assert "style" not in attrs
        assert not [name for name in attrs if name.startswith("on")], (tag, attrs)
        if tag == "script":
            assert attrs.get("src") in ("/app.js", "/shop.js")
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


def test_every_part_of_the_page_is_there(page: Page) -> None:
    ids = {attrs["id"] for _, attrs in page.elements if attrs.get("id")}
    for part in (
        "consent-text",
        "register-form",
        "login-form",
        "products",
        "assistant-form",
        "example-text",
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
    for name in SCRIPTS:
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


def test_what_changes_is_announced_and_what_appears_can_take_the_focus(page: Page) -> None:
    by_id = {attrs["id"]: attrs for _, attrs in page.elements if attrs.get("id")}
    for name in ("basket-status", "assistant-status", "assistant-region"):
        assert by_id[name].get("role") == "status", name
        # A region that is hidden when its text changes is not read out.
        assert "hidden" not in by_id[name], name
    assert by_id["message"].get("role") == "alert"
    assert by_id["outcome"].get("aria-live") == "polite"
    for name in ("basket-title", "order-title", "result-title"):
        assert by_id[name].get("tabindex") == "-1", name


def test_the_consent_is_a_box_the_user_ticks_and_it_is_not_ticked(page: Page) -> None:
    (box,) = [attrs for _, attrs in page.elements if attrs.get("id") == "register-consent"]
    assert box.get("type") == "checkbox"
    assert "required" in box and "checked" not in box


def test_the_demonstration_is_closed_and_off_until_it_is_chosen(page: Page) -> None:
    by_id = {attrs["id"]: attrs for _, attrs in page.elements if attrs.get("id")}
    assert "open" not in by_id["demonstration"]
    assert "checked" in by_id["fix-both"] and "checked" not in by_id["fix-none"]
    assert "checked" not in by_id["fault-crash"]


def test_the_customer_reads_nothing_of_how_the_shop_is_built(page: Page) -> None:
    names = r"\b(?:fix|fault|crash\w*|keys?|agents?|ledger|runs?|proposals?|model)\b"
    built = re.compile(names, re.IGNORECASE)
    assert not built.findall(" ".join(page.words))
    said = {**sentences("app.js", "MESSAGES"), **sentences("shop.js", "ORDER_MESSAGES")}
    for code, sentence in said.items():
        assert not built.findall(sentence), code


def test_the_fields_hold_what_the_routes_take(page: Page) -> None:
    by_id = {attrs["id"]: attrs for _, attrs in page.elements if attrs.get("id")}
    assert by_id["assistant-text"].get("maxlength") == str(proposals.TEXT_MAX)
    assert by_id["recipient"].get("maxlength") == str(contract.RECIPIENT_MAX_CHARS)
    assert by_id["recipient"].get("type") == "email"


def test_the_marks_are_the_assistants_word_for_word() -> None:
    # The reply carries the codes alone, and the page says each in the words of `MARKS`.
    assert sentences("shop.js", "MARKS") == order.MARKS


def test_the_limits_before_the_catalogue_is_read_are_the_catalogues() -> None:
    script = text_of("shop.js")
    assert f"mostLines: {catalogue.LINES_MAX}," in script
    assert f"mostOfOne: {catalogue.QUANTITY_MAX}," in script


def test_every_code_an_order_is_refused_with_has_a_sentence() -> None:
    section = ADR.read_text(encoding="utf-8").partition("**Table 7,")[2].partition("\n\n- ")[0]
    codes = re.findall(r"^\| \d \| `(\w+)` \|", section, re.M)
    assert len(codes) == 9
    said = {**sentences("app.js", "MESSAGES"), **sentences("shop.js", "ORDER_MESSAGES")}
    for code in (*codes, "invalid_text", "not_found", "not_confirmable", "busy", "unauthenticated"):
        assert said.get(code), code


def test_the_scripts_do_not_copy_the_refusals_the_server_words() -> None:
    for name in SCRIPTS:
        script = text_of(name)
        assert not [reason for reason in order.REASONS.values() if reason in script], name


def test_the_example_is_an_order_without_a_mark() -> None:
    (example,) = re.findall(r'^const EXAMPLE = "(.*)";$', text_of("shop.js"), re.M)
    arguments = {"lines": [{"id": "dark", "qty": 2}, {"id": "mug", "qty": 1}]}
    call = {"function": {"name": "fill_basket", "arguments": json.dumps(arguments)}}
    decided = order.decide(example, {"choices": [{"message": {"tool_calls": [call]}}]})
    assert isinstance(decided, order.Basket)
    assert not decided.marked


def contrast(first: str, second: str) -> float:
    """The contrast ratio of two colours, by WCAG 2's formula."""

    def light(colour: str) -> float:
        parts = [int(colour[at : at + 2], 16) / 255 for at in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    high, low = sorted((light(first), light(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_the_text_colours_are_readable_on_their_grounds() -> None:
    colours = dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6});", text_of("app.css")))
    for text, ground in (
        ("ink", "paper"),
        ("ink", "card"),
        ("quiet", "paper"),
        ("quiet", "card"),
        ("on-top", "top"),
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
