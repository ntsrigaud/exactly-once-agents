"use strict";

// The page of the web application (ADR 0012, Section 3). It talks to the API of the same host
// and to nothing else. Every value from a user, the model or a service is written with
// `textContent`, which a browser never reads as markup.
//
// The page decides nothing about money: it shows the proposal the server stored, and a
// confirmation names that proposal alone. That a proposal starts at most one run is the
// server's rule; the button that is switched off at the first click only spares a refusal.

const POLL_MS = 700;
const POLL_SLOW_MS = 2000;
const LOOKS = 15; // how often the list is read for a payment whose confirmation was not answered
const EXAMPLE = "Charge 12.50 dollars and send the receipt to customer@example.org";

const $ = (id) => document.getElementById(id);

const state = {
  csrf: "", // the forgery value of the session, sent with every change
  consentVersion: "",
  proposal: null, // the proposal on the screen: what the server answered
  run: "", // the id of the run on the screen
  shown: 0, // counts the runs put on the screen: an older run's answer is dropped
  listed: 0, // counts the reads of the list: an older read's answer is dropped
  session: 0, // counts the sessions that ended: an earlier session's answer is dropped
  asks: 0, // counts the requests typed: a payment confirmed before the latest is an earlier one
  latest: "", // the id of the run that came of the latest request, once the page knows it
  unanswered: [], // the confirmations without an answer: each may have started a payment
};

// How far the page is with a confirmation that has no answer.
const SENT = "sent"; // its answer may still come: the notice says nothing of it
const SEARCHED = "searched"; // the answer was lost, and the page looks for the payment
const LEFT = "left"; // the page does not look for it any more, but knows it from any list it reads

const ENDED_UNANSWERED = "The application had not answered a confirmation made before that, so a payment may have started. Once you have logged in again, look at your payments.";

// --- the API ------------------------------------------------------------------------------

class Refused extends Error {
  constructor(status, code) {
    super(code);
    this.status = status;
    this.code = code;
  }
}

// The answer, or the failure, came after the session that asked had ended on this page. It is
// another user's or nobody's: nothing of it is shown.
class Dropped extends Error {}

const MESSAGES = {
  bad_host: "This page was opened under an address the application does not accept. Open the address the start command printed.",
  busy: "4 payments are still running, which is the most at once. Nothing was started. Try again in a few seconds.",
  consent_required: "The text about what is stored has changed. Reload the page and read it again.",
  forgery_check_failed: "Your session changed in another tab. Nothing was done. Please try again.",
  invalid_credentials: "The username or the password is wrong.",
  invalid_password: "The password must have 12 to 128 characters.",
  invalid_text: "Type a request of 1 to 500 characters.",
  invalid_username: "The username must have 3 to 32 lower-case letters, digits, hyphens or underscores, and start with a letter or a digit.",
  not_confirmable: "This proposal was already confirmed or is too old. Nothing was started just now. Look at your payments below.",
  not_found: "This is not there any more.",
  run_in_flight: "One of your payments is not ended, or ended less than a minute ago. Nothing was deleted. Try again in a minute.",
  too_large: "This request is too long.",
  unauthenticated: "Your session has ended. Please log in again.",
  unavailable: "The application cannot reach its database.",
  unreachable: "The application did not answer.",
  username_taken: "This username is taken.",
};

function messageOf(error) {
  if (error instanceof Refused) {
    return MESSAGES[error.code] || "Something went wrong in the application. Its log names the error.";
  }
  throw error;
}

async function api(method, path, body) {
  const options = { method, credentials: "same-origin", cache: "no-store", headers: {} };
  if (method !== "GET") {
    options.headers["Content-Type"] = "application/json";
    if (state.csrf) {
      options.headers["X-EOA-CSRF"] = state.csrf;
    }
    options.body = JSON.stringify(body || {});
  }
  const { session } = state;
  let reply = null;
  let data = null;
  let lost = false;
  try {
    reply = await fetch(path, options);
    if (reply.status !== 204) {
      data = await reply.json();
    }
  } catch {
    lost = true;
  }
  if (session !== state.session) {
    throw new Dropped();
  }
  if (lost) {
    throw new Refused(0, "unreachable");
  }
  if (!reply.ok) {
    throw new Refused(reply.status, (data && data.error) || "");
  }
  return data;
}

