"use strict";

// The basket of the shop's page and all that comes after it (ADR 0013; ADR 0014, Section 7), in two
// sheets at the side: the basket with the order, its confirmation, what is said when that is not
// answered, and the result; and the user's orders with the card statement. `shop.js` says how the
// parts go together, and what the page does not decide about money.
//
// One press on "Pay $4.60" makes the order and confirms it, but only when the order that the server
// has stored is in everything the one that the sheet showed at the press (`whyNot`). Otherwise that
// order is shown, and it takes a second press to confirm it.
//
// - The other parts use from here: `addByHand`; the barista also `openBasket`, `putAll`, `undo`,
//   `restore`, `lineFor`, `isAlike`, `sayLeft`, `changeQuantity`, `removeByHand`, `showNotes`,
//   `REFUSED_MILK`, and for what is asked of a line `KEPT`, `askedLines`, `keep`, `forgetKept` and
//   `keepAsking`;
//   `menu.js` `restoreBasket`; `shop.js` `checkoutState`, `readOrders`, `maybeStarted`,
//   `ENDED_UNANSWERED`, `keptBasket` and `forgetCheckout`.
// - This part uses from `menu.js`: `readProducts` and `drawing`.
// - It uses from `barista.js`: `talk`, `showChange` and `takenBack`, since an answer that filled the
//   basket shows it, and says when that was undone; and `refusedOf` and `keepWords`, for a product
//   that has what the customer refused in the talk.
// - It uses from `shop.js`: `MARKS` and `listed`.

const LOOKS = 15; // how often the list is read for a payment whose confirmation was not answered
const LONGEST_MS = 180000; // how long the page waits, in all, for a payment that does not end
const FRESH_MS = 10000; // how long after its load a page looks for the payments of orders that had none then

const ENDED_UNANSWERED = "The shop had not answered a payment made before that, so it may have started. Once you have logged in again, look at your orders.";

// What the page holds of the basket, the order and the orders, as a part of `shop`.
const checkoutState = {
  basket: [], // the lines, each with its own elements on the page
  before: null, // the lines as they were before the last change of the customer's, to undo it
  restored: false, // whether the kept basket was looked for: before that nothing is kept in its place
  unsure: new Map(), // by its id, each order whose confirmation was sent, until it is known what it started
  asked: null, // the product that was added last from the menu, for the question about it on the page
  sight: -1, // how many turns the talk had when the basket's lines were last in sight, or -1
  changes: 0, // counts the changes of the basket: one between a press and its answer is a difference
  placing: null, // the press on Pay whose order the server has not answered yet
  direct: null, // the order that this press confirms, until that is answered or the answer is lost
  front: false, // whether the sheet shows the result, and not the order or the basket
  seen: "", // the id of the order whose known result the user has had before them
  told: "", // what the header says of a payment beside the basket's total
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
  why: "", // what of the order on the screen was not as the sheet had shown it, or ""
  loaded: false, // whether a list was read since the page was loaded
  sentBefore: [], // the ids of the orders without a payment on it, whose confirmation may be on its way
  // The confirmations whose end the user has not seen. One that is not `found` has no answer, so it
  // may have started a payment; a `found` one has started one, by its answer or by the list. One that
  // is `quiet` was dismissed while its order is still there: nothing is said of it, but the order does
  // not say that it was charged nothing, and a list that shows the payment settles it.
  unanswered: [],
};

// The page's own marks beside `MARKS`. A line that was added by hand is asked about while it has what is
// refused in the talk, be it refused before or after that, until the customer keeps it all the same. The
// mark `milk` that only a refusal gave to a line of the talk counts while that is refused.
const ASKED = "asked";
const KEPT = { milk: "keeps milk", caffeine: "keeps caffeine" }; // by what was refused
const REFUSED_MILK = "refused milk";

// How far the page is with a confirmation.
const SENT = "sent"; // its answer may still come: the notice says nothing of it
const SEARCHED = "searched"; // the answer was lost, and the page looks for the payment
const LEFT = "left"; // the page does not look for it any more, but knows it from any list it reads

const CHANGED = "Your basket was changed after you pressed Pay.";
const OTHERS = "The shop's order has other products or quantities than your basket.";
const OPEN = "It is not known yet whether an earlier payment of yours has started, so this order is not paid yet.";

function row(name, ...cells) {
  return make("tr", name, ...cells.map((cell) => make("td", "", cell)));
}

// --- the two sheets, and what the basket's shows -----------------------------------------------------

// The notices are at one place: on the sheet that is open, or else on the page. A page behind a
// dialog cannot be used, and a dialog that is closed is not read.
function placeNotices() {
  const { open } = $("basket");
  const place = $($("orders-sheet").open ? "orders-notices" : open ? "basket-notices" : "page-notices");
  if ($("notices").parentNode !== place) {
    place.append($("notices"));
  }
}

// Bring the title of what the basket's sheet shows to the user's attention, with the notices above
// it. While the sheet is closed the focus stays where the user has it.
function bringFace() {
  if ($("basket").open) {
    $(faceTitle(faceNow())).focus({ preventScroll: true });
    $("basket").scrollTop = 0;
    $("basket-lines").scrollTop = 0; // which scroll by themselves in a window that is high enough
  }
}

let justOpened = false; // until the first press in the sheet that is open

function openSheet(sheet, other) {
  other.close();
  if (!sheet.open) {
    justOpened = true;
    $("basket-status").textContent = ""; // it was about something before this
    shop.asked = null; // the basket has it at the line
    showNotes();
    sheet.showModal();
  }
  placeNotices();
  showFace();
}

