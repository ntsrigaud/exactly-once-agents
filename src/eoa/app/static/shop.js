"use strict";

// The shop (ADR 0013; ADR 0014, Sections 6 and 7): the menu, the barista, who is the assistant of
// the server's routes, the basket, the order and its payment, the user's orders and card statement, and the account: its creation with the consent,
// and its deletion. It uses what `app.js`, loaded before it, declares.
//
// The page decides nothing about money. The basket and its total are the page's own, for the
// customer to look at; an order is made by the server, which prices it, and what is shown to be
// paid is that stored order. That an order starts at most one payment is the server's rule; the
// button that is switched off at the first click only spares a refusal.

// The operations page's link back finds this tab by its name, with the basket still in it.
window.name = "eoa-shop";

const LOOKS = 15; // how often the list is read for a payment whose confirmation was not answered
const LONGEST_MS = 180000; // how long the page waits, in all, for a payment that does not end
const CLOCK_MS = 1000; // how often the page writes for how long the barista has been thinking
const EXAMPLES = [
  "Something warm, not too strong, under $5",
  "Two bags of dark roast and a mug, please",
  "An iced drink without caffeine",
];
const THINKING = "The barista is thinking. This takes a few seconds, and up to three minutes on a slow machine. The menu and your basket work all the while. You can send your next message after the answer, or once you have stopped this one.";
const STOPPED = "You stopped this message, so nothing comes of it. The barista may still be busy with it for a while, so your next answer can take longer.";
const BY_HAND = "You can still add products by hand, from the menu.";

// Why a line of the assistant is to be checked: the sentences of `MARKS` in
// `src/eoa/model/order.py`, in its order, and after them those that the barista adds (ADR 0014,
// Table 8; #242). The reply carries the codes alone.
const MARKS = {
  product: "Your text does not clearly name this product. Please check it.",
  quantity: "This quantity may not be the one in your text. Please check it.",
  missing: "Your text may name another product that is not in the basket. Please check it.",
  which: "Your text may mean another product with this name. Please check it.",
  milk: "The milk may not be the one you asked for. Please check it.",
  price: "The highest price in your text may not have been understood, so none was used. Please check it.",
};

// The words with which a text may speak of milk, in any way: the plainest of those that
// `src/eoa/model/words.py` and `order.py` know. One too many only asks the customer to check.
const OF_MILK = /milk|dairy|lactose|cream|vegan|allerg|intoleran|\b(?:oat|soy|almond|coconut|rice|skim|semi|cow|full|whole|regular|normal|ordinary|standard|usual|plain|black)/i;

// What the shop left out of a wish to find the nearest products (ADR 0014, Section 6), by its field.
const LEFT_OUT = {
  sweetness: "how sweet it is",
  strength: "how strong it is",
  served: "whether it is hot or iced",
  group: "the part of the menu",
  max_cents: "the highest price",
};

const ORDER_MESSAGES = {
  busy: "4 payments are being made just now, which is the most at once. Nothing was started. Try again in a few seconds.",
  invalid_lines: "The basket could not be read. Reload the page and fill it again.",
  invalid_recipient: "The address for the receipt cannot be used. Give one email address, such as name@example.org.",
  invalid_shown: "The menu has changed since this page was opened. Reload the page and ask again.",
  invalid_text: "Type what you would like, in 1 to 500 characters.",
  invalid_wish: "The menu has changed since this page was opened. Reload the page and ask again.",
  no_lines: "Your basket is empty. Add a product first.",
  not_confirmable: "This order was already paid or is too old. Nothing was started just now. Look at your orders below.",
  order_unanswered: "The shop could not take your order. Nothing was charged. Please try again in a moment.",
  quantity_out_of_range: "The quantity of each product must be 1 to 10, and of a drink 1 to 10 with each milk.",
  repeated_product: "The basket names one product twice. Reload the page and fill it again.",
  too_many_lines: "Your order can hold at most 5 different products, and a drink with another milk is one more. Remove one of them.",
  total_out_of_range: "An order's total must be from 1 cent to $10,000.",
  unknown_option: "A drink in your basket cannot be had with this milk any more. Reload the page to see what can.",
  unknown_product: "A product in your basket is not sold any more. Reload the page to see what is.",
};
Object.assign(MESSAGES, ORDER_MESSAGES);

const ENDED_UNANSWERED = "The shop had not answered a payment made before that, so it may have started. Once you have logged in again, look at your orders.";

const shop = {
  mostLines: 5, // the limits of an order: those of the catalogue, once it is read
  mostOfOne: 10,
  products: new Map(), // by its id, each product of the menu with the elements of its card
  words: {}, // the menu's words for each value of a fact, and the names of its groups
  filters: [], // the boxes and radios that narrow the menu
  choosing: null, // the drink whose milk is asked for
  milks: [], // the radios of that question
  basket: [], // the lines, each with its own elements on the page
  before: null, // the lines as they were before the last change of the customer's, to undo it
  order: null, // the order on the screen, to be confirmed: what the server answered
  ordered: false, // whether an order was asked for on this page
  latest: "", // the id of the order asked for last, once the server has made it
  viewed: "", // the id of the order whose result is on the screen
  steps: [], // the steps that are shown of it, each as its words and its time
  known: false, // whether that result says how its payment ended
  watching: false, // whether the page is reading that result
  shown: 0, // counts the results put on the screen: an older one's answer is dropped
  listed: 0, // counts the reads of the list: an older read's answer is dropped
  list: "", // the ids of the orders the list was last made from
  items: new Map(), // the elements of each order of the list, by its id
  going: false, // whether a payment on the list has not ended
  follower: null, // the one loop that reads the list again while that is so
  waited: 0, // how long that loop has waited, in all, since the user last asked for something
  charges: new Map(), // how often the statement shows each order, by its id
  bought: new Set(), // the ids of the orders whose products were taken out of the basket
  unanswered: [], // the confirmations without an answer: each may have started a payment
  consentVersion: "", // of the text that is shown beside the registration
};

// The talk with the barista. It is here and on the screen alone: the server keeps none of it, and
// it goes with the page, the session and the user.
const talk = {
  turns: [], // each message of the customer's with what came of it
  waiting: null, // the turn whose answer is awaited
  shown: [], // the products shown last, as on their cards, which a follow-up may name by their place
};

// How far the page is with a confirmation that has no answer.
const SENT = "sent"; // its answer may still come: the notice says nothing of it
const SEARCHED = "searched"; // the answer was lost, and the page looks for the payment
const LEFT = "left"; // the page does not look for it any more, but knows it from any list it reads

function row(name, ...cells) {
  return make("tr", name, ...cells.map((cell) => make("td", "", cell)));
}

// The names in the middle of a sentence: "A, B and C".
function listed(names) {
  return names.join(", ").replace(/, (?=[^,]*$)/, " and ");
}

// --- the menu ---------------------------------------------------------------------------------

// A copy of the product's drawing, which stands in the page.
function drawing({ product_id: id }) {
  return ($(`art-${id}`) || $("art-any")).content.cloneNode(true);
}

// A radio or a box that looks like a label to press.
function pill(type, name, value, text) {
  const input = make("input", "");
  Object.assign(input, { type, name, value });
  return { input, node: make("label", "pill", input, make("span", "", text)) };
}

