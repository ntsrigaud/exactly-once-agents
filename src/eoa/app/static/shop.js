"use strict";

// The shop (ADR 0013): the products, the assistant, the basket, the order and its payment, the
// user's orders and card statement, and the account: its creation with the consent, and its
// deletion. It uses what `app.js`, loaded before it, declares.
//
// The page decides nothing about money. The basket and its total are the page's own, for the
// customer to look at; an order is made by the server, which prices it, and what is shown to be
// paid is that stored order. That an order starts at most one payment is the server's rule; the
// button that is switched off at the first click only spares a refusal.

// The operations page's link back finds this tab by its name, with the basket still in it.
window.name = "eoa-shop";

const LOOKS = 15; // how often the list is read for a payment whose confirmation was not answered
const LONGEST_MS = 180000; // how long the page waits, in all, for a payment that does not end
const EXAMPLE = "Two bags of dark roast and a mug, please";
const READING = "The assistant is reading your text. This takes a few seconds, and up to three minutes on a slow machine. You can go on adding products by hand.";
const BY_HAND = "You can still add products by hand, with their Add buttons.";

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

const ORDER_MESSAGES = {
  busy: "4 payments are being made just now, which is the most at once. Nothing was started. Try again in a few seconds.",
  invalid_lines: "The basket could not be read. Reload the page and fill it again.",
  invalid_recipient: "The address for the receipt cannot be used. Give one email address, such as name@example.org.",
  invalid_text: "Type what you would like, in 1 to 500 characters.",
  no_lines: "Your basket is empty. Add a product first.",
  not_confirmable: "This order was already paid or is too old. Nothing was started just now. Look at your orders below.",
  order_unanswered: "The shop could not take your order. Nothing was charged. Please try again in a moment.",
  quantity_out_of_range: "The quantity of each product must be 1 to 10.",
  repeated_product: "The basket names one product twice. Reload the page and fill it again.",
  too_many_lines: "Your order can hold at most 5 different products. Remove one of them.",
  total_out_of_range: "An order's total must be from 1 cent to $10,000.",
  unknown_option: "A drink in your basket cannot be had with this milk any more. Reload the page to see what can.",
  unknown_product: "A product in your basket is not sold any more. Reload the page to see what is.",
};
Object.assign(MESSAGES, ORDER_MESSAGES);

const ENDED_UNANSWERED = "The shop had not answered a payment made before that, so it may have started. Once you have logged in again, look at your orders.";

