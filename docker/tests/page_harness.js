"use strict";

// Runs the application's page script (src/eoa/app/static/app.js) in Node.js, on a small
// stand-in for the browser's document and for the server, and checks one scenario of it.
// test_app_page_script.py starts it: node page_harness.js <app.js> <elements.json> <scenario>.
// elements.json is the page's own elements with an id, as [{id, tag, attrs}].

const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const [script, elements, scenario] = process.argv.slice(2);
const MARKUP = '<img src=x onerror="alert()">';
const EXPIRES = "2026-12-26T10:10:00+00:00";

class Element {
  constructor(tag, attrs = {}) {
    this.tag = tag;
    this.hidden = "hidden" in attrs;
    this.checked = "checked" in attrs;
    this.disabled = false;
    this.value = attrs.value || "";
    this.className = attrs.class || "";
    this.children = [];
    this.text = "";
    this.writes = 0; // how often its text was written: a live region is read out each time
    this.listeners = {};
  }
  get textContent() {
    return this.children.length ? this.children.map((each) => each.textContent).join(" ") : this.text;
  }
  set textContent(value) {
    this.children = [];
    this.text = String(value);
    this.writes += 1;
  }
  // Whatever writes markup fails the scenario.
  set innerHTML(value) {
    throw new Error(`markup was written: ${value}`);
  }
  append(...given) {
    this.children.push(...given);
  }
  replaceChildren(...given) {
    this.text = "";
    this.children = given;
  }
  addEventListener(kind, listener) {
    this.listeners[kind] = listener;
  }
  focus() {
    focused = this;
  }
  fire(kind) {
    return this.listeners[kind]({ preventDefault() {} });
  }
}

let focused = null;
const byId = {};
for (const { id, tag, attrs } of elements ? JSON.parse(fs.readFileSync(elements, "utf8")) : []) {
  byId[id] = new Element(tag, attrs);
}
const $ = (id) => {
  assert.ok(byId[id], `no element ${id}`);
  return byId[id];
};

// The server: the replies a scenario sets by "<method> <path>", and every request it was sent.
const sent = [];
const replies = {
  "GET /api/session": [200, { username: "alice", csrf: "c5rf", expires_at: EXPIRES }],
  "GET /api/runs": [200, { runs: [] }],
  "GET /api/consent": [200, { version: "2", text: "the text" }],
  "POST /api/proposals": [200, proposal()],
};

async function fetch(path, options) {
  const name = `${options.method} ${path}`;
  sent.push({ name, headers: options.headers, body: options.body && JSON.parse(options.body) });
  let reply = replies[name];
  assert.ok(reply, `no reply for ${name}`);
  if (typeof reply === "function") {
    reply = await reply();
  }
  if (reply instanceof Error) {
    throw reply;
  }
  const [status, body] = reply;
  return { ok: status < 400, status, json: async () => body };
}

function proposal(more = {}) {
  return { proposal_id: "p1", amount_cents: 1250, recipient: "ada@example.org", expires_at: EXPIRES, ...more };
}

// The run app-1 is the one of the proposal p1; any other is of a proposal of its own.
function run(more = {}, charges = 1, emails = 1) {
  const entry = (service, tool) => (_, at) => ({ service, tool, effect_id: at + 1, committed_at: EXPIRES });
  return {
    run_id: "app-1",
    proposal_id: more.run_id ? `the proposal of ${more.run_id}` : "p1",
    status: "run_complete",
    fix: "both",
    fault: "none",
    restarts: 0,
    started_at: EXPIRES,
    ended_at: EXPIRES,
    amount_cents: 1250,
    recipient: "ada@example.org",
    ledger: [
      ...Array.from({ length: charges }, entry("payments", "payments.charge")),
      ...Array.from({ length: emails }, entry("email", "email.send")),
    ],
    ...more,
  };
}

const settled = async () => {
  for (let at = 0; at < 50; at += 1) {
    await new Promise((done) => setImmediate(done));
  }
};
const asked = (name) => sent.filter((each) => each.name === name);
const CONFIRM = "POST /api/proposals/p1/confirm";

async function withProposal() {
  $("request-text").value = "Charge 12.50 dollars to ada@example.org";
  await $("request-form").fire("submit");
  await settled();
}

function serveRun(shown) {
  replies[CONFIRM] = [202, { run_id: shown.run_id }];
  replies[`GET /api/runs/${shown.run_id}`] = [200, shown];
  replies["GET /api/runs"] = [200, { runs: [shown] }];
}

// A reply the scenario gives later, with `answer`.
function later(name) {
  const held = {};
  replies[name] = () => new Promise((done) => { held.answer = done; });
  return held;
}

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

// The server's payments become `runs`, the oldest first; the page does not know it yet.
function answersWith(...runs) {
  for (const each of runs) {
    replies[`GET /api/runs/${each.run_id}`] = [200, each];
  }
  replies["GET /api/runs"] = [200, { runs }];
}

// The user's payments become `runs`; the page lists the newest first.
async function lists(...runs) {
  answersWith(...runs);
  await logsIn("alice");
}

async function shows(line) {
  $("payments").children[line].children[6].children[0].fire("click");
  await settled();
}

const outcome = () => [$("outcome-title").textContent, $("outcome-text").textContent];