function showCheckout() {
  openSheet($("basket"), $("orders-sheet"));
  bringFace();
}

// Open the basket. A payment that goes on, or whose result the user has not seen, comes first.
function openBasket() {
  shop.front = hasNews();
  showCheckout();
}

function showOrdersSheet() {
  openSheet($("orders-sheet"), $("basket"));
  $("orders-title").focus({ preventScroll: true });
  $("orders-sheet").scrollTop = 0;
}

// Open the orders, and read them again: they may show a payment whose answer was lost.
function openOrders() {
  showOrdersSheet();
  return during($("orders-link"), readOrders);
}

// Whether the result being read has not ended, or has ended and was not seen yet.
function hasNews() {
  if (!shop.viewed) {
    return false;
  }
  return shop.known ? shop.seen !== shop.viewed : shop.watching || !$("reading-ended").hidden;
}

// What the sheet shows: the payment that one press has begun, the result when it is what the user
// waits for or has asked for, the order that needs a second press, or the basket.
function faceNow() {
  if (shop.placing || (shop.direct && shop.direct === shop.order)) {
    return "paying";
  }
  if (shop.front && shop.viewed) {
    return "result";
  }
  return shop.order ? "order" : "basket";
}

function faceTitle(face) {
  return { basket: "basket-title", order: "order-title" }[face] || "result-title";
}

function showFace() {
  const face = faceNow();
  for (const each of ["basket", "paying", "order", "result"]) {
    $(`${each}-face`).hidden = each !== face;
  }
  for (const title of ["basket-title", "order-title", "result-title"]) {
    $(title).hidden = title !== faceTitle(face);
  }
  $("result-wait").hidden = !$("result").hidden || !shop.watching;
  $("result-back").hidden = !shop.basket.length && !shop.order;
  if (face === "result" && $("basket").open && !$("result").hidden) {
    markSeen();
  }
  if (face === "basket" && $("basket").open) {
    shop.sight = talk.turns.length;
  }
  showNotice();
  showEarlier();
  showHeader();
}

// The user has the result before them: what it says of the payment is said nowhere else any more.
function markSeen() {
  for (const each of shop.unanswered.filter(({ found, order }) => found && order.order_id === shop.viewed)) {
    each.shown = newsKey(each);
  }
  if (shop.known) {
    shop.seen = shop.viewed;
    shop.unanswered = shop.unanswered.filter(({ found, order }) => !found || order.order_id !== shop.viewed);
  }
}

// What the header says of a payment, so that closing the sheet hides nothing of it.
function newsOf() {
  if (shop.unanswered.some(({ stage, found, quiet }) => stage !== SENT && !found && !quiet)) {
    return "Payment not known";
  }
  if (faceNow() === "paying" || shop.unanswered.some(({ stage }) => stage === SENT)) {
    return "Paying";
  }
  if (hasNews()) {
    const unread = shop.viewed === shop.latest ? "Paying" : ""; // an older order is only looked at
    return $("result").hidden ? unread : $("outcome-title").textContent;
  }
  return shop.order ? "Check your order" : "";
}

