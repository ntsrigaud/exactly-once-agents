"use strict";

// The operations page (ADR 0013, Section 8): what the user's next order will meet, their orders
// beside the charges, one order step by step, and two orders side by side. It uses what `app.js`,
// loaded before it, declares.
//
// The page invents nothing. A setting is shown as chosen once the server has answered so; the
// sentences of the steps and of the notes are the server's, word for word; and why a customer paid
// once or twice is said only when the steps prove it (`whyOf`).

// A tab that the shop has opened begins with a copy of what the browser keeps for the shop's tab. That
// copy would grow old, and hold what is paid by then: it goes. The shop's own tab keeps its basket.
if (window.name !== "eoa-shop") {
  dropBasket();
}

// The shop's link here finds this tab by its name.
window.name = "eoa-operations";

const SETTINGS = "/api/operations/settings";
const LOOKS = 90; // how often in a row the page is read again without finding anything new

Object.assign(MESSAGES, {
  consent_required: "The text about what is stored has changed since you created this account, so no choice can be stored for it. You can delete the account in the shop, at the end of its page, and register again, where you read and agree to the new text.",
});

// What a failure does to an order, in the middle of a sentence.
const FAILURES = {
  none: "no failure is chosen",
  T4: "the agent crashes just after the payment",
  T3: "the payment's reply is lost",
};

// The names of the choices, as they stand beside them on the page.
const CHOICES = {
  fix: {
    none: "Fix off",
    both: "Fix on",
  },
  next_fault: {
    none: "No failure",
    T4: "The agent crashes just after the payment",
    T3: "The payment's reply is lost",
  },
};

// The steps that are not as in an order that goes well: the look and the word of each mark.
const STEP_MARKS = {
  crashed: ["bad", "failure"],
  reply_lost: ["bad", "failure"],
  failed: ["bad", "failure"],
  charged_again: ["bad", "charged again"],
  result_known: ["good", "the fix"],
  payment_found: ["good", "the fix"],
};

const NOTHING = { opened: "", pair: null };
const BY_ITSELF = { opened: null, pair: null };

const ops = {
  settings: null, // as the server answered last; null while they are not known
  wanted: new Map(), // the choices that were not sent yet: the value of each setting, by its name
  saving: null, // the one loop that sends them; without it, no choice waits
  sending: null, // the choice that is on its way to the server, as its name and its value
  changes: 0, // counts the changes sent and answered: an older reading is not shown
  follower: null, // the one loop that reads the page again
  whole: false, // whether it is to read the steps of ended orders again too
  last: "", // what the last reading found
  compared: null, // the comparison, as it was read last
  placed: new Map(), // each order as the shop shows it, by its id: its products and its time
  told: new Map(), // the timelines that were read, by the order's id
  shown: NOTHING, // the ids of the order that is open and of the two that stand side by side
  // For each of those that the user chose by hand, what the page would have shown by itself then
  // (`offered`); null where the page itself chose, which goes on with what is newer.
  byHand: BY_ITSELF,
  linked: "", // the id of the order that a link of the shop named, until the orders were read
  items: new Map(), // the elements of each order of the list, by its id
  made: new Map(), // what each part of the page was last made from, by the id of its element
};

// Make the part of the page in `id` anew only when `from`, what it is made from, has changed: the
// focus and a selected text in it stay.
function remake(id, from, elements) {
  const key = JSON.stringify(from);
  if (ops.made.get(id) !== key) {
    ops.made.set(id, key);
    $(id).replaceChildren(...elements());
  }
}

// --- what happens to the next order ---------------------------------------------------------------

function onOff(fix) {
  return fix === "none" ? "off" : "on";
}

function nextOrder({ fix, next_fault: fault }) {
  const next = `The next order you pay in the shop: the fix is ${onOff(fix)}, and ${FAILURES[fault]}.`;
  return fault === "none" ? next : `${next} The orders after it: the fix stays ${onOff(fix)}, and ${FAILURES.none}.`;
}

