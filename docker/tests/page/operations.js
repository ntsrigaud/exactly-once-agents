// The scenarios of the operations page (`src/eoa/app/static/operations.js`), with what its server
// holds. `../page_harness.js` runs this file, and all that is declared there can be used here.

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

before({
  without_a_session_the_operations_page_leads_to_the_login() {
    replies["GET /api/session"] = [401, { error: "unauthenticated" }];
  },
  a_link_opens_the_order_that_it_names() {
    runs(...THREE());
    view.location.hash = "#order=o1";
  },
  the_order_of_a_link_waits_for_the_login() {
    replies["GET /api/session"] = [401, { error: "unauthenticated" }];
    runs(...THREE());
    view.location.hash = "#order=o2";
  },
  a_tab_that_the_shop_opened_keeps_no_copy_of_the_basket() {
    view.name = "eoa-operations"; // the browser gave it a copy of what the shop's tab keeps
    view.sessionStorage.setItem("eoa-basket", "{}");
  },
  the_shop_s_own_tab_keeps_its_basket_until_the_logout() {
    view.name = "eoa-shop"; // its address was changed by hand
    view.sessionStorage.setItem("eoa-basket", "{}");
  },
});
const THREE = () => [ran(1, "both", "T4"), ran(2, "none", "T3"), ran(3, "both", "none")];

scenarios({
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

  // "See what happened" in the shop: a tab that is new, and then the same one.
  async a_link_opens_the_order_that_it_names() {
    const story = (kind) => assert.deepEqual(sentencesOf("story"), TABLE_8[kind].map(sentence));
    story("T4 both");
    assert.equal(focused, $("story-title"));
    assert.match(listed()[2], /shown below/);
    assert.equal(view.location.hash, "", "the same link can be pressed again");
    // It stays open as one that was chosen here does, and the focus is the user's from then on.
    focused = $("fix-none");
    await settled();
    assert.equal(focused, $("fix-none"));
    await arrivesAt("#order=o2");
    story("T3 none");
    assert.equal(focused, $("story-title"));
    // The same link once more, after another order was opened.
    await opens(0);
    story("none both");
    focused = null;
    await arrivesAt("#order=o2");
    story("T3 none");
    assert.equal(focused, $("story-title"));
    // An order that was paid just now is found, and as the newest one it gives way to the next.
    runs(...THREE(), ran(4, "none", "T4"));
    await arrivesAt("#order=o4");
    story("T4 none");
    runs(...THREE(), ran(4, "none", "T4"), ran(5, "both", "none"));
    await settled();
    story("none both");
  },

  async a_link_to_what_is_not_there_shows_the_page_as_before() {
    await sees(...THREE());
    const before = sentencesOf("story");
    for (const hash of ["#order=o9", "#order=", "#order=o1&x=<img>", "#top"]) {
      focused = $("read-again");
      const reads = asked(COMPARISON).length;
      await arrivesAt(hash);
      assert.ok(asked(COMPARISON).length > reads);
      assert.deepEqual(sentencesOf("story"), before, hash);
      assert.equal(focused, $("read-again"), hash);
      assert.equal($("message").hidden, true);
    }
    assert.ok(!sent.some(({ name }) => /o9|img/.test(name)), "nothing is asked for an order of nobody's");
    // Nor is it opened later, when the user has gone on.
    runs(...THREE(), ran(9, "none", "T4"), ran(10, "both", "none"));
    await settled();
    assert.deepEqual(sentencesOf("story"), PLAIN.map(sentence));
    assert.equal(focused, $("read-again"));
  },

  async the_order_of_a_link_waits_for_the_login() {
    assert.equal(focused, null);
    await logsIn("alice");
    assert.deepEqual(sentencesOf("story"), TABLE_8["T3 none"].map(sentence));
    assert.equal(focused, $("story-title"));
    // Of a reading that the application did not answer, nothing is lost.
    replies[COMPARISON] = LOST;
    await arrivesAt("#order=o1");
    assert.deepEqual(sentencesOf("story"), TABLE_8["T3 none"].map(sentence));
    await sees(...THREE());
    assert.deepEqual(sentencesOf("story"), TABLE_8["T4 both"].map(sentence));
  },

  // The shop names an order by the time it was made (`checkout.js`: "Order of ..."). It is confirmed
  // and paid some seconds later, so those times alone would not lead from one page to the other.
  async a_tab_that_the_shop_opened_keeps_no_copy_of_the_basket() {
    assert.equal(view.sessionStorage.getItem("eoa-basket"), null);
  },

  async the_shop_s_own_tab_keeps_its_basket_until_the_logout() {
    assert.equal(view.sessionStorage.getItem("eoa-basket"), "{}");
    await logsOut();
    assert.equal(view.sessionStorage.getItem("eoa-basket"), null);
  },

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

  async an_order_of_an_earlier_day_has_its_date_on_the_operations_page() {
    await sees(ran(1, "none", "T4"));
    const date = /(?:Dec.*26|26.*Dec).*2026/;
    assert.match(listed()[0], date);
    assert.match(textsOf($("story"), "story-about")[0], date);
    const [first, second] = textsOf($("story"), "step-time");
    assert.match(first, date);
    assert.equal(second, "+0.4 s", "counted from the first one");
  },

  async an_order_is_called_paid_only_when_it_was_charged() {
    const about = () => textsOf($("story"), "story-about")[0];
    await sees(ran(1, "both", "none", { status: "run_failed", steps: ["started", "failed"] }));
    assert.match(about(), /confirmed at \S.* \d+:01:00/, "with its date");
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
    assert.match(about(), /paid at \S.* \d+:05:00/);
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
});
