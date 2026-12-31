"use strict";

// The shop's page (ADR 0013; ADR 0014, Sections 6 and 7): what its three parts share, the account,
// which is its creation with the consent and its deletion, and the start. The page loads, in this
// order, `app.js`, which every page has; `menu.js`, `barista.js` and `checkout.js`, the parts; and
// this file last, since it starts the page when all of it is declared. They are plain scripts, so
// each sees what the others declare. While it is loaded, a part uses `app.js` and itself alone.
//
// - The parts use from here: `shop`, `MARKS`, `listed` and the sentences of `ORDER_MESSAGES`.
// - This file uses from each part what the part holds in `shop`, and what takes the user off it:
//   `menuState` and `forgetMenu`, `forgetTalk`, `checkoutState` and `forgetCheckout`. To show the
//   shop it uses `readProducts` and `readOrders`, beside the account's form `drawing`, and at the
//   end of a session `maybeStarted`, `ENDED_UNANSWERED` and `keptBasket`.
//
// The page decides nothing about money. The basket and its total are the page's own, for the
// customer to look at; an order is made by the server, which prices it, and what is shown to be
// paid is that stored order. That an order starts at most one payment is the server's rule; the
// button that is switched off at the first click only spares a refusal.

// The operations page's link back finds this tab by its name, with the basket still in it.
window.name = "eoa-shop";

// Why a line of the assistant is to be checked: the sentences of `MARKS` in
// `src/eoa/model/order.py`, in its order, and after them those that the barista adds (ADR 0014,
// Table 8; #242). The reply carries the codes alone.
const MARKS = {
  product: "Your text does not clearly name this product. Please check it.",
  quantity: "This quantity may not be the one in your text. Please check it.",
  missing: "Your text may name another product that is not in the basket. Please check it.",
  which: "Your text may mean another product with this name. Please check it.",
  milk: "The milk may not be the one you asked for. Please check it.",
  price: "The highest price in your text may not have been understood, so none was used. Please check it.",
};

const ORDER_MESSAGES = {
  busy: "Nothing was started, since 4 payments are being made just now, the most at once. Try again in a few seconds.",
  consent_required: "The text about what is stored has changed since you created this account, so nothing new can be stored for it. You can delete the account under Orders and register again, where you read and agree to the new text.",
  invalid_lines: "The basket could not be read. Reload the page and fill it again.",
  invalid_recipient: "The address for the receipt cannot be used. Give one email address, such as name@example.org.",
  invalid_shown: "The menu has changed since this page was opened. Reload the page and ask again.",
  invalid_text: "Type what you would like, in 1 to 500 characters.",
  invalid_wish: "The menu has changed since this page was opened. Reload the page and ask again.",
  no_lines: "Your basket is empty. Add a product first.",
  not_confirmable: "This order was already paid or is too old, so nothing was started just now. Look at your orders before you pay again.",
  order_unanswered: "Nothing was charged for this order: the shop could not take it. Please try again in a moment.",
  quantity_out_of_range: "The quantity of each product must be 1 to 10, and of a drink 1 to 10 with each milk.",
  repeated_product: "The basket names one product twice. Reload the page and fill it again.",
  too_many_lines: "Your order can hold at most 5 different products, and a drink with another milk is one more. Remove one of them.",
  total_out_of_range: "An order's total must be from 1 cent to $10,000.",
  unknown_option: "A drink in your basket cannot be had with this milk any more. Reload the page to see what can.",
  unknown_product: "A product in your basket is not sold any more. Reload the page to see what is.",
  wrong_password: "The password is wrong. Nothing was deleted.",
};
Object.assign(MESSAGES, ORDER_MESSAGES);

// What the page holds: each part says what is its own.
const shop = {
  ...menuState,
  ...checkoutState,
  consentVersion: "", // of the text that is shown with the registration, or "" while there is none
  hasAccount: false, // whether somebody was logged in on this page, and did not delete the account
};

const READ_FIRST = "The text about what is stored is here only now. Please read it and tick the box again.";

// The names in the middle of a sentence: "A, B and C".
function listed(names) {
  return names.join(", ").replace(/, (?=[^,]*$)/, " and ");
}

