"""The page's three files, as the application serves them (ticket 5.5, #169, AC4; ADR 0012,
Section 3, The page).

These tests read the files: nothing outside the host is named, no value can become markup, and
every part the criterion names is there. The page's behaviour (what a click sends, what is
shown) is run by `docker/tests/test_app_page_script.py` where the host has Node.js: the image
and this suite have no browser and no JavaScript.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest
from app_fakes import Api

from eoa.app import web
from eoa.model import validate

FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}


def text_of(name: str) -> str:
    return (web.STATIC / name).read_text(encoding="utf-8")


class Page(HTMLParser):
    """The elements of the page, each as its tag and its attributes."""

    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, dict(attrs)))


@pytest.fixture(scope="module")
def page() -> Page:
    parsed = Page()
    parsed.feed(text_of("index.html"))
    return parsed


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


def test_no_other_file_of_the_directory_or_above_it_is_served(api: Api) -> None:
    for path in ("/index.html", "/static/app.js", "/../server.py", "/%2e%2e/server.py", "/app.py"):
        assert api.request("GET", path).status_code == 404, path


def test_the_page_names_nothing_outside_the_host(page: Page) -> None:
    for name in ("index.html", "app.js", "app.css"):
        text = text_of(name)
        assert not re.search(r"(?:https?:)?//[A-Za-z0-9]", text), name
        assert "@import" not in text and "url(" not in text, name
    loaded = [
        attrs.get("src") or attrs.get("href")
        for tag, attrs in page.elements
        if tag in ("script", "link", "img", "iframe")
    ]
    assert sorted(str(each) for each in loaded) == ["/app.css", "/app.js"]


def test_the_page_needs_no_inline_exception_of_the_policy(page: Page) -> None:
    for tag, attrs in page.elements:
        assert tag != "style", "a style element is refused by the policy"
        assert "style" not in attrs
        assert not [name for name in attrs if name.startswith("on")], (tag, attrs)
        if tag == "script":
            assert attrs.get("src") == "/app.js"


def test_the_script_writes_values_as_text_and_never_as_markup() -> None:
    script = text_of("app.js")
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
    ):
        assert forbidden not in script, forbidden


def test_every_part_of_the_page_is_there(page: Page) -> None:
    ids = {attrs["id"] for _, attrs in page.elements if attrs.get("id")}
    for part in (
        "consent-text",
        "register-form",
        "login-form",
        "request-form",
        "proposal",
        "confirm-form",
        "result",
        "compare",
        "ledger",
        "payments",
        "logout",
        "delete-form",
    ):
        assert part in ids, part


def test_every_element_the_script_asks_for_exists_once(page: Page) -> None:
    ids = [attrs["id"] for _, attrs in page.elements if attrs.get("id")]
    assert len(ids) == len(set(ids))
    asked = set(re.findall(r'\$\("([a-z-]+)"\)', text_of("app.js")))
    assert asked, "the script asks for its elements with $"
    assert asked - set(ids) == set()


def test_every_field_has_a_label_and_the_page_says_its_language(page: Page) -> None:
    labelled = {attrs.get("for") for tag, attrs in page.elements if tag == "label"}
    fields = [attrs for tag, attrs in page.elements if tag in ("input", "textarea", "select")]
    assert len(fields) >= 8
    for attrs in fields:
        assert attrs.get("id") in labelled, attrs
    html = next(attrs for tag, attrs in page.elements if tag == "html")
    assert html.get("lang") == "en"
    assert any(attrs.get("aria-live") for _, attrs in page.elements)


def test_the_consent_is_a_box_the_user_ticks_and_it_is_not_ticked(page: Page) -> None:
    (box,) = [attrs for _, attrs in page.elements if attrs.get("id") == "register-consent"]
    assert box.get("type") == "checkbox"
    assert "required" in box and "checked" not in box


def test_the_demonstration_is_off_until_it_is_chosen(page: Page) -> None:
    by_id = {attrs["id"]: attrs for _, attrs in page.elements if attrs.get("id")}
    assert "checked" in by_id["fix-both"] and "checked" not in by_id["fix-none"]
    assert "checked" not in by_id["fault-crash"]


def test_the_request_s_field_holds_what_the_route_takes(page: Page) -> None:
    from eoa.app import proposals

    (field,) = [attrs for _, attrs in page.elements if attrs.get("id") == "request-text"]
    assert field.get("maxlength") == str(proposals.TEXT_MAX)


def test_the_script_does_not_copy_the_refusals_the_server_words() -> None:
    script = text_of("app.js")
    assert not [reason for reason in validate.REASONS.values() if reason in script]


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
        ("on-action", "action"),
        ("bad", "bad-ground"),
        ("good", "good-ground"),
        ("wait", "wait-ground"),
        ("on-bad", "bad"),
        ("on-good", "good"),
    ):
        assert contrast(colours[text], colours[ground]) >= 4.5, (text, ground)
