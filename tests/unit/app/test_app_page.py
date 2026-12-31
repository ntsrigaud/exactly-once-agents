"""The shop's page and the operations page, as the application serves them (tickets 5.5, #169, AC4,
5c.4, #206, 5d.2, #208, 6c.3, #243, and 6c.4, #244; ADR 0013 and ADR 0014, Section 7).

These tests read the files: nothing outside the host is named, no value can become markup, and
every part the criteria name is there, the shop's in words a customer knows. What the pages do
(what a click sends, what is shown) is run by `docker/tests/test_app_page_script.py` where the
host has Node.js: the image and this suite have no browser and no JavaScript.

Here is what holds for both pages, for the shop's as a whole with its account, and for the
operations page. The shop's three parts have files of their own: `test_app_page_menu.py`,
`test_app_page_barista.py` and `test_app_page_checkout.py`.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

import pytest
from app_fakes import Api
from app_page import PAGES, SCRIPTS, STYLES, Page, scripts_of, sentences, styles_of, text_of

from eoa.app import consent, proposals, timeline
from eoa.app.operations import FAULTS, FIXES
from eoa.model import order
from eoa.services import contract
from eoa.shop import catalogue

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
    # The talk lives in the shop's page only: a link that left the page would lose it. With a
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
        "document.cookie",
        "console.",
        ".style",
    ):
        assert forbidden not in script, forbidden


def test_the_browser_keeps_the_basket_alone_at_one_place_that_may_fail() -> None:
    # `sessionStorage` is the tab's own and ends with it. A browser that blocks it throws at the
    # very name, so one function has it, and what is kept has one name (#295, AC12).
    using = [name for name in SCRIPTS if "sessionStorage" in text_of(name)]
    assert using == ["app.js"]
    script = text_of("app.js")
    assert script.count("sessionStorage") == 1
    assert re.search(r"try \{\s+return work\(window\.sessionStorage\);\s+\} catch", script)
    keys = re.findall(r"(?:get|set|remove)Item\((\w+)", "".join(text_of(each) for each in SCRIPTS))
    assert keys and set(keys) == {"BASKET"}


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


class Seen(HTMLParser):
    """The words of the shop's page that are seen once `shown`, ids of what is hidden at first, are
    shown. What the scripts write is not in it."""

    VOID = ("meta", "link", "input", "br")
    UNSEEN = ("head", "script", "svg", "template", "noscript")

    def __init__(self, *shown: str) -> None:
        super().__init__()
        self.shown = shown
        self.open: list[tuple[str, bool]] = []  # each its tag, and if it is seen
        self.words: list[str] = []
        self.feed(text_of("index.html"))
        assert not self.open, "each element of the page is closed"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.VOID:
            return
        given = dict(attrs)
        seen = self.open[-1][1] if self.open else True
        seen = seen and tag not in self.UNSEEN
        seen = seen and ("hidden" not in given or given.get("id") in self.shown)
        seen = seen and "unseen" not in str(given.get("class")).split()
        seen = seen and (tag != "dialog" or "open" in given)
        self.open.append((tag, seen))

    def handle_endtag(self, tag: str) -> None:
        assert self.open.pop()[0] == tag

    def handle_data(self, data: str) -> None:
        if self.open and self.open[-1][1]:
            self.words += [each for each in data.split() if re.search(r"\w", each)]


def test_ac1_the_first_screen_has_at_most_45_words() -> None:
    # What a customer sees after the login, all of it: only the products and the names of the
    # menu's parts do not count, and neither is in the page's file.
    words = Seen("who", "signed-in").words
    assert " ".join(words).count("What are you in the mood for?") == 1
    # What the scripts write there: the barista's examples, the user's name, and what narrows the
    # menu.
    block = text_of("barista.js").partition("\nconst EXAMPLES = [\n")[2].partition("\n];\n")[0]
    examples = re.findall(r'^  "(.*)",$', block, re.M)
    assert 1 <= len(examples) <= 3, examples
    served, caffeine = catalogue.FACTS["served"], catalogue.FACTS["caffeine"]
    for written in (*examples, "alice", "All", *served.values(), caffeine["no"]):
        words += written.split()
    assert len(words) <= 45, words
    # And no script writes more: the number of products is said to a screen reader alone.
    assert "unseen" in str(Page("index.html").by_id()["products-count"].get("class"))


def test_ac1_the_barista_stands_first_and_the_menu_below_it(shop: Page) -> None:
    part = text_of("index.html").partition('id="signed-in"')[2]
    titles = re.findall(r'<section [^>]*aria-labelledby="([\w-]+)"', part)
    assert titles[:2] == ["assistant-title", "products-title"]
    css = re.sub(r"/\*.*?\*/", "", text_of("app.css"), flags=re.S)
    # One column at every width: the talk in the middle, and nothing beside the menu.
    assert "grid-area" not in css and "24rem" not in css
    talk = css.partition("\n.cafe .assistant,")[2].partition("}")[0]
    assert "max-width: 50rem" in talk and "margin-inline: auto" in talk


def test_ac2_a_visitor_is_shown_one_form_and_one_button_to_the_other(shop: Page) -> None:
    by_id = shop.by_id()
    words = " ".join(Seen("signed-out").words)
    assert "Create an account" in words and "Welcome back" not in words
    assert "hidden" in by_id["login-part"] and "hidden" not in by_id["register-part"]
    assert by_id["account-swap"].get("type") == "button"
    # The change is told to a screen reader: the title of the form that is shown takes the focus.
    for name in ("login-title", "register-title"):
        assert by_id[name].get("tabindex") == "-1", name


def test_ac3_a_short_and_true_summary_stands_before_the_whole_text_and_the_box() -> None:
    form = text_of("index.html").partition('id="register-form"')[2].partition("</form>")[0]
    summary, details, rest = form.partition("<details")
    summary = summary.partition('<div class="store">')[2]
    words = [each for each in re.sub(r"<[^>]+>", " ", summary).split() if re.search(r"\w", each)]
    assert 20 <= len(words) <= 40, words
    # Each thing it says, with the sentence of the whole text that it rests on.
    for said, full in (
        ("this computer only", "stores information about you on this computer only"),
        ("your account", "your username; a one-way hash of your password"),
        ("orders", "it stores the products and the options you choose for them"),
        ("payments", "the records the agent and its services keep of its payment"),
        ("receipt email address", "the email address you give for the receipt"),
        ("settings", "It stores your settings of the operations page"),
        ("delete it all", "delete your account, and your orders and settings go with it"),
        ("not during", "Deletion is refused while a payment is running"),
        ("or just after payments", "and for one minute after it ends"),
        # It promises no more than the text: nothing is saved, and yet something may be kept.
        ("The barista saves nothing you type", "The application does not store it"),
        ("may remember your last text", "the model may keep the last text it read in its memory"),
    ):
        assert said in " ".join(words), said
        assert full in consent.TEXT, full
    # The whole text opens in the same place, as the server gives it, and then come box and button.
    assert details
    order_of = ("consent-text", "register-consent", "register-button")
    places = [rest.index(f'id="{name}"') for name in order_of]
    assert places == sorted(places)
    assert rest.index('id="consent-text"') < rest.index("</details>") < places[1]
    assert consent.TEXT[:40] not in text_of("index.html"), "the page holds no copy"


def test_ac5_what_was_taken_off_the_page_is_said_where_it_matters() -> None:
    html = text_of("index.html")
    # That nothing real is charged: beside each of the two buttons that pay, in one sentence.
    for form, button in (("order-form", "order-button"), ("confirm-form", "confirm-button")):
        pay = html.partition(f'id="{form}"')[2].partition("</form>")[0]
        assert f'id="{button}"' in pay, form
        assert pay.count("Demo shop: no real card is charged.") == 1, form
    # The rest of what the shop does not do is in the text that is agreed to, and nowhere else.
    for words in ("no real email is sent", "no goods are delivered"):
        assert words in consent.TEXT and words not in html, words
    assert "nothing is delivered" not in html
    # That the barista is an AI and can be wrong: in the part with its field.
    talk = html.partition('aria-labelledby="assistant-title"')[2].partition("</section>")[0]
    assert re.search(r"\bAI\b", talk) and re.search(r"\bwrong\b", talk) and "<form" in talk
    # What to do after a lost answer is said when that happens (`docker/tests/page/checkout.js`),
    # and where the account is deleted does not depend on the place on the page.
    assert "at the end of this page" not in sentences("app.js", "MESSAGES")["consent_required"]


def test_ac6_the_page_fits_a_narrow_window_and_its_header_stays_in_sight() -> None:
    css = text_of("app.css")
    assert re.search(r"^\.cafe \.top \{[^}]*position: sticky", css, re.M), "at every width"
    # What takes the focus stands clear of the header that stays.
    assert re.search(r"^html:has\(> \.cafe\) \{ scroll-padding: \d", css, re.M)
    # And so does a notice that stays in sight, which would hide the header's buttons.
    header = re.search(r"^\.cafe \.top-inner \{[^}]*min-height: ([\d.]+)rem", css, re.M)
    notices = re.search(r"^\.cafe \.notices \{ top: ([\d.]+)rem; \}", css, re.M)
    assert header and notices and float(notices[1]) > float(header[1])
    menu = text_of("menu.css")
    # The parts of the menu are one row, which scrolls by itself and never the page.
    row = re.search(r"^\.filters \{([^}]*)\}", menu, re.M)
    assert row and "overflow-x: auto" in row[1] and "position: relative" in row[1]
    # Every column can be as narrow as the window.
    for name in STYLES["index.html"]:
        for columns in re.findall(r"minmax\((?!0)(min\([^)]*\)|[^,(]+),", text_of(name)):
            assert "100%" in columns, (name, columns)
    # What is pressed is large enough for a finger.
    assert re.search(r"^\.milk select \{[^}]*min-height: 2\.75rem", menu, re.M)


def test_every_rule_for_the_shop_alone_is_for_something_that_the_shop_has(shop: Page) -> None:
    css = re.sub(r"/\*.*?\*/", "", text_of("app.css"), flags=re.S)
    rules = [each for each in re.findall(r"^\s*([^@{}\n]+) \{", css, re.M) if ".cafe" in each]
    named = {name for each in rules for name in re.findall(r"\.([a-z][\w-]*)", each)}
    used = {name for _, attrs in shop.elements for name in str(attrs.get("class")).split()}
    assert "assistant" in named and named <= used, named - used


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


def test_the_scripts_do_not_copy_the_refusals_the_server_words() -> None:
    for name in SCRIPTS:
        script = text_of(name)
        worded = (*order.REASONS.values(), *timeline.TEXTS.values(), *timeline.NOTES.values())
        assert not [each for each in worded if each in script], name


def contrast(first: str, second: str) -> float:
    """The contrast ratio of two colours, by WCAG 2's formula."""

    def light(colour: str) -> float:
        parts = [int(colour[at : at + 2], 16) / 255 for at in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    high, low = sorted((light(first), light(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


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


def test_a_heading_that_takes_the_focus_from_the_script_shows_no_ring(page: Page) -> None:
    css = styles_of("index.html")
    # The one exception from the ring, and it is for headings that no key can reach.
    quiet = re.findall(r"^([^{}\n]*) \{ outline-color: transparent; \}", css, re.M)
    assert quiet == ['h2[tabindex="-1"]:focus-visible']
    assert css.index(quiet[0]) > css.index(":focus-visible { outline: 3px solid")
    headings = [attrs for tag, attrs in page.elements if attrs.get("tabindex") == "-1"]
    assert headings and all(("h2", attrs) in page.elements for attrs in headings)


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
