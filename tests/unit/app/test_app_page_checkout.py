"""The basket, its payment and the orders on the shop's page, as its files have them (`checkout.js`,
`checkout.css` and their part of `index.html`; tickets 6c.3, #243, 6d.3, #271, and 6g.1, #305; ADR
0013; ADR 0014, Section 7). `test_app_page.py` has what holds for the whole page, and
`docker/tests/page/checkout.js` what the two sheets do.
"""

from __future__ import annotations

import re

from app_page import ADR, Page, sentences, text_of


def sheet(name: str) -> str:
    """The dialog with this id, as the page has it."""
    return text_of("index.html").partition(f'id="{name}"')[2].partition("</dialog>")[0]


def test_every_code_an_order_is_refused_with_has_a_sentence() -> None:
    section = ADR.read_text(encoding="utf-8").partition("**Table 7,")[2].partition("\n\n- ")[0]
    codes = re.findall(r"^\| \d \| `(\w+)` \|", section, re.M)
    assert len(codes) == 9
    said = {**sentences("app.js", "MESSAGES"), **sentences("shop.js", "ORDER_MESSAGES")}
    # `unknown_option` is the one check that ADR 0014, Section 4, adds.
    others = ("invalid_text", "not_found", "not_confirmable", "busy", "unauthenticated")
    for code in (*codes, "unknown_option", *others):
        assert said.get(code), code


def test_what_is_said_of_a_refused_payment_has_at_most_two_sentences() -> None:
    said = sentences("shop.js", "ORDER_MESSAGES")
    for code in ("busy", "not_confirmable", "order_unanswered", "consent_required"):
        assert len(re.findall(r"\.(?: |$)", said[code])) <= 2, code
    # The account's deletion is in the sheet of the orders, and no longer below the shop.
    assert "under Orders" in said["consent_required"]
    assert "Nothing was charged" in said["order_unanswered"]


def test_the_basket_and_the_last_change_are_in_reach_on_every_part_of_the_page(shop: Page) -> None:
    header = text_of("index.html").partition("<header")[2].partition("</header>")[0]
    for name in ("basket-link", "orders-link", "undo"):
        assert f'<button type="button" class="{shop.by_id()[name]["class"]}" id="{name}"' in header
    assert "hidden" in shop.by_id()["undo"], "nothing can be undone yet"
    css = text_of("app.css")
    # On a wide window the header stays in sight, and on a narrow one the basket's bar does.
    assert re.search(r"\.top \{[^}]*position: sticky", css)
    assert re.search(r"\.bar \{[^}]*position: fixed", css)
    # What stands below or behind them can still be brought into sight with the keyboard.
    assert "scroll-padding" in css


def test_the_basket_its_payment_and_the_result_are_in_one_sheet() -> None:
    held = sheet("basket")
    for name in ("basket-lines", "recipient", "order-button", "paying-text", "order", "outcome"):
        assert f'id="{name}"' in held, name
    # Beside each button that pays, and nothing is charged for real.
    for form in ("order-form", "confirm-form"):
        after = held.partition(f'id="{form}"')[2].partition("</form>")[0].partition("Pay</button>")
        assert after[2].strip().startswith('<p class="hint demo">Demo shop: no real card'), form
    # What is known of an earlier payment stands just above the button that pays the next one.
    earlier = held.partition('id="order-earlier"')[2].partition('id="confirm-button"')[0]
    assert '<p id="order-earlier-text" role="status"></p>' in earlier
    assert 'id="order-earlier-orders">See my orders</button>' in earlier
    assert "</section>" not in earlier and "<table>" not in earlier
    # The steps are one press away, and so is the operations page after a second charge.
    steps = held.partition('<details id="result-more">')[2].partition("</details>")[0]
    assert "<summary>" in steps and 'id="result-steps"' in steps
    assert 'id="result-why" href="/operations#top" target="eoa-operations" hidden' in held


