// The scenarios of the talk with the barista (`src/eoa/app/static/barista.js`): a wish and its
// labels, an order in words, what is to be checked, and the wait. `../page_harness.js` runs this
// file, and all that is declared there can be used here.

const last = () => turns().at(-1);
const wordCount = (text) => text.split(/\s+/).filter(Boolean).length;
const LONGEST_ANSWER = 15;
const LONGEST_CHECK = 12;

// The buttons that can be seen in `node`, and their words; one of them, pressed.
const seen = (node) => node.children.filter(({ hidden }) => !hidden)
  .flatMap((each) => [...(each.tag === "button" ? [each] : []), ...seen(each)]);
const offered = (node = last()) => seen(node).map(({ textContent }) => textContent);
function press(words, node = last(), event) {
  const button = seen(node).find(({ textContent }) => textContent.startsWith(words));
  assert.ok(button, `no button ${words} among ${offered(node)}`);
  button.fire("click", event);
}
const refines = async (words, turn = last()) => {
  press(words, turn);
  await settled();
};

// The small select in `node` whose label begins so; and one of its options, chosen.
const picker = (node, about) => all(node, "label").filter(({ hidden }) => !hidden)
  .filter(({ textContent }) => textContent.startsWith(about)).flatMap((each) => all(each, "select"))[0];
function picks(node, about, words) {
  const select = picker(node, about);
  assert.ok(select, `nothing to choose called ${about}`);
  select.value = all(select, "option").find(({ textContent }) => textContent === words).value;
  select.fire("change");
}

// How far the talk is scrolled in its box.
const rolled = () => $("assistant-talk-region").scrollTop;

const thinking = () => parts($("assistant-talk"), "dots").length > 0;
// Whether the seconds and Stop are shown, once so much time has passed.
async function waitsFor(ms) {
  clockMs += ms;
  await settled();
  return !$("assistant-waiting").hidden;
}

// The sheet with the basket is `checkout.js`'s (#271), and the page has it once `#basket` is a dialog.
const hasSheet = () => $("basket").tag === "dialog";

// Count how often the basket is opened. The page's own function runs where there is a sheet, so
// one that is missing or has another name fails; only a page without a sheet has a stand-in.
function countsOpenings() {
  const opened = { times: 0 };
  const { openBasket: own } = page;
  assert.equal(typeof own, hasSheet() ? "function" : "undefined", "openBasket of checkout.js");
  page.openBasket = () => {
    opened.times += 1;
    if (own) {
      own();
    }
  };
  return opened;
}

// What `test_app_page_script.py` wrote for these scenarios out of the server's own code: its `menu`,
// the `wishes` that it reads in some texts, and in `readings` what many others refuse.
const known = () => JSON.parse(fs.readFileSync(path.join(path.dirname(elements), "barista.json"), "utf8"));

// Answer as `eoa.model.wish.choose` does, from the whole menu, so that a scenario can look at what
// is offered. A text gets the reply in `given`, or the products for the wish that the server reads.
function serves(given = {}) {
  const { menu: { products }, wishes } = known();
  const chosen = (wish) => {
    const isDrink = ["served", "strength", "caffeine", "milk"].some((field) => field in wish);
    const fits = (left) => products.filter(({ group, price_cents, facts, options }) => {
      const wanted = Object.entries(wish).filter(([field]) => field !== left);
      return (wanted.some(([field]) => field === "group") || group === "coffee" || group === "tea" || (group === "bakery" && !isDrink))
        && wanted.every(([field, value]) => {
          if (field === "group") {
            return group === value;
          }
          if (field === "max_cents") {
            return price_cents <= value;
          }
          if (field === "milk" && value === "oat") {
            return options.length > 0;
          }
          return field === "caffeine" && value === "no" ? facts.caffeine !== "yes" : facts[field] === value;
        });
    });
    const left_out = [null, "sweetness", "strength", "served", "group", "max_cents"]
      .find((left) => (left === null || left in wish) && fits(left).length);
    const all_ = left_out === undefined ? [] : fits(left_out);
    return [200, {
      wish,
      marks: [],
      products: all_.slice(0, 3).map(({ product_id, name, price_cents, options }) => ({
        product_id, name, price_cents, option_id: null, option_name: null, reason: "",
        ...(options.find(({ option_id }) => option_id === wish.milk) || options[0]),
      })),
      more: Math.max(all_.length - 3, 0),
      left_out: left_out ?? null,
    }];
  };
  replies[ASSISTANT] = ({ text, wish }) => {
    assert.ok(wish || given[text] || wishes[text], `the server's reading of "${text}" is not known`);
    return wish ? chosen(wish) : given[text] || chosen(wishes[text]);
  };
}

// A basket line of the whole menu.
function lineOf(id, { option = null, quantity = 1, marks = [] } = {}) {
  const { product_id, name, price_cents, options } = known().menu.products.find((each) => each.product_id === id);
  const milk = options.find(({ option_id }) => option_id === option) || { option_id: null, option_name: null };
  return { product_id, name, price_cents, quantity, ...milk, marks, others: [] };
}

// The products that are on the cards of a turn, as the menu has them, each with its card's milk.
const shownIn = (turn = last()) => cards(turn).map((card) => {
  const [name] = wordsIn("pick-name", card);
  const milk = picker(card, "Milk");
  return { ...known().menu.products.find((each) => each.name === name), milk: milk ? milk.value : null };
});
const withCowsMilk = (turn) => shownIn(turn)
  .filter(({ facts, milk }) => facts.milk === "yes" && milk !== "oat" && milk !== "none").map(({ name }) => name);
const withCaffeine = (turn) => shownIn(turn).filter(({ facts }) => facts.caffeine === "yes").map(({ name }) => name);
// A label of what is left out for the whole talk, pressed, and what else says so.
async function takesBack(words) {
  presses($("assistant-refused"), `Remove ${words}`);
  await settled();
}
const stillOut = () => checks().filter((each) => /leave out/.test(each));

// Add a product with its button on the whole menu, which has no choice of milk.
function addsOf(id) {
  const at = known().menu.products.findIndex(({ product_id }) => product_id === id);
  all($("products").children[at], "button")[0].fire("click");
}
const LONG = "The barista found no order in your text. Name products of this shop, with how many of each, or add the products yourself.";
const DECLINED = [200, { refusal: "declined", reason: LONG }];

// The scenarios on the whole menu.
const wholeMenu = () => { replies["GET /api/catalogue"] = [200, known().menu]; };
before({
  a_refused_milk_holds_until_it_is_taken_back: wholeMenu,
  a_refused_caffeine_holds_until_it_is_taken_back: wholeMenu,
  a_refusal_holds_while_the_barista_thinks_and_when_it_is_stopped: wholeMenu,
  an_order_after_a_refused_milk_is_to_be_checked: wholeMenu,
  an_order_after_a_refused_caffeine_is_to_be_checked: wholeMenu,
  no_text_takes_a_refusal_back_and_the_label_is_pointed_to: wholeMenu,
  what_is_kept_after_a_failure_holds_every_refusal: wholeMenu,
  a_choice_on_a_card_refuses_nothing_for_the_talk: wholeMenu,
  an_older_card_of_what_is_refused_since_cannot_be_added: wholeMenu,
  what_is_read_as_a_refusal_at_first_goes_when_the_server_reads_none: wholeMenu,
  a_typed_no_takes_out_only_what_the_text_added: wholeMenu,
  a_typed_no_to_an_offer_does_not_end_the_order: wholeMenu,
  what_a_price_button_says_is_what_is_shown: wholeMenu,
  a_decaf_is_never_said_to_be_without_caffeine: wholeMenu,
  a_typed_no_answers_the_question_that_was_asked: wholeMenu,
  what_is_left_out_has_one_label_and_each_way_to_remove_it_stays: wholeMenu,
  a_refused_milk_that_was_picked_on_a_card_gives_way_to_one_that_fits: wholeMenu,
  what_was_refused_is_asked_when_it_is_added_from_the_menu: wholeMenu,
  a_refusal_after_the_product_was_added_is_asked_until_it_is_answered: wholeMenu,
  a_typed_yes_or_no_answers_what_is_asked_of_a_product_from_the_menu: wholeMenu,
  a_product_that_a_card_added_is_kept_or_taken_out_with_a_word: wholeMenu,
  a_typed_yes_keeps_what_an_order_is_asked_about: wholeMenu,
  a_question_about_a_refusal_goes_with_it_for_a_typed_order_too: wholeMenu,
  a_drink_that_has_no_milk_is_not_asked_about_its_milk: wholeMenu,
  one_press_begins_a_new_talk_and_the_basket_stays: wholeMenu,
  a_typed_yes_does_not_answer_a_question_from_before_the_new_talk_was_begun: wholeMenu,
});

const question = (turn = last()) => wordsIn("question", turn).join();
const OFFERS = ["Something sweet", "That’s all", "Undo what was added by this answer"];

