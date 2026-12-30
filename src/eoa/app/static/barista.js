"use strict";

// The talk with the barista on the shop's page (ADR 0014, Sections 6 and 7), who is the assistant of
// the server's routes: the message and the wait for its answer, a wish with its labels and products,
// and an order in words, which fills the basket. `shop.js` says how the parts go together.
//
// The sentences are written here, from what the server's answer says was understood. The model
// writes none of them, so they cannot name a product or a price that the menu does not have.
//
// - `checkout.js` uses from here: `talk`, `showChange` and `takenBack`, since the talk shows the
//   basket too; `shop.js` uses `forgetTalk`.
// - This part uses from `menu.js`: `readProducts` and `drawing`.
// - It uses from `checkout.js`: `addByHand`, `putAll`, `undo`, `restore`, `lineFor`, `isAlike`,
//   `sayLeft`, `removeByHand` and `openBasket`.
// - It uses from `shop.js`: `MARKS` and `listed`.

const CLOCK_MS = 1000; // how often the page writes for how long the barista has been thinking
const QUIET_MS = 5000; // how long the dots alone say so
const MOST_WORDS = 15; // of a sentence that the barista says
const EXAMPLES = [
  "Something warm, not too strong, under $5",
  "Iced, no caffeine",
  "Something sweet",
];
const THINKING = "The barista is thinking.";
const UNKNOWN_MILK = "I could not match that milk. We have whole milk and oat milk."; // the server's reason has 16 words
const LONGEST = "It takes a few seconds, and up to three minutes on a slow machine.";

// The ways to say what can come up in one answer after the other. `freshest` takes the first that
// neither the answer before nor the one after has, so each needs three.
const WAYS = {
  stopped: [
    "You stopped this one. My next answer can take longer.",
    "This one is stopped too. The next may need more time.",
    "Stopped again. It can be a while until the next answer.",
  ],
  byHand: [
    "You can still add products by hand, from the menu.",
    "The menu is there to add products by hand.",
    "Until I can help, add products by hand.",
  ],
  missing: [
    "Did I miss something? Tell me what else you would like.",
    "Is anything left out? Write it to me again.",
    "Was there something more? I may not have caught it.",
  ],
  price: [
    "Which highest price did you mean? I have used none.",
    "What is the most it may cost? I set no limit.",
    "How much at most? I did not catch that.",
  ],
  nothing: [
    "I have nothing like that. Take something off, or look at the menu.",
    "Nothing on the menu is all of that. What can we leave out?",
    "That is one we do not have. Try it with less.",
  ],
  nearest: ["Nothing is quite that. Closest", "Not quite on the menu. Close", "No exact match. The nearest"],
  // The longer one first. Of the others, each has room beside whatever is said of a wish.
  one: ["I’d go for this one.", "Try this.", "How about this?", "Maybe this?"],
  some: ["I’d go for one of these.", "Try these.", "How about these?", "Maybe these?"],
  open: ["Then what would you like?", "So what can I look for?", "What else comes to mind?"],
  withIt: ["Anything with it?", "Anything else?", "What else can I get you?"],
  more: ["Anything else?", "What else can I get you?", "Will that be all?"],
  back: ["Taken back:", "Also taken back:", "Taken back again:"],
  instead: ["What would you like instead?", "What can I get you instead?", "What shall it be, then?"],
  unchanged: ["Nothing was added to your basket.", "Your basket is as it was.", "Nothing new went into your basket."],
  basket: ["Here is your basket.", "This is what you have.", "This is all you have so far."],
  empty: [
    "Your basket is still empty. What would you like?",
    "There is nothing in it yet. What can I get you?",
    "It has nothing to pay for so far. What shall it be?",
  ],
  which: [
    "What shall I change? Please choose it above.",
    "Which one do you mean? Choose it above, please.",
    "I cannot tell what to change. Please choose above.",
  ],
  unclear: ["I did not get that.", "Sorry, I could not follow.", "That one was too hard for me."],
  closest: ["Which of these comes closest?", "Is it one of these?", "Would one of these do?"],
};