// --- small helpers ------------------------------------------------------------------------

function say(text) {
  $("message").textContent = text;
  $("message").hidden = !text;
}

function money(cents) {
  const whole = String(Math.floor(cents / 100)).replace(/\B(?=(\d{3})+$)/g, ",");
  return `$${whole}.${String(cents % 100).padStart(2, "0")}`;
}

function clock(iso) {
  return new Date(iso).toLocaleTimeString();
}

function times(count, one, many) {
  return `${count} ${count === 1 ? one : many}`;
}

function pause(ms) {
  return new Promise((done) => {
    setTimeout(done, ms);
  });
}

function row(cells, name) {
  const line = document.createElement("tr");
  line.className = name || "";
  for (const cell of cells) {
    const held = document.createElement("td");
    if (typeof cell === "string") {
      held.textContent = cell;
    } else {
      held.append(cell);
    }
    line.append(held);
  }
  return line;
}

// Whether to read again: no answer, or an error of the server's own, says nothing of the payment.
// An error of the page itself has no status, and is not hidden behind a new try.
function passes(error) {
  return error instanceof Refused && (error.status === 0 || error.status >= 500);
}

// Do `work` before something is said that matters more than its own failure. An answer that was
// dropped still ends the caller: what it has to say is not for the user on the page.
async function first(work) {
  try {
    await work();
  } catch (error) {
    if (!(error instanceof Refused)) {
      throw error;
    }
  }
}

// Say why something was refused. A refusal that shows the session is not the one the page knows
// reads the session again first. When that ends the session here, what the page said of a payment
// that may have started goes with it, so it is said once more, without a value of the user.
async function explain(error) {
  try {
    const text = messageOf(error);
    const { session } = state;
    const open = maybeStarted();
    if (error.code === "unauthenticated" || error.code === "forgery_check_failed") {
      await first(readSession);
    }
    say(open && session !== state.session ? `${text} ${ENDED_UNANSWERED}` : text);
  } catch (other) {
    if (!(other instanceof Dropped)) {
      throw other;
    }
  }
}

// Run `work` with `button` switched off, and say why it was refused.
async function during(button, work) {
  if (button.disabled) {
    return;
  }
  button.disabled = true;
  say("");
  try {
    await work();
  } catch (error) {
    await explain(error);
  } finally {
    button.disabled = false;
  }
}

function onSubmit(form, button, work) {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    return during(button, work);
  });
}

// --- the session --------------------------------------------------------------------------

// Take everything of the user off the page. What is on its way for them is dropped (`api`).
function forget() {
  state.csrf = "";
  state.run = "";
  state.shown += 1;
  state.listed += 1;
  state.session += 1;
  state.asks = 0;
  state.latest = "";
  state.unanswered = [];
  hideProposal();
  labelResult();
  $("result-unread").hidden = true;
  $("result").hidden = true;
  $("refusal").hidden = true;
  $("request-text").value = "";
  $("request-status").textContent = "";
  $("fix-both").checked = true;
  $("fix-none").checked = false;
  $("fault-crash").checked = false;
  $("delete-password").value = "";
  $("payments").replaceChildren();
  $("payments-table").hidden = true;
  $("payments-none").hidden = true;
  $("ledger").replaceChildren();
  for (const parts of Object.values(sides())) {
    showSide(parts, "", "", "");
  }
}

async function signedOut() {
  forget();
  $("who").hidden = true;
  $("signed-in").hidden = true;
  $("signed-out").hidden = false;
  const consent = await api("GET", "/api/consent");
  state.consentVersion = consent.version;
  $("consent-text").textContent = consent.text;
}

async function signedIn(session) {
  if ($("who-name").textContent !== session.username) {
    forget();
  }
  state.csrf = session.csrf;
  $("who-name").textContent = session.username;
  $("who").hidden = false;
  $("signed-out").hidden = true;
  $("signed-in").hidden = false;
  await readPayments();
}