function productCard(product) {
  const { name, description, price_cents, options } = product;
  const add = options.length
    ? make("button", "plain", make("span", "", "Choose"), unseen(`the milk of ${name}`))
    : make("button", "plain", make("span", "", "Add"), unseen(name));
  add.type = "button";
  add.addEventListener("click", () => (options.length ? askMilk(product) : addByHand(product)));
  const told = make("p", "told", "");
  const node = make("li", "product",
    make("div", "art", drawing(product)),
    make("div", "product-what",
      make("h3", "", name),
      make("p", "hint", description),
      told,
      make("div", "product-foot", make("strong", "price", money(price_cents)), add)));
  return { ...product, node, told };
}

// What a card says of a product beside its description, in the words of the menu. That a grinder
// has no caffeine is said only while the menu is narrowed by it (`caffeine`).
function toldOf({ group, facts }, caffeine) {
  const thing = group === "beans" && facts.caffeine === "no";
  const said = facts.caffeine !== "yes" && (caffeine || !thing) ? ["caffeine"] : [];
  return ["served", "strength", ...said].map((fact) => shop.words[fact][facts[fact]]).filter(Boolean).join(", ");
}

// Show the products that fit what is ticked: hot or iced, and all the rest together. A drink that
// is decaf fits the box for no caffeine too, and its card says which of the two it is.
function narrow() {
  const ticked = (fact) => shop.filters.filter(({ name, checked }) => name === fact && checked).map(({ value }) => value);
  const [[group], served, [caffeine]] = [ticked("group"), ticked("served"), ticked("caffeine")];
  let count = 0;
  for (const product of shop.products.values()) {
    const { facts, node, told } = product;
    const fits = (!group || product.group === group)
      && (!served.length || served.includes(facts.served))
      && (!caffeine || facts.caffeine !== "yes");
    node.hidden = !fits;
    told.textContent = toldOf(product, Boolean(caffeine));
    count += fits ? 1 : 0;
  }
  const all = shop.products.size;
  // Before the menu is read there is nothing to say of it.
  write("products-count", all ? `${count === all ? "" : `${count} of `}${all} products` : "");
  $("nothing-fits").hidden = count > 0 || !all;
}

// Show one part of the menu, or all of it.
function showPart(group) {
  for (const filter of shop.filters) {
    filter.checked = filter.name === "group" && filter.value === group;
  }
  narrow();
}

function showFilters(groups, { served, caffeine }) {
  const parts = [["", "All"], ...groups.map(({ group_id: id, name }) => [id, name])].map(([id, name]) => pill("radio", "group", id, name));
  const facts = [
    ...Object.entries(served).map(([value, words]) => pill("checkbox", "served", value, words)),
    pill("checkbox", "caffeine", "no", caffeine.no),
  ];
  shop.filters = [...parts, ...facts].map(({ input }) => input);
  for (const input of shop.filters) {
    input.addEventListener("change", narrow);
  }
  $("filter-groups").replaceChildren(...parts.map(({ node }) => node));
  $("filter-facts").replaceChildren(...facts.map(({ node }) => node));
}

// The products are everybody's and do not change while the application runs: one read is enough.
async function readProducts() {
  if (shop.products.size) {
    return;
  }
  try {
    const { groups, facts, products, max_lines: lines, max_quantity: quantity } = await api("GET", "/api/catalogue");
    shop.mostLines = lines;
    shop.mostOfOne = quantity;
    shop.words = { ...facts, group: Object.fromEntries(groups.map(({ group_id: id, name }) => [id, name])) };
    shop.products = new Map(products.map((product) => [product.product_id, productCard(product)]));
    $("products").replaceChildren(...[...shop.products.values()].map(({ node }) => node));
    showFilters(groups, facts);
    showPart("");
  } finally {
    $("products-none").hidden = shop.products.size > 0;
  }
}

// --- the milk of a drink ------------------------------------------------------------------------

// Ask for the milk before the drink is added. The first is the default, for each drink anew;
// `milk` is another to begin with.
function askMilk(product, milk = product.options[0].option_id) {
  shop.choosing = product;
  const milks = product.options.map(({ option_id: id, option_name: name }) => pill("radio", "milk", id, name));
  shop.milks = milks.map(({ input }) => input);
  shop.milks.forEach((input) => { input.checked = input.value === milk; });
  $("choice-title").textContent = product.name;
  $("choice-about").textContent = `${money(product.price_cents)}, with any of them.`;
  $("choice-options").replaceChildren(...milks.map(({ node }) => node));
  $("choice").showModal();
}

function addWithMilk(event) {
  event.preventDefault();
  const { choosing: product, milks } = shop;
  const chosen = milks.findIndex(({ checked }) => checked);
  $("choice").close(); // the browser gives the focus back to the button of the card
  addByHand({ ...product, ...product.options[chosen] });
}

// --- the basket ---------------------------------------------------------------------------------

function basketTotal() {
  return shop.basket.reduce((sum, line) => sum + line.price_cents * line.quantity, 0);
}

// Whether two lines are for the same product with the same option, such as the milk of a drink. A
// product without any has null, or no such field.
function isAlike(one, other) {
  return one.product_id === other.product_id && (one.option_id ?? null) === (other.option_id ?? null);
}

function lineFor(product) {
  return shop.basket.find((each) => isAlike(each, product));
}

// The elements of a line are made once and then written to, so a control keeps the focus.
function basketLine(product) {
  const { product_id, option_id = null, price_cents } = product;
  const name = named(product);
  const line = { product_id, option_id, name, price_cents, quantity: 0, marks: [] };
  line.select = make("select", "", ...Array.from({ length: shop.mostOfOne }, (_, at) => {
    const option = make("option", "", String(at + 1));
    option.value = String(at + 1);
    return option;
  }));
  line.select.addEventListener("change", () => changeQuantity(line, Number(line.select.value)));
  line.remove = make("button", "plain small", make("span", "", "Remove"), unseen(name));
  line.remove.type = "button";
  line.remove.addEventListener("click", () => removeByHand(line));
  line.total = make("span", "line-total", "");
  line.notes = make("div", "marks");
  line.node = make("li", "line",
    make("div", "line-name", make("strong", "", name), make("span", "hint", `${money(price_cents)} each`)),
    make("label", "line-quantity", make("span", "", "Quantity"), unseen(`of ${name}`), line.select),
    line.total,
    line.remove,
    line.notes);
  return line;
}

function showBasket() {
  for (const line of shop.basket) {
    line.select.value = String(line.quantity);
    line.total.textContent = money(line.price_cents * line.quantity);
    line.notes.replaceChildren(...line.marks.map((mark) => make("p", "mark", MARKS[mark])));
    line.node.className = line.marks.length ? "line to-check" : "line";
  }
  const items = shop.basket.reduce((sum, { quantity }) => sum + quantity, 0);
  $("basket-empty").hidden = items > 0;
  $("order-form").hidden = !items;
  $("basket-total").textContent = money(basketTotal());
  $("basket-link").textContent = items
    ? `Basket: ${items} ${items === 1 ? "item" : "items"}, ${money(basketTotal())}`
    : "Basket: empty";
  $("undo").hidden = !shop.before;
  compareWithOrder();
  talk.turns.forEach(showChange);
}

// The lines as they are now. It is kept in `shop.before` once the customer has changed them.
function asItIs() {
  return shop.basket.map((line) => ({ line, quantity: line.quantity, marks: line.marks }));
}

function restore() {
  shop.basket = shop.before.map(({ line, quantity, marks }) => Object.assign(line, { quantity, marks }));
  shop.before = null;
  $("basket-lines").replaceChildren(...shop.basket.map(({ node }) => node));
}

