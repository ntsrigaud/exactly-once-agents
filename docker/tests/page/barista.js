// The scenarios of the talk with the barista (`src/eoa/app/static/barista.js`): a wish and its
// labels, an order in words, what is to be checked, and the wait. `../page_harness.js` runs this
// file, and all that is declared there can be used here.

scenarios({
  async a_wish_is_answered_with_products_and_adds_nothing() {
    adds("mug");
    replies[ASSISTANT] = wished({ more: 2 });
    await types("something warm, not too strong, under $5");
    assert.match(mine(), /something warm, not too strong, under \$5$/);
    assert.deepEqual(labels(), ["Remove hot", "Remove mild", "Remove up to $5.00"], "what was understood");
    assert.match(told(), /this is what you asked for/);
    assert.equal(cards().length, 3);
    for (const [at, [name, price]] of [["Flat White", "$4.60"], ["Decaf Latte", "$4.70"], ["Mint Tea", "$3.50"]].entries()) {
      const card = cards()[at];
      for (const words of [name, price, "Hot, mild"]) {
        assert.ok(card.textContent.includes(words), words);
      }
      assert.equal(all(card, "svg").length, 1, "a drawing");
    }
    assert.equal(all(cards()[0], "button")[0].textContent, "Add Flat White with whole milk");
    assert.match(wordsIn("more", turns().at(-1)).join(), /2 more like them/);
    // One message for a screen reader, with what was found.
    assert.deepEqual($("assistant-said").said, [
      "On the menu, this is what you asked for: Flat White with whole milk, Decaf Latte with whole milk and Mint Tea. There are 2 more like them.",
    ]);
    assert.deepEqual(quantities(), { "Stoneware Mug": 1 }, "nothing is added before a press");
    assert.equal($("undo").hidden, false, "and the last change is still the mug");
    // Every field of a wish has a label in the menu's words.
    replies[ASSISTANT] = wished({
      wish: { group: "tea", served: "iced", strength: "medium", caffeine: "no", milk: "no", sweetness: "little", max_cents: 1000 },
    });
    await types("something");
    assert.deepEqual(labels().map((each) => each.replace("Remove ", "")), [
      "Tea and other drinks", "iced", "medium strength", "no caffeine", "no milk", "a little sweet", "up to $10.00",
    ]);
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
        assert.deepEqual(labels(), [`Remove ${words}`], `${field} ${value}`);
      }
    }
    assert.equal(asked(ORDER).length, 0);
  },

  async the_nearest_products_are_not_shown_as_a_fit() {
    replies[ASSISTANT] = wished({
      wish: { served: "hot", milk: "oat", max_cents: 100 }, marks: ["price"], products: [found("flat", "oat")], left_out: "max_cents",
    });
    await types("something warm with oat milk under a dollar");
    assert.equal(told(), "Nothing on the menu is all of what you asked for. This is the nearest, leaving out the highest price.");
    assert.deepEqual(labels(), ["Remove hot", "Remove oat milk", "Remove up to $1.00, left out"]);
    assert.equal(checks().length, 1);
    assert.match(checks()[0], /highest price in your text may not have been understood/);
    assert.match($("assistant-said").textContent, /Nothing on the menu is all.*Flat White with oat milk.*highest price in your text/);
    const said = new Set();
    for (const left_out of ["sweetness", "strength", "served", "group", "max_cents"]) {
      replies[ASSISTANT] = wished({ left_out });
      await types("something warm");
      assert.match(told(), /^Nothing on the menu is all of what you asked for\. These are the nearest, leaving out /);
      assert.doesNotMatch(told(), /undefined|_/, left_out);
      said.add(told());
    }
    assert.equal(said.size, 5);
    replies[ASSISTANT] = wished({ products: [] });
    await types("something warm");
    assert.match(told(), /^Nothing on the menu fits/);
    assert.equal(cards().length, 0);
    assert.deepEqual(basket(), []);
  },

  async a_product_of_the_barista_is_added_with_one_press() {
    replies[ASSISTANT] = wished({ products: [found("flat", "oat"), found("mint")] });
    await types("something warm with oat milk");
    presses(cards()[0], "Add");
    assert.deepEqual(quantities(), { "Flat White with oat milk": 1 }, "with the milk that was asked for");
    assert.match($("basket-status").textContent, /Flat White with oat milk added/);
    assert.match(cards()[0].textContent, /1 in your basket/);
    // The second click of a double click adds nothing; another press does.
    presses(cards()[1], "Add", { detail: 1 });
    presses(cards()[1], "Add", { detail: 2 });
    assert.equal(quantities()["Mint Tea"], 1);
    presses(cards()[1], "Add", { detail: 1 });
    assert.equal(quantities()["Mint Tea"], 2);
    assert.match(cards()[1].textContent, /2 in your basket/);
    // Another milk is asked for as in the menu, and a product without any offers none.
    presses(cards()[0], "Other milk");
    assert.equal($("choice").open, true);
    assert.deepEqual(ticked("choice-options"), ["oat milk"], "what the card has");
    ticks("choice-options", "no milk");
    $("choice-form").fire("submit");
    assert.equal(quantities()["Flat White with no milk"], 1);
    assert.match(cards()[0].textContent, /2 in your basket/);
    assert.equal(all(cards()[1], "button").length, 1);
    $("undo").fire("click");
    assert.match(cards()[0].textContent, /1 in your basket/);
    removes(0);
    assert.doesNotMatch(cards()[0].textContent, /in your basket/);
    assert.equal(asked(ASSISTANT).length, 1);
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
    assert.match($("assistant-said").textContent, /Cold Brew.*2 more/);
    assert.equal(thinks(), false);
    // The next label moves to the place of the one that went: a double click does not take it too.
    presses(turns()[0], "Remove hot", { detail: 2 });
    assert.deepEqual(labels(), ["Remove hot", "Remove up to $5.00"]);
    // Two labels removed one after the other: an earlier answer does not replace the later one.
    replies[ASSISTANT] = wished({ wish: { served: "hot", caffeine: "no", max_cents: 500 } });
    await types("something warm without caffeine");
    const first = later(ASSISTANT);
    await removesLabel("no caffeine");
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
    assert.match(told(), /No label is left/);
    assert.equal(focused.textContent, told(), "the focus is not lost with the last label");
    assert.deepEqual(basket(), []);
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
      assert.match(told(), new RegExp(`1 × Flat White with ${name}\\.`));
      assert.deepEqual(checks(), []);
      undone();
      assert.deepEqual(basket(), before);
    }
    // Other milk adds a drink and leaves the card as it is, so the card's milk still counts.
    replies[ASSISTANT] = wished({ wish: { served: "hot", milk: "oat" }, products: [found("flat", "oat")] });
    await types("something hot with oat milk");
    presses(cards()[0], "Other milk");
    ticks("choice-options", "no milk");
    $("choice-form").fire("submit");
    replies[ASSISTANT] = first;
    await types("the first one please");
    assert.deepEqual(quantities(), { "Stoneware Mug": 1, "Flat White with no milk": 1, "Flat White with oat milk": 1 });
    undone();
    // What is neither on a card nor a drink with a milk stays as the server gave it, marks and all.
    replies[ASSISTANT] = [200, { lines: [line("siesta", 1, [], "whole"), line("mint", 2, ["quantity"])] }];
    await types("a decaf latte and some mint tea");
    assert.deepEqual(quantities(), { "Stoneware Mug": 1, "Flat White with no milk": 1, "Decaf Latte with whole milk": 1, "Mint Tea": 2 });
    assert.deepEqual(basket().map(([, , , marks]) => marks.length), [0, 0, 0, 1]);
    undone();
    // The products are chosen again without the label: the cards say another milk now.
    replies[ASSISTANT] = wished({ wish: { served: "hot" }, products: [found("flat", "whole")] });
    await removesLabel("oat milk", turns().at(-3));
    replies[ASSISTANT] = first;
    await types("the first one please");
    assert.equal(quantities()["Flat White with whole milk"], 1);
    assert.deepEqual(checks(), []);
  },

  async another_milk_than_that_of_the_card_is_to_be_checked() {
    const toCheck = /check the milk of Flat White with (?:whole|oat|no) milk/;
    const answers = async (card, text, option, marks = []) => {
      replies[ASSISTANT] = wished({ products: [found("flat", card), found("mint")] });
      await types("something hot");
      replies[ASSISTANT] = [200, { lines: [{ ...line("flat", 1, marks, option), others: [] }] }];
      await types(text);
    };
    const names = { whole: "whole milk", oat: "oat milk", none: "no milk" };
    for (const [card, text, option, marks] of [
      ["oat", "the first one with whole milk please", "whole"],
      ["oat", "the first one, with DAIRY", "whole"],
      ["oat", "the first one, but the regular kind", "whole"],
      ["oat", "the first one, just black", "whole"],
      ["oat", "the first one, plain", "whole"],
      ["oat", "the first one, I am lactose intolerant", "none"],
      ["oat", "the first one with soy", "whole", ["milk"]],
      ["none", "the first one with milk", "whole"],
      ["none", "the first one with oatmilk", "oat"],
      ["whole", "the first one with oat milk", "oat"],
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
    }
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
    const now = (turn = turns().at(-1)) => wordsIn("now-line", turn);
    adds("mug");
    replies[ASSISTANT] = [200, { lines: [line("flat", 2, [], "oat")] }];
    await types("two flat whites with oat milk");
    assert.match(told(), /Added to your basket: 2 × Flat White with oat milk\./);
    assert.deepEqual(now(), ["1 × Stoneware Mug $12.00", "2 × Flat White with oat milk $9.20", "Total $21.20"]);
    // It is the basket as it is, also after a change by hand, which its Undo would not undo.
    adds("mug");
    assert.deepEqual(now(), ["2 × Stoneware Mug $24.00", "2 × Flat White with oat milk $9.20", "Total $33.20"]);
    assert.equal(all(turns()[0], "button").some(({ hidden, textContent }) => !hidden && /^Undo/.test(textContent)), false);
    replies[ASSISTANT] = [200, { lines: [line("cookie", 1, [])] }];
    await types("a cookie");
    assert.deepEqual(now(turns()[0]), [], "it is shown once, with the last change");
    assert.equal(now().length, 4);
    presses(turns()[1], "Undo");
    assert.deepEqual(quantities(), { "Stoneware Mug": 2, "Flat White with oat milk": 2 });
    assert.match(told(), /taken back.*1 × Ginger Cookie/i);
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
    assert.match(checks().join(), /check Decaf Latte with whole milk: your text may mean another product/);
    presses(turns()[0], "Take Decaf instead");
    assert.deepEqual(quantities(), { Decaf: 2, "Stoneware Mug": 1 });
    assert.match(told(), /2 × Decaf, 1 × Stoneware Mug/);
    assert.match(checks().join(), /quantity of Decaf/, "that is still to be checked");
    assert.doesNotMatch(checks().join(), /another product with this name/, "the customer has said which");
    assert.equal(focused.textContent, told());
    presses(turns()[0], "Take Decaf Latte instead");
    assert.deepEqual(quantities(), { "Decaf Latte with whole milk": 2, "Stoneware Mug": 1 });
    presses(turns()[0], "Undo");
    assert.deepEqual(basket(), [], "all of it is one change");
    // After another change the basket's own line says what to check, and nothing is swapped.
    await types("some decafs and a mug");
    adds("dark");
    assert.equal(all(turns()[1], "button").some(({ hidden }) => !hidden), false);
    assert.match(basket()[0][3].join(), /may mean another product with this name/);
  },

  async a_refused_milk_is_kept_when_the_other_product_is_taken() {
    const toCheck = /check the milk of Decaf Latte with (?:whole|no) milk/;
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
    // A mark that the server gave to the milk comes back with it.
    await answers({ ...line("siesta", 1, ["which", "milk"], "none"), others: ["decaf"] });
    swaps("Decaf");
    assert.doesNotMatch(checks().join(), /milk/);
    swaps("Decaf Latte");
    assert.equal(quantities()["Decaf Latte with no milk"], 1);
    assert.match(checks().join(), toCheck);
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
    assert.match(told(), /2 × Dark Roast, 1 × Stoneware Mug/);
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
    assert.match(told(), /2 × Dark Roast, 1 × Stoneware Mug/, "what was added, not what was proposed");
    assert.match(checks().join(), /at most 10 of each product.*Dark Roast/);
    assert.match(checks().join(), /at most 5 different products.*Paper Filters/);
    // Nothing fits any more: the page does not say that something was added, or offer to undo it.
    replies[ASSISTANT] = [200, { lines: [line("filters", 2, ["missing"])] }];
    await types("2 filters");
    assert.match(told(), /Nothing was added/);
    assert.match(checks().join(), /at most 5 different products/);
    assert.equal(all(turns()[1], "button").length, 0);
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
      "Please check Dark Roast: your text does not clearly name it. Please check the quantity of Dark Roast: it may not be the one in your text.",
      "Your text may name another product that is not in the basket. Please check it.",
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
    // Lines with one reason are named together.
    replies[ASSISTANT] = [200, { lines: [line("decaf", 1, ["product"]), line("filters", 1, ["product"])] }];
    await types("one of each");
    assert.deepEqual(checks(), ["Please check Decaf and Paper Filters: your text does not clearly name them."]);
    // The marks that the barista adds (ADR 0014, Table 8).
    replies[ASSISTANT] = [200, { lines: [line("flat", 1, ["which", "milk"], "whole")] }];
    await types("a latte");
    assert.match(checks().join(), /check Flat White with whole milk: your text may mean another product with this name\./);
    assert.match(checks().join(), /check the milk of Flat White with whole milk: it may not be the one you asked for\./);
    assert.equal(basket().at(-1)[3].length, 2);
  },

  async a_refusal_shows_its_reason_and_adds_nothing() {
    adds("mug");
    replies[ASSISTANT] = [200, { refusal: "declined", reason: "The fixed sentence." }];
    await types("a blueberry muffin");
    assert.equal(told(), "The fixed sentence.");
    assert.equal($("assistant-said").textContent, told());
    assert.deepEqual(quantities(), { "Stoneware Mug": 1 });
    assert.equal($("assistant-text").value, "a blueberry muffin", "the user may word it anew");
    assert.equal($("assistant-button").disabled, false);
  },

  async the_page_stays_usable_while_the_assistant_reads() {
    const model = later(ASSISTANT);
    await types("two dark roasts");
    // The adapter's bound is 180 s: test_model_eval.py holds the page's words to it.
    assert.match($("assistant-status").textContent, /a few seconds, and up to three minutes on a slow machine/);
    assert.match($("assistant-status").textContent, /is thinking.*menu and your basket work/);
    // How long it has been so is shown each second, and read out once at most.
    const passed = [];
    for (const ms of [0, 1000, 12400, 95000, 120000]) {
      clockMs = ms;
      await settled();
      passed.push($("assistant-clock").textContent);
    }
    assert.deepEqual(passed, ["So far: 0 seconds", "So far: 1 second", "So far: 12 seconds", "So far: 1 min 35 s", "So far: 2 min 0 s"]);
    assert.equal($("assistant-status").said.length, 1);
    assert.deepEqual($("assistant-said").said, []);
    // The next message can be written, and is sent once this one was answered or stopped.
    $("assistant-text").value = "and a mug";
    $("assistant-form").fire("submit");
    $("assistant-text").fire("keydown", { key: "Enter" });
    assert.equal(asked(ASSISTANT).length, 1, "one text is read at a time");
    assert.match($("assistant-status").textContent, /next message.*after the answer/);
    adds("dark");
    await orders();
    servePaid(paid());
    await confirms();
    assert.equal(outcome()[0], "Paid");
    model.answer([200, { lines: [line("dark", 2, [])] }]);
    await settled();
    assert.equal($("assistant-status").textContent, "");
    assert.equal(thinks(), false);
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
      $("assistant-stop").fire("click");
      await settled();
      assert.equal(thinks(), false);
      assert.equal($("assistant-status").textContent, "");
      assert.match(told(), /You stopped.*next answer can take longer/);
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
      assert.equal(thinks(), true, "the next message is still being read");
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

  async without_the_assistant_an_order_is_made_by_hand() {
    for (const [answer, words] of [
      [[200, { refusal: "model_unavailable", reason: "It is not available." }], /It is not available\./],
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
      assert.equal(thinks(), false);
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
      assert.equal(thinks(), false);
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
    assert.equal(thinks(), false);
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