def test_the_orders_the_statement_and_the_end_of_the_account_are_in_the_other_sheet() -> None:
    held = sheet("orders-sheet")
    names = ("orders", "statement", "statement-double", "logout", "delete-form", "delete-password")
    places = [held.find(f'id="{name}"') for name in names]
    assert -1 not in places
    assert 'id="logout"' not in text_of("index.html").partition("</header>")[0]
    assert held.count("Delete my account") == 2, "the words to open it, and the button"
    red = text_of("checkout.css")
    assert "tr.bad td { color: var(--bad); font-weight: 600; }" in red


def test_log_out_stands_beside_the_name_at_the_end_of_the_page_too() -> None:
    foot = text_of("index.html").partition('<footer class="foot">')[2].partition("</footer>")[0]
    after = foot.partition('id="who-name"')[2]
    assert after.index('id="logout-here">Log out</button>') < after.index("Operations")


def test_the_fields_of_a_line_stand_at_one_height() -> None:
    # `menu.css` has a margin for every `.milk`, and the select of a line's milk has that class too.
    assert re.search(r"^\.milk \{ margin: ", text_of("menu.css"), re.M)
    assert re.search(r"^\.line-do select \{ margin: 0;", text_of("checkout.css"), re.M)


def test_what_a_sheet_shows_by_itself_is_said_to_a_screen_reader_alone(shop: Page) -> None:
    # "Dark Roast: 3 in your basket. Total $43.50." is what the line and the total show already.
    assert "told-now" in str(shop.by_id()["basket-status"].get("class"))
    css = text_of("checkout.css")
    assert re.search(r"^\.notices \.told-now \{[^}]*clip-path: inset\(50%\)", css, re.M)
    assert css.count(".told-now") == 1


def test_what_was_refused_is_asked_about_with_one_sentence_and_its_two_answers() -> None:
    notices = text_of("index.html").partition('id="notices"')[2].partition("<main>")[0]
    asked = notices.partition('id="left-out" hidden>')[2].partition("</div>")[0]
    assert '<p id="left-out-text"></p>' in asked
    # "Keep it?" is answered with either (#295).
    assert re.findall(r"<button [^>]*>([^<]*)</button>", asked) == ["Take it out", "Keep it"]


def test_what_is_new_can_be_named_and_pressed_and_wraps_in_a_narrow_window(shop: Page) -> None:
    # The two answers say to a screen reader what they are about, on the page and at a line (#295).
    for name in ("left-out-away", "left-out-keep"):
        attrs = shop.by_id()[name]
        assert (attrs.get("type"), attrs.get("aria-describedby")) == ("button", "left-out-text")
    assert 'make("span", "", "Keep it"), unseen(name))' in text_of("checkout.js")
    assert 'chip("Keep it", ' in text_of("barista.js")
    # Large enough for a finger, and beside each other only where there is room.
    assert re.search(r"^\.marks button \{ min-height: 2\.75rem;", text_of("checkout.css"), re.M)
    barista = text_of("barista.css")
    assert re.search(r"^\.check-row \{ display: flex; flex-wrap: wrap;", barista, re.M)
    assert re.search(r"^\.check-row button \{ min-height: 2\.75rem;", barista, re.M)
    for css in (text_of("app.css"), text_of("checkout.css")):
        for rule in re.findall(r"^[^{}\n]*\.(?:notices?|marks?|past)\b[^{}]*\{[^}]*\}", css, re.M):
            assert "nowrap" not in rule and not re.search(r"[^-]width: \d{3}", rule), rule