// What the page says of the confirmations that were not answered; nothing when it says nothing.
const warned = () => ($("unanswered").hidden ? "" : $("unanswered-text").textContent);

const LOST = new TypeError("Failed to fetch");
const NO_RUNS = [200, { runs: [] }];

// The confirmation of p1 is not answered, and the page looks for its payment in vain.
async function losesConfirmation() {
  replies["POST /api/proposals"] = [200, proposal()];
  await withProposal();
  replies[CONFIRM] = LOST;
  await $("confirm-form").fire("submit");
  await settled();
}

// The next request is answered with the proposal p2, of $20.00.
async function asksForAnother() {
  replies["POST /api/proposals"] = [200, proposal({ proposal_id: "p2", amount_cents: 2000 })];
  await withProposal();
}

const SCENARIOS = {
  async confirms_what_is_shown() {
    await withProposal();
    assert.deepEqual(asked("POST /api/proposals")[0].body, { text: "Charge 12.50 dollars to ada@example.org" });
    assert.equal($("proposal").hidden, false);
    assert.equal($("proposal-amount").textContent, "$12.50");
    assert.equal($("proposal-recipient").textContent, "ada@example.org");
    assert.equal(focused, $("proposal-title"));
    assert.equal(asked(CONFIRM).length, 0, "nothing is confirmed by showing it");
    serveRun(run());
    await $("confirm-form").fire("submit");
    await settled();
    const [request] = asked(CONFIRM);
    // The proposal's id and the two choices: no amount and no recipient leaves the page.
    assert.deepEqual(request.body, { fix: "both", fault: "none" });
    assert.equal(request.headers["X-EOA-CSRF"], "c5rf");
    assert.equal(request.headers["Content-Type"], "application/json");
    assert.equal($("proposal").hidden, true);
    assert.equal($("outcome-title").textContent, "Charged once");
    assert.equal($("outcome").className, "outcome good");
  },

  async a_double_click_confirms_once() {
    await withProposal();
    serveRun(run());
    let answer;
    replies[CONFIRM] = () => new Promise((done) => { answer = () => done([202, { run_id: "app-1" }]); });
    const first = $("confirm-form").fire("submit");
    assert.equal($("confirm-button").disabled, true);
    $("confirm-form").fire("submit");
    $("confirm-form").fire("submit");
    await settled();
    assert.equal(asked(CONFIRM).length, 1);
    answer();
    await first;
    await settled();
    // The proposal is gone from the page: a later click confirms nothing.
    await $("confirm-form").fire("submit");
    assert.equal(asked(CONFIRM).length, 1);
  },

  async a_crash_without_the_fix_shows_two_charges() {
    await withProposal();
    $("fix-both").checked = false;
    $("fix-none").checked = true;
    $("fault-crash").checked = true;
    const off = run({ run_id: "app-off", fix: "none", fault: "T4", restarts: 1 }, 2);
    const on = run({ run_id: "app-on", fault: "T4", restarts: 1 });
    serveRun(off);
    replies["GET /api/runs/app-on"] = [200, on];
    replies["GET /api/runs"] = [200, { runs: [on, off] }];
    await $("confirm-form").fire("submit");
    await settled();
    assert.deepEqual(asked(CONFIRM)[0].body, { fix: "none", fault: "T4" });
    assert.equal($("outcome-title").textContent, "Charged twice");
    assert.equal($("outcome").className, "outcome bad");
    assert.match($("outcome-text").textContent, /\$12\.50 was confirmed, and the card was charged \$25\.00/);
    assert.equal($("charges-count").textContent, "2");
    assert.equal($("charges-tile").className, "tile bad");
    assert.equal($("emails-count").textContent, "1");
    assert.equal($("ledger").children.length, 3);
    // Side by side: two charges against one.
    assert.equal($("compare-none-count").textContent, "2 charges");
    assert.equal($("compare-none").className, "side bad");
    assert.equal($("compare-both-count").textContent, "1 charge");
    assert.equal($("compare-both").className, "side good");
  },

  async every_value_is_shown_as_text() {
    replies["GET /api/session"] = [200, { username: MARKUP, csrf: "c5rf", expires_at: EXPIRES }];
    replies["POST /api/login"] = replies["GET /api/session"];
    await $("login-form").fire("submit");
    replies["POST /api/proposals"] = [200, proposal({ recipient: MARKUP })];
    $("request-text").value = MARKUP;
    await $("request-form").fire("submit");
    await settled();
    assert.equal(asked("POST /api/proposals")[0].body.text, MARKUP);
    const odd = run({ recipient: MARKUP, status: "run_complete" });
    odd.ledger[0].tool = MARKUP;
    serveRun(odd);
    const shown = $("proposal-recipient");
    assert.deepEqual([shown.textContent, shown.children], [MARKUP, []]);
    await $("confirm-form").fire("submit");
    await settled();
    assert.deepEqual([$("who-name").textContent, $("who-name").children], [MARKUP, []]);
    assert.ok($("ledger").textContent.includes(MARKUP));
    assert.ok($("payments").textContent.includes(MARKUP));
    assert.ok($("result-details").textContent.includes(MARKUP));
    replies["POST /api/proposals"] = [200, { refusal: "declined", reason: MARKUP }];
    await $("request-form").fire("submit");
    assert.deepEqual([$("refusal-reason").textContent, $("refusal-reason").children], [MARKUP, []]);
  },

  async a_refusal_shows_its_reason_and_offers_nothing_to_confirm() {
    await withProposal();
    replies["POST /api/proposals"] = [200, { refusal: "declined", reason: "The fixed sentence." }];
    await withProposal();
    assert.equal($("refusal").hidden, false);
    assert.equal($("refusal-reason").textContent, "The fixed sentence.");
    assert.equal($("proposal").hidden, true, "an older proposal is not left on the screen");
    await $("confirm-form").fire("submit");
    assert.equal(asked(CONFIRM).length, 0);
  },

  async busy_keeps_the_proposal() {
    await withProposal();
    assert.equal($("proposal-uncharged").hidden, false);
    const start = later(CONFIRM);
    $("confirm-form").fire("submit");
    assert.equal($("proposal-uncharged").hidden, true, "the run may start before the answer comes");
    await settled();
    assert.equal($("proposal-uncharged").hidden, true);
    assert.equal(warned(), "", "the answer may still come");
    start.answer([503, { error: "busy" }]);
    await settled();
    assert.equal($("proposal-uncharged").hidden, false, "the server said that nothing was started");
    assert.match($("message").textContent, /Nothing was started/);
    assert.equal($("message").hidden, false);
    assert.equal($("proposal").hidden, false);
    assert.equal($("confirm-button").disabled, false);
    assert.equal(warned(), "", "the server said that nothing was started");
  },

  async an_old_proposal_is_taken_off_the_screen() {
    await withProposal();
    replies[CONFIRM] = [409, { error: "not_confirmable" }];
    await $("confirm-form").fire("submit");
    await settled();
    assert.match($("message").textContent, /already confirmed or is too old/);
    assert.equal($("proposal").hidden, true);
  },

  async a_lost_answer_says_the_payment_may_have_started() {
    await withProposal();
    replies[CONFIRM] = new TypeError("Failed to fetch");
    await $("confirm-form").fire("submit");
    await settled();
    assert.match(warned(), /may have started/);
    // The page does not send it again by itself; the same proposal may be confirmed by hand.
    assert.equal(asked(CONFIRM).length, 1);
    assert.equal($("proposal").hidden, false);
  },

  async a_run_not_ended_is_read_again_until_it_has_ended() {
    await withProposal();
    serveRun(run());
    const answers = [
      [200, run({ status: "started", ended_at: null, restarts: null }, 1, 0)],
      new TypeError("Failed to fetch"),
      [503, { error: "unavailable" }],
      [200, run({ status: "interrupted", ended_at: null, restarts: null }, 1, 0)],
      [200, run()],
    ];
    const titles = [];
    replies["GET /api/runs/app-1"] = () => {
      titles.push($("outcome-title").textContent, $("outcome-text").textContent);
      return answers.length ? answers.shift() : [200, run()];
    };
    await $("confirm-form").fire("submit");
    await settled();
    assert.ok(titles.includes("Running"));
    assert.ok(titles.some((each) => /Do not pay again until it has ended/.test(each)));
    assert.equal($("outcome-title").textContent, "Charged once");
    assert.equal(answers.length, 0);
    const reads = asked("GET /api/runs/app-1").length;
    await settled();
    assert.equal(asked("GET /api/runs/app-1").length, reads, "an ended run is not read again");
    assert.equal(asked(CONFIRM).length, 1);
  },

  async an_account_is_created_with_the_consent_that_was_shown() {
    replies["POST /api/logout"] = [204, null];
    await $("logout").fire("click");
    await settled();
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
    await $("register-form").fire("submit");
    assert.equal(asked("POST /api/register")[1].body.consent_version, "2");
    assert.equal($("signed-in").hidden, false);
    assert.equal($("register-password").value, "", "no password is left in the page");
  },

  async the_text_is_that_of_the_payment_shown_when_two_ended_alike() {
    await lists(run(), run({ run_id: "app-2", amount_cents: 2000 }));
    await shows(1);
    assert.equal(outcome()[0], "Charged once");
    assert.match(outcome()[1], /\$12\.50/);
    await shows(0);
    assert.equal(outcome()[0], "Charged once");
    assert.match(outcome()[1], /\$20\.00/);
    assert.doesNotMatch(outcome()[1], /\$12\.50/);
  },

  async the_text_says_whether_the_failed_payment_shown_was_charged() {
    const failed = { status: "run_failed" };
    await lists(run(failed, 0, 0), run({ ...failed, run_id: "app-2" }, 1, 0));
    await shows(1);
    assert.match(outcome()[1], /was not charged/);
    await shows(0);
    assert.equal(outcome()[0], "The payment failed");
    assert.match(outcome()[1], /was charged once/);
  },

  async a_poll_that_finds_nothing_new_is_not_read_out() {
    const going = run({ status: "started", ended_at: null, restarts: null }, 0, 0);
    await lists(going);
    const answers = [going, going, going];
    const last = later("GET /api/runs/app-1");
    const hold = replies["GET /api/runs/app-1"];
    replies["GET /api/runs/app-1"] = () => (answers.length ? [200, answers.shift()] : hold());
    const before = [$("outcome-title").writes, $("outcome-text").writes];
    await shows(0);
    assert.equal(answers.length, 0);
    assert.equal(outcome()[0], "Running");
    assert.deepEqual([$("outcome-title").writes, $("outcome-text").writes], before.map((each) => each + 1));
    last.answer([200, run()]);
    await settled();
    assert.equal(outcome()[0], "Charged once");
  },

  async another_payment_s_card_is_not_left_while_the_next_is_read() {
    await lists(run(), run({ run_id: "app-2", amount_cents: 2000 }));
    await shows(1);
    assert.equal($("result").hidden, false);
    const second = later("GET /api/runs/app-2");
    await shows(0);
    assert.equal($("result").hidden, true, "the card of app-1 stands for app-2");
    second.answer([404, { error: "not_found" }]);
    await settled();
    assert.equal($("result").hidden, true);
    assert.match($("message").textContent, /not there any more/);
    await shows(1);
    assert.equal($("result").hidden, false);
    assert.equal($("message").hidden, true, "the message was about the other payment");
  },

  async a_late_answer_of_the_model_is_not_shown_to_the_next_user() {
    for (const late of [
      [200, proposal()],
      [200, { refusal: "declined", reason: "The fixed sentence." }],
      [503, { error: "unavailable" }],
      [401, { error: "unauthenticated" }],
      new TypeError("Failed to fetch"),
    ]) {
      await logsIn("alice");
      const model = later("POST /api/proposals");
      $("request-text").value = "Charge 12.50 dollars to ada@example.org";
      $("request-form").fire("submit");
      await settled();
      // The adapter's bound is 180 s: test_model_eval.py holds the page's words to it.
      assert.match($("request-status").textContent, /a few seconds, and up to three minutes on a slow machine/);
      await logsOut();
      await logsIn("bob");
      assert.equal($("request-status").textContent, "", "bob asked for nothing");
      model.answer(late);
      await settled();
      assert.equal($("proposal").hidden, true);
      assert.equal($("refusal").hidden, true);
      assert.equal($("message").hidden, true, $("message").textContent);
      assert.equal($("who-name").textContent, "bob");
      assert.equal($("request-button").disabled, false);
      await $("confirm-form").fire("submit");
      assert.equal(asked(CONFIRM).length, 0);
      await logsOut();
    }
  },

  async a_late_confirmation_changes_nothing_for_the_next_user() {
    for (const late of [[202, { run_id: "app-1" }], new TypeError("Failed to fetch")]) {
      await logsIn("alice");
      replies["POST /api/proposals"] = [200, proposal()];
      await withProposal();
      const start = later(CONFIRM);
      $("confirm-form").fire("submit");
      await settled();
      await logsOut();
      await logsIn("bob");
      replies["POST /api/proposals"] = [200, proposal({ proposal_id: "p2", amount_cents: 2000 })];
      await withProposal();
      const reads = asked("GET /api/runs/app-1").length;
      start.answer(late);
      await settled();
      assert.equal($("proposal").hidden, false, "bob's proposal was taken off the screen");
      assert.equal($("proposal-amount").textContent, "$20.00");
      assert.equal($("result").hidden, true);
      assert.equal($("message").hidden, true, $("message").textContent);
      assert.equal(asked("GET /api/runs/app-1").length, reads, "alice's payment is read for bob");
      await logsOut();
    }
  },

  async a_confirmation_takes_only_its_own_proposal_off_the_screen() {
    await withProposal();
    serveRun(run());
    const start = later(CONFIRM);
    $("confirm-form").fire("submit");
    await settled();
    replies["POST /api/proposals"] = [200, proposal({ proposal_id: "p2", amount_cents: 2000 })];
    await withProposal();
    assert.equal($("proposal-uncharged").hidden, false, "it is said of the new proposal alone");
    start.answer([202, { run_id: "app-1" }]);
    await settled();
    assert.equal($("proposal").hidden, false);
    assert.equal($("proposal-amount").textContent, "$20.00");
    assert.match(outcome()[1], /\$12\.50/);
  },

  async nothing_of_a_user_is_left_for_the_next() {
    await lists(run({ fault: "T4", restarts: 1 }));
    assert.equal($("compare-both-count").textContent, "1 charge");
    $("fix-both").checked = false;
    $("fix-none").checked = true;
    $("fault-crash").checked = true;
    $("delete-password").value = "a long password";
    await logsOut();
    // The next user's list does not come.
    replies["GET /api/runs"] = [503, { error: "unavailable" }];
    await logsIn("bob");
    assert.equal($("signed-in").hidden, false);
    assert.equal($("payments").children.length, 0);
    assert.equal($("compare-both-count").textContent, "");
    assert.equal($("compare-both-text").textContent, "");
    assert.equal($("compare-both").className, "side");
    assert.equal($("delete-password").value, "");
    assert.deepEqual([$("fix-both").checked, $("fix-none").checked], [true, false]);
    assert.equal($("fault-crash").checked, false, "the crash is off until it is chosen");
  },

  async a_late_list_is_not_shown_to_the_next_user() {
    await lists(run());
    const list = later("GET /api/runs");
    await shows(0);
    await logsOut();
    const lines = [];
    replies["GET /api/runs"] = () => {
      lines.push($("payments").children.length);
      return [200, { runs: [] }];
    };
    await logsIn("bob");
    assert.equal($("signed-in").hidden, false);
    list.answer([200, { runs: [run()] }]);
    await settled();
    // Not even until the next read of the list.
    assert.deepEqual([...new Set(lines)], [0]);
    assert.equal($("payments").children.length, 0);
    assert.equal($("payments-none").hidden, false);
    assert.equal($("message").hidden, true, $("message").textContent);
  },

  async an_older_list_does_not_replace_a_newer_one() {
    await lists(run());
    const old = later("GET /api/runs");
    await shows(0);
    const second = run({ run_id: "app-2", amount_cents: 2000 });
    replies["GET /api/runs/app-2"] = [200, second];
    replies["GET /api/runs"] = [200, { runs: [run(), second] }];
    await shows(0);
    // app-1 was shown twice, and the list it asked for first arrives last.
    assert.equal($("payments").children.length, 2);
    const lines = [];
    replies["GET /api/runs"] = () => {
      lines.push($("payments").children.length);
      return [200, { runs: [run(), second] }];
    };
    old.answer([200, { runs: [run()] }]);
    await settled();
    // Not even until the next read of the list, if there is one.
    assert.ok(!lines.includes(1), "the older list was shown");
    assert.equal($("payments").children.length, 2);
  },

  async an_earlier_payment_s_result_is_labelled_after_a_refusal() {
    await withProposal();
    serveRun(run());
    await $("confirm-form").fire("submit");
    await settled();
    assert.equal($("result").hidden, false);
    assert.equal($("result-earlier").hidden, true, "it is the result of the latest request");
    const model = later("POST /api/proposals");
    $("request-form").fire("submit");
    await settled();
    assert.equal($("result-earlier").hidden, false, "a new request is being read");
    model.answer([200, { refusal: "declined", reason: "The fixed sentence." }]);
    await settled();
    assert.equal($("refusal").hidden, false);
    assert.equal($("result-earlier").hidden, false);
    // It is as much an earlier payment when it is shown again from the list.
    await shows(0);
    assert.equal($("result").hidden, false);
    assert.equal($("result-earlier").hidden, false);
    await logsOut();
    assert.equal($("result-earlier").hidden, true);
  },

  async an_earlier_payment_s_result_is_labelled_until_the_new_one_is_confirmed() {
    await withProposal();
    serveRun(run());
    await $("confirm-form").fire("submit");
    await settled();
    replies["POST /api/proposals"] = [200, proposal({ proposal_id: "p2", amount_cents: 2000 })];
    await withProposal();
    assert.equal($("proposal").hidden, false);
    assert.equal($("result-earlier").hidden, false);
    const second = run({ run_id: "app-2", amount_cents: 2000 });
    replies["POST /api/proposals/p2/confirm"] = [202, { run_id: "app-2" }];
    replies["GET /api/runs/app-2"] = [200, second];
    replies["GET /api/runs"] = [200, { runs: [run(), second] }];
    await $("confirm-form").fire("submit");
    await settled();
    assert.match(outcome()[1], /\$20\.00/);
    assert.equal($("result-earlier").hidden, true, "it is the result of the latest request");
    await shows(1);
    assert.match(outcome()[1], /\$12\.50/);
    assert.equal($("result-earlier").hidden, false);
    await shows(0);
    assert.equal($("result-earlier").hidden, true);
  },

  async a_payment_confirmed_before_a_newer_request_is_an_earlier_one() {
    await withProposal();
    serveRun(run());
    const start = later(CONFIRM);
    $("confirm-form").fire("submit");
    await settled();
    replies["POST /api/proposals"] = [200, proposal({ proposal_id: "p2", amount_cents: 2000 })];
    await withProposal();
    start.answer([202, { run_id: "app-1" }]);
    await settled();
    assert.match(outcome()[1], /\$12\.50/);
    assert.equal($("result-earlier").hidden, false);
  },

  async an_application_that_cannot_be_reached_after_a_confirmation_is_said_and_tried_again() {
    for (const down of [new TypeError("Failed to fetch"), [503, { error: "unavailable" }]]) {
      await logsIn("alice");
      await withProposal();
      serveRun(run());
      let reachable = false;
      replies["GET /api/runs/app-1"] = () => (reachable ? [200, run()] : down);
      const [confirmed, reads] = [asked(CONFIRM).length, asked("GET /api/runs/app-1").length];
      await $("confirm-form").fire("submit");
      await settled();
      assert.equal($("result-unread").hidden, false);
      assert.equal($("result").hidden, true, "nothing is known of this payment yet");
      assert.ok(asked("GET /api/runs/app-1").length > reads + 2, "the page gave up");
      reachable = true;
      await settled();
      assert.equal($("result-unread").hidden, true);
      assert.equal(outcome()[0], "Charged once");
      assert.equal(asked(CONFIRM).length, confirmed + 1, "it is read again, not paid again");
      await logsOut();
    }
  },

  async what_cannot_be_read_is_not_said_of_another_payment_or_user() {
    await lists(run(), run({ run_id: "app-2", amount_cents: 2000 }));
    replies["GET /api/runs/app-2"] = new TypeError("Failed to fetch");
    await shows(0);
    assert.equal($("result-unread").hidden, false);
    await shows(1);
    assert.equal($("result-unread").hidden, true, "app-1 was read");
    await shows(0);
    assert.equal($("result-unread").hidden, false);
    replies["GET /api/runs/app-2"] = [404, { error: "not_found" }];
    await settled();
    assert.equal($("result-unread").hidden, true, "the page has stopped trying");
    replies["GET /api/runs/app-2"] = new TypeError("Failed to fetch");
    await shows(0);
    await logsOut();
    assert.equal($("result-unread").hidden, true);
  },

  async a_payment_whose_confirmation_was_lost_is_an_earlier_one_after_a_new_request() {
    const old = run({ run_id: "app-0", amount_cents: 700 });
    await lists(old);
    await withProposal();
    replies[CONFIRM] = new TypeError("Failed to fetch");
    replies["GET /api/runs"] = new TypeError("Failed to fetch");
    await $("confirm-form").fire("submit");
    replies["POST /api/proposals"] = [200, { refusal: "declined", reason: "The fixed sentence." }];
    await withProposal();
    // The page has read neither the payment that was lost nor the one of another tab.
    const tab = run({ run_id: "app-2", amount_cents: 2000 });
    answersWith(old, run(), tab);
    await shows(0);
    for (const line of [0, 1, 2]) {
      await shows(line);
      assert.equal($("result").hidden, false);
      assert.equal($("result-earlier").hidden, false, `line ${line} has no label`);
    }
  },

  async without_a_request_no_payment_is_called_an_earlier_one() {
    await lists(run());
    await shows(0);
    assert.equal($("result-earlier").hidden, true);
  },

  async a_payment_whose_confirmation_was_lost_is_looked_for_and_shown() {
    await withProposal();
    replies[CONFIRM] = new TypeError("Failed to fetch");
    replies["GET /api/runs/app-1"] = [200, run()];
    const said = [];
    const answers = [new TypeError("Failed to fetch"), [503, { error: "unavailable" }], [200, { runs: [] }]];
    replies["GET /api/runs"] = () => {
      said.push(warned());
      return answers.length ? answers.shift() : [200, { runs: [run()] }];
    };
    await $("confirm-form").fire("submit");
    await settled();
    assert.equal(answers.length, 0, "the page gave up");
    assert.match(said[0], /may have started.*looking for it/);
    assert.match($("message").textContent, /did start/);
    assert.equal(warned(), "", "its result is on the screen");
    assert.equal(outcome()[0], "Charged once");
    assert.equal($("result-earlier").hidden, true, "it is the result of the latest request");
    assert.equal($("proposal").hidden, true, "it was confirmed");
    assert.equal(asked(CONFIRM).length, 1, "it is looked for, not confirmed again");
  },

  async a_payment_that_does_not_show_is_given_up_and_said() {
    for (const [answer, words] of [
      [[200, { runs: [] }], /not among your payments/],
      [new TypeError("Failed to fetch"), /could not be read/],
    ]) {
      await logsIn("alice");
      await withProposal();
      replies[CONFIRM] = new TypeError("Failed to fetch");
      replies["GET /api/runs"] = answer;
      const before = asked("GET /api/runs").length;
      await $("confirm-form").fire("submit");
      const reads = asked("GET /api/runs").length;
      assert.ok(reads - before >= 5 && reads - before <= 30, `${reads - before} reads`);
      assert.match(warned(), words);
      assert.match(warned(), /may have started/);
      // Not that it cannot charge twice: with the fix off and the crash, one payment does.
      assert.match(warned(), /Confirming this proposal again cannot start a second payment\./);
      assert.doesNotMatch(warned(), /cannot charge/);
      assert.equal($("unanswered-seen").hidden, true, "it is closed while its proposal is there");
      assert.equal($("proposal").hidden, false);
      assert.equal($("confirm-button").disabled, false);
      await settled();
      assert.equal(asked("GET /api/runs").length, reads, "the page goes on without saying so");
      await logsOut();
    }
  },

  async another_payment_alike_is_not_taken_for_the_lost_one() {
    // Another tab confirmed an equal proposal: every value is the same but the proposal's id.
    const twin = run({ run_id: "app-9" });
    answersWith(twin);
    await losesConfirmation();
    assert.match(warned(), /not among your payments/);
    assert.equal($("result").hidden, true, "another payment is shown as this one");
    assert.equal($("proposal").hidden, false, "this one can still be confirmed");
    answersWith(run(), twin); // the other tab's is the newer one
    await $("confirm-form").fire("submit");
    await settled();
    assert.match($("message").textContent, /did start/);
    assert.equal($("proposal").hidden, true);
    assert.equal(asked("GET /api/runs/app-1").length > 0, true);
    assert.equal(asked("GET /api/runs/app-9").length, 0);
  },

  async a_lost_payment_is_found_whatever_a_second_confirmation_chose() {
    replies["GET /api/runs"] = NO_RUNS;
    await losesConfirmation();
    // The first one did start, with the fix on. The second, with the fix off, is lost too.
    answersWith(run());
    $("fix-both").checked = false;
    $("fix-none").checked = true;
    await $("confirm-form").fire("submit");
    await settled();
    assert.deepEqual(asked(CONFIRM).map((each) => each.body.fix), ["both", "none"]);
    assert.match($("message").textContent, /did start/);
    assert.match($("result-details").textContent, /Fix on/);
    assert.equal(warned(), "");
  },

  async a_new_request_ends_the_search_for_a_lost_payment() {
    await withProposal();
    replies[CONFIRM] = LOST;
    const list = later("GET /api/runs");
    $("confirm-form").fire("submit");
    await settled();
    const model = later("POST /api/proposals");
    $("request-form").fire("submit");
    await settled();
    const told = /\$12\.50, made before your latest request\. That payment may have started/;
    assert.match(warned(), told, "said before there is another proposal to confirm");
    const reads = asked("GET /api/runs").length;
    replies["GET /api/runs"] = NO_RUNS;
    list.answer(NO_RUNS);
    model.answer([200, proposal({ proposal_id: "p2", amount_cents: 2000 })]);
    await settled();
    const after = asked("GET /api/runs").length;
    assert.ok(after > reads, "the list was not read again");
    assert.ok(after - reads < 5, "the search goes on");
    assert.equal($("proposal-amount").textContent, "$20.00");
    assert.equal($("proposal").hidden, false);
    assert.equal($("confirm-button").disabled, false);
    assert.match(warned(), told, "said beside the new proposal");
    // The first payment did start, and is in the list once the second is confirmed.
    const second = run({ run_id: "app-2", proposal_id: "p2", amount_cents: 2000 });
    replies["POST /api/proposals/p2/confirm"] = [202, { run_id: "app-2" }];
    answersWith(run(), second);
    await $("confirm-form").fire("submit");
    await settled();
    assert.match(outcome()[1], /\$20\.00/);
    assert.equal($("result-earlier").hidden, true);
    assert.match(warned(), /\$12\.50.*did start/);
    await shows(1);
    assert.match(outcome()[1], /\$12\.50/);
    assert.equal($("result-earlier").hidden, false);
    assert.equal(warned(), "", "the user looks at it");
  },

  async a_lost_payment_given_up_is_said_beside_a_new_proposal_until_the_user_has_looked() {
    replies["GET /api/runs"] = NO_RUNS;
    await withProposal();
    assert.equal($("proposal-uncharged").hidden, false);
    await losesConfirmation();
    assert.equal($("proposal").hidden, false);
    assert.equal($("proposal-uncharged").hidden, true, "the page says that nothing was charged");
    const reads = asked("GET /api/runs").length;
    await asksForAnother();
    assert.equal($("proposal-uncharged").hidden, false, "it is said of the new proposal alone");
    assert.ok(asked("GET /api/runs").length > reads, "the list was not read again");
    assert.match(warned(), /\$12\.50.*may have started/);
    assert.doesNotMatch(warned(), /this proposal again/, "the proposal there is another one");
    assert.equal($("unanswered-seen").hidden, false);
    await $("unanswered-seen").fire("click");
    assert.equal(warned(), "");
    assert.equal($("proposal").hidden, false);
  },

  async a_lost_payment_is_said_while_another_payment_is_shown_and_when_it_is_found() {
    const other = run({ run_id: "app-0", amount_cents: 700 });
    await lists(other);
    await losesConfirmation();
    await shows(0);
    assert.match(outcome()[1], /\$7\.00/);
    assert.match(warned(), /may have started/, "showing another payment hid it");
    // It is found by the list that the shown payment has read, after the search.
    answersWith(other, run());
    await shows(0);
    assert.match(warned(), /\$12\.50, but that payment did start/);
    assert.equal($("proposal").hidden, true, "it was confirmed");
    await shows(0);
    assert.match(outcome()[1], /\$12\.50/);
    assert.equal($("result-earlier").hidden, true);
    assert.equal(warned(), "");
  },

  async a_cancelled_proposal_is_not_said_to_be_there_to_confirm_again() {
    replies["GET /api/runs"] = NO_RUNS;
    await losesConfirmation();
    assert.match(warned(), /Confirming this proposal again/);
    const cancelled = () => {
      assert.equal($("proposal").hidden, true);
      assert.match(warned(), /may have started/);
      assert.match(warned(), /does not stop a payment/);
      assert.doesNotMatch(warned(), /this proposal again/);
    };
    await $("cancel").fire("click");
    cancelled();
    await logsOut();
    // Cancelled while the page still looks for the payment.
    await logsIn("alice");
    await withProposal();
    const list = later("GET /api/runs");
    const searched = $("confirm-form").fire("submit");
    await settled();
    await $("cancel").fire("click");
    assert.match(warned(), /may have started.*looking for it/);
    replies["GET /api/runs"] = NO_RUNS;
    list.answer(NO_RUNS);
    await searched;
    cancelled();
  },

  async a_payment_that_may_have_started_is_said_when_the_session_ends() {
    const told = /payment may have started.*look at your payments/;
    for (const moment of ["sent", "looked for", "given up"]) {
      replies["GET /api/runs"] = NO_RUNS;
      await logsIn("alice");
      let held = null;
      if (moment === "given up") {
        await losesConfirmation();
      } else {
        await withProposal();
        replies[CONFIRM] = LOST;
        held = later(moment === "sent" ? CONFIRM : "GET /api/runs");
        $("confirm-form").fire("submit");
        await settled();
      }
      await logsOut();
      for (const late of [null, held]) {
        if (late) {
          late.answer(LOST);
          await settled();
        }
        assert.match($("message").textContent, told, moment);
        assert.doesNotMatch($("message").textContent, /12\.50|ada/, "the next user reads it");
        assert.equal(warned(), "");
      }
      replies["GET /api/runs"] = NO_RUNS;
      await logsIn("bob");
      assert.equal($("message").hidden, true, $("message").textContent);
      assert.equal(warned(), "");
      await logsOut();
      assert.equal($("message").hidden, true, "bob confirmed nothing");
    }
    await logsIn("alice");
    await losesConfirmation();
    replies["GET /api/session"] = [401, { error: "unauthenticated" }];
    replies["POST /api/proposals"] = [401, { error: "unauthenticated" }];
    await withProposal();
    assert.equal($("signed-in").hidden, true);
    assert.match($("message").textContent, /session has ended/);
    assert.match($("message").textContent, told);
  },

  async a_list_that_another_read_replaced_is_not_said_to_have_been_read() {
    await lists(run({ run_id: "app-0" }));
    await withProposal();
    replies[CONFIRM] = LOST;
    // Of two reads at once the older is answered, too late, and the newer fails.
    let older = null;
    replies["GET /api/runs"] = () => {
      if (!older) {
        return new Promise((done) => { older = done; });
      }
      older(NO_RUNS);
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
    assert.doesNotMatch(warned(), /not among your payments/);
  },

  async a_later_answer_of_the_server_settles_a_lost_confirmation() {
    for (const [answer, list, left] of [
      [[202, { run_id: "app-1" }], [200, { runs: [run()] }], /^$/],
      [[409, { error: "not_confirmable" }], NO_RUNS, /^$/], // too old, and no payment came of it
      [[409, { error: "not_confirmable" }], LOST, /may have started/], // too old, or confirmed
      [[503, { error: "busy" }], NO_RUNS, /may have started/],
    ]) {
      replies["GET /api/runs"] = NO_RUNS;
      await logsIn("alice");
      await losesConfirmation();
      replies["GET /api/runs/app-1"] = [200, run()];
      replies["GET /api/runs"] = list;
      replies[CONFIRM] = answer;
      await $("confirm-form").fire("submit");
      await settled();
      assert.match(warned(), left);
      // A refusal of the second confirmation says nothing of the first, whose answer was lost.
      assert.ok($("proposal").hidden || $("proposal-uncharged").hidden, "called uncharged");
      await logsOut();
    }
  },

  async an_error_of_the_server_does_not_say_that_no_payment_started() {
    for (const [status, error] of [[500, "internal"], [503, "unavailable"]]) {
      replies["GET /api/runs"] = NO_RUNS;
      await logsIn("alice");
      await withProposal();
      replies[CONFIRM] = [status, { error }];
      await $("confirm-form").fire("submit");
      await settled();
      assert.match(warned(), /may have started/);
      await logsOut();
    }
  },

  async a_confirmation_lost_after_a_newer_request_is_said_and_takes_nothing_over() {
    await withProposal();
    const start = later(CONFIRM);
    $("confirm-form").fire("submit");
    await settled();
    replies["POST /api/proposals"] = [200, proposal({ proposal_id: "p2", amount_cents: 2000 })];
    await withProposal();
    answersWith(run());
    start.answer(new TypeError("Failed to fetch"));
    await settled();
    // The list that was read for it has the payment.
    assert.match(warned(), /\$12\.50, made before your latest request, but that payment did start/);
    assert.equal($("proposal-amount").textContent, "$20.00");
    assert.equal($("proposal").hidden, false);
    assert.equal($("result").hidden, true);
    await shows(0);
    assert.equal($("result-earlier").hidden, false);
    assert.equal(warned(), "");
  },

  async a_result_that_was_read_stays_known_when_only_the_list_fails() {
    await lists(run());
    let failures = 3;
    const focus = [];
    replies["GET /api/runs"] = () => {
      focus.push(focused);
      focused = null; // the user moves on
      failures -= 1;
      return failures < 0 ? [200, { runs: [run()] }] : [503, { error: "unavailable" }];
    };
    const said = [];
    replies["GET /api/runs/app-1"] = () => {
      said.push($("result-unread").hidden);
      return [200, run()];
    };
    await shows(0);
    assert.ok(failures < 0, "the list was not read again");
    assert.ok(!said.includes(false), "the result is on the screen");
    assert.equal(outcome()[0], "Charged once");
    // The focus goes to the result once, and is not taken from the user at each new try.
    assert.equal(focus.filter((each) => each === $("result-title")).length, 1);
  },
};

async function main() {
  const context = {
    document: { getElementById: $, createElement: (tag) => new Element(tag) },
    fetch,
    // Every wait of the page is over at once.
    setTimeout: (work) => setImmediate(work),
  };
  vm.runInNewContext(fs.readFileSync(script, "utf8"), context, { filename: script });
  await settled();
  assert.equal($("signed-in").hidden, false);
  await SCENARIOS[scenario]();
  await settled();
}

if (scenario === "--list") {
  console.log(JSON.stringify(Object.keys(SCENARIOS)));
} else {
  main().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
