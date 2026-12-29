// The scenarios of the menu (`src/eoa/app/static/menu.js`): the products and their cards, what
// narrows them, and the milk that is chosen on a card. `../page_harness.js` runs this file, and all that is
// declared there can be used here.

before({
  products_that_cannot_be_read_are_said_and_the_orders_are_still_shown() {
    replies["GET /api/catalogue"] = DOWN;
    answersWith(paid());
  },
});

scenarios({
  async the_shop_shows_its_products_the_assistant_the_basket_the_orders_and_the_statement() {
    await lists(paid());
    assert.equal($("products").children.length, PRODUCTS.length);
    for (const [at, { name, description, price_cents }] of PRODUCTS.entries()) {
      const shown = $("products").children[at];
      for (const part of [name, description, `$${(price_cents / 100).toFixed(2)}`]) {
        assert.ok(shown.textContent.includes(part), part);
      }
      assert.equal(all(shown, "svg").length, 1, "a drawing");
      // A screen reader hears which product the one button is for, and whose milk a field sets.
      assert.deepEqual(all(shown, "button").map(({ textContent }) => textContent), [`Add ${name}`]);
      const milks = all(shown, "label").map((label) => [label.children[0].textContent, all(label, "option").map(({ textContent }) => textContent)]);
      assert.deepEqual(milks, PRODUCTS[at].options.length ? [[`Milk of ${name}`, ["whole milk", "oat milk", "no milk"]]] : []);
    }
    assert.equal(all($("examples"), "button").length, 3);
    assert.equal(asked(ASSISTANT).length, 0, "nothing is asked before the customer does");
    assert.equal($("basket-empty").hidden, false);
    assert.equal($("order-form").hidden, true, "there is nothing to order yet");
    assert.equal($("orders").children.length, 1);
    assert.match($("orders").textContent, /1 × Ground Coffee/);
    assert.match($("orders").textContent, /\$12\.50/);
    assert.match(all($("orders"), "button")[0].textContent, /^Show the order of \d/);
    assert.equal(statement().length, 1);
    assert.equal(statement()[0][2], "$12.50");
    assert.equal($("statement-total").textContent, "$12.50");
    assert.equal($("statement-double").hidden, true);
  },

  async products_that_cannot_be_read_are_said_and_the_orders_are_still_shown() {
    assert.equal($("products").children.length, 0);
    assert.equal($("products-none").hidden, false);
    assert.equal($("nothing-fits").hidden, true, "it is not said that the menu has nothing");
    assert.equal($("products-count").textContent, "");
    assert.match($("message").textContent, /database/);
    assert.equal($("orders").children.length, 1);
    replies["GET /api/catalogue"] = menuOf(PRODUCTS);
    await logsIn("alice");
    assert.equal($("products").children.length, PRODUCTS.length);
    assert.equal($("products-none").hidden, true);
    await logsOut();
    await logsIn("bob");
    assert.equal(asked("GET /api/catalogue").length, 2, "the products are the same for everybody");
  },

  async the_menu_is_narrowed_without_asking_the_server() {
    const requests = sent.length;
    assert.equal(menu().length, PRODUCTS.length);
    assert.deepEqual(ticked("filter-groups"), ["All"]);
    ticks("filter-groups", "Coffee");
    assert.deepEqual(menu(), ["Flat White", "Cold Brew", "Decaf Latte"]);
    assert.equal($("products-count").textContent, `3 of ${PRODUCTS.length} products`);
    ticks("filter-facts", "hot");
    assert.deepEqual(menu(), ["Flat White", "Decaf Latte"]);
    ticks("filter-facts", "iced");
    assert.deepEqual(menu(), ["Flat White", "Cold Brew", "Decaf Latte"], "hot or iced");
    ticks("filter-facts", "no caffeine");
    assert.deepEqual(menu(), ["Decaf Latte"]);
    // What has no caffeine and what is decaf are both shown, and each card says which it is.
    ticks("filter-groups", "All");
    ticks("filter-facts", "iced");
    assert.deepEqual(menu(), ["Decaf Latte", "Mint Tea"]);
    ticks("filter-facts", "hot");
    assert.deepEqual(menu(), ["Decaf", "Paper Filters", "Stoneware Mug", "Decaf Latte", "Mint Tea", "Ginger Cookie"]);
    for (const shown of $("products").children.filter(({ hidden }) => !hidden)) {
      const [name] = all(shown, "h3");
      const words = /Decaf/.test(name.textContent) ? /decaf/ : /no caffeine/;
      assert.match(all(shown, "p").map(({ textContent }) => textContent).join(), words, name.textContent);
    }
    ticks("filter-groups", "Bakery");
    ticks("filter-facts", "iced");
    assert.deepEqual(menu(), []);
    assert.equal($("nothing-fits").hidden, false);
    $("show-all").fire("click");
    assert.equal(menu().length, PRODUCTS.length);
    assert.equal($("nothing-fits").hidden, true);
    assert.deepEqual([...ticked("filter-groups"), ...ticked("filter-facts")], ["All"]);
    assert.equal(focused, $("products-title"), "the focus is not lost with the button");
    // The link in the header leads to the whole menu.
    ticks("filter-groups", "Beans and gear");
    assert.equal(menu().length, 6);
    $("nav-menu").fire("click");
    assert.equal(menu().length, PRODUCTS.length);
    assert.equal(sent.length, requests, "nothing is asked of the server");
    // The next user begins with the whole menu.
    ticks("filter-groups", "Bakery");
    await logsOut();
    await logsIn("bob");
    assert.equal(menu().length, PRODUCTS.length);
  },

  async a_drink_is_added_with_the_milk_that_was_chosen() {
    adds("flat", "oat milk");
    assert.equal($("choice").open, false, "without a dialog");
    assert.deepEqual(quantities(), { "Flat White with oat milk": 1 });
    assert.match($("basket-status").textContent, /Flat White with oat milk/);
    // The choice of one card is no other card's: each begins with the default, the first.
    adds("siesta");
    adds("brew");
    assert.deepEqual(quantities(), { "Flat White with oat milk": 1, "Decaf Latte with whole milk": 1, "Cold Brew": 1 });
    // The next user begins with the default too.
    await logsOut();
    await logsIn("bob");
    adds("flat");
    assert.deepEqual(quantities(), { "Flat White with whole milk": 1 });
  },

  async a_card_says_how_many_of_it_are_in_the_basket() {
    const held = async (product_id) => {
      await settled();
      const [words] = all(cardOf(product_id), "p").filter(({ className }) => className === "held");
      return words.textContent;
    };
    assert.equal(await held("flat"), "");
    adds("flat", "oat milk");
    adds("flat", "whole milk");
    assert.equal(await held("flat"), "2 in your basket", "whatever its milk");
    assert.equal(await held("siesta"), "");
    // However it changes: in the basket, by the barista, by the way back, and with the user.
    setsQuantity(0, 4);
    assert.equal(await held("flat"), "5 in your basket");
    removes(0);
    assert.equal(await held("flat"), "1 in your basket");
    $("undo").fire("click");
    assert.equal(await held("flat"), "5 in your basket");
    replies[ASSISTANT] = [200, { lines: [line("dark", 2, [])] }];
    await types("two dark roasts");
    assert.equal(await held("dark"), "2 in your basket");
    await logsOut();
    await logsIn("bob");
    assert.equal(await held("flat"), "");
    assert.equal(await held("dark"), "");
  },

  async a_card_says_of_a_drink_whether_it_has_no_caffeine_or_little() {
    const lineOf = (product_id) => all(cardOf(product_id), "p").find(({ className }) => className === "hint").textContent;
    assert.equal(lineOf("flat"), "about Flat White", "one line, and nothing of what it has by nature");
    assert.equal(lineOf("siesta"), "about Decaf Latte, decaf");
    assert.equal(lineOf("mint"), "about Mint Tea, no caffeine");
    // Of a mug it is said only while the menu is narrowed by it.
    assert.equal(lineOf("mug"), "about Stoneware Mug");
    ticks("filter-facts", "no caffeine");
    assert.equal(lineOf("mug"), "about Stoneware Mug, no caffeine");
    assert.equal(lineOf("decaf"), "about Decaf, decaf");
  },
});
