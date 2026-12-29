"use strict";

// Runs the scripts of one page (src/eoa/app/static/app.js, then shop.js or operations.js, as the
// page loads them) in Node.js, on a small stand-in for the browser's document and for the server,
// and checks one scenario. The stand-in server answers as ADR 0013, Section 5, says.
// test_app_page_script.py starts it: node page_harness.js <static/> <elements.json> <scenario>.
// elements.json is the page's own elements with an id, as [{id, tag, attrs}]. The page is the one
// whose list has the scenario: SCENARIOS are the shop's, OPERATIONS the operations page's.

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const [folder, elements, scenario] = process.argv.slice(2);
const MARKUP = '<img src=x onerror="alert()">';
const EXPIRES = "2026-12-26T10:10:00+00:00";

class Element {
  constructor(tag, attrs = {}) {
    this.tag = tag;
    this.hidden = "hidden" in attrs;
    this.checked = "checked" in attrs;
    this.open = "open" in attrs;
    this.disabled = false;
    this.value = attrs.value || "";
    this.name = attrs.name || "";
    this.className = attrs.class || "";
    this.children = [];
    this.parent = null;
    this.text = "";
    this.writes = 0; // how often its text was written: a live region is read out each time
    this.said = []; // every text it was given, but the empty one
    this.listeners = {};
    if (tag === "template") {
      this.content = { cloneNode: () => new Element("svg") }; // a drawing: its look is for a person
    }
  }
  // A dialog.
  showModal() {
    assert.equal(this.open, false, "a browser refuses to open an open dialog");
    this.open = true;
  }
  close() {
    this.open = false;
  }
  // As in a browser: nothing stands between the texts of two elements that is not in one of them.
  get textContent() {
    return this.children.length ? this.children.map((each) => each.textContent).join("") : this.text;
  }
  set textContent(value) {
    this.children = [];
    this.text = String(value).replaceAll("\u00a0", " "); // which space it is, is a matter of looks
    this.writes += 1;
    if (this.text) {
      this.said.push(this.text);
    }
  }
  // Whatever writes markup fails the scenario.
  set innerHTML(value) {
    throw new Error(`markup was written: ${value}`);
  }
  append(...given) {
    for (const each of given) {
      assert.ok(each instanceof Element, "a value is written with textContent alone");
      each.parent = this;
    }
    this.children.push(...given);
  }
  replaceChildren(...given) {
    this.text = "";
    this.children = [];
    this.append(...given);
  }
  remove() {
    this.parent.children = this.parent.children.filter((each) => each !== this);
    this.parent = null;
  }
  addEventListener(kind, listener) {
    this.listeners[kind] = listener;
  }
  focus() {
    focused = this;
  }
  scrollIntoView() {}
  // `event` holds what the page reads of the event beside its kind, such as a key.
  fire(kind, event = {}) {
    return this.listeners[kind]({ preventDefault() {}, ...event });
  }
  requestSubmit() {
    this.fire("submit");
  }
}

let focused = null;
let clockMs = 0; // what the browser's clock says: a scenario moves it on
const scrolled = []; // where the page moved the window to, each as [x, y]
const byId = {};
for (const { id, tag, attrs } of elements ? JSON.parse(fs.readFileSync(elements, "utf8")) : []) {
  byId[id] = new Element(tag, attrs);
}
const $ = (id) => {
  assert.ok(byId[id], `no element ${id}`);
  return byId[id];
};

// The document, and what the page's scripts declare as functions, once they are loaded.
const browser = {
  hidden: false,
  listeners: {},
  getElementById: (id) => byId[id] || null,
  createElement: (tag) => new Element(tag),
  addEventListener(kind, listener) {
    this.listeners[kind] = listener;
  },
};
let page = null;

// Every element of `tag` below `node`, in the page's order.
function all(node, tag) {
  return node.children.flatMap((each) => [...(each.tag === tag ? [each] : []), ...all(each, tag)]);
}

// Every element with the class `name` below `node` that is shown, in the page's order.
function parts(node, name) {
  return node.children.filter(({ hidden }) => !hidden).flatMap((each) =>
    [...(each.className.split(" ").includes(name) ? [each] : []), ...parts(each, name)]);
}

// --- the server -----------------------------------------------------------------------------------

const MILKS = [["whole", "whole milk"], ["oat", "oat milk"], ["none", "no milk"]]
  .map(([option_id, option_name]) => ({ option_id, option_name }));
// Each with its group, and its facts `served`, `strength` and `caffeine` (ADR 0014, Table 1).
const PRODUCTS = [
  ["dark", "Dark Roast", 1450, "beans", "none", "strong", "yes"],
  ["medium", "Medium Roast", 1350, "beans", "none", "medium", "yes"],
  ["decaf", "Decaf", 1500, "beans", "none", "mild", "decaf"],
  ["ground", "Ground Coffee", 1250, "beans", "none", "medium", "yes"],
  ["filters", "Paper Filters", 650, "beans", "none", "none", "no"],
  ["mug", "Stoneware Mug", 1200, "beans", "none", "none", "no"],
  ["flat", "Flat White", 460, "coffee", "hot", "mild", "yes", MILKS],
  ["brew", "Cold Brew", 480, "coffee", "iced", "strong", "yes"],
  ["siesta", "Decaf Latte", 470, "coffee", "hot", "mild", "decaf", MILKS],
  ["mint", "Mint Tea", 350, "tea", "hot", "mild", "no"],
  ["cookie", "Ginger Cookie", 290, "bakery", "none", "none", "no"],
].map(([product_id, name, price_cents, group, served, strength, caffeine, options = []]) => ({
  product_id,
  name,
  description: `about ${name}`,
  price_cents,
  group,
  facts: { served, strength, caffeine, milk: options.length ? "yes" : "no", sweetness: "no" },
  options,
}));
const priced = (product_id) => PRODUCTS.find((each) => each.product_id === product_id);
const menuOf = (products) => [200, {
  groups: [["coffee", "Coffee"], ["tea", "Tea and other drinks"], ["bakery", "Bakery"], ["beans", "Beans and gear"]]
    .map(([group_id, name]) => ({ group_id, name })),
  facts: {
    served: { hot: "hot", iced: "iced" },
    strength: { mild: "mild", medium: "medium strength", strong: "strong" },
    caffeine: { yes: "with caffeine", decaf: "decaf", no: "no caffeine" },
    milk: { yes: "with milk", no: "no milk" },
    sweetness: { no: "not sweet", little: "a little sweet", sweet: "sweet" },
  },
  products,
  max_lines: 5,
  max_quantity: 10,
}];

// An order line of Table 6, or, with `marks`, a basket line; a drink's with the milk `option`.
function line(product_id, quantity, marks, option) {
  const { name, price_cents } = priced(product_id);
  const milk = MILKS.find((each) => each.option_id === option) || { option_id: null, option_name: null };
  const held = { product_id, name, price_cents, quantity, line_cents: price_cents * quantity, ...milk };
  return marks ? { ...held, marks } : held;
}

// An order as `POST /api/orders` answers it: o1, one bag of ground coffee, $12.50.
function order(more = {}) {
  return {
    order_id: "o1",
    state: "proposed",
    created_at: EXPIRES,
    expires_at: EXPIRES,
    total_cents: 1250,
    recipient: "ada@example.org",
    lines: [line("ground", 1)],
    run: null,
    ...more,
  };
}

// A confirmed order as `GET /api/orders/{order_id}` answers it, with its ledger.
function paid({ status = "run_complete", ...more } = {}, charges = 1, emails = 1) {
  const over = status === "run_complete" || status === "run_failed";
  const entry = (service, tool) => (_, at) => ({ service, tool, effect_id: at + 1, committed_at: EXPIRES });
  const held = order({ state: "confirmed", ...more });
  return {
    ...held,
    run: { run_id: `app-${held.order_id}`, status, started_at: EXPIRES, ended_at: over ? EXPIRES : null },
    ledger: [
      ...Array.from({ length: charges }, entry("payments", "payments.charge")),
      ...Array.from({ length: emails }, entry("email", "email.send")),
    ],
  };
}
const GOING = { status: "started" };
const unpaid = (more) => ({ ...order(more), ledger: [] });

// The list has the orders without their ledgers, and the statement one line for each charge.
function listOf(orders) {
  return [200, { orders: orders.map(({ ledger, ...each }) => each) }];
}
function statementOf(orders) {
  const lines = orders.flatMap((each) => each.ledger
    .filter(({ service }) => service === "payments")
    .map(({ committed_at }) => ({ order_id: each.order_id, amount_cents: each.total_cents, charged_at: committed_at })))
    .map((each, at) => ({ effect_id: at + 1, ...each }));
  return [200, { lines, total_cents: lines.reduce((sum, { amount_cents }) => sum + amount_cents, 0) }];
}

// The replies a scenario sets by "<method> <path>", and every request the page sent.
const sent = [];
const NO_ORDERS = listOf([]);
const replies = {
  "GET /api/session": [200, { username: "alice", csrf: "c5rf", expires_at: EXPIRES }],
  "GET /api/consent": [200, { version: "2", text: "the text" }],
  "GET /api/catalogue": menuOf(PRODUCTS),
  "GET /api/orders": NO_ORDERS,
  "GET /api/statement": statementOf([]),
  "POST /api/orders": [201, order()],
};

async function fetch(address, options) {
  const name = `${options.method} ${address}`;
  sent.push({ name, headers: options.headers, body: options.body && JSON.parse(options.body) });
  let reply = replies[name];
  assert.ok(reply, `no reply for ${name}`);
  if (typeof reply === "function") {
    reply = await reply(sent.at(-1).body);
  }
  if (reply instanceof Error) {
    throw reply;
  }
  const [status, body] = reply;
  return { ok: status < 400, status, json: async () => body };
}

const settled = async () => {
  for (let at = 0; at < 50; at += 1) {
    await new Promise((done) => setImmediate(done));
  }
};
const asked = (name) => sent.filter((each) => each.name === name);
const LIST = "GET /api/orders";
const READ = "GET /api/orders/o1";
const ORDER = "POST /api/orders";
const CONFIRM = "POST /api/orders/o1/confirm";
const ASSISTANT = "POST /api/assistant";
const LOST = new TypeError("Failed to fetch");
const DOWN = [503, { error: "unavailable" }];

// A reply the scenario gives later, with `answer`.
function later(name) {
  const held = {};
  replies[name] = () => new Promise((done) => { held.answer = done; });
  return held;
}

// The server's orders become `orders`, the oldest first; the page does not know it yet.
function answersWith(...orders) {
  for (const each of orders) {
    replies[`GET /api/orders/${each.order_id}`] = [200, each];
  }
  replies[LIST] = listOf(orders);
  replies["GET /api/statement"] = statementOf(orders);
}

function servePaid(shown) {
  replies[`POST /api/orders/${shown.order_id}/confirm`] = [202, { run_id: shown.run.run_id }];
  answersWith(shown);
}

// --- what a user does and sees ----------------------------------------------------------------------

