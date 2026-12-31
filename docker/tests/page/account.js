// The scenarios of the account (`src/eoa/app/static/shop.js`): its creation with the consent and its
// deletion, and that a session that ends or changes leaves nothing of a user on any part of the page.
// `../page_harness.js` runs this file, and all that is declared there can be used here.

const nobody = () => {
  replies["GET /api/session"] = [401, { error: "unauthenticated" }];
};
before({
  a_visitor_is_shown_one_form_and_can_change_to_the_other: nobody,
  without_the_text_on_what_is_stored_no_account_is_made() {
    nobody();
    replies["GET /api/consent"] = DOWN;
  },
  a_session_that_ended_before_a_reload_has_emptied_the_basket_and_says_so() {
    nobody();
    stored.set("eoa-basket", JSON.stringify({ user: "alice", lines: [{ product_id: "dark", option_id: null, quantity: 1 }] }));
  },
});

scenarios({
  async an_account_of_an_earlier_consent_text_is_told_what_to_do() {
    replies[ORDER] = [422, { error: "consent_required" }];
    await orders();
    assert.match($("message").textContent, /text.*has changed/);
    assert.match($("message").textContent, /delete.*account.*register again/i);
    assert.equal($("signed-in").hidden, false, "the user can still read and delete");
    // At the registration it is the page that is old, and there is no account to delete.
    await logsOut();
    replies["POST /api/register"] = [422, { error: "consent_required" }];
    $("register-consent").checked = true;
    await $("register-form").fire("submit");
    assert.match($("message").textContent, /Reload the page/);
    assert.doesNotMatch($("message").textContent, /delete/i);
  },

  async every_value_is_shown_as_text() {
    const odd = { product_id: "dark", name: MARKUP, price_cents: 1450, quantity: 1, line_cents: 1450 };
    replies["GET /api/session"] = [200, { username: MARKUP, csrf: "c5rf", expires_at: EXPIRES }];
    replies["POST /api/login"] = replies["GET /api/session"];
    await $("login-form").fire("submit");
    replies[ASSISTANT] = [200, { lines: [{ ...odd, marks: ["quantity"] }] }];
    await types(MARKUP);
    assert.equal(asked(ASSISTANT)[0].body.text, MARKUP);
    assert.ok(mine().includes(MARKUP));
    assert.ok(told().includes(MARKUP));
    assert.equal(basket()[0][0], MARKUP);
    replies[ASSISTANT] = wished({ products: [{ ...found("mug"), name: MARKUP, reason: MARKUP }] });
    await types("something");
    assert.equal(cards()[0].textContent.split(MARKUP).length, 4, "its name twice, and its reason");
    replies[ORDER] = [201, order({ recipient: MARKUP, lines: [odd] })];
    await orders();
    const shown = $("order-recipient");
    assert.deepEqual([shown.textContent, shown.children], [MARKUP, []]);
    assert.ok($("order-lines").textContent.includes(MARKUP));
    servePaid(paid({ recipient: MARKUP, lines: [odd] }));
    await confirms();
    assert.deepEqual([$("who-name").textContent, $("who-name").children], [MARKUP, []]);
    assert.ok($("orders").textContent.includes(MARKUP));
    assert.ok($("result-details").textContent.includes(MARKUP));
    replies[ASSISTANT] = [200, { refusal: "declined", reason: MARKUP }];
    await types("anything");
    assert.equal(told(), MARKUP);
    assert.deepEqual(parts(turns().at(-1), "words")[0].children, []);
  },

  async an_account_is_created_with_the_consent_that_was_shown() {
    await logsOut();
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
    scrolled.length = 0; // this server refuses nothing, and the first try has logged in too
    await $("register-form").fire("submit");
    assert.deepEqual(scrolled, [[0, 0]], "the shop is shown from its top, not from below the form");
    assert.equal(asked("POST /api/register")[1].body.consent_version, "2");
    assert.equal($("signed-in").hidden, false);
    assert.equal($("register-password").value, "", "no password is left in the page");
  },

  async a_visitor_is_shown_one_form_and_can_change_to_the_other() {
    const shown = () => ["login", "register"].filter((name) => !$(`${name}-part`).hidden);
    assert.deepEqual(shown(), ["register"], "nobody has logged in here before");
    assert.equal(all($("sign-art"), "svg").length, 1, "beside one drawing");
    assert.equal($("account-swap").textContent, "I have an account");
    $("register-username").value = "ada";
    $("register-password").value = "a long password";
    $("account-swap").fire("click");
    assert.deepEqual(shown(), ["login"]);
    assert.equal($("account-swap").textContent, "Create an account");
    assert.equal(focused, $("login-title"));
    assert.equal($("login-username").value, "ada", "what was typed is kept");
    assert.deepEqual([$("login-password").value, $("register-password").value], ["", ""], "but no password");
    // A refusal says why, and is gone with the form that it was about.
    replies["POST /api/login"] = [401, { error: "invalid_credentials" }];
    $("login-password").value = "another password";
    await $("login-form").fire("submit");
    assert.match($("message").textContent, /username or the password is wrong/);
    assert.deepEqual([$("login-username").value, $("login-password").value], ["ada", ""]);
    assert.deepEqual(shown(), ["login"]);
    $("account-swap").fire("click");
    assert.deepEqual(shown(), ["register"]);
    assert.equal($("register-username").value, "ada");
    assert.equal($("message").hidden, true);
    assert.equal(asked("POST /api/register").length, 0);
    // Who has an account is asked for its password, and who has deleted it can make another.
    await logsIn("alice");
    await logsOut();
    assert.deepEqual(shown(), ["login"]);
    await logsIn("alice");
    replies["DELETE /api/account"] = [204, null];
    await $("delete-form").fire("submit");
    await settled();
    assert.deepEqual(shown(), ["register"]);
  },

  async without_the_text_on_what_is_stored_no_account_is_made() {
    assert.equal($("consent-none").hidden, false, "it is said beside the form");
    $("register-username").value = "ada";
    $("register-password").value = "a long password";
    $("register-consent").checked = true;
    await $("register-form").fire("submit");
    assert.match($("message").textContent, /database/);
    assert.equal(asked("POST /api/register").length, 0);
    await $("consent-again").fire("click");
    assert.equal($("consent-none").hidden, false, "still not there");
    // The text comes with the next try. The box was ticked without it, so it is to be read first.
    replies["GET /api/consent"] = [200, { version: "2", text: "the text" }];
    await $("register-form").fire("submit");
    assert.equal(asked("POST /api/register").length, 0);
    assert.equal($("consent-text").textContent, "the text");
    assert.equal($("consent-none").hidden, true);
    assert.equal($("register-consent").checked, false);
    assert.match($("message").textContent, /read/);
    replies["POST /api/register"] = [201, { status: "registered" }];
    replies["POST /api/login"] = [200, { username: "ada", csrf: "c5rf", expires_at: EXPIRES }];
    $("register-consent").checked = true;
    await $("register-form").fire("submit");
    assert.equal(asked("POST /api/register")[0].body.consent_version, "2");
  },

  async a_logout_is_at_the_end_of_the_page_too() {
    await logsIn("alice");
    adds("mug");
    focused = $("logout-here");
    replies["POST /api/logout"] = DOWN;
    await $("logout-here").fire("click");
    assert.match(message(), /database/);
    assert.deepEqual([$("signed-in").hidden, focused], [false, $("logout-here")]);
    replies["POST /api/logout"] = [204, null];
    await $("logout-here").fire("click");
    await settled();
    assert.equal(asked("POST /api/logout").length, 2);
    assert.deepEqual([$("signed-in").hidden, $("who-name").textContent, basket()], [true, "", []]);
  },

  async what_is_said_of_a_payment_stays_when_the_form_changes() {
    await losesConfirmation();
    await logsOut();
    const words = /may have started.*look at your orders/;
    assert.match(message(), words);
    for (let times = 0; times < 2; times += 1) {
      $("account-swap").fire("click");
      assert.match(message(), words);
    }
  },

  async the_focus_is_not_lost_between_the_account_and_the_shop() {
    assert.equal(hasFocus(), false, "a page that was just opened takes none");
    await logsOut();
    assert.equal(focused, $("login-title"));
    // A refused login gives the focus back to its button, which was switched off meanwhile.
    focused = $("login-button");
    replies["POST /api/login"] = [401, { error: "invalid_credentials" }];
    await $("login-form").fire("submit");
    assert.equal(focused, $("login-button"));
    assert.equal(hasFocus(), true);
    await logsIn("alice");
    assert.deepEqual([focused, hasFocus()], [$("assistant-title"), true]);
    replies["DELETE /api/account"] = [204, null];
    $("orders-link").fire("click");
    await $("delete-form").fire("submit");
    await settled();
    assert.deepEqual([focused, hasFocus()], [$("register-title"), true]);
    // The button that reads the text again goes with what it was for.
    replies["GET /api/consent"] = [200, { version: "3", text: "the new text" }];
    await $("consent-again").fire("click");
    assert.deepEqual([focused, hasFocus()], [$("register-consent"), true]);
  },

  async an_account_is_deleted_with_its_password() {
    replies["DELETE /api/account"] = [409, { error: "run_in_flight" }];
    $("delete-password").value = "a long password";
    await $("delete-form").fire("submit");
    assert.match($("message").textContent, /is still running.*Nothing was deleted/);
    assert.equal($("delete-password").value, "");
    assert.equal($("deleted").hidden, true);
    replies["DELETE /api/account"] = [204, null];
    $("delete-password").value = "a long password";
    await $("delete-form").fire("submit");
    await settled();
    assert.deepEqual(asked("DELETE /api/account")[1].body, { password: "a long password" });
    assert.equal($("signed-out").hidden, false);
    assert.equal($("signed-in").hidden, true);
    assert.equal($("deleted").hidden, false, "the login page confirms it");
    assert.equal($("message").hidden, true);
    assert.deepEqual(scrolled.at(-1), [0, 0], "from its top, where it is said");
    await logsIn("bob");
    assert.equal($("deleted").hidden, true);
    await logsOut();
    assert.equal($("deleted").hidden, true, "a logout deletes nothing");
  },

  async a_wrong_password_at_the_deletion_is_said_to_be_that() {
    replies["DELETE /api/account"] = [401, { error: "invalid_credentials" }];
    $("delete-password").value = "another password";
    await $("delete-form").fire("submit");
    assert.equal(message(), "The password is wrong. Nothing was deleted.", "no username was asked for");
    assert.equal($("signed-in").hidden, false);
    assert.equal($("delete-password").value, "");
    // A login does not say which of the two is wrong.
    await logsOut();
    replies["POST /api/login"] = [401, { error: "invalid_credentials" }];
    await $("login-form").fire("submit");
    assert.equal(message(), "The username or the password is wrong.");
  },

  async what_another_tab_s_user_ordered_is_not_shown_under_the_old_name() {
    for (const change of [LIST, "GET /api/statement"]) {
      await lists(paid());
      await logsOut();
      await lists(paid());
      const bobs = paid({ order_id: "o7", total_cents: 7700 });
      const seen = [];
      const looks = () => seen.push([$("who-name").textContent, /\$77\.00/.test($("orders").textContent + $("statement").textContent)]);
      // Bob logs in from another tab just before this read of the page: the cookie is his now.
      const own = replies[change];
      let changed = false;
      const changesOver = () => {
        if (!changed) {
          changed = true;
          answersWith(bobs);
          replies["GET /api/session"] = () => {
            looks();
            return [200, { username: "bob", csrf: "c5rf of bob", expires_at: EXPIRES }];
          };
        }
        looks();
        return replies[change] === changesOver ? own : replies[change];
      };
      replies[change] = changesOver;
      await shows(0);
      looks();
      assert.ok(changed);
      assert.ok(seen.length > 1);
      assert.deepEqual(seen.filter(([name, his]) => name === "alice" && his), [], change);
      assert.deepEqual(seen.at(-1), ["bob", true], "the page is bob's now");
      assert.match($("message").textContent, /another tab/);
      assert.equal($("result").hidden, true);
      await logsOut();
    }
  },

  async nothing_of_a_user_is_left_for_the_next() {
    await lists(paid({}, 2));
    await shows(0);
    replies[ASSISTANT] = [200, { lines: [line("dark", 2, ["missing"])] }];
    await types("two dark roasts and a kettle");
    replies[ASSISTANT] = wished();
    await types("something warm");
    $("assistant-text").value = "a text not sent";
    await orders();
    $("delete-password").value = "a long password";
    // The browser keeps in the two forms what alice typed there, also while the shop is shown.
    for (const id of ["login-username", "register-username", "login-password", "register-password"]) {
      $(id).value = "alice";
    }
    await logsOut();
    for (const id of ["login-username", "register-username", "login-password", "register-password"]) {
      assert.equal($(id).value, "", id);
    }
    $("account-swap").fire("click");
    assert.equal($("register-username").value, "", "nor does the other form say who was here");
    $("account-swap").fire("click");
    // The next user's list does not come.
    replies[LIST] = DOWN;
    await logsIn("bob");
    assert.equal($("signed-in").hidden, false);
    for (const id of ["orders", "statement", "basket-lines", "order-lines", "result-steps", "assistant-talk"]) {
      assert.equal($(id).children.length, 0, id);
    }
    for (const id of ["order", "result", "order-form", "assistant-talk-region", "assistant-waiting", "statement-double", "unanswered"]) {
      assert.equal($(id).hidden, true, id);
    }
    assert.equal($("assistant-examples").hidden, false, "bob begins as alice did");
    for (const id of [
      "assistant-said", "assistant-clock", "assistant-status", "basket-status", "statement-double",
      "statement-total", "order-recipient", "order-total", "outcome-title", "outcome-text", "result-details",
    ]) {
      assert.equal($(id).textContent, "", id);
    }
    for (const id of ["assistant-text", "recipient", "delete-password"]) {
      assert.equal($(id).value, "", id);
    }
    assert.doesNotMatch($("basket-link").textContent, /\d/);
    assert.equal($("products").children.length, PRODUCTS.length, "the products are everybody's");
    // What was shown to alice is not sent with bob's first message.
    await types("the first one");
    assert.deepEqual(asked(ASSISTANT).at(-1).body, { text: "the first one" });
  },

  async an_expired_session_takes_everything_of_the_user_off_the_page() {
    await lists(paid());
    await orders();
    replies["GET /api/session"] = [401, { error: "unauthenticated" }];
    replies[CONFIRM] = [401, { error: "unauthenticated" }];
    await confirms();
    assert.match($("message").textContent, /session has ended/);
    assert.doesNotMatch($("message").textContent, /may have started/, "the server refused it");
    assert.equal($("signed-in").hidden, true);
    assert.equal($("signed-out").hidden, false);
    assert.equal(basket().length, 0);
    assert.equal($("orders").children.length, 0);
    assert.equal($("order").hidden, true);
  },

  async a_session_that_ends_by_itself_says_that_the_basket_was_emptied() {
    const ends = async () => {
      replies["GET /api/session"] = [401, { error: "unauthenticated" }];
      replies[LIST] = [401, { error: "unauthenticated" }];
      await $("orders-link").fire("click");
      await settled();
    };
    adds("dark");
    assert.equal(stored.size, 1);
    await ends();
    assert.equal(message(), "Your session has ended. Please log in again. Your basket was emptied.");
    assert.deepEqual([basket(), stored.size], [[], 0]);
    // Without a product there is nothing to say of it.
    replies[LIST] = NO_ORDERS;
    await logsIn("alice");
    assert.deepEqual([basket(), message()], [[], ""]);
    await ends();
    assert.equal(message(), "Your session has ended. Please log in again.");
  },

  async a_session_that_ended_before_a_reload_has_emptied_the_basket_and_says_so() {
    assert.equal(message(), "Your session has ended. Please log in again. Your basket was emptied.");
    assert.equal(stored.size, 0);
    assert.equal($("signed-out").hidden, false);
    assert.equal(isShown($("login-form")), true, "who is asked to log in sees the form for it");
    // A payment that still goes on is taken up after the login, as after a reload.
    answersWith(paid({ order_id: "o0", total_cents: 700 }), paid(GOING, 0, 0));
    await logsIn("alice");
    assert.equal(warned(), "Your payment of $12.50 has started.");
    answersWith(paid({ order_id: "o0", total_cents: 700 }), paid({}, 2));
    await settled();
    assert.match(warned(), /was charged twice: you paid \$25\.00/);
  },

  async nothing_of_a_basket_is_kept_after_a_logout_or_the_account_s_deletion() {
    adds("dark");
    replies["POST /api/logout"] = DOWN;
    await $("logout").fire("click");
    assert.equal(stored.size, 1, "nobody was logged out");
    await logsOut();
    assert.deepEqual([stored.size, message()], [0, ""], "who logs out knows what it does");
    await logsIn("alice");
    adds("dark");
    replies["DELETE /api/account"] = [204, null];
    await $("delete-form").fire("submit");
    await settled();
    assert.deepEqual([stored.size, message()], [0, ""]);
  },

  async a_session_that_changed_in_another_tab_is_read_again_and_keeps_the_basket() {
    await logsIn("alice");
    adds("dark");
    replies["GET /api/session"] = [200, { username: "alice", csrf: "new", expires_at: EXPIRES }];
    replies[ORDER] = [403, { error: "forgery_check_failed" }];
    await orders();
    assert.match($("message").textContent, /another tab/);
    assert.equal(basket().length, 1);
    replies[ORDER] = [201, order()];
    await orders();
    assert.equal(asked(ORDER).at(-1).headers["X-EOA-CSRF"], "new");
    assert.equal($("order").hidden, false);
  },
});