// Mark what the server has, whatever the user has just clicked on.
function showSettings() {
  for (const id of ["fix-both", "fix-none"]) {
    $(id).checked = ops.settings !== null && ops.settings.fix === $(id).value;
  }
  for (const id of ["fault-none", "fault-crash", "fault-reply"]) {
    $(id).checked = ops.settings !== null && ops.settings.next_fault === $(id).value;
  }
  write("next-order", ops.settings ? nextOrder(ops.settings) : "What is chosen is not known just now.");
  $("saving").hidden = !ops.saving;
}

// Send what was chosen, and what is chosen meanwhile after it, one choice at a time and each alone:
// a failure that an order has used up since does not come back with a change of the fix. Of two
// choices for the same setting that wait, the last one counts. The first one that fails ends it:
// those that wait are given up, and the page names them. So no choice waits once this has ended.
// A second click on the choice that is on its way sends nothing: an order that is confirmed between
// the two would otherwise use the failure up, and find it chosen again.
async function choose({ name, value }) {
  if (ops.sending && !ops.wanted.has(name) && ops.sending.name === name && ops.sending.value === value) {
    showSettings();
    return;
  }
  ops.wanted.delete(name);
  ops.wanted.set(name, value);
  if (ops.saving) {
    showSettings();
    return;
  }
  const mine = {};
  ops.saving = mine;
  say("");
  try {
    while (ops.saving === mine && ops.wanted.size) { // what waits may be the next user's by now
      await sendNext();
    }
  } catch (error) {
    if (ops.saving === mine) { // otherwise the page is another user's, or nobody's, since
      throw error;
    }
  } finally {
    if (ops.saving === mine) {
      ops.saving = null;
      showSettings();
      follow(); // the next order is paid soon
    }
  }
}

async function sendNext() {
  const mine = ops.saving;
  const [[name, value]] = ops.wanted;
  ops.wanted.delete(name);
  ops.sending = { name, value };
  showSettings();
  ops.changes += 1;
  try {
    ops.settings = await api("PATCH", SETTINGS, { [name]: value });
    ops.sending = null;
    ops.changes += 1;
    return;
  } catch (error) {
    if (ops.saving !== mine) {
      throw error;
    }
    ops.sending = null;
    ops.changes += 1;
    ops.follower = null; // what it may have to say would take the place of what is said here
    if (passes(error)) {
      // The answer was lost, not always the choice. Only the server knows: `follow` reads it.
      ops.settings = null;
      showSettings();
      say(`“${CHOICES[name][value]}” was not answered, so it may be stored or not. What is marked as chosen is read from the application again.`);
    } else {
      await explain(error);
    }
  }
  if (ops.saving === mine && ops.wanted.size) {
    const unsent = [...ops.wanted].map(([each, wish]) => `“${CHOICES[each][wish]}”`);
    ops.wanted.clear();
    say(`${$("message").textContent} ${unsent.join(" and ")} ${unsent.length === 1 ? "was" : "were"} not sent.`);
  }
}

// --- the orders beside their charges ----------------------------------------------------------------

function ordersOf(count) {
  return `${count} ${count === 1 ? "order" : "orders"}`;
}

function comparedWords({ rows, not_ended: going }) {
  const over = rows.filter((row) => row.over_cents > 0);
  const none = rows.filter((row) => row.as_expected === false && row.charges === 0).length;
  const ended = rows.length - going;
  const words = [];
  if (over.length) {
    const cents = over.reduce((sum, row) => sum + row.over_cents, 0);
    words.push(`${over.length} of ${ordersOf(ended)} ${over.length === 1 ? "was" : "were"} charged more than once: ${money(cents)} too much.`);
  }
  if (none) {
    words.push(`${ordersOf(none)} ${none === 1 ? "was" : "were"} not charged.`);
  }
  if (ended && !words.length) {
    words.push(ended === 1 ? "1 order was charged exactly once." : `Each of the ${ordersOf(ended)} was charged exactly once.`);
  }
  if (going) {
    words.push(`${ordersOf(going)} ${going === 1 ? "has" : "have"} not ended yet and ${going === 1 ? "is" : "are"} not counted.`);
  }
  return words.join(" ");
}

// The look and the words of how often an order was charged.
function chargedWords({ as_expected: expected, charges, over_cents: over }) {
  if (expected === null) {
    return ["", "not ended yet"];
  }
  if (charges > 1) {
    return ["bad", `charged ${often(charges)}: ${money(over)} too much`];
  }
  return charges === 1 ? ["good", "charged once"] : ["bad", "not charged"];
}