async function logsIn(username) {
  replies["GET /api/session"] = [200, { username, csrf: `c5rf of ${username}`, expires_at: EXPIRES }];
  replies["POST /api/login"] = replies["GET /api/session"];
  await $("login-form").fire("submit");
  await settled();
}

async function logsOut() {
  replies["POST /api/logout"] = [204, null];
  await $("logout").fire("click");
  await settled();
  assert.equal($("signed-in").hidden, true);
}

// Press the button of a product's card, and for a drink with milk choose `milk` on the way.
function adds(product_id, milk) {
  const at = PRODUCTS.findIndex((each) => each.product_id === product_id);
  all($("products").children[at], "button")[0].fire("click");
  if (milk) {
    ticks("choice-options", milk);
    $("choice-form").fire("submit");
  }
}

// Tick the radio or the box in `id` whose label says `words`, as a browser does before the page
// hears of it.
function ticks(id, words) {
  const label = all($(id), "label").find(({ textContent }) => textContent === words);
  assert.ok(label, `nothing to choose called ${words}`);
  const [input] = all(label, "input");
  if (input.type === "radio") {
    all($(id), "input").forEach((each) => { each.checked = each === input; });
  } else {
    input.checked = !input.checked;
  }
  if (input.listeners.change) {
    input.fire("change");
  }
}
const ticked = (id) => all($(id), "label").filter((each) => all(each, "input")[0].checked).map(({ textContent }) => textContent);
const menu = () => $("products").children.filter(({ hidden }) => !hidden).map((each) => all(each, "h3")[0].textContent);
const steps = () => $("result-steps").children.map((each) => all(each, "strong")[0].textContent);

// The basket's lines on the page: each its name, its quantity, its total and its marks.
function basket() {
  return $("basket-lines").children.map((each) => [
    all(each, "strong")[0].textContent,
    Number(all(each, "select")[0].value),
    all(each, "span").find(({ className }) => className === "line-total").textContent,
    all(each, "p").filter(({ className }) => className === "mark").map(({ textContent }) => textContent),
  ]);
}
const quantities = () => Object.fromEntries(basket().map(([name, quantity]) => [name, quantity]));

function setsQuantity(at, quantity) {
  const select = all($("basket-lines").children[at], "select")[0];
  select.value = String(quantity);
  select.fire("change");
}
const removes = (at) => all($("basket-lines").children[at], "button")[0].fire("click");

async function types(text) {
  $("assistant-text").value = text;
  $("assistant-form").fire("submit");
  await settled();
}

// The user asks for an order of what is in the basket, or of one bag of ground coffee.
async function orders() {
  if (!$("basket-lines").children.length) {
    adds("ground");
  }
  $("recipient").value = "ada@example.org";
  await $("order-form").fire("submit");
  await settled();
}

async function confirms() {
  await $("confirm-form").fire("submit");
  await settled();
}

// The user's orders become `held`; the page lists the newest first.
async function lists(...held) {
  answersWith(...held);
  await logsIn("alice");
}

async function shows(at) {
  all($("orders").children[at], "button")[0].fire("click");
  await settled();
}

const outcome = () => [$("outcome-title").textContent, $("outcome-text").textContent];

// The talk with the barista: its turns, and of one of them, the last if none is given, what the
// customer typed, the answer's sentence, what is to be checked, the labels, and the cards.
const turns = () => $("assistant-talk").children;
const wordsIn = (name, turn) => (turn ? parts(turn, name).map(({ textContent }) => textContent) : []);
const mine = (turn = turns().at(-1)) => wordsIn("mine", turn).join();
const told = (turn = turns().at(-1)) => wordsIn("words", turn).join();
const checks = (turn = turns().at(-1)) => wordsIn("check-note", turn);
const labels = (turn = turns().at(-1)) => wordsIn("label", turn);
const cards = (turn = turns().at(-1)) => (turn ? parts(turn, "pick") : []);
const thinks = () => !$("assistant-waiting").hidden;

// Press the button in `node` whose words begin so.
function presses(node, words, event) {
  const button = all(node, "button").find((each) => !each.hidden && each.textContent.startsWith(words));
  assert.ok(button, `no button ${words}`);
  button.fire("click", event);
}

async function removesLabel(words, turn = turns().at(-1)) {
  presses(turn, `Remove ${words}`);
  await settled();
}

// A product as a reply to a wish has it, and that reply (ADR 0014, Section 6).
function found(product_id, option, reason = "Hot, mild") {
  const { quantity, line_cents, ...held } = line(product_id, 1, undefined, option);
  return { ...held, reason };
}
const WARM = { served: "hot", strength: "mild", max_cents: 500 };
const wished = (more = {}) => [200, {
  wish: WARM, marks: [], products: [found("flat", "whole"), found("siesta", "whole"), found("mint")], more: 0, left_out: null, ...more,
}];
const statement = () => $("statement").children.map((each) => all(each, "td").map((cell) => cell.textContent));

// What the page says of the confirmations that were not answered; nothing when it says nothing.
const warned = () => ($("unanswered").hidden ? "" : $("unanswered-text").textContent);

// The confirmation of o1 is not answered, and the page looks for its payment in vain.
async function losesConfirmation() {
  replies[ORDER] = [201, order()];
  await orders();
  replies[CONFIRM] = LOST;
  await confirms();
}

// The next order is answered with o2, of $20.00.
const SECOND = { order_id: "o2", total_cents: 2000 };
async function ordersAnother() {
  replies[ORDER] = [201, order(SECOND)];
  await orders();
}

// What the server answers from the first request on, where a scenario needs it otherwise.
const BEFORE = {
  without_a_session_the_operations_page_leads_to_the_login() {
    replies["GET /api/session"] = [401, { error: "unauthenticated" }];
  },
  products_that_cannot_be_read_are_said_and_the_orders_are_still_shown() {
    replies["GET /api/catalogue"] = DOWN;
    answersWith(paid());
  },
  a_payment_that_was_going_when_the_page_was_loaded_is_read_until_it_has_ended() {
    answersWith(paid(GOING, 0, 0));
  },
};