async function readSession() {
  let session;
  try {
    session = await api("GET", "/api/session");
  } catch (error) {
    if (error.code !== "unauthenticated") {
      throw error;
    }
    $("who-name").textContent = "";
    await signedOut();
    return;
  }
  await signedIn(session);
}

async function login(username, password) {
  const session = await api("POST", "/api/login", { username, password });
  $("login-password").value = "";
  $("register-password").value = "";
  $("register-consent").checked = false;
  await signedIn(session);
}

// --- the request and its proposal -----------------------------------------------------------

function showProposal(proposal) {
  state.proposal = proposal;
  $("proposal-amount").textContent = money(proposal.amount_cents);
  $("proposal-recipient").textContent = proposal.recipient;
  $("proposal-expiry").textContent = clock(proposal.expires_at);
  $("confirm-button").textContent = `Confirm and charge ${money(proposal.amount_cents)}`;
  warn();
  $("proposal").hidden = false;
  $("proposal-title").focus();
}

// Take the proposal off the screen, unless another one than `which` has replaced it there.
function hideProposal(which = state.proposal) {
  if (which === state.proposal) {
    state.proposal = null;
    $("proposal").hidden = true;
    warn(); // it does not speak of a proposal that is gone as if it could be confirmed
  }
}

// Say it when the run on the screen is not what came of the latest request. Before the first
// request there is nothing to take it for.
function labelResult() {
  $("result-earlier").hidden = !state.asks || !state.run || state.run === state.latest;
}

async function ask() {
  state.asks += 1;
  state.latest = "";
  labelResult();
  hideProposal();
  warn(); // what was the latest request's confirmation is an earlier one's from here on
  $("refusal").hidden = true;
  $("request-status").textContent = "Reading your request. This takes a few seconds, and up to three minutes on a slow machine.";
  try {
    const answer = await api("POST", "/api/proposals", { text: $("request-text").value });
    if (answer.refusal) {
      $("refusal-reason").textContent = answer.reason;
      $("refusal").hidden = false;
    } else {
      showProposal(answer);
    }
  } finally {
    $("request-status").textContent = "";
    if (maybeStarted()) {
      await first(readPayments); // the search has ended: the list may know the payment by now
    }
  }
}

// --- the confirmation, and what is said when it is not answered -------------------------------

async function confirmProposal() {
  const proposal = state.proposal;
  if (!proposal) {
    return;
  }
  const chosen = {
    fix: $("fix-none").checked ? "none" : "both",
    fault: $("fault-crash").checked ? "T4" : "none",
  };
  // A proposal that is confirmed again after a lost answer keeps its place: a refusal of the
  // second confirmation says nothing of the first.
  const before = state.unanswered.find((each) => each.proposal === proposal);
  const mine = before || { proposal, ask: state.asks, stage: SENT, read: false, run: "" };
  if (!before) {
    state.unanswered.push(mine);
    warn(); // from here on the payment may have started
  }
  let started;
  try {
    started = await api("POST", `/api/proposals/${proposal.proposal_id}/confirm`, chosen);
  } catch (error) {
    if (passes(error) && error.code !== "busy") {
      await lookFor(mine); // the answer was lost, not the payment: it may have started
      return;
    }
    if (!before) {
      settle(mine);
    }
    if (error.code === "not_confirmable" || error.code === "not_found") {
      hideProposal(proposal);
      mine.read = false;
      await readPayments();
      if (mine.read) {
        settle(mine); // it can start no payment any more, and the list has none of it
      }
    }
    throw error;
  }
  settle(mine);
  hideProposal(proposal);
  if (mine.ask === state.asks) { // no other request was typed while this one was confirmed
    state.latest = started.run_id;
  }
  watch(started.run_id, true);
}

// Whether a confirmation has no answer and its payment was not found: it may have started one.
function maybeStarted() {
  return state.unanswered.some((each) => !each.run);
}

// What became of this confirmation is known, or the user has looked.
function settle(known) {
  state.unanswered = state.unanswered.filter((each) => each !== known);
  warn();
}