function howOf({ fix, fault }) {
  return `Fix ${onOff(fix)}. ${fault === "none" ? "No failure" : `Failure chosen: ${FAILURES[fault]}`}.`;
}

function linesOf({ order_id: id }) {
  const order = ops.placed.get(id);
  return order ? someOf(order.lines) : "";
}

// The time by which the shop names the order, so that a person finds it on both pages: when it was
// made. It was confirmed and paid some seconds later.
function timeInShop({ order_id: id, started_at: confirmed }) {
  const order = ops.placed.get(id);
  return clock(order ? order.created_at : confirmed);
}

// The elements of an order are made once: only its status and its mark change.
function orderItem(row) {
  const show = make("button", "plain small", make("span", "", "Show"), unseen(`the steps of the order of ${timeInShop(row)}`));
  show.type = "button";
  show.addEventListener("click", () => {
    say("");
    chooseShown("opened", row.order_id);
    showOrders();
    goTo($("story-title"));
    return follow();
  });
  const badge = make("span", "badge", "");
  const open = make("span", "open", "shown below");
  const node = make("li", "past",
    make("div", "past-what",
      make("strong", "", linesOf(row)),
      make("span", "hint", `${timeInShop(row)}, ${money(row.total_cents)}. ${howOf(row)}`)),
    open,
    badge,
    show);
  return { node, badge, open };
}

function showCompared() {
  const { rows, orders, charges, expected_cents: expected, charged_cents: charged } = ops.compared;
  $("orders-none").hidden = rows.length > 0;
  $("compared").hidden = rows.length === 0;
  write("compared-text", comparedWords(ops.compared));
  write("sum-orders", String(orders));
  write("sum-charges", String(charges));
  write("sum-expected", money(expected));
  write("sum-charged", money(charged));
  for (const row of rows) {
    if (!ops.items.has(row.order_id)) {
      ops.items.set(row.order_id, orderItem(row));
    }
    const { node, badge, open } = ops.items.get(row.order_id);
    const [kind, words] = chargedWords(row);
    node.className = `past ${kind}`.trim();
    badge.textContent = words;
    open.textContent = row.order_id === ops.shown.opened ? "shown below" : "";
  }
  const newestFirst = rows.map((row) => row.order_id).reverse();
  remake("orders", newestFirst, () => newestFirst.map((id) => ops.items.get(id).node));
}

// --- an order, step by step ----------------------------------------------------------------------------

function countOf(told, ...names) {
  return told.steps.filter(({ step }) => names.includes(step)).length;
}

function chargesOf(told) {
  return countOf(told, "charged", "charged_again");
}

function paidWords(told, total) {
  const charges = chargesOf(told);
  if (charges > 1) {
    return `The customer was charged ${often(charges)} for one order: ${paidMore(total, charges)}.`;
  }
  if (charges === 1) {
    return `The customer was charged once, ${money(total)}.`;
  }
  return isOver(told.status) ? "The customer was not charged." : "The customer is not charged yet.";
}

// In one sentence, what went wrong and what the customer paid. It is said only when every part of
// it stands in the timeline: the failure that was chosen, that it happened, that the agent was
// started again (or never stopped), and the step that tells how the fix kept, or its absence did
// not keep, the agent from paying again. A note says that a record is missing: then it is not said.
function whyOf(told, total) {
  const has = (name) => countOf(told, name) === 1;
  const [on, charges] = [told.fix !== "none", chargesOf(told)];
  if (told.notes.length || (on ? charges !== 1 : charges < 2)) {
    return "";
  }
  let what = "";
  if (told.fault === "T4" && told.restarts === 1 && has("crashed") && has("restarted") && (!on || has("result_known"))) {
    what = "The agent crashed just after the payment and was started again";
  }
  if (told.fault === "T3" && told.restarts === 0 && has("reply_lost") && !countOf(told, "crashed") && (!on || has("payment_found"))) {
    what = "The payment's reply was lost";
  }
  if (!what) {
    return "";
  }
  return on
    ? `${what}, and because the fix was on, the customer was still charged once: ${money(total)}.`
    : `${what}, and because the fix was off, the agent paid again: the customer was charged ${paidMore(total, charges)}.`;
}