// The header's button: the basket's total, and before it what the user has to know of a payment.
// The sheet reads its result out itself; while it is closed, a status on the page says it once.
function showHeader() {
  const items = shop.basket.reduce((sum, { quantity }) => sum + quantity, 0);
  const news = newsOf();
  const total = items ? `Basket ${money(basketTotal())}` : "Basket";
  const count = items ? `, ${items} ${items === 1 ? "item" : "items"}` : ", empty";
  $("basket-link").replaceChildren(
    make("span", "news", news),
    make("span", "", news && items ? " · " : ""),
    make("span", "", news && !items ? "" : total),
    make("span", "unseen", count));
  $("basket-link").className = /^You paid/.test(news) ? "basket-link bad" : "basket-link";
  if (news !== shop.told) {
    shop.told = news;
    if (news && !$("basket").open) {
      $("basket-status").textContent = `${news}.`;
    }
  }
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

// A field to choose from `choices`, each as its value and its words.
function choice(name, choices) {
  return make("select", name, ...choices.map(([value, words]) => {
    const option = make("option", "", words);
    option.value = value;
    return option;
  }));
}

// The elements of a line are made once and then written to, so a control keeps the focus. A drink
// whose milk can be changed has its name without it, since the field beside it says it.
function basketLine(product) {
  const { product_id, option_id = null, price_cents } = product;
  const name = named(product);
  const { name: plain, options = [] } = shop.products.get(product_id) || {};
  const line = { product_id, option_id, name, price_cents, quantity: 0, marks: [], still: [] };
  line.select = choice("quantity", Array.from({ length: shop.mostOfOne }, (_, at) => [String(at + 1), String(at + 1)]));
  line.select.addEventListener("change", () => changeQuantity(line, Number(line.select.value)));
  const milks = options.some((each) => each.option_id === option_id) ? options : [];
  if (milks.length) {
    line.milk = choice("milk", milks.map((each) => [each.option_id, each.option_name]));
    line.milk.addEventListener("change", () =>
      changeMilk(line, product, milks.find((each) => each.option_id === line.milk.value)));
  }
  line.remove = make("button", "plain small", make("span", "", "Remove"), unseen(name));
  line.remove.type = "button";
  line.remove.addEventListener("click", () => removeByHand(line));
  line.keep = make("button", "plain small", make("span", "", "Keep it"), unseen(name));
  line.keep.type = "button";
  line.keep.addEventListener("click", () => keepAtLine(line));
  line.total = make("span", "line-total", "");
  line.notes = make("div", "marks");
  line.node = make("li", "line",
    make("div", "line-art", drawing(product)),
    make("div", "line-name", make("strong", "", milks.length ? plain : name), make("span", "hint", `${money(price_cents)} each`)),
    line.total,
    make("div", "line-do",
      ...(milks.length ? [make("label", "line-milk", make("span", "", "Milk"), unseen(`of ${name}`), line.milk)] : []),
      make("label", "line-quantity", make("span", "", "Quantity"), unseen(`of ${name}`), line.select),
      line.remove),
    line.notes);
  return line;
}

function showBasket() {
  shop.changes += 1;
  for (const line of shop.basket) {
    line.select.value = String(line.quantity);
    if (line.milk) {
      line.milk.value = line.option_id;
    }
    line.total.textContent = money(line.price_cents * line.quantity);
  }
  showNotes();
  const items = shop.basket.reduce((sum, { quantity }) => sum + quantity, 0);
  $("basket-empty").hidden = items > 0;
  $("order-form").hidden = !items;
  $("basket-total").textContent = money(basketTotal());
  $("order-button").textContent = `Pay ${money(basketTotal())}`;
  for (const id of ["undo", "undo-here"]) {
    $(id).hidden = !shop.before;
  }
  compareWithOrder();
  showFace();
  talk.turns.forEach(showChange);
  keepForReload();
}

// Have the browser keep the basket for this tab: of each line the product, the option and how many, and
// the username, but no name, price, address or order. What was sent to be paid may be paid when the page
// is loaded again, so it is not kept, from before the server can have read it until it is known that it
// started nothing. The old one goes first: if the new one is refused, nothing old comes back.
function keepForReload() {
  if (!shop.restored) {
    return;
  }
  const paying = [...shop.unsure.values()].flatMap(({ lines }) => lines);
  const rest = (line) => paying.filter((each) => isAlike(each, line)).reduce((left, { quantity }) => left - quantity, line.quantity);
  const lines = shop.basket
    .map((line) => ({ product_id: line.product_id, option_id: line.option_id ?? null, quantity: rest(line) }))
    .filter(({ quantity }) => quantity > 0);
  dropBasket();
  if (lines.length) {
    withTab((kept) => kept.setItem(BASKET, JSON.stringify({ user: $("who-name").textContent, lines })));
  }
}

// The order was sent to be paid, or it is known that it started nothing.
function setUnsure(order, isUnsure) {
  if (isUnsure) {
    shop.unsure.set(order.order_id, order);
  } else {
    shop.unsure.delete(order.order_id);
  }
  keepForReload();
}

// The lines that are kept, of `user` alone when one is given, or null when there are none that can be
// read: whoever uses this browser can have written them.
function keptBasket(user = null) {
  const isLine = (line) => typeof line.product_id === "string"
    && (line.option_id === null || typeof line.option_id === "string")
    && Number.isInteger(line.quantity) && line.quantity >= 1 && line.quantity <= shop.mostOfOne;
  return withTab((kept) => {
    const held = JSON.parse(kept.getItem(BASKET)); // what cannot be read throws, and `withTab` gives null
    return (user === null || held.user === user) && held.lines.every(isLine) ? held.lines : null;
  });
}

// Put the kept basket back once the menu is there, with its names and its prices. It is no change of the
// customer's: there is nothing to undo.
function restoreBasket() {
  if (shop.restored) {
    return;
  }
  const kept = keptBasket($("who-name").textContent) || [];
  const lines = kept.map((line) => onMenu(line)).filter(Boolean);
  shop.restored = true;
  const { cut } = putAll(lines);
  shop.before = null;
  showBasket();
  sayLeft(cut);
  if (lines.length < kept.length) {
    say("Something in your basket is not sold any more, so it was left out.");
  }
}

// The line as the menu has it today, to be put into the basket, or null when it is not sold any more.
function onMenu({ product_id: id, option_id: chosen, quantity }) {
  const product = shop.products.get(id);
  const option = product && product.options.find((each) => each.option_id === chosen);
  if (!product || (chosen && !option)) {
    return null;
  }
  const { product_id, name, price_cents, options } = product;
  return { product_id, name, price_cents, ...(option || options[0]), quantity, marks: [ASKED] };
}

// What is asked of a line that was added by hand, or "".
function askedAt(line) {
  return line.marks.includes(ASKED) ? keepWords(line) : "";
}

// What is to be checked of each line. What was refused in the talk is asked at the line, which has its
// own button to remove it, and on the page while such a product is what was added there last.
function showNotes() {
  for (const line of shop.basket) {
    const isGone = (mark) => mark === "milk" && line.marks.includes(REFUSED_MILK) && !refusedOf(line).includes("milk");
    const notes = line.marks.filter((mark) => mark in MARKS && !isGone(mark)).map((mark) => MARKS[mark]);
    const keep = askedAt(line);
    const told = [...notes, keep].join("\n");
    if (line.told !== told) { // or a button that has the focus would lose it
      line.told = told;
      line.notes.replaceChildren(...[...notes, ...(keep ? [keep] : [])].map((words) => make("p", "mark", words)), ...(keep ? [line.keep] : []));
      line.node.className = notes.length || keep ? "line to-check" : "line";
    }
  }
  const { asked } = shop;
  const words = asked && asked.before === shop.before ? askedAt(lineFor(asked.product)) : "";
  if (words && $("left-out").hidden) {
    $("basket-status").textContent = words; // it is refused only now; `addByHand` says more
  }
  $("left-out-text").textContent = words;
  $("left-out").hidden = !words;
}

// The customer has said that the line stays as it is: `settled` are its marks that this answers. What it has
// of what was refused is asked no more, as long as that is refused, and an undo of `before` does not bring
// it back.
function keep(line, settled = [], before = shop.before || []) {
  const kept = refusedOf(line).map((field) => KEPT[field]);
  for (const each of [line, ...before.filter((held) => held.line === line)]) {
    each.marks = [...new Set([...each.marks.filter((mark) => !settled.includes(mark)), ...kept])];
  }
  showNotes();
}

function keepAtLine(line) {
  keep(line);
  $("basket-status").textContent = `${line.name} stays in your basket.`;
  line.remove.focus(); // the button is gone
}

// What was kept of it is asked again when it is refused another time.
function forgetKept(field) {
  for (const each of [...shop.basket, ...(shop.before || [])]) {
    each.marks = each.marks.filter((mark) => mark !== KEPT[field]);
    const { line = each } = each;
    line.still = line.still.filter((one) => one !== field);
  }
}

// A new talk begins, and nothing is refused in it. The basket stays as it is, and so does what is asked
// of its lines and nobody has answered: `still` is what was refused of a line in the talk before.
function keepAsking() {
  const lines = new Set([...shop.basket, ...(shop.before || []).map(({ line }) => line)]);
  const open = [...lines].map((line) => [line, refusedOf(line).filter((field) => !line.marks.includes(KEPT[field])
    && (line.marks.includes(ASKED) || (field === "milk" && line.marks.includes(REFUSED_MILK))))]);
  Object.keys(KEPT).forEach(forgetKept);
  open.forEach(([line, fields]) => { line.still = fields; });
  shop.sight = -1; // no turn of the new talk has come after a look at the basket
}

// The line that a typed "yes" or "no" is about: that of the question on the page or, when the talk has
// not gone on since the basket was open, of the one in it. With more than one, only the customer can say.
function askedLines() {
  if (!$("left-out").hidden) {
    return [lineFor(shop.asked.product)];
  }
  return shop.sight === talk.turns.length ? shop.basket.filter(askedAt) : [];
}

// The marks of both, in their order.
function bothMarks(some, others) {
  return [...Object.keys(MARKS), REFUSED_MILK, ASKED, ...Object.values(KEPT)].filter((each) => some.includes(each) || others.includes(each));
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
    line.marks = bothMarks(line.marks, marks);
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

// Say what is not in the basket though it was asked for, or nothing. `prices` is said of an order
// placed again alone.
function sayLeft(text, prices = "") {
  for (const [id, words] of [["basket-left", text], ["basket-prices", prices]]) {
    $(id).textContent = words;
    $(id).hidden = !words;
  }
}

// Say what has just changed in the basket, and what of it was left out.
function announce(text, left = "", prices = "") {
  $("basket-status").textContent = `${text} Total ${money(basketTotal())}.`;
  sayLeft(left, prices);
}

function addByHand(product) {
  const [there, before, name] = [lineFor(product), asItIs(), named(product)];
  if (!put(product, 1, [ASKED])) {
    say(there ? `${mostOfOne()}: ${name} stays at ${there.quantity}.`
      : `${mostLines()}: remove one before you add ${name}.`);
    return;
  }
  shop.before = before;
  shop.asked = { product, before };
  say("");
  showBasket();
  announce(`${name} added: ${there ? there.quantity : 1} in your basket.`);
  $("basket-status").textContent += ` ${askedAt(lineFor(product))}`.trimEnd();
}

// Take out what was added last from the menu, or keep it: the focus goes back to its button there.
function backToMenu() {
  const { add, node } = shop.products.get(shop.asked.product.product_id);
  return node.hidden ? $("basket-link") : add;
}

function takeOutAsked() {
  undo(backToMenu());
}

function keepAsked() {
  const line = lineFor(shop.asked.product);
  keep(line);
  $("basket-status").textContent = `${line.name} stays in your basket.`;
  backToMenu().focus();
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
  say(""); // it is about the basket as it was
  shop.before = asItIs();
  line.quantity = quantity;
  line.marks = line.marks.filter((each) => each !== "quantity"); // the customer has chosen it now
  showBasket();
  announce(`${line.name}: ${quantity} in your basket.`);
}

// Give a line another milk. It is another line then (ADR 0014, Section 2), which joins the one that
// the basket has of it already, if there is room. The way back is `undo`, as for every change.
function changeMilk(line, product, milk) {
  const [before, there, chosen] = [asItIs(), lineFor({ ...line, ...milk }), { ...product, ...milk }];
  if (there && there.quantity + line.quantity > shop.mostOfOne) {
    line.milk.value = line.option_id;
    say(`${mostOfOne()}: ${line.name} stays as it is.`);
    return;
  }
  say("");
  const next = there || basketLine(chosen);
  const marks = line.marks.filter((each) => each !== "milk"); // the customer has chosen it now
  next.quantity += line.quantity;
  next.marks = bothMarks(next.marks, marks);
  next.still = [...new Set([...next.still, ...line.still])];
  shop.basket = there
    ? shop.basket.filter((each) => each !== line)
    : shop.basket.map((each) => (each === line ? next : each));
  shop.before = before;
  $("basket-lines").replaceChildren(...shop.basket.map(({ node }) => node));
  showBasket();
  announce(`${next.name}: ${next.quantity} in your basket.`);
  next.milk.focus();
}

function removeByHand(line) {
  const at = shop.basket.indexOf(line);
  say("");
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
  shop.unsure.delete(order.order_id); // `showBasket` keeps what is left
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
    const today = onMenu(line);
    if (today) {
      lines.push(today);
    } else {
      gone.push(named(line));
    }
  }
  const { added, cut } = putAll(lines);
  const left = gone.length ? `Not sold any more, so it was left out: ${listed(gone)}.` : "";
  const from = `from your order of ${clock(order.created_at)}`;
  if (shop.order !== shop.direct) {
    hideOrder(); // the customer wants another one
  }
  shop.front = false;
  showCheckout();
  announce(added.length
    ? `Added ${from}, at today's prices: ${someOf(added)}. Please check it.`
    : `Nothing was added ${from}.`,
  [left, cut].filter(Boolean).join(" "),
  added.length ? `Added ${from}, at today's prices. Please check it.` : "");
}

// --- the order, before it is paid ------------------------------------------------------------------

// What the sheet shows now, to hold the server's order against it.
function asShown() {
  const lines = shop.basket.map(({ product_id, option_id, quantity, price_cents }) => ({ product_id, option_id, quantity, price_cents }));
  return { lines, total: basketTotal(), recipient: $("recipient").value, changes: shop.changes };
}

// What of this order is not as the press on Pay had it, or "" when the server has stored just what
// the sheet showed at that press and nothing has changed since.
function whyNot(order, shown) {
  const now = asShown();
  if (now.changes !== shown.changes || now.recipient !== shown.recipient) {
    return CHANGED;
  }
  const stored = shown.lines.map((line) => order.lines.find((each) => isAlike(each, line)));
  if (order.lines.length !== shown.lines.length || stored.some((each, at) => !each || each.quantity !== shown.lines[at].quantity)) {
    return OTHERS;
  }
  const at = stored.findIndex((each, place) => each.price_cents !== shown.lines[place].price_cents);
  if (at >= 0) {
    return `${named(stored[at])} costs ${money(stored[at].price_cents)} now, not ${money(shown.lines[at].price_cents)}.`;
  }
  if (order.total_cents !== shown.total) {
    return `The total is ${money(order.total_cents)} now, not ${money(shown.total)}.`;
  }
  return order.recipient === shown.recipient ? "" : "The receipt would go to another address than the one you typed.";
}

// Whether an earlier payment keeps the press from confirming a new order: one that is not known to
// have started, or one that did and of which the user has not seen what there is to know.
function isHeld() {
  return busy.has($("confirm-button")) || untold().length > 0 || shop.unanswered.some((each) => !each.found || !each.shown);
}

function showOrder(order, why) {
  shop.order = order;
  shop.why = why;
  $("order-why").textContent = why;
  $("order-lines").replaceChildren(...order.lines.map((line) =>
    row("", named(line), String(line.quantity), money(line.price_cents), money(line.line_cents))));
  $("order-total").textContent = money(order.total_cents);
  $("order-recipient").textContent = order.recipient;
  $("order-expiry").textContent = clock(order.expires_at);
  $("confirm-button").textContent = `Pay ${money(order.total_cents)}`;
  $("order").hidden = false;
  warn();
  compareWithOrder();
}

// Take the order off the screen, unless another one than `which` has replaced it there. That does not
// stop a payment that it may have started. What was dismissed beside it is said again, since a new order
// would be a second payment: it holds the next press until the user has looked, now without this order.
function hideOrder(which = shop.order) {
  if (which === shop.order) {
    for (const each of shop.unanswered.filter(({ order }) => order === which)) {
      each.quiet = false;
    }
    shop.order = null;
    $("order").hidden = true;
    warn(); // it does not speak of an order that is gone as if it could be confirmed
  }
}

// Say it when the basket is not what the order on the screen holds. The basket may change while the
// order waits, so what was said of it at the press is said only while it is so.
function compareWithOrder() {
  const of = (lines) => lines.map(({ product_id, option_id, quantity }) => `${product_id} ${option_id ?? ""} ${quantity}`).sort().join();
  const differs = Boolean(shop.order) && of(shop.order.lines) !== of(shop.basket);
  $("order-changed").hidden = !differs;
  // One of the two is enough to say that the basket has changed.
  $("order-why").hidden = !shop.why || (shop.why === CHANGED && differs) || (shop.why === OTHERS && !differs);
}

// Say it when the result on the screen is not that of the order asked for last. Before the first
// order of this page there is nothing to take it for.
function labelResult() {
  $("result-earlier").hidden = !shop.ordered || !shop.viewed || shop.viewed === shop.latest;
}

// The press on "Pay $4.60": have the server make the order, and confirm it at once if it is the one
// that the sheet showed. Any other order is left on the screen, for the user to confirm or not.
async function placeOrder() {
  const shown = asShown();
  const mine = {};
  shop.placing = mine;
  shop.front = false;
  shop.ordered = true;
  shop.latest = "";
  $("paying-text").textContent = `Paying ${money(shown.total)}`;
  labelResult();
  hideOrder();
  warn(); // what was the latest order's confirmation is an earlier one's from here on
  bringFace();
  const lines = shown.lines.map(({ price_cents, ...line }) => line); // no price leaves the page
  let held = false;
  try {
    const order = await api("POST", "/api/orders", { lines, recipient: shown.recipient });
    shop.latest = order.order_id;
    const why = whyNot(order, shown);
    held = Boolean(why) || isHeld();
    shop.placing = null;
    shop.direct = held ? null : order;
    showOrder(order, why);
    if (held) {
      bringFace();
    }
  } catch (error) {
    // Whether or not the server has stored it, an order that nobody confirms charges nothing.
    throw passes(error) ? new Refused(error.status, "order_unanswered") : error;
  } finally {
    if (shop.placing === mine) { // not that of the next user
      shop.placing = null;
      showFace();
      bringFace();
    }
    if (maybeStarted()) {
      await first(readOrders); // the search has ended: the list may know the payment by now
    }
  }
  if (!held) {
    // With the button of the order itself, so that no other press confirms it meanwhile. There was
    // no wait since the order was compared, so it is that order and that basket.
    during($("confirm-button"), confirmOrder);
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
  const mine = before || { order, stage: SENT, read: false, found: false, shown: "" };
  mine.quiet = false; // what becomes of this press is said
  if (!before) {
    shop.unanswered.push(mine);
    warn(); // from here on the payment may have started
  }
  // What an older list said of no orders and no charges may not be so any more: the next one says.
  $("orders-none").hidden = true;
  $("statement-none").hidden = true;
  setUnsure(order, true);
  try {
    await api("POST", `/api/orders/${order.order_id}/confirm`);
  } catch (error) {
    if (passes(error) && error.code !== "busy") {
      const search = lookFor(mine); // the answer was lost, not the payment: it may have started
      showUnpaid(order);
      await search;
      return;
    }
    if (error.code === "not_confirmable" || error.code === "not_found") {
      // It can start no payment any more. Whether it has started one, the list says: one press
      // orders the same basket again, so "already paid" is not left for the user to find out.
      Object.assign(mine, { refused: true, read: false });
      hideOrder(order);
      bringFace();
      try {
        await readOrders();
      } finally {
        mine.stage = LEFT;
        warn(); // `recognise` has settled it, or will with the next list that is read
      }
    } else if (!before && !mine.found) {
      setUnsure(order, false);
      settle(mine);
    }
    showUnpaid(order);
    if (!isLatest(order) && !endsSession(error)) {
      // Another order is shown by now, or is being made.
      say(`Your earlier order of ${money(order.total_cents)}: ${messageOf(error)}`);
      return;
    }
    throw error;
  }
  hideOrder(order);
  takeOut(order);
  // It stays among them until the user has seen what became of it: another order may be shown.
  Object.assign(mine, { stage: LEFT, found: true, lost: false });
  watch(order.order_id, true);
}

// The press that made this order did not get it paid: show the order itself, whose button confirms
// it and no other. An order that is gone, or is another user's by now, changes nothing here.
function showUnpaid(order) {
  if (shop.direct === order) {
    shop.direct = null;
    showFace();
    bringFace();
  }
}

// Whether a confirmation has no answer and its payment was not found: it may have started one, also when
// the notice of it was dismissed.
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

// What there is to know of a payment that has started, to tell whether the user has seen just that.
function newsKey({ status = "started", charges = 0 }) {
  return charges > 1 ? `charged ${charges}` : status;
}

// The payments that did start and of which the user has not seen what is known by now: not the one
// whose result the sheet shows, or shows as soon as it is opened.
function untold() {
  return shop.unanswered.filter((each) =>
    each.found && each.shown !== newsKey(each) && !(shop.front && shop.viewed === each.order.order_id));
}

// Keep what is known by now of a payment that has started: its status, and how often it was
// charged, or `undefined` while that was not read since the status is what it is.
function learn(order, charges) {
  for (const each of shop.unanswered.filter((one) => one.found && one.order.order_id === order.order_id)) {
    const holds = each.status === statusOf(order) || each.charges > 1; // no charge is taken back
    each.charges = charges ?? (holds ? each.charges : undefined);
    each.status = statusOf(order);
  }
}

function startedSentence({ order, status = "started", charges }) {
  const which = `Your ${isLatest(order) ? "" : "earlier "}payment of ${money(order.total_cents)}`;
  if (charges > 1) {
    return `${which} was charged ${often(charges)}: you paid ${paidMore(order.total_cents, charges)}.`;
  }
  if (status === "interrupted") {
    return `${which} has started, and it is not known yet how it ends.`;
  }
  if (!isOver(status)) {
    return `${which} has started.`;
  }
  if (charges === undefined) {
    return `${which} has ended.`;
  }
  if (status === "run_complete" && charges) {
    return `${which} went through.`;
  }
  return `${which} failed, ${charges ? "but your card was charged" : "and your card was not charged"}.`;
}

function sentenceOf({ order, stage, read, found, lost, ...known }) {
  const earlier = !isLatest(order);
  const which = `The shop did not answer when you paid ${money(order.total_cents)}${earlier ? " earlier" : ""}`;
  if (found) {
    return lost ? `${which}, but that payment did start: it is among your orders.` : startedSentence({ order, ...known });
  }
  if (earlier) {
    return `${which}. That payment may have started: look at your orders before you pay again.`;
  }
  if (stage === SEARCHED) {
    return "The shop did not answer. Your payment may have started: this page is looking for it.";
  }
  const seen = read ? "it is not among your orders so far" : "your orders could not be read";
  const next = order === shop.order
    ? "Paying this order again cannot start a second payment."
    : "Leaving the order does not stop a payment: look at your orders before you pay again.";
  return `The shop did not answer, so your payment may have started: ${seen}. ${next}`;
}

// Say it of every confirmation whose answer was lost, and of a payment that started without the user
// having seen it, beside whatever else is on the page, until its payment is shown, or the user says
// to have looked. That is offered once the page does not look for a payment any more. What
// `showEarlier` says of a payment is not said here too.
function showNotice() {
  const known = $("basket").open && faceNow() === "order" ? [] : untold();
  const told = shop.unanswered.filter((each) => (each.found ? known.includes(each) : each.stage !== SENT && !each.quiet));
  const text = told.map(sentenceOf).join(" ");
  write("unanswered-text", text);
  $("unanswered").hidden = !text;
  $("unanswered-seen").hidden = told.some((each) => !each.found && each.stage === SEARCHED && isLatest(each.order));
}

// Say beside the button that pays the order what is known by now of a payment before it: that may
// become known, or change, while the order is shown.
function showEarlier() {
  const before = shop.order ? shop.unanswered.filter(({ order }) => order !== shop.order) : [];
  const text = [
    before.some((each) => !each.found) ? OPEN : "",
    ...untold().filter((each) => before.includes(each)).map(startedSentence),
  ].filter(Boolean).join(" ");
  write("order-earlier-text", text);
  $("order-earlier").hidden = !text;
}

// Show what has changed in what is known of the confirmations.
function warn() {
  // The order says that nothing was charged only while no confirmation of it was sent, or once
  // the answer said that nothing was started, which takes the confirmation out of the list.
  const mine = shop.unanswered.find((each) => each.order === shop.order);
  $("order-uncharged").hidden = Boolean(mine);
  if (shop.order) {
    $("confirm-button").textContent = `${mine && mine.stage === SENT ? "Paying" : "Pay"} ${money(shop.order.total_cents)}`;
  }
  showFace();
}

// Read the list until it shows the payment of `lost`, a confirmation without an answer, or until
// LOOKS reads have not. A user who shows that payment ends the search, and so does a new order,
// after which `placeOrder` reads the list once more: what is then found is an earlier payment,
// which `warn` names and which is not put on the screen in place of the new order's.
async function lookFor(lost) {
  const latest = () => shop.unanswered.includes(lost) && isLatest(lost.order);
  lost.lost = true;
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
    say("The shop did not answer, but your payment did start.");
    watch(lost.order.order_id, true);
  }
}

// Find the payments of the confirmations that have no answer in the list that was just read. An
// order starts at most one payment, so its id alone decides. The latest order's own answer is waited
// for, unless it was lost; that of an earlier one is not, since another order may be paid beside it.
function recognise(orders) {
  const waits = ({ stage, refused, order }) => stage === SENT && !refused && isLatest(order);
  for (const each of shop.unanswered.filter((one) => !one.found && !waits(one))) {
    each.found = orders.some((one) => one.order_id === each.order.order_id && one.run);
    each.read = !each.found;
    if (each.found) {
      Object.assign(each, { stage: LEFT, quiet: false });
      hideOrder(each.order);
      takeOut(each.order);
    }
  }
  // An order that was refused as paid or too old, and has no payment, cannot start one any more.
  shop.unanswered.filter((each) => each.refused && each.read).forEach(({ order }) => setUnsure(order, false));
  shop.unanswered = shop.unanswered.filter((each) => !(each.refused && each.read));
  const taken = takeUp(orders);
  orders.forEach((order) => learn(order));
  warn();
  if (taken && !shop.ordered) {
    shop.latest = taken.order_id;
    watch(taken.order_id, false);
  }
}

// The page may have been loaded again in the middle of a payment. By the first list after that, take up
// each payment that has not ended or did so since the load, and later each whose confirmation was still
// on its way, as if this page had confirmed them: it says how they end. Give the newest of them. Who had
// to log in first is told of what has not ended alone: the page may have stood there for long.
function takeUp(orders) {
  const isKnown = (order) => shop.bought.has(order.order_id) || shop.unanswered.some((each) => each.order.order_id === order.order_id);
  const isFirst = !shop.loaded;
  shop.loaded = true;
  const isFresh = Date.now() - performance.timeOrigin < FRESH_MS;
  const isLeft = (order) => (isFirst
    ? !ended(order) || (state.session === 1 && new Date(order.run.ended_at) > performance.timeOrigin)
    : shop.sentBefore.includes(order.order_id));
  const taken = orders.filter((order) => order.run && !isKnown(order) && isLeft(order));
  shop.unanswered.push(...taken.map((order) => ({ order, stage: LEFT, read: true, found: true, shown: "" })));
  shop.sentBefore = orders
    .filter((order) => !order.run && isFresh && (isFirst || shop.sentBefore.includes(order.order_id)))
    .map((order) => order.order_id);
  return taken.at(-1);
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
  $("result-why").hidden = !title.startsWith("You paid");
  $("result-why").href = `/operations#order=${order.order_id}`; // `operations.js` opens it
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
    shop.seen = "";
    $("result").hidden = true;
    $("result-more").open = false;
  }
  if (focus && !shop.order) {
    shop.front = true; // an order that waits for its second press is not pushed aside
  }
  shop.known = false;
  shop.watching = true;
  shop.waited = 0;
  $("reading-ended").hidden = true;
  labelResult();
  $("result-unread").hidden = true;
  showFace();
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
      learn(order, order.ledger.filter(({ service }) => service === "payments").length);
      known = ended(order);
      shop.known = known;
      $("result-unread").hidden = true;
      showFace();
      if (unread && focus) {
        unread = false; // once: a later try does not take the focus back from the user
        if (shop.front) {
          bringFace(); // it stays where it is while another order is shown
        }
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
        if (shop.front && $("result").hidden) {
          shop.front = false; // or the sheet would show nothing
          showFace();
          bringFace();
        }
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
  showFace();
}

// The user asks for what the page has stopped reading. The button goes, so the focus moves on to
// where the answer will stand: the result, or the list when no result is on the screen.
async function readAgain() {
  $("reading-ended").hidden = true;
  shop.waited = 0;
  if (shop.viewed && !shop.known && !shop.watching) {
    watch(shop.viewed, false);
  }
  if ($("result").hidden) {
    showOrdersSheet();
  } else {
    shop.front = true;
    showCheckout();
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
    const read = watch(order.order_id, true);
    shop.front = true;
    showCheckout();
    return read;
  });
  const again = make("button", "plain small", make("span", "", "Again"), unseen(`what you ordered at ${clock(order.created_at)}`));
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
  shop.going = !confirmed.every(ended) || shop.sentBefore.length > 0;
  if (!shop.going || !shop.follower) {
    $("reading-ended").hidden = true; // it is known how each has ended, or the page reads again
  }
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
    showFace();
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
  orders.forEach((order) => learn(order, shop.charges.get(order.order_id) || 0));
  warn();
  showOrders(orders); // an order that was charged twice says so
  // The result on the screen may have been given up while its payment was going.
  if (!shop.known && !shop.watching && orders.some((each) => each.order_id === shop.viewed && ended(each))) {
    watch(shop.viewed, false);
  }
}