function sentenceOf({ proposal, ask, stage, read, run }) {
  const earlier = ask !== state.asks;
  const which = `your confirmation of ${money(proposal.amount_cents)}${earlier ? ", made before your latest request" : ""}`;
  if (run) {
    return `The application did not answer ${which}, but that payment did start: it is among your payments below.`;
  }
  if (earlier) {
    return `The application did not answer ${which}. That payment may have started: look at your payments below.`;
  }
  if (stage === SEARCHED) {
    return "The application did not answer. The payment may have started: this page is looking for it.";
  }
  const found = read ? "it is not among your payments below so far" : "your payments could not be read";
  const next = proposal === state.proposal
    ? "Confirming this proposal again cannot start a second payment."
    : "Its proposal is gone from this page, which does not stop a payment that has started.";
  return `The application did not answer. The payment may have started: ${found}, and this page has stopped looking. ${next}`;
}

// Say it of every confirmation whose answer was lost, beside whatever else is on the page, until
// its payment is shown, or the user says to have looked. That is offered once there is nothing
// else to wait for: its payment was found, or another request was typed.
function warn() {
  const told = state.unanswered.filter((each) => each.stage !== SENT);
  const text = told.map(sentenceOf).join(" ");
  if ($("unanswered-text").textContent !== text) { // it is read out each time it is written
    $("unanswered-text").textContent = text;
  }
  $("unanswered").hidden = !text;
  // The proposal says that nothing was charged only while no confirmation of it was sent, or once
  // the answer said that nothing was started, which takes the confirmation out of the list.
  $("proposal-uncharged").hidden = state.unanswered.some((each) => each.proposal === state.proposal);
  $("unanswered-seen").hidden = !told.every((each) => each.run || each.ask !== state.asks);
}

// Read the list until it shows the payment of `lost`, a confirmation without an answer, or until
// LOOKS reads have not. A user who shows that payment ends the search, and so does a new
// request, after which `ask` reads the list once more: what is then found is an earlier payment,
// which `warn` names and which is not put on the screen in place of the new request's.
async function lookFor(lost) {
  const latest = () => state.unanswered.includes(lost) && lost.ask === state.asks;
  lost.stage = latest() ? SEARCHED : LEFT;
  warn();
  if (!latest()) {
    await first(readPayments);
    return;
  }
  try {
    for (let left = LOOKS; left > 0 && latest() && !lost.run; left -= 1) {
      lost.read = false;
      try {
        await readPayments();
      } catch (error) {
        if (!passes(error)) {
          throw error;
        }
      }
      if (latest() && !lost.run) {
        await pause(POLL_SLOW_MS);
      }
    }
  } finally {
    lost.stage = LEFT;
    warn();
  }
  if (latest() && lost.run) {
    say("The application did not answer your confirmation, but the payment did start. It is shown below.");
    watch(lost.run, true);
  }
}

// Find the payments of the confirmations whose answer was lost in the list that was just read. A
// run names its proposal, and a proposal starts at most one run, so its id alone decides.
function recognise(runs) {
  for (const lost of state.unanswered.filter((each) => each.stage !== SENT && !each.run)) {
    const found = runs.find((run) => run.proposal_id === lost.proposal.proposal_id);
    lost.read = !found;
    if (found) {
      lost.run = found.run_id;
      if (lost.ask === state.asks) {
        state.latest = found.run_id;
      }
      hideProposal(lost.proposal);
      labelResult();
    }
  }
  warn();
}

// --- a payment and its ledger ---------------------------------------------------------------

function ended(run) {
  return run.status === "run_complete" || run.status === "run_failed";
}

function counts(run) {
  const of = (service) => run.ledger.filter((entry) => entry.service === service).length;
  return { charges: of("payments"), emails: of("email") };
}

