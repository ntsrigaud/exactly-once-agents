"use strict";

// Runs the scripts of one page of src/eoa/app/static/, those that the page names and in its order,
// in Node.js, on a small stand-in for the browser's document and for the server,
// and checks one scenario. The stand-in server answers as ADR 0013, Section 5, says.
// test_app_page_script.py starts it: node page_harness.js <static/> <elements.json> <scenario>.
// elements.json is the page's own elements with an id, as [{id, tag, attrs, within}], where `within`
// is the id of the element around it, or "". The scenarios are in
// page/, a file for each part of the shop's page and one for the operations page: PARTS says which
// page a file is about. What more than one of them needs is here.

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
    this.within = null; // what the page's file has around it; `parent` is where a script has put it
    this.text = "";
    this.writes = 0; // how often its text was written: a live region is read out each time
    this.said = []; // every text it was given, but the empty one
    this.listeners = {};
    this.first = {}; // those that hear of it before what is in the element does (`capture`)
    this.watchers = []; // what a MutationObserver does once the text was written
    if (tag === "template") {
      this.content = { cloneNode: () => new Element("svg") }; // a drawing: its look is for a person
    }
  }
  // A dialog. As in a browser, closing it gives the focus back to what had it before, also with the
  // Escape key, and the page hears of it a little later.
  showModal() {
    assert.equal(this.open, false, "a browser refuses to open an open dialog");
    this.open = true;
    this.back = focused;
  }
  close() {
    if (this.open) {
      this.open = false;
      focused = this.back;
      setImmediate(() => this.listeners.close && this.fire("close"));
    }
  }
  get parentNode() {
    return this.parent;
  }
  // As in a browser: nothing stands between the texts of two elements that is not in one of them.
  get textContent() {
    return this.children.length ? this.children.map((each) => each.textContent).join("") : this.text;
  }
  set textContent(value) {
    this.children = [];
    this.text = String(value).replaceAll("\u00a0", " "); // which space it is, is a matter of looks
    this.writes += 1;
    this.watchers.forEach((work) => queueMicrotask(work));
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
      if (each.parent) {
        each.remove(); // an element is at one place
      }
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
  addEventListener(kind, listener, { capture = false } = {}) {
    (capture ? this.first : this.listeners)[kind] = listener;
  }
  focus({ preventScroll = false } = {}) {
    focused = this;
    mayScroll = !preventScroll;
  }
  // The page was moved to it, or not when it was there: each such call is in `brought`.
  scrollIntoView(how = {}) {
    brought.push([this, how.block || "start"]);
  }
  // Whether it shows the ring of the keyboard.
  matches(selector) {
    assert.equal(selector, ":focus-visible");
    return this === focused && keyed;
  }
  // Where it stands in a window of 1000 x 600: a sheet has the right side of it, as `checkout.css`
  // says, and the talk with what is in it a box of its own (`TALK`). No other element is asked.
  getBoundingClientRect() {
    if (this.tag === "dialog") {
      return { left: 552, top: 0, right: 1000, bottom: 600 };
    }
    const region = byId["assistant-talk-region"];
    if (this === region) {
      return { left: 100, top: TALK.top, right: 900, bottom: TALK.top + TALK.height };
    }
    if (this === byId.notices) { // below the header, over the upper part of the talk
      return { left: 0, top: 72, right: 1000, bottom: TALK.top + TALK.covered };
    }
    let turn = this;
    while (turn && turn.className !== "turn") {
      turn = turn.parent;
    }
    assert.ok(turn && turn.parent === byId["assistant-talk"], "only the talk has a place here");
    const before = turn.parent.children.slice(0, turn.parent.children.indexOf(turn));
    const start = TALK.top + before.reduce((sum, each) => sum + each.high, 0) - region.scrollTop;
    // Of a turn, the answer begins below the customer's words, and its labels are at its end.
    const [top, bottom] = this === turn ? [start, start + turn.high]
      : this.className === "answer" ? [start + 40, start + turn.high]
        : [start + turn.high - 30, start + turn.high];
    return { left: 100, top, right: 900, bottom };
  }
  // How far it is scrolled; the talk within what a browser allows.
  get scrollTop() {
    if (this === byId["assistant-talk-region"]) {
      this.rolled = Math.max(0, Math.min(this.rolled || 0, this.scrollHeight - this.clientHeight));
    }
    return this.rolled;
  }
  set scrollTop(value) {
    this.rolled = value;
  }
  get clientHeight() {
    assert.equal(this, byId["assistant-talk-region"]);
    return TALK.height;
  }
  get scrollHeight() {
    assert.equal(this, byId["assistant-talk-region"]);
    return Math.max(TALK.height, byId["assistant-talk"].children.reduce((sum, each) => sum + each.high, 0));
  }
  // `event` holds what the page reads of the event beside its kind, such as a key.
  // What stands around it hears of it first, and may keep it from the element.
  fire(kind, event = {}) {
    let isKept = false;
    for (let at = this; at; at = at.parent || at.within) {
      at.first[kind]?.({ preventDefault() {}, stopImmediatePropagation() { isKept = true; }, ...event });
    }
    if (isKept) {
      return undefined;
    }
    return this.listeners[kind]({ preventDefault() {}, ...event });
  }
  requestSubmit() {
    this.fire("submit");
  }
}

