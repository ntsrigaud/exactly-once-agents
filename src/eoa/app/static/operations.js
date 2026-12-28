"use strict";

// The operations page (ADR 0013, Section 8): what the user's next order will meet, their orders
// beside the charges, one order step by step, and two orders side by side. It uses what `app.js`,
// loaded before it, declares.
//
// The page invents nothing. A setting is shown as chosen once the server has answered so; the
// sentences of the steps and of the notes are the server's, word for word; and why a customer paid
// once or twice is said only when the steps prove it (`whyOf`).

// The shop's link here finds this tab by its name.
window.name = "eoa-operations";

const SETTINGS = "/api/operations/settings";
const LOOKS = 90; // how often in a row the page is read again without finding anything new

Object.assign(MESSAGES, {
  consent_required: "The text about what is stored has changed since you created this account, so no choice can be stored for it. You can delete the account in the shop, at the end of its page, and register again, where you read and agree to the new text.",
  choice_unanswered: "Your choice was not answered. What is marked as chosen was read again since: that is what counts.",
  choice_unknown: "Your choice was not answered, and what is chosen cannot be read just now.",
});

// What a failure does to an order, in the middle of a sentence.
const FAILURES = {
  none: "no failure is chosen",
  T4: "the agent crashes just after the payment",
  T3: "the payment's reply is lost",
};