// A step's time: the first one's by the clock, the others' from there. A step that is concluded
// (ADR 0013, Section 8) has none, and the page says so in plain words.
function timeOf({ at }, start) {
  if (at === null) {
    return "worked out from the other steps";
  }
  return at === start ? clock(at) : `+${((new Date(at) - new Date(start)) / 1000).toFixed(1)} s`;
}

function stepItem(step, at, start, marked) {
  const [kind, word] = STEP_MARKS[step.step] || ["", ""];
  const marks = [marked ? "first difference" : "", word].filter(Boolean);
  return make("li", `step ${kind}${marked ? " first" : ""}`.trim(),
    make("span", "step-number", String(at + 1)),
    make("div", "step-what",
      make("p", "step-text", step.text),
      ...marks.map((mark) => make("span", mark === word ? "badge" : "badge badge-first", mark))),
    make("span", step.at === null ? "step-time worked-out" : "step-time", timeOf(step, start)));
}

// When the card was charged first, or, as long as no charge is known, when the order was confirmed.
function whenOf(row, told) {
  const paid = told && told.steps.find(({ step }) => step === "charged");
  return paid ? `paid at ${clock(paid.at)}` : `confirmed at ${clock(row.started_at)}`;
}

// Everything of one order: what was bought and what it met, what the customer sees, why, and the
// steps, of which the one at `first` is marked.
function storyOf(row, told, first) {
  const about = make("div", "story-about",
    make("p", "", make("strong", "", linesOf(row)), make("span", "", `. Order of ${timeInShop(row)}, ${money(row.total_cents)}, ${whenOf(row, told)}.`)),
    make("p", "hint", howOf(row)));
  if (!told) {
    return [about, make("p", "hint", "The steps of this order are being read.")];
  }
  const charges = chargesOf(told);
  const good = charges === 1 && told.status === "run_complete";
  const kind = charges > 1 || (isOver(told.status) && !good) ? "bad" : "good";
  const why = whyOf(told, row.total_cents);
  const start = told.steps.length ? told.steps[0].at : null;
  const concluded = told.steps.some(({ at }) => at === null);
  return [
    about,
    make("div", `outcome ${isOver(told.status) || charges > 1 ? kind : ""}`.trim(),
      make("p", "outcome-label", "What the customer sees in the shop"),
      make("p", "outcome-title", titleOf(told.status, charges)),
      make("p", "", paidWords(told, row.total_cents))),
    make("div", "story-why", ...(why ? [make("p", "why", why)] : [])),
    make("ol", "steps", ...told.steps.map((step, at) => stepItem(step, at, start, at === first))),
    make("div", "story-notes",
      ...told.notes.map(({ text }) => make("p", "note", text)),
      ...(concluded ? [make("p", "hint", "A step that is worked out has no time of its own, because no record says when it happened. It follows from the order's other records, once the order has ended.")] : [])),
  ];
}

function showStory(id, row, first = null) {
  const told = ops.told.get(row.order_id);
  remake(id, [row, linesOf(row), timeInShop(row), told, first], () => storyOf(row, told, first));
}

function rowOf(id) {
  return ops.compared.rows.find((row) => row.order_id === id);
}

function showOpened() {
  const row = rowOf(ops.shown.opened);
  $("story-none").hidden = Boolean(row);
  if (!row) {
    return;
  }
  showStory("story", row);
  const told = ops.told.get(row.order_id);
  if (told && told.steps.length) {
    const { length } = told.steps;
    write("story-status", isOver(told.status)
      ? `${titleOf(told.status, chargesOf(told))}. ${whyOf(told, row.total_cents) || paidWords(told, row.total_cents)}`
      : `Step ${length}: ${told.steps[length - 1].text}`);
  }
}

// --- two orders side by side -------------------------------------------------------------------------------

// Where two timelines differ first: the index of the step, -1 when they are equal, and null while
// an order has not ended. Until then the steps it lacks may still come, and a concluded step may
// come before one that is there. A timeline that ends early differs at the step it does not have.
function firstDifference(one, other) {
  if (!isOver(one.status) || !isOver(other.status)) {
    return null;
  }
  const most = Math.max(one.steps.length, other.steps.length);
  for (let at = 0; at < most; at += 1) {
    if (one.steps[at]?.text !== other.steps[at]?.text) {
      return at;
    }
  }
  return -1;
}