const SCENARIOS = {
  // --- the shop -------------------------------------------------------------------------------------

  async the_shop_shows_its_products_the_assistant_the_basket_the_orders_and_the_statement() {
    await lists(paid());
    assert.equal($("products").children.length, PRODUCTS.length);
    for (const [at, { name, description, price_cents }] of PRODUCTS.entries()) {
      const shown = $("products").children[at];
      for (const part of [name, description, `$${(price_cents / 100).toFixed(2)}`]) {
        assert.ok(shown.textContent.includes(part), part);
      }
      assert.equal(all(shown, "svg").length, 1, "a drawing");
      // A screen reader hears which product each button is for, and whether it asks for the milk.
      const [button] = all(shown, "button");
      assert.equal(button.textContent, PRODUCTS[at].options.length ? `Choose the milk of ${name}` : `Add ${name}`);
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

  async a_basket_is_filled_changed_and_emptied_by_hand() {
    adds("dark");
    assert.match($("basket-status").textContent, /Dark Roast.*\$14\.50/, "the change is announced");
    adds("dark");
    adds("mug");
    assert.deepEqual(basket(), [["Dark Roast", 2, "$29.00", []], ["Stoneware Mug", 1, "$12.00", []]]);
    assert.equal($("basket-total").textContent, "$41.00");
    assert.match($("basket-link").textContent, /3 items, \$41\.00/);
    assert.equal($("basket-empty").hidden, true);
    assert.equal($("order-form").hidden, false);
    for (const control of ["select", "button"]) {
      const [first] = all($("basket-lines").children[0], control);
      const label = control === "select" ? first.parent.textContent : first.textContent;
      const words = control === "select" ? /^Quantity of Dark Roast/ : /^Remove Dark Roast$/;
      assert.match(label, words, `the ${control} is labelled with its product`);
    }
    setsQuantity(0, 3);
    assert.match($("basket-status").textContent, /Dark Roast.*3.*\$55\.50/);
    assert.equal($("basket-total").textContent, "$55.50");
    const [, second] = $("basket-lines").children;
    removes(0);
    assert.deepEqual(basket(), [["Stoneware Mug", 1, "$12.00", []]]);
    assert.match($("basket-status").textContent, /Dark Roast.*removed.*\$12\.00/);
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
    assert.match($("message").textContent, /at most 10 of each product, .*each milk/);
    for (const each of ["medium", "decaf", "ground", "filters"]) {
      adds(each);
    }
    assert.equal($("message").hidden, true, "it was about another product");
    adds("mug");
    assert.equal(basket().length, 5);
    assert.match($("message").textContent, /at most 5 different products/);
    // The quantities to choose from are those an order can have.
    const offered = all($("basket-lines").children[0], "option").map(({ value }) => value);
    assert.deepEqual(offered, ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"]);
  },

  // --- the menu, the milk and the last change (ADR 0014, Sections 2 and 7) ----------------------------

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
    // The page's own links lead to a part of the menu.
    $("nav-beans").fire("click");
    assert.deepEqual(ticked("filter-groups"), ["Beans and gear"]);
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
    adds("flat");
    assert.equal($("choice").open, true);
    assert.equal($("choice-title").textContent, "Flat White");
    assert.deepEqual(basket(), [], "nothing is added before the milk is chosen");
    assert.deepEqual(all($("choice-options"), "label").map(({ textContent }) => textContent), ["whole milk", "oat milk", "no milk"]);
    assert.deepEqual(ticked("choice-options"), ["whole milk"], "the first is what it has by default");
    ticks("choice-options", "oat milk");
    $("choice-form").fire("submit");
    assert.equal($("choice").open, false);
    assert.deepEqual(quantities(), { "Flat White with oat milk": 1 });
    assert.match($("basket-status").textContent, /Flat White with oat milk/);
    // The next drink does not begin with the milk of the last one, and none is added by going back.
    adds("siesta");
    assert.deepEqual(ticked("choice-options"), ["whole milk"]);
    $("choice-cancel").fire("click");
    assert.equal($("choice").open, false);
    assert.equal(basket().length, 1);
    // A product without options is added with one press.
    adds("brew");
    assert.equal($("choice").open, false);
    assert.deepEqual(quantities(), { "Flat White with oat milk": 1, "Cold Brew": 1 });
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
    assert.match(told(), /1 × Flat White with whole milk/);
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
    assert.match($("basket-status").textContent, /undone/);
    assert.match($("basket-link").textContent, /empty/);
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
    assert.equal($("basket-total").textContent, "$26.50");
    // What was refused is no change: the one before it can still be undone.
    setsQuantity(0, 10);
    adds("mug");
    assert.match($("message").textContent, /at most 10/);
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
    assert.match(all($("orders").children[1], "button")[1].textContent, /^Order again/);
    adds("dark");
    await again(1);
    assert.deepEqual(basket(), [["Dark Roast", 3, "$43.50", []], ["Flat White with oat milk", 1, "$4.60", []]]);
    assert.match($("basket-status").textContent, /today's prices: 2 × Dark Roast, 1 × Flat White with oat milk/);
    assert.equal($("basket-left").hidden, false);
    assert.match($("basket-left").textContent, /Not sold any more.*Old Kettle and Decaf Latte with soy milk/);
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
    assert.match($("basket-status").textContent, /Nothing was added/);
    assert.match($("basket-left").textContent, /Old Kettle/);
    // The limits hold here too, and what did not fit is said.
    setsQuantity(0, 9);
    await again(1);
    assert.equal(quantities()["Dark Roast"], 10);
    assert.match($("basket-left").textContent, /at most 10 of each product.*Dark Roast/);
    await logsOut();
    assert.equal($("basket-left").hidden, true);
    assert.equal($("basket-left").textContent, "");
  },

  // --- the assistant ----------------------------------------------------------------------------------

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
    $("recipient").value = "ada@example.org";
    await $("order-form").fire("submit");
    await settled();
    assert.deepEqual(asked(ORDER)[0].body, {
      lines: [{ product_id: "dark", option_id: null, quantity: 2 }, { product_id: "mug", option_id: null, quantity: 1 }],
      recipient: "ada@example.org",
    }, "no price and no total leaves the page");
    assert.equal($("order").hidden, false);
    const shown = $("order-lines").children.map((each) => all(each, "td").map((cell) => cell.textContent));
    assert.deepEqual(shown, [["Dark Roast", "2", "$15.50", "$31.00"], ["Stoneware Mug", "1", "$12.00", "$12.00"]]);
    assert.equal($("order-total").textContent, "$43.00");
    assert.equal($("order-recipient").textContent, "stored@example.org");
    assert.match($("confirm-button").textContent, /\$43\.00/);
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
    assert.match($("result-details").textContent, lines);
    assert.match($("orders").textContent, lines);
  },

  // Order made, paid, receipt sent, or stopped (ADR 0014, Section 7): what is recorded and no more.
  async the_steps_of_an_order_are_shown_as_they_are_recorded() {
    await orders();
    servePaid(paid(GOING, 0, 0));
    const answers = [paid(GOING, 0, 0), paid(GOING, 1, 0), paid()];
    const shown = [];
    replies[READ] = () => {
      shown.push(steps());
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
    assert.deepEqual(steps(), []);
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
      assert.match($("message").textContent, words, code);
      said.add($("message").textContent);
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
      assert.match($("message").textContent, /Nothing was charged/);
      assert.equal($("order").hidden, true);
      assert.equal($("order-button").disabled, false);
      assert.equal(basket().length, 1);
    }
  },

  async an_account_of_an_earlier_consent_text_is_told_what_to_do() {
    replies[ORDER] = [422, { error: "consent_required" }];
    await orders();
    assert.match($("message").textContent, /text.*has changed/);
    assert.match($("message").textContent, /delete.*account.*register again/i);
    assert.equal($("signed-in").hidden, false, "the user can still read and delete");
    // At the registration it is the page that is old, and there is no account to delete.
    await logsOut();
    replies["POST /api/register"] = [422, { error: "consent_required" }];
    $("register-consent").checked = true;
    await $("register-form").fire("submit");
    assert.match($("message").textContent, /Reload the page/);
    assert.doesNotMatch($("message").textContent, /delete/i);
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
    assert.match($("orders").textContent, /paid twice/);
    assert.equal(statement().length, 2);
    assert.deepEqual(statement().map((cells) => cells[2]), ["$12.50", "$12.50"]);
    assert.match(statement()[1][1], /charged again for the same order/i);
    assert.equal($("statement-total").textContent, "$25.00");
    assert.equal($("statement-double").hidden, false);
    assert.match($("statement-double").textContent, /You paid twice for one order.*\$25\.00 instead of \$12\.50/);
    // The customer reads what happened to their money, and nothing of how the shop is built.
    for (const id of ["outcome-title", "outcome-text", "result-details", "orders", "statement", "statement-double"]) {
      assert.doesNotMatch($(id).textContent, /\b(?:fix|fault|crash|key|agent|ledger|run)\b/i, id);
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
    assert.doesNotMatch($("orders").textContent, /twice/);
    assert.equal(statement().length, 1);
    assert.equal($("statement-double").hidden, true);
  },

  async every_value_is_shown_as_text() {
    const odd = { product_id: "dark", name: MARKUP, price_cents: 1450, quantity: 1, line_cents: 1450 };
    replies["GET /api/session"] = [200, { username: MARKUP, csrf: "c5rf", expires_at: EXPIRES }];
    replies["POST /api/login"] = replies["GET /api/session"];
    await $("login-form").fire("submit");
    replies[ASSISTANT] = [200, { lines: [{ ...odd, marks: ["quantity"] }] }];
    await types(MARKUP);
    assert.equal(asked(ASSISTANT)[0].body.text, MARKUP);
    assert.ok(mine().includes(MARKUP));
    assert.ok(told().includes(MARKUP));
    assert.equal(basket()[0][0], MARKUP);
    replies[ASSISTANT] = wished({ products: [{ ...found("mug"), name: MARKUP, reason: MARKUP }] });
    await types("something");
    assert.equal(cards()[0].textContent.split(MARKUP).length, 4, "its name twice, and its reason");
    replies[ORDER] = [201, order({ recipient: MARKUP, lines: [odd] })];
    await orders();
    const shown = $("order-recipient");
    assert.deepEqual([shown.textContent, shown.children], [MARKUP, []]);
    assert.ok($("order-lines").textContent.includes(MARKUP));
    servePaid(paid({ recipient: MARKUP, lines: [odd] }));
    await confirms();
    assert.deepEqual([$("who-name").textContent, $("who-name").children], [MARKUP, []]);
    assert.ok($("orders").textContent.includes(MARKUP));
    assert.ok($("result-details").textContent.includes(MARKUP));
    replies[ASSISTANT] = [200, { refusal: "declined", reason: MARKUP }];
    await types("anything");
    assert.equal(told(), MARKUP);
    assert.deepEqual(parts(turns().at(-1), "words")[0].children, []);
  },

  async busy_keeps_the_order() {
    await orders();
    assert.equal($("order-uncharged").hidden, false);
    const start = later(CONFIRM);
    $("confirm-form").fire("submit");
    assert.equal($("order-uncharged").hidden, true, "the payment may start before the answer comes");
    await settled();
    assert.equal($("order-uncharged").hidden, true);
    assert.equal(warned(), "", "the answer may still come");
    start.answer([503, { error: "busy" }]);
    await settled();
    assert.equal($("order-uncharged").hidden, false, "the server said that nothing was started");
    assert.match($("message").textContent, /Nothing was started/);
    assert.equal($("message").hidden, false);
    assert.equal($("order").hidden, false);
    assert.equal($("confirm-button").disabled, false);
    assert.equal(warned(), "", "the server said that nothing was started");
    assert.equal(basket().length, 1, "nothing was paid");
  },

  async an_old_order_is_taken_off_the_screen() {
    await orders();
    replies[CONFIRM] = [409, { error: "not_confirmable" }];
    await confirms();
    assert.match($("message").textContent, /already paid or is too old/);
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
      titles.push(...outcome());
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

  async an_account_is_created_with_the_consent_that_was_shown() {
    await logsOut();
    assert.equal($("signed-out").hidden, false);
    assert.equal($("signed-in").hidden, true);
    assert.equal($("consent-text").textContent, "the text");
    replies["POST /api/register"] = [201, { status: "registered" }];
    replies["POST /api/login"] = replies["GET /api/session"];
    $("register-username").value = "alice";
    $("register-password").value = "a long password";
    await $("register-form").fire("submit");
    assert.equal(asked("POST /api/register")[0].body.consent_version, "", "a box not ticked is no consent");
    $("register-consent").checked = true;
    scrolled.length = 0; // this server refuses nothing, and the first try has logged in too
    await $("register-form").fire("submit");
    assert.deepEqual(scrolled, [[0, 0]], "the shop is shown from its top, not from below the form");
    assert.equal(asked("POST /api/register")[1].body.consent_version, "2");
    assert.equal($("signed-in").hidden, false);
    assert.equal($("register-password").value, "", "no password is left in the page");
  },

  async an_account_is_deleted_with_its_password() {
    replies["DELETE /api/account"] = [409, { error: "run_in_flight" }];
    $("delete-password").value = "a long password";
    await $("delete-form").fire("submit");
    assert.match($("message").textContent, /is still running.*Nothing was deleted/);
    assert.equal($("delete-password").value, "");
    assert.equal($("deleted").hidden, true);
    replies["DELETE /api/account"] = [204, null];
    $("delete-password").value = "a long password";
    await $("delete-form").fire("submit");
    await settled();
    assert.deepEqual(asked("DELETE /api/account")[1].body, { password: "a long password" });
    assert.equal($("signed-out").hidden, false);
    assert.equal($("signed-in").hidden, true);
    assert.equal($("deleted").hidden, false, "the login page confirms it");
    assert.equal($("message").hidden, true);
    assert.deepEqual(scrolled.at(-1), [0, 0], "from its top, where it is said");
    await logsIn("bob");
    assert.equal($("deleted").hidden, true);
    await logsOut();
    assert.equal($("deleted").hidden, true, "a logout deletes nothing");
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
      assert.equal($("order-total").textContent, words);
      assert.equal($("confirm-button").textContent, `Pay ${words}`);
      await lists(paid({ total_cents: cents, lines: [one] }));
      assert.equal($("statement-total").textContent, words);
      assert.equal(statement()[0][2], words);
    }
  },

  async a_payment_that_was_going_when_the_page_was_loaded_is_read_until_it_has_ended() {
    // What `BEFORE` set: the page was opened while o1 was being paid, and nobody touches it.
    assert.match($("orders").textContent, /being paid/);
    const [item] = $("orders").children;
    replies[LIST] = LOST;
    await settled();
    assert.equal($("message").hidden, true, "a try that fails is made again");
    answersWith(paid({}, 2));
    await settled();
    assert.match($("orders").textContent, /paid twice/);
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

  async what_another_tab_s_user_ordered_is_not_shown_under_the_old_name() {
    for (const change of [LIST, "GET /api/statement"]) {
      await lists(paid());
      await logsOut();
      await lists(paid());
      const bobs = paid({ order_id: "o7", total_cents: 7700 });
      const seen = [];
      const looks = () => seen.push([$("who-name").textContent, /\$77\.00/.test($("orders").textContent + $("statement").textContent)]);
      // Bob logs in from another tab just before this read of the page: the cookie is his now.
      const own = replies[change];
      let changed = false;
      const changesOver = () => {
        if (!changed) {
          changed = true;
          answersWith(bobs);
          replies["GET /api/session"] = () => {
            looks();
            return [200, { username: "bob", csrf: "c5rf of bob", expires_at: EXPIRES }];
          };
        }
        looks();
        return replies[change] === changesOver ? own : replies[change];
      };
      replies[change] = changesOver;
      await shows(0);
      looks();
      assert.ok(changed);
      assert.ok(seen.length > 1);
      assert.deepEqual(seen.filter(([name, his]) => name === "alice" && his), [], change);
      assert.deepEqual(seen.at(-1), ["bob", true], "the page is bob's now");
      assert.match($("message").textContent, /another tab/);
      assert.equal($("result").hidden, true);
      await logsOut();
    }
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
    assert.match($("message").textContent, /not there any more/);
    await shows(1);
    assert.equal($("result").hidden, false);
    assert.equal($("message").hidden, true, "the message was about the other order");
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
      assert.equal($("order-total").textContent, "$20.00");
      assert.equal(basket().length, 1, "bob's basket was emptied");
      assert.equal($("result").hidden, true);
      assert.equal($("message").hidden, true, $("message").textContent);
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
    assert.equal($("order-total").textContent, "$20.00");
    assert.match(outcome()[1], /\$12\.50/);
  },

  async nothing_of_a_user_is_left_for_the_next() {
    await lists(paid({}, 2));
    await shows(0);
    replies[ASSISTANT] = [200, { lines: [line("dark", 2, ["missing"])] }];
    await types("two dark roasts and a kettle");
    replies[ASSISTANT] = wished();
    await types("something warm");
    $("assistant-text").value = "a text not sent";
    await orders();
    $("delete-password").value = "a long password";
    adds("flat"); // the page still asks for the milk when the session ends
    await logsOut();
    assert.equal($("choice").open, false);
    // The next user's list does not come.
    replies[LIST] = DOWN;
    await logsIn("bob");
    assert.equal($("signed-in").hidden, false);
    for (const id of ["orders", "statement", "basket-lines", "order-lines", "result-steps", "assistant-talk"]) {
      assert.equal($(id).children.length, 0, id);
    }
    for (const id of ["order", "result", "order-form", "assistant-talk-region", "assistant-waiting", "statement-double", "unanswered"]) {
      assert.equal($(id).hidden, true, id);
    }
    assert.equal($("assistant-examples").hidden, false, "bob begins as alice did");
    for (const id of [
      "assistant-said", "assistant-clock", "assistant-status", "basket-status", "statement-double",
      "statement-total", "order-recipient", "order-total", "outcome-title", "outcome-text", "result-details",
    ]) {
      assert.equal($(id).textContent, "", id);
    }
    for (const id of ["assistant-text", "recipient", "delete-password"]) {
      assert.equal($(id).value, "", id);
    }
    assert.doesNotMatch($("basket-link").textContent, /\d/);
    assert.equal($("products").children.length, PRODUCTS.length, "the products are everybody's");
    // What was shown to alice is not sent with bob's first message.
    await types("the first one");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { text: "the first one" });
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

  async an_expired_session_takes_everything_of_the_user_off_the_page() {
    await lists(paid());
    await orders();
    replies["GET /api/session"] = [401, { error: "unauthenticated" }];
    replies[CONFIRM] = [401, { error: "unauthenticated" }];
    await confirms();
    assert.match($("message").textContent, /session has ended/);
    assert.doesNotMatch($("message").textContent, /may have started/, "the server refused it");
    assert.equal($("signed-in").hidden, true);
    assert.equal($("signed-out").hidden, false);
    assert.equal(basket().length, 0);
    assert.equal($("orders").children.length, 0);
    assert.equal($("order").hidden, true);
  },

  async a_session_that_changed_in_another_tab_is_read_again_and_keeps_the_basket() {
    await logsIn("alice");
    adds("dark");
    replies["GET /api/session"] = [200, { username: "alice", csrf: "new", expires_at: EXPIRES }];
    replies[ORDER] = [403, { error: "forgery_check_failed" }];
    await orders();
    assert.match($("message").textContent, /another tab/);
    assert.equal(basket().length, 1);
    replies[ORDER] = [201, order()];
    await orders();
    assert.equal(asked(ORDER).at(-1).headers["X-EOA-CSRF"], "new");
    assert.equal($("order").hidden, false);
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
    assert.equal($("message").hidden, true, $("message").textContent);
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
    assert.match($("message").textContent, /did start/);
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
      assert.equal($("unanswered-seen").hidden, true, "it is closed while its order is there");
      assert.equal($("order").hidden, false);
      assert.equal($("confirm-button").disabled, false);
      assert.equal(basket().length, 1, "it is not known to be paid");
      await settled();
      assert.equal(asked(LIST).length, reads, "the page goes on without saying so");
      await logsOut();
    }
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
    assert.match($("message").textContent, /did start/);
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
    assert.match($("message").textContent, /did start/);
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
    assert.equal($("order-total").textContent, "$20.00");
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
        assert.match($("message").textContent, words, moment);
        assert.doesNotMatch($("message").textContent, /12\.50|ada/, "the next user reads it");
        assert.equal(warned(), "");
      }
      replies[LIST] = NO_ORDERS;
      await logsIn("bob");
      assert.equal($("message").hidden, true, $("message").textContent);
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
    assert.match($("message").textContent, /session has ended/);
    assert.match($("message").textContent, words);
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
    assert.match(warned(), /\$12\.50 earlier, but that payment did start/);
    assert.equal($("order-total").textContent, "$20.00");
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
    assert.match($("message").textContent, /another tab/);
    assert.doesNotMatch($("message").textContent, /Nothing was/);
    assert.match($("message").textContent, /look at your orders before you pay again/);
    assert.match($("orders").textContent, /being paid/, "they were read again since");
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
    assert.match($("orders").textContent, /12\.50paid/);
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
};

// --- the operations page ----------------------------------------------------------------------------

const SETTINGS = "GET /api/operations/settings";
const CHOOSE = "PATCH /api/operations/settings";
const COMPARISON = "GET /api/operations/comparison";
const UNKNOWN_SESSION = [401, { error: "unauthenticated" }];

// The settings the server holds, which a change writes and answers with.
let settings = { fix: "both", next_fault: "none" };
const givesSettings = () => [200, { ...settings }];
function changesSettings(body) {
  settings = { ...settings, ...body };
  return givesSettings();
}
replies[SETTINGS] = givesSettings;
replies[CHOOSE] = changesSettings;
replies[COMPARISON] = [200, { orders: 0, charges: 0, expected_cents: 0, charged_cents: 0, not_ended: 0, rows: [] }];

const RADIOS = ["fix-both", "fix-none", "fault-none", "fault-crash", "fault-reply"];
const chosen = () => RADIOS.filter((id) => $(id).checked);
const nextOrder = () => $("next-order").textContent;

// What a browser does when a radio is chosen: it is marked before the page hears of it, and one
// that was marked already is clicked on without a change.
function picks(id) {
  const kinds = $(id).checked ? ["click"] : ["click", "change"];
  for (const each of RADIOS.filter((other) => $(other).name === $(id).name)) {
    $(each).checked = each === id;
  }
  kinds.filter((kind) => $(id).listeners[kind]).forEach((kind) => $(id).fire(kind));
}
const stored = () => asked(CHOOSE).map(({ body }) => body);

// The steps of ADR 0013, Table 8, and those of an order that meets no failure.
const PLAIN = ["started", "charged", "receipt_sent", "completed"];
const TABLE_8 = {
  "T4 none": ["started", "charged", "crashed", "restarted", "charged_again", "receipt_sent", "completed"],
  "T4 both": ["started", "charged", "crashed", "restarted", "result_known", "receipt_sent", "completed"],
  "T3 none": ["started", "charged", "reply_lost", "charged_again", "receipt_sent", "completed"],
  "T3 both": ["started", "charged", "reply_lost", "payment_found", "receipt_sent", "completed"],
  "none none": PLAIN,
  "none both": PLAIN,
};
const CONCLUDED = ["reply_lost", "result_known", "payment_found"];
const sentence = (step) => `The server's sentence of ${step}.`;
const note = (code) => ({ code, text: `The server's note ${code}.` });

// What the server holds of one confirmed order: `made`, as `GET /api/orders` gives it, `row`, as
// the comparison does, and `told`, its timeline. The order of number n was started n minutes
// after ten, and each step came 0.4 s after the one before.
function ran(number, fix, fault, more = {}) {
  const { status = "run_complete", steps = TABLE_8[`${fault} ${fix}`], notes = [], total = 1250, lines = [line("ground", 1)] } = more;
  const order_id = `o${number}`;
  const started = Date.parse(`2026-12-26T10:${String(number).padStart(2, "0")}:00Z`);
  const at = (ms) => new Date(started + ms).toISOString();
  const over = status === "run_complete" || status === "run_failed";
  const charges = steps.filter((step) => step.startsWith("charged")).length;
  const { restarts = over ? steps.filter((step) => step === "restarted").length : null } = more;
  const run = { run_id: `app-${order_id}`, status, started_at: at(0), ended_at: over ? at(9000) : null };
  return {
    made: { ...order({ order_id, state: "confirmed", total_cents: total, lines }), created_at: at(-9000), run },
    row: {
      order_id, started_at: at(0), status, fix, fault, total_cents: total, charges,
      over_cents: over ? (charges - 1) * total : null, as_expected: over ? charges === 1 : null,
    },
    told: {
      order_id, status, fix, fault, restarts, notes,
      steps: steps.map((step, index) => ({
        step, source: "events", at: CONCLUDED.includes(step) ? null : at(index * 400), text: sentence(step),
      })),
    },
  };
}
const RUNNING = { status: "started", notes: [note("run_not_ended")] };
const timelineOf = (order_id) => `GET /api/operations/orders/${order_id}/timeline`;

// The server's orders become `held`, the oldest first; the page finds them when it reads again.
function runs(...held) {
  const rows = held.map(({ row }) => row);
  const over = rows.filter(({ as_expected }) => as_expected !== null);
  const sum = (of) => over.reduce((all, row) => all + of(row), 0);
  replies[COMPARISON] = [200, {
    orders: over.length,
    charges: sum(({ charges }) => charges),
    expected_cents: sum(({ total_cents }) => total_cents),
    charged_cents: sum(({ charges, total_cents }) => charges * total_cents),
    not_ended: rows.length - over.length,
    rows,
  }];
  replies[LIST] = listOf(held.map(({ made }) => made));
  for (const { row, told: answer } of held) {
    replies[timelineOf(row.order_id)] = [200, answer];
  }
}
async function sees(...held) {
  runs(...held);
  await settled();
}

const within = (node, name) => all(node, "p").concat(all(node, "span"), all(node, "div"), all(node, "li"))
  .filter(({ className }) => className.split(" ").includes(name));
const textsOf = (node, name) => within(node, name).map(({ textContent }) => textContent);
// The steps of a story: each its sentence and the words that mark it.
const stepsOf = (id) => within($(id), "step").map((each) => [textsOf(each, "step-text")[0], ...textsOf(each, "badge")]);
const sentencesOf = (id) => stepsOf(id).map(([text]) => text);
const why = (id) => textsOf($(id), "why").join();
const listed = () => $("orders").children.map(({ textContent }) => textContent);
const opens = async (at) => {
  all($("orders").children[at], "button")[0].fire("click");
  await settled();
};
const options = (id) => $(id).children.map(({ value }) => value);

const OPERATIONS = {
  // --- the orders beside their charges --------------------------------------------------------------

  async an_order_charged_more_than_once_is_marked_with_the_amount_taken_too_much() {
    assert.equal($("orders-none").hidden, false);
    assert.equal($("compared").hidden, true);
    await sees(
      ran(1, "both", "none"),
      ran(2, "none", "T4", { total: 4100, lines: [line("dark", 2), line("mug", 1)] }),
      ran(3, "both", "T4", { total: 1200 }),
    );
    assert.equal($("orders-none").hidden, true);
    assert.equal($("compared").hidden, false);
    const [third, second, one] = listed();
    assert.match(second, /2 × Dark Roast, 1 × Stoneware Mug/);
    assert.match(second, /\$41\.00/);
    assert.match(second, /charged twice: \$41\.00 too much/);
    assert.match(second, /fix off.*crashes just after the payment/i);
    assert.match(third, /charged once/);
    assert.match(third, /fix on.*crashes just after the payment/i);
    assert.match(one, /charged once/);
    assert.match(one, /no failure/i);
    assert.equal($("sum-orders").textContent, "3");
    assert.equal($("sum-charges").textContent, "4");
    assert.equal($("sum-expected").textContent, "$65.50");
    assert.equal($("sum-charged").textContent, "$106.50");
    assert.match($("compared-text").textContent, /1 of 3 orders was charged more than once: \$41\.00 too much/);
    await sees(ran(1, "both", "none"));
    assert.match($("compared-text").textContent, /charged exactly once/);
  },

  async orders_not_ended_or_not_charged_are_said_and_not_called_charged_once() {
    await sees(
      ran(1, "both", "none", { status: "run_failed", steps: ["started", "failed"] }),
      ran(2, "none", "T4", { ...RUNNING, steps: ["started", "charged", "crashed"] }),
    );
    const [second, one] = listed();
    assert.match(one, /not charged/);
    assert.match(second, /not ended yet/);
    assert.doesNotMatch(second, /charged/);
    assert.equal($("sum-orders").textContent, "1");
    assert.match($("compared-text").textContent, /1 order was not charged/);
    assert.match($("compared-text").textContent, /1 order has not ended.*not counted/);
    assert.doesNotMatch($("compared-text").textContent, /exactly once/);
  },

  // --- one order, step by step ------------------------------------------------------------------------

  async an_opened_order_shows_its_steps_in_the_server_s_words() {
    await sees(ran(1, "both", "T4", { notes: [note("events_incomplete")] }), ran(2, "none", "T3"));
    // The newest is open already.
    assert.deepEqual(stepsOf("story"), [
      [sentence("started")],
      [sentence("charged")],
      [sentence("reply_lost"), "failure"],
      [sentence("charged_again"), "charged again"],
      [sentence("receipt_sent")],
      [sentence("completed")],
    ]);
    assert.match($("story").textContent, /1 × Ground Coffee.*\$12\.50/);
    assert.match($("story").textContent, /You paid twice/, "what the customer sees");
    assert.match($("story").textContent, /\$25\.00 instead of \$12\.50/);
    const times = textsOf($("story"), "step-time");
    assert.match(times[0], /\d:02:00/);
    assert.deepEqual(times.slice(1), ["+0.4 s", "worked out from the other steps", "+1.2 s", "+1.6 s", "+2.0 s"]);
    assert.match($("story").textContent, /worked out has no time of its own/, "why it has none is said");
    assert.doesNotMatch($("story").textContent, /concluded|no record holds/i);
    // Another is opened by its button, and its notes stand with it.
    await opens(1);
    assert.equal(focused, $("story-title"));
    assert.deepEqual(sentencesOf("story"), TABLE_8["T4 both"].map(sentence));
    assert.deepEqual(stepsOf("story")[4], [sentence("result_known"), "the fix"]);
    assert.deepEqual(textsOf($("story"), "note"), ["The server's note events_incomplete."]);
    assert.match(listed()[1], /shown below/);
    assert.doesNotMatch(listed()[0], /shown below/);
  },

  async the_milk_of_a_drink_is_shown_on_the_operations_page() {
    const drink = { ...line("ground", 2), name: "Flat White", option_id: "oat", option_name: "oat milk" };
    await sees(ran(1, "both", "none", { lines: [drink] }));
    assert.match(listed()[0], /2 × Flat White with oat milk/);
    assert.match($("story").textContent, /2 × Flat White with oat milk/);
  },

  async a_newer_order_is_opened_unless_the_user_chose_another_and_then_it_is_said() {
    const held = [ran(1, "both", "T4"), ran(2, "none", "T3")];
    await sees(...held);
    const newer = () => ($("show-newer").hidden ? "" : $("newer-order").textContent);
    // What the page opened by itself gives way to an order that is paid now.
    held.push(ran(3, "both", "none"));
    await sees(...held);
    assert.deepEqual(sentencesOf("story"), PLAIN.map(sentence));
    assert.equal(newer(), "");
    // What the user opened stays, and only an order paid since is called a newer one.
    await opens(2);
    assert.equal(newer(), "");
    held.push(ran(4, "none", "T3"));
    await sees(...held);
    assert.deepEqual(sentencesOf("story"), TABLE_8["T4 both"].map(sentence));
    assert.match(newer(), /newer order.*\d:03:51/, "the time the shop gives it");
    $("show-newer").fire("click");
    await settled();
    assert.deepEqual(sentencesOf("story"), TABLE_8["T3 none"].map(sentence));
    assert.equal(newer(), "");
    assert.equal(focused, $("story-title"), "the focus is not lost with the button");
    // From then on the page chooses again.
    held.push(ran(5, "both", "none"));
    await sees(...held);
    assert.deepEqual(sentencesOf("story"), PLAIN.map(sentence));
    // The newest one, chosen by hand, stays too.
    await opens(0);
    held.push(ran(6, "none", "T3"));
    await sees(...held);
    assert.deepEqual(sentencesOf("story"), PLAIN.map(sentence));
    assert.match(newer(), /\d:05:51/);
    await opens(0);
    assert.equal(newer(), "", "it is open now");
    await logsOut();
    assert.equal($("newer-order").textContent, "");
  },

  // The shop names an order by the time it was made (`shop.js`: "Order of ..."). It is confirmed
  // and paid some seconds later, so those times alone would not lead from one page to the other.
  async an_order_has_the_time_that_the_shop_gives_it() {
    await sees(ran(1, "none", "T4"), ran(2, "both", "T4"));
    const made = page.clock("2026-12-26T10:01:51Z");
    const [newest] = listed();
    assert.ok(newest.includes(`${made}, $12.50`), "the shop's list says it so too");
    assert.doesNotMatch(newest, /:02:00/);
    assert.match(all($("orders"), "button")[0].textContent, new RegExp(`the order of ${made}$`));
    for (const id of ["story", "story-on"]) {
      const [about] = textsOf($(id), "story-about");
      assert.ok(about.includes(`Order of ${made}, $12.50, paid at `), about);
    }
    assert.ok($("pair-on").children[0].textContent.startsWith(`${made}, $12.50`));
    // The step keeps the time of what it tells.
    assert.match(textsOf($("story"), "step-time")[0], /:02:00/);
  },

  async an_order_is_called_paid_only_when_it_was_charged() {
    const about = () => textsOf($("story"), "story-about")[0];
    await sees(ran(1, "both", "none", { status: "run_failed", steps: ["started", "failed"] }));
    assert.match(about(), /confirmed at \d+:01:00/);
    assert.doesNotMatch(about(), /paid/);
    for (const [number, status] of [[2, "started"], [3, "interrupted"]]) {
      const more = { ...RUNNING, status };
      await sees(ran(number, "both", "none", { ...more, steps: ["started"] }));
      assert.match(about(), /confirmed at/);
      assert.doesNotMatch(about(), /paid/);
      await sees(ran(number, "both", "none", { ...more, steps: ["started", "charged"] }));
      assert.match(about(), /paid at/);
    }
    // Before its steps are read, nothing is known of a charge.
    runs(ran(4, "both", "none"), ran(5, "both", "none"));
    later(timelineOf("o4"));
    await settled();
    assert.match(about(), /paid at \d+:05:00/);
    await opens(1);
    assert.match($("story").textContent, /being read/);
    assert.doesNotMatch(about(), /paid/);
  },

  async a_failure_is_called_chosen_and_not_said_to_have_happened() {
    await sees(ran(1, "both", "T4", { notes: [note("failure_not_seen")], steps: PLAIN }));
    assert.match(listed()[0], /Failure chosen: the agent crashes/);
    assert.match($("story").textContent, /Failure chosen: the agent crashes/);
    assert.match($("pair-missing").textContent, /failure chosen/);
  },

  async steps_read_while_the_agent_host_was_away_are_read_again_by_themselves() {
    await sees(ran(1, "both", "T4", { notes: [note("events_unavailable")], steps: PLAIN }));
    assert.equal(textsOf($("story"), "note").length, 1);
    runs(ran(1, "both", "T4"));
    await settled();
    assert.deepEqual(sentencesOf("story"), TABLE_8["T4 both"].map(sentence));
    assert.equal(textsOf($("story"), "note").length, 0);
    const reads = asked(timelineOf("o1")).length;
    await settled();
    assert.equal(asked(timelineOf("o1")).length, reads, "they are whole now");
  },

  async the_steps_stay_up_to_date_while_the_order_runs() {
    const said = [];
    const looks = (steps, more) => {
      runs(ran(1, "none", "T4", { ...RUNNING, steps, ...more }));
    };
    looks(["started"]);
    await settled();
    assert.deepEqual(sentencesOf("story"), [sentence("started")]);
    assert.match($("story").textContent, /Paying/);
    assert.match($("reading").textContent, /not ended/);
    looks(["started", "charged", "crashed"]);
    await settled();
    assert.equal(stepsOf("story").length, 3);
    said.push($("story-status").textContent);
    assert.ok(said[0].includes(sentence("crashed")), "the latest step is read out");
    assert.equal(why("story"), "", "nothing is concluded before the end");
    replies[timelineOf("o1")] = LOST;
    await settled();
    assert.equal(stepsOf("story").length, 3, "what was read stays");
    assert.match($("reading").textContent, /cannot be reached/);
    runs(ran(1, "none", "T4"));
    await settled();
    assert.equal(stepsOf("story").length, 7);
    assert.match($("story").textContent, /You paid twice/);
    assert.match($("story-status").textContent, /charged/);
    const reads = asked(timelineOf("o1")).length;
    await settled();
    assert.equal(asked(timelineOf("o1")).length, reads, "an ended order's steps are not read again");
  },

  async reading_ends_and_a_button_reads_again() {
    await sees(ran(1, "both", "none", { status: "interrupted", notes: [note("run_not_ended")], steps: ["started"] }));
    for (let times = 0; times < 40; times += 1) {
      await settled();
    }
    const reads = sent.length;
    await settled();
    assert.equal(sent.length, reads, "it is read for ever");
    assert.match($("reading").textContent, /stopped reading/);
    assert.match($("reading").textContent, /not ended/);
    runs(ran(1, "both", "none"));
    await settled();
    assert.equal(sent.length, reads);
    $("read-again").fire("click");
    await settled();
    assert.equal(stepsOf("story").length, 4);
    assert.doesNotMatch($("reading").textContent, /stopped/);
    // Coming back to the page from the shop's reads it too.
    for (let times = 0; times < 40; times += 1) {
      await settled();
    }
    assert.match($("reading").textContent, /stopped reading/);
    runs(ran(1, "both", "none"), ran(2, "both", "none"));
    browser.listeners.visibilitychange();
    await settled();
    assert.equal(listed().length, 2);
  },

  async the_end_of_the_reading_says_why_it_ended() {
    const waitsLong = async () => {
      for (let times = 0; times < 40; times += 1) {
        await settled();
      }
    };
    const reading = () => $("reading").textContent;
    await sees(ran(1, "both", "none"));
    assert.match(reading(), /every 2 seconds/);
    await waitsLong();
    assert.match(reading(), /stopped reading.*nothing has changed/);
    // Nothing is known of what has changed when no reading was answered.
    replies[COMPARISON] = LOST;
    $("read-again").fire("click");
    await waitsLong();
    assert.match(reading(), /stopped reading.*could not be reached/);
    assert.doesNotMatch(reading(), /nothing has changed|keeps trying/);
    // A refusal that leaves the session ends the reading too.
    runs(ran(1, "both", "none"));
    $("read-again").fire("click");
    await settled();
    assert.match(reading(), /every 2 seconds/);
    replies[COMPARISON] = [421, { error: "bad_host" }];
    await settled();
    assert.equal($("signed-in").hidden, false);
    assert.equal($("message").hidden, false);
    const reads = sent.length;
    await settled();
    assert.equal(sent.length, reads);
    assert.match(reading(), /stopped reading/);
    assert.doesNotMatch(reading(), /every 2 seconds/);
  },

  async a_reading_that_finds_nothing_new_writes_nothing() {
    await sees(ran(1, "none", "T4"), ran(2, "both", "T4"));
    const ids = ["next-order", "compared-text", "story-status", "difference", "reading"];
    const nodes = () => [$("orders").children[0], $("story").children[0], $("story-off").children[0], $("pair-off").children[0]];
    const [writes, held] = [ids.map((id) => $(id).writes), nodes()];
    const reads = asked(COMPARISON).length;
    await settled();
    assert.ok(asked(COMPARISON).length > reads);
    assert.deepEqual(ids.map((id) => $(id).writes), writes);
    assert.ok(nodes().every((each, at) => each && each === held[at]), "the focus in it is kept");
  },

  // --- two orders side by side ---------------------------------------------------------------------------

  async two_orders_with_the_same_failure_stand_side_by_side_with_the_first_difference_marked() {
    for (const [number, fault, step, off, on] of [
      [1, "T4", 5, "charged_again", "result_known"],
      [4, "T3", 4, "charged_again", "payment_found"],
    ]) {
      await sees(ran(number, "none", fault), ran(number + 1, "both", fault), ran(number + 2, "both", "none"));
      assert.equal($("pair").hidden, false);
      assert.equal($("pair-missing").hidden, true);
      assert.deepEqual(sentencesOf("story-off"), TABLE_8[`${fault} none`].map(sentence));
      assert.deepEqual(sentencesOf("story-on"), TABLE_8[`${fault} both`].map(sentence));
      for (const [id, name] of [["story-off", off], ["story-on", on]]) {
        const marked = stepsOf(id).map((each) => each.includes("first difference"));
        assert.deepEqual(marked.filter(Boolean), [true], id);
        assert.equal(marked.indexOf(true), step - 1);
        assert.equal(sentencesOf(id)[step - 1], sentence(name));
      }
      const words = $("difference").textContent;
      assert.match(words, new RegExp(`differ first at step ${step}`));
      assert.ok(words.includes(sentence(off)) && words.includes(sentence(on)), "it is said in words too");
      assert.match($("story-off").textContent, /You paid twice/);
      assert.match($("story-on").textContent, /Paid/);
    }
  },

  async the_first_difference_is_told_of_two_ended_orders_only() {
    const { firstDifference } = page;
    const told = (steps, status = "run_complete") => ({ status, steps: steps.map((step) => ({ step, text: sentence(step) })) });
    const off = told(TABLE_8["T4 none"]);
    const on = told(TABLE_8["T4 both"]);
    assert.equal(firstDifference(off, on), 4);
    assert.equal(firstDifference(on, off), 4);
    assert.equal(firstDifference(on, told(TABLE_8["T4 both"])), -1, "equal");
    assert.equal(firstDifference(told([]), told([])), -1);
    assert.equal(firstDifference(told(["started", "charged"]), told(["started", "charged", "completed"])), 2, "one is shorter");
    assert.equal(firstDifference(told(["started", "charged", "completed"]), told(["started", "charged"])), 2);
    assert.equal(firstDifference(told(["failed", "charged"]), told(["started", "charged"])), 0, "at the first step");
    assert.equal(firstDifference(told([]), told(["started"])), 0);
    // One step may have two sentences: a crash that nobody chose is another one.
    const stopped = told(["started", "charged", "crashed"]);
    stopped.steps[2].text = "Another sentence.";
    assert.equal(firstDifference(stopped, told(["started", "charged", "crashed"])), 2);
    // While one still runs, the steps it lacks may come, and others before those it has.
    for (const status of ["started", "interrupted"]) {
      assert.equal(firstDifference(told(["started", "charged"], status), on), null);
      assert.equal(firstDifference(off, told(["started", "failed"], status)), null);
    }
  },

  async a_difference_is_not_marked_while_one_of_the_two_still_runs() {
    await sees(ran(1, "none", "T4"), ran(2, "both", "T4", { ...RUNNING, steps: ["started", "charged", "crashed"] }));
    assert.equal(stepsOf("story-on").length, 3);
    assert.equal(within($("pair"), "first").length + within($("story-off"), "first").length, 0);
    assert.match($("difference").textContent, /once both orders have ended/);
    await sees(ran(1, "none", "T4"), ran(2, "both", "T4"));
    assert.match($("difference").textContent, /step 5/);
  },

  async two_orders_are_compared_only_when_both_records_are_whole() {
    const marks = () => ["story-off", "story-on"].flatMap((id) => within($(id), "first")).length;
    const words = () => $("difference").textContent;
    let number = 0;
    const compares = async (off, on) => {
      number += 2;
      await sees(ran(number, "none", ...off), ran(number + 1, "both", ...on));
      assert.equal($("pair-off").value, `o${number}`);
    };
    for (const code of ["events_unavailable", "events_incomplete", "intent_unavailable"]) {
      const partial = ["T4", { notes: [note(code)], steps: PLAIN }];
      // The steps that could be read are the same, or differ only for want of the others.
      for (const [off, on, side] of [
        [partial, partial, /both orders/],
        [["T4", { steps: PLAIN }], partial, /order with the fix on/],
        [["T4"], partial, /order with the fix on/],
        [partial, ["T4"], /order with the fix off/],
      ]) {
        await compares(off, on);
        assert.match(words(), side);
        assert.match(words(), /incomplete.*cannot be compared/);
        assert.doesNotMatch(words(), /same steps|differ first/);
        assert.equal(marks(), 0);
      }
      // The end of the other order would not make the comparison possible.
      await compares(partial, ["T4", { ...RUNNING, steps: ["started"] }]);
      assert.match(words(), /incomplete/);
      assert.doesNotMatch(words(), /once both/);
    }
    // The pair of the review: the user sets an order without a failure beside a crash.
    const unread = { notes: [note("events_unavailable")], steps: PLAIN };
    await sees(ran(30, "none", "T4"), ran(31, "both", "T4", unread), ran(32, "none", "none", unread));
    $("pair-off").value = "o32";
    $("pair-off").fire("change");
    await settled();
    assert.match(words(), /different failures were chosen.*incomplete/);
    assert.doesNotMatch(words(), /same steps/);
    // A failure that did not happen leaves no gap: then equal steps are equal.
    const calm = ["T4", { notes: [note("failure_not_seen")], steps: PLAIN }];
    number = 40;
    $("show-newer-pair").fire("click");
    await compares(calm, calm);
    assert.match(words(), /went through the same steps/);
  },

  async what_is_missing_for_a_pair_is_said_with_how_to_make_it() {
    const missing = () => {
      assert.equal($("pair").hidden, true);
      assert.equal($("pair-missing").hidden, false);
      return $("pair-missing").textContent;
    };
    assert.match(missing(), /two orders.*same failure.*fix off.*fix on/i);
    assert.match(missing(), /“Fix off”.*“The agent crashes just after the payment”.*pay an order in the shop/);
    await sees(ran(1, "none", "none"), ran(2, "both", "none"));
    assert.match(missing(), /“Fix off”/, "orders without a failure show no difference");
    await sees(ran(1, "none", "T3"));
    assert.match(missing(), /order with the fix off.*payment's reply is lost/);
    assert.match(missing(), /choose “Fix on” and “The payment's reply is lost”/);
    await sees(ran(1, "none", "T3"), ran(2, "both", "T4"));
    assert.match(missing(), /order with the fix on.*crashes just after the payment/);
    assert.match(missing(), /choose “Fix off” and “The agent crashes just after the payment”/);
  },

  async the_latest_pair_is_shown_until_others_are_chosen() {
    const held = [ran(1, "none", "T4"), ran(2, "both", "T4"), ran(3, "none", "T3"), ran(4, "both", "T3"), ran(5, "none", "T4")];
    await sees(...held);
    // The T4 pair is the latest one: its order without the fix was paid last.
    assert.deepEqual([$("pair-off").value, $("pair-on").value], ["o5", "o2"]);
    assert.deepEqual(options("pair-off"), ["o5", "o3", "o1"]);
    assert.deepEqual(options("pair-on"), ["o4", "o2"]);
    assert.match($("pair-off").children[1].textContent, /\$12\.50.*reply is lost/);
    $("pair-off").value = "o3";
    $("pair-off").fire("change");
    await settled();
    assert.deepEqual(sentencesOf("story-off"), TABLE_8["T3 none"].map(sentence));
    assert.match($("difference").textContent, /different failures/);
    $("pair-on").value = "o4";
    $("pair-on").fire("change");
    await settled();
    assert.deepEqual(sentencesOf("story-on"), TABLE_8["T3 both"].map(sentence));
    assert.doesNotMatch($("difference").textContent, /different failures/);
    assert.deepEqual([$("pair-off").value, $("pair-on").value], ["o3", "o4"], "a later reading keeps it");
  },

  async a_pair_chosen_by_hand_stays_and_a_newer_one_is_said() {
    const pair = () => [$("pair-off").value, $("pair-on").value];
    const newer = () => ($("show-newer-pair").hidden ? "" : $("newer-pair").textContent);
    const held = [ran(1, "none", "T4"), ran(2, "both", "T4"), ran(3, "none", "T3"), ran(4, "both", "T3")];
    await sees(...held);
    assert.deepEqual(pair(), ["o3", "o4"]);
    $("pair-off").value = "o1";
    $("pair-off").fire("change");
    await settled();
    assert.equal(newer(), "", "nothing was paid since");
    // An order that makes no newer pair is not one to compare.
    held.push(ran(5, "both", "none"));
    await sees(...held);
    assert.deepEqual(pair(), ["o1", "o4"]);
    assert.equal(newer(), "");
    assert.deepEqual(sentencesOf("story"), PLAIN.map(sentence), "the opened order was the page's choice");
    held.push(ran(6, "both", "T4"));
    await sees(...held);
    assert.deepEqual(pair(), ["o1", "o4"]);
    assert.match(newer(), /newer order/);
    $("show-newer-pair").fire("click");
    await settled();
    assert.deepEqual(pair(), ["o1", "o6"]);
    assert.deepEqual(sentencesOf("story-on"), TABLE_8["T4 both"].map(sentence));
    assert.equal(newer(), "");
    assert.equal(focused, $("pair-title"));
    held.push(ran(7, "none", "T4"));
    await sees(...held);
    assert.deepEqual(pair(), ["o7", "o6"], "the page chooses again");
    $("pair-on").value = "o4";
    $("pair-on").fire("change");
    held.push(ran(8, "both", "T4"));
    await sees(...held);
    assert.notEqual(newer(), "");
    await logsOut();
    assert.equal(newer(), "");
    assert.equal($("newer-pair").textContent, "");
  },

  // --- why the customer paid once or twice -------------------------------------------------------------------

  async what_went_wrong_and_what_the_customer_paid_is_said_in_one_sentence() {
    for (const [number, fault, failure] of [
      [1, "T4", /^The agent crashed just after the payment and was started again/],
      [3, "T3", /^The payment's reply was lost/],
    ]) {
      await sees(ran(number, "none", fault), ran(number + 1, "both", fault));
      for (const id of ["story", "story-on"]) {
        assert.match(why(id), failure);
        assert.match(why(id), /fix was on.*still charged once: \$12\.50\.$/);
      }
      assert.match(why("story-off"), failure);
      assert.match(why("story-off"), /fix was off.*\$25\.00 instead of \$12\.50\.$/);
      for (const id of ["story-on", "story-off"]) {
        assert.equal(why(id).replace(/\$\d+\.\d\d/g, "").match(/\./g).length, 1, "one sentence");
      }
    }
  },

  async why_is_not_said_when_the_records_do_not_prove_it() {
    const without = (fault, fix, ...steps) => TABLE_8[`${fault} ${fix}`].filter((step) => !steps.includes(step));
    let number = 0;
    for (const [fix, fault, more] of [
      ["both", "none", {}],
      ["both", "T4", { notes: [note("failure_not_seen")], steps: PLAIN }],
      ["both", "T4", { notes: [note("events_unavailable")] }],
      ["both", "T4", { notes: [note("intent_unavailable")] }],
      ["both", "T4", { steps: without("T4", "both", "result_known") }],
      ["both", "T4", { restarts: 0 }],
      ["both", "T4", { restarts: null }],
      ["both", "T4", { restarts: 2 }],
      ["both", "T4", { steps: TABLE_8["T4 none"] }],
      ["none", "T4", { steps: without("T4", "none", "charged_again") }],
      ["none", "T4", { ...RUNNING }],
      ["both", "T3", { steps: without("T3", "both", "payment_found") }],
      ["both", "T3", { restarts: 1 }],
      ["none", "T3", { steps: PLAIN, notes: [note("failure_not_seen")] }],
      ["none", "T3", { steps: [...TABLE_8["T3 none"], "crashed"] }],
    ]) {
      number += 1;
      await sees(ran(number, fix, fault, more));
      assert.equal(stepsOf("story").length, (more.steps || TABLE_8[`${fault} ${fix}`]).length);
      assert.equal(why("story"), "", `${fault} ${fix} ${JSON.stringify(more)}`);
    }
  },

  // --- whose page it is ------------------------------------------------------------------------------------

  async nothing_of_a_user_is_left_on_the_operations_page_for_the_next() {
    settings = { fix: "none", next_fault: "T4" };
    await sees(ran(1, "none", "T4"), ran(2, "both", "T4"));
    assert.ok(stepsOf("story-on").length > 0);
    await logsOut();
    // The next user's page cannot be read.
    for (const name of [SETTINGS, COMPARISON, LIST]) {
      replies[name] = DOWN;
    }
    await logsIn("bob");
    for (const id of ["orders", "story", "story-off", "story-on", "pair-off", "pair-on"]) {
      assert.equal($(id).children.length, 0, id);
      assert.equal($(id).textContent, "", id);
    }
    for (const id of ["compared", "pair", "pair-missing", "orders-none"]) {
      assert.equal($(id).hidden, true, id);
    }
    for (const id of ["compared-text", "difference", "story-status", "pair-missing", "sum-orders", "sum-charges", "sum-expected", "sum-charged"]) {
      assert.equal($(id).textContent, "", id);
    }
    assert.deepEqual(chosen(), []);
    assert.match($("reading").textContent, /cannot be reached/);
  },

  async a_late_timeline_is_not_shown_to_the_next_user_or_for_another_order() {
    runs(ran(1, "none", "T4"), ran(2, "both", "none"));
    await settled();
    const first = later(timelineOf("o1"));
    await opens(1);
    assert.deepEqual(stepsOf("story"), [], "the steps of o2 stand for o1");
    await opens(0);
    first.answer([200, ran(1, "none", "T4").told]);
    await settled();
    assert.deepEqual(sentencesOf("story"), PLAIN.map(sentence));
    const again = later(timelineOf("o1"));
    await opens(1);
    await logsOut();
    runs();
    await logsIn("bob");
    again.answer([200, ran(1, "none", "T4").told]);
    await settled();
    assert.deepEqual(stepsOf("story"), []);
    assert.equal(listed().length, 0);
    assert.equal($("message").hidden, true);
  },

  async every_value_on_the_operations_page_is_shown_as_text() {
    const odd = { product_id: "dark", name: MARKUP, price_cents: 1250, quantity: 1, line_cents: 1250 };
    const held = [ran(1, "none", "T4", { lines: [odd] }), ran(2, "both", "T4", { lines: [odd] })];
    for (const { told: answer } of held) {
      answer.steps[4].text = MARKUP;
      answer.notes = [{ code: "events_incomplete", text: MARKUP }];
    }
    await sees(...held);
    for (const id of ["story", "story-off", "story-on"]) {
      assert.equal(stepsOf(id)[4][0], MARKUP);
      assert.deepEqual(textsOf($(id), "note"), [MARKUP]);
    }
    assert.ok(listed()[0].includes(MARKUP));
  },

  // --- what the next order meets ----------------------------------------------------------------------------

  async what_the_next_order_will_meet_is_said_in_words() {
    assert.deepEqual(chosen(), ["fix-both", "fault-none"]);
    assert.match(nextOrder(), /next order you pay.*fix is on.*no failure is chosen/i);
    picks("fix-none");
    await settled();
    assert.deepEqual(asked(CHOOSE).at(-1).body, { fix: "none" }, "the failure is not sent, so it cannot come back");
    assert.equal(asked(CHOOSE).at(-1).headers["X-EOA-CSRF"], "c5rf");
    assert.match(nextOrder(), /fix is off/);
    picks("fault-crash");
    await settled();
    assert.deepEqual(asked(CHOOSE).at(-1).body, { next_fault: "T4" });
    assert.deepEqual(chosen(), ["fix-none", "fault-crash"]);
    // The failure is for one order, and the fix stays.
    assert.match(nextOrder(), /next order you pay.*fix is off.*crashes just after the payment.*orders after it.*fix stays off.*no failure/i);
    picks("fault-reply");
    await settled();
    assert.deepEqual(asked(CHOOSE).at(-1).body, { next_fault: "T3" });
    assert.match(nextOrder(), /reply is lost/);
  },

  async a_failure_that_an_order_used_up_is_not_shown_as_chosen_any_more() {
    picks("fault-crash");
    await settled();
    settings = { fix: "both", next_fault: "none" }; // an order was paid in the shop
    await settled();
    assert.deepEqual(chosen(), ["fix-both", "fault-none"]);
    assert.doesNotMatch(nextOrder(), /crash/);
  },

  async a_choice_is_shown_as_chosen_only_once_the_server_has_confirmed_it() {
    const answer = later(CHOOSE);
    picks("fix-none");
    assert.deepEqual(chosen(), ["fix-both", "fault-none"]);
    assert.equal($("saving").hidden, false);
    await settled();
    assert.deepEqual(chosen(), ["fix-both", "fault-none"]);
    assert.match(nextOrder(), /fix is on/);
    // What the server answers is shown, whatever was asked for.
    settings = { fix: "none", next_fault: "T3" };
    answer.answer(givesSettings());
    await settled();
    assert.deepEqual(chosen(), ["fix-none", "fault-reply"]);
    assert.equal($("saving").hidden, true);
  },

  async a_choice_made_while_another_is_on_its_way_is_sent_after_it() {
    const answer = later(CHOOSE);
    picks("fix-none");
    picks("fault-crash");
    picks("fault-reply");
    await settled();
    assert.equal(asked(CHOOSE).length, 1);
    replies[CHOOSE] = changesSettings;
    answer.answer(changesSettings({ fix: "none" }));
    await settled();
    assert.deepEqual(asked(CHOOSE).map(({ body }) => body), [{ fix: "none" }, { next_fault: "T3" }]);
    assert.deepEqual(chosen(), ["fix-none", "fault-reply"]);
  },

  async each_choice_is_sent_alone_and_one_taken_back_is_sent_too() {
    const answer = later(CHOOSE);
    picks("fix-none");
    await settled();
    // What the server has is still marked, so the browser reports no change here.
    assert.deepEqual(chosen(), ["fix-both", "fault-none"]);
    picks("fault-crash");
    picks("fix-both");
    replies[CHOOSE] = changesSettings;
    answer.answer(changesSettings({ fix: "none" }));
    await settled();
    assert.deepEqual(stored(), [{ fix: "none" }, { next_fault: "T4" }, { fix: "both" }]);
    assert.deepEqual(chosen(), ["fix-both", "fault-crash"]);
    assert.equal($("saving").hidden, true);
  },

  async a_double_click_on_a_choice_sends_it_once() {
    const answer = later(CHOOSE);
    picks("fault-crash");
    picks("fault-crash");
    await settled();
    replies[CHOOSE] = changesSettings;
    answer.answer(changesSettings({ next_fault: "T4" }));
    await settled();
    assert.deepEqual(stored(), [{ next_fault: "T4" }]);
    // Once it was answered it can be chosen again: an order may have used it up meanwhile.
    picks("fault-crash");
    await settled();
    assert.equal(stored().length, 2);
    // So it can after a refusal, also while the page still reads what is stored.
    replies[CHOOSE] = LOST;
    const reading = later(SETTINGS);
    picks("fix-none");
    await settled();
    replies[CHOOSE] = changesSettings;
    picks("fix-none");
    await settled();
    replies[SETTINGS] = givesSettings;
    reading.answer(givesSettings());
    await settled();
    assert.deepEqual(stored().slice(2), [{ fix: "none" }, { fix: "none" }]);
    assert.deepEqual(chosen(), ["fix-none", "fault-crash"]);
  },

  async a_choice_made_while_the_settings_are_read_after_a_lost_answer_is_sent_by_itself() {
    const reading = later(SETTINGS);
    replies[CHOOSE] = LOST;
    picks("fix-none");
    await settled();
    const [marked, words] = [chosen(), nextOrder()];
    replies[CHOOSE] = changesSettings;
    picks("fault-crash");
    await settled();
    replies[SETTINGS] = givesSettings;
    reading.answer([200, { fix: "both", next_fault: "none" }]);
    await settled();
    assert.deepEqual(stored(), [{ fix: "none" }, { next_fault: "T4" }]);
    assert.deepEqual(chosen(), ["fix-both", "fault-crash"], "what the server has");
    settings.next_fault = "none"; // an order was paid
    await settled();
    picks("fix-none");
    await settled();
    assert.deepEqual(stored().at(-1), { fix: "none" }, "no earlier choice goes with it");
    assert.deepEqual(chosen(), ["fix-none", "fault-none"]);
    assert.deepEqual(marked, [], "until it was read, what is stored was not known");
    assert.match(words, /not known/);
  },

  async a_choice_that_waited_behind_one_that_failed_is_given_up_and_named() {
    for (const [reply, said] of [
      [LOST, /“Fix off” was not answered/],
      [DOWN, /“Fix off” was not answered/],
      [[422, { error: "consent_required" }], /text.*has changed/],
    ]) {
      const before = stored().length;
      const answer = later(CHOOSE);
      picks("fix-none");
      picks("fault-crash");
      await settled();
      replies[CHOOSE] = changesSettings;
      answer.answer(reply);
      await settled();
      assert.deepEqual(stored().slice(before), [{ fix: "none" }]);
      assert.match($("message").textContent, said);
      assert.match($("message").textContent, /“The agent crashes just after the payment” was not sent/);
      assert.equal($("saving").hidden, true);
      assert.deepEqual(chosen(), ["fix-both", "fault-none"]);
      picks("fix-both");
      await settled();
      assert.deepEqual(stored().slice(before + 1), [{ fix: "both" }], "it does not go out later");
      assert.equal($("message").hidden, true);
    }
    // The session has changed in another tab. While it is read again, another choice is made.
    const before = stored().length;
    replies[CHOOSE] = [403, { error: "forgery_check_failed" }];
    const session = later("GET /api/session");
    picks("fix-none");
    await settled();
    picks("fault-none");
    picks("fault-reply");
    await settled();
    const known = [200, { username: "alice", csrf: "a new one", expires_at: EXPIRES }];
    replies["GET /api/session"] = known;
    replies[CHOOSE] = changesSettings;
    session.answer(known);
    await settled();
    assert.deepEqual(stored().slice(before), [{ fix: "none" }]);
    assert.match($("message").textContent, /session changed in another tab.*“The payment's reply is lost” was not sent/);
    picks("fault-crash");
    await settled();
    assert.deepEqual(stored().slice(before + 1), [{ next_fault: "T4" }]);
    assert.equal(asked(CHOOSE).at(-1).headers["X-EOA-CSRF"], "a new one");
  },

  async an_older_reading_does_not_undo_a_choice() {
    const old = later(SETTINGS);
    await settled();
    const { answer } = old;
    // The first choice is stored, and the second is on its way, when the reading is answered.
    const second = {};
    replies[CHOOSE] = (body) => (body.fix ? changesSettings(body) : new Promise((done) => { second.answer = done; }));
    picks("fix-none");
    picks("fault-crash");
    await settled();
    assert.deepEqual(chosen(), ["fix-none", "fault-none"]);
    const shown = [];
    replies[SETTINGS] = () => {
      shown.push(chosen()[0]);
      return givesSettings();
    };
    answer([200, { fix: "both", next_fault: "none" }]);
    await settled();
    assert.ok(shown.length > 0);
    assert.ok(!shown.includes("fix-both"), "the reading was asked for before the choice was stored");
    second.answer(changesSettings({ next_fault: "T4" }));
    await settled();
    assert.deepEqual(chosen(), ["fix-none", "fault-crash"]);
    assert.ok(!shown.includes("fix-both"));
  },

  async a_refused_choice_is_said_and_the_stored_one_stays() {
    replies[CHOOSE] = [422, { error: "consent_required" }];
    picks("fix-none");
    await settled();
    assert.deepEqual(chosen(), ["fix-both", "fault-none"]);
    assert.equal($("message").hidden, false);
    assert.match($("message").textContent, /text.*has changed/);
    assert.match($("message").textContent, /in the shop/, "the account is deleted there");
    // The page can be used again.
    replies[CHOOSE] = changesSettings;
    picks("fix-none");
    await settled();
    assert.deepEqual(chosen(), ["fix-none", "fault-none"]);
    assert.equal($("message").hidden, true);
  },

  async a_choice_without_an_answer_is_said_and_what_is_stored_is_read_again() {
    // It was stored, and only the answer was lost.
    replies[CHOOSE] = (body) => {
      changesSettings(body);
      return LOST;
    };
    picks("fix-none");
    await settled();
    assert.deepEqual(chosen(), ["fix-none", "fault-none"]);
    assert.match($("message").textContent, /not answered/);
    // Neither the choice nor the settings can be read: nothing is shown as chosen.
    replies[CHOOSE] = DOWN;
    replies[SETTINGS] = DOWN;
    picks("fault-crash");
    await settled();
    assert.deepEqual(chosen(), []);
    assert.match(nextOrder(), /not known/);
    replies[SETTINGS] = givesSettings;
    await settled();
    assert.deepEqual(chosen(), ["fix-none", "fault-none"], "it is read as soon as it can be");
  },

  async without_a_session_the_operations_page_leads_to_the_login() {
    assert.equal($("signed-out").hidden, false);
    assert.equal($("signed-in").hidden, true);
    assert.equal($("who").hidden, true);
    assert.deepEqual(chosen(), []);
    assert.equal(sent.filter(({ name }) => name.includes("/api/operations/")).length, 0);
    await logsIn("alice");
    assert.equal($("signed-in").hidden, false);
    assert.equal($("signed-out").hidden, true);
    assert.deepEqual(chosen(), ["fix-both", "fault-none"]);
  },

  async an_expired_session_leads_from_the_operations_page_to_the_login() {
    settings = { fix: "none", next_fault: "T4" };
    await settled();
    assert.deepEqual(chosen(), ["fix-none", "fault-crash"]);
    for (const name of ["GET /api/session", SETTINGS, COMPARISON, LIST]) {
      replies[name] = UNKNOWN_SESSION;
    }
    await settled();
    assert.equal($("signed-in").hidden, true);
    assert.equal($("signed-out").hidden, false);
    assert.match($("message").textContent, /session has ended/);
    assert.deepEqual(chosen(), []);
    assert.equal(nextOrder(), "");
    const reads = sent.length;
    await settled();
    assert.equal(sent.length, reads, "nothing is read without a session");
  },

  async a_late_choice_changes_nothing_for_the_next_user() {
    for (const late of [[200, { fix: "none", next_fault: "T4" }], LOST, [422, { error: "invalid_fix" }]]) {
      await logsIn("alice");
      const answer = later(CHOOSE);
      picks("fix-none");
      await settled();
      await logsOut();
      assert.deepEqual(chosen(), []);
      await logsIn("bob");
      answer.answer(late);
      await settled();
      assert.deepEqual(chosen(), ["fix-both", "fault-none"]);
      assert.equal($("message").hidden, true, $("message").textContent);
      assert.equal($("saving").hidden, true);
      replies[CHOOSE] = changesSettings;
      picks("fault-reply");
      await settled();
      assert.deepEqual(chosen(), ["fix-both", "fault-reply"], "bob's own choice");
      settings = { fix: "both", next_fault: "none" };
      await logsOut();
    }
  },

  async an_earlier_user_s_choices_send_nothing_beside_the_next_user_s() {
    // Alice's choice is refused, and the session is still being read when she logs out.
    await logsIn("alice");
    replies[CHOOSE] = [403, { error: "forgery_check_failed" }];
    const session = later("GET /api/session");
    picks("fix-none");
    await settled();
    await logsOut();
    await logsIn("bob");
    const before = stored().length;
    const first = later(CHOOSE);
    picks("fix-none");
    picks("fault-reply");
    await settled();
    const { answer } = first;
    session.answer([200, { username: "alice", csrf: "c5rf of alice", expires_at: EXPIRES }]);
    await settled();
    assert.deepEqual(stored().slice(before), [{ fix: "none" }], "bob's second choice waits for his first");
    replies[CHOOSE] = changesSettings;
    answer(changesSettings({ fix: "none" }));
    await settled();
    assert.deepEqual(stored().slice(before), [{ fix: "none" }, { next_fault: "T3" }]);
    assert.deepEqual(chosen(), ["fix-none", "fault-reply"]);
    assert.equal($("who-name").textContent, "bob");
  },

  async another_tab_s_user_is_not_shown_under_the_old_name_on_the_operations_page() {
    await logsIn("alice");
    const seen = [];
    const looks = () => seen.push([$("who-name").textContent, chosen().includes("fix-none")]);
    replies["GET /api/session"] = () => {
      looks();
      return [200, { username: "bob", csrf: "c5rf of bob", expires_at: EXPIRES }];
    };
    settings = { fix: "none", next_fault: "none" }; // bob's
    await settled();
    looks();
    assert.ok(seen.length > 1);
    assert.deepEqual(seen.filter(([name, his]) => name === "alice" && his), []);
    assert.deepEqual(seen.at(-1), ["bob", true]);
    assert.match($("message").textContent, /another tab/);
  },
};

function waits(work, ms) {
  setImmediate(() => (ms > 500 ? waits(work, ms - 500) : work()));
}

const PAGES = [["shop.js", SCENARIOS], ["operations.js", OPERATIONS]];

async function main() {
  const [script, scenarios] = PAGES.find(([, each]) => scenario in each);
  if (BEFORE[scenario]) {
    BEFORE[scenario]();
  }
  const context = vm.createContext({
    document: browser,
    window: { scrollTo: (...to) => scrolled.push(to) },
    fetch,
    performance: { now: () => clockMs },
    // Every wait of the page is over soon, a longer one after a shorter one.
    setTimeout: waits,
  });
  for (const name of ["app.js", script]) {
    vm.runInContext(fs.readFileSync(path.join(folder, name), "utf8"), context, { filename: name });
  }
  page = context;
  await settled();
  assert.equal($("signed-in").hidden, replies["GET /api/session"][0] === 401);
  await scenarios[scenario]();
  await settled();
}

if (scenario === "--list") {
  console.log(JSON.stringify(PAGES.map(([, each]) => Object.keys(each))));
} else {
  // The page goes on reading a payment that has not ended, so a scenario's end is the end.
  main().then(() => process.exit(0), (error) => {
    console.error(error);
    process.exit(1);
  });
}
