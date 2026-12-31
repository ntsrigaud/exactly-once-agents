// The scenarios of the basket and of what comes after it (`src/eoa/app/static/checkout.js`): the
// order, its confirmation and the answers that are lost, the result, the orders and the statement.
// `../page_harness.js` runs this file, and all that is declared there can be used here.

before({
  a_payment_that_was_going_when_the_page_was_loaded_is_read_until_it_has_ended() {
    answersWith(paid(GOING, 0, 0));
  },
  a_payment_that_ends_after_a_reload_is_said_as_without_it() {
    answersWith(paid({ order_id: "o0", total_cents: 700 }), paid(GOING, 0, 0));
  },
  a_payment_that_ended_during_the_reload_is_said_too() {
    loadedAt = new Date(EXPIRES).getTime() - 1; // it was still going when the page was left
    answersWith(paid({}, 2));
  },
  each_payment_that_goes_on_after_a_reload_is_said() {
    answersWith(paid(GOING, 0, 0), paid({ ...SECOND, ...GOING }, 0, 0));
  },
  a_confirmation_that_was_on_its_way_at_the_reload_is_said_once_it_shows() {
    loadedAt = Date.now();
    answersWith(unpaid());
  },
  the_basket_is_there_again_after_a_reload() {
    holdsBasket(["dark", 2], ["flat", 1, "oat"]);
  },
  what_is_not_sold_any_more_is_left_out_of_a_kept_basket_and_said() {
    holdsBasket(["chocolate", 1], ["flat", 1, "soy"], ["dark", 2]);
  },
  the_kept_basket_of_another_user_is_not_shown() {
    holdsBasket(["dark", 2]);
    replies["GET /api/session"] = [200, { username: "bob", csrf: "c5rf", expires_at: EXPIRES }];
  },
  a_basket_that_cannot_be_kept_does_not_break_the_page() {
    // As a browser does whose settings block what a page keeps.
    Object.defineProperty(view, "sessionStorage", { get() { throw new Error("SecurityError"); } });
  },
});

// What the tab keeps of alice's basket, and what it keeps now: each line as its product, its quantity
// and its option; null when it keeps nothing.
function holdsBasket(...lines) {
  stored.set("eoa-basket", JSON.stringify({
    user: "alice", lines: lines.map(([product_id, quantity, option_id = null]) => ({ product_id, option_id, quantity })),
  }));
}
function keptBasket() {
  const held = stored.get("eoa-basket");
  return held ? JSON.parse(held).lines.map(({ product_id, quantity, option_id }) => [product_id, quantity, option_id]) : null;
}

// Wait until the page has ended its search for a payment, or given it up.
async function searched() {
  while ($("confirm-button").disabled) {
    await settled();
  }
}

// Pay o1, and go back to the basket before the server has answered: what is given holds that answer.
async function leavesPaying() {
  replies[ORDER] = [201, order()];
  await orders();
  const start = later(CONFIRM);
  $("confirm-form").fire("submit");
  await settled();
  await $("cancel").fire("click");
  assert.equal(face(), "basket");
  return start;
}

// The customer presses the mouse or a finger at one place of the window and lets it go at another, each
// as what is there and its place. As in a browser, the sheet hears of a press on what it holds, the
// dimmed page beside it is the dialog itself, and a click belongs to what holds both places.
const BESIDE = (sheet) => [$(sheet), 200, 300];
// `detail` is the browser's count of the clicks at one place in a short time.
function clicks(sheet, [on, ...from], [to, ...until] = [on, ...from], detail = 1) {
  const hears = (kind, target, [clientX, clientY]) =>
    $(sheet).listeners[kind] && $(sheet).fire(kind, { target, clientX, clientY, detail });
  hears("pointerdown", on, from);
  hears("click", on === to ? on : $(sheet), until);
}