// Undo the last change. Its button is gone then, so the focus goes to `next`.
function undo(next) {
  if (!shop.before) {
    return;
  }
  const turn = talk.turns.find(({ before }) => before === shop.before);
  restore();
  say("");
  showBasket();
  announce("The last change was undone.");
  if (turn) {
    takenBack(turn);
  }
  next.focus();
}

// Add to the basket within its limits, and give the quantity that did fit.
function put(product, quantity, marks) {
  let line = lineFor(product);
  if (!line) {
    if (shop.basket.length >= shop.mostLines) {
      return 0;
    }
    line = basketLine(product);
    shop.basket.push(line);
    $("basket-lines").append(line.node);
  }
  const added = Math.min(quantity, shop.mostOfOne - line.quantity);
  if (added > 0) {
    line.quantity += added;
    line.marks = Object.keys(MARKS).filter((each) => line.marks.includes(each) || marks.includes(each));
  }
  return added;
}

function drop(line) {
  shop.basket = shop.basket.filter((each) => each !== line);
  line.node.remove();
}

function mostOfOne() {
  return `An order holds at most ${shop.mostOfOne} of each product, and of a drink ${shop.mostOfOne} with each milk`;
}

function mostLines() {
  return `An order holds at most ${shop.mostLines} different products, and a drink with another milk is one more`;
}

// Say what is not in the basket though it was asked for, or nothing.
function sayLeft(text) {
  $("basket-left").textContent = text;
  $("basket-left").hidden = !text;
}

// Say what has just changed in the basket, and what of it was left out.
function announce(text, left = "") {
  $("basket-status").textContent = `${text} Total ${money(basketTotal())}.`;
  sayLeft(left);
}

function addByHand(product) {
  const [there, before, name] = [lineFor(product), asItIs(), named(product)];
  if (!put(product, 1, [])) {
    say(there ? `${mostOfOne()}: ${name} stays at ${there.quantity}.`
      : `${mostLines()}: remove one before you add ${name}.`);
    return;
  }
  shop.before = before;
  say("");
  showBasket();
  announce(`${name} added: ${there ? there.quantity : 1} in your basket.`);
}

// Add as many of the lines as fit: what was added, and what is said of the rest. All of it is one
// change of the basket.
function putAll(lines) {
  const [added, full, beyond, before] = [[], [], [], asItIs()];
  for (const line of lines) {
    const known = lineFor(line);
    const quantity = put(line, line.quantity, line.marks.filter((mark) => mark !== "missing"));
    if (quantity) {
      added.push({ name: named(line), quantity, marks: line.marks });
    }
    if (quantity < line.quantity) {
      (known || quantity ? full : beyond).push(named(line));
    }
  }
  if (added.length) {
    shop.before = before;
  }
  showBasket();
  const cut = [
    full.length ? `${mostOfOne()}, so not all was added of: ${full.join(", ")}.` : "",
    beyond.length ? `${mostLines()}, so this was not added: ${beyond.join(", ")}.` : "",
  ].filter(Boolean).join(" ");
  return { added, cut };
}

function changeQuantity(line, quantity) {
  shop.before = asItIs();
  line.quantity = quantity;
  line.marks = line.marks.filter((each) => each !== "quantity"); // the customer has chosen it now
  showBasket();
  announce(`${line.name}: ${quantity} in your basket.`);
}

function removeByHand(line) {
  const at = shop.basket.indexOf(line);
  shop.before = asItIs();
  drop(line);
  showBasket();
  announce(`${line.name} removed.`);
  const next = shop.basket[at] || shop.basket[at - 1];
  (next ? next.remove : $("basket-title")).focus();
}

// Take what was paid out of the basket, once: what was added since is for another order. No change
// from before that can be undone any more, or what was paid would come back.
function takeOut(order) {
  if (shop.bought.has(order.order_id)) {
    return;
  }
  shop.bought.add(order.order_id);
  for (const bought of order.lines) {
    const line = lineFor(bought);
    if (line) {
      line.quantity -= bought.quantity;
      if (line.quantity < 1) {
        drop(line);
      }
    }
  }
  shop.before = null;
  $("basket-status").textContent = "";
  sayLeft("");
  showBasket();
}

// Put what was ordered once into the basket, at the prices of today, for the customer to check.
// What the menu does not have any more, or not with this option, is named and left out.
async function orderAgain(order) {
  await readProducts();
  const [lines, gone] = [[], []];
  for (const line of order.lines) {
    const product = shop.products.get(line.product_id);
    const option = product && product.options.find((each) => each.option_id === line.option_id);
    if (product && (option || !line.option_id)) {
      const { product_id, name, price_cents, options } = product;
      lines.push({ product_id, name, price_cents, ...(option || options[0]), quantity: line.quantity, marks: [] });
    } else {
      gone.push(named(line));
    }
  }
  const { added, cut } = putAll(lines);
  const left = gone.length ? `Not sold any more, so it was left out: ${listed(gone)}.` : "";
  const from = `from your order of ${clock(order.created_at)}`;
  announce(added.length
    ? `Added ${from}, at today's prices: ${someOf(added)}. Please check it.`
    : `Nothing was added ${from}.`, [left, cut].filter(Boolean).join(" "));
  goTo($("basket-title"));
}

// --- the barista: the talk --------------------------------------------------------------------------------

// What a screen reader is told of an answer, once: the talk itself is no live region.
function tell(text) {
  write("assistant-said", text);
}

function showTalk() {
  $("assistant-talk").replaceChildren(...talk.turns.map(({ node }) => node));
  $("assistant-talk-region").hidden = !talk.turns.length;
  $("assistant-examples").hidden = talk.turns.length > 0;
}

// Bring a turn to the top of the talk, and leave the page where the customer has it.
function bringUp(turn) {
  $("assistant-talk-region").scrollTop = turn.node.offsetTop;
}

// A message of the customer's, with the place for its answer.
function addTurn(text) {
  const turn = {
    text,
    words: make("p", "words", ""), // the sentence of the answer, and below it all the rest
    rest: make("div", "rest"),
    before: null, // the basket's lines before this answer changed them, while that can be undone
    last: [], // the buttons that are there only so long
    cards: [], // the products it shows, each with the place where its count in the basket stands
    now: null, // the basket as it is, in the last answer that has changed it
  };
  turn.words.tabIndex = -1; // it takes the focus of a button that is gone
  turn.answer = make("div", "answer", make("span", "unseen", "The barista: "), turn.words, turn.rest);
  turn.answer.hidden = true;
  turn.node = make("li", "turn",
    make("p", "mine", make("span", "unseen", "You: "), make("span", "", text)),
    turn.answer);
  talk.turns.push(turn);
  showTalk();
  bringUp(turn);
  return turn;
}

function answerWith(turn, words, ...rest) {
  turn.words.textContent = words;
  turn.rest.replaceChildren(...rest);
  turn.answer.hidden = false;
}

// Nothing came of the message: say why. The menu is there all the same.
function answerNot(turn, why) {
  answerWith(turn, why);
  tell(why);
  bringUp(turn);
}

// Give the customer a text back that led to nothing, unless they have begun another.
function giveBack(text) {
  if (!$("assistant-text").value) {
    $("assistant-text").value = text;
  }
}

// --- the time the barista takes --------------------------------------------------------------------