// It tells of the text of the element alone, not of what is below it.
class MutationObserver {
  constructor(work) {
    this.work = work;
  }
  observe(element, { childList }) {
    assert.ok(childList);
    element.watchers.push(this.work);
  }
}

// It tells that something has another size: here after each time that the page has settled, whether it
// has or not. What it watches is what a scenario can give another height.
class ResizeObserver {
  constructor(work) {
    resized.push(work);
  }
  observe(element) {
    assert.ok(["assistant-talk", "assistant-talk-region", "notices"].some((id) => byId[id] === element));
  }
}
const resized = [];

let focused = null;
let keyed = false; // whether the focus was given with the keyboard
let mayScroll = true; // whether the browser may scroll the page to what the script has focused last
const brought = []; // each element that the page was moved to, with the edge it was brought to
// The box of the talk, with how much of it a notice of the page covers. Each turn is as high as its
// `high` says, 100 at first; a scenario changes them.
const TALK = { top: 100, height: 300, covered: 0 };
Element.prototype.high = 100;
let clockMs = 0; // what the browser's clock says: a scenario moves it on
let loadedAt = Infinity; // when the page was loaded, in ms: nothing has ended since, unless `before` says so
const scrolled = []; // where the page moved the window to, each as [x, y]
const byId = {};
for (const { id, tag, attrs, within } of elements ? JSON.parse(fs.readFileSync(elements, "utf8")) : []) {
  byId[id] = new Element(tag, attrs);
  byId[id].within = byId[within] || null; // it stands before what it holds
}
const $ = (id) => {
  assert.ok(byId[id], `no element ${id}`);
  return byId[id];
};

// Whether the customer can see an element: neither it nor anything around it is hidden, and no
// dialog or `details` around it is closed.
function isShown(element) {
  for (let at = element; at; at = at.parent || at.within) {
    const closed = !at.open && (at.tag === "dialog" || (at.tag === "details" && at !== element));
    if (at.hidden || closed) {
      return false;
    }
  }
  return true;
}

// The text of an element that the customer can see. A check of a text that nobody sees fails here,
// so a scenario does not read `textContent` itself: `$("outcome-text")` keeps its text on a face
// that is not shown.
function textOf(id) {
  assert.ok(isShown($(id)), `nobody sees ${id}, which says: ${$(id).textContent}`);
  return $(id).textContent;
}

// The document, and what the page's scripts declare as functions, once they are loaded.
const browser = {
  hidden: false,
  listeners: {},
  body: new Element("body"),
  // As in a browser: what is not seen or is switched off has no focus, and then the body has it.
  get activeElement() {
    return focused && isShown(focused) && !focused.disabled ? focused : this.body;
  },
  getElementById: (id) => byId[id] || null,
  createElement: (tag) => new Element(tag),
  addEventListener(kind, listener) {
    this.listeners[kind] = listener;
  },
};
let page = null;

// The window, with the address of the page as far as its scripts read it: what stands after `#`. What
// `stored` holds is the tab's own, and is there again after a reload.
const stored = new Map();
const view = {
  name: "",
  sessionStorage: {
    getItem: (key) => stored.get(key) ?? null,
    setItem: (key, value) => stored.set(key, String(value)),
    removeItem: (key) => stored.delete(key),
  },
  scrollTo: (...to) => scrolled.push(to),
  listeners: {},
  addEventListener(kind, listener) {
    this.listeners[kind] = listener;
  },
  location: { pathname: "/", hash: "" },
  history: {
    replaceState(state, title, address) {
      const [, hash = ""] = address.split("#");
      view.location.hash = hash && `#${hash}`;
    },
  },
};