// The names of the choices, as they stand beside them on the page.
const CHOICES = {
  none: "Fix off",
  both: "Fix on",
  T4: "The agent crashes just after the payment",
  T3: "The payment's reply is lost",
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

const ops = {
  settings: null, // as the server answered last; null while they are not known
  wanted: {}, // the choices that were not sent yet
  saving: null, // the one loop that sends them
  changes: 0, // counts the changes sent and answered: an older reading is not shown
  follower: null, // the one loop that reads the page again
  left: 0, // how often it still does
  whole: false, // whether it is to read the steps of ended orders again too
  last: "", // what the last reading found
  compared: null, // the comparison, as it was read last
  lines: new Map(), // the products of each order, by its id
  told: new Map(), // the timelines that were read, by the order's id
  newest: "", // the id of the order that was confirmed last
  shown: NOTHING, // the ids of the order that is open and of the two that stand side by side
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

// --- what the next order meets --------------------------------------------------------------------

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

// Send what was chosen, and what is chosen meanwhile after it: the last choice is the one that
// stays. Only the field that was chosen is sent, so a failure that an order has used up since does
// not come back with a change of the fix.
async function choose(change) {
  Object.assign(ops.wanted, change);
  if (ops.saving) {
    showSettings();
    return;
  }
  const mine = {};
  ops.saving = mine;
  showSettings();
  say("");
  try {
    while (Object.keys(ops.wanted).length) {
      const body = ops.wanted;
      ops.wanted = {};
      ops.changes += 1;
      const settings = await api("PATCH", SETTINGS, body);
      ops.changes += 1;
      ops.settings = settings;
      showSettings();
    }
  } catch (error) {
    if (ops.saving !== mine) {
      return; // the session has ended here, and what is on the page is another user's
    }
    ops.wanted = {};
    ops.changes += 1;
    await (passes(error) ? readSettings() : explain(error));
  } finally {
    if (ops.saving === mine) {
      ops.saving = null;
      showSettings();
      ops.left = LOOKS; // the next order is paid soon
      if (!ops.follower) {
        follow();
      }
    }
  }
}

// The answer to a choice was lost, not always the choice: only the server knows.
async function readSettings() {
  ops.settings = null;
  try {
    [ops.settings] = await readOwn(SETTINGS);
    say(MESSAGES.choice_unanswered);
  } catch (error) {
    await explain(passes(error) ? new Refused(error.status, "choice_unknown") : error);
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
  return `Fix ${onOff(fix)}. ${fault === "none" ? "No failure" : `Failure: ${FAILURES[fault]}`}.`;
}

function linesOf(row) {
  return someOf(ops.lines.get(row.order_id) || []);
}

// The elements of an order are made once: only its status and its mark change.
function orderItem(row) {
  const show = make("button", "plain small", make("span", "", "Show"), unseen(`the steps of the order of ${clock(row.started_at)}`));
  show.type = "button";
  show.addEventListener("click", () => {
    say("");
    ops.shown = { ...ops.shown, opened: row.order_id };
    showOrders();
    goTo($("story-title"));
    return follow();
  });
  const badge = make("span", "badge", "");
  const open = make("span", "open", "shown below");
  const node = make("li", "past",
    make("div", "past-what",
      make("strong", "", linesOf(row)),
      make("span", "hint", `${clock(row.started_at)}, ${money(row.total_cents)}. ${howOf(row)}`)),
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
// has none.
function timeOf({ at }, start) {
  if (at === null) {
    return "concluded";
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
    make("span", "step-time", timeOf(step, start)));
}

// Everything of one order: what was bought and what it met, what the customer sees, why, and the
// steps, of which the one at `first` is marked.
function storyOf(row, told, first) {
  const about = make("div", "story-about",
    make("p", "", make("strong", "", linesOf(row)), make("span", "", `. ${money(row.total_cents)}, paid at ${clock(row.started_at)}.`)),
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
      ...(concluded ? [make("p", "hint", "“Concluded”: no record holds this step. It follows from the others, once the order has ended.")] : [])),
  ];
}

function showStory(id, row, first = null) {
  const told = ops.told.get(row.order_id);
  remake(id, [row, linesOf(row), told, first], () => storyOf(row, told, first));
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
  return `choose “${CHOICES[fix]}” and “${CHOICES[fault]}” above, then pay an order in the shop.`;
}

function missingWords(rows) {
  const there = rows.filter(({ fault }) => fault !== "none").at(-1);
  if (!there) {
    return `This part needs two orders with the same failure, one paid with the fix off and one with the fix on. For the first, ${howToMake("none", "T4")}`;
  }
  const { fix, fault } = there;
  const other = fix === "none" ? "both" : "none";
  return `You have an order with the fix ${onOff(fix)} and this failure: ${FAILURES[fault]}. One with the fix ${onOff(other)} and the same failure is missing: ${howToMake(other, fault)}`;
}

function differenceWords(off, on, at) {
  const words = [];
  if (off.fault !== on.fault) {
    words.push("These two orders had different failures, so not only the fix makes them differ.");
  }
  if (at === null) {
    words.push("The first difference is marked once both orders have ended.");
  } else if (at === -1) {
    words.push("The two orders went through the same steps.");
  } else {
    const step = (told) => (told.steps[at] ? `“${told.steps[at].text}”` : "it had ended before.");
    words.push(`The two orders differ first at step ${at + 1}. With the fix off: ${step(off)} With the fix on: ${step(on)}`);
    if ([...off.notes, ...on.notes].some(({ code }) => code === "events_unavailable" || code === "events_incomplete")) {
      words.push("A record of one of them is missing, so they may differ only in what could be read.");
    }
  }
  return words.join(" ");
}

function showChoice(id, fix, value) {
  const rows = ops.compared.rows.filter((row) => row.fix === fix).reverse();
  remake(id, rows.map((row) => row.order_id), () => rows.map((row) => {
    const failure = row.fault === "none" ? "no failure" : FAILURES[row.fault];
    const option = make("option", "", `${clock(row.started_at)}, ${money(row.total_cents)}: ${failure}`);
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
  const at = off && on ? firstDifference(off, on) : null;
  showStory("story-off", rowOf(pair.off), at);
  showStory("story-on", rowOf(pair.on), at);
  write("difference", off && on ? differenceWords(off, on, at) : "");
}

for (const [id, side] of [["pair-off", "off"], ["pair-on", "on"]]) {
  $(id).addEventListener("change", () => {
    ops.shown = { ...ops.shown, pair: { ...ops.shown.pair, [side]: $(id).value } };
    showPair();
    return follow();
  });
}

// --- reading the page again -------------------------------------------------------------------------

function showOrders() {
  showCompared();
  showOpened();
  showPair();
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
  // A newly paid order is the one to look at, whatever was opened before it.
  const newest = compared.rows.length ? compared.rows.at(-1).order_id : "";
  const shown = newest === ops.newest ? ops.shown : { opened: newest, pair: latestPair(compared.rows) };
  const { opened, pair } = shown;
  const ids = [...new Set([opened, ...(pair ? [pair.off, pair.on] : [])])].filter(Boolean);
  // The steps of an order that has ended do not change: they are read once.
  const unread = ids.filter((id) => ops.whole || !ops.told.has(id) || !isOver(ops.told.get(id).status));
  const told = unread.length ? await readOwn(...unread.map((id) => `/api/operations/orders/${id}/timeline`)) : [];
  if (ops.follower !== mine) {
    return false;
  }
  told.forEach((each) => ops.told.set(each.order_id, each));
  Object.assign(ops, { compared, newest, shown, whole: false });
  ops.lines = new Map(orders.map((order) => [order.order_id, order.lines]));
  showOrders();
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

// Read the page again and again, since an order is paid on another page and runs by itself. It
// ends after LOOKS readings without anything new, and the page says so.
async function follow() {
  const mine = {};
  ops.follower = mine;
  ops.left = LOOKS;
  while (ops.left > 0) {
    ops.left -= 1;
    try {
      if (await look(mine)) {
        ops.left = LOOKS;
      }
    } catch (error) {
      if (ops.follower !== mine) {
        return;
      }
      if (!passes(error)) {
        ops.follower = null;
        await explain(error);
        return;
      }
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
  write("reading", `This page has stopped reading: nothing has changed for a while${going() ? ", and an order has still not ended" : ""}. What it shows may be out of date.`);
}

function readAgain() {
  ops.whole = true;
  return follow();
}

// --- what each control does, and what `app.js` calls --------------------------------------------------

for (const id of ["fix-both", "fix-none"]) {
  $(id).addEventListener("change", () => choose({ fix: $(id).value }));
}
for (const id of ["fault-none", "fault-crash", "fault-reply"]) {
  $(id).addEventListener("change", () => choose({ next_fault: $(id).value }));
}
$("read-again").addEventListener("click", readAgain);

// An order was perhaps paid in the shop's tab while this one was not looked at.
document.addEventListener("visibilitychange", () => (document.hidden || !state.csrf ? null : readAgain()));

function forgetOperations() {
  Object.assign(ops, {
    settings: null,
    wanted: {},
    saving: null,
    follower: null,
    whole: false,
    last: "",
    compared: null,
    newest: "",
    shown: NOTHING,
  });
  for (const held of [ops.lines, ops.told, ops.items, ops.made]) {
    held.clear();
  }
  showSettings();
  for (const id of ["orders", "story", "story-off", "story-on", "pair-off", "pair-on"]) {
    $(id).replaceChildren();
  }
  for (const id of ["orders-none", "compared", "story-none", "pair", "pair-missing"]) {
    $(id).hidden = true;
  }
  for (const id of [
    "next-order", "reading", "compared-text", "sum-orders", "sum-charges", "sum-expected", "sum-charged",
    "story-status", "pair-missing", "difference",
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
