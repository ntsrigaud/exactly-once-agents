"use strict";

// What every page of the application needs (ADR 0012, Section 3; ADR 0013, Section 5): the
// requests, the words for a refusal and for how an order went, and the session: login and logout.
// The page's own script is loaded after this one, uses what is declared here, and calls `start`
// with what it does itself.
//
// It talks to the API of the same host and to nothing else. Every value from a user, the
// assistant or a service is written with `textContent`, which a browser never reads as markup.

const $ = (id) => document.getElementById(id);

const state = {
  csrf: "", // the forgery value of the session, sent with every change
  session: 0, // counts the sessions that ended: an earlier session's answer is dropped
};

// What the page's own script gives to `start`:
// - `welcome()` reads and shows what somebody without a session needs beside the login;
// - `forget()` takes everything of the user off its part of the page;
// - `show()` reads and shows what the user has, once they are logged in;
// - `unsettled()` is what is said when the session ends while something of the user is not known
//   to have ended, without a value of theirs, or "";
// - `emptied()`, which may be left out, is what is said of the basket when the session ends by itself,
//   or "" when there is none;
// - `loginRefused()`, which may be left out, does what the page does beside saying why;
// - `loggedIn()`, which may be left out too, takes the focus on from the form that is gone.
let own = null;

const POLL_MS = 700; // between two readings of an order whose payment is going
const POLL_SLOW_MS = 2000; // between two readings of anything else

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
  consent_required: "The text about what is stored has changed since you created this account, so nothing new can be stored for it. You can delete the account in the shop and register again, where you read and agree to the new text.",
  forgery_check_failed: "Your session changed in another tab. Nothing was done. Please try again.",
  invalid_credentials: "The username or the password is wrong.",
  invalid_password: "The password must have 12 to 128 characters.",
  invalid_username: "The username must have 3 to 32 lower-case letters, digits, hyphens or underscores, and start with a letter or a digit.",
  not_found: "This is not there any more.",
  run_in_flight: "One of your payments is still running, or ended less than a minute ago. Nothing was deleted. Try again in a minute.",
  session_changed: "Your session changed in another tab while this page was reading your orders. If you have just paid, look at your orders before you pay again.",
  too_large: "This text is too long.",
  unauthenticated: "Your session has ended. Please log in again.",
  unavailable: "The application cannot reach its database. Please try again in a moment.",
  unreachable: "The application did not answer. Please try again in a moment.",
  username_taken: "This username is taken.",
};
// The same code at the registration: there, the page is older than the text.
const OLD_PAGE = "The text about what is stored has changed. Reload the page and read it again.";
const UNKNOWN = "Something went wrong in the application. Its log names the error.";

function messageOf(error) {
  if (!(error instanceof Refused)) {
    throw error;
  }
  if (error.code === "consent_required" && !state.csrf) {
    return OLD_PAGE;
  }
  return MESSAGES[error.code] || UNKNOWN;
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

// Read what the paths hold of the user, and give the answers in the paths' order. The browser's
// tabs share one login, so an answer may be of a user who logged in from another tab: the answers
// are given only while the session is still the one this page knows, whose forgery value no other
// session has. The code of the refusal is the page's own: a read says nothing of what was done
// before it, as the server's refusal of a change does.
async function readOwn(...paths) {
  const answers = await Promise.all(paths.map((path) => api("GET", path)));
  const { csrf } = await api("GET", "/api/session");
  if (csrf !== state.csrf) {
    throw new Refused(403, "session_changed");
  }
  return answers;
}

// Whether to ask again: no answer, or an error of the server's own, says nothing of what was
// asked. An error of the page itself has no status, and is not hidden behind a new try.
function passes(error) {
  return error instanceof Refused && (error.status === 0 || error.status >= 500);
}

// Whether the refusal says that the session is not the one the page knows.
function endsSession(error) {
  return ["unauthenticated", "forgery_check_failed", "session_changed"].includes(error.code);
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

// The time of day, and before it the date when that was an earlier day.
function clock(iso) {
  const [at, now] = [new Date(iso), new Date()];
  const time = at.toLocaleTimeString();
  if (at > now || at.toDateString() === now.toDateString()) {
    return time;
  }
  return `${at.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}, ${time}`;
}

function pause(ms) {
  return new Promise((done) => {
    setTimeout(done, ms);
  });
}

// A new element of `tag` with the class `name`, holding a text or other elements.
function make(tag, name, ...held) {
  const element = document.createElement(tag);
  element.className = name;
  if (typeof held[0] === "string") {
    [element.textContent] = held;
  } else {
    element.append(...held);
  }
  return element;
}

// What only a screen reader needs, after a text that everybody sees: the space is its own.
function unseen(text) {
  return make("span", "unseen", ` ${text}`);
}

// Write a text only when it changes: a live region is read out each time it is written.
function write(id, text) {
  if ($(id).textContent !== text) {
    $(id).textContent = text;
  }
}

// Bring what has appeared to the top of the window and to a screen reader's attention.
function goTo(element) {
  element.focus({ preventScroll: true });
  element.scrollIntoView();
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
    const lost = [own.unsettled(), basketLost()];
    if (endsSession(error)) {
      await first(readSession);
    }
    say(session !== state.session ? [text, ...lost].filter(Boolean).join(" ") : text);
  } catch (other) {
    if (!(other instanceof Dropped)) {
      throw other;
    }
  }
}

// The buttons whose work is not over, each with a mark of that work. When a session ends they
// are given back to the next user, whose own work an earlier one's end does not touch.
const busy = new Map();

function release(button) {
  busy.delete(button);
  button.disabled = false;
}

// Run `work` with `button` switched off, and say why it was refused. A browser takes the focus off a
// button that is switched off: it comes back, unless it is somewhere else by then.
async function during(button, work) {
  if (busy.has(button)) {
    return;
  }
  const had = document.activeElement === button;
  const mine = {};
  busy.set(button, mine);
  button.disabled = true;
  say("");
  try {
    await work();
  } catch (error) {
    await explain(error);
  } finally {
    if (busy.get(button) === mine) {
      release(button);
      if (had && document.activeElement === document.body) {
        button.focus({ preventScroll: true });
      }
    }
  }
}

function onSubmit(form, button, work) {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    return during(button, work);
  });
}