scenarios({
  // --- the basket -------------------------------------------------------------------------------------

  async a_basket_is_filled_changed_and_emptied_by_hand() {
    adds("dark");
    assert.match(textOf("basket-status"), /Dark Roast.*\$14\.50/, "the change is announced");
    adds("dark");
    adds("mug");
    assert.deepEqual(basket(), [["Dark Roast", 2, "$29.00", []], ["Stoneware Mug", 1, "$12.00", []]]);
    assert.equal(textOf("basket-link"), "Basket $41.00, 3 items");
    assert.equal($("basket").open, false, "adding goes on in the menu");
    $("basket-link").fire("click");
    assert.equal($("basket").open, true);
    assert.equal(textOf("basket-total"), "$41.00");
    assert.equal(face(), "basket");
    assert.equal(textOf("order-button"), "Pay $41.00");
    assert.equal(all($("basket-lines"), "svg").length, 2, "each line has its drawing");
    assert.equal($("basket-empty").hidden, true);
    assert.equal($("order-form").hidden, false);
    for (const control of ["select", "button"]) {
      const [first] = all($("basket-lines").children[0], control);
      const label = control === "select" ? first.parent.textContent : first.textContent;
      const words = control === "select" ? /^Quantity of Dark Roast/ : /^Remove Dark Roast$/;
      assert.match(label, words, `the ${control} is labelled with its product`);
    }
    setsQuantity(0, 3);
    assert.match(textOf("basket-status"), /Dark Roast.*3.*\$55\.50/);
    assert.equal(textOf("basket-total"), "$55.50");
    const [, second] = $("basket-lines").children;
    removes(0);
    assert.deepEqual(basket(), [["Stoneware Mug", 1, "$12.00", []]]);
    assert.match(textOf("basket-status"), /Dark Roast.*removed.*\$12\.00/);
    assert.equal(focused, all(second, "button")[0], "the focus is not lost with the line");
    removes(0);
    assert.equal(focused, $("basket-title"));
    assert.equal($("basket-empty").hidden, false);
    assert.equal($("order-form").hidden, true);
    assert.equal(sent.filter(({ name }) => !name.startsWith("GET")).length, 0, "it is in the page only");
  },

  async the_basket_keeps_within_its_limits_and_says_so() {
    for (let times = 0; times < 10; times += 1) {
      adds("dark");
    }
    assert.equal($("message").hidden, true);
    adds("dark");
    assert.deepEqual(quantities(), { "Dark Roast": 10 });
    // The limit holds for a product with one milk, and is said so.
    assert.match(message(), /at most 10 of each product, .*each milk/);
    for (const each of ["medium", "decaf", "ground", "filters"]) {
      adds(each);
    }
    assert.equal($("message").hidden, true, "it was about another product");
    adds("mug");
    assert.equal(basket().length, 5);
    assert.match(message(), /at most 5 different products/);
    // The quantities to choose from are those an order can have.
    const offered = all($("basket-lines").children[0], "option").map(({ value }) => value);
    assert.deepEqual(offered, ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"]);
  },

  async what_is_said_of_a_full_basket_goes_with_the_next_change() {
    adds("flat", "whole milk");
    for (const each of ["medium", "decaf", "ground", "filters"]) {
      adds(each);
    }
    for (const change of [() => removes(4), () => setsQuantity(1, 2), () => sets("milk", 0, "oat")]) {
      adds("mug");
      assert.match(message(), /remove one before you add Stoneware Mug/);
      change();
      assert.equal(message(), "", "it is about the basket as it was");
      $("undo").fire("click");
      assert.equal(basket().length, 5);
    }
  },

  async the_same_drink_with_another_milk_is_another_line() {
    adds("flat", "oat milk");
    adds("flat", "whole milk");
    adds("flat", "oat milk");
    assert.deepEqual(quantities(), { "Flat White with oat milk": 2, "Flat White with whole milk": 1 });
    // The assistant's line joins the line with its own milk.
    replies[ASSISTANT] = [200, { lines: [line("flat", 1, ["milk"], "whole")] }];
    await types("a flat white");
    assert.deepEqual(quantities(), { "Flat White with oat milk": 2, "Flat White with whole milk": 2 });
    assert.match(told(), /One Flat White with whole milk/);
    assert.match(basket()[1][3][0], /milk may not be the one you asked for/);
    const stored = { total_cents: 460, lines: [line("flat", 1, undefined, "whole")] };
    replies[ORDER] = [201, order(stored)];
    await orders();
    assert.deepEqual(asked(ORDER)[0].body.lines, [
      { product_id: "flat", option_id: "oat", quantity: 2 },
      { product_id: "flat", option_id: "whole", quantity: 2 },
    ]);
    assert.equal($("order-changed").hidden, false);
    removes(0);
    setsQuantity(0, 1);
    assert.equal($("order-changed").hidden, true, "it is what the order holds");
    adds("flat", "oat milk");
    removes(0);
    assert.equal($("order-changed").hidden, false, "the order has another milk");
    adds("flat", "whole milk");
    servePaid(paid(stored));
    await confirms();
    assert.deepEqual(quantities(), { "Flat White with oat milk": 1 }, "only what was paid is taken out");
  },

  async the_last_change_of_the_basket_can_be_undone() {
    const undo = () => $("undo").fire("click");
    assert.equal($("undo").hidden, true, "nothing was changed yet");
    adds("mug");
    assert.equal($("undo").hidden, false);
    undo();
    assert.deepEqual(basket(), []);
    assert.equal($("undo").hidden, true, "one change is kept, the last");
    assert.equal(focused, $("basket-link"), "the focus is not lost with the button");
    assert.match(textOf("basket-status"), /undone/);
    assert.match(textOf("basket-link"), /empty/);
    // A quantity, a line that was removed, and all that the assistant added at once.
    adds("mug");
    adds("dark");
    setsQuantity(0, 4);
    undo();
    assert.deepEqual(quantities(), { "Stoneware Mug": 1, "Dark Roast": 1 });
    removes(0);
    undo();
    assert.deepEqual(basket().map(([name]) => name), ["Stoneware Mug", "Dark Roast"], "at its place");
    replies[ASSISTANT] = [200, { lines: [line("dark", 2, ["quantity"]), line("filters", 1, [])] }];
    await types("two dark roasts and filters");
    assert.equal(quantities()["Dark Roast"], 3);
    undo();
    assert.deepEqual(basket(), [["Stoneware Mug", 1, "$12.00", []], ["Dark Roast", 1, "$14.50", []]]);
    assert.match(textOf("basket-link"), /^Basket \$26\.50/);
    // What was refused is no change: the one before it can still be undone.
    setsQuantity(0, 10);
    adds("mug");
    assert.match(message(), /at most 10/);
    undo();
    assert.equal(quantities()["Stoneware Mug"], 1);
    // What was paid does not come back, and nothing of it is left for the next user.
    removes(1);
    const mug = { lines: [line("mug", 1)], total_cents: 1200 };
    replies[ORDER] = [201, order(mug)];
    await orders();
    servePaid(paid(mug));
    await confirms();
    assert.deepEqual(basket(), []);
    assert.equal($("undo").hidden, true);
    adds("mug");
    await logsOut();
    await logsIn("bob");
    assert.equal($("undo").hidden, true);
  },

  async an_earlier_order_is_put_into_the_basket_at_today_s_prices() {
    const again = async (at) => {
      all($("orders").children[at], "button")[1].fire("click");
      await settled();
    };
    const old = [
      { ...line("dark", 2), price_cents: 1000, line_cents: 2000 },
      line("flat", 1, undefined, "oat"),
      { ...line("mug", 1), product_id: "gone", name: "Old Kettle" },
      { ...line("siesta", 1), option_id: "soy", option_name: "soy milk" },
    ];
    await lists(paid({ lines: old }), paid({ ...SECOND, lines: [old[2]] }));
    $("orders-link").fire("click");
    await settled();
    assert.match(all($("orders").children[1], "button")[1].textContent, /^Again what you ordered at/);
    adds("dark");
    await again(1);
    assert.deepEqual(basket(), [["Dark Roast", 3, "$43.50", []], ["Flat White with oat milk", 1, "$4.60", []]]);
    assert.match(textOf("basket-status"), /today's prices: 2 × Dark Roast, 1 × Flat White with oat milk/);
    assert.equal($("basket-left").hidden, false);
    assert.match(textOf("basket-left"), /Not sold any more.*Old Kettle and Decaf Latte with soy milk/);
    assert.deepEqual([$("orders-sheet").open, $("basket").open, face()], [false, true, "basket"]);
    assert.equal(focused, $("basket-title"), "for the customer to check");
    assert.equal(asked(ORDER).length, 0, "nothing is ordered by it");
    assert.equal($("message").hidden, true);
    // It is one change, and what was said of it goes with the next one.
    $("undo").fire("click");
    assert.deepEqual(quantities(), { "Dark Roast": 1 });
    assert.equal($("basket-left").hidden, true);
    // Nothing of the order is sold any more: the basket stays as it was.
    await again(0);
    assert.deepEqual(quantities(), { "Dark Roast": 1 });
    assert.match(textOf("basket-status"), /Nothing was added/);
    assert.match(textOf("basket-left"), /Old Kettle/);
    // The limits hold here too, and what did not fit is said.
    setsQuantity(0, 9);
    await again(1);
    assert.equal(quantities()["Dark Roast"], 10);
    assert.match(textOf("basket-left"), /at most 10 of each product.*Dark Roast/);
    await logsOut();
    assert.equal($("basket-left").hidden, true);
    assert.equal($("basket-left").text, "");
  },

  async that_today_s_prices_apply_to_an_order_placed_again_can_be_seen() {
    const again = async (at) => {
      $("orders-link").fire("click");
      await settled();
      all($("orders").children[at], "button")[1].fire("click");
      await settled();
    };
    const gone = { ...line("mug", 1), product_id: "gone", name: "Old Kettle" };
    await lists(paid({ lines: [gone] }), paid({ ...SECOND, lines: [line("dark", 1), gone] }));
    await again(0);
    assert.equal(textOf("basket-prices"), `Added from your order of ${page.clock(EXPIRES)}, at today's prices. Please check it.`);
    assert.match(textOf("basket-left"), /Old Kettle/, "beside what was left out");
    // It is said of what was just added, and nothing of it stays for later.
    setsQuantity(0, 2);
    assert.equal($("basket-prices").hidden, true);
    await again(1);
    assert.match(textOf("basket-left"), /Old Kettle/);
    assert.equal($("basket-prices").hidden, true, "nothing was added");
    await again(0);
    assert.equal($("basket-prices").hidden, false);
    await logsOut();
    assert.deepEqual([$("basket-prices").hidden, $("basket-prices").text], [true, ""]);
  },

  async an_order_of_an_earlier_day_has_its_date_beside_its_time() {
    const now = new Date();
    const time = (at) => new Date(at).toLocaleTimeString();
    const [old, today] = [page.clock(EXPIRES), page.clock(now.toISOString())];
    assert.equal(today, time(now), "of today the time is enough");
    assert.ok(old.endsWith(`, ${time(EXPIRES)}`), old);
    assert.match(old, /Dec.*26.*2026|26.*Dec.*2026/);
    await lists(paid(), paid({ ...SECOND, created_at: now.toISOString() }));
    const [newer, older] = inOrders(() => $("orders").children.map(({ textContent }) => textContent));
    assert.ok(older.includes(`${old}, $12.50`), older);
    assert.ok(newer.includes(`${today}, $20.00`), newer);
    assert.deepEqual(statement().map(([at]) => at), [old, old], "each charge has its own");
    await shows(1);
    $("result-more").open = true;
    assert.ok(textOf("result-details").startsWith(`Order of ${old}: `));
  },

  // --- the order ----------------------------------------------------------------------------------------

  async confirms_the_order_the_server_stored() {
    adds("dark");
    adds("mug");
    setsQuantity(0, 2);
    // The server's prices and address are shown, whatever the page would have computed.
    const stored = order({
      total_cents: 4300,
      recipient: "stored@example.org",
      lines: [{ ...line("dark", 2), price_cents: 1550, line_cents: 3100 }, line("mug", 1)],
    });
    replies[ORDER] = [201, stored];
    await pays();
    assert.deepEqual(asked(ORDER)[0].body, {
      lines: [{ product_id: "dark", option_id: null, quantity: 2 }, { product_id: "mug", option_id: null, quantity: 1 }],
      recipient: "ada@example.org",
    }, "no price and no total leaves the page");
    assert.equal($("order").hidden, false);
    const shown = $("order-lines").children.map((each) => all(each, "td").map((cell) => cell.textContent));
    assert.deepEqual(shown, [["Dark Roast", "2", "$15.50", "$31.00"], ["Stoneware Mug", "1", "$12.00", "$12.00"]]);
    assert.equal(textOf("order-total"), "$43.00");
    assert.equal(textOf("order-recipient"), "stored@example.org");
    assert.match(textOf("confirm-button"), /\$43\.00/);
    assert.equal(focused, $("order-title"));
    assert.equal(asked(CONFIRM).length, 0, "nothing is confirmed by showing it");
    servePaid(paid({ total_cents: 4300, recipient: stored.recipient, lines: stored.lines }));
    await confirms();
    const [request] = asked(CONFIRM);
    assert.deepEqual(request.body, {}, "the shop knows no fix and no failure to choose");
    assert.equal(request.headers["X-EOA-CSRF"], "c5rf");
    assert.equal(request.headers["Content-Type"], "application/json");
    assert.equal($("order").hidden, true);
    assert.equal(outcome()[0], "Paid");
    assert.equal($("outcome").className, "outcome good");
    assert.equal(focused, $("result-title"));
  },

  async the_milk_of_a_line_is_changed_in_the_basket() {
    adds("flat", "oat milk");
    adds("mug");
    adds("flat", "whole milk");
    $("basket-link").fire("click");
    assert.match(fieldOf("milk", 0).parent.textContent, /^Milk of Flat White with oat milk/, "it has a name");
    assert.equal(fieldOf("milk", 1), undefined, "a mug has no milk");
    sets("milk", 0, "none");
    assert.deepEqual(quantities(), { "Flat White with no milk": 1, "Stoneware Mug": 1, "Flat White with whole milk": 1 });
    assert.equal(basket()[0][0], "Flat White with no milk", "at its place");
    assert.equal(focused, fieldOf("milk", 0), "the focus is not lost with the field");
    // The same drink with the same milk is one line.
    sets("milk", 0, "whole");
    assert.deepEqual(quantities(), { "Stoneware Mug": 1, "Flat White with whole milk": 2 });
    $("undo-here").fire("click");
    assert.deepEqual(quantities(), { "Flat White with no milk": 1, "Stoneware Mug": 1, "Flat White with whole milk": 1 });
    assert.equal(focused, $("basket-title"), "the focus is not lost with the button");
    // Within the limits of an order, and what is refused changes nothing.
    setsQuantity(2, 10);
    sets("milk", 0, "whole");
    assert.match(message(), /at most 10 of each product/);
    assert.deepEqual(quantities(), { "Flat White with no milk": 1, "Stoneware Mug": 1, "Flat White with whole milk": 10 });
    removes(2);
    // A milk that was to be checked has been chosen now, and the order has it.
    removes(0);
    replies[ASSISTANT] = [200, { lines: [line("flat", 1, ["milk"], "whole")] }];
    await types("a flat white");
    assert.equal(basket()[1][3].length, 1);
    sets("milk", 1, "oat");
    assert.deepEqual(basket()[1], ["Flat White with oat milk", 1, "$4.60", []]);
    await orders();
    assert.deepEqual(asked(ORDER)[0].body.lines[1], { product_id: "flat", option_id: "oat", quantity: 1 });
  },

  // --- one press on Pay -----------------------------------------------------------------------------------

  async one_press_pays_the_order_that_the_sheet_showed() {
    adds("flat", "oat milk");
    adds("mug");
    setsQuantity(0, 2);
    const stored = { total_cents: 2120, lines: [line("flat", 2, undefined, "oat"), line("mug", 1)] };
    const made = later(ORDER);
    servePaid(paid(stored));
    const answer = replies[CONFIRM];
    const start = later(CONFIRM);
    $("basket-link").fire("click");
    assert.equal(textOf("order-button"), "Pay $21.20");
    await pays();
    assert.equal(face(), "paying");
    assert.equal(textOf("paying-text"), "Paying $21.20");
    assert.equal(asked(CONFIRM).length, 0, "the server's order is not known yet");
    made.answer([201, order(stored)]);
    await settled();
    assert.equal(asked(CONFIRM).length, 1, "it is just what the sheet showed");
    assert.deepEqual(asked(CONFIRM)[0].body, {});
    assert.equal(face(), "paying");
    start.answer(answer);
    await settled();
    assert.equal(face(), "result");
    assert.equal(outcome()[0], "Paid");
    assert.match(outcome()[1], /charged once, \$21\.20/);
    assert.equal(focused, $("result-title"));
    assert.deepEqual(basket(), []);
    assert.equal(asked(ORDER).length, 1);
    assert.equal(asked(CONFIRM).length, 1);
  },

  async an_order_that_is_not_what_the_sheet_showed_takes_a_second_press() {
    const milk = (option, quantity = 1) => line("flat", quantity, undefined, option);
    const dearer = { ...milk("oat"), price_cents: 510, line_cents: 510 };
    const whys = new Set();
    for (const [stored, why] of [
      [{ lines: [line("brew", 1)] }, /other products or quantities/],
      [{ lines: [milk("whole")] }, /other products or quantities/],
      [{ lines: [milk("oat", 2)] }, /other products or quantities/],
      [{ lines: [milk("oat"), line("mug", 1)] }, /other products or quantities/],
      [{ lines: [] }, /other products or quantities/],
      [{ lines: [dearer], total_cents: 510 }, /^Flat White with oat milk costs \$5\.10 now, not \$4\.60\.$/],
      [{ lines: [dearer] }, /costs \$5\.10 now/],
      [{ total_cents: 510 }, /^The total is \$5\.10 now, not \$4\.60\.$/],
      [{ recipient: "eve@example.org" }, /another address/],
    ]) {
      await logsIn("alice");
      adds("flat", "oat milk");
      const held = { total_cents: 460, lines: [milk("oat")], ...stored };
      replies[ORDER] = [201, order(held)];
      const before = asked(CONFIRM).length;
      await pays();
      assert.equal(asked(CONFIRM).length, before, "nothing is confirmed");
      assert.equal(face(), "order");
      assert.equal(focused, $("order-title"));
      assert.equal($("order-why").hidden, false);
      assert.match(textOf("order-why"), why);
      whys.add(textOf("order-why"));
      assert.equal($("order-uncharged").hidden, false);
      assert.equal($("order-lines").children.length, held.lines.length);
      assert.equal(textOf("order-recipient"), held.recipient || "ada@example.org");
      assert.equal(textOf("confirm-button"), held.total_cents === 510 ? "Pay $5.10" : "Pay $4.60");
      assert.equal(basket().length, 1);
      servePaid(paid(held));
      await confirms();
      assert.equal(asked(CONFIRM).length, before + 1, "the second press confirms it");
      assert.equal(face(), "result");
      await logsOut();
    }
    assert.equal(whys.size, 4);
  },

  async a_basket_that_changes_before_the_answer_is_a_difference() {
    // By hand in the menu, with the sheet closed, or by an answer of the barista's.
    for (const [change, says] of [
      [() => adds("mug"), "order-changed"],
      [() => { adds("mug"); removes(1); }, "order-why"], // as it was, and still not left alone
      [() => types("a mug"), "order-changed"],
    ]) {
      await logsIn("alice");
      adds("ground");
      replies[ASSISTANT] = [200, { lines: [line("mug", 1, [])] }];
      const made = later(ORDER);
      await pays();
      $("basket").close();
      await change();
      made.answer([201, order()]);
      await settled();
      assert.equal(asked(CONFIRM).length, 0);
      assert.match(textOf("basket-link"), /^Check your order · Basket/, "it does not look paid");
      $("basket-link").fire("click");
      assert.equal(face(), "order");
      const said = ["order-why", "order-changed"].filter((id) => !$(id).hidden);
      assert.deepEqual(said, [says], "it is said once");
      if (says === "order-why") {
        assert.equal(textOf(says), "Your basket was changed after you pressed Pay.");
      }
      await logsOut();
    }
  },

  async a_double_press_on_pay_starts_one_payment() {
    adds("ground");
    servePaid(paid());
    const answer = replies[CONFIRM];
    const [made, start] = [later(ORDER), later(CONFIRM)];
    $("basket-link").fire("click");
    $("recipient").value = "ada@example.org";
    const presses3 = () => {
      for (let times = 0; times < 3; times += 1) {
        $("order-form").fire("submit");
        $("confirm-form").fire("submit");
      }
    };
    presses3();
    assert.equal($("order-button").disabled, true);
    await settled();
    assert.equal(asked(ORDER).length, 1);
    made.answer([201, order()]);
    await settled();
    assert.equal($("confirm-button").disabled, true);
    $("confirm-form").fire("submit");
    await settled();
    start.answer(answer);
    await settled();
    presses3(); // the sheet has neither form any more, and there is no order to confirm
    await settled();
    assert.equal(asked(CONFIRM).length, 1);
    assert.equal(asked(ORDER).at(-1).body.lines.length, 0, "what was paid is not in the basket");
    // The second click of a double click may meet the button of the order that has appeared.
    const click = (detail) => {
      let stopped = false;
      $("confirm-button").fire("click", { detail, preventDefault() { stopped = true; } });
      return stopped;
    };
    assert.deepEqual([click(1), click(2)], [false, true]);
  },

  async a_lost_answer_to_the_one_press_offers_the_same_order_alone() {
    // It is found: the press is not made again.
    adds("ground");
    replies[CONFIRM] = LOST;
    const list = later(LIST);
    await pays();
    assert.equal(face(), "order");
    assert.match(warned(), /may have started: this page is looking for it/);
    assert.equal($("confirm-button").disabled, true, "nothing is paid while the page looks");
    assert.equal($("order-uncharged").hidden, true);
    assert.match(textOf("basket-link"), /^Payment not known · Basket \$12\.50/);
    answersWith(paid());
    list.answer(replies[LIST]);
    await settled();
    assert.equal(face(), "result");
    assert.match(message(), /did start/);
    assert.deepEqual(basket(), []);
    assert.equal(asked(CONFIRM).length, 1);
    await logsOut();
    // It is not found: the button confirms the order that was made, which starts one payment.
    replies[LIST] = NO_ORDERS;
    await logsIn("alice");
    adds("ground");
    const before = asked(ORDER).length;
    await pays();
    await searched();
    assert.equal(face(), "order");
    assert.equal(warned(), "The shop did not answer, so your payment may have started: it is not among your orders so far. Paying this order again cannot start a second payment.");
    assert.equal($("confirm-button").disabled, false);
    servePaid(paid());
    await confirms();
    assert.equal(asked(ORDER).length, before + 1, "no other order was made");
    assert.equal(outcome()[0], "Paid");
    assert.equal(warned(), "");
  },

  async beside_a_payment_that_may_have_started_a_new_order_takes_a_second_press() {
    adds("ground");
    replies[CONFIRM] = LOST;
    await pays();
    await searched();
    await $("cancel").fire("click");
    assert.equal(face(), "basket");
    assert.match(warned(), /look at your orders before you pay again/);
    replies[ORDER] = [201, order({ order_id: "o2" })]; // in everything what the sheet shows
    replies["POST /api/orders/o2/confirm"] = [202, { run_id: "app-o2" }];
    await pays();
    assert.equal(asked("POST /api/orders/o2/confirm").length, 0);
    assert.equal(face(), "order");
    assert.match(textOf("order-earlier-text"), /not known yet whether an earlier payment/);
    assert.equal($("order-why").hidden, true, "nothing differs");
    assert.match(warned(), /look at your orders before you pay again/);
    // Once the user has looked, one press is enough again.
    await $("unanswered-orders").fire("click");
    assert.equal($("orders-sheet").open, true);
    await $("unanswered-seen").fire("click");
    assert.equal(warned(), "");
    $("basket-link").fire("click");
    assert.equal(face(), "order");
    assert.equal($("order-earlier").hidden, true, "the user has looked");
    await $("cancel").fire("click");
    answersWith(paid({ order_id: "o2" }));
    await pays();
    assert.equal(asked("POST /api/orders/o2/confirm").length, 1);
    assert.equal(outcome()[0], "Paid");
  },

  async a_refusal_of_the_one_press_says_what_to_do() {
    adds("ground");
    // Busy: the same order can be confirmed again.
    replies[CONFIRM] = [503, { error: "busy" }];
    await pays();
    assert.equal(face(), "order");
    assert.match(message(), /Nothing was started.*Try again/);
    assert.equal(warned(), "");
    assert.equal($("order-uncharged").hidden, false);
    // Too old: the basket is there to be paid anew.
    replies[CONFIRM] = [409, { error: "not_confirmable" }];
    await confirms();
    assert.equal(face(), "basket");
    assert.equal(focused, $("basket-title"));
    assert.match(message(), /too old, so nothing was started.*Look at your orders/);
    assert.equal(basket().length, 1);
    // No order was made.
    replies[ORDER] = LOST;
    await pays();
    assert.equal(face(), "basket");
    assert.match(message(), /Nothing was charged/);
    replies[ORDER] = [201, order()];
    servePaid(paid());
    await pays();
    assert.equal(outcome()[0], "Paid");
  },

  async an_order_said_to_be_paid_already_is_looked_for_before_its_basket_is_paid_again() {
    // A browser may send a request twice, and the answer to the second one is all that it shows.
    adds("ground");
    answersWith(paid());
    replies[CONFIRM] = [409, { error: "not_confirmable" }];
    await pays();
    assert.equal(warned(), "Your payment of $12.50 went through.");
    assert.deepEqual(basket(), [], "its basket cannot be paid a second time");
    await logsOut();
    // The list cannot be read: that nothing has started is not known.
    replies[LIST] = NO_ORDERS;
    await logsIn("alice");
    adds("ground");
    replies[LIST] = LOST;
    await pays();
    assert.match(warned(), /may have started/);
    assert.equal(basket().length, 1);
  },

  async a_press_of_an_earlier_user_shows_the_next_one_nothing() {
    for (const name of [ORDER, CONFIRM]) {
      await logsIn("alice");
      adds("ground");
      replies[ORDER] = [201, order()];
      const held = later(name);
      const before = asked(CONFIRM).length;
      await pays();
      assert.equal(face(), "paying");
      await logsOut();
      assert.equal($("basket").open, false);
      await logsIn("bob");
      adds("mug");
      $("basket-link").fire("click");
      assert.equal(face(), "basket");
      held.answer(name === ORDER ? [201, order()] : [202, { run_id: "app-o1" }]);
      await settled();
      assert.equal(face(), "basket");
      assert.equal(asked(CONFIRM).length - before, name === ORDER ? 0 : 1, "bob's page confirms nothing");
      assert.deepEqual(quantities(), { "Stoneware Mug": 1 });
      assert.equal(textOf("basket-link"), "Basket $12.00, 1 item");
      await logsOut();
    }
  },

  // --- what the sheet says while a payment before this order becomes known ---------------------------------

  async a_slow_answer_of_an_earlier_payment_is_said_beside_the_next_pay() {
    for (const [first, words] of [
      [paid(), "Your earlier payment of $12.50 went through."],
      [paid({}, 2), "Your earlier payment of $12.50 was charged twice: you paid $25.00 instead of $12.50."],
      [paid(GOING, 0, 0), "Your earlier payment of $12.50 has started."],
      [paid({ status: "interrupted" }, 1, 0), "Your earlier payment of $12.50 has started, and it is not known yet how it ends."],
      [paid({ status: "run_failed" }, 0, 0), "Your earlier payment of $12.50 failed, and your card was not charged."],
      [paid({ status: "run_failed" }, 1, 0), "Your earlier payment of $12.50 failed, but your card was charged."],
    ]) {
      await logsIn("alice");
      const start = await leavesPaying();
      await ordersAnother();
      assert.match(textOf("order-earlier-text"), /^It is not known yet whether an earlier payment/);
      assert.equal($("confirm-button").disabled, true, "the page waits for the answer");
      answersWith(first);
      start.answer([202, { run_id: "app-o1" }]);
      await settled();
      assert.equal(face(), "order", "the order that waits is not pushed aside");
      assert.equal(textOf("order-earlier-text"), words);
      assert.equal(warned(), "", "it is said once");
      assert.equal($("order-uncharged").hidden, false, "that is of the new order alone");
      assert.equal($("confirm-button").disabled, false);
      assert.equal(asked("POST /api/orders/o2/confirm").length, 0, "nothing is paid without a press beside it");
      // What became of it is one press away, and the order is still there after it.
      await $("order-earlier-orders").fire("click");
      await settled();
      assert.equal($("orders-sheet").open, true);
      assert.match(warned(), /^Your earlier payment of \$12\.50/, "it is said there too");
      await shows(0);
      assert.equal(face(), "result");
      assert.equal($("result-earlier").hidden, false);
      assert.equal(warned(), "");
      $("result-back").fire("click");
      assert.equal(face(), "order");
      assert.equal($("order-earlier").hidden, true, "the user has seen it");
      assert.equal(textOf("order-total"), "$20.00");
      replies[LIST] = NO_ORDERS;
      replies["GET /api/statement"] = statementOf([]);
      await logsOut();
    }
  },

  async an_earlier_payment_that_the_list_has_is_known_before_its_answer() {
    const start = await leavesPaying();
    answersWith(paid());
    await ordersAnother(); // the list is read beside it
    assert.equal(textOf("order-earlier-text"), "Your earlier payment of $12.50 went through.");
    assert.equal($("confirm-button").disabled, true, "its answer is still on the way");
    assert.deepEqual(basket(), [], "it was paid");
    start.answer(LOST);
    await settled();
    assert.equal(textOf("order-earlier-text"), "Your earlier payment of $12.50 went through.");
    assert.equal($("confirm-button").disabled, false);
  },

  async a_late_refusal_of_an_earlier_payment_is_said_of_that_one() {
    for (const [answer, words] of [
      [[503, { error: "busy" }], /^Your earlier order of \$12\.50: Nothing was started/],
      [[409, { error: "not_confirmable" }], /^Your earlier order of \$12\.50: This order .* too old/],
    ]) {
      await logsIn("alice");
      const start = await leavesPaying();
      await ordersAnother();
      assert.match(textOf("order-why"), /The total is \$20\.00 now/, "what differs is said too");
      start.answer(answer);
      await settled();
      assert.equal(face(), "order");
      assert.match(message(), words);
      assert.equal($("order-earlier").hidden, true, "it is known now that nothing has started");
      assert.match(textOf("order-why"), /The total is \$20\.00 now/, "that is still so");
      assert.equal(warned(), "");
      await logsOut();
    }
  },

  async an_earlier_payment_that_is_refused_while_the_next_order_is_made_is_named() {
    for (const [answer, words] of [
      [[503, { error: "busy" }], /^Your earlier order of \$12\.50: Nothing was started/],
      [[409, { error: "not_confirmable" }], /^Your earlier order of \$12\.50: This order .* too old/],
    ]) {
      await logsIn("alice");
      const start = await leavesPaying();
      const made = later(ORDER);
      await pays();
      assert.equal(face(), "paying", "the next order is being made");
      start.answer(answer);
      await settled();
      assert.match(message(), words);
      made.answer([201, order(SECOND)]);
      await settled();
      await logsOut();
    }
  },

  async an_earlier_payment_that_is_answered_while_the_next_order_is_made_comes_first() {
    const start = await leavesPaying();
    const made = later(ORDER);
    await pays();
    assert.equal(face(), "paying");
    answersWith(paid());
    start.answer([202, { run_id: "app-o1" }]);
    await settled();
    made.answer([201, order({ order_id: "o2" })]);
    await settled();
    assert.equal(asked("POST /api/orders/o2/confirm").length, 0);
    assert.equal(face(), "result");
    assert.equal(outcome()[0], "Paid");
    assert.equal($("result-earlier").hidden, false);
    $("result-back").fire("click");
    assert.equal(face(), "order");
    assert.equal(textOf("confirm-button"), "Pay $12.50");
  },

  async a_payment_that_was_found_holds_the_next_press_until_the_user_has_seen_it() {
    await losesConfirmation();
    await $("cancel").fire("click");
    answersWith(paid());
    await $("orders-link").fire("click");
    assert.match(warned(), /did start/);
    const same = { order_id: "o2", total_cents: 1200, lines: [line("mug", 1)] };
    replies[ORDER] = [201, order(same)]; // in everything what the sheet shows
    replies["POST /api/orders/o2/confirm"] = [202, { run_id: "app-o2" }];
    adds("mug");
    await pays();
    assert.equal(asked("POST /api/orders/o2/confirm").length, 0);
    assert.equal(face(), "order");
    assert.equal(textOf("order-earlier-text"), "Your earlier payment of $12.50 went through.");
    assert.equal($("order-why").hidden, true, "nothing differs");
    answersWith(paid(), paid(same));
    await confirms();
    assert.equal(asked("POST /api/orders/o2/confirm").length, 1);
    assert.match(outcome()[1], /\$12\.00/);
    assert.match(warned(), /\$12\.50/, "the other one has not been looked at");
  },

  async how_a_payment_ended_is_said_in_a_sheet_that_shows_something_else() {
    await orders();
    servePaid(paid(GOING, 0, 0));
    adds("mug");
    await confirms();
    assert.equal(outcome()[0], "Paying");
    $("result-back").fire("click");
    assert.equal(face(), "basket");
    assert.equal(warned(), "", "the user has seen that it goes on");
    answersWith(paid({}, 2));
    await settled();
    assert.equal(face(), "basket", "the user is not taken away from it");
    assert.equal(warned(), "Your payment of $12.50 was charged twice: you paid $25.00 instead of $12.50.");
    await ordersAnother();
    assert.equal(textOf("order-earlier-text"), "Your earlier payment of $12.50 was charged twice: you paid $25.00 instead of $12.50.");
    assert.equal(warned(), "");
  },

  async what_the_order_holds_is_compared_with_the_basket_as_it_is_now() {
    replies[ORDER] = [201, order({ lines: [line("ground", 2)], total_cents: 2500 })];
    await pays();
    assert.match(textOf("order-why"), /other products or quantities/);
    $("basket").close();
    setsQuantity(0, 2);
    $("basket-link").fire("click");
    assert.equal(face(), "order");
    assert.equal($("order-why").hidden, true, "it has the same by now");
    assert.equal($("order-changed").hidden, true);
  },

  async a_later_list_settles_an_order_that_was_too_old() {
    await lists(paid({ order_id: "o0" }));
    await orders();
    replies[CONFIRM] = [409, { error: "not_confirmable" }];
    const old = later(LIST);
    const over = $("confirm-form").fire("submit");
    await settled();
    // Another read overtakes the one for this order, whose answer is dropped.
    const next = later(LIST);
    $("orders-link").fire("click");
    await settled();
    old.answer(NO_ORDERS);
    await over;
    next.answer(NO_ORDERS);
    await settled();
    assert.equal(warned(), "", "it started nothing, and can start nothing any more");
    // So does the next list after one that could not be read.
    await orders();
    replies[LIST] = LOST;
    await confirms();
    assert.match(warned(), /may have started/);
    replies[LIST] = NO_ORDERS;
    await $("orders-link").fire("click");
    assert.equal(warned(), "");
  },

  async what_was_read_before_a_payment_is_not_said_after_it() {
    await $("orders-link").fire("click");
    assert.equal(textOf("orders-none"), "");
    assert.equal(textOf("statement-none"), "");
    await orders();
    servePaid(paid());
    replies[LIST] = LOST;
    await confirms();
    await $("orders-link").fire("click");
    assert.equal($("orders-none").hidden, true, "there is one, which could not be read yet");
    assert.equal($("statement-none").hidden, true, "it may be charged by now");
  },

  async a_payment_that_the_page_reads_again_is_not_said_to_be_given_up() {
    await lists(paid({ status: "interrupted" }, 1, 0));
    const waitsLong = async () => {
      for (let times = 0; times < 40; times += 1) {
        await settled();
      }
    };
    await waitsLong();
    assert.equal($("reading-ended").hidden, false);
    await $("orders-link").fire("click");
    assert.equal($("reading-ended").hidden, true, "it is read again for this press");
    await waitsLong();
    assert.equal($("reading-ended").hidden, false);
    answersWith(paid());
    await $("orders-link").fire("click");
    await settled();
    assert.match(ordersSay(), /12\.50paid/);
    assert.equal($("reading-ended").hidden, true, "it is known how it ended");
  },

  // --- the sheets -----------------------------------------------------------------------------------------

  async closing_the_sheet_hides_nothing_of_a_payment() {
    adds("ground");
    servePaid(paid(GOING, 0, 0));
    const answer = replies[CONFIRM];
    const start = later(CONFIRM);
    await pays();
    $("basket").close(); // as the Escape key does
    await settled();
    const elsewhere = focused;
    assert.match(textOf("basket-link"), /^Paying · Basket \$12\.50/);
    start.answer(answer);
    await settled();
    assert.equal(textOf("basket-link"), "Paying, empty");
    $("basket-link").fire("click");
    assert.equal(face(), "result");
    assert.equal(outcome()[0], "Paying");
    $("basket-close").fire("click");
    answersWith(paid({}, 2));
    await settled();
    assert.equal(focused, elsewhere, "the focus is not taken from the user");
    assert.equal($("basket").open, false);
    assert.equal(textOf("basket-link"), "You paid twice, empty");
    assert.equal($("basket-link").className, "basket-link bad");
    assert.equal(textOf("basket-status"), "You paid twice.", "it is said on the page");
    assert.equal($("notices").parent, $("page-notices"));
    adds("mug");
    assert.equal(textOf("basket-link"), "You paid twice · Basket $12.00, 1 item");
    $("basket-link").fire("click");
    assert.equal(face(), "result", "the result comes first");
    assert.equal($("result-back").hidden, false);
    $("result-done").fire("click");
    // It was seen: the basket is the basket again, and the orders keep the rest.
    $("basket-link").fire("click");
    assert.equal(face(), "basket");
    assert.equal(textOf("basket-link"), "Basket $12.00, 1 item");
    assert.match(ordersSay(), /paid twice/);
  },

  async a_lost_answer_is_said_when_the_sheet_is_closed_too() {
    adds("ground");
    replies[CONFIRM] = LOST;
    await pays();
    assert.equal($("notices").parent, $("basket-notices"), "a page behind a sheet is not read");
    $("basket").close();
    await settled();
    assert.equal($("notices").parent, $("page-notices"));
    assert.match(warned(), /may have started/);
    assert.match(textOf("basket-link"), /^Payment not known/);
    // The orders are one press away, and are read again for it.
    answersWith(paid());
    await $("unanswered-orders").fire("click");
    await settled();
    assert.equal($("orders-sheet").open, true);
    assert.equal($("notices").parent, $("orders-notices"));
    assert.equal(focused, $("orders-title"));
    assert.match(warned(), /did start/);
    assert.deepEqual(basket(), []);
    assert.doesNotMatch(textOf("basket-link"), /not known/);
  },

  async the_focus_goes_into_a_sheet_and_back() {
    for (const [button, sheet, title, close] of [
      ["basket-link", "basket", "basket-title", "basket-close"],
      ["orders-link", "orders-sheet", "orders-title", "orders-close"],
    ]) {
      for (const closes of [() => $(close).fire("click"), () => $(sheet).close()]) {
        focused = $(button);
        await $(button).fire("click");
        assert.equal($(sheet).open, true);
        assert.equal(focused, $(title));
        closes();
        await settled();
        assert.equal($(sheet).open, false);
        assert.equal(focused, $(button));
      }
    }
    // One of them is open at a time, as the page's `openBasket` for the barista has it too.
    $("orders-link").fire("click");
    page.openBasket();
    assert.deepEqual([$("orders-sheet").open, $("basket").open], [false, true]);
    page.openBasket();
    assert.equal(focused, $("basket-title"));
  },

  async a_click_beside_a_sheet_closes_it_as_its_button_does() {
    adds("mug");
    for (const [button, sheet] of [["basket-link", "basket"], ["orders-link", "orders-sheet"]]) {
      focused = $(button);
      await $(button).fire("click");
      await settled();
      const before = sent.length;
      clicks(sheet, BESIDE(sheet));
      await settled();
      assert.equal($(sheet).open, false, sheet);
      assert.equal(focused, $(button), "the focus goes back to what opened it");
      assert.equal($("notices").parent, $("page-notices"));
      assert.deepEqual([basket().length, sent.length], [1, before], "it does nothing else");
    }
  },

  async a_double_click_on_what_opens_a_sheet_leaves_it_open() {
    adds("mug");
    for (const [button, sheet, title] of [
      ["basket-link", "basket", "basket-title"],
      ["orders-link", "orders-sheet", "orders-title"],
    ]) {
      // The second click is where the button was, which is beside the sheet in a wide window.
      focused = $(button);
      await $(button).fire("click", { detail: 1 });
      clicks(sheet, BESIDE(sheet), BESIDE(sheet), 2);
      await settled();
      assert.equal($(sheet).open, true, sheet);
      assert.equal(focused, $(title), "the focus is in the sheet");
      // Who then clicks beside it twice closes it with the first of the two. The page gets the second.
      clicks(sheet, BESIDE(sheet), BESIDE(sheet), 1);
      await settled();
      assert.equal($(sheet).open, false, sheet);
    }
  },

  async the_rest_of_a_double_click_that_opened_a_sheet_does_nothing_in_it() {
    // In a narrow window the second click is on what the sheet has where the button was.
    adds("mug");
    adds("mug");
    const had = () => quantities()["Stoneware Mug"];
    for (const [button, sheet, close] of [
      ["basket-link", "basket", "basket-close"],
      ["orders-link", "orders-sheet", "orders-close"],
    ]) {
      const opens = () => $(button).fire("click", { detail: 1 });
      await opens();
      $(close).fire("click", { detail: 2 });
      $(close).fire("click", { detail: 3 });
      await settled();
      assert.equal($(sheet).open, true, `${close} is not pressed by it`);
      $(close).fire("click", { detail: 1 });
      await settled();
      assert.equal($(sheet).open, false, `${close} is pressed`);
      await opens();
      $(close).fire("click", { detail: 0 });
      await settled();
      assert.equal($(sheet).open, false, "with the keyboard too");
    }
    $("basket-link").fire("click", { detail: 1 });
    $("undo-here").fire("click", { detail: 2 });
    assert.equal(had(), 2, "nothing is undone by it");
    // After a click of its own, a double click in the sheet is two clicks, as before.
    $("undo-here").fire("click", { detail: 1 });
    assert.equal(had(), 1);
    $("basket-close").fire("click", { detail: 2 });
    await settled();
    assert.equal($("basket").open, false);
  },

  async a_press_that_is_not_all_beside_a_sheet_leaves_it_open() {
    adds("mug");
    for (const [button, sheet, field] of [
      ["basket-link", "basket", $("recipient")],
      ["orders-link", "orders-sheet", $("delete-password")],
    ]) {
      $(button).fire("click");
      const select = fieldOf("quantity", 0);
      const stays = (what) => assert.equal($(sheet).open, true, `${sheet}: ${what}`);
      clicks(sheet, [field, 700, 400], BESIDE(sheet));
      stays("a text is selected, and the mouse let go beside it");
      clicks(sheet, BESIDE(sheet), [field, 700, 400]);
      stays("a press that began beside it ends in it");
      clicks(sheet, [$(sheet), 995, 300]);
      stays("its scroll bar, or where it is empty");
      clicks(sheet, [$(sheet), 995, 300], BESIDE(sheet));
      stays("its scroll bar is moved with the mouse far from it");
      clicks(sheet, [select, 0, 0]);
      clicks(sheet, [select, 400, 700]);
      stays("a choice in a list that is longer than the sheet");
      for (const target of [$(sheet), field]) {
        $(sheet).listeners.click({ target, clientX: 0, clientY: 0 });
        stays("a key presses a button, or the press began before the sheet was there");
      }
      clicks(sheet, BESIDE(sheet));
      assert.equal($(sheet).open, false, "and one that is all beside it closes it");
      await settled();
    }
  },

  async a_payment_goes_on_after_a_click_beside_the_sheet_and_its_end_is_told() {
    adds("ground");
    servePaid(paid(GOING, 0, 0));
    const answer = replies[CONFIRM];
    const start = later(CONFIRM);
    await pays();
    clicks("basket", BESIDE("basket"));
    await settled();
    assert.equal($("basket").open, false);
    assert.match(textOf("basket-link"), /^Paying · Basket \$12\.50/);
    start.answer(answer);
    await settled();
    assert.equal(textOf("basket-link"), "Paying, empty");
    answersWith(paid());
    await settled();
    assert.equal(asked(CONFIRM).length, 1);
    assert.equal(textOf("basket-link"), "Paid, empty");
    assert.equal(textOf("basket-status"), "Paid.", "it is said on the page");
    $("basket-link").fire("click");
    assert.equal(face(), "result");
  },

  async the_basket_opens_with_its_first_line_in_sight() {
    adds("mug");
    $("basket-link").fire("click");
    for (const each of ["basket", "basket-lines"]) {
      $(each).scrollTop = 300; // the lines scroll by themselves, and in a low window all of the sheet
    }
    $("basket-close").fire("click");
    await settled();
    $("basket-link").fire("click");
    assert.deepEqual([$("basket").scrollTop, $("basket-lines").scrollTop], [0, 0]);
  },

  async no_press_that_takes_its_own_control_away_loses_the_focus() {
    // What the user has looked at goes: on the page, and in a sheet.
    for (const [open, next] of [["", "basket-link"], ["basket-link", "basket-title"], ["orders-link", "orders-title"]]) {
      await losesConfirmation();
      await $("cancel").fire("click");
      await ordersAnother();
      await $("cancel").fire("click");
      $("basket").close();
      await settled();
      if (open) {
        await $(open).fire("click");
      }
      focused = $("unanswered-seen");
      assert.equal(hasFocus(), true);
      $("unanswered-seen").fire("click");
      assert.equal(warned(), "");
      assert.deepEqual([focused, hasFocus()], [$(next), true]);
      $("basket").close();
      $("orders-sheet").close();
      await settled();
    }
    // A sheet gives the focus back to the button that opened it, unless that is gone by then.
    replies[ASSISTANT] = [200, { lines: [line("dark", 2, ["quantity"])] }];
    await types("some dark roast");
    adds("mug");
    const look = all(turns().at(-1), "button").find(({ textContent }) => textContent === "Change it in the basket");
    focused = look;
    look.fire("click");
    setsQuantity(basket().findIndex(([name]) => name === "Dark Roast"), 1);
    assert.equal(look.hidden, true);
    $("basket-close").fire("click");
    await settled();
    assert.deepEqual([focused, hasFocus()], [$("basket-link"), true]);
  },

  async the_orders_and_the_statement_have_a_sheet_of_their_own() {
    await lists(paid({}, 2), paid(SECOND));
    const reads = asked(LIST).length;
    await $("orders-link").fire("click");
    assert.equal($("orders-sheet").open, true);
    assert.ok(asked(LIST).length > reads, "what is shown is what is known now");
    const [once, twice] = $("orders").children;
    assert.equal(once.className, "past good");
    assert.equal(twice.className, "past bad");
    assert.match(twice.textContent, /paid twice/);
    assert.deepEqual($("statement").children.map(({ className }) => className), ["", "bad", ""]);
    // An order is shown in the other sheet, which has the results.
    await shows(1);
    assert.deepEqual([$("orders-sheet").open, $("basket").open, face()], [false, true, "result"]);
    assert.equal(outcome()[0], "You paid twice");
    assert.equal($("result-why").hidden, false);
    await shows(0);
    assert.equal(outcome()[0], "Paid");
    assert.equal($("result-why").hidden, true, "nothing happened to it");
    await $("orders-link").fire("click");
    replies["DELETE /api/account"] = [409, { error: "run_in_flight" }];
    await $("delete-form").fire("submit");
    assert.equal($("notices").parent, $("orders-notices"), "the refusal is said there");
    await logsOut();
    assert.equal($("orders-sheet").open, false);
    assert.equal($("notices").parent, $("page-notices"));
  },

  async see_what_happened_leads_to_the_very_order() {
    await lists(paid({}, 2), paid(SECOND, 2));
    for (const [at, id] of [[1, "o1"], [0, "o2"]]) {
      await $("orders-link").fire("click");
      await shows(at);
      assert.equal(isShown($("result-why")), true);
      // The id alone: the address of the receipt and the products stay out of an address.
      assert.equal($("result-why").href, `/operations#order=${id}`);
    }
  },

  // --- what the order and its result show -----------------------------------------------------------------

  async the_milk_of_a_drink_is_shown_wherever_the_order_is() {
    adds("flat", "whole milk");
    const chosen = (option) => line("flat", 1, undefined, option);
    const stored = { total_cents: 2120, lines: [chosen("whole"), chosen("oat"), line("mug", 1)] };
    replies[ORDER] = [201, order(stored)];
    await orders();
    const names = $("order-lines").children.map((each) => all(each, "td")[0].textContent);
    assert.deepEqual(names, ["Flat White with whole milk", "Flat White with oat milk", "Stoneware Mug"]);
    servePaid(paid(stored));
    await confirms();
    const lines = /1 × Flat White with whole milk, 1 × Flat White with oat milk, 1 × Stoneware Mug/;
    $("result-more").open = true;
    assert.match(textOf("result-details"), lines);
    assert.match(ordersSay(), lines);
  },

  // Order made, paid, receipt sent, or stopped (ADR 0014, Section 7): what is recorded and no more.
  async the_steps_of_an_order_are_shown_as_they_are_recorded() {
    await orders();
    servePaid(paid(GOING, 0, 0));
    const answers = [paid(GOING, 0, 0), paid(GOING, 1, 0), paid()];
    const shown = [];
    replies[READ] = () => {
      if (!$("result").hidden) {
        shown.push(steps());
      }
      return [200, answers.length > 1 ? answers.shift() : answers[0]];
    };
    await confirms();
    shown.push(steps());
    const seen = shown.map((each) => each.join(", ")).filter((each, at, every) => each && each !== every[at - 1]);
    assert.deepEqual(seen, ["Order made", "Order made, Paid $12.50", "Order made, Paid $12.50, Receipt sent"]);
    // Each has its time, and one that is there already is not written again: it is read out once.
    for (const each of $("result-steps").children) {
      assert.match(all(each, "span").at(-1).textContent, /\d/);
      assert.equal(all(each, "strong")[0].writes, 1);
    }
    const items = [...$("result-steps").children];
    await shows(0);
    assert.deepEqual($("result-steps").children.map((each, at) => each === items[at]), [true, true, true]);
    // A second charge is a step of its own, and a payment that failed has stopped.
    await lists(paid({}, 2), paid({ ...SECOND, status: "run_failed" }, 0, 0));
    await shows(1);
    assert.deepEqual(steps(), ["Order made", "Paid $12.50", "Paid again $12.50", "Receipt sent"]);
    await shows(0);
    assert.deepEqual(steps(), ["Order made", "Stopped"]);
    await logsOut();
    assert.equal($("result-steps").children.length, 0);
  },

  async a_refused_order_says_why_and_shows_nothing_to_pay() {
    await orders();
    const said = new Set();
    for (const [code, words] of [
      ["invalid_recipient", /address/],
      ["no_lines", /empty/],
      ["too_many_lines", /at most 5.* another milk/],
      ["quantity_out_of_range", /1 to 10.* each milk/],
      ["unknown_product", /not sold/],
      ["repeated_product", /twice/],
      ["total_out_of_range", /10,000/],
      ["invalid_lines", /could not be read/],
    ]) {
      replies[ORDER] = [422, { error: code }];
      await orders();
      assert.match(message(), words, code);
      said.add(message());
      assert.equal($("order").hidden, true, "an older order is not left on the screen");
      assert.equal(basket().length, 1, "the basket stays");
    }
    assert.equal(said.size, 8);
    await $("confirm-form").fire("submit");
    assert.equal(asked(CONFIRM).length, 0);
  },

  async an_order_that_is_not_answered_is_said_to_have_charged_nothing() {
    for (const answer of [LOST, DOWN, [500, { error: "internal" }]]) {
      replies[ORDER] = answer;
      await orders();
      assert.match(message(), /Nothing was charged/);
      assert.equal($("order").hidden, true);
      assert.equal($("order-button").disabled, false);
      assert.equal(basket().length, 1);
    }
  },

  async a_basket_that_changed_beside_an_order_is_said() {
    await orders();
    assert.equal($("order-changed").hidden, true);
    adds("mug");
    assert.equal($("order-changed").hidden, false, "the order does not have the mug");
    removes(1);
    assert.equal($("order-changed").hidden, true);
    setsQuantity(0, 2);
    assert.equal($("order-changed").hidden, false);
    await $("cancel").fire("click");
    assert.equal($("order").hidden, true);
    assert.equal(focused, $("basket-title"));
    assert.deepEqual(quantities(), { "Ground Coffee": 2 }, "the basket is as it was");
  },

  async what_was_paid_leaves_the_basket_and_nothing_else_does() {
    const two = { lines: [line("ground", 2)], total_cents: 2500 };
    adds("ground");
    adds("ground");
    replies[ORDER] = [201, order(two)];
    await orders();
    servePaid(paid(two));
    const start = later(CONFIRM);
    $("confirm-form").fire("submit");
    adds("ground"); // meant for the next order
    adds("mug");
    await settled();
    assert.equal(quantities()["Ground Coffee"], 3, "it is not known to be paid yet");
    start.answer([202, { run_id: "app-o1" }]);
    await settled();
    assert.deepEqual(quantities(), { "Ground Coffee": 1, "Stoneware Mug": 1 });
    // Showing the order again takes nothing more out.
    await shows(0);
    assert.deepEqual(quantities(), { "Ground Coffee": 1, "Stoneware Mug": 1 });
  },

  async a_double_click_confirms_once() {
    await orders();
    servePaid(paid());
    const start = later(CONFIRM);
    const first = $("confirm-form").fire("submit");
    assert.equal($("confirm-button").disabled, true);
    $("confirm-form").fire("submit");
    $("confirm-form").fire("submit");
    await settled();
    assert.equal(asked(CONFIRM).length, 1);
    start.answer([202, { run_id: "app-o1" }]);
    await first;
    await settled();
    // The order is gone from the page: a later click confirms nothing.
    await $("confirm-form").fire("submit");
    assert.equal(asked(CONFIRM).length, 1);
  },

  async an_order_charged_twice_shows_both_charges() {
    await orders();
    servePaid(paid({}, 2));
    await confirms();
    assert.equal(outcome()[0], "You paid twice");
    assert.equal($("outcome").className, "outcome bad");
    assert.match(outcome()[1], /charged twice for this one order.*\$25\.00 instead of \$12\.50/);
    // One order, and two lines of the statement for it.
    assert.equal($("orders").children.length, 1);
    assert.match(ordersSay(), /paid twice/);
    assert.equal(statement().length, 2);
    assert.deepEqual(statement().map((cells) => cells[2]), ["$12.50", "$12.50"]);
    assert.match(statement()[1][1], /charged again for the same order/i);
    assert.equal(ordersSay("statement-total"), "$25.00");
    assert.equal($("statement-double").hidden, false);
    assert.match(ordersSay("statement-double"), /You paid twice for one order.*\$25\.00 instead of \$12\.50/);
    // The customer reads what happened to their money, and nothing of how the shop is built.
    $("result-more").open = true;
    for (const [read, ids] of [
      [textOf, ["outcome-title", "outcome-text", "result-details"]],
      [ordersSay, ["orders", "statement", "statement-double"]],
    ]) {
      ids.forEach((id) => assert.doesNotMatch(read(id), /\b(?:fix|fault|crash|key|agent|ledger|run)\b/i, id));
    }
    // It is still said after the page is loaded again, when no result is on the screen.
    await logsOut();
    assert.equal($("statement-double").hidden, true);
    await logsIn("alice");
    assert.equal($("result").hidden, true);
    assert.equal($("statement-double").hidden, false);
  },

  async an_order_charged_once_shows_one_charge() {
    await orders();
    servePaid(paid());
    await confirms();
    assert.equal(outcome()[0], "Paid");
    assert.match(outcome()[1], /charged once, \$12\.50/);
    assert.equal($("orders").children.length, 1);
    assert.doesNotMatch(ordersSay(), /twice/);
    assert.equal(statement().length, 1);
    assert.equal($("statement-double").hidden, true);
  },

  async busy_keeps_the_order() {
    await orders();
    assert.equal($("order-uncharged").hidden, false);
    const start = later(CONFIRM);
    $("confirm-form").fire("submit");
    assert.equal($("order-uncharged").hidden, true, "the payment may start before the answer comes");
    assert.equal(textOf("confirm-button"), "Paying $12.50");
    await settled();
    assert.equal($("order-uncharged").hidden, true);
    assert.equal(warned(), "", "the answer may still come");
    start.answer([503, { error: "busy" }]);
    await settled();
    assert.equal($("order-uncharged").hidden, false, "the server said that nothing was started");
    assert.match(message(), /Nothing was started/);
    assert.equal($("message").hidden, false);
    assert.equal($("order").hidden, false);
    assert.equal($("confirm-button").disabled, false);
    assert.equal(textOf("confirm-button"), "Pay $12.50");
    assert.equal(warned(), "", "the server said that nothing was started");
    assert.equal(basket().length, 1, "nothing was paid");
  },

  async an_old_order_is_taken_off_the_screen() {
    await orders();
    replies[CONFIRM] = [409, { error: "not_confirmable" }];
    await confirms();
    assert.match(message(), /already paid or is too old/);
    assert.equal($("order").hidden, true);
    assert.equal(basket().length, 1, "it can be ordered again");
  },

  async an_unpaid_order_is_not_listed_among_the_orders() {
    await lists(paid(), unpaid({ order_id: "o0" }), unpaid({ order_id: "o9", state: "expired" }));
    assert.equal($("orders").children.length, 1);
    await lists(unpaid());
    assert.equal($("orders").children.length, 0);
    assert.equal($("orders-none").hidden, false);
  },

  // --- a confirmation without an answer, another user, an ended session -----------------------------------

  async a_lost_answer_says_the_payment_may_have_started() {
    await losesConfirmation();
    assert.match(warned(), /may have started/);
    // The page does not send it again by itself; the same order may be confirmed by hand.
    assert.equal(asked(CONFIRM).length, 1);
    assert.equal($("order").hidden, false);
  },

  async a_payment_not_ended_is_read_again_until_it_has_ended() {
    await orders();
    servePaid(paid());
    const answers = [
      [200, paid(GOING, 1, 0)],
      LOST,
      DOWN,
      [200, paid({ status: "interrupted" }, 1, 0)],
      [200, paid()],
    ];
    const titles = [];
    replies[READ] = () => {
      if (!$("result").hidden) {
        titles.push(...outcome());
      }
      return answers.length ? answers.shift() : [200, paid()];
    };
    await confirms();
    assert.ok(titles.includes("Paying"));
    assert.ok(titles.some((each) => /Do not pay again until it has ended/.test(each)));
    assert.equal(outcome()[0], "Paid");
    assert.equal(answers.length, 0);
    const reads = asked(READ).length;
    await settled();
    assert.equal(asked(READ).length, reads, "an ended payment is not read again");
    assert.equal(asked(CONFIRM).length, 1);
  },

  async the_text_is_that_of_the_order_shown_when_two_ended_alike() {
    await lists(paid(), paid(SECOND));
    await shows(1);
    assert.equal(outcome()[0], "Paid");
    assert.match(outcome()[1], /\$12\.50/);
    await shows(0);
    assert.equal(outcome()[0], "Paid");
    assert.match(outcome()[1], /\$20\.00/);
    assert.doesNotMatch(outcome()[1], /\$12\.50/);
  },

  async the_text_says_whether_the_failed_payment_shown_was_charged() {
    const failed = { status: "run_failed" };
    await lists(paid(failed, 0, 0), paid({ ...failed, order_id: "o2" }, 1, 0));
    await shows(1);
    assert.equal(outcome()[1], "Your card was not charged. No receipt was sent.");
    await shows(0);
    assert.equal(outcome()[0], "The payment failed");
    assert.equal(outcome()[1], "Your card was charged once, $12.50. No receipt was sent.");
  },

  async an_amount_is_shown_in_dollars_and_cents_whatever_its_size() {
    for (const [cents, words] of [
      [5, "$0.05"], [1207, "$12.07"], [99999, "$999.99"], [100000, "$1,000.00"], [999905, "$9,999.05"], [1000000, "$10,000.00"],
    ]) {
      const one = { ...line("ground", 1), price_cents: cents, line_cents: cents };
      replies[ORDER] = [201, order({ total_cents: cents, lines: [one] })];
      await orders();
      assert.equal(textOf("order-total"), words);
      assert.equal(textOf("confirm-button"), `Pay ${words}`);
      await lists(paid({ total_cents: cents, lines: [one] }));
      assert.equal(ordersSay("statement-total"), words);
      assert.equal(statement()[0][2], words);
    }
  },

  async a_payment_that_was_going_when_the_page_was_loaded_is_read_until_it_has_ended() {
    // What `BEFORE` set: the page was opened while o1 was being paid, and nobody touches it.
    assert.match(ordersSay(), /being paid/);
    const [item] = $("orders").children;
    replies[LIST] = LOST;
    await settled();
    assert.equal($("message").hidden, true, "a try that fails is made again");
    answersWith(paid({}, 2));
    await settled();
    assert.match(ordersSay(), /paid twice/);
    assert.equal($("statement-double").hidden, false, "the statement is read with it");
    assert.equal($("orders").children[0], item, "a line that changes keeps the focus in it");
    const reads = asked(LIST).length;
    await settled();
    assert.equal(asked(LIST).length, reads, "an ended payment is not read again");
    // It ends with the session: the next user's page reads nothing for it.
    await lists(paid(GOING));
    await logsOut();
    const last = asked(LIST).length;
    await settled();
    assert.equal(asked(LIST).length, last);
  },

  async a_payment_that_ends_after_a_reload_is_said_as_without_it() {
    // What `before` set: o1 was being paid when the page was loaded, and o0 had ended long before.
    const news = () => textOf("basket-link");
    assert.equal(warned(), "Your payment of $12.50 has started.");
    assert.match(news(), /^Paying/);
    assert.deepEqual([$("basket").open, focused], [false, null], "nothing takes the focus at a load");
    answersWith(paid({ order_id: "o0", total_cents: 700 }), paid({}, 2));
    await settled();
    assert.equal(warned(), "Your payment of $12.50 was charged twice: you paid $25.00 instead of $12.50.");
    assert.match(news(), /^You paid twice/);
    $("basket-link").fire("click");
    await settled();
    assert.equal(outcome()[0], "You paid twice");
    assert.equal(warned(), "", "its result is on the screen");
    $("basket").close();
    await settled();
    assert.deepEqual([warned(), news()], ["", "Basket, empty"], "it is said once");
    assert.equal(asked(CONFIRM).length, 0, "the page pays nothing");
  },

  async a_payment_that_ended_during_the_reload_is_said_too() {
    assert.equal(warned(), "Your payment of $12.50 was charged twice: you paid $25.00 instead of $12.50.");
    $("unanswered-seen").fire("click");
    assert.equal(warned(), "");
    // Only what was going at the load: a later look at the orders brings nothing back.
    await $("orders-link").fire("click");
    await settled();
    assert.equal(warned(), "");
  },

  async each_payment_that_goes_on_after_a_reload_is_said() {
    assert.match(warned(), /\$12\.50 has started\..*\$20\.00 has started\./);
    answersWith(paid(), paid(SECOND, 2));
    await settled();
    assert.match(warned(), /\$12\.50 went through\./);
    assert.match(warned(), /\$20\.00 was charged twice: you paid \$40\.00 instead of \$20\.00\./);
  },

  async a_confirmation_that_was_on_its_way_at_the_reload_is_said_once_it_shows() {
    // The order was made long before, and confirmed at the last moment: its payment starts only after
    // the first list.
    assert.equal(warned(), "");
    answersWith(paid());
    await settled();
    assert.equal(warned(), "Your payment of $12.50 went through.");
  },

  async the_basket_is_there_again_after_a_reload() {
    assert.deepEqual(basket(), [["Dark Roast", 2, "$29.00", []], ["Flat White with oat milk", 1, "$4.60", []]]);
    assert.equal(textOf("basket-link"), "Basket $33.60, 3 items");
    assert.equal(message(), "");
    assert.deepEqual([$("undo").hidden, focused], [true, null], "there is nothing to undo");
    assert.deepEqual(keptBasket(), [["dark", 2, null], ["flat", 1, "oat"]]);
    assert.equal(sent.filter(({ name }) => !name.startsWith("GET")).length, 0, "nothing is ordered by it");
    // It is a basket as any other: it is paid with one press, at the prices of the menu.
    replies[ORDER] = [201, order({ total_cents: 3360, lines: [line("dark", 2), line("flat", 1, undefined, "oat")] })];
    servePaid(paid({ total_cents: 3360, lines: [line("dark", 2), line("flat", 1, undefined, "oat")] }));
    await pays();
    assert.equal(outcome()[0], "Paid");
    assert.deepEqual([basket(), keptBasket()], [[], null]);
  },

  async only_the_product_its_option_and_the_quantity_are_kept_of_a_basket() {
    adds("dark");
    adds("dark");
    adds("flat", "oat milk");
    $("basket-link").fire("click");
    $("recipient").value = "ada@example.org";
    assert.deepEqual([...stored.keys()], ["eoa-basket"]);
    assert.deepEqual(JSON.parse(stored.get("eoa-basket")), {
      user: "alice",
      lines: [{ product_id: "dark", option_id: null, quantity: 2 }, { product_id: "flat", option_id: "oat", quantity: 1 }],
    });
    setsQuantity(0, 5);
    assert.deepEqual(keptBasket(), [["dark", 5, null], ["flat", 1, "oat"]]);
    removes(0);
    assert.deepEqual(keptBasket(), [["flat", 1, "oat"]]);
    removes(0);
    assert.equal(stored.size, 0, "an empty basket leaves nothing");
  },

  async what_is_not_sold_any_more_is_left_out_of_a_kept_basket_and_said() {
    assert.deepEqual(basket(), [["Dark Roast", 2, "$29.00", []]]);
    assert.equal(message(), "Something in your basket is not sold any more, so it was left out.");
    assert.deepEqual(keptBasket(), [["dark", 2, null]]);
  },

  async a_kept_basket_that_cannot_be_read_is_dropped_without_a_word() {
    const [good] = [{ product_id: "dark", option_id: null, quantity: 1 }];
    for (const held of [
      "{", "null", "[]", "7", '{"user":"alice"}', '{"user":"alice","lines":7}', '{"user":"alice","lines":[null]}',
      ...[0, -1, 1.5, "2", null, 1e9].map((quantity) => JSON.stringify({ user: "alice", lines: [good, { ...good, quantity }] })),
      JSON.stringify({ user: "alice", lines: [{ ...good, product_id: 7 }] }),
      JSON.stringify({ user: "alice", lines: [{ ...good, option_id: 7 }] }),
    ]) {
      page.forgetCheckout();
      stored.set("eoa-basket", held);
      page.restoreBasket();
      assert.deepEqual([basket(), message(), stored.size], [[], "", 0], held);
    }
    page.forgetCheckout();
    holdsBasket(["dark", 1]);
    page.restoreBasket();
    assert.equal(basket().length, 1, "but one that can be read is there");
  },

  async the_kept_basket_of_another_user_is_not_shown() {
    assert.equal(textOf("who-name"), "bob");
    assert.deepEqual([basket(), message(), stored.size], [[], "", 0]);
    adds("mug");
    assert.equal(JSON.parse(stored.get("eoa-basket")).user, "bob");
    // Another login takes the place of this one without a logout.
    await logsIn("alice");
    assert.deepEqual([basket(), stored.size], [[], 0]);
  },

  async what_was_paid_never_comes_back_into_a_kept_basket() {
    // What a reload would find at each moment of a payment, with a mug that is for another order.
    adds("ground");
    adds("mug");
    replies[ORDER] = [201, order()];
    await orders();
    assert.deepEqual(keptBasket(), [["ground", 1, null], ["mug", 1, null]], "nothing was sent to be paid yet");
    servePaid(paid());
    const start = later(CONFIRM);
    $("confirm-form").fire("submit");
    assert.deepEqual(keptBasket(), [["mug", 1, null]], "before the server can have read it");
    await settled();
    // Busy: nothing was started, so it is kept as before.
    start.answer([503, { error: "busy" }]);
    await settled();
    assert.deepEqual(keptBasket(), [["ground", 1, null], ["mug", 1, null]]);
    // Lost: it may have started, however the customer goes on.
    replies[CONFIRM] = LOST;
    replies[LIST] = NO_ORDERS;
    await confirms();
    await searched();
    assert.equal(basket().length, 2, "the page itself still has it");
    assert.deepEqual(keptBasket(), [["mug", 1, null]]);
    $("unanswered-seen").fire("click");
    await $("cancel").fire("click");
    setsQuantity(1, 2);
    assert.deepEqual(keptBasket(), [["mug", 2, null]]);
    assert.equal(asked(CONFIRM).length, 2, "the page itself pays nothing again");
  },

  async what_was_found_to_be_paid_is_not_taken_out_of_the_kept_basket_twice() {
    adds("ground");
    adds("mug");
    replies[ORDER] = [201, order()];
    await orders();
    replies[CONFIRM] = LOST;
    answersWith(paid());
    await confirms();
    await searched();
    assert.deepEqual([quantities(), keptBasket()], [{ "Stoneware Mug": 1 }, [["mug", 1, null]]]);
    adds("ground");
    assert.deepEqual(keptBasket(), [["mug", 1, null], ["ground", 1, null]], "this one is for the next order");
  },

  async a_basket_that_cannot_be_kept_does_not_break_the_page() {
    adds("ground");
    assert.equal(basket().length, 1);
    replies[ORDER] = [201, order()];
    servePaid(paid());
    await pays();
    assert.equal(outcome()[0], "Paid");
    await logsOut();
    assert.equal(message(), "");
  },

  async a_poll_that_finds_nothing_new_is_not_read_out() {
    const going = paid(GOING, 0, 0);
    await lists(going);
    const answers = [going, going, going];
    const last = later(READ);
    const hold = replies[READ];
    replies[READ] = () => (answers.length ? [200, answers.shift()] : hold());
    const before = [$("outcome-title").writes, $("outcome-text").writes];
    await shows(0);
    assert.equal(answers.length, 0);
    assert.equal(outcome()[0], "Paying");
    assert.deepEqual([$("outcome-title").writes, $("outcome-text").writes], before.map((each) => each + 1));
    last.answer([200, paid()]);
    await settled();
    assert.equal(outcome()[0], "Paid");
  },

  async another_order_s_card_is_not_left_while_the_next_is_read() {
    await lists(paid(), paid(SECOND));
    await shows(1);
    assert.equal($("result").hidden, false);
    const second = later("GET /api/orders/o2");
    await shows(0);
    assert.equal($("result").hidden, true, "the card of o1 stands for o2");
    second.answer([404, { error: "not_found" }]);
    await settled();
    assert.equal($("result").hidden, true);
    assert.match(message(), /not there any more/);
    await shows(1);
    assert.equal($("result").hidden, false);
    assert.equal($("message").hidden, true, "the message was about the other order");
  },

  async a_late_order_is_not_shown_to_the_next_user() {
    adds("ground");
    const made = later(ORDER);
    $("order-form").fire("submit");
    await settled();
    await logsOut();
    await logsIn("bob");
    made.answer([201, order()]);
    await settled();
    assert.equal($("order").hidden, true);
    await $("confirm-form").fire("submit");
    assert.equal(asked(CONFIRM).length, 0);
  },

  async a_late_confirmation_changes_nothing_for_the_next_user() {
    for (const late of [[202, { run_id: "app-o1" }], LOST]) {
      await logsIn("alice");
      replies[ORDER] = [201, order()];
      await orders();
      const start = later(CONFIRM);
      $("confirm-form").fire("submit");
      await settled();
      await logsOut();
      await logsIn("bob");
      await ordersAnother();
      const reads = asked(READ).length;
      start.answer(late);
      await settled();
      assert.equal($("order").hidden, false, "bob's order was taken off the screen");
      assert.equal(textOf("order-total"), "$20.00");
      assert.equal(basket().length, 1, "bob's basket was emptied");
      assert.equal($("result").hidden, true);
      assert.equal($("message").hidden, true, message());
      assert.equal(asked(READ).length, reads, "alice's order is read for bob");
      await logsOut();
    }
  },

  async a_confirmation_takes_only_its_own_order_off_the_screen() {
    await orders();
    servePaid(paid());
    const start = later(CONFIRM);
    $("confirm-form").fire("submit");
    await settled();
    await ordersAnother();
    assert.equal($("order-uncharged").hidden, false, "it is said of the new order alone");
    start.answer([202, { run_id: "app-o1" }]);
    await settled();
    assert.equal($("order").hidden, false);
    assert.equal(face(), "order");
    assert.equal(textOf("order-total"), "$20.00");
    assert.equal(textOf("order-earlier-text"), "Your earlier payment of $12.50 went through.");
  },

  async a_late_list_is_not_shown_to_the_next_user() {
    await lists(paid());
    const list = later(LIST);
    await shows(0);
    await logsOut();
    const lines = [];
    replies[LIST] = () => {
      lines.push($("orders").children.length);
      return NO_ORDERS;
    };
    replies["GET /api/statement"] = statementOf([]);
    await logsIn("bob");
    assert.equal($("signed-in").hidden, false);
    list.answer(listOf([paid()]));
    await settled();
    // Not even until the next read of the list.
    assert.deepEqual([...new Set(lines)], [0]);
    assert.equal($("orders").children.length, 0);
    assert.equal($("orders-none").hidden, false);
    assert.equal($("message").hidden, true, message());
  },

  async an_older_list_does_not_replace_a_newer_one() {
    await lists(paid());
    const old = later(LIST);
    await shows(0);
    const both = [paid(), paid(SECOND)];
    answersWith(...both);
    await shows(0);
    // o1 was shown twice, and the list it asked for first arrives last.
    assert.equal($("orders").children.length, 2);
    const lines = [];
    replies[LIST] = () => {
      lines.push($("orders").children.length);
      return listOf(both);
    };
    old.answer(listOf([paid()]));
    await settled();
    // Not even until the next read of the list, if there is one.
    assert.ok(!lines.includes(1), "the older list was shown");
    assert.equal($("orders").children.length, 2);
  },

  async an_earlier_order_s_result_is_labelled_until_the_new_one_is_confirmed() {
    await orders();
    servePaid(paid());
    await confirms();
    assert.equal($("result").hidden, false);
    assert.equal($("result-earlier").hidden, true, "it is the result of the latest order");
    const made = later(ORDER);
    adds("mug");
    $("order-form").fire("submit");
    await settled();
    assert.equal($("result-earlier").hidden, false, "a new order is being made");
    made.answer([201, order(SECOND)]);
    await settled();
    assert.equal($("order").hidden, false);
    assert.equal($("result-earlier").hidden, false);
    replies["POST /api/orders/o2/confirm"] = [202, { run_id: "app-o2" }];
    answersWith(paid(), paid(SECOND));
    await confirms();
    assert.match(outcome()[1], /\$20\.00/);
    assert.equal($("result-earlier").hidden, true, "it is the result of the latest order");
    // It is as much an earlier order when it is shown again from the list.
    await shows(1);
    assert.match(outcome()[1], /\$12\.50/);
    assert.equal($("result-earlier").hidden, false);
    await shows(0);
    assert.equal($("result-earlier").hidden, true);
    await shows(1);
    await logsOut();
    assert.equal($("result-earlier").hidden, true);
  },

  async an_order_confirmed_before_a_newer_one_is_an_earlier_one() {
    await orders();
    servePaid(paid());
    const start = later(CONFIRM);
    $("confirm-form").fire("submit");
    await settled();
    await ordersAnother();
    start.answer([202, { run_id: "app-o1" }]);
    await settled();
    assert.equal(face(), "order");
    assert.equal(textOf("order-earlier-text"), "Your earlier payment of $12.50 went through.");
    await $("order-earlier-orders").fire("click");
    await shows(0);
    assert.match(outcome()[1], /\$12\.50/);
    assert.equal($("result-earlier").hidden, false);
  },

  async an_application_that_cannot_be_reached_after_a_confirmation_is_said_and_tried_again() {
    for (const down of [LOST, DOWN]) {
      await logsIn("alice");
      await orders();
      servePaid(paid());
      let reachable = false;
      replies[READ] = () => (reachable ? [200, paid()] : down);
      const [confirmed, reads] = [asked(CONFIRM).length, asked(READ).length];
      await confirms();
      assert.equal($("result-unread").hidden, false);
      assert.equal($("result").hidden, true, "nothing is known of this payment yet");
      assert.ok(asked(READ).length > reads + 2, "the page gave up");
      reachable = true;
      await settled();
      assert.equal($("result-unread").hidden, true);
      assert.equal(outcome()[0], "Paid");
      assert.equal(asked(CONFIRM).length, confirmed + 1, "it is read again, not paid again");
      await logsOut();
    }
  },

  async what_cannot_be_read_is_not_said_of_another_order_or_user() {
    await lists(paid(), paid(SECOND));
    replies["GET /api/orders/o2"] = LOST;
    await shows(0);
    assert.equal($("result-unread").hidden, false);
    await shows(1);
    assert.equal($("result-unread").hidden, true, "o1 was read");
    await shows(0);
    assert.equal($("result-unread").hidden, false);
    replies["GET /api/orders/o2"] = [404, { error: "not_found" }];
    await settled();
    assert.equal($("result-unread").hidden, true, "the page has stopped trying");
    replies["GET /api/orders/o2"] = LOST;
    await shows(0);
    await logsOut();
    assert.equal($("result-unread").hidden, true);
  },

  async a_payment_whose_confirmation_was_lost_is_an_earlier_one_after_a_refused_order() {
    const old = paid({ order_id: "o0", total_cents: 700 });
    await lists(old);
    await orders();
    replies[CONFIRM] = LOST;
    replies[LIST] = LOST;
    await $("confirm-form").fire("submit");
    replies[ORDER] = [422, { error: "invalid_recipient" }];
    await orders();
    // The page has read neither the payment that was lost nor the one of another tab.
    answersWith(old, paid(), paid(SECOND));
    await shows(0);
    for (const at of [0, 1, 2]) {
      await shows(at);
      assert.equal($("result").hidden, false);
      assert.equal($("result-earlier").hidden, false, `order ${at} has no label`);
    }
  },

  async without_an_order_of_this_page_no_order_is_called_an_earlier_one() {
    await lists(paid());
    await shows(0);
    assert.equal($("result-earlier").hidden, true);
  },

  async a_payment_whose_confirmation_was_lost_is_looked_for_and_shown() {
    await orders();
    replies[CONFIRM] = LOST;
    answersWith(paid());
    const said = [];
    const answers = [LOST, DOWN, listOf([unpaid()])];
    replies[LIST] = () => {
      said.push(warned());
      return answers.length ? answers.shift() : listOf([paid()]);
    };
    await confirms();
    assert.equal(answers.length, 0, "the page gave up");
    assert.match(said[0], /may have started.*looking for it/);
    // It may stay there when the user leaves the result, so it does not say what is seen beside it.
    assert.equal(message(), "The shop did not answer, but your payment did start.");
    assert.equal(warned(), "", "its result is on the screen");
    assert.equal(outcome()[0], "Paid");
    assert.equal($("result-earlier").hidden, true, "it is the result of the latest order");
    assert.equal($("order").hidden, true, "it was confirmed");
    assert.equal(basket().length, 0, "it was paid");
    assert.equal(asked(CONFIRM).length, 1, "it is looked for, not confirmed again");
  },

  async a_payment_that_does_not_show_is_given_up_and_said() {
    for (const [answer, words] of [
      [listOf([unpaid()]), /not among your orders/],
      [LOST, /could not be read/],
    ]) {
      await logsIn("alice");
      await orders();
      replies[CONFIRM] = LOST;
      replies[LIST] = answer;
      const before = asked(LIST).length;
      await $("confirm-form").fire("submit");
      const reads = asked(LIST).length;
      assert.ok(reads - before >= 5 && reads - before <= 30, `${reads - before} reads`);
      assert.match(warned(), words);
      assert.match(warned(), /may have started/);
      // Not that it cannot charge twice: with the fix off and the crash, one payment does.
      assert.match(warned(), /Paying this order again cannot start a second payment\./);
      assert.doesNotMatch(warned(), /cannot charge/);
      assert.equal(isShown($("unanswered-seen")), true, "it can be closed once the search has ended");
      assert.equal($("order").hidden, false);
      assert.equal($("confirm-button").disabled, false);
      assert.equal(basket().length, 1, "it is not known to be paid");
      await settled();
      assert.equal(asked(LIST).length, reads, "the page goes on without saying so");
      await logsOut();
    }
  },

  async what_is_said_of_a_lost_payment_can_be_dismissed_once_the_search_has_ended() {
    const uncharged = () => !$("order-uncharged").hidden;
    const news = () => textOf("basket-link");
    await orders();
    replies[CONFIRM] = LOST;
    const list = later(LIST);
    const searched = $("confirm-form").fire("submit");
    await settled();
    assert.match(warned(), /looking for it/);
    assert.equal(isShown($("unanswered-seen")), false, "the page is still looking");
    replies[LIST] = NO_ORDERS;
    list.answer(NO_ORDERS);
    await searched;
    // Also after the basket was closed, with the order still in it.
    $("basket").close();
    await settled();
    assert.match(warned(), /may have started/);
    assert.match(news(), /Payment not known/);
    focused = $("unanswered-seen");
    assert.equal(hasFocus(), true);
    $("unanswered-seen").fire("click");
    assert.equal(warned(), "");
    assert.doesNotMatch(news(), /not known/);
    assert.equal(focused, $("basket-link"));
    // The order can still be paid, and is not said to have charged nothing: that is not known.
    $("basket-link").fire("click");
    assert.deepEqual([face(), uncharged(), warned()], ["order", false, ""]);
    // A lost answer to the next press is said again, and dismissed again.
    await confirms();
    assert.match(warned(), /may have started/);
    $("unanswered-seen").fire("click");
    assert.equal(warned(), "");
    // When the payment shows after that, the page says so.
    answersWith(paid());
    await $("orders-link").fire("click");
    await settled();
    assert.match(warned(), /did start/);
    assert.equal(basket().length, 0, "it was paid");
    assert.equal(asked(CONFIRM).length, 2, "the page itself pays nothing again");
    await shows(0);
    assert.equal(outcome()[0], "Paid");
  },

  async a_dismissed_payment_is_not_carried_to_the_next_order() {
    // It is dismissed twice: while its order could still be paid, and once the order is gone.
    await losesConfirmation();
    $("unanswered-seen").fire("click");
    await $("cancel").fire("click");
    assert.match(warned(), /Leaving the order does not stop a payment: look at your orders before you pay again\./);
    assert.equal(isShown($("unanswered-seen")), true);
    $("unanswered-seen").fire("click");
    assert.equal(warned(), "");
    replies[ORDER] = [201, order(SECOND)];
    replies["POST /api/orders/o2/confirm"] = [202, { run_id: "app-o2" }];
    answersWith(paid(SECOND));
    await ordersAnother();
    assert.deepEqual([$("order-earlier").hidden, $("order-uncharged").hidden], [true, false]);
    await confirms();
    assert.equal(outcome()[0], "Paid");
    assert.equal(asked(CONFIRM).length, 1);
  },

  async after_a_dismissed_notice_one_press_on_pay_does_not_pay_the_basket_again() {
    const second = "POST /api/orders/o2/confirm";
    replies[second] = [202, { run_id: "app-o2" }];
    const leaves = {
      cancel: () => $("cancel").fire("click"),
      again: () => presses($("orders").children[0], "Again"),
    };
    for (const leave of Object.values(leaves)) {
      const before = [asked(CONFIRM).length, asked(second).length];
      await lists(paid({ order_id: "o0" }));
      adds("ground");
      replies[ORDER] = [201, order()];
      replies[CONFIRM] = LOST;
      replies[LIST] = LOST; // and the orders cannot be read either
      await pays();
      await searched();
      $("unanswered-seen").fire("click");
      assert.equal(warned(), "");
      await leave();
      await settled();
      const said = warned();
      // The very basket, in everything as the shop has stored it: only the payment before it is in the way.
      while (basket().length) {
        removes(0);
      }
      adds("ground");
      replies[ORDER] = [201, order({ order_id: "o2" })];
      await pays();
      const sentNow = [asked(CONFIRM).length - before[0], asked(second).length - before[1]];
      assert.deepEqual(sentNow, [1, 0], "one press has paid again");
      assert.match(said, /look at your orders before you pay again/, "the order is gone, the payment is not");
      assert.equal(face(), "order");
      assert.match(textOf("order-earlier-text"), /not known yet whether an earlier payment/);
      await logsOut();
    }
  },

  async a_dismissed_payment_is_said_when_the_session_ends() {
    await losesConfirmation();
    $("unanswered-seen").fire("click");
    assert.equal(warned(), "");
    await logsOut();
    assert.match(message(), /may have started.*look at your orders/);
  },

  async another_order_alike_is_not_taken_for_the_lost_one() {
    // Another tab confirmed an equal order: every value is the same but the order's id.
    const twin = paid({ order_id: "o9" });
    answersWith(twin);
    await losesConfirmation();
    assert.match(warned(), /not among your orders/);
    assert.equal($("result").hidden, true, "another order is shown as this one");
    assert.equal($("order").hidden, false, "this one can still be confirmed");
    answersWith(paid(), twin); // the other tab's is the newer one
    await confirms();
    assert.match(message(), /did start/);
    assert.equal($("order").hidden, true);
    assert.equal(asked(READ).length > 0, true);
    assert.equal(asked("GET /api/orders/o9").length, 0);
  },

  async a_lost_payment_is_found_after_a_second_confirmation_was_lost_too() {
    await losesConfirmation();
    // The first one did start.
    answersWith(paid());
    await confirms();
    assert.equal(asked(CONFIRM).length, 2);
    assert.match(message(), /did start/);
    assert.equal(outcome()[0], "Paid");
    assert.equal(warned(), "");
  },

  async a_new_order_ends_the_search_for_a_lost_payment() {
    await orders();
    replies[CONFIRM] = LOST;
    const list = later(LIST);
    $("confirm-form").fire("submit");
    await settled();
    const made = later(ORDER);
    $("order-form").fire("submit");
    await settled();
    const words = /\$12\.50 earlier\. That payment may have started/;
    assert.match(warned(), words, "said before there is another order to confirm");
    const reads = asked(LIST).length;
    replies[LIST] = NO_ORDERS;
    list.answer(NO_ORDERS);
    made.answer([201, order(SECOND)]);
    await settled();
    const after = asked(LIST).length;
    assert.ok(after > reads, "the list was not read again");
    assert.ok(after - reads < 5, "the search goes on");
    assert.equal(textOf("order-total"), "$20.00");
    assert.equal($("order").hidden, false);
    assert.equal($("confirm-button").disabled, false);
    assert.match(warned(), words, "said beside the new order");
    // The first payment did start, and is in the list once the second is confirmed.
    replies["POST /api/orders/o2/confirm"] = [202, { run_id: "app-o2" }];
    answersWith(paid(), paid(SECOND));
    await confirms();
    assert.match(outcome()[1], /\$20\.00/);
    assert.equal($("result-earlier").hidden, true);
    assert.match(warned(), /\$12\.50.*did start/);
    await shows(1);
    assert.match(outcome()[1], /\$12\.50/);
    assert.equal($("result-earlier").hidden, false);
    assert.equal(warned(), "", "the user looks at it");
  },

  async a_lost_payment_given_up_is_said_beside_a_new_order_until_the_user_has_looked() {
    await orders();
    assert.equal($("order-uncharged").hidden, false);
    await losesConfirmation();
    assert.equal($("order").hidden, false);
    assert.equal($("order-uncharged").hidden, true, "the page says that nothing was charged");
    const reads = asked(LIST).length;
    await ordersAnother();
    assert.equal($("order-uncharged").hidden, false, "it is said of the new order alone");
    assert.ok(asked(LIST).length > reads, "the list was not read again");
    assert.match(warned(), /\$12\.50.*may have started/);
    assert.doesNotMatch(warned(), /this order again/, "the order there is another one");
    assert.equal($("unanswered-seen").hidden, false);
    await $("unanswered-seen").fire("click");
    assert.equal(warned(), "");
    assert.equal($("order").hidden, false);
  },

  async a_lost_payment_is_said_while_another_order_is_shown_and_when_it_is_found() {
    const other = paid({ order_id: "o0", total_cents: 700 });
    await lists(other);
    await losesConfirmation();
    await shows(0);
    assert.match(outcome()[1], /\$7\.00/);
    assert.match(warned(), /may have started/, "showing another order hid it");
    // It is found by the list that the shown order has read, after the search.
    answersWith(other, paid());
    await shows(0);
    assert.match(warned(), /\$12\.50, but that payment did start/);
    assert.equal($("order").hidden, true, "it was confirmed");
    await shows(0);
    assert.match(outcome()[1], /\$12\.50/);
    assert.equal($("result-earlier").hidden, true);
    assert.equal(warned(), "");
  },

  async a_cancelled_order_is_not_said_to_be_there_to_confirm_again() {
    await losesConfirmation();
    assert.match(warned(), /Paying this order again/);
    const cancelled = () => {
      assert.equal($("order").hidden, true);
      assert.match(warned(), /may have started/);
      assert.match(warned(), /does not stop a payment/);
      assert.doesNotMatch(warned(), /this order again/);
    };
    await $("cancel").fire("click");
    cancelled();
    await logsOut();
    // Cancelled while the page still looks for the payment.
    await logsIn("alice");
    await orders();
    const list = later(LIST);
    const searched = $("confirm-form").fire("submit");
    await settled();
    await $("cancel").fire("click");
    assert.match(warned(), /may have started.*looking for it/);
    replies[LIST] = NO_ORDERS;
    list.answer(NO_ORDERS);
    await searched;
    cancelled();
  },

  async a_payment_that_may_have_started_is_said_when_the_session_ends() {
    const words = /may have started.*look at your orders/;
    for (const moment of ["sent", "looked for", "given up"]) {
      replies[LIST] = NO_ORDERS;
      await logsIn("alice");
      let held = null;
      if (moment === "given up") {
        await losesConfirmation();
      } else {
        await orders();
        replies[CONFIRM] = LOST;
        held = later(moment === "sent" ? CONFIRM : LIST);
        $("confirm-form").fire("submit");
        await settled();
      }
      await logsOut();
      for (const late of [null, held]) {
        if (late) {
          late.answer(LOST);
          await settled();
        }
        assert.match(message(), words, moment);
        assert.doesNotMatch(message(), /12\.50|ada/, "the next user reads it");
        assert.equal(warned(), "");
      }
      replies[LIST] = NO_ORDERS;
      await logsIn("bob");
      assert.equal($("message").hidden, true, message());
      assert.equal(warned(), "");
      await logsOut();
      assert.equal($("message").hidden, true, "bob confirmed nothing");
    }
    await logsIn("alice");
    await losesConfirmation();
    replies["GET /api/session"] = [401, { error: "unauthenticated" }];
    replies[ORDER] = [401, { error: "unauthenticated" }];
    await orders();
    assert.equal($("signed-in").hidden, true);
    assert.match(message(), /session has ended/);
    assert.match(message(), words);
  },

  async a_list_that_another_read_replaced_is_not_said_to_have_been_read() {
    await lists(paid({ order_id: "o0" }));
    await orders();
    replies[CONFIRM] = LOST;
    // Of two reads at once the older is answered, too late, and the newer fails.
    let older = null;
    replies[LIST] = () => {
      if (!older) {
        return new Promise((done) => { older = done; });
      }
      older(NO_ORDERS);
      older = null;
      return LOST;
    };
    let over = false;
    $("confirm-form").fire("submit").then(() => { over = true; });
    await settled();
    for (let tries = 0; tries < 100 && !over; tries += 1) {
      await shows(0);
    }
    assert.ok(over, "the search did not end");
    assert.match(warned(), /could not be read/);
    assert.doesNotMatch(warned(), /not among your orders/);
  },

  async a_later_answer_of_the_server_settles_a_lost_confirmation() {
    for (const [answer, list, left] of [
      [[202, { run_id: "app-o1" }], listOf([paid()]), /^$/],
      [[409, { error: "not_confirmable" }], NO_ORDERS, /^$/], // too old, and no payment came of it
      [[409, { error: "not_confirmable" }], LOST, /may have started/], // too old, or confirmed
      [[503, { error: "busy" }], NO_ORDERS, /may have started/],
    ]) {
      replies[LIST] = NO_ORDERS;
      await logsIn("alice");
      await losesConfirmation();
      replies[READ] = [200, paid()];
      replies[LIST] = list;
      replies[CONFIRM] = answer;
      await confirms();
      assert.match(warned(), left);
      // A refusal of the second confirmation says nothing of the first, whose answer was lost.
      assert.ok($("order").hidden || $("order-uncharged").hidden, "called uncharged");
      await logsOut();
    }
  },

  async an_error_of_the_server_does_not_say_that_no_payment_started() {
    for (const [status, error] of [[500, "internal"], [503, "unavailable"]]) {
      await logsIn("alice");
      await orders();
      replies[CONFIRM] = [status, { error }];
      await confirms();
      assert.match(warned(), /may have started/);
      await logsOut();
    }
  },

  async a_confirmation_lost_after_a_newer_order_is_said_and_takes_nothing_over() {
    await orders();
    const start = later(CONFIRM);
    $("confirm-form").fire("submit");
    await settled();
    await ordersAnother();
    answersWith(paid());
    start.answer(LOST);
    await settled();
    // The list that was read for it has the payment.
    assert.equal(face(), "order");
    assert.equal(textOf("order-earlier-text"), "Your earlier payment of $12.50 went through.");
    assert.equal(warned(), "", "it is said once, beside the button that pays");
    assert.equal(textOf("order-total"), "$20.00");
    assert.equal($("order").hidden, false);
    assert.equal($("result").hidden, true);
    await shows(0);
    assert.equal($("result-earlier").hidden, false);
    assert.equal(warned(), "");
  },

  async a_result_that_was_read_stays_known_when_only_the_list_fails() {
    await lists(paid());
    let failures = 3;
    const focus = [];
    replies[LIST] = () => {
      focus.push(focused);
      focused = null; // the user moves on
      failures -= 1;
      return failures < 0 ? listOf([paid()]) : DOWN;
    };
    const said = [];
    replies[READ] = () => {
      said.push($("result-unread").hidden);
      return [200, paid()];
    };
    await shows(0);
    assert.ok(failures < 0, "the list was not read again");
    assert.ok(!said.includes(false), "the result is on the screen");
    assert.equal(outcome()[0], "Paid");
    // The focus goes to the result once, and is not taken from the user at each new try.
    assert.equal(focus.filter((each) => each === $("result-title")).length, 1);
  },

  // --- what is said and read when the session changed, or when a payment does not end ------------------

  async a_list_read_for_another_session_does_not_say_that_nothing_was_done() {
    await logsIn("alice");
    await orders();
    servePaid(paid(GOING, 0, 0));
    // Alice has logged in again in another tab. Her payment was started just before it.
    replies[CONFIRM] = () => {
      replies["GET /api/session"] = [200, { username: "alice", csrf: "new", expires_at: EXPIRES }];
      return [202, { run_id: "app-o1" }];
    };
    await confirms();
    assert.match(message(), /another tab/);
    assert.doesNotMatch(message(), /Nothing was/);
    assert.match(message(), /look at your orders before you pay again/);
    assert.match(ordersSay(), /being paid/, "they were read again since");
  },

  async the_result_follows_the_list_when_it_says_the_payment_has_ended() {
    await lists(paid(GOING, 0, 0));
    // The session changed: the list cannot be read for it, which ends the reading of the result.
    replies["GET /api/session"] = [200, { username: "alice", csrf: "new", expires_at: EXPIRES }];
    await shows(0);
    assert.equal(outcome()[0], "Paying");
    answersWith(paid());
    focused = null;
    await settled();
    await settled();
    assert.match(ordersSay(), /12\.50paid/);
    assert.equal(outcome()[0], "Paid");
    assert.equal(focused, null, "the focus is not taken from the user");
    const reads = asked(READ).length;
    await settled();
    assert.equal(asked(READ).length, reads);
  },

  async an_interrupted_payment_is_not_read_for_ever_and_can_be_read_again() {
    const waitsLong = async () => {
      for (let times = 0; times < 40; times += 1) {
        await settled();
      }
    };
    const reads = () => asked(READ).length + asked(LIST).length;
    const stopped = async () => {
      const before = reads();
      await settled();
      return reads() === before;
    };
    await lists(paid({ status: "interrupted" }, 1, 0));
    assert.equal($("reading-ended").hidden, true);
    for (const answer of [replies[READ], LOST]) {
      replies[READ] = answer;
      await shows(0);
      assert.equal(await stopped(), false);
      await waitsLong();
      assert.equal(await stopped(), true, "it is read for ever");
      assert.equal($("reading-ended").hidden, false);
      assert.equal($("result-unread").hidden, true, "it does not keep trying any more");
    }
    answersWith(paid({ status: "interrupted" }, 1, 0));
    const before = asked(READ).length;
    await $("read-again").fire("click");
    await settled();
    assert.ok(asked(READ).length > before + 1, "it is read again until it has ended");
    assert.equal($("reading-ended").hidden, true);
    assert.equal(focused, $("result-title"), "the focus is not lost with the button");
    await waitsLong();
    assert.equal($("reading-ended").hidden, false);
    // Once more, and this time the answer to the list alone says that it has ended.
    answersWith(paid());
    await $("read-again").fire("click");
    await settled();
    assert.equal(outcome()[0], "Paid");
    assert.equal($("reading-ended").hidden, true);
    // With no result on the screen, the list is not read for ever either. It goes with the session.
    await logsOut();
    await lists(paid({ status: "interrupted" }, 1, 0));
    await waitsLong();
    assert.equal(await stopped(), true);
    assert.equal($("reading-ended").hidden, false);
    replies[LIST] = LOST;
    await $("read-again").fire("click");
    await settled();
    assert.equal($("reading-ended").hidden, false, "it could not be read");
    await logsOut();
    assert.equal($("reading-ended").hidden, true);
  },
});