scenarios({
  async an_answer_is_one_short_sentence_whatever_was_asked() {
    // Every wish that there can be, with every answer that the server can give to it: what is said
    // is taken apart again, so each word has its place, and nothing is said that was not asked.
    const SAID = {
      group: { coffee: "coffee", tea: "tea or similar", bakery: "from the bakery", beans: "beans or gear" },
      served: { hot: "hot", iced: "iced" },
      strength: { mild: "mild", medium: "medium strong", strong: "strong" },
      caffeine: { yes: "with caffeine", no: "without caffeine" },
      milk: { yes: "with milk", no: "without milk", oat: "with oat milk" },
      sweetness: { no: "not sweet", little: "a little sweet", sweet: "sweet" },
      max_cents: { 499: "under $4.99", 100000: "under $1,000" },
    };
    const wishes = Object.entries(SAID).reduce((all_, [field, values]) => all_.flatMap((wish) =>
      [wish, ...Object.keys(values).map((value) => ({ ...wish, [field]: field === "max_cents" ? Number(value) : value }))]), [{}])
      .filter((wish) => Object.keys(wish).length);
    assert.equal(wishes.length, 5 * 3 * 4 * 3 * 4 * 4 * 3 - 1);
    const short = (text) => assert.ok(wordCount(text) <= LONGEST_ANSWER, `${wordCount(text)} words: ${text}`);
    const three = [found("flat", "whole"), found("siesta", "whole"), found("mint")];
    for (const wish of wishes) {
      for (const products of [three, three.slice(2)]) {
        // The decaf among the three is not said to be without caffeine.
        const inWords = { ...SAID, caffeine: { ...SAID.caffeine, no: products === three ? "decaf or without caffeine" : "without caffeine" } };
        const { group, ...others } = Object.fromEntries(Object.entries(wish).map(([field, value]) => [field, inWords[field][value]]));
        const text = page.wishWords({ wish, left_out: null, products });
        short(text);
        const [, head, tail] = text.match(/^(\$?[A-Z].*?)\. (I’d go for one of these|I’d go for this one|Try these|Try this)\.$/) || [];
        assert.ok(tail, text);
        assert.equal(/these$/.test(tail), products.length > 1, text);
        // The part of the menu comes first, and then what it is like, as "a, b and c".
        const said = `${head.charAt(0).toLowerCase()}${head.slice(1)}`;
        const rest = group ? said.slice(group.length).replace(/^, /, "") : said;
        assert.ok(!group || said === group || said.startsWith(`${group}, `), text);
        const [most, final] = rest.split(" and ");
        const parts_ = [...most.split(", "), ...(final ? [final] : [])].filter(Boolean);
        assert.equal(rest.split(" and ").length, parts_.length > 1 ? 2 : 1, text);
        const asked_ = Object.values(others);
        const named_ = parts_.filter((each) => each !== "more");
        assert.deepEqual(named_, asked_.slice(0, named_.length), text);
        // What there is no room for is not kept silent, and three parts always have room, or two
        // beside the four words that a decaf takes.
        assert.equal(parts_.includes("more"), named_.length < asked_.length, text);
        assert.ok(named_.length >= Math.min(/^decaf/.test(others.caffeine) ? 2 : 3, asked_.length), text);
      }
      const none = page.wishWords({ wish, left_out: null, products: [] });
      assert.equal(none, "I have nothing like that. Take something off, or look at the menu.");
      short(none);
      for (const left_out of ["sweetness", "strength", "served", "group", "max_cents"].filter((each) => each in wish)) {
        const text = page.wishWords({ wish, left_out, products: three });
        short(text);
        const value = SAID[left_out][wish[left_out]];
        const how = left_out === "max_cents" ? value.replace("under", "may cost more than")
          : value === "not sweet" ? "may be sweet" : `need not be ${value}`;
        assert.equal(text, `Nothing is quite that. Closest, if it ${how}:`);
      }
    }
    // Five dollars are not under five dollars.
    assert.equal(page.wishWords({ wish: { max_cents: 460 }, left_out: null, products: three }), "Up to $4.60. I’d go for one of these.");
  },

  async no_sentence_is_said_twice_in_a_row() {
    countsOpenings();
    const long = "The barista found no order in your text. Name products of this shop, with how many of each, or add the products yourself.";
    const said = (turn) => [told(turn), question(turn), ...checks(turn)].join(" ").split(/(?<=[.?!]) /).filter(Boolean);
    const talks = async () => {
      const heard = [];
      const wish = (more) => () => { replies[ASSISTANT] = wished({ products: [found("mint")], ...more }); return types("a wish"); };
      const fills = (...lines) => () => { replies[ASSISTANT] = [200, { lines }]; return types("an order"); };
      const thanks = () => types("that's all");
      const adds_ = (name) => () => press(`Add ${name}`, turns()[3]);
      const undoes = async () => {
        await fills(line("cookie", 1, []))();
        press("Undo");
      };
      const stops = async () => {
        const model = later(ASSISTANT);
        await types("a wish");
        $("assistant-stop").fire("click");
        model.answer(wished());
        await settled();
      };
      const three = (step) => [step, step, step];
      const steps = [
        ...three(thanks),
        wish({ products: [found("flat", "oat"), found("mint")] }), // the cards for `adds_`
        ...[["served", "hot"], ["served", "iced"], ["strength", "mild"], ["strength", "mild"], ["strength", "mild"]]
          .map(([field, value]) => wish({ wish: { [field]: value } })),
        ...["hot", "iced", "hot"].map((served) => wish({ wish: { served }, products: [found("flat", "oat"), found("mint")] })),
        ...["served", "strength", "max_cents"].map((left_out) => wish({ left_out })),
        ...three(wish({ products: [] })),
        ...three(wish({ wish: { served: "hot" }, marks: ["price"] })),
        ...three(async () => { await wish({ wish: { served: "hot" } })(); await removesLabel("hot"); }),
        ...three(adds_("Mint Tea")), adds_("Flat White"),
        ...three(fills(line("dark", 1, ["missing"]), line("mug", 1, []))),
        ...three(undoes),
        ...three(fills(line("dark", 2, []))),
        ...three(() => { replies[ASSISTANT] = [200, { refusal: "declined", reason: long }]; return types("a riddle"); }),
        ...three(stops),
        ...three(thanks),
      ];
      for (const [at, step] of steps.entries()) {
        const before = turns().length;
        await step();
        assert.equal(turns().length, before + 1, `step ${at}`);
        const now = said(last());
        assert.ok(now.length, `step ${at}`);
        for (const each of now) {
          assert.ok(!(heard.at(-1) || []).includes(each), `step ${at}, twice in a row: ${each}`);
          assert.ok(wordCount(each) <= LONGEST_ANSWER, each);
        }
        heard.push(now);
      }
      // A turn that changes later still says nothing of what stands on either side of it.
      replies[ASSISTANT] = wished({ wish: { served: "iced" }, products: [found("mint")] });
      await refines("Iced instead", turns()[4]);
      for (const beside of [turns()[3], turns()[5]]) {
        assert.deepEqual(said(turns()[4]).filter((each) => said(beside).includes(each)), []);
      }
      return heard;
    };
    const first = await talks();
    assert.deepEqual(first.filter((each) => /Mint Tea/.test(each[0])).map((each) => each.join(" ")), [
      "One Mint Tea. Anything with it?", "One more Mint Tea. Anything else?", "One Mint Tea. Anything with it?",
    ]);
    await logsOut();
    await logsIn("bob");
    assert.deepEqual(await talks(), first, "the same talk has the same words");
  },

  async every_thing_to_check_is_asked_in_words_that_fit_the_product() {
    // The names of the menu (ADR 0014, Table 2): some are plural, and gear takes no milk at all.
    const names = ["Harbour Flat White", "Night Shift Cold Brew", "Lantern Dark Roast", "Cloud Paper Filters", "Acorn Hand Grinder", "Hearth Stoneware Mug"];
    for (const name of names) {
      const asks = (mark) => page.checkWords({ product_id: "?", name, quantity: 2 }, mark);
      assert.equal(asks("product"), `${name}: is that what you meant?`);
      assert.equal(asks("quantity"), `${name}: is 2 the right number?`);
      assert.equal(asks("which"), `Did you mean ${name}, or something else?`);
      assert.equal(asks("milk"), `No milk comes with ${name}. Is that right?`);
      for (const mark of ["product", "quantity", "which", "milk"]) {
        assert.ok(wordCount(asks(mark)) <= LONGEST_CHECK, asks(mark));
      }
    }
    const drink = { product_id: "flat", name: "Harbour Flat White", option_name: "whole milk", quantity: 2 };
    assert.equal(page.checkWords(drink, "quantity"), "Harbour Flat White with whole milk: is 2 the right number?");
    // Once it is chosen the row says that, and not the answer's own sentence again.
    replies[ASSISTANT] = [200, { lines: [line("flat", 4, ["quantity", "milk"], "whole")] }];
    await types("some flat whites");
    picks(last(), "Quantity of Flat White", "2");
    picks(last(), "Milk of Flat White", "oat milk");
    assert.equal(told(), "Two Flat Whites with oat milk. Anything else?");
    assert.deepEqual(wordsIn("checked", last()), ["Flat White with oat milk: two it is.", "Flat White: oat milk it is."]);
    replies[ASSISTANT] = [200, { lines: [{ ...line("siesta", 1, ["which"], "whole"), others: ["decaf"] }] }];
    await types("a decaf");
    press("Take Decaf instead");
    assert.deepEqual(wordsIn("checked", last()), ["Decaf it is."]);
  },

  async every_product_and_quantity_is_said_as_at_a_counter() {
    const NUMBERS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"];
    // The products of the menu (ADR 0014, Table 2), each as one of it and as more.
    const COUNTED = {
      "Harbour Flat White": "Harbour Flat Whites",
      "Lantern Espresso": "Lantern Espressos",
      "Night Shift Cold Brew": "Night Shift Cold Brews",
      "Siesta Decaf Latte": "Siesta Decaf Lattes",
      "Fern Matcha Latte": "Fern Matcha Lattes",
      "Orchard Chai": "Orchard Chais",
      "Garden Mint Tea": "Garden Mint Teas",
      "Ripple Lemonade": "Ripple Lemonades",
      "Sunrise Croissant": "Sunrise Croissants",
      "Dune Ginger Cookie": "Dune Ginger Cookies",
      "Pebble French Press": "Pebble French Presses",
      "Acorn Hand Grinder": "Acorn Hand Grinders",
      "Hearth Stoneware Mug": "Hearth Stoneware Mugs",
      "Comet Travel Mug": "Comet Travel Mugs",
    };
    const PACKED = {
      "Lantern Dark Roast": ["bag", "whole beans, smoky and strong, 250 g bag"],
      "Cloud Paper Filters": ["pack", "pack of 100 paper filters"],
    };
    const milks = [undefined, "whole milk", "oat milk", "no milk"];
    const every = [];
    for (const [at, number] of NUMBERS.entries()) {
      for (const [one, more] of Object.entries(COUNTED)) {
        for (const option_name of milks) {
          const said = page.countOf({ product_id: "?", name: one, option_name }, at + 1);
          assert.equal(said, `${number} ${at ? more : one}${option_name ? ` with ${option_name}` : ""}`);
          every.push(said);
        }
      }
      for (const [name, [unit, description]] of Object.entries(PACKED)) {
        const known = page.countOf({ product_id: "?", name, description }, at + 1);
        assert.equal(known, `${number} ${unit}${at ? "s" : ""} of ${name}`);
      }
    }
    // However many lines there are, no sentence is long, and every one of them is said.
    const longest = page.countOf({ product_id: "?", name: "Harbour Flat White", option_name: "whole milk" }, 7);
    for (let many = 1; many <= 5; many += 1) {
      for (const lead of ["", "Taken back:"]) {
        const text = page.inSentences(Array(many).fill(longest), lead);
        assert.equal(text.toLowerCase().split(longest.toLowerCase()).length - 1, many);
        for (const sentence of text.split(". ")) {
          assert.ok(wordCount(sentence) <= LONGEST_ANSWER, sentence);
          assert.match(sentence, /^[A-Z]/);
        }
        assert.ok(text.startsWith(lead) && text.endsWith("."), text);
      }
    }
    assert.ok(every.every((each) => wordCount(each) <= 8));
  },

  async a_wish_is_refined_with_one_press() {
    replies[ASSISTANT] = wished({ wish: { served: "hot", strength: "mild" } });
    await types("something warm, not too strong");
    assert.deepEqual(offered().slice(3), ["Remove hot", "Remove mild", "Iced instead", "No caffeine", "Up to $5"]);
    const refined = async (words, wish, more = {}) => {
      replies[ASSISTANT] = wished({ wish, ...more });
      await refines(words);
      assert.deepEqual(asked(ASSISTANT).at(-1).body, { wish }, "no text: the model is not asked");
    };
    await refined("Iced instead", { served: "iced", strength: "mild" }, { products: [found("brew")] });
    assert.equal(turns().length, 1, "it is the same answer, chosen again");
    assert.match(told(), /^Iced and mild\. /);
    assert.deepEqual(labels(), ["Remove iced", "Remove mild"]);
    assert.equal(focused.textContent, "Remove iced", "the focus is on what was chosen");
    assert.match($("assistant-said").textContent, /Iced and mild.*Cold Brew/);
    await refined("No caffeine", { served: "iced", strength: "mild", caffeine: "no" });
    assert.deepEqual(offered().filter((each) => !/^(?:Add|Remove)/.test(each)), ["Hot instead", "Up to $5"]);
    await refined("Up to $5", { served: "iced", strength: "mild", caffeine: "no", max_cents: 500 });
    assert.deepEqual(offered().filter((each) => !/^(?:Add|Remove)/.test(each)), ["Hot instead"]);
    assert.equal(labels().length + standing().length, 4, "and each can be removed again");
    // A double click presses once: other words stand in the button's place.
    const requests = asked(ASSISTANT).length;
    press("Hot instead", last(), { detail: 2 });
    await settled();
    assert.equal(asked(ASSISTANT).length, requests);
    // Two presses, one after the other: each counts, and the earlier answer replaces nothing.
    replies[ASSISTANT] = wished({ wish: { served: "hot" } });
    await types("something warm");
    const first = later(ASSISTANT);
    await refines("No caffeine");
    const second = later(ASSISTANT);
    await refines("Up to $5");
    const all_ = { served: "hot", caffeine: "no", max_cents: 500 };
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { wish: all_ });
    second.answer(wished({ wish: all_, products: [found("mint")] }));
    await settled();
    first.answer(wished({ wish: { served: "hot", caffeine: "no" } }));
    await settled();
    assert.equal(cards().length, 1);
    // One that failed leaves the answer as it was, and says why.
    replies[ASSISTANT] = DOWN;
    await refines("Iced instead");
    assert.deepEqual([labels(), standing()], [["Remove hot", "Remove up to $5.00"], ["Remove no caffeine"]]);
    assert.match(checks().join(), /database/);
    // What would change nothing is not offered: neither for the bakery, nor where nothing was found.
    replies[ASSISTANT] = wished({ wish: { group: "bakery" }, products: [found("cookie")] });
    await types("something to eat");
    assert.deepEqual(offered(), ["Add Ginger Cookie", "Remove Bakery"]);
    replies[ASSISTANT] = wished({ wish: { served: "iced", milk: "oat" }, products: [] });
    await types("something iced with oat milk");
    assert.deepEqual(offered(), ["Remove iced", "Remove oat milk", "Hot instead"]);
    // Bags have other prices than cups.
    replies[ASSISTANT] = wished({ wish: { group: "beans" }, products: [found("dark")] });
    await types("some beans");
    assert.ok(offered().includes("Up to $15"));
  },

  async a_product_that_was_added_is_named_with_what_to_do_next() {
    const opened = countsOpenings();
    replies[ASSISTANT] = wished({ products: [found("flat", "oat"), found("mint")] });
    await types("something warm with oat milk");
    press("Add Flat White");
    assert.equal(turns().length, 2);
    assert.equal(mine(), "", "the customer has typed nothing");
    assert.equal(told(), "One Flat White with oat milk. Anything with it?");
    assert.deepEqual(offered(), OFFERS);
    assert.equal($("assistant-said").textContent, told());
    assert.equal($("basket-status").textContent, "", "it is not said a second time");
    // Undo is for the last change alone.
    press("Undo");
    assert.deepEqual(basket(), []);
    assert.equal(told(), "Taken back: one Flat White with oat milk. What would you like instead?");
    assert.deepEqual(offered(), []);
    replies[ASSISTANT] = [200, { lines: [line("dark", 2, []), line("flat", 1, [], "oat"), line("cookie", 3, [])] }];
    await types("two dark roasts, a flat white and three cookies");
    assert.equal(told(), "Two Dark Roasts, one Flat White with oat milk and three Ginger Cookies. Anything else?");
    assert.deepEqual(offered(), OFFERS);
    // What comes next is offered once, at the last answer.
    press("Add Mint Tea", turns()[0]);
    assert.equal(told(), "One Mint Tea. Anything with it?");
    assert.deepEqual(offered(turns().at(-2)), []);
    assert.equal(opened.times, 0);
    // What does not fit is no answer of the barista's.
    const before = turns().length;
    for (const each of ["mug", "dark"]) {
      adds(each);
    }
    picks(turns()[0], "Milk of Flat White", "no milk");
    press("Add Flat White", turns()[0]);
    assert.equal(turns().length, before);
    assert.match($("message").textContent, /at most 5 different products/);
  },

  async something_sweet_is_chosen_without_the_model() {
    replies[ASSISTANT] = wished();
    await types("something warm");
    press("Add Mint Tea");
    replies[ASSISTANT] = wished({ wish: { group: "bakery" }, products: [found("cookie")] });
    await refines("Something sweet");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { wish: { group: "bakery" } });
    assert.equal(mine(), "You: Something sweet");
    assert.equal(told(), "From the bakery. I’d go for this one.");
    press("Add Ginger Cookie");
    assert.deepEqual(quantities(), { "Mint Tea": 1, "Ginger Cookie": 1 });
    // The next text can name what was shown by its place.
    replies[ASSISTANT] = [200, { lines: [line("cookie", 1, [])] }];
    await types("the first one again");
    assert.deepEqual(asked(ASSISTANT).at(-1).body.shown, ["cookie"]);
    // Without an answer it is said, and the menu is there all the same.
    for (const answer of [LOST, DOWN]) {
      replies[ASSISTANT] = answer;
      await refines("Something sweet", turns()[4]);
      assert.match(told(), /(?:did not answer|database).*add products by hand/);
      assert.equal(thinking(), false);
    }
  },

  async what_was_refused_is_not_offered_again() {
    const sweet = () => asked(ASSISTANT).at(-1).body.wish;
    const adds_ = async () => {
      press("Add");
      replies[ASSISTANT] = wished({ wish: { group: "bakery" }, products: [found("cookie")] });
      await refines("Something sweet");
    };
    // The bakery bakes with milk, so without it something else is sweet.
    replies[ASSISTANT] = wished({ wish: { served: "hot", caffeine: "no", milk: "no" }, products: [found("mint")] });
    await types("something hot, no caffeine and no milk");
    for (const [words, field] of [["Iced instead", "served"], ["Up to $5", "max_cents"]]) {
      const { [field]: chosen, ...rest } = (await refines(words), sweet());
      assert.ok(chosen);
      assert.deepEqual([rest.caffeine, rest.milk], ["no", "no"], words);
      replies[ASSISTANT] = wished({ wish: sweet(), products: [found("mint")] });
    }
    assert.equal(offered().includes("No caffeine"), false);
    await adds_();
    assert.deepEqual(sweet(), { caffeine: "no", milk: "no", sweetness: "sweet" });
    // A label that the customer removes counts no more.
    await logsOut();
    await logsIn("alice");
    replies[ASSISTANT] = wished({ wish: { served: "hot", milk: "no", caffeine: "no" }, products: [found("mint")] });
    await types("something hot, no caffeine and no milk");
    replies[ASSISTANT] = wished({ wish: { served: "hot", caffeine: "no" }, products: [found("mint")] });
    await takesBack("no milk");
    await adds_();
    assert.deepEqual(sweet(), { caffeine: "no", group: "bakery" });
    // The text of an order can refuse it too.
    for (const [text, option] of [["a decaf latte, I'm vegan", "oat"], ["a decaf latte, I can’t have dairy", "oat"]]) {
      await logsOut();
      await logsIn("alice");
      replies[ASSISTANT] = [200, { lines: [line("siesta", 1, [], option)] }];
      await types(text);
      replies[ASSISTANT] = wished();
      await refines("Something sweet");
      assert.deepEqual(sweet(), { milk: "no", sweetness: "sweet" }, text);
    }
    await logsOut();
    await logsIn("alice");
    replies[ASSISTANT] = [200, { lines: [line("siesta", 1, [], "whole")] }];
    await types("a decaf latte with milk");
    replies[ASSISTANT] = wished();
    await refines("Something sweet");
    assert.deepEqual(sweet(), { group: "bakery" });
  },

  async a_refusal_is_read_wherever_the_server_reads_one() {
    const { readings, exact } = known();
    assert.ok(readings.length > 2000);
    const missed = readings.filter(({ text, refused }) => {
      const read = page.refusedIn(text);
      return refused.some((field) => read[field] !== "no");
    });
    assert.deepEqual(missed.map(({ text }) => text), []);
    // And where a "no" is plainly said of something else, it refuses no more than the server says.
    assert.ok(exact.length > 30 && exact.some(({ refused }) => refused.length));
    for (const { text, refused } of exact) {
      assert.deepEqual(Object.keys(page.refusedIn(text)).sort(), refused, text);
    }
  },

  async a_refused_milk_holds_until_it_is_taken_back() {
    const oat = "something hot with oat milk, I am allergic to dairy";
    const mint = "a mint tea, milk upsets my stomach";
    const wind = "milk gives me wind, what do you have?";
    const none = "something hot without milk";
    const given = { [mint]: [200, { lines: [lineOf("mint")] }], [wind]: DECLINED, "is it organic?": DECLINED };
    const holds = (step) => {
      for (const turn of turns()) {
        assert.deepEqual(withCowsMilk(turn), [], step);
      }
    };
    for (const text of [oat, mint, wind, none]) {
      await logsOut();
      await logsIn("alice");
      serves(given);
      await types(text);
      holds(text);
      if (text !== mint) {
        if (text !== wind) {
          await types("is it organic?");
        }
        await refines("Something hot");
        holds(`${text}: Something hot`);
        press("Add");
      }
      await refines("Something sweet");
      holds(`${text}: Something sweet`);
      assert.deepEqual(shownIn().map(({ product_id }) => product_id), ["lemon"], "the bakery bakes with milk");
      // A later wish does not speak of milk, or asks for oat milk: neither takes anything back.
      for (const later_ of ["something hot", "something hot with oat milk", "something to eat", "something hot"]) {
        await types(later_);
        holds(`${text}: ${later_}`);
        assert.ok(shownIn().length, later_);
      }
      assert.deepEqual(standing(), ["Remove no milk"], "it is seen, and can be taken back");
      await types("something hot with oat milk");
      await removesLabel("oat milk");
      holds(`${text}: without the label of the oat milk`);
      assert.deepEqual(labels(), ["Remove hot"]);
      await refines("Iced instead");
      holds(`${text}: Iced instead`);
      // The label takes it back, wherever it was said.
      await takesBack("no milk");
      await types("something hot");
      assert.ok(withCowsMilk().includes("Harbour Flat White"), text);
    }
    // The next refusal counts again. An answer from before it does not bring the milk back when it is
    // chosen again.
    const old = last();
    await types(none);
    await refines("No caffeine", old);
    assert.deepEqual(withCowsMilk(old), []);
    // Nor does one that is lost: nothing is offered then.
    const serving = replies[ASSISTANT];
    replies[ASSISTANT] = (body) => (body.wish ? DOWN : serving(body));
    await types("something hot");
    assert.deepEqual(shownIn(), []);
    assert.match(told(), /database.*by hand/);
    // A label that could not be removed is not taken back.
    replies[ASSISTANT] = serving;
    await types(none);
    replies[ASSISTANT] = DOWN;
    await takesBack("no milk");
    replies[ASSISTANT] = serving;
    await types("something hot");
    assert.deepEqual(withCowsMilk(), []);
  },

  async a_refused_caffeine_holds_until_it_is_taken_back() {
    const migraines = "caffeine gives me migraines, what do you have?";
    serves({ [migraines]: DECLINED });
    await types(migraines);
    await refines("Something hot");
    assert.deepEqual(withCaffeine(), []);
    press("Add");
    for (const text of ["something hot", "something hot with oat milk", "something strong"]) {
      await types(text);
      assert.deepEqual(withCaffeine(), [], text);
      assert.ok(shownIn().length, text);
    }
    await takesBack("no caffeine");
    await types("something hot");
    assert.ok(withCaffeine().length);
    // The button refuses it as a text does.
    await refines("No caffeine");
    await types("something hot");
    assert.deepEqual(withCaffeine(), []);
  },

  async no_text_takes_a_refusal_back_and_the_label_is_pointed_to() {
    const allergic = "something hot, I am allergic to dairy";
    const both = "something hot with milk and caffeine";
    const products = [];
    serves({
      "a croissant, please": [200, { lines: [lineOf("sunrise")] }],
      "is it organic?": DECLINED,
      // Two at once, from a text that refuses neither.
      [both]: [200, { wish: { served: "hot", caffeine: "yes", milk: "yes" }, marks: [], products, more: 0, left_out: null }],
    });
    await types(allergic);
    assert.deepEqual([standing(), stillOut()], [["Remove no milk"], []]);
    // Whatever asks for milk after that is answered without it, and with where to take that back.
    const heard = [];
    for (const text of ["something warm and creamy", "something hot, does it have milk?", "something hot with milk"]) {
      await types(text);
      assert.deepEqual(withCowsMilk(), [], text);
      assert.ok(shownIn().length, text);
      assert.equal(stillOut().length, 1, text);
      heard.push(...stillOut());
      assert.match(heard.at(-1), /leave out milk, until you remove the label below\.$/);
      assert.ok(wordCount(heard.at(-1)) <= LONGEST_ANSWER);
      assert.ok($("assistant-said").textContent.includes(heard.at(-1)), "it is read out too");
      assert.deepEqual(standing(), ["Remove no milk"], text);
    }
    assert.ok(heard[0] !== heard[1] && heard[1] !== heard[2], "not in the words of the answer before");
    await types("something hot");
    assert.deepEqual([withCowsMilk(), stillOut()], [[], []]);
    // The label stays when the last answer is no wish.
    for (const text of ["is it organic?", "a croissant, please"]) {
      await types(text);
      assert.deepEqual(standing(), ["Remove no milk"], text);
    }
    // The same with caffeine, and with both.
    await types("something hot, no caffeine");
    for (const text of ["something with caffeine", "something hot"]) {
      await types(text);
      assert.deepEqual([withCaffeine(), withCowsMilk()], [[], []], text);
      assert.equal(stillOut().length, text === "something hot" ? 0 : 1, text);
      assert.deepEqual(standing(), ["Remove no caffeine", "Remove no milk"], text);
    }
    await types(both);
    assert.match(stillOut().join(), /leave out caffeine and milk, until you remove the labels below\.$/);
    assert.ok(wordCount(stillOut().join()) <= LONGEST_ANSWER);
    // One press takes it back: the last answer is chosen again without it.
    await takesBack("no milk");
    assert.deepEqual([standing(), labels()], [["Remove no caffeine"], ["Remove hot"]]);
    await types("a croissant, please");
    await takesBack("no caffeine");
    assert.deepEqual([standing(), $("assistant-refused").hidden], [[], true]);
    assert.equal(focused, $("assistant-text"), "the focus is not lost with the label");
    await types("something hot");
    assert.ok(withCowsMilk().length && withCaffeine().length);
  },

  async what_is_kept_after_a_failure_holds_every_refusal() {
    const dairy = "I can't have dairy, what do you have?";
    serves({ [dairy]: DECLINED });
    const serving = replies[ASSISTANT];
    const fails = async (work) => {
      replies[ASSISTANT] = (body) => (body.wish ? DOWN : serving(body));
      await work();
      replies[ASSISTANT] = serving;
    };
    await types("something hot");
    const [first] = turns();
    assert.ok(withCowsMilk(first).length);
    await types(dairy);
    await fails(() => refines("Iced instead", first));
    assert.deepEqual(withCowsMilk(first), []);
    assert.deepEqual(standing(), ["Remove no milk"], "what is shown is without it");
    assert.match(checks(first).join(), /did not work.*leave out milk.*database/);
    assert.doesNotMatch(checks(first).join(), /nothing has changed/);
    // A refusal whose press got no answer holds all the same, and that is said.
    await types("something strong");
    assert.ok(withCaffeine().length);
    await fails(() => refines("No caffeine"));
    assert.deepEqual([withCaffeine(), standing()], [[], ["Remove no caffeine", "Remove no milk"]]);
    assert.doesNotMatch(checks().join(), /nothing has changed/);
    assert.match(checks().join(), /leave out caffeine/);
    assert.equal(told(), "", "that nothing is found was not said by the server");
    // Where nothing was refused since, nothing has changed.
    await types("something hot");
    await fails(() => refines("Iced instead"));
    assert.match(checks().join(), /nothing has changed/);
    // A label that could not be removed is there again, and one that was removed elsewhere is not.
    await fails(() => takesBack("no milk"));
    assert.deepEqual(standing(), ["Remove no caffeine", "Remove no milk"]);
    const older = last();
    await types(dairy);
    await takesBack("no milk");
    await fails(() => refines("Iced instead", older));
    assert.deepEqual(standing(), ["Remove no caffeine"], "only the customer refuses something");
  },

  async a_choice_on_a_card_refuses_nothing_for_the_talk() {
    serves();
    await types("something hot");
    const [card] = cards();
    picks(card, "Milk of Harbour Flat White", "no milk");
    press("Add Harbour Flat White with no milk");
    await refines("Something sweet");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { wish: { group: "bakery" } });
    assert.deepEqual(standing(), []);
    // Nor is anything left of it once it was undone.
    await types("something hot");
    assert.ok(withCowsMilk().length);
    picks(cards()[0], "Milk of Harbour Flat White", "no milk");
    press("Add Harbour Flat White with no milk");
    press("Undo");
    await types("something hot");
    assert.ok(withCowsMilk().length);
    assert.deepEqual(standing(), []);
  },

  async an_older_card_of_what_is_refused_since_cannot_be_added() {
    serves({ "caffeine gives me migraines, what do you have?": DECLINED });
    await types("something hot");
    const [first] = turns();
    const canAdd = (name) => offered(first).some((each) => each.startsWith(`Add ${name}`));
    assert.ok(canAdd("Harbour Flat White") && canAdd("Lantern Espresso"));
    await types("something hot without milk");
    assert.deepEqual([canAdd("Harbour Flat White"), canAdd("Lantern Espresso")], [false, true]);
    const why = () => wordsIn("hint", cards(first)[0]).join();
    assert.match(why(), /Left out/, "and why is said");
    // With another milk it is not what was refused.
    picks(cards(first)[0], "Milk of Harbour Flat White", "oat milk");
    assert.equal(canAdd("Harbour Flat White with oat milk"), true);
    assert.doesNotMatch(why(), /Left out/);
    picks(cards(first)[0], "Milk of Harbour Flat White", "whole milk");
    assert.equal(canAdd("Harbour Flat White"), false);
    await takesBack("no milk");
    assert.equal(canAdd("Harbour Flat White"), true);
    await types("caffeine gives me migraines, what do you have?");
    assert.deepEqual([canAdd("Harbour Flat White"), canAdd("Lantern Espresso"), canAdd("Siesta Decaf Latte")], [false, false, true]);
  },

  async what_is_read_as_a_refusal_at_first_goes_when_the_server_reads_none() {
    // The words of the text count until the answer is there, and then the server's reading of a wish.
    const milk = "something hot with milk, I never say no";
    const caffeine = "caffeine? I never say no";
    const reads = (wish) => [200, { wish, marks: [], products: [], more: 0, left_out: null }];
    serves({ [milk]: reads({ served: "hot", milk: "yes" }), [caffeine]: reads({ caffeine: "yes" }) });
    const serving = replies[ASSISTANT];
    let answer = null;
    const thinks_ = async (text) => {
      replies[ASSISTANT] = (body) => (body.wish ? serving(body) : new Promise((done) => { answer = () => done(serving(body)); }));
      await types(text);
    };
    const answers = async () => {
      answer();
      await settled();
    };
    await types("something hot");
    const [first] = turns();
    await thinks_(milk);
    assert.deepEqual(standing(), ["Remove no milk"]);
    await answers();
    assert.deepEqual([standing(), stillOut()], [[], []]);
    // A press meanwhile is a refusal of its own.
    await thinks_(caffeine);
    await refines("No caffeine", first);
    await answers();
    assert.deepEqual(standing(), ["Remove no caffeine"]);
    await takesBack("no caffeine");
    // And so is a label that is removed meanwhile.
    await thinks_("something hot without milk");
    await takesBack("no milk");
    await answers();
    assert.deepEqual(standing(), []);
    // The name of a product refuses nothing once it is an order, nor does a "no" to something else.
    const oat = "something hot with oat milk, not too sweet please";
    const flat = "a flat white with whole milk, no sugar";
    serves({
      "a decaf latte": [200, { lines: [lineOf("siesta", { option: "whole" })] }],
      [flat]: [200, { lines: [lineOf("flat", { option: "whole" })] }],
      [oat]: reads({ served: "hot", milk: "oat" }),
    });
    for (const text of ["a decaf latte", flat, oat]) {
      await types(text);
      assert.deepEqual([standing(), checks()], [[], []], text);
    }
    await types("something hot");
    assert.ok(withCowsMilk().length);
  },

  async a_refusal_holds_while_the_barista_thinks_and_when_it_is_stopped() {
    serves();
    await types("something hot");
    const [first] = turns();
    const serving = replies[ASSISTANT];
    let answer = null;
    replies[ASSISTANT] = (body) => (body.wish ? serving(body) : new Promise((done) => { answer = done; }));
    await types("something sweet, I can't have dairy");
    await refines("No caffeine", first);
    assert.deepEqual(withCowsMilk(first), []);
    assert.equal(await waitsFor(6000), true);
    $("assistant-stop").fire("click");
    answer(DECLINED);
    await settled();
    replies[ASSISTANT] = serving;
    await types("something hot");
    assert.deepEqual(withCowsMilk(), []);
    // What is refused while a choice is on its way counts for it too.
    await takesBack("no milk");
    await types("something hot");
    const turn = last();
    let choice = null;
    replies[ASSISTANT] = (body) => new Promise((done) => { choice = () => done(serving(body)); });
    await refines("Up to $5", turn);
    const early = choice;
    await types("something hot without milk");
    replies[ASSISTANT] = serving;
    early();
    await settled();
    assert.deepEqual(withCowsMilk(turn), []);
    choice();
    await settled();
    assert.deepEqual(withCowsMilk(), []);
  },

  async an_order_after_a_refused_milk_is_to_be_checked() {
    // The server reads each text alone, so it gives the milk that the drink has by itself.
    const [flat, croissant] = ["a flat white", "a croissant"];
    serves({
      [flat]: [200, { lines: [lineOf("flat", { option: "whole" })] }],
      [croissant]: [200, { lines: [lineOf("sunrise")] }],
      "a mint tea": [200, { lines: [lineOf("mint")] }],
      "a chai with oat milk": [200, { lines: [lineOf("chai", { option: "oat" })] }],
    });
    await types(flat);
    assert.deepEqual(checks(), []);
    await types("something hot without milk");
    await types(flat);
    assert.deepEqual(checks(), ["Harbour Flat White with whole milk: is the milk right?"]);
    await types(croissant);
    assert.deepEqual(checks(), ["Sunrise Croissant is made with milk. Keep it?"]);
    for (const text of ["a mint tea", "a chai with oat milk"]) {
      await types(text);
      assert.deepEqual(checks(), [], text);
    }
  },

  async an_order_after_a_refused_caffeine_is_to_be_checked() {
    const opened = countsOpenings();
    serves({
      "a cold brew": [200, { lines: [lineOf("brew")] }],
      "a cold brew, but I can't have caffeine": [200, { lines: [lineOf("brew")] }],
      "a decaf latte with oat milk": [200, { lines: [lineOf("siesta", { option: "oat" })] }],
    });
    await types("a cold brew");
    assert.deepEqual(checks(), []);
    press("Undo");
    for (const text of ["a cold brew, but I can't have caffeine", "a cold brew"]) {
      await types(text);
      assert.deepEqual(checks(), ["Night Shift Cold Brew has caffeine. Keep it?"], text);
      assert.ok($("assistant-said").textContent.includes(checks()[0]), "it is read out too");
      assert.deepEqual(basket()[0][3], [], "the server has no sentence for it in the basket");
      // It is still to be checked after another change, for as long as the product is there.
      addsOf("mint");
      assert.equal(checks().length, 1);
      press("Change it in the basket");
      await types("no");
      assert.deepEqual(quantities(), { "Garden Mint Tea": opened.times });
    }
    await types("a cold brew");
    press("Take it out");
    assert.equal(quantities()["Night Shift Cold Brew"], undefined);
    await types("a decaf latte with oat milk");
    assert.deepEqual(checks(), [], "a decaf is offered to who refuses caffeine");
  },

  async what_was_refused_is_asked_when_it_is_added_from_the_menu() {
    serves({ "I can't have dairy": DECLINED, "no caffeine please": DECLINED });
    const cardOf_ = (id) => $("products").children[known().menu.products.findIndex(({ product_id }) => product_id === id)];
    const setsMilk = (id, words) => {
      const [select] = all(cardOf_(id), "select");
      select.value = all(select, "option").find(({ textContent }) => textContent === words).value;
    };
    const marks = () => basket().map(([, , , each]) => each);
    const milky = "Harbour Flat White has whole milk. Keep it?";
    addsOf("flat");
    assert.deepEqual([askedOf(), marks()], ["", [[]]], "nothing was refused");
    $("undo").fire("click");
    await types("I can't have dairy");
    // It is added as it was chosen, and said where the customer is, with the milk of the card.
    addsOf("flat");
    assert.deepEqual(quantities(), { "Harbour Flat White with whole milk": 1 });
    assert.equal(askedOf(), milky);
    assert.ok(textOf("basket-status").endsWith(milky), "it is read out too");
    assert.equal($("notices").parent, $("page-notices"), "in sight wherever on the page the button was");
    // One press takes it out again, and the focus goes back to the button that added it.
    $("left-out-away").fire("click");
    assert.deepEqual([basket(), askedOf()], [[], ""]);
    assert.equal(focused, all(cardOf_("flat"), "button")[0]);
    assert.equal(hasFocus(), true);
    // What does not have what was refused is added without a word.
    for (const [id, milk] of [["mint"], ["shot"], ["chai", "oat milk"], ["siesta", "no milk"]]) {
      if (milk) {
        setsMilk(id, milk);
      }
      addsOf(id);
      assert.equal(askedOf(), "", id);
    }
    assert.deepEqual(marks(), [[], [], [], []]);
    // A product that has no choice of milk is asked for in the words of the talk.
    addsOf("sunrise");
    assert.equal(askedOf(), "Sunrise Croissant is made with milk. Keep it?");
    // The basket says it at the line, also after another change, and once.
    setsQuantity(0, 2);
    assert.equal(askedOf(), "");
    $("basket-link").fire("click");
    assert.deepEqual(marks().at(-1), ["Sunrise Croissant is made with milk. Keep it?"]);
    removes(4);
    $("basket").close();
    await settled();
    addsOf("cookie");
    assert.notEqual(askedOf(), "");
    $("basket-link").fire("click");
    assert.equal(askedOf(), "", "the sheet has it at the line");
    assert.equal(marks().at(-1).length, 1);
    $("basket").close();
    await settled();
    assert.equal(askedOf(), "", "it was seen");
    // Without the label nothing is asked any more.
    await takesBack("no milk");
    assert.deepEqual(marks().flat(), []);
    $("undo").fire("click");
    addsOf("sunrise");
    assert.equal(askedOf(), "");
    $("undo").fire("click");
    // A label that goes while it is asked ends the question.
    await types("no caffeine please");
    addsOf("shot");
    assert.equal(askedOf(), "Lantern Espresso has caffeine. Keep it?");
    await takesBack("no caffeine");
    assert.deepEqual([askedOf(), marks().flat()], ["", []]);
    // Both at once are one question. Another milk, chosen in the basket, leaves what is still so.
    await types("I can't have dairy");
    await types("no caffeine please");
    while (basket().length) {
      removes(0);
    }
    addsOf("matcha");
    assert.equal(askedOf(), "Fern Matcha Latte has caffeine and whole milk. Keep it?");
    sets("milk", 0, "oat");
    assert.deepEqual(marks(), [["Fern Matcha Latte has caffeine. Keep it?"]]);
    // A decaf is offered to who refuses caffeine, so it is not asked about.
    addsOf("decaf");
    assert.equal(askedOf(), "");
    // An earlier order is not put back without a word either.
    replies[LIST] = listOf([paid({ lines: [{ ...lineOf("flat", { option: "whole" }), line_cents: 460 }] })]);
    await $("orders-link").fire("click");
    await settled();
    presses($("orders").children[0], "Again");
    await settled();
    assert.deepEqual(marks().at(-1), ["Harbour Flat White has caffeine and whole milk. Keep it?"]);
    // Nothing of it is left for the next user.
    $("basket").close();
    await settled();
    addsOf("brew");
    assert.notEqual(askedOf(), "");
    await logsOut();
    await logsIn("bob");
    assert.equal(askedOf(), "");
    addsOf("brew");
    assert.deepEqual([askedOf(), marks()], ["", [[]]]);
  },

  async a_refusal_after_the_product_was_added_is_asked_until_it_is_answered() {
    serves({ "I can't have dairy": DECLINED, "no caffeine please": DECLINED });
    const marks = () => basket().map(([, , , each]) => each);
    const opensAndCloses = async (look) => {
      $("basket-link").fire("click");
      look();
      $("basket").close();
      await settled();
    };
    const milky = "Sunrise Croissant is made with milk. Keep it?";
    addsOf("sunrise");
    assert.deepEqual([askedOf(), marks()], ["", [[]]]);
    await types("I can't have dairy");
    assert.equal(askedOf(), milky);
    assert.ok($("basket-status").said.includes(milky), "it is read out too");
    // The question is at the line, however often the basket is opened and whatever else is added.
    for (const id of ["mint", "dark"]) {
      await opensAndCloses(() => assert.deepEqual(marks()[0], [milky]));
      addsOf(id);
    }
    await opensAndCloses(() => assert.deepEqual(marks(), [[milky], [], []]));
    // Once the customer has said that it stays, it is asked no more, also after an undo.
    await opensAndCloses(() => {
      presses($("basket-lines").children[0], "Keep it");
      assert.deepEqual(marks(), [[], [], []]);
      assert.equal(hasFocus(), true, "the button is gone");
      setsQuantity(1, 2);
      $("undo-here").fire("click");
      assert.deepEqual(marks(), [[], [], []]);
    });
    assert.deepEqual(quantities(), { "Sunrise Croissant": 1, "Garden Mint Tea": 1, "Lantern Dark Roast": 1 });
    // Another refusal is another question, and so is the same one after it was taken back.
    await types("no caffeine please");
    assert.equal(askedOf(), "", "the croissant has none");
    assert.deepEqual(marks(), [[], [], ["Lantern Dark Roast has caffeine. Keep it?"]]);
    await takesBack("no milk");
    await takesBack("no caffeine");
    assert.deepEqual(marks().flat(), []);
    await types("I can't have dairy");
    assert.deepEqual(marks(), [[milky], [], []]);
    // The notice on the page has both answers, and the one that keeps it changes nothing else.
    addsOf("cookie");
    const before_ = quantities();
    $("left-out-keep").fire("click");
    assert.deepEqual([askedOf(), marks().at(-1), quantities()], ["", [], before_]);
    assert.equal(hasFocus(), true);
    addsOf("cookie");
    assert.equal(askedOf(), "", "the customer has said that it stays");
  },

  async a_typed_yes_or_no_answers_what_is_asked_of_a_product_from_the_menu() {
    const opened = countsOpenings();
    serves({ "I can't have dairy": DECLINED, "a mint tea": [200, { lines: [lineOf("mint")] }] });
    await types("I can't have dairy");
    const requests = sent.length;
    // While the notice is there.
    for (const no of ["no", "No, thanks."]) {
      addsOf("sunrise");
      await types(no);
      assert.deepEqual([basket(), askedOf(), mine()], [[], "", `You: ${no}`]);
      assert.match(told(), /aken back.*one Sunrise Croissant\./);
      assert.equal(focused, $("assistant-text"), "the customer is typing");
    }
    for (const yes of ["yes", "Yes, please.", "yes, keep it", "keep it"]) {
      addsOf("sunrise");
      assert.notEqual(askedOf(), "", yes);
      await types(yes);
      assert.deepEqual([askedOf(), basket()[0][3], quantities()], ["", [], { "Sunrise Croissant": 1 }], yes);
      assert.match(told(), /stays as it is|leave it so/);
      assert.equal($("assistant-said").textContent, told());
      assert.equal(focused, $("assistant-text"));
      removes(0);
    }
    // And after the customer has seen it in the basket.
    for (const [text, left] of [["no", { "Garden Mint Tea": 1 }], ["yes", { "Garden Mint Tea": 1, "Sunrise Croissant": 1 }]]) {
      addsOf("sunrise");
      if (!quantities()["Garden Mint Tea"]) {
        addsOf("mint");
      }
      $("basket-link").fire("click");
      $("basket").close();
      await settled();
      await types(text);
      assert.deepEqual(quantities(), left, text);
      assert.deepEqual(basket().flatMap(([, , , marks]) => marks), []);
    }
    assert.equal(sent.length, requests, "the barista has nothing to read in it");
    assert.equal(opened.times, 0);
    // Two such lines: a "no" does not say which, so the basket is shown, with a button for each.
    addsOf("cookie");
    addsOf("sunrise");
    await takesBack("no milk");
    await types("I can't have dairy");
    $("basket-link").fire("click");
    $("basket").close();
    await settled();
    const all_ = quantities();
    for (const text of ["no", "yes"]) {
      await types(text);
      assert.equal($("basket").open, true, text);
      assert.deepEqual(quantities(), all_);
      $("basket").close();
      await settled();
    }
    // Once the talk has gone on, a "no" answers what the talk asks, and takes nothing out.
    await types("a mint tea");
    const now = quantities();
    await types("no");
    assert.deepEqual(quantities(), now);
    assert.match(told(), /your basket|what you have|all you have/);
  },

  async a_product_that_a_card_added_is_kept_or_taken_out_with_a_word() {
    serves({ "I can't have dairy": DECLINED, "a wish": [200, { wish: { group: "bakery" }, marks: [], products: [{ ...lineOf("sunrise"), reason: "" }], more: 0, left_out: null }] });
    await types("a wish");
    press("Add Sunrise Croissant");
    const [, added] = turns();
    await types("I can't have dairy");
    assert.equal(askedOf(), "Sunrise Croissant is made with milk. Keep it?");
    await types("no");
    assert.deepEqual(basket(), []);
    assert.match(told(), /aken back.*Sunrise Croissant/, "it is said where the customer is");
    assert.doesNotMatch(told(added), /with it|else/, "what was undone offers nothing");
  },

  async a_typed_yes_keeps_what_an_order_is_asked_about() {
    const [one, two] = ["a croissant, I can't have milk", "some dark"];
    serves({
      [one]: [200, { lines: [lineOf("sunrise", { marks: ["milk"] })] }],
      [two]: [200, { lines: [lineOf("dark", { quantity: 3, marks: ["quantity"] })] }],
      "a cold brew, but I can't have caffeine": [200, { lines: [lineOf("brew")] }],
      yes: DECLINED,
    });
    for (const [text, name, quantity] of [[one, "Sunrise Croissant", 1], [two, "Lantern Dark Roast", 3], ["a cold brew, but I can't have caffeine", "Night Shift Cold Brew", 1]]) {
      await types(text);
      const asks_ = last();
      assert.equal(checks(asks_).length, 1);
      const requests = sent.length;
      await types("yes");
      assert.deepEqual([checks(asks_), sent.length], [[], requests], text);
      assert.match(told(), /stays as it is|leave it so/);
      const [, count, , marks] = basket().find(([each]) => each === name);
      assert.deepEqual([count, marks], [quantity, []], "and the basket asks no more");
      addsOf("mint");
      assert.deepEqual(wordsIn("checked", asks_), [], "after another change it is the basket's");
    }
    // The button beside "Take it out" does the same.
    while (basket().length) {
      removes(0);
    }
    await types(one);
    press("Keep it");
    assert.deepEqual([checks(), basket()[0][3], hasFocus()], [[], [], true]);
    assert.deepEqual(wordsIn("checked", last()), ["Sunrise Croissant it is."]);
    assert.ok(!offered(parts(last(), "check-row")[0]).some((each) => /^Keep/.test(each)));
    assert.ok($("assistant-said").textContent.includes("Sunrise Croissant it is."));
    // With nothing to answer, "yes" is a text like any other.
    const requests = asked(ASSISTANT).length;
    await types("yes");
    assert.equal(asked(ASSISTANT).length, requests + 1);
  },

  async a_question_about_a_refusal_goes_with_it_for_a_typed_order_too() {
    const flat = "a flat white";
    serves({
      "I can't have dairy": DECLINED,
      [flat]: [200, { lines: [lineOf("flat", { option: "whole" })] }],
      "a croissant, I can't have milk": [200, { lines: [lineOf("sunrise", { marks: ["milk"] })] }],
      "a cold brew, but I can't have caffeine": [200, { lines: [lineOf("brew")] }],
      "a doubt": [200, { lines: [lineOf("flat", { option: "whole", marks: ["milk"] })] }],
    });
    await types("I can't have dairy");
    await types(flat);
    const marked = () => basket().at(-1)[3].length;
    assert.deepEqual([checks().length, marked()], [1, 1]);
    await takesBack("no milk");
    assert.deepEqual([checks(), marked()], [[], 0]);
    for (const [text, label] of [["a croissant, I can't have milk", "no milk"], ["a cold brew, but I can't have caffeine", "no caffeine"]]) {
      await types(text);
      assert.equal(checks().length, 1);
      addsOf("mint"); // also when the basket was changed since
      assert.equal(checks().length, 1);
      await takesBack(label);
      assert.deepEqual([checks(), basket().flatMap(([, , , marks]) => marks)], [[], []], text);
      assert.ok(!offered().includes("Change it in the basket"), "there is nothing to change");
    }
    // What the server itself was not sure of is still to be checked.
    while (basket().length) {
      removes(0);
    }
    await types("I can't have dairy");
    await types("a doubt");
    await takesBack("no milk");
    assert.deepEqual([checks().length, marked()], [1, 1]);
  },

  async a_drink_that_has_no_milk_is_not_asked_about_its_milk() {
    const none = (marks) => [200, { lines: [lineOf("flat", { option: "none", marks })] }];
    serves({
      "a flat white without milk": none(["milk"]),
      "a flat white": none(["milk"]),
      "a flat white with oat milk, no dairy": none(["milk"]),
      "I can't have dairy": DECLINED,
    });
    for (const text of ["a flat white without milk", "a flat white"]) {
      await types(text);
      assert.deepEqual([checks(), basket()[0][3]], [[], []], text);
      assert.equal(basket()[0][0], "Harbour Flat White with no milk");
      press("Undo");
    }
    // Who asked for oat milk and gets none is still asked.
    await types("a flat white with oat milk, no dairy");
    assert.deepEqual(checks(), ["Harbour Flat White with no milk: is the milk right?"]);
  },

  async what_a_price_button_says_is_what_is_shown() {
    serves();
    const agrees = (words) => {
      const [, how, dollars] = words.match(/^(Under|Up to) \$(\d+)$/);
      const most = Number(dollars) * 100;
      assert.ok(shownIn().length, words);
      for (const { name, price_cents: cents } of shownIn()) {
        assert.ok(how === "Under" ? cents < most : cents <= most, `${words}: ${name} at ${cents}`);
      }
      assert.ok(labels().includes(`Remove up to $${dollars}.00`), "the label says the same");
    };
    for (const text of ["some beans", "something hot", "something iced"]) {
      await types(text);
      const words = offered().find((each) => /\$/.test(each) && !/^Remove/.test(each));
      await refines(words);
      agrees(words);
    }
    // The bag at exactly the price is among them.
    await types("some beans");
    await refines("Up to $15");
    assert.ok(shownIn().some(({ price_cents: cents }) => cents === 1500));
    assert.match(told(), /up to \$15/);
  },

  async a_decaf_is_never_said_to_be_without_caffeine() {
    serves();
    const says = async (text, words) => {
      await types(text);
      assert.ok(told().toLowerCase().startsWith(words), told());
      assert.ok($("assistant-said").textContent.startsWith(told()), "and so it is read out");
      if (shownIn().some(({ facts }) => facts.caffeine === "decaf")) {
        assert.match(told(), /decaf/i);
      }
    };
    await says("a little sweet, no caffeine", "decaf and a little sweet.");
    await says("something hot, no caffeine", "hot and decaf or without caffeine.");
    await says("iced, no caffeine", "iced and without caffeine.");
  },

  async a_typed_no_answers_the_question_that_was_asked() {
    const opened = countsOpenings();
    const [one, two] = ["a croissant, I can't have milk", "a croissant and a mint tea, no milk"];
    const croissant = lineOf("sunrise", { marks: ["milk"] });
    serves({
      [one]: [200, { lines: [croissant] }],
      [two]: [200, { lines: [croissant, lineOf("mint")] }],
      "some dark": [200, { lines: [lineOf("dark", { quantity: 3, marks: ["quantity"] })] }],
      both: [200, { lines: [croissant, lineOf("dark", { marks: ["product"] })] }],
      "a mint tea": [200, { lines: [lineOf("mint")] }],
    });
    for (const no of ["no", "No.", "no, thanks"]) {
      await types(one);
      assert.deepEqual(checks(), ["Sunrise Croissant is made with milk. Keep it?"]);
      await types(no);
      assert.deepEqual(basket(), [], no);
      assert.match(told(), /^(?:Also t|T)aken back.*Sunrise Croissant/, no);
      assert.equal(focused, $("assistant-text"), "the customer is typing");
    }
    await types(two);
    await types("no");
    assert.deepEqual(quantities(), { "Garden Mint Tea": 1 });
    // After a change by hand it is taken out all the same, and that change stays.
    await types(one);
    setsQuantity(0, 2);
    await types("no");
    assert.deepEqual(quantities(), { "Garden Mint Tea": 2 });
    assert.match(told(), /Sunrise Croissant/);
    // Where a "no" does not say what to change, that is asked, and nothing is changed or opened.
    for (const text of ["some dark", "both"]) {
      await types(text);
      const before_ = basket();
      const requests = sent.length;
      await types("no");
      assert.deepEqual(basket(), before_, text);
      assert.equal(sent.length, requests);
      assert.match(told(), /choose/i);
      $("undo").fire("click");
    }
    assert.equal(opened.times, 0);
    // With nothing to check it is the end of the order.
    await types("a mint tea");
    await types("no");
    assert.equal(opened.times, 1);
  },

  async a_typed_no_takes_out_only_what_the_text_added() {
    const one = "a croissant, I can't have milk";
    serves({ [one]: [200, { lines: [lineOf("sunrise", { marks: ["milk"] })] }] });
    const has = (croissants, teas) => assert.deepEqual(quantities(), {
      ...(croissants ? { "Sunrise Croissant": croissants } : {}), ...(teas ? { "Garden Mint Tea": teas } : {}),
    });
    addsOf("sunrise");
    addsOf("sunrise");
    await types(one);
    has(3);
    await types("no");
    has(2);
    // The same when the basket was changed since: before the text or after it, what a press added stays.
    await types(one);
    addsOf("mint");
    addsOf("sunrise");
    has(4, 1);
    const asks_ = last();
    await types("no");
    has(3, 1);
    assert.match(told(), /aken back.*one Sunrise Croissant\./);
    assert.deepEqual([checks(asks_), basket()[0][3]], [[], []], "it was answered");
    $("undo").fire("click");
    has(4, 1);
    // With all of it by hand taken away already, there is no more to take than there is.
    removes(0);
    await types(one);
    addsOf("mint");
    await types("no");
    has(0, 2);
  },

  async a_typed_no_to_an_offer_does_not_end_the_order() {
    const opened = countsOpenings();
    const riddle = "is it organic?";
    serves({ [riddle]: DECLINED, "a mint tea": [200, { lines: [lineOf("mint")] }] });
    await types("a mint tea");
    const questions = [];
    for (let times = 0; times < 3; times += 1) {
      await types(riddle);
      questions.push(question());
      const requests = sent.length;
      await types("no");
      assert.match(told(), /what would you like|what can I look for|What else comes to mind/);
      assert.equal(sent.length, requests);
      await types(riddle);
      questions.push(question());
    }
    for (const each of ["Is it one of these?", "Which of these comes closest?"]) {
      assert.ok(questions.some((asked_) => asked_.includes(each)), each);
    }
    // So is a "no" to the products that were shown: "How about these?"
    await types("something hot");
    await types("No, thanks.");
    assert.match(told(), /would you like|look for|comes to mind/);
    assert.equal(opened.times, 0);
    // Once more, and it is the end; and so it is after what was added.
    await types("no");
    assert.equal(opened.times, 1);
    await types("a mint tea");
    await types("no");
    assert.equal(opened.times, 2);
  },

  async the_basket_opens_with_the_function_of_checkout() {
    // Here nothing stands in for it. While the page has no sheet there is nothing to open, and this
    // scenario proves only that; it uses the sheet as soon as the page has one.
    if (!hasSheet()) {
      assert.equal(page.openBasket, undefined, "a page without a sheet cannot open it");
      return;
    }
    const opens = async (how) => {
      assert.equal($("basket").open, false);
      await how();
      assert.equal($("basket").open, true);
      $("basket").close();
      await settled();
    };
    replies[ASSISTANT] = [200, { lines: [line("dark", 2, ["quantity"])] }];
    await types("some dark roast");
    await opens(() => press("That’s all"));
    adds("mug");
    await opens(() => press("Change it in the basket"));
    await opens(() => types("that's all"));
    assert.equal(asked(ORDER).length, 0, "nothing is ordered by it");
  },

  async a_quantity_that_fits_in_part_is_said_as_it_is() {
    for (let times = 0; times < 5; times += 1) {
      adds("dark");
    }
    replies[ASSISTANT] = [200, { lines: [line("dark", 2, ["quantity"])] }];
    await types("some dark roast");
    picks(last(), "Quantity of Dark Roast", "10");
    assert.equal(quantities()["Dark Roast"], 10);
    assert.match(told(), /^Five Dark Roasts\./);
    assert.deepEqual(wordsIn("checked", last()), ["Dark Roast: five it is."]);
    assert.equal(picker(last(), "Quantity of Dark Roast").value, "5");
    assert.match(checks().join(), /at most 10 of each product/);
  },

  async what_does_not_fit_the_new_label_goes_at_once() {
    replies[ASSISTANT] = wished({ wish: { served: "hot" }, products: [found("flat", "whole")] });
    await types("something hot");
    const slow = later(ASSISTANT);
    await refines("Iced instead");
    assert.deepEqual(labels(), ["Remove iced"]);
    assert.deepEqual([cards(), told(), thinking()], [[], "", true]);
    slow.answer(DOWN);
    await settled();
    assert.deepEqual([cards().length, thinking()], [1, false], "without an answer all is as it was");
    assert.match(told(), /^Hot\./);
    const next = later(ASSISTANT);
    await refines("No caffeine");
    assert.deepEqual([labels(), standing(), cards()], [["Remove hot"], ["Remove no caffeine"], []]);
    next.answer(wished({ wish: { served: "hot", caffeine: "no" }, products: [found("mint")] }));
    await settled();
    assert.deepEqual([cards().length, thinking()], [1, false]);
  },

  async a_milk_that_the_shop_does_not_have_is_said() {
    replies[ASSISTANT] = [200, { refusal: "unknown_option", reason: "The order asks for a product in a way that this shop does not make it." }];
    await types("a flat white with normal milk");
    // It may be a product without any choice of milk, so no milk is named.
    assert.equal(told(), "I cannot make it with that milk.");
    assert.equal(question(), "Which of these comes closest?");
  },

  async that_s_all_opens_the_basket_and_orders_nothing() {
    const opened = countsOpenings();
    await types("That's all.");
    assert.equal(told(), "Your basket is still empty. What would you like?");
    assert.equal(opened.times, 0);
    replies[ASSISTANT] = [200, { lines: [line("mug", 1, [])] }];
    await types("a mug");
    press("That’s all");
    press("That’s all", last(), { detail: 2 });
    assert.equal(opened.times, 1);
    const requests = sent.length;
    for (const [at, text] of ["That's all", "that’s it, thanks!", "No, thanks.", "no", "No thank you", "nothing else", "Checkout", "that is all"].entries()) {
      await types(text);
      assert.equal(opened.times, at + 2, text);
      assert.equal(told(), at % 2 ? "This is what you have." : "Here is your basket.");
      assert.equal($("assistant-text").value, "");
    }
    assert.equal(sent.length, requests, "nothing is asked, ordered or paid");
    assert.deepEqual(quantities(), { "Stoneware Mug": 1 });
    // Whatever says more is the barista's to read.
    replies[ASSISTANT] = wished();
    for (const text of ["no milk", "that's all the milk I want", "nothing else iced?", "is that all"]) {
      await types(text);
      assert.equal(asked(ASSISTANT).filter(({ body }) => body.text).at(-1).body.text, text);
    }
    assert.equal(opened.times, 9);
  },

  async each_mark_is_said_beside_a_control_that_changes_it() {
    const rows = () => parts(last(), "check-row");
    const answers = async (...lines) => {
      replies[ASSISTANT] = [200, { lines }];
      await types("what I want");
      for (const each of checks()) {
        assert.ok(wordCount(each) <= LONGEST_CHECK, each);
        assert.ok($("assistant-said").textContent.includes(each), "it is read out too");
      }
      assert.equal(rows().length, checks().length);
    };
    adds("mug");
    // The quantity: chosen here, it is one change with the rest of the answer.
    await answers(line("dark", 4, ["quantity"]), line("cookie", 1, []));
    assert.deepEqual(checks(), ["Dark Roast: is 4 the right number?"]);
    picks(rows()[0], "Quantity of Dark Roast", "2");
    assert.deepEqual(quantities(), { "Stoneware Mug": 1, "Dark Roast": 2, "Ginger Cookie": 1 });
    assert.deepEqual([checks(), basket()[1][3]], [[], []], "the customer has chosen it now");
    assert.equal(told(), "Two Dark Roasts and one Ginger Cookie. Anything else?");
    assert.equal($("assistant-said").textContent, told());
    assert.equal(focused, picker(last(), "Quantity of Dark Roast"), "and can choose again");
    picks(last(), "Quantity of Dark Roast", "3");
    assert.equal(quantities()["Dark Roast"], 3);
    press("Undo");
    assert.deepEqual(quantities(), { "Stoneware Mug": 1 });
    // The milk.
    await answers(line("flat", 1, ["milk"], "whole"));
    assert.deepEqual(checks(), ["Flat White with whole milk: is the milk right?"]);
    picks(rows()[0], "Milk of Flat White", "oat milk");
    assert.deepEqual(basket()[1], ["Flat White with oat milk", 1, "$4.60", []]);
    assert.equal(told(), "One Flat White with oat milk. Anything with it?");
    press("Undo");
    // A product that has no choice of milk, and one that the text does not name, can be taken out.
    priced("cookie").facts.milk = "yes"; // as on the real menu: the page holds the same facts
    await answers(line("cookie", 1, ["milk"]), line("mint", 1, ["milk"]), line("dark", 1, ["product"]));
    assert.deepEqual(checks(), [
      "Ginger Cookie is made with milk. Keep it?",
      "No milk comes with Mint Tea. Is that right?",
      "Dark Roast: is that what you meant?",
    ]);
    press("Take it out", rows()[0]);
    assert.deepEqual(quantities(), { "Stoneware Mug": 1, "Mint Tea": 1, "Dark Roast": 1 });
    assert.equal(focused.textContent, told(), "the focus is not lost with the button");
    press("Take it out", rows()[1]);
    press("Take it out", rows()[0]);
    assert.deepEqual(quantities(), { "Stoneware Mug": 1 });
    assert.match(told(), /^Taken back: one Mint Tea\./, "with nothing left it is as an Undo");
    // Another product, and one that is missing.
    await answers({ ...line("siesta", 1, ["missing", "which"], "whole"), others: ["decaf"] });
    assert.deepEqual(checks(), ["Did you mean Decaf Latte, or something else?", "Did I miss something? Tell me what else you would like."]);
    assert.deepEqual(offered(rows()[0]), ["Take Decaf instead of Decaf Latte with whole milk"]);
    press("Write it", rows()[1]);
    assert.equal(focused, $("assistant-text"));
    // After another change the basket is the place to change it, and what was changed there is not said any more.
    const opened = countsOpenings();
    await answers(line("dark", 2, ["quantity"]), line("flat", 1, ["milk"], "whole"));
    adds("mug");
    assert.equal(checks().length, 2);
    assert.deepEqual(rows().flatMap((each) => [...offered(each), ...all(each, "label").filter(({ hidden }) => !hidden)]), []);
    press("Change it in the basket");
    assert.equal(opened.times, 1);
    setsQuantity(2, 1);
    assert.deepEqual(checks(), ["Flat White with whole milk: is the milk right?"]);
    removes(3);
    assert.deepEqual(checks(), []);
    assert.equal(offered().includes("Change it in the basket"), false);
  },

  async a_milk_for_which_there_is_no_room_leaves_the_answer_as_it_was() {
    for (const each of ["dark", "medium", "decaf"]) {
      adds(each);
    }
    adds("flat", "whole milk");
    adds("mug");
    replies[ASSISTANT] = [200, { lines: [line("flat", 1, ["milk"], "whole")] }];
    await types("a flat white");
    assert.equal(quantities()["Flat White with whole milk"], 2);
    picks(last(), "Milk of Flat White", "oat milk");
    assert.equal(quantities()["Flat White with whole milk"], 2);
    assert.equal(picker(last(), "Milk of Flat White").value, "whole");
    assert.match(checks().join(), /at most 5 different products.*Flat White with oat milk/);
    assert.match(checks().join(), /is the milk right/, "that is still to be checked");
    press("Undo");
    assert.equal(quantities()["Flat White with whole milk"], 1);
  },

  async a_text_that_cannot_be_used_is_answered_with_one_question() {
    const reason = "The barista found no order in your text. Name products of this shop, with how many of each, or add the products yourself.";
    replies[ASSISTANT] = [200, { refusal: "declined", reason }];
    await types("is your coffee organic?");
    assert.equal(told(), "", "a long reason is no answer at a counter");
    assert.equal(question(), "I did not get that. Which of these comes closest?");
    assert.equal($("assistant-said").textContent, question());
    assert.deepEqual(offered(), ["Something hot", "Something iced", "Something strong", "Something without caffeine"]);
    assert.equal($("assistant-text").value, "is your coffee organic?", "it can be worded anew");
    replies[ASSISTANT] = wished({ wish: { strength: "strong" }, products: [found("brew")] });
    await refines("Something strong");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { wish: { strength: "strong" } }, "the model is not asked");
    assert.equal(mine(), "You: Something strong");
    assert.equal(cards().length, 1);
    // A short reason says what was wrong, and the question comes after it.
    replies[ASSISTANT] = [200, { refusal: "unknown_product", reason: "The order names a product that this shop does not sell." }];
    await types("a blueberry muffin");
    assert.equal(told(), "The order names a product that this shop does not sell.");
    assert.equal(question(), "Which of these comes closest?");
    assert.equal($("assistant-said").textContent, `${told()} ${question()}`);
    // What the text refuses is not offered, though the barista could not use it.
    replies[ASSISTANT] = [200, { refusal: "declined", reason }];
    await types("I can't stand milk, what do you have?");
    replies[ASSISTANT] = wished({ wish: { served: "hot", milk: "no" }, products: [found("mint")] });
    await refines("Something hot");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { wish: { served: "hot", milk: "no" } });
  },

  async a_new_turn_is_brought_into_sight_in_the_talk_and_takes_no_focus() {
    const model = later(ASSISTANT);
    focused = null;
    await types("something warm");
    assert.deepEqual(brought, [[$("assistant"), "start"]], "the talk is brought below the header, with its field");
    last().high = 700; // more than the box of 300 has room for
    model.answer(wished());
    await settled();
    assert.equal(rolled(), 0, "the answer is seen from its start");
    replies[ASSISTANT] = wished(); // the products are gone until the next ones come
    await removesLabel("mild");
    assert.equal(rolled(), 0);
    const button = focused;
    press("Add Mint Tea");
    await settled();
    assert.equal(rolled(), 500, "no further than for all of what was added, so the products stay in sight");
    assert.equal(focused, button);
    assert.equal(brought.length, 1, "a press moves the page no more than an answer does");
    // What was said before keeps its elements, so nothing that has the focus is taken off the page.
    const [first] = turns();
    const next = later(ASSISTANT);
    await types("something else");
    assert.equal(turns()[0], first);
    assert.equal(rolled(), 600, "a message that is waited for stands at the end");
    // It takes long, so the line with Stop comes, which leaves the talk less room; then the answer.
    TALK.height = 240;
    assert.equal(await waitsFor(6000), true);
    assert.equal(rolled(), 660, "it stays in sight");
    TALK.height = 300;
    last().high = 400;
    next.answer(wished());
    await settled();
    assert.equal(rolled(), 800, "its start is at the top");
    // The question about what was refused stands on the page, over the upper part of the talk.
    TALK.covered = 60;
    await settled();
    assert.equal(rolled(), 740, "its start is seen below that");
    $("basket-link").fire("click"); // the sheet has the notices now, and covers nothing of the talk
    await settled();
    assert.equal(rolled(), 800);
    $("basket").close();
    TALK.covered = 0;
    await settled();
    assert.equal(rolled(), 800);
    // Where the customer's own words fill all of a low talk, the answer is seen from its start.
    TALK.height = 60;
    await settled();
    assert.deepEqual([rolled(), $("assistant-newest").hidden], [840, true]);
    assert.ok(brought.every(([element]) => element === $("assistant")), "nothing in the talk moves the page");
  },

  async what_the_customer_reads_stays_and_a_button_leads_to_the_newest_message() {
    replies[ASSISTANT] = wished();
    const newest = $("assistant-newest");
    await types("something warm");
    turns()[0].high = 500;
    await types("something hot");
    turns()[1].high = 500;
    const model = later(ASSISTANT);
    await types("something mild");
    assert.deepEqual([rolled(), newest.hidden], [800, true]);
    // They scroll up to read the second answer, and what they wait for comes.
    scrolls(560);
    assert.equal(newest.hidden, false, "it is out of sight by now");
    turns()[2].high = 600;
    model.answer(wished());
    await settled();
    assert.deepEqual([rolled(), newest.hidden], [560, false], "what they read is not moved");
    // Something above it has another height now: it stands where it stood.
    turns()[0].high = 450;
    await settled();
    assert.equal(rolled(), 510);
    // A little of it is no sight of it, and its beginning is.
    scrolls(640);
    assert.equal(newest.hidden, false);
    scrolls(760);
    assert.equal(newest.hidden, true);
    scrolls(0);
    const had = brought.length;
    newest.focus();
    newest.fire("click");
    assert.deepEqual([rolled(), newest.hidden], [950, true]);
    assert.deepEqual([focused, hasFocus()], [$("assistant-talk-region"), true], "the button is gone");
    assert.equal(brought.length, had, "the page is not moved");
    // Who sends a message goes there with it.
    scrolls(0);
    await types("something hot");
    assert.deepEqual([rolled(), newest.hidden], [1350, true]);
    // Further down in a long answer is no place that it is led away from.
    turns()[3].high = 900;
    await settled();
    scrolls(1900);
    turns()[3].high = 950;
    await settled();
    assert.deepEqual([rolled(), newest.hidden], [1900, true]);
  },

  async a_press_in_an_older_answer_moves_no_page_and_what_came_of_it_is_seen() {
    replies[ASSISTANT] = wished();
    await types("something warm");
    turns()[0].high = 500;
    for (const text of ["something hot", "something mild"]) {
      await types(text);
      last().high = 400;
    }
    await settled();
    const [first] = turns();
    scrolls(100);
    brought.length = 0;
    const [button] = all(cards(first)[2], "button");
    button.focus();
    press("Add Mint Tea", first);
    await settled();
    assert.deepEqual([rolled(), brought, focused], [100, [], button], "its card is where it was");
    assert.match(cards(first)[2].textContent, /1 in your basket/);
    assert.equal(turns().length, 4);
    assert.equal($("assistant-newest").hidden, false, "what was said of it is one press away");
    // A label chooses again: the answer is seen from its start, wherever the talk was.
    scrolls(200);
    replies[ASSISTANT] = wished({ wish: { served: "hot", max_cents: 500 } });
    await removesLabel("mild", first);
    assert.deepEqual([rolled(), brought], [0, []]);
    assert.equal(focused.textContent, "Remove up to $5.00");
    assert.equal(mayScroll, false, "after a click the browser does not move the page to the next label");
    // With the keyboard, the label that has the focus is not left out of sight below the products.
    keyed = true;
    replies[ASSISTANT] = wished({ wish: { served: "hot" } });
    await removesLabel("up to $5.00", first);
    assert.equal(focused.textContent, "Remove hot");
    assert.deepEqual([rolled(), brought], [264, []], "nor under the button for the newest message");
    assert.equal(mayScroll, true, "and in a low window the browser brings it into sight on the page");
  },

  async a_refusal_whose_question_takes_room_on_the_page_leaves_the_field_in_its_place() {
    serves({ "I am allergic to dairy": DECLINED, "what else is there?": DECLINED });
    addsOf("sunrise");
    brought.length = 0;
    await types("I am allergic to dairy");
    assert.match(askedOf(), /milk\. Keep it\?$/);
    // Once for the message, and once more below the question, which not every browser makes up for.
    assert.deepEqual(brought, [[$("assistant"), "start"], [$("assistant"), "start"]]);
    await types("what else is there?");
    assert.equal(brought.length, 3, "a text that refuses nothing moves it once");
  },

  async the_header_leads_back_to_the_field_of_the_barista() {
    for (const text of ["", "something warm"]) {
      if (text) {
        replies[ASSISTANT] = wished();
        await types(text);
      }
      focused = $("basket-link");
      brought.length = 0;
      let kept = false;
      $("nav-barista").fire("click", { preventDefault() { kept = true; } });
      assert.deepEqual([brought, focused], [[[$("assistant"), "start"]], $("assistant-text")]);
      assert.equal(kept, true, "the browser does not go somewhere else as well");
    }
  },

  async one_press_begins_a_new_talk_and_the_basket_stays() {
    const [begin, dairy] = [$("assistant-new"), "I can't have dairy"];
    const milky = "Sunrise Croissant is made with milk. Keep it?";
    serves({ [dairy]: DECLINED });
    const serving = replies[ASSISTANT];
    assert.equal(begin.hidden, true, "there is no talk yet");
    addsOf("sunrise");
    await types(dairy);
    addsOf("mint");
    addsOf("sunrise");
    assert.equal(askedOf(), milky);
    const before_ = JSON.stringify(basket());
    await types("something hot");
    $("assistant-text").value = "not sent yet";
    begin.focus();
    begin.fire("click");
    await settled();
    assert.deepEqual([turns().length, standing(), $("assistant-examples").hidden, begin.hidden], [0, [], false, true]);
    assert.deepEqual([$("assistant-talk-region").hidden, $("assistant-newest").hidden], [true, true]);
    assert.equal($("assistant-text").value, "not sent yet", "what is being written is no part of the old talk");
    assert.deepEqual([focused, hasFocus()], [$("assistant-text"), true], "the button is gone");
    assert.match($("assistant-said").textContent, /new talk/i);
    // The basket is as it was, with what nobody has answered yet, and its last change can be undone.
    assert.equal(JSON.stringify(basket()), before_);
    assert.deepEqual([askedOf(), basket()[0][3]], [milky, [milky]]);
    $("undo").fire("click");
    assert.deepEqual(quantities(), { "Sunrise Croissant": 1, "Garden Mint Tea": 1 });
    assert.deepEqual(basket()[0][3], [milky]);
    presses($("basket-lines").children[0], "Keep it");
    assert.deepEqual(basket()[0][3], []);
    // Nothing that was refused or shown before counts for the next text.
    await types("something hot");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { text: "something hot" });
    assert.ok(withCowsMilk().length);
    addsOf("cookie");
    assert.equal(askedOf(), "");
    // What was kept is asked again once it is refused anew, as after its label was pressed.
    await types(dairy);
    assert.deepEqual(basket()[0][3], [milky]);
    await takesBack("no milk");
    assert.deepEqual(basket().flatMap(([, , , marks]) => marks), []);
    // An answer that is awaited is given up, and one that comes late changes nothing.
    for (const late of [[200, { lines: [lineOf("dark")] }], [200, { refusal: "declined", reason: LONG }], DOWN, LOST]) {
      const had = JSON.stringify(basket());
      const model = later(ASSISTANT);
      await types("something hot");
      $("assistant-text").value = "";
      begin.fire("click");
      assert.deepEqual([$("assistant-button").disabled, $("assistant-waiting").hidden, $("assistant-status").textContent], [false, true, ""]);
      const said = $("assistant-said").textContent;
      model.answer(late);
      await settled();
      assert.deepEqual([turns().length, JSON.stringify(basket()), $("assistant-text").value], [0, had, ""]);
      assert.deepEqual([$("assistant-said").textContent, $("message").hidden], [said, true]);
    }
    // Nor does one to a label or to a press for a wish.
    for (const work of [(turn) => press("Iced instead", turn), () => press("Something sweet")]) {
      for (const fails of [false, true]) {
        replies[ASSISTANT] = serving;
        await types("something hot");
        const turn = last();
        press("Add Harbour Flat White", turn);
        const model = later(ASSISTANT);
        work(turn);
        await settled();
        begin.fire("click");
        const said = $("assistant-said").textContent;
        model.answer(fails ? DOWN : serving({ wish: { group: "bakery" } }));
        await settled();
        assert.deepEqual([turns().length, $("assistant-said").textContent], [0, said]);
        replies[ASSISTANT] = serving;
        await types("something hot");
        assert.deepEqual(asked(ASSISTANT).at(-1).body, { text: "something hot" }, "nothing of it is sent as shown");
        begin.fire("click");
      }
    }
  },

  async a_typed_yes_does_not_answer_a_question_from_before_the_new_talk_was_begun() {
    // The basket was looked at when the talk had one turn. The new one has as many again, and the
    // customer has not seen the question since.
    const dairy = "I can't have dairy";
    serves({ [dairy]: DECLINED, yes: DECLINED, "a mint tea": [200, { lines: [lineOf("mint")] }] });
    await types(dairy);
    addsOf("sunrise");
    addsOf("mint");
    $("basket-link").fire("click");
    $("basket").close();
    await settled();
    $("assistant-new").fire("click");
    await types("something hot");
    const requests = asked(ASSISTANT).length;
    await types("yes");
    assert.equal(asked(ASSISTANT).length, requests + 1, "it is for the barista to read");
    assert.deepEqual(basket()[0][3], ["Sunrise Croissant is made with milk. Keep it?"]);
  },

  async a_payment_that_goes_on_is_not_touched_by_a_new_talk() {
    replies[ASSISTANT] = [200, { lines: [line("ground", 1, [])] }];
    await types("some ground coffee");
    servePaid(paid(GOING, 0, 0));
    await pays();
    assert.equal(face(), "result");
    $("basket").close();
    await settled();
    assert.equal(textOf("basket-link"), "Paying, empty");
    $("assistant-new").fire("click");
    await settled();
    assert.equal(textOf("basket-link"), "Paying, empty");
    answersWith(paid());
    await settled();
    assert.equal(textOf("basket-link"), "Paid, empty");
    assert.equal(asked(CONFIRM).length, 1);
    $("basket-link").fire("click");
    assert.equal(outcome()[0], "Paid");
  },

  async nothing_of_the_talk_is_left_for_the_next_user() {
    replies[ASSISTANT] = wished({ wish: { served: "hot", milk: "no", caffeine: "no" }, products: [found("flat", "oat"), found("mint")] });
    await types("something hot, no milk");
    press("Add Mint Tea");
    assert.equal($("assistant-art").hidden, true, "the picture is for a start");
    assert.equal($("assistant-never").hidden, false, "that it never pays is said from now on");
    const model = later(ASSISTANT);
    await types("one more");
    assert.equal(await waitsFor(6000), true);
    await logsOut();
    model.answer(wished());
    await logsIn("bob");
    assert.equal(turns().length, 0);
    assert.deepEqual([$("assistant-art").hidden, $("assistant-examples").hidden, $("assistant-talk-region").hidden], [false, false, true]);
    assert.equal($("assistant-never").hidden, true);
    assert.deepEqual(standing(), []);
    assert.deepEqual([$("assistant-waiting").hidden, thinking()], [true, false]);
    assert.equal($("assistant-clock").textContent, "");
    // What alice refused and what she was shown is not sent for bob.
    replies[ASSISTANT] = [200, { lines: [line("mug", 1, [])] }];
    await types("a mug");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { text: "a mug" });
    replies[ASSISTANT] = wished({ wish: { group: "bakery" }, products: [found("cookie")] });
    await refines("Something sweet");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { wish: { group: "bakery" } });
  },

  async a_wish_is_answered_with_products_and_adds_nothing() {
    adds("mug");
    replies[ASSISTANT] = wished({ more: 2 });
    await types("something warm, not too strong, under $5");
    assert.match(mine(), /something warm, not too strong, under \$5$/);
    assert.deepEqual(labels(), ["Remove hot", "Remove mild", "Remove up to $5.00"], "what was understood");
    assert.equal(told(), "Hot, mild and under $5. I’d go for one of these.");
    assert.equal(cards().length, 3);
    for (const [at, [name, price]] of [["Flat White", "$4.60"], ["Decaf Latte", "$4.70"], ["Mint Tea", "$3.50"]].entries()) {
      const card = cards()[at];
      for (const words of [name, price, "Hot, mild"]) {
        assert.ok(card.textContent.includes(words), words);
      }
      assert.equal(all(card, "svg").length, 1, "a drawing");
      assert.equal(all(card, "button").length, 1, "one button");
    }
    assert.equal(all(cards()[0], "button")[0].textContent, "Add Flat White with whole milk");
    // The reply has only the number of the others, so nothing could show them: they are not spoken of.
    assert.doesNotMatch(last().textContent, /more like/);
    // One message for a screen reader, with what was found.
    assert.deepEqual($("assistant-said").said, [`${told()} Flat White with whole milk, Decaf Latte with whole milk and Mint Tea.`]);
    assert.deepEqual(quantities(), { "Stoneware Mug": 1 }, "nothing is added before a press");
    assert.equal($("undo").hidden, false, "and the last change is still the mug");
    // Every field of a wish has a label in the menu's words.
    replies[ASSISTANT] = wished({
      wish: { group: "tea", served: "iced", strength: "medium", caffeine: "no", milk: "no", sweetness: "little", max_cents: 1000 },
    });
    await types("something");
    assert.deepEqual(labels().map((each) => each.replace("Remove ", "")), [
      "Tea and other drinks", "iced", "medium strength", "a little sweet", "up to $10.00",
    ]);
    assert.deepEqual(standing(), ["Remove no caffeine", "Remove no milk"], "what is left out has its label above the field");
    assert.equal(turns().length, 2, "what was said before stays");
    // And so has every value of ADR 0014, Table 7: the server may read any of them from the text.
    for (const [field, values] of Object.entries({
      group: { coffee: "Coffee", tea: "Tea and other drinks", bakery: "Bakery", beans: "Beans and gear" },
      served: { hot: "hot", iced: "iced" },
      strength: { mild: "mild", medium: "medium strength", strong: "strong" },
      caffeine: { yes: "with caffeine", no: "no caffeine" },
      milk: { yes: "with milk", no: "no milk", oat: "oat milk" },
      sweetness: { no: "not sweet", little: "a little sweet", sweet: "sweet" },
    })) {
      for (const [value, words] of Object.entries(values)) {
        replies[ASSISTANT] = wished({ wish: { [field]: value } });
        await types("something");
        const isAbove = value === "no" && field !== "sweetness";
        assert.deepEqual(isAbove ? standing().filter((each) => each.endsWith(words)) : labels(), [`Remove ${words}`], `${field} ${value}`);
      }
    }
    assert.equal(asked(ORDER).length, 0);
  },

  async the_nearest_products_are_not_shown_as_a_fit() {
    replies[ASSISTANT] = wished({
      wish: { served: "hot", milk: "oat", max_cents: 100 }, marks: ["price"], products: [found("flat", "oat")], left_out: "max_cents",
    });
    await types("something warm with oat milk under a dollar");
    assert.equal(told(), "Nothing is quite that. Closest, if it may cost more than $1:");
    assert.deepEqual(labels(), ["Remove hot", "Remove oat milk", "Remove up to $1.00, left out"]);
    assert.match($("assistant-said").textContent, /Nothing is quite that.*Flat White with oat milk/);
    // Each field that can be left out is named, by what was asked for.
    const wish = { group: "coffee", served: "hot", strength: "mild", sweetness: "sweet", max_cents: 500 };
    for (const [left_out, named_] of Object.entries({
      sweetness: "need not be sweet", strength: "need not be mild", served: "need not be hot", group: "need not be coffee", max_cents: "may cost more than $5",
    })) {
      const before = told();
      replies[ASSISTANT] = wished({ wish, left_out });
      await types("something warm");
      const [, how, rest] = told().match(/^(Nothing is quite that\. Closest|Not quite on the menu\. Close), if it (.*):$/);
      assert.equal(rest, named_);
      assert.ok(!before.startsWith(how), "other words than just before");
    }
    replies[ASSISTANT] = wished({ products: [] });
    await types("something warm");
    assert.match(told(), /^I have nothing like that/);
    assert.equal(cards().length, 0);
    assert.deepEqual(basket(), []);
  },

  async a_highest_price_that_was_not_understood_can_be_set() {
    const unsure = "Which highest price did you mean? I have used none.";
    replies[ASSISTANT] = wished({ wish: { served: "hot" }, marks: ["price"] });
    await types("something warm, not over 4 or 5");
    assert.deepEqual(checks(), [unsure]);
    assert.ok(wordCount(unsure) <= LONGEST_CHECK);
    assert.ok($("assistant-said").textContent.includes(unsure));
    const [row] = parts(last(), "check-row");
    assert.deepEqual(offered(row), ["Up to $5"]);
    assert.equal(offered().filter((each) => each === "Up to $5").length, 1, "it is there once");
    // Another choice does not make the price understood; a price does.
    replies[ASSISTANT] = wished({ wish: { served: "iced" } });
    await refines("Iced instead");
    assert.deepEqual(checks(), [unsure]);
    replies[ASSISTANT] = wished({ wish: { served: "iced", max_cents: 500 } });
    press("Up to $5", row);
    await settled();
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { wish: { served: "iced", max_cents: 500 } });
    assert.deepEqual(checks(), []);
  },

  async a_product_of_the_barista_is_added_with_one_press() {
    replies[ASSISTANT] = wished({ products: [found("flat", "oat"), found("mint")] });
    await types("something warm with oat milk");
    const [flat, mint] = cards();
    presses(flat, "Add");
    assert.deepEqual(quantities(), { "Flat White with oat milk": 1 }, "with the milk that was asked for");
    assert.match($("assistant-said").textContent, /One Flat White with oat milk/);
    assert.match(flat.textContent, /1 in your basket/);
    // The second click of a double click adds nothing; another press does.
    presses(mint, "Add", { detail: 1 });
    presses(mint, "Add", { detail: 2 });
    assert.equal(quantities()["Mint Tea"], 1);
    presses(mint, "Add", { detail: 1 });
    assert.equal(quantities()["Mint Tea"], 2);
    assert.match(mint.textContent, /2 in your basket/);
    // Another milk is chosen on the card, without a dialog, and a product without any offers none.
    assert.equal(picker(flat, "Milk of Flat White").value, "oat", "what the card has");
    assert.equal(picker(mint, "Milk"), undefined);
    picks(flat, "Milk of Flat White", "no milk");
    assert.equal(quantities()["Flat White with no milk"], undefined, "a choice adds nothing");
    presses(flat, "Add Flat White with no milk");
    assert.equal(quantities()["Flat White with no milk"], 1);
    assert.match(flat.textContent, /2 in your basket/);
    $("undo").fire("click");
    assert.match(flat.textContent, /1 in your basket/);
    removes(0);
    assert.doesNotMatch(flat.textContent, /in your basket/);
    // The milk that the customer chose stays when the products are chosen again.
    replies[ASSISTANT] = wished({ wish: { served: "hot", strength: "mild" }, products: [found("flat", "whole")] });
    await removesLabel("up to $5.00", turns()[0]);
    assert.equal(picker(cards(turns()[0])[0], "Milk").value, "none");
    assert.equal(asked(ASSISTANT).length, 2);
    assert.equal(asked(ORDER).length, 0);
  },

  async a_label_that_is_removed_chooses_again_without_the_model() {
    replies[ASSISTANT] = wished();
    await types("something warm, not too strong, under $5");
    const second = parts(turns()[0], "label")[2];
    replies[ASSISTANT] = wished({ wish: { served: "hot", max_cents: 500 }, products: [found("brew")], more: 2 });
    await removesLabel("mild");
    assert.deepEqual(asked(ASSISTANT)[1].body, { wish: { served: "hot", max_cents: 500 } }, "no text: the model is not asked");
    assert.equal(turns().length, 1, "it is the same answer, chosen again");
    assert.deepEqual(labels(), ["Remove hot", "Remove up to $5.00"]);
    assert.match(cards().map(({ textContent }) => textContent).join(), /^Cold Brew/);
    assert.equal(focused, second, "the focus is on the next label");
    assert.match($("assistant-said").textContent, /Cold Brew\.$/);
    assert.equal(thinking(), false);
    // The next label moves to the place of the one that went: a double click does not take it too.
    presses(turns()[0], "Remove hot", { detail: 2 });
    assert.deepEqual(labels(), ["Remove hot", "Remove up to $5.00"]);
    // Two labels removed one after the other: an earlier answer does not replace the later one.
    replies[ASSISTANT] = wished({ wish: { served: "hot", caffeine: "no", max_cents: 500 } });
    await types("something warm without caffeine");
    const first = later(ASSISTANT);
    await takesBack("no caffeine");
    const last = later(ASSISTANT);
    await removesLabel("up to $5.00");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { wish: { served: "hot" } });
    last.answer(wished({ wish: { served: "hot" }, products: [found("mint")] }));
    await settled();
    first.answer(wished({ wish: { served: "hot", max_cents: 500 }, products: [found("flat", "whole")] }));
    await settled();
    assert.deepEqual(labels(), ["Remove hot"]);
    assert.match(cards()[0].textContent, /Mint Tea/);
    // Without a label nothing is asked, and nothing is shown.
    const requests = asked(ASSISTANT).length;
    await removesLabel("hot");
    assert.equal(asked(ASSISTANT).length, requests);
    assert.deepEqual([labels(), cards()], [[], []]);
    assert.equal(told(), "Then what would you like?");
    assert.equal(focused.textContent, told(), "the focus is not lost with the last label");
    assert.deepEqual(offered(), ["Something hot", "Something iced", "Something strong", "Something without caffeine"]);
    assert.deepEqual(basket(), []);
  },

  async what_is_left_out_has_one_label_and_each_way_to_remove_it_stays() {
    serves();
    await types("something hot, no caffeine");
    const older = last();
    assert.deepEqual([labels(), standing()], [["Remove hot"], ["Remove no caffeine"]], "it stands once");
    // The next label takes the focus, and where the answer has none left, that above the field does.
    await removesLabel("hot");
    assert.deepEqual([labels(), standing()], [[], ["Remove no caffeine"]]);
    assert.deepEqual([focused.textContent, hasFocus()], ["Remove no caffeine", true]);
    await types("something iced");
    assert.deepEqual(labels(), ["Remove iced"]);
    // Taken back, it is still a part of the older answer, which has its own label for it then.
    await takesBack("no caffeine");
    assert.deepEqual([labels(older), standing()], [["Remove no caffeine"], []]);
    assert.deepEqual([labels(), hasFocus()], [["Remove iced"], true]);
    await removesLabel("no caffeine", older);
    assert.deepEqual([labels(older), cards(older)], [[], []]);
    assert.equal(hasFocus(), true);
    // The button that refuses it is gone with its press: the focus goes to the label above the field.
    await refines("No caffeine");
    assert.deepEqual([labels(), standing()], [["Remove iced"], ["Remove no caffeine"]]);
    assert.deepEqual([focused.textContent, hasFocus()], ["Remove no caffeine", true]);
  },

  async a_refused_milk_that_was_picked_on_a_card_gives_way_to_one_that_fits() {
    serves({ "I can't have dairy": DECLINED });
    await types("something hot with oat milk");
    const turn = last();
    const flat = () => cards(turn).find((card) => wordsIn("pick-name", card)[0] === "Harbour Flat White");
    picks(flat(), "Milk of Harbour Flat White", "whole milk");
    await types("I can't have dairy");
    await refines("Up to $5", turn);
    assert.equal(picker(flat(), "Milk").value, "oat", "the card stays, with the milk that was asked for");
    assert.ok(offered(flat()).includes("Add Harbour Flat White with oat milk"));
    // The same where the products of before are shown again, which had the refused milk themselves.
    await takesBack("no milk");
    await types("something hot");
    const plain = last();
    const first = () => cards(plain)[0];
    picks(first(), "Milk of Harbour Flat White", "no milk");
    picks(first(), "Milk of Harbour Flat White", "whole milk");
    await types("I can't have dairy");
    const serving = replies[ASSISTANT];
    replies[ASSISTANT] = DOWN;
    await refines("Iced instead", plain);
    replies[ASSISTANT] = serving;
    assert.deepEqual([wordsIn("pick-name", first()), picker(first(), "Milk").value], [["Harbour Flat White"], "oat"]);
  },

  async a_label_that_could_not_be_removed_comes_back_with_the_reason() {
    replies[ASSISTANT] = wished();
    await types("something warm");
    for (const answer of [LOST, DOWN]) {
      replies[ASSISTANT] = answer;
      await removesLabel("mild");
      assert.deepEqual(labels(), ["Remove hot", "Remove mild", "Remove up to $5.00"]);
      assert.equal(cards().length, 3);
      assert.match(checks().join(), /did not answer|database/);
    }
    replies[ASSISTANT] = wished({ wish: { served: "hot", max_cents: 500 } });
    await removesLabel("mild");
    assert.deepEqual([labels().length, checks()], [2, []]);
  },

  async a_follow_up_sends_what_was_shown_last() {
    replies[ASSISTANT] = wished();
    await types("something warm");
    replies[ASSISTANT] = [200, { lines: [line("flat", 1, [], "oat"), line("siesta", 1, [], "whole")] }];
    await types("the first one with oat milk, and the decaf too");
    assert.deepEqual(asked(ASSISTANT).map(({ body }) => body), [
      { text: "something warm" },
      { text: "the first one with oat milk, and the decaf too", shown: ["flat", "siesta", "mint"] },
    ]);
    assert.deepEqual(quantities(), { "Flat White with oat milk": 1, "Decaf Latte with whole milk": 1 });
    // An order shows no other products: the same ones can still be named by their place.
    replies[ASSISTANT] = wished({ products: [found("cookie")] });
    await types("and the last one");
    assert.deepEqual(asked(ASSISTANT).at(-1).body.shown, ["flat", "siesta", "mint"]);
    await types("two of them");
    assert.deepEqual(asked(ASSISTANT).at(-1).body.shown, ["cookie"]);
    // Nothing was found: there is nothing to name.
    replies[ASSISTANT] = wished({ products: [] });
    await types("something else");
    await types("a mug");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { text: "a mug" });
  },

  // The server hears no milk in "the first one please", so it answers with the default and no mark:
  // test_a_follow_up_is_read_without_the_milk_of_what_was_shown in test_barista.py, which has the
  // lines of the texts in the next scenario too.
  async a_product_that_was_shown_is_added_with_the_milk_of_its_card() {
    const first = [200, { lines: [{ ...line("flat", 1, [], "whole"), others: [] }] }];
    const undone = () => presses(turns().at(-1), "Undo");
    adds("mug");
    const before = basket();
    for (const [option, name] of [["oat", "oat milk"], ["none", "no milk"], ["whole", "whole milk"]]) {
      replies[ASSISTANT] = wished({ products: [found("flat", option), found("mint")] });
      await types("something hot");
      replies[ASSISTANT] = first;
      await types("the first one please");
      assert.deepEqual(asked(ASSISTANT).at(-1).body.shown, ["flat", "mint"], "the server gets the ids alone");
      assert.deepEqual(basket()[1], [`Flat White with ${name}`, 1, "$4.60", []]);
      assert.equal(told(), `One Flat White with ${name}. Anything with it?`);
      assert.deepEqual(checks(), []);
      undone();
      assert.deepEqual(basket(), before);
    }
    // Another milk is chosen on the card itself, so it is the one that counts.
    replies[ASSISTANT] = wished({ wish: { served: "hot", milk: "oat" }, products: [found("flat", "oat")] });
    await types("something hot with oat milk");
    const wish = last();
    picks(cards()[0], "Milk of Flat White", "no milk");
    replies[ASSISTANT] = first;
    await types("the first one please");
    assert.deepEqual(quantities(), { "Stoneware Mug": 1, "Flat White with no milk": 1 });
    // The choice is the card's: what is in the basket stays as it was added.
    picks(cards(wish)[0], "Milk of Flat White", "oat milk");
    assert.deepEqual(quantities(), { "Stoneware Mug": 1, "Flat White with no milk": 1 });
    replies[ASSISTANT] = first;
    await types("the first one please");
    assert.equal(quantities()["Flat White with oat milk"], 1);
    undone();
    // What is neither on a card nor a drink with a milk stays as the server gave it, marks and all.
    replies[ASSISTANT] = [200, { lines: [line("siesta", 1, [], "whole"), line("mint", 2, ["quantity"])] }];
    await types("a decaf latte and some mint tea");
    assert.deepEqual(quantities(), { "Stoneware Mug": 1, "Flat White with no milk": 1, "Decaf Latte with whole milk": 1, "Mint Tea": 2 });
    assert.deepEqual(basket().map(([, , , marks]) => marks.length), [0, 0, 0, 1]);
    undone();
    // The products are chosen again without the label: the cards say another milk now.
    replies[ASSISTANT] = wished({ wish: { served: "hot", milk: "oat" }, products: [found("flat", "oat")] });
    await types("something hot with oat milk");
    replies[ASSISTANT] = wished({ wish: { served: "hot" }, products: [found("flat", "whole")] });
    await removesLabel("oat milk");
    replies[ASSISTANT] = first;
    await types("the first one please");
    assert.equal(quantities()["Flat White with whole milk"], 1);
    assert.deepEqual(checks(), []);
  },

  async another_milk_than_that_of_the_card_is_to_be_checked() {
    const toCheck = /Flat White with (?:whole|oat|no) milk: is the milk right\?/;
    const answers = async (card, text, option, marks = []) => {
      replies[ASSISTANT] = wished({ products: [found("flat", card), found("mint")] });
      await types("something hot");
      replies[ASSISTANT] = [200, { lines: [{ ...line("flat", 1, marks, option), others: [] }] }];
      await types(text);
    };
    const names = { whole: "whole milk", oat: "oat milk", none: "no milk" };
    for (const [card, text, option, marks] of [
      ["oat", "the first one, with DAIRY", "whole"],
      ["oat", "the first one, but the regular kind", "whole"],
      ["oat", "the first one, just black", "whole"],
      ["oat", "the first one, plain", "whole"],
      ["oat", "the first one with soy", "whole", ["milk"]],
      ["none", "the first one with milk", "whole"],
      // A milk is named, and it is not the one that they get, or the server had a reason to mark it.
      ["whole", "the first one with whole milk", "oat"],
      ["none", "the first one with oat milk", "whole"],
      ["whole", "the first one with oat milk", "oat", ["milk"]],
      // It is named beside another one, or beside a word that may deny it: only the customer knows.
      ["whole", "the first one with oat milk, not whole", "oat"],
      ["whole", "the first one with oat milk or whole milk", "oat"],
      ["whole", "the first one with oat milk or macadamia", "oat"],
      ["whole", "the first one, no oat milk", "oat"],
      ["whole", "the first one, I don’t want oat milk", "oat"],
      ["whole", "the first one, anything but oat milk", "oat"],
      ["whole", "the first one with oat milk, I am allergic to dairy", "oat"],
      ["whole", "the first one with oat milk, I am allergic", "oat"],
      ["whole", "the first one, oat milk makes me sick", "oat"],
      ["whole", "The first one, forget the oat milk", "oat"],
      ["whole", "the first one, drop the oat milk", "oat"],
      ["whole", "the first one, please scrap the oat milk", "oat"],
      ["whole", "the first one, swap the oat milk", "oat"],
      ["whole", "the first one, swapping the oat milk", "oat"],
      ["whole", "the first one, lose the oat milk", "oat"],
      ["whole", "the first one, cancel the oat milk", "oat"],
      ["whole", "the first one, scratch the oat milk", "oat"],
      ["oat", "the first one, does it have whole milk?", "whole"],
      ["whole", "the first one with oat milk, lactose free", "oat"],
      ["oat", "the first one with whole milk, without oat", "whole"],
      ["oat", "the first one, whole milk gives me wind", "whole"],
      ["oat", "the first one, the whole cup", "whole"],
      ["whole", "the first one and an oat cookie", "oat"],
      // No word of milk that the page knows, but the server or the model had a reason.
      ["oat", "the first one please", "none", ["milk"]],
      ["oat", "the first one please", "whole", ["milk"]],
    ]) {
      await answers(card, text, option, marks);
      assert.equal(basket().length, 1);
      assert.equal(basket()[0][0], `Flat White with ${names[option]}`, text);
      assert.equal(basket()[0][3].length, 1, `one mark: ${text}`);
      assert.match(basket()[0][3][0], /milk may not be the one you asked for/);
      assert.match(checks().join(), toCheck);
      assert.match($("assistant-said").textContent, toCheck, "it is read out too");
      presses(turns().at(-1), "Undo");
      assert.deepEqual(basket(), []);
      if (standing().length) {
        await takesBack("no milk");
      }
    }
    // The text itself names the milk that they get, and no other: it is what they asked for (#306).
    for (const [card, text, option] of [
      ["whole", "the first one with oat milk", "oat"],
      ["none", "The first one with OATMILK, please!", "oat"],
      ["whole", "an oat-milk version of the first one", "oat"],
      ["whole", "the first one with oat", "oat"],
      ["whole", "two of the first one with oat, please", "oat"],
      ["oat", "the first one with whole milk please", "whole"],
      ["none", "the first one, whole milk", "whole"],
    ]) {
      await answers(card, text, option);
      assert.deepEqual([basket()[0][0], checks(), basket()[0][3]], [`Flat White with ${names[option]}`, [], []], text);
      presses(turns().at(-1), "Undo");
    }
    // Any other mark of the server's stays, and a milk that was named for one product is none for another.
    await answers("whole", "the first one with oat milk", "oat", ["quantity"]);
    assert.equal(checks().length, 1);
    presses(turns().at(-1), "Undo");
    replies[ASSISTANT] = wished({ products: [found("flat", "whole"), found("siesta", "oat")] });
    await types("something hot");
    replies[ASSISTANT] = [200, { lines: [line("flat", 1, [], "oat"), line("siesta", 1, [], "whole")] }];
    await types("the first one with oat milk and the second one");
    assert.deepEqual(checks(), ["Decaf Latte with whole milk: is the milk right?"]);
    presses(turns().at(-1), "Undo");
    // A product without a named milk comes with the default, and the server has no mark for that. So the
    // name of the default may be meant for another product, whichever stands first, also one that is missing.
    for (const card of ["oat", "none"]) {
      for (const text of [
        "the first one, and the second one with whole milk",
        "the second one with whole milk, and the first one",
      ]) {
        replies[ASSISTANT] = wished({ products: [found("flat", card), found("siesta", "whole")] });
        await types("something hot");
        replies[ASSISTANT] = [200, { lines: [line("flat", 1, [], "whole"), line("siesta", 1, [], "whole")] }];
        await types(text);
        assert.deepEqual(checks(), ["Flat White with whole milk: is the milk right?"], `${card}: ${text}`);
        presses(turns().at(-1), "Undo");
        await answers(card, text, "whole", ["missing"]);
        assert.match(checks().join(), /Flat White with whole milk: is the milk right\?/, `alone: ${text}`);
        presses(turns().at(-1), "Undo");
      }
    }
    // Who refuses milk and gets none has what they asked for (#295, AC4).
    await answers("oat", "the first one, I am lactose intolerant", "none");
    assert.deepEqual([basket()[0][0], checks(), basket()[0][3]], ["Flat White with no milk", [], []]);
    presses(turns().at(-1), "Undo");
    await takesBack("no milk");
    // The milk of the card is named: there is nothing to check.
    await answers("oat", "the first one with oat milk", "oat");
    assert.deepEqual(checks(), []);
    // Nothing of a card is left for the next user, who gets what the server gives.
    replies[ASSISTANT] = wished({ products: [found("flat", "oat")] });
    await types("something hot with oat milk");
    await logsOut();
    await logsIn("bob");
    replies[ASSISTANT] = [200, { lines: [{ ...line("flat", 1, [], "whole"), others: [] }] }];
    await types("a flat white");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { text: "a flat white" });
    assert.deepEqual(basket(), [["Flat White with whole milk", 1, "$4.60", []]]);
  },

  async the_changed_basket_is_shown_beside_what_was_added_and_can_be_undone() {
    // The basket and its total have their own place, at the top of the page, always in sight.
    const now = () => $("basket-link").textContent;
    adds("mug");
    replies[ASSISTANT] = [200, { lines: [line("flat", 2, [], "oat")] }];
    await types("two flat whites with oat milk");
    assert.equal(told(), "Two Flat Whites with oat milk. Anything else?");
    assert.match(now(), /\$21\.20/);
    // After a change by hand, which its Undo would not undo, it offers none.
    adds("mug");
    assert.match(now(), /\$33\.20/);
    assert.deepEqual(offered(turns()[0]), OFFERS.slice(0, 2));
    replies[ASSISTANT] = [200, { lines: [line("cookie", 1, [])] }];
    await types("a cookie");
    assert.deepEqual(offered(turns()[0]), [], "what comes next is offered once, with the last change");
    presses(turns()[1], "Undo");
    assert.deepEqual(quantities(), { "Stoneware Mug": 2, "Flat White with oat milk": 2 });
    assert.match(told(), /taken back.*one Ginger Cookie/i);
    assert.equal(focused.textContent, told(), "the focus is not lost with the button");
    // The header's own Undo says it here too.
    await types("a cookie");
    $("undo").fire("click");
    assert.match(told(), /taken back/i);
    assert.equal(focused, $("basket-link"));
    assert.equal(asked(ORDER).length, 0, "the barista makes no order");
  },

  async an_answer_that_comes_after_a_change_by_hand_adds_to_what_is_there_then() {
    adds("mug");
    const model = later(ASSISTANT);
    await types("a mug and a cookie");
    adds("dark");
    removes(0);
    $("undo").fire("click");
    setsQuantity(0, 3);
    model.answer([200, { lines: [line("mug", 1, []), line("cookie", 1, [])] }]);
    await settled();
    assert.deepEqual(quantities(), { "Stoneware Mug": 4, "Dark Roast": 1, "Ginger Cookie": 1 });
    presses(turns()[0], "Undo");
    assert.deepEqual(quantities(), { "Stoneware Mug": 3, "Dark Roast": 1 }, "the changes by hand stay");
  },

  async a_word_with_two_meanings_offers_the_other_product() {
    replies[ASSISTANT] = [200, {
      lines: [{ ...line("siesta", 2, ["quantity", "which"], "whole"), others: ["decaf"] }, { ...line("mug", 1, []), others: [] }],
    }];
    await types("some decafs and a mug");
    assert.match(checks().join(), /Did you mean Decaf Latte, or something else\?/);
    presses(turns()[0], "Take Decaf instead");
    assert.deepEqual(quantities(), { Decaf: 2, "Stoneware Mug": 1 });
    assert.match(told(), /Two Decafs and one Stoneware Mug\./);
    assert.match(checks().join(), /Decaf: is 2 the right number/, "that is still to be checked");
    assert.doesNotMatch(checks().join(), /or something else/, "the customer has said which");
    assert.equal(focused.textContent, told());
    presses(turns()[0], "Take Decaf Latte instead");
    assert.deepEqual(quantities(), { "Decaf Latte with whole milk": 2, "Stoneware Mug": 1 });
    presses(turns()[0], "Undo");
    assert.deepEqual(basket(), [], "all of it is one change");
    // After another change the basket's own line says what to check, and nothing is swapped.
    await types("some decafs and a mug");
    adds("dark");
    assert.deepEqual(offered(), ["Change it in the basket", ...OFFERS.slice(0, 2)]);
    assert.match(basket()[0][3].join(), /may mean another product with this name/);
  },

  async a_refused_milk_is_kept_when_the_other_product_is_taken() {
    const toCheck = /Decaf Latte with (?:whole|no) milk: is the milk right\?/;
    const swaps = (name) => presses(turns().at(-1), `Take ${name} instead`);
    const answers = async (only) => {
      replies[ASSISTANT] = [200, { lines: [only] }];
      await types("a decaf, I am vegan");
    };
    adds("mug");
    const before = basket();
    // The beans have no milk, and the latte that comes back has none either.
    await answers({ ...line("siesta", 1, ["which"], "none"), others: ["decaf"] });
    swaps("Decaf");
    assert.deepEqual(quantities(), { "Stoneware Mug": 1, Decaf: 1 });
    assert.deepEqual(checks(), [], "beans have no milk to check");
    swaps("Decaf Latte");
    assert.deepEqual(quantities(), { "Stoneware Mug": 1, "Decaf Latte with no milk": 1 });
    assert.deepEqual(checks(), []);
    presses(turns().at(-1), "Undo");
    assert.deepEqual(basket(), before);
    // A mark that the server gave to the milk is not asked about while the drink has none (#295, AC4).
    await answers({ ...line("siesta", 1, ["which", "milk"], "none"), others: ["decaf"] });
    assert.doesNotMatch(checks().join(), /milk/);
    swaps("Decaf");
    assert.doesNotMatch(checks().join(), /milk/);
    swaps("Decaf Latte");
    assert.equal(quantities()["Decaf Latte with no milk"], 1);
    assert.deepEqual(checks(), []);
    presses(turns().at(-1), "Undo");
    // The answer for beans does not say whether the text refused milk, so the page says to check it.
    await answers({ ...line("decaf", 1, ["which"]), others: ["siesta"] });
    for (let times = 0; times < 2; times += 1) {
      swaps("Decaf Latte");
      assert.equal(quantities()["Decaf Latte with whole milk"], 1);
      assert.match(checks().join(), toCheck, "never whole milk without a mark");
      assert.match($("assistant-said").textContent, toCheck, "it is read out too");
      assert.match(basket()[1][3].join(), /milk may not be the one you asked for/);
      swaps("Decaf");
      assert.deepEqual([basket()[1][3], checks()], [[], []]);
    }
    presses(turns().at(-1), "Undo");
    assert.deepEqual(basket(), before);
    // Between two drinks the milk goes along, and no mark is added.
    await answers({ ...line("flat", 1, ["which"], "oat"), others: ["siesta"] });
    swaps("Decaf Latte");
    assert.equal(quantities()["Decaf Latte with oat milk"], 1);
    assert.deepEqual(checks(), []);
  },

  async a_double_click_takes_the_other_product_once() {
    replies[ASSISTANT] = [200, { lines: [{ ...line("siesta", 1, ["which"], "whole"), others: ["decaf"] }] }];
    await types("a decaf");
    presses(turns()[0], "Take Decaf instead", { detail: 1 });
    // The button for the way back stands where the first one was.
    presses(turns()[0], "Take Decaf Latte instead", { detail: 2 });
    assert.deepEqual(quantities(), { Decaf: 1 });
    presses(turns()[0], "Take Decaf Latte instead", { detail: 1 });
    assert.deepEqual(quantities(), { "Decaf Latte with whole milk": 1 });
  },

  async an_example_starts_the_talk() {
    $("assistant-text").value = "not sent yet";
    replies[ASSISTANT] = wished();
    const [example] = all($("examples"), "button");
    example.fire("click");
    await settled();
    assert.deepEqual(asked(ASSISTANT)[0].body, { text: example.textContent });
    assert.ok(mine().endsWith(example.textContent));
    assert.equal($("assistant-text").value, "not sent yet");
    assert.equal($("assistant-examples").hidden, true, "they are for a start");
    assert.equal(focused, $("assistant-talk-region"), "the focus is not lost with the button");
  },

  async a_message_is_sent_with_enter_and_never_blank() {
    replies[ASSISTANT] = wished();
    const field = $("assistant-text");
    field.value = "something warm";
    field.fire("keydown", { key: "Enter", shiftKey: true });
    field.fire("keydown", { key: "Enter", isComposing: true });
    field.fire("keydown", { key: "a" });
    assert.equal(asked(ASSISTANT).length, 0);
    field.fire("keydown", { key: "Enter" });
    await settled();
    assert.equal(asked(ASSISTANT).length, 1);
    await types("  ");
    assert.equal(asked(ASSISTANT).length, 1);
    assert.match($("message").textContent, /1 to 500 characters/);
    assert.equal(turns().length, 1);
  },

  async the_assistant_fills_the_basket_beside_what_is_there() {
    adds("mug");
    replies[ASSISTANT] = [200, { lines: [line("dark", 2, []), line("mug", 1, [])] }];
    await types("two dark roasts and a mug");
    const [request] = asked(ASSISTANT);
    assert.deepEqual(request.body, { text: "two dark roasts and a mug" });
    assert.equal(request.headers["X-EOA-CSRF"], "c5rf");
    assert.deepEqual(quantities(), { "Stoneware Mug": 2, "Dark Roast": 2 });
    assert.equal($("basket-total").textContent, "$53.00");
    assert.match(mine(), /two dark roasts and a mug$/);
    assert.equal(told(), "Two Dark Roasts and one Stoneware Mug. Anything else?");
    assert.deepEqual(checks(), []);
    assert.deepEqual($("assistant-said").said, [told()], "one message for a screen reader");
    assert.equal($("assistant-text").value, "", "the text is not sent twice by accident");
    assert.equal(asked(ORDER).length, 0, "the assistant makes no order");
  },

  async what_does_not_fit_of_the_assistant_s_lines_is_said() {
    for (const each of ["dark", "medium", "decaf", "ground"]) {
      adds(each);
    }
    setsQuantity(0, 8);
    replies[ASSISTANT] = [200, { lines: [line("dark", 5, []), line("mug", 1, []), line("filters", 2, [])] }];
    await types("5 dark roasts, a mug and 2 filters");
    assert.equal(quantities()["Dark Roast"], 10);
    assert.equal(basket().length, 5);
    assert.match(told(), /^Two Dark Roasts and one Stoneware Mug\./, "what was added, not what was proposed");
    assert.match(checks().join(), /at most 10 of each product.*Dark Roast/);
    assert.match(checks().join(), /at most 5 different products.*Paper Filters/);
    // Nothing fits any more: the page does not say that something was added, or offer to undo it.
    replies[ASSISTANT] = [200, { lines: [line("filters", 2, ["missing"])] }];
    await types("2 filters");
    assert.match(told(), /Nothing was added/);
    assert.match(checks().join(), /at most 5 different products/);
    assert.deepEqual(offered(), ["Write it"], "the one for what is missing");
    presses(turns()[0], "Undo");
    assert.equal(quantities()["Dark Roast"], 8, "the last change is the one before");
  },

  async lines_to_check_are_marked_with_the_reason_in_words() {
    replies[ASSISTANT] = [200, {
      lines: [line("dark", 4, ["product", "quantity", "missing"]), line("mug", 1, ["missing"])],
    }];
    await types("something strong for four and a cup and a kettle");
    const marks = basket().map(([, , , each]) => each);
    assert.equal(marks[0].length, 2);
    assert.match(marks[0][0], /does not clearly name this product/);
    assert.match(marks[0][1], /quantity may not be the one in your text/);
    assert.deepEqual(marks[1], [], "`missing` is about the whole basket");
    // The answer, which is read out, names each marked line and says why, once.
    const why = [
      "Dark Roast: is that what you meant?",
      "Dark Roast: is 4 the right number?",
      "Did I miss something? Tell me what else you would like.",
    ];
    assert.deepEqual(checks(), why);
    assert.deepEqual($("assistant-said").said, [[told(), ...why].join(" ")]);
    assert.equal($("basket-status").textContent, "", "it is not said a second time");
    // A quantity the user chose needs no check any more; the product still does.
    setsQuantity(0, 1);
    assert.equal(basket()[0][3].length, 1);
    assert.match(basket()[0][3][0], /product/);
    // An answer has nothing of what was said of the text before.
    replies[ASSISTANT] = [200, { lines: [line("mug", 1, [])] }];
    await types("a mug");
    assert.deepEqual(checks(), []);
    // Each line has its own, since each has its own control.
    replies[ASSISTANT] = [200, { lines: [line("decaf", 1, ["product"]), line("filters", 1, ["product"])] }];
    await types("one of each");
    assert.deepEqual(checks(), ["Decaf: is that what you meant?", "Paper Filters: is that what you meant?"]);
    // The marks that the barista adds (ADR 0014, Table 8).
    replies[ASSISTANT] = [200, { lines: [line("flat", 1, ["which", "milk"], "whole")] }];
    await types("a latte");
    assert.deepEqual(checks(), ["Did you mean Flat White, or something else?", "Flat White with whole milk: is the milk right?"]);
    assert.equal(basket().at(-1)[3].length, 2);
    assert.deepEqual(offered(parts(last(), "check-row")[0]), ["Take it out Flat White with whole milk"], "no other product is known");
  },

  async a_refusal_shows_its_reason_and_adds_nothing() {
    adds("mug");
    replies[ASSISTANT] = [200, { refusal: "declined", reason: "The fixed sentence." }];
    await types("a blueberry muffin");
    assert.equal(told(), "The fixed sentence.");
    assert.equal($("assistant-said").textContent, `${told()} ${question()}`);
    assert.deepEqual(quantities(), { "Stoneware Mug": 1 });
    assert.equal($("assistant-text").value, "a blueberry muffin", "the user may word it anew");
    assert.equal($("assistant-button").disabled, false);
  },

  async the_page_stays_usable_while_the_assistant_reads() {
    const model = later(ASSISTANT);
    await types("two dark roasts");
    // Dots are there at once, and a screen reader is told once.
    assert.equal(thinking(), true);
    assert.deepEqual($("assistant-status").said, ["The barista is thinking."]);
    // For how long it has been so, and Stop, are shown only when it takes longer than usual.
    const passed = [];
    for (const ms of [0, 1000, 4900, 5000, 12400, 95000, 120000]) {
      clockMs = ms;
      await settled();
      passed.push($("assistant-waiting").hidden ? "" : $("assistant-clock").textContent);
    }
    assert.deepEqual(passed, ["", "", "", "So far: 5 seconds.", "So far: 12 seconds.", "So far: 1 min 35 s.", "So far: 2 min 0 s."]);
    // The adapter's bound is 180 s: test_model_eval.py holds the page's words to it.
    assert.match($("assistant-longest").textContent, /a few seconds, and up to three minutes on a slow machine/);
    assert.equal($("assistant-status").said.length, 1);
    assert.deepEqual($("assistant-said").said, []);
    // The next message can be written, and is sent once this one was answered or stopped.
    $("assistant-text").value = "and a mug";
    $("assistant-form").fire("submit");
    $("assistant-text").fire("keydown", { key: "Enter" });
    assert.equal(asked(ASSISTANT).length, 1, "one text is read at a time");
    assert.equal($("assistant-text").value, "and a mug", "it waits in the field");
    adds("dark");
    await orders();
    servePaid(paid());
    await confirms();
    assert.equal(outcome()[0], "Paid");
    model.answer([200, { lines: [line("dark", 2, [])] }]);
    await settled();
    assert.equal($("assistant-status").textContent, "");
    assert.deepEqual([thinking(), $("assistant-waiting").hidden], [false, true]);
    assert.equal(quantities()["Dark Roast"], 3);
    assert.equal(focused, $("result-title"), "the answer does not take the focus");
    assert.equal($("assistant-text").value, "and a mug", "what was written meanwhile stays");
    const ticks = $("assistant-clock").writes;
    clockMs = 200000;
    await settled();
    assert.equal($("assistant-clock").writes, ticks, "the clock has stopped");
  },

  async a_message_that_is_stopped_changes_nothing_however_late_its_answer_is() {
    for (const late of [
      [200, { lines: [line("dark", 2, [])] }],
      wished(),
      [200, { refusal: "declined", reason: "The fixed sentence." }],
      DOWN,
      [401, { error: "unauthenticated" }],
      LOST,
    ]) {
      const before = turns().length;
      const model = later(ASSISTANT);
      await types("two dark roasts");
      assert.equal($("assistant-text").value, "");
      assert.equal(await waitsFor(5000), true);
      $("assistant-stop").fire("click");
      await settled();
      assert.deepEqual([thinking(), $("assistant-waiting").hidden], [false, true]);
      assert.equal($("assistant-status").textContent, "");
      assert.match(told(), /You stopped.*may still be busy with that question/);
      assert.match(told(), /Wait some minutes before you ask again.*the menu works/);
      assert.equal($("assistant-said").textContent, told());
      assert.equal($("assistant-text").value, "two dark roasts", "it can be worded anew");
      assert.equal(focused, $("assistant-text"), "the focus is not lost with the button");
      assert.equal($("assistant-button").disabled, false);
      // The next message is on its way when the answer to the first one comes.
      const next = later(ASSISTANT);
      await types("a mug");
      model.answer(late);
      await settled();
      assert.equal(turns().length, before + 2);
      assert.match(told(turns().at(-2)), /You stopped/);
      assert.equal(thinking(), true, "the next message is still being read");
      assert.equal($("assistant-button").disabled, true);
      assert.deepEqual(basket(), []);
      assert.equal($("message").hidden, true, $("message").textContent);
      next.answer([200, { lines: [line("mug", 1, [])] }]);
      await settled();
      assert.deepEqual(quantities(), { "Stoneware Mug": 1 });
      assert.equal(asked(ASSISTANT).at(-1).body.shown, undefined, "nothing of the late answer is sent");
      removes(0);
    }
    $("assistant-stop").fire("click");
    assert.match(told(), /Stoneware Mug/, "there is nothing to stop any more");
  },

  async after_a_stop_and_after_a_long_wait_the_page_says_to_wait_and_to_use_the_menu() {
    const says = (words) => {
      assert.match(words, /busy/, "why the next answer would not come either");
      assert.match(words, /(?:some minutes.*(?:ask again|before you))|(?:ask again.*some minutes)/i, words);
      assert.match(words, /menu/, "what works meanwhile");
      for (const sentence of words.split(/(?<=[.?!]) /)) {
        assert.ok(wordCount(sentence) <= LONGEST_ANSWER, sentence);
      }
    };
    const ways = vm.runInContext("WAYS.stopped", page);
    assert.equal(ways.length, 3);
    ways.forEach(says);
    const stopped = [];
    for (let times = 0; times < 3; times += 1) {
      const model = later(ASSISTANT);
      await types("two dark roasts");
      $("assistant-stop").fire("click");
      await settled();
      says(told());
      assert.notEqual(told(), stopped.at(-1), "no answer is that of the one before");
      stopped.push(told());
      model.answer(LOST);
      await settled();
    }
    // The server's reason, which `test_order.py` holds to its words, stands before the way by hand.
    const reason = "The barista took too long to answer and may still be busy with that question. Wait some minutes before you ask again.";
    for (let times = 0; times < 3; times += 1) {
      replies[ASSISTANT] = [200, { refusal: "model_timeout", reason }];
      await types("two dark roasts");
      assert.ok(told().startsWith(reason), told());
      says(told());
    }
  },

  async without_the_assistant_an_order_is_made_by_hand() {
    for (const [answer, words] of [
      [[200, { refusal: "model_unavailable", reason: "The barista is not available right now." }], /^The barista is not available right now\./],
      [[200, { refusal: "model_timeout", reason: "It took too long." }], /It took too long\./],
      [LOST, /did not answer/],
      [DOWN, /database/],
      [[500, { error: "internal" }], /went wrong/],
    ]) {
      replies[ASSISTANT] = answer;
      await types("two dark roasts");
      assert.match(told(), words);
      assert.match(told(), /add products by hand/i);
      assert.equal($("assistant-said").textContent, told());
      assert.equal(thinking(), false);
      assert.equal($("assistant-status").textContent, "");
      assert.equal($("assistant-text").value, "two dark roasts", "it can be sent again");
      assert.equal($("assistant-button").disabled, false);
      assert.equal($("signed-in").hidden, false);
    }
    adds("ground");
    await orders();
    assert.deepEqual(asked(ORDER)[0].body.lines, [{ product_id: "ground", option_id: null, quantity: 1 }]);
    servePaid(paid());
    await confirms();
    assert.equal(outcome()[0], "Paid");
  },

  async a_late_answer_of_the_model_is_not_shown_to_the_next_user() {
    for (const late of [
      [200, { lines: [line("dark", 2, ["quantity", "missing"])] }],
      [200, { refusal: "declined", reason: "The fixed sentence." }],
      wished(),
      DOWN,
      [401, { error: "unauthenticated" }],
      LOST,
    ]) {
      await logsIn("alice");
      const model = later(ASSISTANT);
      await types("two dark roasts for ada@example.org");
      await logsOut();
      await logsIn("bob");
      assert.equal($("assistant-status").textContent, "", "bob asked for nothing");
      assert.equal(thinking(), false);
      assert.equal(turns().length, 0);
      assert.equal($("assistant-button").disabled, false, "bob waits for alice's answer");
      const own = later(ASSISTANT);
      await types("a mug");
      model.answer(late);
      await settled();
      assert.equal(basket().length, 0);
      assert.deepEqual([turns().length, told()], [1, ""], "bob's own message and no answer");
      assert.equal($("message").hidden, true, $("message").textContent);
      assert.equal($("who-name").textContent, "bob");
      assert.notEqual($("assistant-status").textContent, "", "bob's own text is still being read");
      assert.equal($("assistant-button").disabled, true, "bob's own text is still being read");
      own.answer([200, { lines: [line("mug", 1, [])] }]);
      await settled();
      assert.deepEqual(quantities(), { "Stoneware Mug": 1 });
      assert.equal($("assistant-button").disabled, false);
      await logsOut();
    }
  },

  async a_session_that_ends_while_the_barista_thinks_leaves_nothing_of_the_talk() {
    replies[ASSISTANT] = wished();
    await types("something warm");
    const model = later(ASSISTANT);
    await types("two dark roasts for a friend");
    replies["GET /api/session"] = [401, { error: "unauthenticated" }];
    model.answer([401, { error: "unauthenticated" }]);
    await settled();
    assert.match($("message").textContent, /session has ended/);
    assert.equal($("signed-in").hidden, true);
    assert.equal(turns().length, 0);
    assert.deepEqual([$("assistant-text").value, $("assistant-said").textContent], ["", ""]);
    // The same user with a new forgery value keeps the talk, and the message is there to send again.
    await logsIn("alice");
    replies[ASSISTANT] = wished();
    await types("something warm");
    replies[ASSISTANT] = [403, { error: "forgery_check_failed" }];
    await types("two dark roasts");
    assert.match($("message").textContent, /another tab/);
    assert.equal(turns().length, 1, "the message was not sent");
    assert.equal($("assistant-text").value, "two dark roasts");
    assert.equal(thinking(), false);
    // A label whose request says so is as it was.
    await removesLabel("mild");
    assert.match($("message").textContent, /another tab/);
    assert.equal(labels().length, 3);
    // A label's late answer is nothing to the next user.
    const chosen = later(ASSISTANT);
    await removesLabel("mild");
    await logsOut();
    await logsIn("bob");
    chosen.answer(wished());
    await settled();
    assert.deepEqual([turns().length, $("assistant-said").textContent, $("message").hidden], [0, "", true]);
  },
});