const shop = {
  mostLines: 5, // the limits of an order: those of the catalogue, once it is read
  mostOfOne: 10,
  basket: [], // the lines, each with its own elements on the page
  order: null, // the order on the screen, to be confirmed: what the server answered
  ordered: false, // whether an order was asked for on this page
  latest: "", // the id of the order asked for last, once the server has made it
  viewed: "", // the id of the order whose result is on the screen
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

// How far the page is with a confirmation that has no answer.
const SENT = "sent"; // its answer may still come: the notice says nothing of it
const SEARCHED = "searched"; // the answer was lost, and the page looks for the payment
const LEFT = "left"; // the page does not look for it any more, but knows it from any list it reads

function row(name, ...cells) {
  return make("tr", name, ...cells.map((cell) => make("td", "", cell)));
}

// --- the products -----------------------------------------------------------------------------

function productCard(product) {
  const add = make("button", "", make("span", "", "Add"), unseen(product.name));
  add.type = "button";
  add.addEventListener("click", () => addByHand(product));
  return make("li", "product",
    make("span", `art art-${product.product_id}`, ""),
    make("h3", "", product.name),
    make("p", "hint", product.description),
    make("div", "product-foot", make("strong", "price", money(product.price_cents)), add));
}

// The products are everybody's and do not change while the application runs: one read is enough.
async function readProducts() {
  if ($("products").children.length) {
    return;
  }
  try {
    const { products, max_lines: lines, max_quantity: quantity } = await api("GET", "/api/catalogue");
    shop.mostLines = lines;
    shop.mostOfOne = quantity;
    $("products").replaceChildren(...products.map(productCard));
  } finally {
    $("products-none").hidden = $("products").children.length > 0;
  }
}

// --- the basket ---------------------------------------------------------------------------------

function basketTotal() {
  return shop.basket.reduce((sum, line) => sum + line.price_cents * line.quantity, 0);
}

// The elements of a line are made once and then written to, so a control keeps the focus. A drink
// is ordered with its first milk, which the server gives to a line that names none.
function basketLine({ product_id, name: bare, price_cents, options = [] }) {
  const name = named({ name: bare, ...options[0] });
  const line = { product_id, name, price_cents, quantity: 0, marks: [] };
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
  compareWithOrder();
}

// Add to the basket within its limits, and give the quantity that did fit.
function put(product, quantity, marks) {
  let line = shop.basket.find((each) => each.product_id === product.product_id);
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
  return `An order holds at most ${shop.mostOfOne} of each product`;
}

function mostLines() {
  return `An order holds at most ${shop.mostLines} different products`;
}

// Read out by a screen reader, beside the total that everybody sees.
function announce(text) {
  $("basket-status").textContent = `${text} Total ${money(basketTotal())}.`;
}

function addByHand(product) {
  const there = shop.basket.find((each) => each.product_id === product.product_id);
  if (!put(product, 1, [])) {
    say(there ? `${mostOfOne()}: ${product.name} stays at ${there.quantity}.`
      : `${mostLines()}: remove one before you add ${product.name}.`);
    return;
  }
  say("");
  showBasket();
  announce(`${product.name} added: ${there ? there.quantity : 1} in your basket.`);
}

function changeQuantity(line, quantity) {
  line.quantity = quantity;
  line.marks = line.marks.filter((each) => each !== "quantity"); // the customer has chosen it now
  showBasket();
  announce(`${line.name}: ${quantity} in your basket.`);
}

function removeByHand(line) {
  const at = shop.basket.indexOf(line);
  drop(line);
  showBasket();
  announce(`${line.name} removed.`);
  const next = shop.basket[at] || shop.basket[at - 1];
  (next ? next.remove : $("basket-title")).focus();
}

// Take what was paid out of the basket, once: what was added since is for another order.
function takeOut(order) {
  if (shop.bought.has(order.order_id)) {
    return;
  }
  shop.bought.add(order.order_id);
  for (const { product_id, quantity } of order.lines) {
    const line = shop.basket.find((each) => each.product_id === product_id);
    if (line) {
      line.quantity -= quantity;
      if (line.quantity < 1) {
        drop(line);
      }
    }
  }
  $("basket-status").textContent = "";
  showBasket();
}

// --- the assistant --------------------------------------------------------------------------------

function answered(kind, text, { cut = "", check = "", missing = "", filled = false } = {}) {
  $("assistant-status").textContent = "";
  $("assistant-told").textContent = text;
  for (const [id, more] of [["assistant-cut", cut], ["assistant-check", check], ["assistant-missing", missing]]) {
    $(id).textContent = more;
    $(id).hidden = !more;
  }
  $("assistant-next").hidden = !filled;
  $("assistant-answer").className = `notice ${kind}`;
  $("assistant-answer").hidden = !text;
}

// The marks of the lines that were added, said once in the answer: the basket may be far below
// it, and a mark there is not read out. The lines themselves carry the sentences of `MARKS`.
function toCheck(added) {
  const marked = (mark) => added.filter(({ marks }) => marks.includes(mark)).map(({ name }) => name);
  const [unclear, counts] = [marked("product"), marked("quantity")];
  const names = (each) => each.join(", ").replace(/, (?=[^,]*$)/, " and ");
  return [
    unclear.length ? `Please check ${names(unclear)}: your text does not clearly name ${unclear.length > 1 ? "them" : "it"}.` : "",
    counts.length ? `Please check the quantity of ${names(counts)}: it may not be the one in your text.` : "",
  ].filter(Boolean).join(" ");
}

function addLines(text, lines) {
  const [added, full, beyond] = [[], [], []];
  for (const line of lines) {
    const known = shop.basket.some((each) => each.product_id === line.product_id);
    const quantity = put(line, line.quantity, line.marks.filter((mark) => mark !== "missing"));
    if (quantity) {
      added.push({ name: line.name, quantity, marks: line.marks });
    }
    if (quantity < line.quantity) {
      (known || quantity ? full : beyond).push(line.name);
    }
  }
  const cut = [
    full.length ? `${mostOfOne()}, so not all was added of: ${full.join(", ")}.` : "",
    beyond.length ? `${mostLines()}, so this was not added: ${beyond.join(", ")}.` : "",
  ].filter(Boolean).join(" ");
  const missing = lines.some(({ marks }) => marks.includes("missing")) ? MARKS.missing : "";
  const check = toCheck(added);
  $("basket-status").textContent = "";
  showBasket();
  answered(missing || cut || check ? "notice-wait" : "notice-good", added.length
    ? `From “${text}”, added to your basket: ${someOf(added)}.`
    : `Nothing was added to your basket from “${text}”.`, { cut, check, missing, filled: added.length > 0 });
}

async function askAssistant() {
  const text = $("assistant-text").value;
  answered("", "");
  $("assistant-status").textContent = READING;
  let answer;
  try {
    answer = await api("POST", "/api/assistant", { text });
  } catch (error) {
    if (!(error instanceof Refused)) {
      throw error;
    }
    if (endsSession(error)) {
      answered("", "");
      throw error;
    }
    answered("notice-wait", `${messageOf(error)} ${BY_HAND}`);
    return;
  }
  if (answer.refusal) {
    const failed = answer.refusal.startsWith("model_"); // the assistant's failure, not the text's
    answered("notice-wait", failed ? `${answer.reason} ${BY_HAND}` : answer.reason);
    return;
  }
  addLines(text, answer.lines);
  if ($("assistant-text").value === text) {
    $("assistant-text").value = "";
  }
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
  const of = (lines) => lines.map(({ product_id, quantity }) => `${product_id} ${quantity}`).sort().join();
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
  const lines = shop.basket.map(({ product_id, quantity }) => ({ product_id, quantity }));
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

function showResult(order) {
  const [kind, title, text] = outcomeOf(order);
  $("outcome").className = `outcome ${kind}`.trim();
  // The live region is written only when it changes, so it is not read out at every poll. Two
  // orders may end with one title and two texts, so both are compared.
  if ($("outcome-title").textContent !== title || $("outcome-text").textContent !== text) {
    $("outcome-title").textContent = title;
    $("outcome-text").textContent = text;
  }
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
  const badge = make("span", "badge", "");
  const node = make("li", "past",
    make("div", "past-what",
      make("strong", "", someOf(order.lines)),
      make("span", "hint", `${clock(order.created_at)}, ${money(order.total_cents)}`)),
    badge,
    show);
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

onSubmit($("assistant-form"), $("assistant-button"), askAssistant);
onSubmit($("order-form"), $("order-button"), placeOrder);
onSubmit($("confirm-form"), $("confirm-button"), confirmOrder);

$("example-text").textContent = EXAMPLE;
$("example").addEventListener("click", () => {
  $("assistant-text").value = EXAMPLE;
  $("assistant-text").focus();
});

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
  shop.basket = [];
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
  answered("", "");
  for (const id of ["basket-lines", "order-lines", "orders", "statement"]) {
    $(id).replaceChildren();
  }
  for (const id of ["deleted", "result", "result-unread", "reading-ended", "orders-none", "statement-table", "statement-none", "statement-double"]) {
    $(id).hidden = true;
  }
  for (const id of [
    "basket-status", "order-total", "order-recipient", "order-expiry", "confirm-button", "outcome-title",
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
