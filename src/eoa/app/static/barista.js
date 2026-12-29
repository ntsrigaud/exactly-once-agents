"use strict";

// The talk with the barista on the shop's page (ADR 0014, Sections 6 and 7), who is the assistant of
// the server's routes: the message and the wait for its answer, a wish with its labels and products,
// and an order in words, which fills the basket. `shop.js` says how the parts go together.
//
// - `checkout.js` uses from here: `talk`, `showChange` and `takenBack`, since the talk shows the
//   basket too; `shop.js` uses `forgetTalk`.
// - This part uses from `menu.js`: `readProducts`, `drawing` and `askMilk`.
// - It uses from `checkout.js`: `addByHand`, `putAll`, `undo`, `restore`, `lineFor`, `isAlike`,
//   `basketTotal` and `sayLeft`.
// - It uses from `shop.js`: `MARKS` and `listed`.

const CLOCK_MS = 1000; // how often the page writes for how long the barista has been thinking
const EXAMPLES = [
  "Something warm, not too strong, under $5",
  "Two bags of dark roast and a mug, please",
  "An iced drink without caffeine",
];
const THINKING = "The barista is thinking. This takes a few seconds, and up to three minutes on a slow machine. The menu and your basket work all the while. You can send your next message after the answer, or once you have stopped this one.";
const STOPPED = "You stopped this message, so nothing comes of it. The barista may still be busy with it for a while, so your next answer can take longer.";
const BY_HAND = "You can still add products by hand, from the menu.";

// The words with which a text may speak of milk, in any way: the plainest of those that
// `src/eoa/model/words.py` and `order.py` know. One too many only asks the customer to check.
const OF_MILK = /milk|dairy|lactose|cream|vegan|allerg|intoleran|\b(?:oat|soy|almond|coconut|rice|skim|semi|cow|full|whole|regular|normal|ordinary|standard|usual|plain|black)/i;

// What the shop left out of a wish to find the nearest products (ADR 0014, Section 6), by its field.
const LEFT_OUT = {
  sweetness: "how sweet it is",
  strength: "how strong it is",
  served: "whether it is hot or iced",
  group: "the part of the menu",
  max_cents: "the highest price",
};

// The talk with the barista. It is here and on the screen alone: the server keeps none of it, and
// it goes with the page, the session and the user.
const talk = {
  turns: [], // each message of the customer's with what came of it
  waiting: null, // the turn whose answer is awaited
  shown: [], // the products shown last, as on their cards, which a follow-up may name by their place
};

// --- the barista: the talk --------------------------------------------------------------------------------

// What a screen reader is told of an answer, once: the talk itself is no live region.
function tell(text) {
  write("assistant-said", text);
}

function showTalk() {
  $("assistant-talk").replaceChildren(...talk.turns.map(({ node }) => node));
  $("assistant-talk-region").hidden = !talk.turns.length;
  $("assistant-examples").hidden = talk.turns.length > 0;
}

// Bring a turn to the top of the talk, and leave the page where the customer has it.
function bringUp(turn) {
  $("assistant-talk-region").scrollTop = turn.node.offsetTop;
}

// A message of the customer's, with the place for its answer.
function addTurn(text) {
  const turn = {
    text,
    words: make("p", "words", ""), // the sentence of the answer, and below it all the rest
    rest: make("div", "rest"),
    before: null, // the basket's lines before this answer changed them, while that can be undone
    last: [], // the buttons that are there only so long
    cards: [], // the products it shows, each with the place where its count in the basket stands
    now: null, // the basket as it is, in the last answer that has changed it
  };
  turn.words.tabIndex = -1; // it takes the focus of a button that is gone
  turn.answer = make("div", "answer", make("span", "unseen", "The barista: "), turn.words, turn.rest);
  turn.answer.hidden = true;
  turn.node = make("li", "turn",
    make("p", "mine", make("span", "unseen", "You: "), make("span", "", text)),
    turn.answer);
  talk.turns.push(turn);
  showTalk();
  bringUp(turn);
  return turn;
}