// What ends an order at a counter. Whatever says more than that is for the barista to read.
const THAT_IS_ALL = /^(?:(?:no,? )?that(?:['’]s| is) (?:all|it)|nothing else|no|no,? thank(?:s| you)|check ?out)(?:,? (?:thanks|thank you|please))?[.!]*$/i;

// The same words answer a question of the barista's while something is to be checked.
const NO = /^no(?:,? (?:thanks|thank you))?[.!]*$/i;

// The words with which a text may speak of milk, in any way: the plainest of those that
// `src/eoa/model/words.py` and `order.py` know. One too many only asks the customer to check.
const OF_MILK = /milk|dairy|lactose|cream|vegan|allerg|intoleran|\b(?:oat|soy|almond|coconut|rice|skim|semi|cow|full|whole|regular|normal|ordinary|standard|usual|plain|black)/i;

// How a text refuses milk or caffeine: the lists of `src/eoa/model/words.py`, word for word, for the
// answers that do not say it (`refusedIn`). A text that names one of them beside any of `REFUSING` or
// `HEALTH` refuses it. Read too often, it only shows a label more, which can be removed.
const REFUSING = new Set(`
  no not non nothing none neither never without cannot cant dont doesnt isnt wont shouldnt avoid
  avoiding hate dislike quit skip hold minus zero except off free allergic intolerant sensitive less
  low lower stop stopped forbid forbids omit remove exclude excluding refuse leave nor nope nah t
  unable cannt couldnt wouldnt didnt arent wasnt werent havent hasnt hadnt aint mustnt refrain abstain
  hates hated detest despise loathe disgusting gross yuck skipping cut cutting reduce reducing limit
  limiting fewer minimal ditch ban banned forbidden prohibited removed excluded excludes avoids avoided
  quitting stopping refuses clear away against enough already alternative alternatives substitute
  substitutes replace replacement aviod harmful worried wary careful beware unless ew eww pass passed
  reject rejects die kills swore
`.trim().split(/\s+/));
const HEALTH = /^(?:al+erg|intoler|sensitiv|pregnan|breastfe|naus|vomit|sick|ill(?:ness)?$|unwell|stomach|tumm|bell(?:y|ies)$|guts?$|bowel|ibs$|crohn|co?eliac|digest|indigest|reflux|heartburn|bloat|cramp|diarr|rash|hives|itch|migr?ain|headache|ache|anxi|jitter|nervous|palpitat|doctor|medic|diet|condition$|react|trigger|insomnia|hurt|upset|disagree|wreck|ruin|harm|poison|danger|trouble|afraid|scared|fear|problem|issue)/;
// "Milk gives me wind": what milk does to somebody, unless one of the first list comes right after it.
const NOT_AGAINST = new Set(`for in on with to is please and or helps wakes gets so lets kick boost fix`.split(" "));
const OF_ME = new Set(`me my us our him his her them`.split(" "));
// The shop has none of these, and who asks for one does not want cow's milk.
const OTHER_MILKS = "soy|soya|almond|coconut|rice|nut|plant|cashew|hazelnut|macadamia|walnut|pistachio|pea|hemp|goat|sheep";
// What the server writes as one of `REFUSING` before it reads a text, with some words more: "take the
// milk out", "0 milk", "caffeine keeps me up", "instead of milk".
const REFUSING_TOO = new Set(`out nil 0 0% bad makes keeps gives`.split(" "));
const REFUSING_PHRASES = /\b(?:instead of|rather than|(?:any|every)thing but|other than|apart from|aside from|g[ai]ven? up|giving up|done with|as little|too (?:much|many))\b/;
// The words that the server knows with a letter too many, too few or two that changed places.
const MISSPELT = ["without", "nothing", "allergic", "allergy", "intolerant", "intolerance", "stomach", "pregnant"];

// What can be refused: the words that name it, `misspelt` too, and what refuses it all alone.
const REFUSABLE = {
  caffeine: { named: /caffein/, misspelt: ["caffeine"], alone: /\bde?caff?\b|\bdecaf/ },
  milk: {
    named: /milk|dairy|lactose|cream|^oats?$/,
    misspelt: ["milk", "dairy", "lactose"],
    alone: new RegExp(`vegan|\\bplant ?-? ?based|\\bblack c[of]+e+\\b|\\b(?:${OTHER_MILKS})(?:'?s)?(?: ?- ?| )?(?:based ?-? ?)?milk`),
  },
};
// A denial that is plainly of something else than milk, with no word for milk after it.
const OF_ELSE = /\b(?:no|not|without|less) (?:(?:too|so|very|much|overly|super|really|a|any|be|added) )*(?:hot|warm|iced|cold|mild|light|strong|sweet|sugar|caffeine)(?=\s*(?:[,.;:!?]|$))(?![^]*(?:milk|dairy|lactose|cream|\boat))/gi;

// The fields of a wish in the order of ADR 0014, Table 7, which is that of the labels too.
const FIELDS = ["group", "served", "strength", "caffeine", "milk", "sweetness", "max_cents"];

// How a value of a wish is said in a sentence, where the menu's own words are a heading's or do
// not go together with others.
const SPOKEN = {
  group: { coffee: "coffee", tea: "tea or similar", bakery: "from the bakery", beans: "beans or gear" },
  strength: { medium: "medium strong" },
  caffeine: { no: "without caffeine" },
  milk: { no: "without milk", oat: "with oat milk" },
};

const NUMBERS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"];

// The talk with the barista. It is here and on the screen alone: the server keeps none of it, and
// it goes with the page, the session and the user.
const talk = {
  turns: [], // each message of the customer's, or press, with what came of it
  waiting: null, // the turn whose answer is awaited
  shown: [], // the products shown last, as on their cards, which a follow-up may name by their place
  // What the customer has said of milk and caffeine, in its order, each as `wants`: "no" refuses one
  // of them, and "yes" takes that back. It stays when an answer changes, fails or is stopped.
  acts: [],
  milkless: [], // the drinks without milk that the basket has, by their products
};

// --- what the customer has refused ----------------------------------------------------------------------

// Whether `word` is `known` but for one letter, as `_spelled` in `words.py` has it.
function isSpelled(word, known) {
  const without = (long) => Array.from(long, (_, at) => long.slice(0, at) + long.slice(at + 1));
  const sorted = (each) => [...each].sort().join("");
  return word.length > 3 && (word === known || without(word).includes(known) || without(known).includes(word)
    || (word[0] === known[0] && sorted(word) === sorted(known)));
}

// Whether the word at `at` does something to somebody: "milk gives me wind". Not so of oat milk.
function isAgainst(words, at) {
  const then = words.slice(at + 1, at + 5);
  const end = then.findIndex((each) => /^[^\p{L}\d]/u.test(each));
  return !/^oat/.test(words[at]) && !/^oats?$/.test(words[at - 1]) && !NOT_AGAINST.has(then[0])
    && then.slice(0, end < 0 ? then.length : end).some((each) => OF_ME.has(each));
}

// What a text refuses, as far as its words say. The server reads each text alone and says it only in
// the wish that it gives, so this is for all other answers, and never reads less than the server.
function refusedIn(text) {
  const plain = text.toLowerCase().replace(/[‘’`´]/g, "'").replace(/\bw\/ ?o(?:ut)?\b|\bsans\b/g, "without");
  const words = plain.match(/\p{L}+(?:'\p{L}+)?|\d+(?:[.,]\d+)*%?|[^\s\p{L}\d]/gu) || [];
  const isRefusing = (word) => REFUSING.has(word) || REFUSING_TOO.has(word) || HEALTH.test(word)
    || /(?:n't|not)$/.test(word) || MISSPELT.some((known) => isSpelled(word, known));
  const whole = words.join(" ");
  const refuses = words.some(isRefusing) || REFUSING_PHRASES.test(whole);
  const found = {};
  for (const [field, { named: names, misspelt, alone }] of Object.entries(REFUSABLE)) {
    const isNamed = (word) => names.test(word) || misspelt.some((known) => isSpelled(word, known));
    const isRefused = (word, at) => isNamed(word) && (refuses || isAgainst(words, at)
      || /^(?:no|un)|(?:free|less)$/.test(word) // "nomilk", "milkfree"
      || words.slice(Math.max(at - 3, 0), at).includes("too")); // "too milky"
    if (alone.test(whole) || words.some(isRefused)) {
      found[field] = "no";
    }
  }
  return found;
}

// Whether a text that asks for oat milk refuses the cow's: "with oat milk, I am allergic to dairy".
// Where the server hears of oat milk it says that alone. "Not too sweet" refuses no milk.
function refusedBesideOat(text) {
  return refusedIn(text.replace(OF_ELSE, "")).milk === "no";
}

// What the customer has refused in this talk and not taken back, as a wish.
function refused(acts = talk.acts) {
  const found = {};
  for (const [field, value] of acts.flatMap(({ wants }) => Object.entries(wants))) {
    if (value === "no") {
      found[field] = value;
    } else {
      delete found[field];
    }
  }
  return found;
}

function note(wants, more = {}) {
  const act = { wants, ...more };
  talk.acts.push(act);
  return act;
}

// Note what a wish refuses that the customer has made with a press.
function noteWish(wish) {
  note(Object.fromEntries(Object.keys(REFUSABLE).filter((field) => wish[field] === "no").map((field) => [field, "no"])));
}

// A drink taken without milk refuses it too, also once it was paid and has left the basket.
function noteBasket() {
  const milkless = shop.basket.filter(({ option_id: id }) => id === "none").map(({ product_id: id }) => id);
  if (milkless.some((id) => !talk.milkless.includes(id))) {
    note({ milk: "no" }, { isTaken: true });
  }
  talk.milkless = milkless;
}

// The answer to a text says more of what it refuses than its words did. A wish has the server's own
// reading, but for the cow's milk beside oat milk. In an order, a decaf is a product by its name.
function hear({ act, text }, { wish, lines }) {
  if (wish) {
    for (const field of Object.keys(REFUSABLE).filter((each) => each in wish)) {
      act.wants[field] = wish[field];
    }
    if (wish.milk === "oat") {
      delete act.wants.milk;
      Object.assign(act.wants, refusedBesideOat(text) ? { milk: "no" } : {});
    }
  } else if (lines) {
    act.wants = refusedIn(text.replace(/\bdecaf\p{L}*/giu, ""));
  }
}

// A wish with all that was refused before it. Oat milk is no milk of a cow, and stays.
function heeding(wish) {
  const kept = refused();
  if (wish.milk === "oat") {
    delete kept.milk;
  }
  return Object.keys(wish).length ? { ...wish, ...kept } : wish;
}

function isHeeded(wish) {
  const kept = heeding(wish);
  return Object.keys(kept).every((field) => kept[field] === wish[field]);
}

// The products for a wish, chosen by the server without the model. What was refused while its answer
// was on the way counts too.
async function chosenFor(wish) {
  const wanted = heeding(wish);
  const answer = await api("POST", "/api/assistant", { wish: wanted });
  return isHeeded(wanted) ? answer : chosenFor(wanted);
}

// A line of an order whose text said nothing of the milk that was refused in words before it: the
// server does not know of that, so the customer is asked.
function asRefused(line, act) {
  const { facts = {} } = shop.products.get(line.product_id) || {};
  const isCows = facts.milk === "yes" && !["oat", "none"].includes(line.option_id);
  const before = refused(talk.acts.filter((each) => each !== act && !each.isTaken));
  return isCows && before.milk ? { ...line, marks: [...new Set([...line.marks, "milk"])] } : line;
}

// --- the sentences ------------------------------------------------------------------------------------

function countWords(text) {
  return text.split(/\s+/).filter(Boolean).length;
}

function capital(text) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function dollars(cents) {
  return money(cents).replace(/\.00$/, "");
}

// "a, b and c", also of parts that hold a comma of their own, as "$1,000" does.
function joined(parts) {
  return parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts.at(-1)}` : parts.join("");
}

// A value of a wish as a part of a sentence. The price stands apart: it is a number.
function spoken(field, value) {
  return (SPOKEN[field] || {})[value] || shop.words[field][value];
}

// What products are that were chosen for who refuses caffeine. A decaf is among them, and it is not free of
// caffeine (ADR 0014, Section 1), so it is called what it is.
function lessCaffeine(products) {
  const { length: free } = products.filter(({ product_id: id }) => {
    const { facts = {} } = shop.products.get(id) || {};
    return facts.caffeine === "no";
  });
  const { decaf } = shop.words.caffeine;
  const without = spoken("caffeine", "no");
  if (free === products.length) {
    return without;
  }
  return free ? `${decaf} or ${without}` : decaf;
}

// What the nearest products are not, or may be, when one field of the wish was left out.
function leavingOut(field, value) {
  if (field === "max_cents") {
    return `may cost more than ${dollars(value)}`;
  }
  const { sweetness } = shop.words;
  return field === "sweetness" && value === "no" ? `may be ${sweetness.sweet}` : `need not be ${spoken(field, value)}`;
}

// What the answers on either side of a turn say. It is what the talk has there, and no chance is in
// it, so the same talk always has the same words.
function saidBeside(turn) {
  const at = talk.turns.indexOf(turn);
  return [talk.turns[at - 1], talk.turns[at + 1]].filter(Boolean).map(({ answer }) => answer.textContent).join("\n");
}

function freshest(ways, said) {
  return ways.find((each) => !said.includes(each)) || ways[0];
}

// The answer to a wish: what was understood, and that the products below are for it. The nearest
// ones are not said to be what was asked for. What does not fit into a sentence is on the labels.
// `said` is what the answers beside it say.
function wishWords({ wish, left_out: left, products }, said = "") {
  if (!products.length) {
    return freshest(WAYS.nothing, said);
  }
  if (left) {
    return `${freshest(WAYS.nearest, said)}, if it ${leavingOut(left, wish[left])}:`;
  }
  const { group, max_cents: most } = wish;
  const like = FIELDS.filter((field) => field in wish && field !== "group" && field !== "max_cents")
    .map((field) => (field === "caffeine" && wish.caffeine === "no" ? lessCaffeine(products) : spoken(field, wish[field])));
  if (most) {
    like.push(`${products.some(({ price_cents: cents }) => cents === most) ? "up to" : "under"} ${dollars(most)}`);
  }
  const ends = WAYS[products.length === 1 ? "one" : "some"].filter((end) => !said.includes(end));
  const first = group ? [spoken("group", group)] : [];
  // As much of it as there is room for, with the longer end where that fits.
  return like.map((_, less) => like.length - less).concat(0).flatMap((count) => {
    const told = count < like.length ? [...like.slice(0, count), "more"] : like;
    const asked = [...first, joined(told)].filter(Boolean).join(", ");
    const start = freshest([`${capital(asked)}.`, `Still ${asked}.`], said);
    return ends.map((end) => `${start} ${end}`);
  }).find((words) => countWords(words) <= MOST_WORDS);
}

// More than one of a product, by its name on the menu: "Flat Whites", "French Presses".
function plural(name) {
  if (/(?:ss|sh|ch|x)$/.test(name)) {
    return `${name}es`;
  }
  return name.endsWith("s") ? name : `${name}s`;
}

// So many of a product, as it is said at a counter. What comes in a bag or a pack is counted so.
function countOf(line, quantity = line.quantity) {
  const { product_id: id, name, option_name: option } = line;
  const { description = "" } = shop.products.get(id) || line;
  const [unit] = description.match(/\b(?:bag|pack)\b/) || [];
  const many = quantity > 1;
  const thing = many ? plural(name) : name;
  const what = unit ? `${unit}${many ? "s" : ""} of ${name}` : thing;
  return `${NUMBERS[quantity - 1] || quantity} ${what}${option ? ` with ${option}` : ""}`;
}

// The parts as sentences, none of them long, the first one after `lead`.
function inSentences(parts, lead = "") {
  const sentences = [];
  let held = [];
  const written = (each) => (sentences.length || !lead ? capital(joined(each)) : `${lead} ${joined(each)}`);
  for (const part of parts) {
    if (held.length && countWords(written([...held, part])) > MOST_WORDS) {
      sentences.push(written(held));
      held = [];
    }
    held.push(part);
  }
  sentences.push(written(held));
  return sentences.map((each) => `${each}.`).join(" ");
}

// What was added of the lines, each as it is said.
function partsOf(lines, added) {
  return added.map(({ name, quantity }) => countOf(lines.find((line) => named(line) === name), quantity));
}

function addedWords(parts, added, said) {
  const isOne = added.length === 1 && added[0].quantity === 1;
  // The same once more is said so, and not in the very words of the answer before.
  const again = isOne
    ? ["one more ", "another "].map((more) => inSentences([parts[0].replace(/^one /, more)]))
    : ["Once more:", "And again:"].map((lead) => inSentences(parts, lead));
  return `${freshest([inSentences(parts), ...again], said)} ${freshest(isOne ? WAYS.withIt : WAYS.more, said)}`;
}

// --- the barista: the talk --------------------------------------------------------------------------------

// What a screen reader is told of an answer, once: the talk itself is no live region.
function tell(text) {
  write("assistant-said", text);
}

function showTalk() {
  const begun = talk.turns.length > 0;
  $("assistant-talk-region").hidden = !begun;
  $("assistant-examples").hidden = begun;
  $("assistant-art").hidden = begun;
  $("assistant-never").hidden = !begun; // before there is anything to pay for, it is a word too many
}

// A message of the customer's, or a press, which has no text, with the place for its answer. The
// page is moved once, so that the turn is in sight from its start; `block` says how far.
function addTurn(text, block = "start") {
  noteBasket(); // it may have been filled by hand before the talk began
  const turn = {
    text,
    act: null, // what a text says of milk and caffeine, in `talk.acts`
    wish: null, // what was understood, once it is a wish
    dots: make("p", "dots", ...[0, 1, 2].map(() => make("span", "", ""))), // until there is an answer
    words: make("p", "words", ""), // the sentence of the answer, and below it all the rest
    rest: make("div", "rest"),
    before: null, // the basket's lines before this answer changed them, while that can be undone
    last: [], // the buttons that are there only so long
    lines: [], // what this answer has added, or was asked to
    parts: [], // that in words
    checks: [], // what of it is to be checked, each beside its control
    look: null, // the button for that once another change has come after it
    offers: null, // what may come next, in the last answer that has changed the basket
    cards: [], // the products it shows, each with the place where its count in the basket stands
  };
  turn.words.tabIndex = -1; // it takes the focus of a button that is gone
  turn.answer = make("div", "answer", make("span", "unseen", "The barista: "), turn.words, turn.rest);
  turn.answer.hidden = true;
  const mine = text ? [make("p", "mine", make("span", "unseen", "You: "), make("span", "", text))] : [];
  turn.node = make("li", "turn", ...mine, turn.dots, turn.answer);
  talk.turns.push(turn);
  $("assistant-talk").append(turn.node); // the others stay as they are, with the focus in them
  showTalk();
  if (block) {
    turn.node.scrollIntoView({ block });
  }
  return turn;
}

function removeTurn(turn) {
  talk.turns = talk.turns.filter((each) => each !== turn);
  turn.node.remove();
  showTalk();
}

function answerWith(turn, words, ...rest) {
  turn.words.textContent = words;
  turn.rest.replaceChildren(...rest);
  turn.dots.hidden = true;
  turn.answer.hidden = false;
}

// Nothing came of the message: say why. The menu is there all the same.
function answerNot(turn, why) {
  answerWith(turn, why);
  tell(why);
}

// The same for what the server or the network has refused: the menu is the way without the barista.
function answerFailed(turn, why) {
  answerNot(turn, `${why} ${freshest(WAYS.byHand, saidBeside(turn))}`);
}

// Give the customer a text back that led to nothing, unless they have begun another.
function giveBack(text) {
  if (!$("assistant-text").value) {
    $("assistant-text").value = text;
  }
}

// --- small controls ---------------------------------------------------------------------------------

// Whether this is the second click of a double click. The browser counts them in `detail`.
function isSecond({ detail }) {
  return detail > 1;
}

// A button of the talk. `more` is for a screen reader alone. The second click of a double click
// does nothing: another button may have taken the place of the first.
function chip(words, work, more = []) {
  const button = make("button", "plain small", make("span", "", words), ...[more].flat());
  button.type = "button";
  button.addEventListener("click", (event) => {
    if (!isSecond(event)) {
      work();
    }
  });
  return button;
}

// A small list to choose from, as [value, words]; `about` is its name for a screen reader.
function picker(about, values, chosen, work) {
  const select = make("select", "", ...values.map(([value, words]) => {
    const option = make("option", "", words);
    option.value = value;
    return option;
  }));
  select.value = chosen;
  select.addEventListener("change", () => work(select.value));
  return { select, node: make("label", "picker", make("span", "unseen", `${about} `), select) };
}

function milksOf({ product_id: id }) {
  const { options = [] } = shop.products.get(id) || {};
  return options;
}

function milkPicker(line, work) {
  const milks = milksOf(line);
  return picker(`Milk of ${line.name}`, milks.map(({ option_id: id, option_name: name }) => [id, name]), line.option_id,
    (value) => work(milks.find(({ option_id: id }) => id === value)));
}

// --- the time the barista takes --------------------------------------------------------------------

function lasted(ms) {
  const seconds = Math.floor(ms / 1000);
  return seconds < 60
    ? `${seconds} ${seconds === 1 ? "second" : "seconds"}`
    : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

// Write for how long this turn has been waited for, until it is not waited for any more. Most
// answers come before that is worth saying.
async function runClock(turn) {
  const since = performance.now();
  while (talk.waiting === turn) {
    const ms = performance.now() - since;
    if (ms >= QUIET_MS) {
      write("assistant-clock", `So far: ${lasted(ms)}.`);
      $("assistant-waiting").hidden = false;
    }
    await pause(CLOCK_MS);
  }
}

// Wait for the answer to `turn`, or with null for none.
function waitFor(turn) {
  talk.waiting = turn;
  $("assistant-waiting").hidden = true;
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
  answerNot(turn, freshest(WAYS.stopped, saidBeside(turn)));
  $("assistant-text").focus(); // the button is gone
}

// --- an order: what it has changed in the basket -----------------------------------------------------

// Whether a product has milk of a cow in it and no choice of any other.
function isMadeWithMilk(line) {
  const { facts = {} } = shop.products.get(line.product_id) || {};
  return !milksOf(line).length && facts.milk === "yes";
}

// What the customer is asked for a mark of a line: one thing, in a few words. The basket has the
// sentences of `MARKS` at the line itself.
function checkWords(line, mark) {
  const { name, quantity } = line;
  if (mark === "product") {
    return `${name}: is that what you meant?`; // which also goes with a name such as "Paper Filters"
  }
  if (mark === "quantity") {
    return `${named(line)}: is ${quantity} the right number?`;
  }
  if (mark === "which") {
    return `Did you mean ${name}, or something else?`;
  }
  if (milksOf(line).length) {
    return `${named(line)}: is the milk right?`;
  }
  // The text spoke of a milk, and this product gives no choice of any.
  return isMadeWithMilk(line) ? `${name} is made with milk. Keep it?` : `No milk comes with ${name}. Is that right?`;
}

// What the row says once the customer has chosen. The answer above names the whole line again.
function chosenWords(line, mark) {
  const { name, quantity, option_name: option } = line;
  if (mark === "quantity") {
    return `${named(line)}: ${NUMBERS[quantity - 1] || quantity} it is.`;
  }
  return mark === "milk" ? `${name}: ${option} it is.` : `${name} it is.`;
}

// What changes that: the quantity, the milk, the other product, or that the line goes.
function checkControls(turn, check) {
  const { at, mark } = check;
  const { [at]: line } = turn.lines;
  if (mark === "quantity") {
    const counts = Array.from({ length: shop.mostOfOne }, (_, less) => String(less + 1)).map((each) => [each, each]);
    check.picker = picker(`Quantity of ${line.name}`, counts, String(line.quantity),
      (value) => choose(turn, check, { quantity: Number(value) }));
    return [check.picker.node];
  }
  const others = mark === "which" ? (line.others || []).filter((id) => shop.products.has(id)) : [];
  if (others.length) {
    return others.map((id) =>
      chip(`Take ${shop.products.get(id).name} instead`, () => takeOther(turn, at, id), unseen(`of ${named(line)}`)));
  }
  if (mark === "milk" && milksOf(line).length) {
    check.picker = milkPicker(line, (option) => choose(turn, check, { ...option, milk: null }));
    return [check.picker.node];
  }
  return [chip("Take it out", () => takeAway(turn, at), unseen(named(line)))];
}

function checkRow(words, controls) {
  const note = make("p", "check-note", words);
  return { note, controls, node: make("div", "check-row", note, ...controls) };
}

// What a row says: what is to be checked, or that the customer has said it, and can say it again.
function writeCheck({ mark, done, note }, line) {
  note.className = done ? "checked" : "check-note";
  note.textContent = done ? chosenWords(line, mark) : checkWords(line, mark);
}

// One row for each mark of each line that was added, in the order of `MARKS`. A product that was
// taken for another one has a row too: the way back.
function checksOf(turn, added) {
  return turn.lines.flatMap((line, at) => {
    if (!added.some(({ name }) => name === named(line))) {
      return [];
    }
    const marked = (mark) => mark !== "missing" && line.marks.includes(mark);
    const swapped = (mark) => mark === "which" && !marked(mark) && (line.others || []).length > 0;
    return Object.keys(MARKS).filter((mark) => marked(mark) || swapped(mark)).map((mark) => {
      const check = { at, mark, done: swapped(mark) };
      Object.assign(check, checkRow("", checkControls(turn, check)));
      writeCheck(check, line);
      return check;
    });
  });
}

// The text may name a product that is in no line. Only the customer can say which.
function missingRow(turn, lines) {
  return lines.some(({ marks }) => marks.includes("missing"))
    ? [checkRow(freshest(WAYS.missing, saidBeside(turn)), [chip("Write it", () => $("assistant-text").focus())])]
    : [];
}

function notesOf(rows) {
  return rows.filter(({ node }) => !node.hidden).map(({ note }) => note).filter(({ className }) => className === "check-note");
}

// What was added to the basket: say it once here, and not in the basket's own line too.
function said(...texts) {
  $("basket-status").textContent = "";
  sayLeft("");
  tell(texts.filter(Boolean).join(" "));
}

// Show what was added, what of it is to be checked, and what may come next.
function showAdded(turn, lines, added, cut = "") {
  for (const each of talk.turns.filter(({ offers }) => offers)) {
    each.offers.remove();
    each.offers = null;
  }
  const undone = chip("Undo", () => undo(turn.words), unseen("what was added by this answer"));
  Object.assign(turn, {
    before: shop.before,
    last: [undone],
    lines,
    parts: partsOf(lines, added),
    look: chip("Change it in the basket", () => openBasket()),
    cut: make("p", "check-note", cut),
    offers: make("div", "chips",
      chip("Something sweet", () => askWish("Something sweet", sweetWish()).catch(explain)),
      chip("That’s all", () => openBasket()),
      undone),
  });
  turn.cut.hidden = !cut;
  turn.checks = checksOf(turn, added);
  const missing = missingRow(turn, lines);
  const rows = [...turn.checks, ...missing];
  answerWith(turn, addedWords(turn.parts, added, saidBeside(turn)), turn.cut, ...rows.map(({ node }) => node), turn.look, turn.offers);
  showChange(turn);
  said(turn.words.textContent, cut, ...notesOf(rows).map(({ textContent }) => textContent));
}

// Put the lines of an answer into the basket and say so. Nothing is ordered by it. `turn` can be
// filled again, with a line changed.
function fill(turn, lines) {
  const { added, cut } = putAll(lines);
  if (added.length) {
    showAdded(turn, lines, added, cut);
    return;
  }
  const missing = missingRow(turn, lines);
  const words = freshest(WAYS.unchanged, saidBeside(turn));
  Object.assign(turn, { before: null, last: [], checks: [], look: null });
  answerWith(turn, words, ...(cut ? [make("p", "check-note", cut)] : []), ...missing.map(({ node }) => node));
  said(words, cut, ...missing.map(({ note }) => note.textContent));
}

// How many were added of the line at `at`. Two lines have one name when another milk was chosen.
function countAdded(added, lines, at) {
  const isSame = ({ name }) => name === named(lines[at]);
  const before = lines.slice(0, at).filter((line) => isSame({ name: named(line) })).length;
  const { quantity = 0 } = added.filter(isSame)[before] || {};
  return quantity;
}

// The customer has chosen what a mark asked for: put the answer into the basket again with it. All
// of it is one change, so it can be chosen while that change is the last, and again after that:
// the list stays where it is, with the focus.
function choose(turn, check, changes) {
  const { at, mark } = check;
  const { lines: before } = turn;
  const after = before.map((line, place) => (place === at
    ? { ...line, ...changes, marks: line.marks.filter((each) => each !== mark) }
    : line));
  restore();
  let { added, cut } = putAll(after);
  if (countAdded(added, after, at)) {
    turn.lines = after;
    check.done = true;
  } else {
    // There is no room for a line more: all is as it was, and why is said.
    if (added.length) {
      restore();
    }
    ({ added } = putAll(before));
    check.picker.select.value = mark === "milk" ? before[at].option_id : String(before[at].quantity);
  }
  // The row says how many there are of it now, which can be fewer than were chosen.
  const quantity = countAdded(added, turn.lines, at);
  for (const each of turn.checks.filter(({ at: place }) => place === at)) {
    writeCheck(each, each.done ? { ...turn.lines[at], quantity } : turn.lines[at]);
    if (each.done && each.mark === "quantity") {
      each.picker.select.value = String(quantity);
    }
  }
  turn.before = shop.before;
  turn.parts = partsOf(turn.lines, added);
  turn.words.textContent = addedWords(turn.parts, added, saidBeside(turn));
  turn.cut.textContent = cut;
  turn.cut.hidden = !cut;
  showChange(turn);
  check.picker.select.focus();
  said(turn.words.textContent, cut);
}

// A line that the customer did not mean goes. With nothing left, it is as if all were undone.
function takeAway(turn, at) {
  if (turn.lines.length === 1) {
    undo(turn.words);
    return;
  }
  restore();
  fill(turn, turn.lines.filter((_, place) => place !== at));
  turn.words.focus(); // the button is gone
}

// A typed "no" is the answer to what the last turn asks. To "Keep it?" and "Is that what you meant?"
// it takes the product out, as the button beside the question does. Where it does not say what to
// change, that is asked. Give whether there was a question.
function answerNo(text) {
  const turn = talk.turns.at(-1);
  const open = turn ? turn.checks.filter(({ done, node }) => !done && !node.hidden) : [];
  if (!open.length) {
    return false;
  }
  const [{ at }] = open;
  const { [at]: line } = turn.lines;
  const goes = open.every((each) => each.at === at && (each.mark === "product" || (each.mark === "milk" && isMadeWithMilk(line))));
  if (!goes) {
    answerNot(addTurn(text), freshest(WAYS.which, saidBeside(turn)));
  } else if (turn.before && turn.before === shop.before) {
    takeAway(turn, at);
  } else { // the basket was changed since: that change stays
    const held = lineFor(line);
    const { quantity } = held;
    const answer = addTurn(text);
    removeByHand(held);
    answerNot(answer, inSentences([countOf(line, quantity)], WAYS.back[0]));
    $("basket-status").textContent = ""; // it is said here
  }
  $("assistant-text").focus();
  return true;
}

// A word of the text names two products (ADR 0014, Section 6): take the other one. It is one
// change with the rest of the answer, so its button is there while that change is the last.
function takeOther(turn, at, id) {
  const { [at]: line } = turn.lines;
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
  fill(turn, turn.lines.map((each, place) => (place === at ? chosen : each)));
  turn.words.focus(); // the button is gone
}

function takenBack(turn) {
  const said = saidBeside(turn);
  const back = freshest(WAYS.back.map((lead) => inSentences(turn.parts, lead)), said);
  answerWith(turn, `${back} ${freshest(WAYS.instead, said)}`);
  Object.assign(turn, { before: null, last: [], checks: [], look: null, offers: null });
}

// The basket has changed: show in a turn what its products have in it, and what of it can still be
// changed here. After another change, the basket is the place for that, and a mark that the
// customer has settled there is not shown here any more.
function showChange({ before, last, cards, lines, checks, look }) {
  noteBasket();
  for (const { product_id: id, count } of cards) {
    const held = shop.basket.reduce((sum, line) => sum + (line.product_id === id ? line.quantity : 0), 0);
    count.textContent = held ? `${held} in your basket` : "";
  }
  const isLast = before !== null && before === shop.before;
  for (const button of last) {
    button.hidden = !isLast;
  }
  for (const { at, mark, node, controls } of checks) {
    const line = lineFor(lines[at]);
    node.hidden = !isLast && !(line && line.marks.includes(mark));
    for (const control of controls) {
      control.hidden = !isLast;
    }
  }
  if (look) {
    look.hidden = isLast || checks.every(({ node }) => node.hidden);
  }
}

// --- a wish: its labels, and the products that code has chosen for it --------------------------------

// The words of one part of a wish on its label: the menu's own, but for the highest price.
function wordsOf(field, value) {
  if (field === "max_cents") {
    return `up to ${money(value)}`;
  }
  const milk = [...shop.products.values()].flatMap(({ options }) => options).find(({ option_id }) => option_id === value);
  return shop.words[field][value] || (milk ? milk.option_name : value);
}

// Something sweet to go with it: from the bakery, but all it has is made with milk. Without milk it
// is whatever else is sweet.
function sweetWish() {
  const [sweetest] = Object.keys(shop.words.sweetness).slice(-1);
  return refused().milk ? { sweetness: sweetest } : { group: "bakery" };
}

// The highest price that is offered: a bag costs more than a cup.
function lowPrice({ group }) {
  return group === "beans" ? 1500 : 500;
}

// "Up to" and not "under": a product at exactly that price is among those that are shown for it.
function priceWords(wish) {
  return `Up to ${dollars(lowPrice(wish))}`;
}

// What one press would change in the wish of a turn, or null where that would change nothing. No
// press takes back what was refused: only the customer does, with its label.
function refinement(field, { wish, kept, unsure }) {
  const { group } = wish;
  const isDrink = group !== "bakery" && group !== "beans";
  if (!kept.products.length && !(field in wish)) {
    return null; // with one more part of a wish there would be nothing either
  }
  if (field === "served" && isDrink && wish.served) {
    const value = Object.keys(shop.words.served).find((each) => each !== wish.served);
    return { value, words: `${capital(shop.words.served[value])} instead` };
  }
  if (field === "caffeine" && isDrink && wish.caffeine !== "no") {
    return { value: "no", words: capital(shop.words.caffeine.no) };
  }
  if (field === "max_cents" && !wish.max_cents && !unsure && group !== "bakery") {
    return { value: lowPrice(wish), words: priceWords(wish) };
  }
  return null;
}

// Show the labels of the wish as it is now, and what could be asked for beside it.
function showLabels(turn) {
  const { wish, labels, refinements, price, kept, unsure } = turn;
  for (const { field, item, words, about } of labels) {
    item.hidden = !(field in wish);
    if (field in wish) {
      words.textContent = wordsOf(field, wish[field]);
      about.textContent = field === kept.left_out ? ", left out" : "";
    }
  }
  const none = !Object.keys(wish).length;
  for (const { field, item, words } of refinements) {
    const next = none ? null : refinement(field, turn);
    item.hidden = !next;
    words.textContent = next ? next.words : "";
  }
  price.node.hidden = none || !unsure || "max_cents" in wish;
  price.note.textContent = price.node.hidden ? "" : freshest(WAYS.price, saidBeside(turn));
  price.words.textContent = priceWords(wish);
}

// The card of a product. Its milk is chosen on it, and what it says then is what is added, and what
// a follow-up means that names it by its place.
function wishCard(turn, product) {
  const chosen = { ...product, ...turn.milks.get(product.product_id) };
  const about = unseen(named(chosen));
  const milk = milksOf(product).length
    ? [milkPicker(chosen, (option) => {
      turn.milks.set(product.product_id, option); // it stays when the products are chosen again
      Object.assign(chosen, option);
      about.textContent = ` ${named(chosen)}`;
    }).node]
    : [];
  const count = make("p", "count", "");
  const node = make("li", "pick",
    make("div", "art", drawing(product)),
    make("div", "pick-what",
      make("strong", "pick-name", product.name),
      make("p", "hint", product.reason),
      ...milk,
      count,
      make("div", "pick-foot",
        make("strong", "price", money(product.price_cents)),
        chip("Add", () => addFromCard({ ...chosen }), about))));
  return { node, count, chosen, product_id: product.product_id };
}

// Add a product with a press, and go on with the talk below. The products stay in sight.
function addFromCard(product) {
  const { before } = shop;
  addByHand(product);
  if (shop.before === before) {
    return; // it does not fit into the basket, which was said
  }
  const turn = addTurn("", "");
  showAdded(turn, [{ ...product, quantity: 1, marks: [] }], [{ name: named(product), quantity: 1 }]);
  turn.node.scrollIntoView({ block: "nearest" });
}

function moreOf({ more }) {
  return more ? `There ${more === 1 ? "is" : "are"} ${more} more like these.` : "";
}

// Show the products of the last answer to the wish, and say it. `trouble` is why the wish could not
// be changed.
function showProducts(turn, trouble = "") {
  const none = !Object.keys(turn.wish).length;
  const answer = none ? { products: [], more: 0 } : turn.kept;
  const { products } = answer;
  const said = saidBeside(turn);
  const words = none ? freshest(WAYS.open, said) : wishWords(answer, said);
  const more = moreOf(answer);
  turn.words.textContent = words;
  turn.dots.hidden = true;
  turn.answer.hidden = false;
  turn.trouble.textContent = trouble;
  turn.trouble.hidden = !trouble;
  turn.questions.hidden = !none;
  turn.cards = products.map((product) => wishCard(turn, product));
  turn.list.replaceChildren(...turn.cards.map(({ node }) => node));
  turn.more.textContent = more;
  showLabels(turn);
  showChange(turn);
  talk.shown = turn.cards.map(({ chosen }) => chosen);
  const names = products.length ? `${listed(talk.shown.map(named))}.` : "";
  tell([words, names, more, turn.price.note.textContent, trouble].filter(Boolean).join(" "));
}

// The elements of an answer to a wish. They are made once, a label for every field there is, so
// that the focus stays on them when the wish and the products change.
function makeWish(turn) {
  turn.milks = new Map(); // the milk that the customer has chosen on a card, by its product
  turn.labels = FIELDS.map((field) => {
    const [words, about] = [make("span", "", ""), make("span", "", "")];
    const button = chip("", () => removeLabel(turn, field).catch(explain));
    button.className = "label";
    button.replaceChildren(make("span", "unseen", "Remove "), words, about);
    return { field, words, about, button, item: make("li", "", button) };
  });
  turn.refinements = ["served", "caffeine", "max_cents"].map((field) => {
    const button = chip("", () => refine(turn, field, refinement(field, turn).value).catch(explain));
    return { field, words: button.children[0], item: make("li", "", button) };
  });
  const cheap = chip("", () => refine(turn, "max_cents", lowPrice(turn.wish)).catch(explain));
  turn.price = { ...checkRow("", [cheap]), words: cheap.children[0] };
  turn.trouble = make("p", "check-note", "");
  turn.list = make("ul", "picks");
  turn.more = make("p", "hint more", "");
  turn.questions = make("div", "chips", ...answersToPress());
  turn.rest.replaceChildren(turn.trouble, turn.price.node, turn.list, turn.more, turn.questions,
    make("ul", "chips", ...[...turn.labels, ...turn.refinements].map(({ item }) => item)));
}

// The answer to a wish (ADR 0014, Section 6): each part of it as a label that can be removed, at
// most three products to add, and up to three presses that ask for something else. Nothing goes
// into the basket by itself. A price that was not understood stays so until there is one.
function showWish(turn, answer) {
  turn.kept = answer;
  turn.wish = answer.wish;
  turn.unsure = turn.unsure || answer.marks.includes("price");
  if (!turn.labels) {
    makeWish(turn);
  }
  showProducts(turn);
}

// Choose again without one part of the wish: the focus goes to the label beside it. What it refused
// is taken back with it, for the whole talk.
function removeLabel(turn, field) {
  const { [field]: gone, ...wish } = turn.wish;
  if (field in REFUSABLE && gone === "no") {
    note({ [field]: "yes" });
  }
  const left = FIELDS.filter((each) => each in wish);
  return chooseAgain(turn, wish, left.find((each) => FIELDS.indexOf(each) > FIELDS.indexOf(field)) || left.at(-1));
}

// Choose again with one part of the wish more, or another value of it: the focus goes to its label.
function refine(turn, field, value) {
  noteWish({ [field]: value });
  return chooseAgain(turn, { ...turn.wish, [field]: value }, field);
}

// Choose again for another wish. The model is not asked, so this takes no time. What was refused
// since the answer that it changes is a part of it too, and has its label.
async function chooseAgain(turn, wish, next) {
  turn.wish = heeding(wish);
  turn.asked = (turn.asked || 0) + 1;
  const { asked } = turn;
  say("");
  tell("");
  showLabels(turn);
  if (!next) {
    showProducts(turn);
    turn.words.focus();
    return;
  }
  // What stands there was chosen for other labels than are shown now.
  turn.words.textContent = "";
  turn.more.textContent = "";
  turn.list.replaceChildren();
  turn.cards = [];
  talk.shown = [];
  turn.dots.hidden = false;
  turn.labels.find(({ field }) => field === next).button.focus();
  try {
    const answer = await chosenFor(wish);
    if (asked === turn.asked) { // nothing else was pressed meanwhile
      showWish(turn, answer);
    }
  } catch (error) {
    if (!(error instanceof Refused)) {
      throw error;
    }
    if (asked !== turn.asked) {
      return;
    }
    turn.wish = turn.kept.wish; // it is as it was before the first press without an answer
    noteWish(turn.wish); // and so is what it refuses, whose label is back
    const isEnded = endsSession(error); // then the page says why
    showProducts(turn, isEnded ? "" : `That did not work, so nothing has changed. ${messageOf(error)}`);
    if (!(next in turn.wish)) {
      turn.words.focus(); // its label is gone
    }
    if (isEnded) {
      throw error;
    }
  }
}

// Ask for a wish with one press, as if it had been said. The model is not asked.
async function askWish(text, wish) {
  const turn = addTurn(text);
  noteWish(wish);
  say("");
  tell("");
  try {
    showWish(turn, await chosenFor(wish));
  } catch (error) {
    if (!(error instanceof Refused)) {
      throw error;
    }
    if (endsSession(error)) {
      removeTurn(turn);
      throw error;
    }
    answerFailed(turn, messageOf(error));
  }
}

// --- a message to the barista --------------------------------------------------------------------------

// Four answers to press, for a customer whose words were not understood.
function answersToPress() {
  const { served, strength } = shop.words;
  const [strongest] = Object.keys(strength).slice(-1);
  return [
    ...Object.keys(served).map((value) => ["served", value]),
    ["strength", strongest],
    ["caffeine", "no"],
  ].map(([field, value]) => {
    const words = `Something ${spoken(field, value)}`;
    return chip(words, () => askWish(words, { [field]: value }).catch(explain));
  });
}

// The barista cannot use the text. The server's reason is said when it is short enough to say; a
// long one is a manual, and the question alone does better, but for a milk that was not understood.
function askBack(turn, { refusal, reason }) {
  const short = countWords(reason) <= MOST_WORDS ? reason : "";
  const why = refusal === "unknown_option" ? UNKNOWN_MILK : short;
  const said = saidBeside(turn);
  const question = [...(why ? [] : [freshest(WAYS.unclear, said)]), freshest(WAYS.closest, said)].join(" ");
  answerWith(turn, why, make("p", "question", question), make("div", "chips", ...answersToPress()));
  tell([why, question].filter(Boolean).join(" "));
}

// The customer wants nothing more. The basket shows what there is: to order and to pay is theirs.
function endOrder(text) {
  const isEmpty = !shop.basket.length;
  const turn = addTurn(text);
  answerNot(turn, freshest(isEmpty ? WAYS.empty : WAYS.basket, saidBeside(turn)));
  if (!isEmpty) {
    openBasket();
  }
}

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
    giveBack(turn.text);
    if (answer.refusal.startsWith("model_")) { // the barista's failure, not the text's
      answerFailed(turn, answer.reason);
    } else {
      askBack(turn, answer);
    }
  } else if (answer.wish) {
    showWish(turn, answer);
  } else {
    fill(turn, answer.lines.map((line) => asRefused(asOnCard(line, shown, turn.text), turn.act)));
  }
}

// Send a text, with what was shown before it, and show what comes of it. An answer that is not
// waited for any more, since it was stopped or its session has ended, changes nothing.
async function askBarista(text) {
  const { shown } = talk;
  const turn = addTurn(text);
  turn.act = note(refusedIn(text)); // it counts at once, whatever comes of the text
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
    if (isAwaited()) {
      hear(turn, answer);
      if (answer.wish && !isHeeded(answer.wish)) { // the server does not know what was refused before
        answer = { ...await chosenFor(answer.wish), marks: answer.marks };
      }
    }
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
      removeTurn(turn); // it was not read
      throw error;
    }
    answerFailed(turn, messageOf(error));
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
  if (NO.test(text.trim()) && answerNo(text)) {
    return;
  }
  if (THAT_IS_ALL.test(text.trim())) {
    endOrder(text);
    return;
  }
  await askBarista(text);
}

// --- what each control does, and what goes with the user --------------------------------------------

onSubmit($("assistant-form"), $("assistant-button"), sendMessage);

$("assistant-longest").textContent = LONGEST;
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
  talk.acts = [];
  talk.milkless = [];
  $("assistant-talk").replaceChildren();
  $("assistant-art").replaceChildren(drawing({ product_id: "flat" }));
  showTalk();
  for (const id of ["assistant-said", "assistant-clock"]) {
    $(id).textContent = "";
  }
  $("assistant-text").value = "";
}
