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
const EXAMPLE = "Charge 12.50 dollars and send the receipt to customer@example.org";

const $ = (id) => document.getElementById(id);

const state = {
  csrf: "", // the forgery value of the session, sent with every change
  consentVersion: "",
  proposal: null, // the proposal on the screen: what the server answered
  shown: 0, // counts the runs put on the screen: an older run's answer is dropped
};

// --- the API ------------------------------------------------------------------------------

class Refused extends Error {
  constructor(status, code) {
    super(code);
    this.status = status;
    this.code = code;
  }
}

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
  let reply;
  let data = null;
  try {
    reply = await fetch(path, options);
    if (reply.status !== 204) {
      data = await reply.json();
    }
  } catch {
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

// Run `work` with `button` switched off, and say why it was refused. A refusal that shows the
// session is not the one the page knows reads the session again first.
async function during(button, work) {
  if (button.disabled) {
    return;
  }
  button.disabled = true;
  say("");
  try {
    await work();
  } catch (error) {
    const text = messageOf(error);
    if (error.code === "unauthenticated" || error.code === "forgery_check_failed") {
      await readSession().catch(() => null);
    }
    say(text);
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

function forget() {
  state.csrf = "";
  state.proposal = null;
  state.shown += 1;
  $("proposal").hidden = true;
  $("result").hidden = true;
  $("refusal").hidden = true;
  $("request-text").value = "";
  $("payments").replaceChildren();
  $("ledger").replaceChildren();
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
  $("proposal").hidden = false;
  $("proposal-title").focus();
}

function hideProposal() {
  state.proposal = null;
  $("proposal").hidden = true;
}

async function ask() {
  hideProposal();
  $("refusal").hidden = true;
  $("request-status").textContent = "Reading your request. This takes a few seconds.";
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
  }
}

async function confirmProposal() {
  const proposal = state.proposal;
  if (!proposal) {
    return;
  }
  const chosen = {
    fix: $("fix-none").checked ? "none" : "both",
    fault: $("fault-crash").checked ? "T4" : "none",
  };
  let started;
  try {
    started = await api("POST", `/api/proposals/${proposal.proposal_id}/confirm`, chosen);
  } catch (error) {
    if (error.code === "unreachable") {
      // The answer was lost, not the payment: it may have started.
      await readPayments().catch(() => null);
      say("The application did not answer. The payment may have started: look at your payments below. Confirming this proposal again cannot charge you a second time.");
      return;
    }
    if (error.code === "not_confirmable" || error.code === "not_found") {
      hideProposal();
      await readPayments();
    }
    throw error;
  }
  hideProposal();
  watch(started.run_id, true);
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
  // The live region is written only when it changes, so it is not read out at every poll.
  if ($("outcome-title").textContent !== title) {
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
  let first = true;
  let wait = POLL_MS;
  while (mine === state.shown) {
    try {
      const run = await api("GET", `/api/runs/${runId}`);
      if (mine !== state.shown) {
        return;
      }
      showRun(run);
      if (first && focus) {
        $("result-title").focus();
        await readPayments();
      }
      first = false;
      if (ended(run)) {
        await readPayments();
        return;
      }
      wait = run.status === "started" ? POLL_MS : POLL_SLOW_MS;
    } catch (error) {
      if (mine !== state.shown) {
        return;
      }
      if (error.code === "unauthenticated") {
        await readSession().catch(() => null);
        say(messageOf(error));
        return;
      }
      // No answer, or an error of the server's own: the payment goes on, so it is read again.
      if (error.status !== 0 && error.status < 500) {
        say(messageOf(error));
        return;
      }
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
  const { runs } = await api("GET", "/api/runs");
  const lines = runs.slice().reverse().map((run) => {
    const show = document.createElement("button");
    show.type = "button";
    show.className = "plain";
    show.textContent = "Show";
    show.addEventListener("click", () => watch(run.run_id, true));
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
  await compare("none", runs);
  await compare("both", runs);
}

async function compare(fix, runs) {
  const latest = runs.findLast((run) => run.fix === fix && run.fault !== "none" && ended(run));
  const sides = {
    none: [$("compare-none"), $("compare-none-count"), $("compare-none-text")],
    both: [$("compare-both"), $("compare-both-count"), $("compare-both-text")],
  };
  const [side, count, text] = sides[fix];
  if (!latest) {
    side.className = "side";
    count.textContent = "Not tried yet";
    text.textContent = `Confirm a payment with the fix ${fix === "none" ? "off" : "on"} and the crash.`;
    return;
  }
  const run = await api("GET", `/api/runs/${latest.run_id}`);
  const { charges, emails } = counts(run);
  side.className = `side ${charges === 1 ? "good" : "bad"}`;
  count.textContent = times(charges, "charge", "charges");
  text.textContent = `${times(emails, "receipt", "receipts")}, for one confirmed payment of ${money(run.amount_cents)}. The card paid ${money(run.amount_cents * charges)}.`;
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

$("cancel").addEventListener("click", hideProposal);

$("logout").addEventListener("click", () =>
  during($("logout"), async () => {
    await api("POST", "/api/logout");
    $("who-name").textContent = "";
    await signedOut();
  }));

readSession().catch((error) => say(messageOf(error)));
