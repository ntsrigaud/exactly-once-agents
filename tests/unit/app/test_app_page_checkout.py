"""The basket and the order on the shop's page, as its files have them (`checkout.js`,
`checkout.css` and their part of `index.html`; ADR 0013; ADR 0014, Section 7). `test_app_page.py`
has what holds for the whole page, and `docker/tests/page/checkout.js` what the basket and the
order do.
"""

from __future__ import annotations

import re

from app_page import ADR, Page, sentences, text_of


def test_every_code_an_order_is_refused_with_has_a_sentence() -> None:
    section = ADR.read_text(encoding="utf-8").partition("**Table 7,")[2].partition("\n\n- ")[0]
    codes = re.findall(r"^\| \d \| `(\w+)` \|", section, re.M)
    assert len(codes) == 9
    said = {**sentences("app.js", "MESSAGES"), **sentences("shop.js", "ORDER_MESSAGES")}
    # `unknown_option` is the one check that ADR 0014, Section 4, adds.
    others = ("invalid_text", "not_found", "not_confirmable", "busy", "unauthenticated")
    for code in (*codes, "unknown_option", *others):
        assert said.get(code), code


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