function outcomeOf(run) {
  const { charges, emails } = counts(run);
  if (run.status === "interrupted") {
    return ["", "Not known yet", "The application lost sight of this payment and is waiting for the agent's own record of its end. Do not pay again until it has ended."];
  }
  if (!ended(run)) {
    return ["", "Running", "The agent is charging the card and sending the receipt."];
  }
  if (charges > 1) {
    const title = charges === 2 ? "Charged twice" : `Charged ${charges} times`;
    return ["bad", title, `One payment of ${money(run.amount_cents)} was confirmed, and the card was charged ${money(run.amount_cents * charges)}.`];
  }
  if (charges === 1 && run.status === "run_complete") {
    return ["good", "Charged once", `One payment of ${money(run.amount_cents)} was confirmed, and it was charged once, with ${times(emails, "receipt", "receipts")} sent.`];
  }
  const what = charges === 0 ? "The card was not charged." : "The card was charged once.";
  return ["bad", "The payment failed", `${what} ${times(emails, "receipt was", "receipts were")} sent.`];
}

const KINDS = { "payments.charge": "Card charged", "email.send": "Receipt sent" };

function tile(name, count, one, many, done) {
  $(`${name}-count`).textContent = String(count);
  $(`${name}-label`).textContent = count === 1 ? one : many;
  $(`${name}-tile`).className = `tile ${count > 1 ? "bad" : done && count === 1 ? "good" : ""}`.trim();
}

function showRun(run) {
  const { charges, emails } = counts(run);
  const [kind, title, text] = outcomeOf(run);
  $("outcome").className = `outcome ${kind}`.trim();
  // The live region is written only when it changes, so it is not read out at every poll. Two
  // payments may end with one title and two texts, so both are compared.
  if ($("outcome-title").textContent !== title || $("outcome-text").textContent !== text) {
    $("outcome-title").textContent = title;
    $("outcome-text").textContent = text;
  }
  tile("charges", charges, "charge", "charges", ended(run));
  tile("emails", emails, "receipt by email", "receipts by email", ended(run));
  const crash = run.fault === "none" ? "no crash" : "a crash just after the charge";
  const restarts = run.restarts === null ? "" : `, ${times(run.restarts, "restart", "restarts")}`;
  $("result-details").textContent = `To ${run.recipient}. Fix ${run.fix === "none" ? "off" : "on"}, ${crash}${restarts}.`;
  let charged = 0;
  const lines = run.ledger.map((entry) => {
    charged += entry.service === "payments" ? 1 : 0;
    const again = entry.service === "payments" && charged > 1;
    const kindOf = (KINDS[entry.tool] || entry.tool) + (again ? " again" : "");
    return row([entry.service, kindOf, String(entry.effect_id), clock(entry.committed_at)], again ? "bad" : "");
  });
  $("ledger").replaceChildren(...lines);
  $("result").hidden = false;
}

// Show the run and read it again until it has ended, or until another one is shown.
async function watch(runId, focus) {
  state.shown += 1;
  const mine = state.shown;
  if (state.run !== runId) {
    // Until this run is read, the card would show the one before as if it were this one.
    state.run = runId;
    $("result").hidden = true;
  }
  labelResult();
  for (const each of state.unanswered.filter(({ run }) => run === runId)) {
    settle(each); // the user is shown what became of it
  }
  $("result-unread").hidden = true;
  let unread = true;
  let wait = POLL_MS;
  while (mine === state.shown) {
    let known = false; // whether this try read how the payment ended
    try {
      const run = await api("GET", `/api/runs/${runId}`);
      if (mine !== state.shown) {
        return;
      }
      showRun(run);
      known = ended(run);
      $("result-unread").hidden = true;
      if (unread && focus) {
        unread = false; // once: a later try does not take the focus back from the user
        $("result-title").focus();
        await readPayments();
        if (mine !== state.shown) {
          return;
        }
      }
      if (known) {
        await readPayments();
        return;
      }
      wait = run.status === "started" ? POLL_MS : POLL_SLOW_MS;
    } catch (error) {
      if (mine !== state.shown) {
        return;
      }
      if (!passes(error)) {
        $("result-unread").hidden = true;
        await explain(error);
        return;
      }
      $("result-unread").hidden = known;
      wait = POLL_SLOW_MS;
    }
    await pause(wait);
  }
}