function answerWith(turn, words, ...rest) {
  turn.words.textContent = words;
  turn.rest.replaceChildren(...rest);
  turn.answer.hidden = false;
}

// Nothing came of the message: say why. The menu is there all the same.
function answerNot(turn, why) {
  answerWith(turn, why);
  tell(why);
  bringUp(turn);
}

// Give the customer a text back that led to nothing, unless they have begun another.
function giveBack(text) {
  if (!$("assistant-text").value) {
    $("assistant-text").value = text;
  }
}

// --- the time the barista takes --------------------------------------------------------------------

function lasted(ms) {
  const seconds = Math.floor(ms / 1000);
  return seconds < 60
    ? `${seconds} ${seconds === 1 ? "second" : "seconds"}`
    : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

// Write for how long this turn has been waited for, until it is not waited for any more.
async function runClock(turn) {
  const since = performance.now();
  while (talk.waiting === turn) {
    write("assistant-clock", `So far: ${lasted(performance.now() - since)}`);
    await pause(CLOCK_MS);
  }
}

// Wait for the answer to `turn`, or with null for none.
function waitFor(turn) {
  talk.waiting = turn;
  $("assistant-waiting").hidden = !turn;
  write("assistant-status", turn ? THINKING : "");
  if (turn) {
    runClock(turn);
  }
}

// The request is not taken back, since the model would not stop for it: its answer is dropped
// when it comes, and the next message can be sent at once.
function stopWaiting() {
  const { waiting: turn } = talk;
  if (!turn) {
    return;
  }
  waitFor(null);
  release($("assistant-button"));
  giveBack(turn.text);
  answerNot(turn, STOPPED);
  $("assistant-text").focus(); // the button is gone
}

// --- an order: what it has changed in the basket -----------------------------------------------------

// The marks of the lines that were added, said once in the answer: the basket may be far below
// it, and a mark there is not read out. The lines themselves carry the sentences of `MARKS`.
function toCheck(added) {
  const marked = (mark) => added.filter(({ marks }) => marks.includes(mark)).map(({ name }) => name);
  const [unclear, counts, two, milks] = ["product", "quantity", "which", "milk"].map(marked);
  return [
    unclear.length ? `Please check ${listed(unclear)}: your text does not clearly name ${unclear.length > 1 ? "them" : "it"}.` : "",
    counts.length ? `Please check the quantity of ${listed(counts)}: it may not be the one in your text.` : "",
    two.length ? `Please check ${listed(two)}: your text may mean another product with this name.` : "",
    milks.length ? `Please check the milk of ${listed(milks)}: it may not be the one you asked for.` : "",
  ].filter(Boolean).join(" ");
}

function checkNotes(sentences) {
  return sentences.filter(Boolean).map((each) => make("p", "check-note", each));
}

function smallButton(words, more, work) {
  const button = make("button", "plain small", make("span", "", words), unseen(more));
  button.type = "button";
  button.addEventListener("click", work);
  return button;
}

// Whether this is the second click of a double click. The browser counts them in `detail`.
function isSecond({ detail }) {
  return detail > 1;
}

// Put the lines of an answer into the basket and say so, with the basket as it is now. Nothing
// is ordered by it. `turn` can be filled again, with a line changed.
function fill(turn, lines) {
  const { added, cut } = putAll(lines);
  const missing = lines.some(({ marks }) => marks.includes("missing")) ? MARKS.missing : "";
  const words = added.length
    ? `Added to your basket: ${someOf(added)}.`
    : "Nothing was added to your basket.";
  const why = checkNotes([cut, toCheck(added), missing]);
  $("basket-status").textContent = ""; // it is said here
  sayLeft("");
  if (added.length) {
    for (const each of talk.turns.filter(({ now }) => now)) {
      each.now.remove();
      each.now = null;
    }
    const others = lines.flatMap((line, at) => (lineFor(line) ? line.others || [] : [])
      .filter((id) => shop.products.has(id))
      .map((id) => smallButton(`Take ${shop.products.get(id).name} instead`, `of ${named(line)}`, (event) => {
        if (!isSecond(event)) { // the button for the way back has taken its place
          takeOther(turn, lines, at, id);
        }
      })));
    const undone = smallButton("Undo", "what was added by this answer", () => undo(turn.words));
    const basket = make("a", "", "Go to your basket");
    basket.href = "#basket-title";
    turn.before = shop.before;
    turn.last = [...others, undone];
    turn.lines = make("ul", "now-lines");
    turn.now = make("div", "now",
      make("strong", "", "Your basket now"),
      turn.lines,
      make("div", "actions", undone, basket));
    answerWith(turn, words, ...why, make("div", "others", ...others), turn.now);
  } else {
    answerWith(turn, words, ...why);
  }
  showChange(turn);
  tell([words, ...why.map(({ textContent }) => textContent)].join(" "));
}

// A word of the text names two products (ADR 0014, Section 6): take the other one. It is one
// change with the rest of the answer, so its button is there while that change is the last.
function takeOther(turn, lines, at, id) {
  const { [at]: line } = lines;
  const { product_id, name, price_cents, options } = shop.products.get(id);
  // The milk that the answer gave, which goes along over a product without any. An answer for such
  // a product does not say whether the text refused milk, so the default is then to be checked.
  const milk = line.milk || { option_id: line.option_id ?? null, unsure: line.marks.includes("milk") };
  const same = options.find(({ option_id }) => option_id === milk.option_id);
  const unsure = options.length > 0 && (!same || milk.unsure);
  const chosen = {
    product_id,
    name,
    price_cents,
    ...(same || options[0]),
    quantity: line.quantity,
    marks: [...line.marks.filter((mark) => mark !== "which" && mark !== "milk"), ...(unsure ? ["milk"] : [])],
    milk,
    others: [line.product_id, ...line.others.filter((each) => each !== id)],
  };
  restore();
  fill(turn, lines.map((each, place) => (place === at ? chosen : each)));
  turn.words.focus(); // the button is gone
}

function takenBack(turn) {
  answerWith(turn, `Taken back, so your basket is as it was before. ${turn.words.textContent.replace("Added to your basket", "It had added")}`);
  Object.assign(turn, { before: null, last: [], now: null });
}

// The basket has changed: show in a turn what its products have in it, and the basket itself.
function showChange({ before, last, cards, now, lines }) {
  for (const { product_id: id, count } of cards) {
    const held = shop.basket.reduce((sum, line) => sum + (line.product_id === id ? line.quantity : 0), 0);
    count.textContent = held ? `${held} in your basket` : "";
  }
  for (const button of last) {
    button.hidden = before !== shop.before; // another change is the last one now
  }
  if (now) {
    const shown = shop.basket.map((line) => [`${line.quantity}\u00a0×\u00a0${line.name}`, line.price_cents * line.quantity]);
    lines.replaceChildren(...[...shown, ["Total", basketTotal()]].map(([words, cents]) =>
      make("li", "now-line", make("span", "", words), make("span", "", ` ${money(cents)}`))));
  }
}

// --- a wish: its labels, and the products that code has chosen for it --------------------------------

// The words of one part of a wish: the menu's own, but for the highest price.
function wordsOf(field, value) {
  if (field === "max_cents") {
    return `up to ${money(value)}`;
  }
  const milk = [...shop.products.values()].flatMap(({ options }) => options).find(({ option_id }) => option_id === value);
  return shop.words[field][value] || (milk ? milk.option_name : value);
}

function showLabels({ labels, wish }) {
  for (const { field, item } of labels) {
    item.hidden = !(field in wish);
  }
}

function wishCard(product) {
  const add = smallButton("Add", named(product), (event) => {
    if (!isSecond(event)) { // it is no second cup
      addByHand(product);
    }
  });
  const { options = [] } = shop.products.get(product.product_id) || {};
  const milk = options.length
    ? [smallButton("Other milk", `for ${product.name}`, () => askMilk(shop.products.get(product.product_id), product.option_id))]
    : [];
  const count = make("p", "count", "");
  const node = make("li", "pick",
    make("div", "art", drawing(product)),
    make("div", "pick-what",
      make("strong", "", product.name),
      make("p", "hint", product.option_name ? `with ${product.option_name}` : ""),
      make("p", "hint", product.reason),
      count),
    make("strong", "price", money(product.price_cents)),
    make("div", "pick-do", add, ...milk));
  return { node, count, product_id: product.product_id };
}

function moreOf({ products, more }) {
  return more ? `There ${more === 1 ? "is" : "are"} ${more} more like ${products.length === 1 ? "it" : "them"}.` : "";
}

// Show the products of the last answer to the wish, and say it. The nearest ones are not said to
// be what was asked for. `trouble` is why a label could not be removed.
function showProducts(turn, trouble = "") {
  const none = !Object.keys(turn.wish).length;
  const { products, left_out: left, marks, ...rest } = none ? { products: [], marks: [] } : turn.kept;
  let words = "Nothing on the menu fits what you asked for. You can remove a label, or look at the menu.";
  if (none) {
    words = "No label is left, so there is nothing to choose by. Write what you would like, or look at the menu.";
  } else if (left) {
    words = `Nothing on the menu is all of what you asked for. ${products.length === 1 ? "This is" : "These are"} the nearest, leaving out ${LEFT_OUT[left]}.`;
  } else if (products.length) {
    words = "On the menu, this is what you asked for.";
  }
  const why = checkNotes([marks.includes("price") ? MARKS.price : "", trouble]);
  const more = moreOf({ products, ...rest });
  turn.words.textContent = words;
  turn.answer.hidden = false;
  turn.looked.hidden = none;
  for (const { field, about } of turn.labels) {
    about.textContent = field === left ? ", left out" : "";
  }
  turn.cards = products.map(wishCard);
  turn.notes.replaceChildren(...why);
  turn.list.replaceChildren(...turn.cards.map(({ node }) => node));
  turn.more.textContent = more;
  showChange(turn);
  talk.shown = products;
  const names = products.length ? `: ${listed(products.map(named))}.` : ".";
  tell([words.replace(/\.$/, names), more, ...why.map(({ textContent }) => textContent)].filter(Boolean).join(" "));
}

// The answer to a wish (ADR 0014, Section 6): each part of it as a label that can be removed, and
// at most three products to add. Nothing goes into the basket by itself. The labels and what is
// around them are made once, so that the focus stays on them when the products change.
function showWish(turn, answer) {
  turn.kept = answer;
  turn.wish = answer.wish;
  if (!turn.labels) {
    turn.labels = Object.entries(answer.wish).map(([field, value]) => {
      const about = make("span", "", "");
      const button = make("button", "label", make("span", "unseen", "Remove "), make("span", "", wordsOf(field, value)), about);
      button.type = "button";
      button.addEventListener("click", (event) => {
        if (!isSecond(event)) { // the next label has moved under the pointer
          removeLabel(turn, field).catch(explain);
        }
      });
      return { field, button, about, item: make("li", "", button) };
    });
    turn.looked = make("div", "looked", make("span", "hint", "I looked for"), make("ul", "labels", ...turn.labels.map(({ item }) => item)));
    turn.notes = make("div", "notes");
    turn.list = make("ul", "picks");
    turn.more = make("p", "hint more", "");
    turn.rest.replaceChildren(turn.looked, turn.notes, turn.list, turn.more);
  }
  showLabels(turn);
  showProducts(turn);
}

// Choose again without one part of the wish. The model is not asked, so this takes no time.
async function removeLabel(turn, field) {
  const { [field]: gone, ...wish } = turn.wish;
  const at = turn.labels.findIndex((each) => each.field === field);
  turn.wish = wish;
  turn.asked = (turn.asked || 0) + 1;
  const { asked } = turn;
  say("");
  tell("");
  showLabels(turn);
  const left = turn.labels.filter((each) => each.field in wish);
  const next = left.find((each) => turn.labels.indexOf(each) > at) || left.at(-1);
  if (!next) {
    showProducts(turn);
    turn.words.focus();
    return;
  }
  next.button.focus();
  try {
    const answer = await api("POST", "/api/assistant", { wish });
    if (asked === turn.asked) { // no other label was removed meanwhile
      showWish(turn, answer);
    }
  } catch (error) {
    if (!(error instanceof Refused)) {
      throw error;
    }
    if (asked !== turn.asked) {
      return;
    }
    turn.wish = turn.kept.wish; // none of its labels went
    showLabels(turn);
    if (endsSession(error)) {
      throw error;
    }
    showProducts(turn, `The label is back, since the products could not be chosen again. ${messageOf(error)}`);
  }
}

// --- a message to the barista --------------------------------------------------------------------------

// A line of a follow-up, with the milk of its product's card in `shown`. The server gets the ids
// alone, so after oat milk was shown it reads "the first one" as whole milk, the default. A text
// without a word of milk chose what is on the card. Any other milk than the card's is to be
// checked, and so is one that is not the default or has a mark: the server had a reason for it.
function asOnCard(line, shown, text) {
  const card = shown.find(({ product_id }) => product_id === line.product_id);
  if (!card || isAlike(card, line)) {
    return line;
  }
  const { options } = shop.products.get(line.product_id);
  const silent = options[0].option_id === line.option_id && !line.marks.includes("milk") && !OF_MILK.test(text);
  return silent
    ? { ...line, option_id: card.option_id, option_name: card.option_name }
    : { ...line, marks: [...new Set([...line.marks, "milk"])] };
}

function showAnswer(turn, answer, shown) {
  if (answer.refusal) {
    const failed = answer.refusal.startsWith("model_"); // the barista's failure, not the text's
    giveBack(turn.text);
    answerNot(turn, failed ? `${answer.reason} ${BY_HAND}` : answer.reason);
  } else if (answer.wish) {
    showWish(turn, answer);
  } else {
    fill(turn, answer.lines.map((line) => asOnCard(line, shown, turn.text)));
  }
  bringUp(turn);
}

// Send a text, with what was shown before it, and show what comes of it. An answer that is not
// waited for any more, since it was stopped or its session has ended, changes nothing.
async function askBarista(text) {
  const { shown } = talk;
  const turn = addTurn(text);
  const isAwaited = () => talk.waiting === turn;
  tell("");
  waitFor(turn);
  let answer;
  try {
    await readProducts(); // for the words and the drawings of the answer
    if (!isAwaited()) {
      return;
    }
    const ids = shown.map(({ product_id }) => product_id);
    answer = await api("POST", "/api/assistant", ids.length ? { text, shown: ids } : { text });
  } catch (error) {
    if (!isAwaited()) {
      return;
    }
    waitFor(null);
    if (!(error instanceof Refused)) {
      throw error;
    }
    giveBack(text);
    if (endsSession(error)) {
      talk.turns = talk.turns.filter((each) => each !== turn); // it was not read
      showTalk();
      throw error;
    }
    answerNot(turn, `${messageOf(error)} ${BY_HAND}`);
    return;
  }
  if (isAwaited()) {
    waitFor(null);
    showAnswer(turn, answer, shown);
  }
}

async function sendMessage() {
  const text = $("assistant-text").value;
  if (!text.trim()) {
    say(MESSAGES.invalid_text);
    return;
  }
  $("assistant-text").value = "";
  await askBarista(text);
}

// --- what each control does, and what goes with the user --------------------------------------------

onSubmit($("assistant-form"), $("assistant-button"), sendMessage);

$("examples").replaceChildren(...EXAMPLES.map((text) => {
  const example = make("button", "plain small", text);
  example.type = "button";
  example.addEventListener("click", () => {
    during($("assistant-button"), () => askBarista(text));
    $("assistant-talk-region").focus({ preventScroll: true }); // the examples are gone
  });
  return example;
}));
$("assistant-stop").addEventListener("click", stopWaiting);
$("assistant-text").addEventListener("keydown", (event) => {
  // A key that ends the writing of a character, as of Japanese, sends nothing.
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("assistant-form").requestSubmit();
  }
});

function forgetTalk() {
  waitFor(null);
  talk.turns = [];
  talk.shown = [];
  showTalk();
  for (const id of ["assistant-said", "assistant-clock"]) {
    $(id).textContent = "";
  }
  $("assistant-text").value = "";
}
