"use strict";

// What every page of the application needs (ADR 0012, Section 3; ADR 0013, Section 5): the
// requests, the words for a refusal, and the account: registration with its consent, login,
// logout and deletion. The page's own script is loaded after this one, uses what is declared
// here, and calls `start` with what it does itself.
//
// It talks to the API of the same host and to nothing else. Every value from a user, the
// assistant or a service is written with `textContent`, which a browser never reads as markup.

const $ = (id) => document.getElementById(id);

const state = {
  csrf: "", // the forgery value of the session, sent with every change
  consentVersion: "",
  session: 0, // counts the sessions that ended: an earlier session's answer is dropped
};

// What the page's own script gives to `start`:
// - `forget()` takes everything of the user off its part of the page;
// - `show()` reads and shows what the user has, once they are logged in;
// - `unsettled()` is what is said when the session ends while something of the user is not known
//   to have ended, without a value of theirs, or "".
let own = null;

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
  consent_required: "The text about what is stored has changed since you created this account, so nothing new can be stored for it. You can delete the account at the end of this page and register again, where you read and agree to the new text.",
  forgery_check_failed: "Your session changed in another tab. Nothing was done. Please try again.",
  invalid_credentials: "The username or the password is wrong.",
  invalid_password: "The password must have 12 to 128 characters.",
  invalid_username: "The username must have 3 to 32 lower-case letters, digits, hyphens or underscores, and start with a letter or a digit.",
  not_found: "This is not there any more.",
  run_in_flight: "One of your payments is not ended, or ended less than a minute ago. Nothing was deleted. Try again in a minute.",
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

// Read what a list holds of the user. The browser's tabs share one login, so the answer may be of
// a user who logged in from another tab: it is given only while the session is still the one this
// page knows, whose forgery value no other session has.
async function readOwn(path) {
  const data = await api("GET", path);
  const { csrf } = await api("GET", "/api/session");
  if (csrf !== state.csrf) {
    throw new Refused(403, "forgery_check_failed");
  }
  return data;
}

// Whether to ask again: no answer, or an error of the server's own, says nothing of what was
// asked. An error of the page itself has no status, and is not hidden behind a new try.
function passes(error) {
  return error instanceof Refused && (error.status === 0 || error.status >= 500);
}

// Whether the refusal says that the session is not the one the page knows.
function endsSession(error) {
  return error.code === "unauthenticated" || error.code === "forgery_check_failed";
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
    const open = own.unsettled();
    if (endsSession(error)) {
      await first(readSession);
    }
    say(open && session !== state.session ? `${text} ${open}` : text);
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

// Run `work` with `button` switched off, and say why it was refused.
async function during(button, work) {
  if (busy.has(button)) {
    return;
  }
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
    }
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
  state.session += 1;
  [...busy.keys()].forEach(release);
  $("delete-password").value = "";
  own.forget();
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
  $("register-password").value = "";
  $("register-consent").checked = false;
  await signedIn(session);
}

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

onSubmit($("delete-form"), $("delete-button"), async () => {
  const password = $("delete-password").value;
  $("delete-password").value = "";
  await api("DELETE", "/api/account", { password });
  $("who-name").textContent = "";
  await signedOut();
});

$("logout").addEventListener("click", () =>
  during($("logout"), async () => {
    await api("POST", "/api/logout");
    const open = own.unsettled();
    $("who-name").textContent = "";
    if (open) {
      await first(signedOut);
      say(open);
    } else {
      await signedOut();
    }
  }));

// Called once, by the page's own script, when all of it is declared.
function start(given) {
  own = given;
  readSession().catch(explain);
}