// --- what each control does, and what goes with the user --------------------------------------------

onSubmit($("order-form"), $("order-button"), placeOrder);
onSubmit($("confirm-form"), $("confirm-button"), confirmOrder);

// The second click of a double click on "Pay $4.60" is no second press: by then the order may stand
// where the basket was, with its own button under the pointer. The browser counts the clicks.
$("confirm-button").addEventListener("click", (event) => {
  if (event.detail > 1) {
    event.preventDefault();
  }
});

$("undo").addEventListener("click", () => undo($("basket-link")));
$("undo-here").addEventListener("click", () => undo($("basket-title")));

$("cancel").addEventListener("click", () => {
  hideOrder();
  bringFace();
});

$("basket-link").addEventListener("click", openBasket);
$("orders-link").addEventListener("click", openOrders);
$("unanswered-orders").addEventListener("click", openOrders);
$("order-earlier-orders").addEventListener("click", openOrders);
for (const [button, sheet] of [["basket-close", "basket"], ["result-done", "basket"], ["orders-close", "orders-sheet"]]) {
  $(button).addEventListener("click", () => $(sheet).close());
}
$("result-back").addEventListener("click", () => {
  shop.front = false;
  showFace();
  bringFace();
});
// Whether the mouse or a finger is on the dimmed page beside a sheet. To the browser that is the dialog
// itself, and so are the sheet's scroll bar and what is empty in it, so the place counts as well. A key
// that presses a button and a choice in a list have no place of their own, but they are on that button
// and that list.
function isBeside(sheet, { target, clientX, clientY }) {
  const { left, top, right, bottom } = sheet.getBoundingClientRect();
  return target === sheet && (clientX < left || clientX >= right || clientY < top || clientY >= bottom);
}