// The last order with this fix and this failure, or nothing.
function lastWith(rows, fix, fault) {
  return rows.filter((row) => row.fix === fix && row.fault === fault).at(-1);
}

// The latest two orders with the same failure, one with the fix off and one with it on. Of the two
// failures it is the one whose pair has the newer order.
function latestPair(rows) {
  const pairs = ["T4", "T3"].map((fault) => [lastWith(rows, "none", fault), lastWith(rows, "both", fault)])
    .filter(([off, on]) => off && on)
    .sort((one, other) => Math.max(...one.map((row) => rows.indexOf(row))) - Math.max(...other.map((row) => rows.indexOf(row))));
  if (!pairs.length) {
    return null;
  }
  const [off, on] = pairs.at(-1);
  return { off: off.order_id, on: on.order_id };
}

function howToMake(fix, fault) {
  return `choose “${CHOICES.fix[fix]}” and “${CHOICES.next_fault[fault]}” above, then pay an order in the shop.`;
}

function missingWords(rows) {
  const there = rows.filter(({ fault }) => fault !== "none").at(-1);
  if (!there) {
    return `This part needs two orders with the same failure, one paid with the fix off and one with the fix on. For the first, ${howToMake("none", "T4")}`;
  }
  const { fix, fault } = there;
  const other = fix === "none" ? "both" : "none";
  return `You have an order with the fix ${onOff(fix)} and this failure chosen: ${FAILURES[fault]}. One with the fix ${onOff(other)} and the same failure is missing: ${howToMake(other, fault)}`;
}

// Whether a part of an ended order's record is missing. Every note says so but the one on a failure
// that was not seen. The steps that are missing may be the whole of a difference, or hide one.
function isPartial({ status, notes }) {
  return isOver(status) && notes.some(({ code }) => code !== "failure_not_seen");
}

function differenceWords(off, on, at) {
  const words = [];
  if (off.fault !== on.fault) {
    words.push("For these two orders different failures were chosen, so not only the fix can make them differ.");
  }
  const partial = [[off, "the order with the fix off"], [on, "the order with the fix on"]]
    .filter(([told]) => isPartial(told));
  if (partial.length) {
    const whose = partial.length === 2 ? "both orders" : partial[0][1];
    words.push(`The record of ${whose} is incomplete, so the steps of the two cannot be compared. What could be read of each stands below.`);
  } else if (at === null) {
    words.push("The first difference is marked once both orders have ended.");
  } else if (at === -1) {
    words.push("The two orders went through the same steps.");
  } else {
    const step = (told) => (told.steps[at] ? `“${told.steps[at].text}”` : "it had ended before.");
    words.push(`The two orders differ first at step ${at + 1}. With the fix off: ${step(off)} With the fix on: ${step(on)}`);
  }
  return words.join(" ");
}

function showChoice(id, fix, value) {
  const rows = ops.compared.rows.filter((row) => row.fix === fix).reverse();
  remake(id, rows.map((row) => row.order_id), () => rows.map((row) => {
    const failure = row.fault === "none" ? "no failure" : FAILURES[row.fault];
    const option = make("option", "", `${timeInShop(row)}, ${money(row.total_cents)}: ${failure}`);
    option.value = row.order_id;
    return option;
  }));
  $(id).value = value;
}

function showPair() {
  const { pair } = ops.shown;
  $("pair").hidden = !pair;
  $("pair-missing").hidden = Boolean(pair);
  if (!pair) {
    write("pair-missing", missingWords(ops.compared.rows));
    write("difference", "");
    return;
  }
  showChoice("pair-off", "none", pair.off);
  showChoice("pair-on", "both", pair.on);
  const [off, on] = [ops.told.get(pair.off), ops.told.get(pair.on)];
  const at = off && on && !isPartial(off) && !isPartial(on) ? firstDifference(off, on) : null;
  showStory("story-off", rowOf(pair.off), at);
  showStory("story-on", rowOf(pair.on), at);
  write("difference", off && on ? differenceWords(off, on, at) : "");
}