// --- the words both pages have for an order -------------------------------------------------

// A product with the option that was chosen for it, such as the milk of a drink.
function named({ name, option_name: option }) {
  return option ? `${name} with ${option}` : name;
}

function some(line) {
  return `${line.quantity}\u00a0×\u00a0${named(line)}`; // the number is not left alone at the end of a line
}

function someOf(lines) {
  return lines.map(some).join(", ");
}

function often(count) {
  return count === 2 ? "twice" : `${count} times`;
}

function paidMore(total, charges) {
  return `${money(total * charges)} instead of ${money(total)}`;
}

function isOver(status) {
  return status === "run_complete" || status === "run_failed";
}

// What the customer is told of an order first, by its status and how often it was charged. The
// shop shows it, and the operations page says that it does.
function titleOf(status, charges) {
  if (charges > 1) {
    return `You paid ${often(charges)}`;
  }
  if (status === "interrupted") {
    return "Not known yet";
  }
  if (!isOver(status)) {
    return "Paying";
  }
  return charges === 1 && status === "run_complete" ? "Paid" : "The payment failed";
}

// --- what the browser keeps of the basket ---------------------------------------------------

// The shop's basket is there again after a reload (ADR 0014, Section 7): the browser keeps it for this
// tab alone, under this name, until the session ends. `checkout.js` says what of it is kept.
const BASKET = "eoa-basket";

// Do `work` with what the browser keeps for this tab. A browser can be set to refuse that, and then
// the basket ends with the page, as if nothing was kept: null.
function withTab(work) {
  try {
    return work(window.sessionStorage);
  } catch {
    return null;
  }
}

function dropBasket() {
  withTab((kept) => kept.removeItem(BASKET));
}

function basketLost() {
  return own.emptied ? own.emptied() : "";
}

// --- the session --------------------------------------------------------------------------

// Take everything of the user off the page. What is on its way for them is dropped (`api`).
function forget() {
  state.csrf = "";
  state.session += 1;
  [...busy.keys()].forEach(release);
  own.forget();
}

async function signedOut() {
  forget();
  dropBasket();
  $("who").hidden = true;
  $("signed-in").hidden = true;
  $("signed-out").hidden = false;
  await own.welcome();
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
  await own.show();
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
  const shown = signedIn(session);
  window.scrollTo(0, 0); // the form that was sent may have stood far below the page's top
  if (own.loggedIn) {
    own.loggedIn();
  }
  await shown;
}

onSubmit($("login-form"), $("login-button"), async () => {
  try {
    await login($("login-username").value, $("login-password").value);
  } catch (error) {
    if (own.loginRefused) {
      own.loginRefused();
    }
    throw error;
  }
});

// `button` is the one that was pressed: the shop has two.
function logOut(button) {
  return during(button, async () => {
    await api("POST", "/api/logout");
    const open = own.unsettled();
    $("who-name").textContent = "";
    if (open) {
      await first(signedOut);
      say(open);
    } else {
      await signedOut();
    }
  });
}
$("logout").addEventListener("click", () => logOut($("logout")));

// Called once, by the page's own script, when all of it is declared. A basket that is still kept is of
// a session that nobody has ended here: when it is over by now, that is said.
function start(given) {
  own = given;
  const lost = basketLost();
  readSession().then(() => {
    if (lost && !state.csrf) {
      say(`${MESSAGES.unauthenticated} ${lost}`);
    }
  }).catch(explain);
}