for (const sheet of ["basket", "orders-sheet"]) {
  // What is left of a double click on the button that has opened the sheet does nothing in it, whatever
  // the sheet has where the button was: its Close in a narrow window, the place beside it in a wide one.
  for (const kind of ["mousedown", "click"]) {
    $(sheet).addEventListener(kind, (event) => {
      if (justOpened && event.detail > 1) {
        event.stopImmediatePropagation();
        event.preventDefault();
      } else {
        justOpened = false;
      }
    }, { capture: true });
  }
  // A click beside it closes it. The press must have begun there too: who selects a text in it may let
  // the mouse go outside.
  let began = false;
  $(sheet).addEventListener("pointerdown", (event) => {
    began = isBeside($(sheet), event);
  });
  $(sheet).addEventListener("click", (event) => {
    if (began && isBeside($(sheet), event)) {
      $(sheet).close();
    }
    began = false;
  });
  // However it was closed, also with the Escape key: what is said must not stay behind in it.
  $(sheet).addEventListener("close", () => {
    placeNotices();
    showFace();
    // The browser gives the focus back to what opened the sheet, but not when that is gone.
    if (document.activeElement === document.body && !$("signed-in").hidden) {
      $("basket-link").focus({ preventScroll: true });
    }
  });
}

$("left-out-away").addEventListener("click", takeOutAsked);
$("left-out-keep").addEventListener("click", keepAsked);

