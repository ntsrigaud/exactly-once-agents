"""The menu of the shop's page, as its files have it (`menu.js`, `menu.css` and their part of
`index.html`; ADR 0014, Sections 2, 4 and 7). `test_app_page.py` has what holds for the whole page,
and `docker/tests/page/menu.js` what the menu does.
"""

from __future__ import annotations

from app_page import Page, scripts_of, text_of

from eoa.shop import catalogue


def test_the_limits_before_the_catalogue_is_read_are_the_catalogues() -> None:
    script = text_of("menu.js")
    assert f"mostLines: {catalogue.LINES_MAX}," in script
    assert f"mostOfOne: {catalogue.QUANTITY_MAX}," in script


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


def test_the_choice_of_a_milk_is_a_dialog_with_a_name(shop: Page) -> None:
    by_id = shop.by_id()
    assert ("dialog", by_id["choice"]) in shop.elements
    assert by_id["choice"].get("aria-labelledby") == "choice-title"
    assert "open" not in by_id["choice"]