// A link to `hash` of this page is pressed, in this tab or in another one. As in a browser, a page
// that is at that very place already hears of nothing.
async function arrivesAt(hash) {
  if (view.location.hash !== hash) {
    view.location.hash = hash;
    if (view.listeners.hashchange) {
      view.listeners.hashchange();
    }
  }
  await settled();
}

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
  resized.forEach((work) => work());
};
// The customer scrolls the talk to `top`, or as far as it goes.
function scrolls(top) {
  $("assistant-talk-region").scrollTop = top;
  $("assistant-talk-region").fire("scroll");
}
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

const cardOf = (product_id) => $("products").children[PRODUCTS.findIndex((each) => each.product_id === product_id)];

// Press the button of a product's card, and for a drink with milk choose `milk` there before.
function adds(product_id, milk) {
  if (milk) {
    all(cardOf(product_id), "select")[0].value = MILKS.find(({ option_name }) => option_name === milk).option_id;
  }
  all(cardOf(product_id), "button")[0].fire("click");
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
// The steps of the result, which the customer opens to read them.
function steps() {
  $("result-more").open = true;
  assert.ok(isShown($("result-steps")), "nobody sees the steps");
  return $("result-steps").children.map((each) => all(each, "strong")[0].textContent);
}

// The field `kind` of the basket's line at `at`: its "quantity", or the "milk" of a drink.
function fieldOf(kind, at) {
  return all($("basket-lines").children[at], "select").find(({ className }) => className === kind);
}

// The basket's lines on the page: each its name with its milk, its quantity, its total and its marks.
function basket() {
  return $("basket-lines").children.map((each, at) => {
    const milk = fieldOf("milk", at);
    const chosen = milk && all(milk, "option").find(({ value }) => value === milk.value);
    const [{ textContent: name }] = all(each, "strong");
    return [
      chosen ? `${name} with ${chosen.textContent}` : name,
      Number(fieldOf("quantity", at).value),
      all(each, "span").find(({ className }) => className === "line-total").textContent,
      all(each, "p").filter(({ className }) => className === "mark").map(({ textContent }) => textContent),
    ];
  });
}
const quantities = () => Object.fromEntries(basket().map(([name, quantity]) => [name, quantity]));

function sets(kind, at, value) {
  const select = fieldOf(kind, at);
  select.value = String(value);
  select.fire("change");
}
const setsQuantity = (at, quantity) => sets("quantity", at, quantity);
const removes = (at) => all($("basket-lines").children[at], "button")[0].fire("click");

async function types(text) {
  $("assistant-text").value = text;
  $("assistant-form").fire("submit");
  await settled();
}

// The user opens the basket and presses Pay once, for what is in it or for one bag of ground coffee.
// With this address and an order that has the same lines, prices and total, the press pays it.
async function pays(recipient = "ada@example.org") {
  if (!$("basket-lines").children.length) {
    adds("ground");
  }
  if (!$("basket").open) {
    $("basket-link").fire("click");
  }
  $("recipient").value = recipient;
  $("order-form").fire("submit"); // not awaited: a scenario may hold the answer back
  await settled();
}

// The same press, but the order that the server has stored is for another address than the one that
// was typed. So nothing is confirmed by it, and the order is shown for a second press: `confirms`.
const orders = () => pays("typed@example.org");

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

const outcome = () => [textOf("outcome-title"), textOf("outcome-text")];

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

// The labels of what is left out for the whole talk, above the field.
const standing = () => ($("assistant-refused").hidden ? [] : wordsIn("label", $("assistant-refused")));
// What the page asks of a product that was just added from the menu; nothing when it asks nothing.
const askedOf = () => ($("left-out").hidden ? "" : textOf("left-out-text"));
// Whether the focus is on something that the customer can see and use.
const hasFocus = () => browser.activeElement !== browser.body;

// Press the button in `node` whose words begin so.
function presses(node, words, event) {
  const button = all(node, "button").find((each) => !each.hidden && each.textContent.startsWith(words));
  assert.ok(button, `no button ${words}`);
  button.fire("click", event);
}

async function removesLabel(words, turn = turns().at(-1)) {
  assert.ok(labels(turn).some((each) => each.startsWith(`Remove ${words}`)), `nobody sees a label ${words}`);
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

// Give what `read` reads in the sheet of the orders. The customer opens it for that, and goes back
// to what was open; the server is asked nothing for it.
function inOrders(read) {
  const [open, back, had] = [$("orders-sheet").open, $("basket").open, focused];
  if (!open) {
    page.showOrdersSheet();
  }
  const seen = read();
  if (back) {
    page.showCheckout();
  } else if (!open) {
    $("orders-sheet").close();
  }
  focused = had;
  return seen;
}
const ordersSay = (id = "orders") => inOrders(() => textOf(id));
const statement = () => inOrders(() => {
  assert.ok($("statement").children.length === 0 || isShown($("statement")), "nobody sees the statement");
  return $("statement").children.map((each) => all(each, "td").map((cell) => cell.textContent));
});

// What the sheet of the basket shows below its notices: "basket", "paying", "order" or "result".
function face() {
  const shown = ["basket", "paying", "order", "result"].filter((each) => !$(`${each}-face`).hidden);
  assert.equal(shown.length, 1, `the sheet shows ${shown.join(" and ") || "nothing"}`);
  return shown[0];
}

// What the page says of the confirmations that were not answered; nothing when it says nothing.
const warned = () => ($("unanswered").hidden ? "" : textOf("unanswered-text"));
// What the page says of the last thing that was asked for; nothing when it says nothing.
const message = () => ($("message").hidden ? "" : textOf("message"));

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

// --- the scenarios ----------------------------------------------------------------------------------

const PARTS = {
  menu: "index.html",
  barista: "index.html",
  checkout: "index.html",
  account: "index.html",
  operations: "operations.html",
};
const SCENARIOS = {}; // by the name of its file, what the file gave to `scenarios`
// What the server answers from the first request on, where a scenario needs it otherwise.
const BEFORE = {};
let reading = ""; // the file that is read just now

function scenarios(given) {
  for (const name of Object.keys(given)) {
    assert.ok(!Object.values(SCENARIOS).some((each) => name in each), `two files have ${name}`);
  }
  SCENARIOS[reading] = given;
}

function before(given) {
  Object.assign(BEFORE, given);
}

// Each file runs as if it stood here, so it uses what is declared above without naming it, and can
// write to `focused` and `clockMs`. What it declares itself is its own.
for (const part of Object.keys(PARTS)) {
  reading = part;
  const file = path.join(__dirname, "page", `${part}.js`);
  eval(`${fs.readFileSync(file, "utf8")}\n//# sourceURL=${file}`);
}

function waits(work, ms) {
  setImmediate(() => (ms > 500 ? waits(work, ms - 500) : work()));
}

async function main() {
  const part = Object.keys(PARTS).find((each) => scenario in SCENARIOS[each]);
  assert.ok(part, `no scenario ${scenario}`);
  const html = fs.readFileSync(path.join(folder, PARTS[part]), "utf8");
  const scripts = [...html.matchAll(/<script src="\/([\w-]+\.js)"/g)].map(([, name]) => name);
  assert.ok(scripts.length > 1, "the page names its scripts");
  if (BEFORE[scenario]) {
    BEFORE[scenario]();
  }
  const context = vm.createContext({
    document: browser,
    window: view,
    fetch,
    MutationObserver,
    ResizeObserver,
    performance: { now: () => clockMs, timeOrigin: loadedAt },
    // Every wait of the page is over soon, a longer one after a shorter one.
    setTimeout: waits,
  });
  for (const name of scripts) {
    vm.runInContext(fs.readFileSync(path.join(folder, name), "utf8"), context, { filename: name });
  }
  page = context;
  await settled();
  assert.equal($("signed-in").hidden, replies["GET /api/session"][0] === 401);
  await SCENARIOS[part][scenario]();
  await settled();
}

if (scenario === "--list") {
  console.log(JSON.stringify(Object.fromEntries(Object.entries(SCENARIOS).map(([part, each]) => [part, Object.keys(each)]))));
} else {
  // A scenario that waits for what never comes leaves node with nothing to do, and node would then
  // end as if all was well, with the rest of the scenario not run.
  process.on("beforeExit", () => {
    console.error(`${scenario} waits for something that never comes`);
    process.exit(1);
  });
  // The page goes on reading a payment that has not ended, so a scenario's end is the end.
  main().then(() => process.exit(0), (error) => {
    console.error(error);
    process.exit(1);
  });
}