$("read-again").addEventListener("click", () => during($("read-again"), readAgain));

// A confirmation that was only just sent stays: its answer may still be lost. So does, without a word, the
// one of the order that is still there to be paid.
$("unanswered-seen").addEventListener("click", () => {
  for (const each of shop.unanswered.filter(({ stage }) => stage !== SENT)) {
    if (!each.found && each.order === shop.order) {
      each.quiet = true;
      warn();
    } else {
      settle(each);
    }
  }
  if ($("unanswered").hidden) { // and the button with it
    $($("basket").open ? faceTitle(faceNow()) : $("orders-sheet").open ? "orders-title" : "basket-link").focus();
  }
});

// `forgetTalk` comes first: `showBasket` shows the basket in each turn of the talk that is left.
function forgetCheckout() {
  $("basket").close();
  $("orders-sheet").close();
  placeNotices();
  shop.basket = [];
  shop.before = null;
  shop.restored = false; // what is kept is `app.js`'s to drop, or the same user's after a reload
  shop.unsure = new Map();
  shop.asked = null;
  shop.sight = -1;
  shop.placing = null;
  shop.direct = null;
  shop.front = false;
  shop.seen = "";
  shop.told = "";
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
  shop.sentBefore = [];
  shop.why = "";
  hideOrder();
  labelResult();
  sayLeft("");
  for (const id of ["basket-lines", "order-lines", "orders", "statement", "result-steps"]) {
    $(id).replaceChildren();
  }
  for (const id of ["result", "result-unread", "reading-ended", "orders-none", "statement-table", "statement-none", "statement-double"]) {
    $(id).hidden = true;
  }
  for (const id of [
    "basket-status", "paying-text", "order-why", "order-total", "order-recipient", "order-expiry", "confirm-button", "outcome-title",
    "outcome-text", "result-details", "statement-total", "statement-double",
  ]) {
    $(id).textContent = "";
  }
  $("recipient").value = "";
  showBasket();
}