function lasted(ms) {
  const seconds = Math.floor(ms / 1000);
  return seconds < 60
    ? `${seconds} ${seconds === 1 ? "second" : "seconds"}`
    : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

// Write for how long this turn has been waited for, until it is not waited for any more.
async function runClock(turn) {
  const since = performance.now();
  while (talk.waiting === turn) {
    write("assistant-clock", `So far: ${lasted(performance.now() - since)}`);
    await pause(CLOCK_MS);
  }
}

// Wait for the answer to `turn`, or with null for none.
function waitFor(turn) {
  talk.waiting = turn;
  $("assistant-waiting").hidden = !turn;
  write("assistant-status", turn ? THINKING : "");
  if (turn) {
    runClock(turn);
  }
}

// The request is not taken back, since the model would not stop for it: its answer is dropped
// when it comes, and the next message can be sent at once.
function stopWaiting() {
  const { waiting: turn } = talk;
  if (!turn) {
    return;
  }
  waitFor(null);
  release($("assistant-button"));
  giveBack(turn.text);
  answerNot(turn, STOPPED);
  $("assistant-text").focus(); // the button is gone
}

// --- an order: what it has changed in the basket -----------------------------------------------------

// The marks of the lines that were added, said once in the answer: the basket may be far below
// it, and a mark there is not read out. The lines themselves carry the sentences of `MARKS`.
function toCheck(added) {
  const marked = (mark) => added.filter(({ marks }) => marks.includes(mark)).map(({ name }) => name);
  const [unclear, counts, two, milks] = ["product", "quantity", "which", "milk"].map(marked);
  return [
    unclear.length ? `Please check ${listed(unclear)}: your text does not clearly name ${unclear.length > 1 ? "them" : "it"}.` : "",
    counts.length ? `Please check the quantity of ${listed(counts)}: it may not be the one in your text.` : "",
    two.length ? `Please check ${listed(two)}: your text may mean another product with this name.` : "",
    milks.length ? `Please check the milk of ${listed(milks)}: it may not be the one you asked for.` : "",
  ].filter(Boolean).join(" ");
}

function checkNotes(sentences) {
  return sentences.filter(Boolean).map((each) => make("p", "check-note", each));
}

function smallButton(words, more, work) {
  const button = make("button", "plain small", make("span", "", words), unseen(more));
  button.type = "button";
  button.addEventListener("click", work);
  return button;
}

// Whether this is the second click of a double click. The browser counts them in `detail`.
function isSecond({ detail }) {
  return detail > 1;
}

// Put the lines of an answer into the basket and say so, with the basket as it is now. Nothing
// is ordered by it. `turn` can be filled again, with a line changed.
function fill(turn, lines) {
  const { added, cut } = putAll(lines);
  const missing = lines.some(({ marks }) => marks.includes("missing")) ? MARKS.missing : "";
  const words = added.length
    ? `Added to your basket: ${someOf(added)}.`
    : "Nothing was added to your basket.";
  const why = checkNotes([cut, toCheck(added), missing]);
  $("basket-status").textContent = ""; // it is said here
  sayLeft("");
  if (added.length) {
    for (const each of talk.turns.filter(({ now }) => now)) {
      each.now.remove();
      each.now = null;
    }
    const others = lines.flatMap((line, at) => (lineFor(line) ? line.others || [] : [])
      .filter((id) => shop.products.has(id))
      .map((id) => smallButton(`Take ${shop.products.get(id).name} instead`, `of ${named(line)}`, (event) => {
        if (!isSecond(event)) { // the button for the way back has taken its place
          takeOther(turn, lines, at, id);
        }
      })));
    const undone = smallButton("Undo", "what was added by this answer", () => undo(turn.words));
    const basket = make("a", "", "Go to your basket");
    basket.href = "#basket-title";
    turn.before = shop.before;
    turn.last = [...others, undone];
    turn.lines = make("ul", "now-lines");
    turn.now = make("div", "now",
      make("strong", "", "Your basket now"),
      turn.lines,
      make("div", "actions", undone, basket));
    answerWith(turn, words, ...why, make("div", "others", ...others), turn.now);
  } else {
    answerWith(turn, words, ...why);
  }
  showChange(turn);
  tell([words, ...why.map(({ textContent }) => textContent)].join(" "));
}

// A word of the text names two products (ADR 0014, Section 6): take the other one. It is one
// change with the rest of the answer, so its button is there while that change is the last.
function takeOther(turn, lines, at, id) {
  const { [at]: line } = lines;
  const { product_id, name, price_cents, options } = shop.products.get(id);
  // The milk that the answer gave, which goes along over a product without any. An answer for such
  // a product does not say whether the text refused milk, so the default is then to be checked.
  const milk = line.milk || { option_id: line.option_id ?? null, unsure: line.marks.includes("milk") };
  const same = options.find(({ option_id }) => option_id === milk.option_id);
  const unsure = options.length > 0 && (!same || milk.unsure);
  const chosen = {
    product_id,
    name,
    price_cents,
    ...(same || options[0]),
    quantity: line.quantity,
    marks: [...line.marks.filter((mark) => mark !== "which" && mark !== "milk"), ...(unsure ? ["milk"] : [])],
    milk,
    others: [line.product_id, ...line.others.filter((each) => each !== id)],
  };
  restore();
  fill(turn, lines.map((each, place) => (place === at ? chosen : each)));
  turn.words.focus(); // the button is gone
}

function takenBack(turn) {
  answerWith(turn, `Taken back, so your basket is as it was before. ${turn.words.textContent.replace("Added to your basket", "It had added")}`);
  Object.assign(turn, { before: null, last: [], now: null });
}

// The basket has changed: show in a turn what its products have in it, and the basket itself.
function showChange({ before, last, cards, now, lines }) {
  for (const { product_id: id, count } of cards) {
    const held = shop.basket.reduce((sum, line) => sum + (line.product_id === id ? line.quantity : 0), 0);
    count.textContent = held ? `${held} in your basket` : "";
  }
  for (const button of last) {
    button.hidden = before !== shop.before; // another change is the last one now
  }
  if (now) {
    const shown = shop.basket.map((line) => [`${line.quantity}\u00a0×\u00a0${line.name}`, line.price_cents * line.quantity]);
    lines.replaceChildren(...[...shown, ["Total", basketTotal()]].map(([words, cents]) =>
      make("li", "now-line", make("span", "", words), make("span", "", ` ${money(cents)}`))));
  }
}

// --- a wish: its labels, and the products that code has chosen for it --------------------------------

// The words of one part of a wish: the menu's own, but for the highest price.
function wordsOf(field, value) {
  if (field === "max_cents") {
    return `up to ${money(value)}`;
  }
  const milk = [...shop.products.values()].flatMap(({ options }) => options).find(({ option_id }) => option_id === value);
  return shop.words[field][value] || (milk ? milk.option_name : value);
}

function showLabels({ labels, wish }) {
  for (const { field, item } of labels) {
    item.hidden = !(field in wish);
  }
}

function wishCard(product) {
  const add = smallButton("Add", named(product), (event) => {
    if (!isSecond(event)) { // it is no second cup
      addByHand(product);
    }
  });
  const { options = [] } = shop.products.get(product.product_id) || {};
  const milk = options.length
    ? [smallButton("Other milk", `for ${product.name}`, () => askMilk(shop.products.get(product.product_id), product.option_id))]
    : [];
  const count = make("p", "count", "");
  const node = make("li", "pick",
    make("div", "art", drawing(product)),
    make("div", "pick-what",
      make("strong", "", product.name),
      make("p", "hint", product.option_name ? `with ${product.option_name}` : ""),
      make("p", "hint", product.reason),
      count),
    make("strong", "price", money(product.price_cents)),
    make("div", "pick-do", add, ...milk));
  return { node, count, product_id: product.product_id };
}

function moreOf({ products, more }) {
  return more ? `There ${more === 1 ? "is" : "are"} ${more} more like ${products.length === 1 ? "it" : "them"}.` : "";
}

// Show the products of the last answer to the wish, and say it. The nearest ones are not said to
// be what was asked for. `trouble` is why a label could not be removed.
function showProducts(turn, trouble = "") {
  const none = !Object.keys(turn.wish).length;
  const { products, left_out: left, marks, ...rest } = none ? { products: [], marks: [] } : turn.kept;
  let words = "Nothing on the menu fits what you asked for. You can remove a label, or look at the menu.";
  if (none) {
    words = "No label is left, so there is nothing to choose by. Write what you would like, or look at the menu.";
  } else if (left) {
    words = `Nothing on the menu is all of what you asked for. ${products.length === 1 ? "This is" : "These are"} the nearest, leaving out ${LEFT_OUT[left]}.`;
  } else if (products.length) {
    words = "On the menu, this is what you asked for.";
  }
  const why = checkNotes([marks.includes("price") ? MARKS.price : "", trouble]);
  const more = moreOf({ products, ...rest });
  turn.words.textContent = words;
  turn.answer.hidden = false;
  turn.looked.hidden = none;
  for (const { field, about } of turn.labels) {
    about.textContent = field === left ? ", left out" : "";
  }
  turn.cards = products.map(wishCard);
  turn.notes.replaceChildren(...why);
  turn.list.replaceChildren(...turn.cards.map(({ node }) => node));
  turn.more.textContent = more;
  showChange(turn);
  talk.shown = products;
  const names = products.length ? `: ${listed(products.map(named))}.` : ".";
  tell([words.replace(/\.$/, names), more, ...why.map(({ textContent }) => textContent)].filter(Boolean).join(" "));
}

// The answer to a wish (ADR 0014, Section 6): each part of it as a label that can be removed, and
// at most three products to add. Nothing goes into the basket by itself. The labels and what is
// around them are made once, so that the focus stays on them when the products change.
function showWish(turn, answer) {
  turn.kept = answer;
  turn.wish = answer.wish;
  if (!turn.labels) {
    turn.labels = Object.entries(answer.wish).map(([field, value]) => {
      const about = make("span", "", "");
      const button = make("button", "label", make("span", "unseen", "Remove "), make("span", "", wordsOf(field, value)), about);
      button.type = "button";
      button.addEventListener("click", (event) => {
        if (!isSecond(event)) { // the next label has moved under the pointer
          removeLabel(turn, field).catch(explain);
        }
      });
      return { field, button, about, item: make("li", "", button) };
    });
    turn.looked = make("div", "looked", make("span", "hint", "I looked for"), make("ul", "labels", ...turn.labels.map(({ item }) => item)));
    turn.notes = make("div", "notes");
    turn.list = make("ul", "picks");
    turn.more = make("p", "hint more", "");
    turn.rest.replaceChildren(turn.looked, turn.notes, turn.list, turn.more);
  }
  showLabels(turn);
  showProducts(turn);
}

// Choose again without one part of the wish. The model is not asked, so this takes no time.
async function removeLabel(turn, field) {
  const { [field]: gone, ...wish } = turn.wish;
  const at = turn.labels.findIndex((each) => each.field === field);
  turn.wish = wish;
  turn.asked = (turn.asked || 0) + 1;
  const { asked } = turn;
  say("");
  tell("");
  showLabels(turn);
  const left = turn.labels.filter((each) => each.field in wish);
  const next = left.find((each) => turn.labels.indexOf(each) > at) || left.at(-1);
  if (!next) {
    showProducts(turn);
    turn.words.focus();
    return;
  }
  next.button.focus();
  try {
    const answer = await api("POST", "/api/assistant", { wish });
    if (asked === turn.asked) { // no other label was removed meanwhile
      showWish(turn, answer);
    }
  } catch (error) {
    if (!(error instanceof Refused)) {
      throw error;
    }
    if (asked !== turn.asked) {
      return;
    }
    turn.wish = turn.kept.wish; // none of its labels went
    showLabels(turn);
    if (endsSession(error)) {
      throw error;
    }
    showProducts(turn, `The label is back, since the products could not be chosen again. ${messageOf(error)}`);
  }
}

// --- a message to the barista --------------------------------------------------------------------------

// A line of a follow-up, with the milk of its product's card in `shown`. The server gets the ids
// alone, so after oat milk was shown it reads "the first one" as whole milk, the default. A text
// without a word of milk chose what is on the card. Any other milk than the card's is to be
// checked, and so is one that is not the default or has a mark: the server had a reason for it.
function asOnCard(line, shown, text) {
  const card = shown.find(({ product_id }) => product_id === line.product_id);
  if (!card || isAlike(card, line)) {
    return line;
  }
  const { options } = shop.products.get(line.product_id);
  const silent = options[0].option_id === line.option_id && !line.marks.includes("milk") && !OF_MILK.test(text);
  return silent
    ? { ...line, option_id: card.option_id, option_name: card.option_name }
    : { ...line, marks: [...new Set([...line.marks, "milk"])] };
}

function showAnswer(turn, answer, shown) {
  if (answer.refusal) {
    const failed = answer.refusal.startsWith("model_"); // the barista's failure, not the text's
    giveBack(turn.text);
    answerNot(turn, failed ? `${answer.reason} ${BY_HAND}` : answer.reason);
  } else if (answer.wish) {
    showWish(turn, answer);
  } else {
    fill(turn, answer.lines.map((line) => asOnCard(line, shown, turn.text)));
  }
  bringUp(turn);
}

// Send a text, with what was shown before it, and show what comes of it. An answer that is not
// waited for any more, since it was stopped or its session has ended, changes nothing.
async function askBarista(text) {
  const { shown } = talk;
  const turn = addTurn(text);
  const isAwaited = () => talk.waiting === turn;
  tell("");
  waitFor(turn);
  let answer;
  try {
    await readProducts(); // for the words and the drawings of the answer
    if (!isAwaited()) {
      return;
    }
    const ids = shown.map(({ product_id }) => product_id);
    answer = await api("POST", "/api/assistant", ids.length ? { text, shown: ids } : { text });
  } catch (error) {
    if (!isAwaited()) {
      return;
    }
    waitFor(null);
    if (!(error instanceof Refused)) {
      throw error;
    }
    giveBack(text);
    if (endsSession(error)) {
      talk.turns = talk.turns.filter((each) => each !== turn); // it was not read
      showTalk();
      throw error;
    }
    answerNot(turn, `${messageOf(error)} ${BY_HAND}`);
    return;
  }
  if (isAwaited()) {
    waitFor(null);
    showAnswer(turn, answer, shown);
  }
}

async function sendMessage() {
  const text = $("assistant-text").value;
  if (!text.trim()) {
    say(MESSAGES.invalid_text);
    return;
  }
  $("assistant-text").value = "";
  await askBarista(text);
}

// --- the order, before it is paid ------------------------------------------------------------------

function showOrder(order) {
  shop.order = order;
  $("order-lines").replaceChildren(...order.lines.map((line) =>
    row("", named(line), String(line.quantity), money(line.price_cents), money(line.line_cents))));
  $("order-total").textContent = money(order.total_cents);
  $("order-recipient").textContent = order.recipient;
  $("order-expiry").textContent = clock(order.expires_at);
  $("confirm-button").textContent = `Pay ${money(order.total_cents)}`;
  warn();
  compareWithOrder();
  $("order").hidden = false;
  goTo($("order-title"));
}

// Take the order off the screen, unless another one than `which` has replaced it there.
function hideOrder(which = shop.order) {
  if (which === shop.order) {
    shop.order = null;
    $("order").hidden = true;
    warn(); // it does not speak of an order that is gone as if it could be confirmed
  }
}

// Say it when the basket is not what the order on the screen holds.
function compareWithOrder() {
  const of = (lines) => lines.map(({ product_id, option_id, quantity }) => `${product_id} ${option_id ?? ""} ${quantity}`).sort().join();
  $("order-changed").hidden = !shop.order || of(shop.order.lines) === of(shop.basket);
}

// Say it when the result on the screen is not that of the order asked for last. Before the first
// order of this page there is nothing to take it for.
function labelResult() {
  $("result-earlier").hidden = !shop.ordered || !shop.viewed || shop.viewed === shop.latest;
}

async function placeOrder() {
  shop.ordered = true;
  shop.latest = "";
  labelResult();
  hideOrder();
  warn(); // what was the latest order's confirmation is an earlier one's from here on
  const lines = shop.basket.map(({ product_id, option_id, quantity }) => ({ product_id, option_id, quantity }));
  try {
    const order = await api("POST", "/api/orders", { lines, recipient: $("recipient").value });
    shop.latest = order.order_id;
    showOrder(order);
  } catch (error) {
    // Whether or not the server has stored it, an order that nobody confirms charges nothing.
    throw passes(error) ? new Refused(error.status, "order_unanswered") : error;
  } finally {
    if (maybeStarted()) {
      await first(readOrders); // the search has ended: the list may know the payment by now
    }
  }
}

// --- the confirmation, and what is said when it is not answered -------------------------------

async function confirmOrder() {
  const { order } = shop;
  if (!order) {
    return;
  }
  // An order that is confirmed again after a lost answer keeps its place: a refusal of the
  // second confirmation says nothing of the first.
  const before = shop.unanswered.find((each) => each.order === order);
  const mine = before || { order, stage: SENT, read: false, found: false };
  if (!before) {
    shop.unanswered.push(mine);
    warn(); // from here on the payment may have started
  }
  try {
    await api("POST", `/api/orders/${order.order_id}/confirm`);
  } catch (error) {
    if (passes(error) && error.code !== "busy") {
      await lookFor(mine); // the answer was lost, not the payment: it may have started
      return;
    }
    if (!before) {
      settle(mine);
    }
    if (error.code === "not_confirmable" || error.code === "not_found") {
      hideOrder(order);
      mine.read = false;
      await readOrders();
      if (mine.read) {
        settle(mine); // it can start no payment any more, and the list has none of it
      }
    }
    throw error;
  }
  settle(mine);
  hideOrder(order);
  takeOut(order);
  watch(order.order_id, true);
}

// Whether a confirmation has no answer and its payment was not found: it may have started one.
function maybeStarted() {
  return shop.unanswered.some((each) => !each.found);
}

// What became of this confirmation is known, or the user has looked.
function settle(known) {
  shop.unanswered = shop.unanswered.filter((each) => each !== known);
  warn();
}

function isLatest(order) {
  return order.order_id === shop.latest;
}

function sentenceOf({ order, stage, read, found }) {
  const earlier = !isLatest(order);
  const which = `The shop did not answer when you paid ${money(order.total_cents)}${earlier ? " earlier" : ""}`;
  if (found) {
    return `${which}, but that payment did start: it is among your orders below.`;
  }
  if (earlier) {
    return `${which}. That payment may have started: look at your orders below before you pay again.`;
  }
  if (stage === SEARCHED) {
    return "The shop did not answer. Your payment may have started: this page is looking for it.";
  }
  const seen = read ? "it is not among your orders below so far" : "your orders could not be read";
  const next = order === shop.order
    ? "Paying this order again cannot start a second payment."
    : "The order is gone from this page, which does not stop a payment that has started.";
  return `The shop did not answer. Your payment may have started: ${seen}, and this page has stopped looking. ${next}`;
}

// Say it of every confirmation whose answer was lost, beside whatever else is on the page, until
// its payment is shown, or the user says to have looked. That is offered once there is nothing
// else to wait for: its payment was found, or another order was asked for.
function warn() {
  const told = shop.unanswered.filter((each) => each.stage !== SENT);
  const text = told.map(sentenceOf).join(" ");
  write("unanswered-text", text);
  $("unanswered").hidden = !text;
  // The order says that nothing was charged only while no confirmation of it was sent, or once
  // the answer said that nothing was started, which takes the confirmation out of the list.
  $("order-uncharged").hidden = shop.unanswered.some((each) => each.order === shop.order);
  $("unanswered-seen").hidden = !told.every((each) => each.found || !isLatest(each.order));
}

// Read the list until it shows the payment of `lost`, a confirmation without an answer, or until
// LOOKS reads have not. A user who shows that payment ends the search, and so does a new order,
// after which `placeOrder` reads the list once more: what is then found is an earlier payment,
// which `warn` names and which is not put on the screen in place of the new order's.
async function lookFor(lost) {
  const latest = () => shop.unanswered.includes(lost) && isLatest(lost.order);
  lost.stage = latest() ? SEARCHED : LEFT;
  warn();
  if (!latest()) {
    await first(readOrders);
    return;
  }
  try {
    for (let left = LOOKS; left > 0 && latest() && !lost.found; left -= 1) {
      lost.read = false;
      try {
        await readOrders();
      } catch (error) {
        if (!passes(error)) {
          throw error;
        }
      }
      if (latest() && !lost.found) {
        await pause(POLL_SLOW_MS);
      }
    }
  } finally {
    lost.stage = LEFT;
    warn();
  }
  if (latest() && lost.found) {
    say("The shop did not answer, but your payment did start. It is shown below.");
    watch(lost.order.order_id, true);
  }
}

// Find the payments of the confirmations whose answer was lost in the list that was just read. An
// order starts at most one payment, so its id alone decides.
function recognise(orders) {
  for (const lost of shop.unanswered.filter((each) => each.stage !== SENT && !each.found)) {
    lost.found = orders.some((each) => each.order_id === lost.order.order_id && each.run);
    lost.read = !lost.found;
    if (lost.found) {
      hideOrder(lost.order);
      takeOut(lost.order);
    }
  }
  warn();
}

// --- an order that was confirmed ----------------------------------------------------------------

function statusOf(order) {
  return order.run ? order.run.status : "started";
}

function ended(order) {
  return isOver(statusOf(order));
}

function outcomeOf(order) {
  const count = (service) => order.ledger.filter((entry) => entry.service === service).length;
  const [charges, receipts] = [count("payments"), count("email")];
  const [title, total] = [titleOf(statusOf(order), charges), money(order.total_cents)];
  if (charges > 1) {
    return ["bad", title, `Your card was charged ${often(charges)} for this one order: you paid ${paidMore(order.total_cents, charges)}.`];
  }
  if (statusOf(order) === "interrupted") {
    return ["", title, "The shop has lost sight of this payment and is waiting for the record of its end. Do not pay again until it has ended."];
  }
  if (!ended(order)) {
    return ["", title, `Your card is being charged ${total}, and your receipt is being sent.`];
  }
  const sent = receipts
    ? `${receipts === 1 ? "The receipt was" : `${receipts} receipts were`} sent to ${order.recipient}.`
    : "No receipt was sent.";
  if (charges === 1 && statusOf(order) === "run_complete") {
    return ["good", title, `Thank you. Your card was charged once, ${total}. ${sent}`];
  }
  return ["bad", title, `Your card ${charges ? `was charged once, ${total}` : "was not charged"}. ${sent}`];
}

// What is recorded of an order, in the order of its times: each step with its look, its words and
// its time. What has not happened yet is not shown, and nothing is said of a drink being made,
// since nobody makes one (ADR 0014, Section 7).
function stepsOf(order) {
  let charges = 0;
  const kept = [...order.ledger].sort((one, other) => new Date(one.committed_at) - new Date(other.committed_at));
  const steps = kept.map(({ service, committed_at: at }) => {
    if (service !== "payments") {
      return ["", "Receipt sent", at];
    }
    charges += 1;
    const total = money(order.total_cents);
    return charges > 1 ? ["bad", `Paid again ${total}`, at] : ["", `Paid ${total}`, at];
  });
  const stopped = statusOf(order) === "run_failed" ? [["bad", "Stopped", order.run.ended_at]] : [];
  return [["", "Order made", order.created_at], ...steps, ...stopped];
}

// A step that is there already stays: the list is a live region, so what is new is read out alone.
function showSteps(steps) {
  const told = steps.map((each) => each.join());
  const goesOn = shop.steps.every((each, at) => each === told[at]);
  const items = steps.slice(goesOn ? shop.steps.length : 0).map(([kind, words, at]) =>
    make("li", kind, make("strong", "", words), make("span", "hint", at ? clock(at) : "")));
  if (goesOn) {
    $("result-steps").append(...items);
  } else {
    $("result-steps").replaceChildren(...items);
  }
  shop.steps = told;
}

function showResult(order) {
  const [kind, title, text] = outcomeOf(order);
  $("outcome").className = `outcome ${kind}`.trim();
  // The live region is written only when it changes, so it is not read out at every poll. Two
  // orders may end with one title and two texts, so both are compared.
  if ($("outcome-title").textContent !== title || $("outcome-text").textContent !== text) {
    $("outcome-title").textContent = title;
    $("outcome-text").textContent = text;
  }
  showSteps(stepsOf(order));
  $("result-details").textContent = `Order of ${clock(order.created_at)}: ${someOf(order.lines)}. Total ${money(order.total_cents)}. Receipt to ${order.recipient}.`;
  $("result").hidden = false;
}

// Show what became of the order and read it again until its payment has ended, or until another
// order is shown. A payment that does not end is read for LONGEST_MS; then the user is asked.
async function watch(orderId, focus) {
  shop.shown += 1;
  const mine = shop.shown;
  if (shop.viewed !== orderId) {
    // Until this order is read, the card would show the one before as if it were this one.
    shop.viewed = orderId;
    $("result").hidden = true;
  }
  shop.known = false;
  shop.watching = true;
  shop.waited = 0;
  $("reading-ended").hidden = true;
  labelResult();
  for (const each of shop.unanswered.filter(({ order, stage }) => stage !== SENT && order.order_id === orderId)) {
    settle(each); // the user is shown what became of it
  }
  $("result-unread").hidden = true;
  let unread = true;
  let wait = POLL_MS;
  for (let waited = 0; waited < LONGEST_MS; waited += wait) {
    if (waited) {
      await pause(wait);
      if (mine !== shop.shown) {
        return;
      }
    }
    let known = false; // whether this try read how the payment ended
    try {
      const order = await api("GET", `/api/orders/${orderId}`);
      if (mine !== shop.shown) {
        return;
      }
      showResult(order);
      known = ended(order);
      shop.known = known;
      $("result-unread").hidden = true;
      if (unread && focus) {
        unread = false; // once: a later try does not take the focus back from the user
        goTo($("result-title"));
        await readOrders();
        if (mine !== shop.shown) {
          return;
        }
      }
      if (known) {
        await readOrders();
        if (mine === shop.shown) {
          shop.watching = false;
        }
        return;
      }
      wait = statusOf(order) === "started" ? POLL_MS : POLL_SLOW_MS;
    } catch (error) {
      if (mine !== shop.shown) {
        return;
      }
      if (!passes(error)) {
        $("result-unread").hidden = true;
        shop.watching = false; // `readOrders` takes it up again when the list says it has ended
        await explain(error);
        return;
      }
      $("result-unread").hidden = known;
      wait = POLL_SLOW_MS;
    }
  }
  shop.watching = false;
  $("result-unread").hidden = true;
  $("reading-ended").hidden = shop.known;
}

// The user asks for what the page has stopped reading. The button goes, so the focus moves on.
async function readAgain() {
  $("reading-ended").hidden = true;
  shop.waited = 0;
  goTo($($("result").hidden ? "orders-title" : "result-title"));
  if (shop.viewed && !shop.known && !shop.watching) {
    watch(shop.viewed, false);
  }
  try {
    await readOrders();
  } catch (error) {
    $("reading-ended").hidden = shop.watching || shop.follower !== null;
    throw error;
  }
}

// --- the orders and the card statement ------------------------------------------------------------

const STATUSES = {
  started: "being paid",
  interrupted: "not known yet",
  run_complete: "paid",
  run_failed: "payment failed",
};

// The elements of an order are made once, as a basket line's: only its status changes.
function orderItem(order) {
  const show = make("button", "plain small", make("span", "", "Show"), unseen(`the order of ${clock(order.created_at)}`));
  show.type = "button";
  show.addEventListener("click", () => {
    say(""); // what it says is about something before this
    return watch(order.order_id, true);
  });
  const again = make("button", "plain small", make("span", "", "Order again"), unseen(`what you ordered at ${clock(order.created_at)}`));
  again.type = "button";
  again.addEventListener("click", () => during(again, () => orderAgain(order)));
  const badge = make("span", "badge", "");
  const node = make("li", "past",
    make("div", "past-what",
      make("strong", "", someOf(order.lines)),
      make("span", "hint", `${clock(order.created_at)}, ${money(order.total_cents)}`)),
    badge,
    make("div", "past-do", show, again));
  return { node, badge };
}

function showStatus({ node, badge }, order) {
  const charges = shop.charges.get(order.order_id) || 0;
  const kind = charges > 1 || statusOf(order) === "run_failed" ? "bad" : "good";
  node.className = ended(order) || charges > 1 ? `past ${kind}` : "past";
  badge.textContent = charges > 1 ? `paid ${often(charges)}` : STATUSES[statusOf(order)] || statusOf(order);
}

// The orders that were confirmed, the newest first. One that was not is no purchase: it is on the
// screen until it is confirmed or cancelled, and ends by itself.
function showOrders(orders) {
  const confirmed = orders.filter((order) => order.run).reverse();
  for (const order of confirmed) {
    if (!shop.items.has(order.order_id)) {
      shop.items.set(order.order_id, orderItem(order));
    }
    showStatus(shop.items.get(order.order_id), order);
  }
  const list = confirmed.map((order) => order.order_id).join();
  if (list !== shop.list) { // a list of the same orders is left alone, with the focus in it
    shop.list = list;
    $("orders").replaceChildren(...confirmed.map((order) => shop.items.get(order.order_id).node));
  }
  $("orders-none").hidden = confirmed.length > 0;
  shop.going = !confirmed.every(ended);
  if (shop.going && !shop.follower) {
    follow();
  }
}

// Read the list again until every payment on it has ended, also one that no result on the screen
// is read for: after the page was loaded again, or while another order is shown. It ends as
// `watch` does when a payment does not end.
async function follow() {
  const mine = {};
  shop.follower = mine;
  shop.waited = 0;
  while (shop.follower === mine && shop.going && shop.waited < LONGEST_MS) {
    shop.waited += POLL_SLOW_MS;
    await pause(POLL_SLOW_MS);
    if (shop.follower !== mine) {
      return;
    }
    try {
      await readOrders();
    } catch (error) {
      if (!passes(error)) {
        if (shop.follower === mine) {
          shop.follower = null;
        }
        await explain(error);
        return;
      }
    }
  }
  if (shop.follower === mine) {
    shop.follower = null;
    $("reading-ended").hidden = !shop.going || shop.watching;
  }
}

function showStatement({ lines, total_cents: total }, orders) {
  const seen = new Map();
  const shown = lines.map((line) => {
    const order = orders.find((each) => each.order_id === line.order_id);
    const times = (seen.get(line.order_id) || 0) + 1;
    seen.set(line.order_id, times);
    const which = order ? `Order of ${clock(order.created_at)}` : "Order";
    return row(times > 1 ? "bad" : "", clock(line.charged_at),
      times > 1 ? `${which}: charged again for the same order` : which, money(line.amount_cents));
  });
  shop.charges = seen;
  $("statement").replaceChildren(...shown);
  $("statement-total").textContent = money(total);
  $("statement-table").hidden = lines.length === 0;
  $("statement-none").hidden = lines.length > 0;
  const double = orders.filter((order) => seen.get(order.order_id) > 1).map((order) =>
    `You paid ${often(seen.get(order.order_id))} for one order, the order of ${clock(order.created_at)}: ${paidMore(order.total_cents, seen.get(order.order_id))}.`);
  $("statement-double").textContent = double.join(" ");
  $("statement-double").hidden = double.length === 0;
}

async function readOrders() {
  shop.listed += 1;
  const mine = shop.listed;
  const [{ orders }] = await readOwn("/api/orders");
  if (mine !== shop.listed) {
    return; // a later read has the newer list
  }
  recognise(orders);
  showOrders(orders);
  const [statement] = await readOwn("/api/statement");
  if (mine !== shop.listed) {
    return;
  }
  showStatement(statement, orders);
  showOrders(orders); // an order that was charged twice says so
  // The result on the screen may have been given up while its payment was going.
  if (!shop.known && !shop.watching && orders.some((each) => each.order_id === shop.viewed && ended(each))) {
    watch(shop.viewed, false);
  }
}

// --- the account ------------------------------------------------------------------------------------

async function showConsent() {
  const consent = await api("GET", "/api/consent");
  shop.consentVersion = consent.version;
  $("consent-text").textContent = consent.text;
}

onSubmit($("register-form"), $("register-button"), async () => {
  const username = $("register-username").value;
  const password = $("register-password").value;
  // The box is `required`; without it no version is sent, and the server refuses.
  const version = $("register-consent").checked ? shop.consentVersion : "";
  await api("POST", "/api/register", { username, password, consent_version: version });
  await login(username, password);
});

onSubmit($("delete-form"), $("delete-button"), async () => {
  const password = $("delete-password").value;
  $("delete-password").value = "";
  await api("DELETE", "/api/account", { password });
  $("who-name").textContent = "";
  const shown = signedOut();
  $("deleted").hidden = false;
  window.scrollTo(0, 0);
  await shown;
});

// --- what each control does, and what `app.js` calls ------------------------------------------------

onSubmit($("assistant-form"), $("assistant-button"), sendMessage);
onSubmit($("order-form"), $("order-button"), placeOrder);
onSubmit($("confirm-form"), $("confirm-button"), confirmOrder);

$("examples").replaceChildren(...EXAMPLES.map((text) => {
  const example = make("button", "plain small", text);
  example.type = "button";
  example.addEventListener("click", () => {
    during($("assistant-button"), () => askBarista(text));
    $("assistant-talk-region").focus({ preventScroll: true }); // the examples are gone
  });
  return example;
}));
$("assistant-stop").addEventListener("click", stopWaiting);
$("assistant-text").addEventListener("keydown", (event) => {
  // A key that ends the writing of a character, as of Japanese, sends nothing.
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("assistant-form").requestSubmit();
  }
});