// --- the list and the comparison -------------------------------------------------------------

const STATUSES = {
  started: "running",
  interrupted: "not known yet",
  run_complete: "complete",
  run_failed: "failed",
};

async function readPayments() {
  state.listed += 1;
  const mine = state.listed;
  const { runs } = await api("GET", "/api/runs");
  if (mine !== state.listed) {
    return; // a later read has the newer list
  }
  recognise(runs);
  const lines = runs.slice().reverse().map((run) => {
    const show = document.createElement("button");
    show.type = "button";
    show.className = "plain";
    show.textContent = "Show";
    show.addEventListener("click", () => {
      say(""); // what it says is about something before this
      return watch(run.run_id, true);
    });
    return row([
      clock(run.started_at),
      money(run.amount_cents),
      run.recipient,
      run.fix === "none" ? "off" : "on",
      run.fault === "none" ? "no" : "yes",
      STATUSES[run.status] || run.status,
      show,
    ]);
  });
  $("payments").replaceChildren(...lines);
  $("payments-none").hidden = runs.length > 0;
  $("payments-table").hidden = runs.length === 0;
  await compare("none", runs, mine);
  await compare("both", runs, mine);
}

function sides() {
  return {
    none: [$("compare-none"), $("compare-none-count"), $("compare-none-text")],
    both: [$("compare-both"), $("compare-both-count"), $("compare-both-text")],
  };
}

function showSide([side, count, text], kind, counted, told) {
  side.className = `side ${kind}`.trim();
  count.textContent = counted;
  text.textContent = told;
}

// Show one side of the comparison from the list that read `mine` gave.
async function compare(fix, runs, mine) {
  if (mine !== state.listed) {
    return;
  }
  const latest = runs.findLast((run) => run.fix === fix && run.fault !== "none" && ended(run));
  const parts = sides()[fix];
  if (!latest) {
    showSide(parts, "", "Not tried yet", `Confirm a payment with the fix ${fix === "none" ? "off" : "on"} and the crash.`);
    return;
  }
  const run = await api("GET", `/api/runs/${latest.run_id}`);
  if (mine !== state.listed) {
    return;
  }
  const { charges, emails } = counts(run);
  showSide(parts, charges === 1 ? "good" : "bad", times(charges, "charge", "charges"),
    `${times(emails, "receipt", "receipts")}, for one confirmed payment of ${money(run.amount_cents)}. The card paid ${money(run.amount_cents * charges)}.`);
}

// --- what each control does --------------------------------------------------------------------

onSubmit($("login-form"), $("login-button"), () =>
  login($("login-username").value, $("login-password").value));

onSubmit($("register-form"), $("register-button"), async () => {
  const username = $("register-username").value;
  const password = $("register-password").value;
  // The box is `required`; without it no version is sent, and the server refuses.
  const version = $("register-consent").checked ? state.consentVersion : "";
  await api("POST", "/api/register", { username, password, consent_version: version });
  await login(username, password);
});

onSubmit($("request-form"), $("request-button"), ask);
onSubmit($("confirm-form"), $("confirm-button"), confirmProposal);

onSubmit($("delete-form"), $("delete-button"), async () => {
  const password = $("delete-password").value;
  $("delete-password").value = "";
  await api("DELETE", "/api/account", { password });
  $("who-name").textContent = "";
  await signedOut();
});

$("example").addEventListener("click", () => {
  $("request-text").value = EXAMPLE;
  $("request-text").focus();
});

$("cancel").addEventListener("click", () => hideProposal());

// A confirmation that was only just sent stays: its answer may still be lost.
$("unanswered-seen").addEventListener("click", () => {
  for (const each of state.unanswered.filter(({ stage }) => stage !== SENT)) {
    settle(each);
  }
});

$("logout").addEventListener("click", () =>
  during($("logout"), async () => {
    await api("POST", "/api/logout");
    const open = maybeStarted();
    $("who-name").textContent = "";
    if (open) {
      await first(signedOut);
      say(ENDED_UNANSWERED);
    } else {
      await signedOut();
    }
  }));

readSession().catch(explain);