def test_each_sheet_is_a_dialog_with_a_name_that_fills_a_narrow_window(shop: Page) -> None:
    by_id = shop.by_id()
    for name in ("basket", "orders-sheet"):
        attrs = by_id[name]
        assert ("dialog", attrs) in shop.elements
        assert attrs.get("class") == "sheet"
        assert attrs.get("aria-label") or attrs.get("aria-labelledby") in by_id
        assert "open" not in attrs
        assert re.search(r'<button type="button" [^>]*id="\w+-close">Close</button>', sheet(name))
    look = text_of("checkout.css").partition("\n.sheet {")[2].partition("}")[0]
    # 28rem are 448 px, so a window of 360 px is filled, from its top to its bottom.
    assert "width: min(28rem, 100%)" in look and "height: 100dvh" in look
    for limit in ("max-width: none", "max-height: none"):
        assert limit in look, "a browser keeps a dialog away from the window's edges"


def test_the_page_behind_a_sheet_keeps_its_place_and_its_width(shop: Page) -> None:
    css = text_of("checkout.css")
    # The shop always has its scroll bar, so the room that is kept for it is as wide as it was.
    bar = "html:has(#signed-in:not([hidden])) { overflow-y: scroll; }"
    opened = "\nhtml:has(#signed-in:not([hidden]) .sheet[open]) {"
    assert bar in css
    look = css.partition(opened)[2].partition("}")[0]
    assert css.index(bar) < css.index(opened)
    # That room has the colour of the sheet beside it, and is no stripe at the window's edge.
    for rule in ("overflow: hidden;", "scrollbar-gutter: stable;", "background: var(--card);"):
        assert rule in look, rule
    body = text_of("app.css").partition("\nbody {")[2].partition("}")[0]
    assert "background: var(--paper);" in body, "the page keeps its own colour"
    html = text_of("index.html").partition('<div id="signed-in"')[2]
    assert all(f'<dialog class="sheet" id="{name}"' in html for name in ("basket", "orders-sheet"))
    # The operations page has no sheet and scrolls as before.
    assert "overflow-y: scroll" not in text_of("app.css") and "[open]" not in text_of("app.css")


def test_the_lines_of_the_basket_scroll_by_themselves_where_there_is_room_for_it() -> None:
    whole, _, high = text_of("checkout.css").partition("\n@media (min-height: 34rem) {")
    high = high.partition("\n}\n")[0]
    # In a lower window, also that of a browser with a zoom of 200%, all of the sheet scrolls.
    assert "overflow: hidden auto" in whole.partition("\n.sheet {")[2].partition("}")[0]
    assert "#basket-lines" not in whole
    # Above it only the lines give way, and no further than one of them: then the sheet scrolls too.
    assert "#basket[open] { display: flex; flex-direction: column; }" in high
    assert "#basket > *, #basket-face > * { flex: none; }" in high
    # `relative`, or the texts for a screen reader alone, which are `absolute`, lengthen the sheet.
    scrolls = r"#basket-lines \{ position: relative; flex: 0 1 auto;[^}]*overflow: hidden auto;"
    assert re.search(scrolls, high)
    assert re.search(r"#basket-lines:not\(:empty\) \{ min-height: 8\.\d+rem;", high)
    # And in a low window what takes the focus does not stand below the notices, of up to 60vh.
    assert "max-height: 60vh" in whole.partition("\n.sheet-top {")[2].partition("}")[0]
    low = "@media (max-height: 33.99rem) { .sheet { scroll-padding-top: 60vh; } }"
    assert low in whole
    # The total, the address and Pay come after the lines, and are no part of what scrolls.
    lines, _, after = sheet("basket").partition('id="basket-lines"></ul>')
    for name in ("basket-total", "recipient", "order-button"):
        assert f'id="{name}"' in after and f'id="{name}"' not in lines, name


def test_what_is_said_of_a_payment_goes_with_the_user(shop: Page) -> None:
    # The notices are one element, which the script has on the page or on the sheet that is open.
    html = text_of("index.html")
    notices = html.partition('id="notices"')[2].partition("<main>")[0]
    for name in ("message", "unanswered", "result-unread", "reading-ended", "basket-status"):
        assert f'id="{name}"' in notices, name
    for place in ("page-notices", "basket-notices", "orders-notices"):
        assert shop.by_id()[place].get("class") == "place"
    assert "Do not pay again" in notices
