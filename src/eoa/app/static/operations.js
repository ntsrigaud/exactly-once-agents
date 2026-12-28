"use strict";

// The operations page (ADR 0013, Section 8): what the user's next order will meet. It uses what
// `app.js`, loaded before it, declares.
//
// The page concludes nothing on its own: a setting is shown as chosen once the server has
// answered so.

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

const ops = {
  settings: null, // as the server answered last; null while they are not known
  wanted: {}, // the choices that were not sent yet
  saving: null, // the one loop that sends them
  changes: 0, // counts the changes sent and answered: an older reading is not shown
  follower: null, // the one loop that reads the page again
  left: 0, // how often it still does
  last: "", // what the last reading found
};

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
    await (passes(error) ? readAgain() : explain(error));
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
async function readAgain() {
  ops.settings = null;
  try {
    [ops.settings] = await readOwn(SETTINGS);
    say(MESSAGES.choice_unanswered);
  } catch (error) {
    await explain(passes(error) ? new Refused(error.status, "choice_unknown") : error);
  }
}

// --- reading the page again -------------------------------------------------------------------------

// Read everything on the page and show it, unless another reading has begun since. It gives
// whether anything has changed.
async function look(mine) {
  const { changes } = ops;
  const [settings] = await readOwn(SETTINGS);
  if (ops.follower !== mine) {
    return false;
  }
  if (changes === ops.changes) {
    ops.settings = settings;
  }
  showSettings();
  const found = JSON.stringify([settings]);
  const changed = found !== ops.last;
  ops.last = found;
  return changed;
}

// Read the page again and again, since an order is paid on another page and runs by itself. It
// ends after LOOKS readings without anything new.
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
    }
    if (ops.follower !== mine) {
      return;
    }
    await pause(POLL_SLOW_MS);
    if (ops.follower !== mine) {
      return;
    }
  }
  ops.follower = null;
}

// --- what each control does, and what `app.js` calls --------------------------------------------------

for (const id of ["fix-both", "fix-none"]) {
  $(id).addEventListener("change", () => choose({ fix: $(id).value }));
}
for (const id of ["fault-none", "fault-crash", "fault-reply"]) {
  $(id).addEventListener("change", () => choose({ next_fault: $(id).value }));
}

function forgetOperations() {
  ops.settings = null;
  ops.wanted = {};
  ops.saving = null;
  ops.follower = null;
  ops.last = "";
  showSettings();
  $("next-order").textContent = "";
}

start({
  welcome: async () => {},
  forget: forgetOperations,
  show: async () => {
    follow();
  },
  unsettled: () => "",
});