$("nav-menu").addEventListener("click", () => showPart(""));
$("nav-beans").addEventListener("click", () => showPart("beans"));
$("show-all").addEventListener("click", () => {
  showPart("");
  goTo($("products-title")); // the button is gone
});
$("choice-form").addEventListener("submit", addWithMilk);
$("choice-cancel").addEventListener("click", () => $("choice").close());
$("undo").addEventListener("click", () => undo($("basket-link")));

$("cancel").addEventListener("click", () => {
  hideOrder();
  goTo($("basket-title"));
});

$("read-again").addEventListener("click", () => during($("read-again"), readAgain));

// A confirmation that was only just sent stays: its answer may still be lost.
$("unanswered-seen").addEventListener("click", () => {
  for (const each of shop.unanswered.filter(({ stage }) => stage !== SENT)) {
    settle(each);
  }
});

function forgetShop() {
  $("choice").close();
  showPart("");
  shop.basket = [];
  shop.before = null;
  shop.steps = [];
  shop.ordered = false;
  shop.latest = "";
  shop.viewed = "";
  shop.known = false;
  shop.watching = false;
  shop.shown += 1;
  shop.listed += 1;
  shop.list = "";
  shop.items = new Map();
  shop.going = false;
  shop.follower = null;
  shop.charges = new Map();
  shop.bought = new Set();
  shop.unanswered = [];
  hideOrder();
  labelResult();
  waitFor(null);
  talk.turns = [];
  talk.shown = [];
  showTalk();
  sayLeft("");
  for (const id of ["basket-lines", "order-lines", "orders", "statement", "result-steps"]) {
    $(id).replaceChildren();
  }
  for (const id of ["deleted", "result", "result-unread", "reading-ended", "orders-none", "statement-table", "statement-none", "statement-double"]) {
    $(id).hidden = true;
  }
  for (const id of [
    "assistant-said", "assistant-clock", "basket-status", "order-total", "order-recipient", "order-expiry", "confirm-button", "outcome-title",
    "outcome-text", "result-details", "statement-total", "statement-double",
  ]) {
    $(id).textContent = "";
  }
  for (const id of ["assistant-text", "recipient", "register-password", "delete-password"]) {
    $(id).value = "";
  }
  $("register-consent").checked = false;
  showBasket();
}

// The orders are shown whether or not the products can be read, and the other way round.
async function showShop() {
  const reads = await Promise.allSettled([readProducts(), readOrders()]);
  const failed = reads.find(({ status }) => status === "rejected");
  if (failed) {
    throw failed.reason;
  }
}

start({
  welcome: showConsent,
  forget: forgetShop,
  show: showShop,
  unsettled: () => (maybeStarted() ? ENDED_UNANSWERED : ""),
});