// --- the account ------------------------------------------------------------------------------------

// The text and its version come together. A box that was ticked before this text was there goes
// back: it cannot have been read.
async function showConsent() {
  try {
    const { version, text } = await api("GET", "/api/consent");
    if (version !== shop.consentVersion) {
      $("register-consent").checked = false;
    }
    shop.consentVersion = version;
    $("consent-text").textContent = text;
  } finally {
    $("consent-none").hidden = shop.consentVersion !== "";
  }
}

// Show one of the two forms, by the first word of its ids. The button offers the other one.
function showForm(name) {
  $("login-part").hidden = name !== "login";
  $("register-part").hidden = name !== "register";
  $("account-swap").textContent = name === "login" ? "Create an account" : "I have an account";
}

function forgetPasswords() {
  for (const id of ["login-password", "register-password"]) {
    $(id).value = "";
  }
}

function changeForm() {
  const [from, to] = $("login-part").hidden ? ["register", "login"] : ["login", "register"];
  $(`${to}-username`).value = $(`${from}-username`).value;
  forgetPasswords();
  if (!$("message").textContent.includes(ENDED_UNANSWERED)) {
    say(""); // what was refused was the other form's, but a payment that may have started is nobody's form's
  }
  showForm(to);
  $(`${to}-title`).focus();
}

$("consent-again").addEventListener("click", () => during($("consent-again"), async () => {
  await showConsent();
  $("register-consent").focus(); // the button is gone
}));
$("account-swap").addEventListener("click", changeForm);
$("logout-here").addEventListener("click", () => logOut($("logout-here")));
$("sign-art").append(drawing({ product_id: "flat" }));

// Who had a session here has an account, and what they had the focus on is gone.
function welcome() {
  showForm(shop.hasAccount ? "login" : "register");
  if (shop.hasAccount) {
    $("login-title").focus();
  }
  return showConsent();
}

onSubmit($("register-form"), $("register-button"), async () => {
  if (!shop.consentVersion) {
    await showConsent();
    say(READ_FIRST);
    return;
  }
  const username = $("register-username").value;
  const password = $("register-password").value;
  // The box is `required`; without it no version is sent, and the server refuses.
  const version = $("register-consent").checked ? shop.consentVersion : "";
  await api("POST", "/api/register", { username, password, consent_version: version });
  await login(username, password);
});

onSubmit($("delete-form"), $("delete-button"), async () => {
  const password = $("delete-password").value;
  $("delete-password").value = "";
  try {
    await api("DELETE", "/api/account", { password });
  } catch (error) {
    // Only the password was asked for here. A login does not say which of the two is wrong.
    throw error.code === "invalid_credentials" ? new Refused(error.status, "wrong_password") : error;
  }
  $("who-name").textContent = "";
  shop.hasAccount = false;
  const shown = signedOut();
  $("deleted").hidden = false;
  $("register-title").focus({ preventScroll: true });
  window.scrollTo(0, 0);
  await shown;
});

// --- what `app.js` calls ----------------------------------------------------------------------------

function forgetShop() {
  forgetMenu();
  forgetTalk();
  forgetCheckout();
  $("deleted").hidden = true;
  forgetPasswords();
  for (const id of ["login-username", "register-username", "delete-password"]) {
    $(id).value = "";
  }
  $("register-consent").checked = false;
}

// The orders are shown whether or not the products can be read, and the other way round.
async function showShop() {
  shop.hasAccount = true;
  const reads = await Promise.allSettled([readProducts(), readOrders()]);
  const failed = reads.find(({ status }) => status === "rejected");
  if (failed) {
    throw failed.reason;
  }
}

// Whose basket is kept had a session before the page was loaded. If that is over, they log in again.
shop.hasAccount = keptBasket() !== null;

start({
  welcome,
  forget: forgetShop,
  show: showShop,
  loginRefused: forgetPasswords,
  loggedIn: () => $("assistant-title").focus({ preventScroll: true }),
  unsettled: () => (maybeStarted() ? ENDED_UNANSWERED : ""),
  emptied: () => (shop.basket.length || (keptBasket() || []).length ? "Your basket was emptied." : ""),
});