for (const [id, side] of [["pair-off", "off"], ["pair-on", "on"]]) {
  $(id).addEventListener("change", () => {
    chooseShown("pair", { ...ops.shown.pair, [side]: $(id).value });
    showOrders();
    return follow();
  });
}

// --- what is newer than what the user chose --------------------------------------------------------------

// What the page shows when the user has not chosen: the order that was confirmed last, and the
// latest pair.
function offered(rows) {
  return { opened: rows.length ? rows.at(-1).order_id : "", pair: latestPair(rows) };
}

function isSame(one, other) {
  return JSON.stringify(one) === JSON.stringify(other);
}

// The user chose what `part` shows, so it stays when an order is paid. What was newer before and
// was not looked at is still newer than this choice.
function chooseShown(part, chosen) {
  const now = offered(ops.compared.rows)[part];
  const before = isSame(chosen, now) ? null : ops.byHand[part];
  ops.shown = { ...ops.shown, [part]: chosen };
  ops.byHand = { ...ops.byHand, [part]: before ?? now };
}

function showNewer() {
  const now = offered(ops.compared.rows);
  const isNewer = (part) => ops.byHand[part] !== null
    && !isSame(now[part], ops.byHand[part]) && !isSame(now[part], ops.shown[part]);
  const [order, pair] = [isNewer("opened"), isNewer("pair")];
  write("newer-order", order ? `There is a newer order, the one of ${timeInShop(rowOf(now.opened))}. The one you chose stays open.` : "");
  write("newer-pair", pair ? "With a newer order there is a newer pair to compare. The two you chose stay." : "");
  $("show-newer").hidden = !order;
  $("show-newer-pair").hidden = !pair;
}

for (const [id, part, title] of [["show-newer", "opened", "story-title"], ["show-newer-pair", "pair", "pair-title"]]) {
  $(id).addEventListener("click", () => {
    ops.shown = { ...ops.shown, [part]: offered(ops.compared.rows)[part] };
    ops.byHand = { ...ops.byHand, [part]: null };
    showOrders();
    goTo($(title));
    return follow();
  });
}

// --- reading the page again -------------------------------------------------------------------------

function showOrders() {
  showCompared();
  showOpened();
  showPair();
  showNewer();
}

// Whether the steps of an order are to be read (again): those of an order that has ended do not
// change, unless the agent host was away when they were read.
function isUnread(id) {
  const told = ops.told.get(id);
  return ops.whole || !told || !isOver(told.status) || told.notes.some(({ code }) => code === "events_unavailable");
}

// Read everything on the page and show it, unless another reading has begun since. It gives
// whether anything has changed.
async function look(mine) {
  const { changes } = ops;
  const [settings, compared, { orders }] = await readOwn(SETTINGS, "/api/operations/comparison", "/api/orders");
  if (ops.follower !== mine) {
    return false;
  }
  if (changes === ops.changes) {
    ops.settings = settings;
  }
  showSettings();
  // A newly paid order is the one to look at, unless the user chose another one by hand, or came for
  // one of their orders with a link.
  const now = offered(compared.rows);
  const linked = compared.rows.some(({ order_id: id }) => id === ops.linked) ? ops.linked : "";
  const opened = linked || (ops.byHand.opened === null ? now.opened : ops.shown.opened);
  const pair = ops.byHand.pair === null ? now.pair : ops.shown.pair;
  const ids = [...new Set([opened, ...(pair ? [pair.off, pair.on] : [])])].filter(Boolean);
  const unread = ids.filter(isUnread);
  const told = unread.length ? await readOwn(...unread.map((id) => `/api/operations/orders/${id}/timeline`)) : [];
  if (ops.follower !== mine) {
    return false;
  }
  told.forEach((each) => ops.told.set(each.order_id, each));
  Object.assign(ops, { compared, shown: { opened, pair }, whole: false, linked: "" });
  if (linked) { // the newest one is what the page shows by itself
    ops.byHand = { ...ops.byHand, opened: linked === now.opened ? null : ops.byHand.opened ?? now.opened };
  }
  ops.placed = new Map(orders.map((order) => [order.order_id, order]));
  showOrders();
  if (linked) {
    goTo($("story-title"));
  }
  write("reading", compared.not_ended
    ? "An order has not ended yet. Its steps appear here as they happen."
    : "This page reads your orders again every 2 seconds.");
  const found = JSON.stringify([settings, compared, ids.map((id) => ops.told.get(id))]);
  const changed = found !== ops.last;
  ops.last = found;
  return changed;
}

