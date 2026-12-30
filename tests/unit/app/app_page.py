"""What the tests of the pages share: the files of each page, and what is read from them.

`conftest.py` has the pages as fixtures: `shop`, `operations`, and `page` for each of the two."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

from eoa.app import web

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
