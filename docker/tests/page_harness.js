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
    this.listeners = {};
  }
  get textContent() {
    return this.children.length ? this.children.map((each) => each.textContent).join(" ") : this.text;
  }
  set textContent(value) {
    this.children = [];
    this.text = String(value);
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
  "GET /api/consent": [200, { version: "1", text: "the text" }],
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

function run(more = {}, charges = 1, emails = 1) {
  const entry = (service, tool) => (_, at) => ({ service, tool, effect_id: at + 1, committed_at: EXPIRES });
  return {
    run_id: "app-1",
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
    replies[CONFIRM] = [503, { error: "busy" }];
    await $("confirm-form").fire("submit");
    await settled();
    assert.match($("message").textContent, /Nothing was started/);
    assert.equal($("message").hidden, false);
    assert.equal($("proposal").hidden, false);
    assert.equal($("confirm-button").disabled, false);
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
    assert.match($("message").textContent, /may have started/);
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
    assert.equal(asked("POST /api/register")[1].body.consent_version, "1");
    assert.equal($("signed-in").hidden, false);
    assert.equal($("register-password").value, "", "no password is left in the page");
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