function going() {
  return ops.compared !== null && ops.compared.not_ended > 0;
}

// Say that the page is not read any more, with the reason when there is one to give here.
function saysStopped(reason) {
  write("reading", `This page has stopped reading${reason}. What it shows may be out of date.`);
}

// Read the page again and again, since an order is paid on another page and runs by itself. It
// ends after LOOKS readings without anything new, or on a refusal, and the page says so.
async function follow() {
  const mine = {};
  ops.follower = mine;
  let left = LOOKS;
  let failed = false; // whether the last reading was not answered
  while (left > 0) {
    left -= 1;
    try {
      if (await look(mine)) {
        left = LOOKS;
      }
      failed = false;
    } catch (error) {
      if (ops.follower !== mine) {
        return;
      }
      if (!passes(error)) {
        ops.follower = null;
        saysStopped("");
        await explain(error);
        return;
      }
      failed = true;
      write("reading", "The application cannot be reached just now. This page keeps trying, and what it shows may be out of date.");
    }
    if (ops.follower !== mine) {
      return;
    }
    const running = going() && ops.compared.rows.some(({ status }) => status === "started");
    await pause(running ? POLL_MS : POLL_SLOW_MS);
    if (ops.follower !== mine) {
      return;
    }
  }
  ops.follower = null;
  saysStopped(failed
    ? ": the application could not be reached"
    : `: nothing has changed for a while${going() ? ", and an order has still not ended" : ""}`);
}

function readAgain() {
  ops.whole = true;
  return follow();
}

// --- what each control does, and what `app.js` calls --------------------------------------------------

// "See what happened" in the shop names its order after the `#`, which no server hears of. It goes from
// the address at once, so that the same link can be pressed again. `look` opens the order when it is one
// of the user's, also after a login; any other id changes nothing.
function takeLink() {
  const [, id = ""] = window.location.hash.match(/^#order=([\w-]+)$/) || [];
  if (id) {
    ops.linked = id;
    window.history.replaceState(null, "", window.location.pathname);
  }
  return Boolean(id);
}
takeLink();
window.addEventListener("hashchange", () => (takeLink() && state.csrf ? follow() : null));

// What the server has stays marked while another choice is on its way. Somebody who then goes back
// to it clicks on what is marked: a browser reports that as a click, also from the keyboard, but
// not as a change.
for (const id of ["fix-both", "fix-none", "fault-none", "fault-crash", "fault-reply"]) {
  $(id).addEventListener("click", () => choose($(id)));
}
$("read-again").addEventListener("click", readAgain);

// An order was perhaps paid in the shop's tab while this one was not looked at.
document.addEventListener("visibilitychange", () => (document.hidden || !state.csrf ? null : readAgain()));

function forgetOperations() {
  Object.assign(ops, {
    settings: null,
    saving: null,
    sending: null,
    follower: null,
    whole: false,
    last: "",
    compared: null,
    shown: NOTHING,
    byHand: BY_ITSELF,
  });
  for (const held of [ops.wanted, ops.placed, ops.told, ops.items, ops.made]) {
    held.clear();
  }
  showSettings();
  for (const id of ["orders", "story", "story-off", "story-on", "pair-off", "pair-on"]) {
    $(id).replaceChildren();
  }
  for (const id of ["orders-none", "compared", "story-none", "pair", "pair-missing", "show-newer", "show-newer-pair"]) {
    $(id).hidden = true;
  }
  for (const id of [
    "next-order", "reading", "compared-text", "sum-orders", "sum-charges", "sum-expected", "sum-charged",
    "story-status", "pair-missing", "difference", "newer-order", "newer-pair",
  ]) {
    $(id).textContent = "";
  }
}

start({
  welcome: async () => {},
  forget: forgetOperations,
  show: async () => {
    follow();
  },
  unsettled: () => "",
});
