"use strict";

// The talk with the barista on the shop's page (ADR 0014, Sections 6 and 7), who is the assistant of
// the server's routes: the message and the wait for its answer, a wish with its labels and products,
// and an order in words, which fills the basket. `shop.js` says how the parts go together.
//
// The sentences are written here, from what the server's answer says was understood. The model
// writes none of them, so they cannot name a product or a price that the menu does not have.
//
// - `checkout.js` uses from here: `talk`, `showChange` and `takenBack`, since the talk shows the
//   basket too, and `refusedOf` and `keepWords` for what is added by hand; `shop.js` uses `forgetTalk`.
// - This part uses from `menu.js`: `readProducts` and `drawing`.
// - It uses from `checkout.js`: `addByHand`, `putAll`, `undo`, `restore`, `lineFor`, `isAlike`,
//   `sayLeft`, `changeQuantity`, `removeByHand`, `showNotes` and `openBasket`, and for what is asked of a
//   line `REFUSED_MILK`, `KEPT`, `askedLines`, `keep`, `forgetKept` and `keepAsking`.
// - It uses from `shop.js`: `MARKS` and `listed`.
//
// The talk scrolls in a box of its own, with the field always below it (`barista.css`). The page is
// moved for a message of the customer's and by the header's link, and by nothing else here.

const CLOCK_MS = 1000; // how often the page writes for how long the barista has been thinking
const QUIET_MS = 5000; // how long the dots alone say so
const SEEN_PX = 24; // how much of a message must be seen, or it is out of sight
const NEWEST_PX = 64; // the room of the button for the newest message, over the lower edge of the talk
const MOST_WORDS = 15; // of a sentence that the barista says
const EXAMPLES = [
  "Something warm, not too strong, under $5",
  "Iced, no caffeine",
  "Something sweet",
];
const THINKING = "The barista is thinking.";
const UNKNOWN_MILK = "I cannot make it with that milk."; // the server's reason has 16 words
const LONGEST = "It takes a few seconds, and up to three minutes on a slow machine.";

// The ways to say what can come up in one answer after the other. `freshest` takes the first that
// neither the answer before nor the one after has, so each needs three.
const WAYS = {
  stopped: [
    // The model does not stop with the page, and until it has ended it reads nothing else (#201).
    "You stopped this one, but I may still be busy with that question. Wait some minutes before you ask again. Meanwhile the menu works.",
    "This one is stopped too. I may still be busy with that question, so ask again in some minutes. You can use the menu until then.",
    "Stopped again. That question may still keep me busy: please ask again only in some minutes. The menu is open all the while.",
  ],
  byHand: [
    "You can still add products by hand, from the menu.",
    "The menu is there to add products by hand.",
    "Until I can help, add products by hand from the menu.",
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
  more: ["Anything else?", "What else can I get you?", "Would you like more?"], // a "no" is the end
  still: ["I still leave out", "As you asked, I leave out", "For now I leave out"],
  back: ["Taken back:", "Also taken back:", "Taken back again:"],
  stays: ["Good, it stays as it is.", "Then it stays as it is.", "All right, I leave it so."],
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

// The same words answer a question of the barista's while something is to be checked. A plain "yes" does so
// too, and with nothing to answer it is for the barista to read.
const NO = /^no(?:,? (?:thanks|thank you))?[.!]*$/i;
const YES = /^(?:yes|(?:yes,? )?keep it)(?:,? (?:please|thanks|thank you))?[.!]*$/i;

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
const OF_OTHER_MILK = new RegExp(`\\b(?:${OTHER_MILKS})\\b`);
// Words with which a milk may be given up, and the sign that one may only be asked about. They refuse
// nothing by themselves ("a drop of milk"), but a milk that is named beside one of them is to be checked.
const GIVEN_UP = /\?|\b(?:forget|drop|scrap|swap|lose|cancel|scratch)/;
// What the server writes as one of `REFUSING` before it reads a text, with some words more: "take the
// milk out", "0 milk", "caffeine keeps me up", "instead of milk".
const REFUSING_TOO = new Set(`out nil 0 0% bad makes keeps gives`.split(" "));
const REFUSING_PHRASES = /\b(?:instead of|rather than|(?:any|every)thing but|other than|apart from|aside from|g[ai]ven? up|giving up|done with|as little|too (?:much|many))\b/;
// The words that the server knows with a letter too many, too few or two that changed places.
const MISSPELT = ["without", "nothing", "allergic", "allergy", "intolerant", "intolerance", "stomach", "pregnant"];

// The server's words for the other parts of a wish: a "no" that is said of one of them, and ends there,
// refuses neither milk nor caffeine.
const MANNER = `
  hot hotter warm warmer warming steaming iced ice icy cold colder chilled cool cooler cooling frosty
  frozen mild milder light lighter weak weaker weakest gentle smooth soft medium strong stronger
  strongest intense powerful kick sweet sweeter sweetest sweetness sweetened sugar sugary unsweetened
  sugarless
`;
const OF_CAFFEINE = `caffeine caffeinated decaf decaffeinated uncaffeinated noncaffeinated`;
const OF_MILK_ALONE = `milk milky dairy lactose cream creamy vegan milkless nondairy oat oats oatmilk`;
const PARTS = String.raw`and|n|&|[,.;:!?()/–—-]|but|just|instead|because|though`; // where a part of a text ends
const PART_ENDS = new RegExp(`(?= but )| (?:${PARTS}) `);
const ASKING = new Set(["with", "some", "extra", "lot", "lots", "plenty", "but"]); // for the milk that follows

// Such denials in a text whose words stand apart by one space each: "not too sweet please", "sugar
// free", "no more than 5", "not sure".
function deniedElse(words) {
  const other = words.trim().split(/\s+/).join("|");
  return new RegExp([
    "(?:no|not|without|less|nothing) (?:more )?(?:over|above|than|under|below|exceed|\\$)",
    `(?:no|not|without|less) (?:(?:too|so|very|that|much|overly|super|really|a|any|be|added) )*(?:(?:${other}|sure|idea|know)(?= (?:${PARTS}|please|thanks) | $)|sugar(?= with ))`,
    `(?<! (?:and|n|&|,|or|nor) )(?:${other}) free`,
  ].map((each) => `(?<= )${each}(?= )`).join("|"), "g");
}

// What can be refused: the words that name it, `misspelt` too, what refuses it all alone, and the
// denials of something else.
const REFUSABLE = {
  caffeine: {
    named: /caffein/, misspelt: ["caffeine"], alone: /\bde?caff?\b|\bdecaf/, ofElse: deniedElse(MANNER + OF_MILK_ALONE),
  },
  milk: {
    named: /milk|dairy|lactose|cream|^oats?$/,
    misspelt: ["milk", "dairy", "lactose"],
    alone: new RegExp(`vegan|\\bplant ?based|\\bblack c[of]+e+\\b|\\b(?:${OTHER_MILKS})(?:'?s)? ?(?:based ?)?milk`),
    ofElse: deniedElse(MANNER + OF_CAFFEINE),
  },
};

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
  // What the customer has refused, milk or caffeine, each with the turn whose text says so, or true.
  // It holds until its label is pressed or a new talk begins: no text, wish or choice takes it back.
  refused: {},
  follows: null, // the turn that is kept in sight, or null while the customer reads somewhere else
  placed: 0, // how far the talk was scrolled for it
  held: null, // then the turn at the top of what they see, and how far from the top it stands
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

// A text with its words and signs apart by one space each, all in small letters.
function apart(text) {
  const plain = text.toLowerCase().replace(/[‘’`´]/g, "'").replace(/\bw\/ ?o(?:ut)?\b|\bsans\b/g, "without")
    .replace(/n't\b/g, " not").replace(/\n/g, " . ").replace(/(?<=\p{L})-(?=\p{L})/gu, " ");
  return ` ${(plain.match(/\p{L}+(?:'\p{L}+)?|\d+(?:[.,]\d+)*%?|[^\s\p{L}\d]/gu) || []).join(" ")} `;
}

// Whether such a text has any word of refusal, of whatever it is said.
function isRefusing(whole) {
  return REFUSING_PHRASES.test(whole) || whole.trim().split(" ").some((word) => REFUSING.has(word) || REFUSING_TOO.has(word)
    || HEALTH.test(word) || word.endsWith("not") || MISSPELT.some((known) => isSpelled(word, known)));
}

// Whether a text asks for this milk in plain words, "with oat milk" or "with oat", and names no other
// and refuses nothing. Read too seldom, it only asks the customer to check.
function asksFor({ option_name: name }, text) {
  const whole = apart(text);
  const [kind] = (name || "").split(" ");
  const itself = new RegExp(` ${kind} ?milk(?= )|(?<= with) ${kind}(?= (?:[^\\p{L}\\d]|please|thanks|$))`, "gu");
  const rest = whole.replace(itself, "");
  return Boolean(kind) && rest !== whole && !isRefusing(rest) && !GIVEN_UP.test(rest) && !OF_MILK.test(rest)
    && !OF_OTHER_MILK.test(rest);
}

// What a text refuses, as far as its words say. The server reads each text alone and says it only in
// the wish that it gives, so this is for all other answers. A "no" to something else ends as the
// server has it: `_elsewhere` in `words.py`.
function refusedIn(text) {
  const whole = apart(text);
  const found = {};
  for (const [field, { named: names, misspelt, alone, ofElse }] of Object.entries(REFUSABLE)) {
    const rest = whole.replace(ofElse, "#");
    const words = rest.trim().split(" ");
    const refuses = isRefusing(rest);
    const isNamed = (word) => names.test(word) || misspelt.some((known) => isSpelled(word, known));
    const isRefused = (word, at) => isNamed(word) && (refuses || isAgainst(words, at)
      || /^(?:no|un)|(?:free|less)$/.test(word) // "nomilk", "milkfree"
      || words.slice(Math.max(at - 3, 0), at).includes("too")); // "too milky"
    // After a "no" to something else, milk is asked for: "no sugar, with milk", but not "no sugar, milk".
    const isUnasked = (part) => {
      const each = part.trim().split(" ");
      const at = each.findIndex(isNamed);
      return at >= 0 && !each.slice(0, at).some((word) => ASKING.has(word));
    };
    const later = field === "milk" && rest.includes(" oat") ? [] : rest.split("#").slice(1).join(" . ").split(PART_ENDS);
    if (alone.test(whole) || words.some(isRefused) || later.some(isUnasked)) {
      found[field] = "no";
    }
  }
  return found;
}

// What is left out for the whole talk, as a wish.
function refused() {
  return Object.fromEntries(Object.keys(REFUSABLE).filter((field) => talk.refused[field]).map((field) => [field, "no"]));
}

// The label of each stands above the field, whatever the last answer is, and there alone.
function showRefused() {
  for (const { field, button } of standing) {
    button.hidden = !(field in talk.refused);
  }
  $("assistant-refused").hidden = !Object.keys(talk.refused).length;
  talk.turns.filter(({ labels }) => labels).forEach(hideLabels);
  talk.turns.forEach(showChange); // no card has a button for what is refused
  showNotes();
}

// Whether a part of a wish has its label above the field, and not at the answer.
function isAbove(field, wish) {
  return wish[field] === "no" && field in talk.refused;
}

function hideLabels({ wish, labels }) {
  for (const { field, item } of labels) {
    item.hidden = !(field in wish) || isAbove(field, wish);
  }
}

// Leave out what a wish refuses, from now on. `by` is the turn whose text says so, or true.
function refuse(wish, by = true) {
  for (const field of Object.keys(REFUSABLE).filter((each) => wish[each] === "no")) {
    if (!talk.refused[field]) {
      forgetKept(field); // it was kept against a refusal of the talk before this one
    }
    talk.refused[field] = by === true ? by : talk.refused[field] || by;
  }
  showRefused();
}

function takeBack(field) {
  delete talk.refused[field];
  forgetKept(field);
  showRefused();
}

// The answer to a text says more of what it refuses than its words did, which count until then. A
// wish has the server's own reading, but for the cow's milk beside oat milk. In an order, a decaf is
// a product by its name. What a press refused or took back meanwhile stays so.
function hear(turn, { wish, lines }) {
  const words = refusedIn(lines ? turn.text.replace(/\bdecaf\p{L}*/giu, "") : turn.text);
  const read = wish ? { ...wish, ...(wish.milk === "oat" ? { milk: words.milk } : {}) } : words;
  for (const field of Object.keys(REFUSABLE)) {
    if (read[field] === "no" && !(field in turn.heard)) {
      refuse({ [field]: "no" });
    } else if (read[field] !== "no" && talk.refused[field] === turn) {
      takeBack(field);
    }
  }
}

// What a wish asks for that stays left out, said in one sentence with where that can be changed.
function stillOut(fields, said) {
  return fields.length
    ? `${freshest(WAYS.still, said)} ${joined(fields)}, until you remove the label${fields.length > 1 ? "s" : ""} below.`
    : "";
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

// What of all that was refused a product has, with the milk that is chosen for it. A decaf is offered
// to who refuses caffeine. Of a line in the basket, `still` is what was refused in the talk before.
function refusedOf({ product_id: id, option_id: option, still = [] }) {
  const { facts = {} } = shop.products.get(id) || {};
  return Object.keys(REFUSABLE).filter((field) => (talk.refused[field] || still.includes(field)) && facts[field] === "yes"
    && !(field === "milk" && ["oat", "none"].includes(option)));
}

// A line of an order with what was refused: the server does not know of that, so the customer is
// asked. The mark `caffeine` is the talk's own, and the basket has no sentence for it. A drink without
// any milk is right for who refuses milk, unless the text asks for oat milk. What is asked of the refusal
// alone is asked only while that stands: `REFUSED_MILK`.
function asRefused(line, text = "") {
  const isRight = refused().milk && line.option_id === "none" && !/\boat/i.test(text);
  const marks = isRight ? line.marks.filter((mark) => mark !== "milk") : line.marks;
  const has = refusedOf(line);
  const isAlone = has.includes("milk") && (!marks.includes("milk") || isMadeWithMilk(line));
  return { ...line, marks: [...new Set([...marks, ...has, ...(isAlone ? [REFUSED_MILK] : [])])] };
}

// Whether a mark is asked only because of what was refused, and that was taken back.
function isPast(line, mark) {
  const isRefusals = mark === "caffeine" || (mark === "milk" && line.marks.includes(REFUSED_MILK));
  return isRefusals && !refusedOf(line).includes(mark);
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

// Bring the barista's part below the header, with the field at its end.
function goToBarista() {
  $("assistant").scrollIntoView({ block: "start" });
}

// Scroll the talk, and it alone, no further than for all of `element`, or for its start where it is higher
// than the talk. (`scrollIntoView` would move the page too, also behind an open sheet.) A notice that stays
// in sight on the page can cover the upper part of the talk. `room` is what stays free below.
function bring(element, room = 0) {
  const region = $("assistant-talk-region");
  const [box, place] = [region.getBoundingClientRect(), element.getBoundingClientRect()];
  const covered = $("notices").parentNode === $("page-notices") ? $("notices").getBoundingClientRect().bottom : 0;
  const top = covered < box.bottom ? Math.max(box.top, covered) : box.top;
  const bottom = box.bottom - room;
  if (place.top < top || place.bottom - place.top > bottom - top) {
    region.scrollTop += place.top - top;
  } else if (place.bottom > bottom) {
    region.scrollTop += place.bottom - bottom;
  }
}

// Keep a turn in sight from now on, whatever comes into it, until the customer scrolls. With the
// keyboard, the label that has the focus is not left out of sight below the products.
function keepInSight(turn) {
  bring(turn.node);
  if (turn === talk.turns.at(-1) && isNewestBelow()) {
    bring(turn.answer); // the customer's own words fill the talk: a long text, or a low window
  }
  const { activeElement: at } = document;
  if ((turn.labels || []).some(({ button }) => button === at) && at.matches(":focus-visible")) {
    bring(at, NEWEST_PX);
  }
  Object.assign(talk, { follows: turn, placed: $("assistant-talk-region").scrollTop });
  showNewest();
}

// Whether the newest message begins below what is seen of the talk.
function isNewestBelow() {
  const turn = talk.turns.at(-1);
  if (!turn) {
    return false;
  }
  const { bottom } = $("assistant-talk-region").getBoundingClientRect();
  return (turn.answer.hidden ? turn.node : turn.answer).getBoundingClientRect().top > bottom - SEEN_PX;
}

function showNewest() {
  $("assistant-newest").hidden = !isNewestBelow();
}

// The turn at the top of what is seen, and how far from the top it stands.
function whereItIs() {
  const { top } = $("assistant-talk-region").getBoundingClientRect();
  const turn = talk.turns.find(({ node }) => node.getBoundingClientRect().bottom > top);
  return turn ? { turn, from: turn.node.getBoundingClientRect().top - top } : null;
}

// The talk was scrolled: by the customer, unless it is where `keepInSight` has put it or, when it has become
// shorter, as far down as it goes.
function hasScrolled() {
  const region = $("assistant-talk-region");
  const placed = Math.min(talk.placed, region.scrollHeight - region.clientHeight);
  if (talk.follows && Math.abs(region.scrollTop - placed) > 2) {
    talk.follows = null;
  }
  talk.held = whereItIs();
  showNewest();
}

// Something in the talk or below it has another height: an answer has come, or the line with Stop. The turn
// that is followed stays in sight. What the customer reads somewhere else stays where they see it.
function hasResized() {
  const { follows, held } = talk;
  if (follows && talk.turns.includes(follows)) {
    keepInSight(follows);
  } else if (held && talk.turns.includes(held.turn)) {
    const region = $("assistant-talk-region");
    region.scrollTop += held.turn.node.getBoundingClientRect().top - region.getBoundingClientRect().top - held.from;
  }
  showNewest();
}

function showTalk() {
  const begun = talk.turns.length > 0;
  $("assistant-talk-region").hidden = !begun;
  $("assistant-new").hidden = !begun;
  $("assistant-examples").hidden = begun;
  $("assistant-art").hidden = begun;
  $("assistant-never").hidden = !begun; // before there is anything to pay for, it is a word too many
}

// A message of the customer's with the place for its answer: the field and the talk above it are brought
// to their place in the window, where they mostly are, and the talk to the message. A press on a card
// has no text. It moves the page never, and the talk only when the customer has the newest message in
// sight: in an older answer they stay at the card, which says what is in the basket.
function addTurn(text) {
  const isFollowed = Boolean(text) || !isNewestBelow();
  const turn = {
    text,
    heard: {}, // what the words of the text refuse, until its answer is there
    taken: [], // the refusals that were taken back here while the products are chosen again
    asks: false, // whether it offers something, to which "no" is an answer
    wish: null, // what was understood, once it is a wish
    dots: make("p", "dots", ...[0, 1, 2].map(() => make("span", "", ""))), // until there is an answer
    words: make("p", "words", ""), // the sentence of the answer, and below it all the rest
    rest: make("div", "rest"),
    before: null, // the basket's lines before this answer changed them, while that can be undone
    last: [], // the buttons that are there only so long
    lines: [], // what this answer has added, or was asked to
    added: [], // as much of that as did fit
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
  if (text) {
    goToBarista();
  }
  if (isFollowed) {
    keepInSight(turn);
  } else {
    talk.follows = null;
    talk.held = whereItIs();
  }
  return turn;
}

function removeTurn(turn) {
  talk.turns = talk.turns.filter((each) => each !== turn);
  turn.node.remove();
  showTalk();
}

// Whether a turn is a part of the talk still. What comes for one of a talk before it changes nothing.
function isThere(turn) {
  return talk.turns.includes(turn);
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

// A label that a press removes. `about` is for more than its words.
function makeLabel(field, work, text = "") {
  const [words, about] = [make("span", "", text), make("span", "", "")];
  const button = chip("", work);
  button.className = "label";
  button.replaceChildren(make("span", "unseen", "Remove "), words, about);
  return { field, words, about, button };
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
  keepInSight(turn);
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
  if (mark === "caffeine") {
    return `${name} has caffeine. Keep it?`;
  }
  if (milksOf(line).length) {
    return `${named(line)}: is the milk right?`;
  }
  // The text spoke of a milk, and this product gives no choice of any.
  return isMadeWithMilk(line) ? `${name} is made with milk. Keep it?` : `No milk comes with ${name}. Is that right?`;
}

// The same for a line that was added by hand, or "" when it has nothing that was refused, or the customer
// has kept that: the milk is the one that was chosen on its card.
function keepWords(line) {
  const has = refusedOf(line).filter((field) => !line.marks.includes(KEPT[field]));
  if (!has.length) {
    return "";
  }
  const { name, options } = shop.products.get(line.product_id);
  const milk = options.find(({ option_id: id }) => id === line.option_id);
  return has.join() === "milk" && !milk
    ? checkWords({ ...line, name }, "milk")
    : `${name} has ${joined(has.map((field) => (field === "milk" && milk ? milk.option_name : field)))}. Keep it?`;
}

// What the row says once the customer has chosen. The answer above names the whole line again.
function chosenWords(line, mark) {
  const { name, quantity, option_name: option } = line;
  if (mark === "quantity") {
    return `${named(line)}: ${NUMBERS[quantity - 1] || quantity} it is.`;
  }
  return mark === "milk" && option ? `${name}: ${option} it is.` : `${name} it is.`;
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
  const out = chip("Take it out", () => takeAway(turn, at), unseen(named(line)));
  if (mark === "caffeine" || (mark === "milk" && isMadeWithMilk(line))) { // "Keep it?"
    check.keep = chip("Keep it", () => {
      settleChecks(turn, [check]);
      tell(check.note.textContent);
      out.focus(); // the button is gone
    }, unseen(named(line)));
    return [out, check.keep];
  }
  return [out];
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
    return [...Object.keys(MARKS), "caffeine"].filter((mark) => marked(mark) || swapped(mark)).map((mark) => {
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
    added,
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
  Object.assign(turn, { before: shop.before, added, parts: partsOf(turn.lines, added) });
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

// What was asked of these checks is right as it is, and is asked no more, here and in the basket.
function settleChecks(turn, checks) {
  for (const check of checks) {
    const { at, mark } = check;
    const { [at]: line } = turn.lines;
    const held = lineFor(line);
    check.done = true;
    turn.lines = turn.lines.map((each) => (each === line ? { ...line, marks: line.marks.filter((one) => one !== mark) } : each));
    writeCheck(check, line);
    if (held) {
      keep(held, [mark]);
    }
  }
  showChange(turn);
}

// Answer a typed "yes" or "no" to the question about a product that was added by hand, as its buttons
// do. Give whether there was one.
function answerByHand(text, stays) {
  const lines = askedLines();
  if (!lines.length) {
    return false;
  }
  if (lines.length > 1) { // it does not say which: the basket has the two buttons at each
    endOrder(text);
    return true;
  }
  const [line] = lines;
  if (stays) {
    const answer = addTurn(text);
    keep(line);
    answerNot(answer, freshest(WAYS.stays, saidBeside(answer)));
  } else if ($("left-out").hidden) {
    const answer = addTurn(text);
    const words = freshest(WAYS.back, saidBeside(answer));
    removeByHand(line);
    answerNot(answer, inSentences([countOf(line)], words));
  } else { // it was added last, and one of it
    const answer = addTurn(text);
    const words = freshest(WAYS.back, saidBeside(answer));
    undo($("assistant-text"));
    answerNot(answer, inSentences([countOf(line, 1)], words));
  }
  $("basket-status").textContent = ""; // it is said here
  $("assistant-text").focus();
  return true;
}

// The checks of the last turn that nobody has answered.
function openChecks() {
  const turn = talk.turns.at(-1);
  return turn ? turn.checks.filter(({ done, node }) => !done && !node.hidden) : [];
}

// Whether a typed answer is for a product that was added by hand, and not for those checks: they are none,
// or are of something else and were asked before it was added.
function isByHand(turn, open) {
  return !open.length || (!$("left-out").hidden && !open.some(({ at }) => isAlike(turn.lines[at], shop.asked.product)));
}

// A typed "yes" to what the last turn has to check: all of it is right. Give whether there was a question.
function answerYes(text) {
  const [turn, open] = [talk.turns.at(-1), openChecks()];
  if (isByHand(turn, open) && answerByHand(text, true)) {
    return true;
  }
  if (!open.length) {
    return false;
  }
  const answer = addTurn(text);
  settleChecks(turn, open);
  answerNot(answer, freshest(WAYS.stays, saidBeside(answer)));
  $("assistant-text").focus();
  return true;
}

// A typed "no" is the answer to what the last turn asks. To "Keep it?" and "Is that what you meant?"
// it takes the product out, as the button beside the question does. Where it does not say what to
// change, that is asked, and to what was offered it asks for something else. What is asked of a
// product that was added by hand since comes first. Give whether there was a question.
function answerNo(text) {
  const [turn, open] = [talk.turns.at(-1), openChecks()];
  if (isByHand(turn, open) && answerByHand(text, false)) {
    return true;
  }
  if (!open.length && !(turn && turn.asks)) {
    return false;
  }
  const [{ at } = {}] = open;
  const { [at]: line } = turn.lines;
  const goes = open.every(({ at: place, mark }) => place === at
    && (["product", "caffeine"].includes(mark) || (mark === "milk" && isMadeWithMilk(line))));
  if (!open.length || !goes) {
    const answer = addTurn(text);
    answerNot(answer, freshest(open.length ? WAYS.which : WAYS.open, saidBeside(answer)));
  } else if (turn.before && turn.before === shop.before) {
    takeAway(turn, at);
  } else { // the basket was changed since: that change stays, and so does what was added by hand
    const held = lineFor(line);
    const quantity = Math.min(held.quantity, countAdded(turn.added, turn.lines, at));
    const answer = addTurn(text);
    open.forEach(({ node }) => { node.hidden = true; });
    turn.checks = turn.checks.filter((each) => !open.includes(each));
    if (quantity < held.quantity) {
      changeQuantity(held, held.quantity - quantity);
      keep(held, open.map(({ mark }) => mark), []); // what was added by hand; an undo asks again
    } else {
      removeByHand(held);
    }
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
    marks: [...line.marks.filter((mark) => !["which", "milk", "caffeine", REFUSED_MILK].includes(mark)), ...(unsure ? ["milk"] : [])],
    milk,
    others: [line.product_id, ...line.others.filter((each) => each !== id)],
  };
  restore();
  fill(turn, turn.lines.map((each, place) => (place === at ? asRefused(chosen, turn.text) : each)));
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
// customer has settled there is not shown here any more. What is refused since cannot be added here, and
// what is not refused any more is not asked.
function showChange({ before, last, cards, lines, checks, look }) {
  for (const { product_id: id, count, chosen, add, out } of cards) {
    const held = shop.basket.reduce((sum, line) => sum + (line.product_id === id ? line.quantity : 0), 0);
    count.textContent = held ? `${held} in your basket` : "";
    add.hidden = refusedOf(chosen).length > 0;
    out.hidden = !add.hidden;
  }
  const isLast = before !== null && before === shop.before;
  for (const button of last) {
    button.hidden = !isLast;
  }
  for (const { at, mark, done, node, controls, keep: stays } of checks) {
    const line = lineFor(lines[at]);
    const isOpen = line && !done && (mark === "caffeine" || line.marks.includes(mark));
    node.hidden = (!isLast && !isOpen) || (!done && isPast(lines[at], mark));
    for (const control of controls) {
      control.hidden = !isLast || (control === stays && done);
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
  hideLabels(turn);
  for (const { field, words, about } of labels) {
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
      showChange(turn);
    }).node]
    : [];
  const count = make("p", "count", "");
  const add = chip("Add", () => addFromCard({ ...chosen }), about);
  const out = make("span", "hint", "Left out, as you asked");
  const node = make("li", "pick",
    make("div", "art", drawing(product)),
    make("div", "pick-what",
      make("strong", "pick-name", product.name),
      make("p", "hint", product.reason),
      ...milk,
      count,
      make("div", "pick-foot",
        make("strong", "price", money(product.price_cents)),
        add,
        out)));
  return { node, count, chosen, add, out, product_id: product.product_id };
}

// Add a product with a press, and go on with the talk below. The products stay in sight.
function addFromCard(product) {
  const { before } = shop;
  addByHand(product);
  if (shop.before === before) {
    return; // it does not fit into the basket, which was said
  }
  const turn = addTurn("");
  showAdded(turn, [{ ...product, quantity: 1, marks: [] }], [{ name: named(product), quantity: 1 }]);
}

// A milk that was chosen on a card and is refused by now gives way to one that is not: the product's
// own, or else the first that fits. The card stays.
function changeMilks({ kept, milks }) {
  for (const product of kept.products) {
    const { product_id: id } = product;
    const fits = ({ option_id }) => !refusedOf({ product_id: id, option_id }).length;
    const next = [product, ...milksOf(product)].find(fits);
    if (next && milks.has(id) && !fits(milks.get(id))) {
      milks.set(id, { option_id: next.option_id, option_name: next.option_name });
    }
  }
}

// Show the products of the last answer to the wish, and say it. `trouble` is why the wish could not
// be changed, or what is left out of it. Of an answer from before a refusal, only what keeps to it.
function showProducts(turn, trouble = "") {
  const { wish, kept } = turn;
  const none = !Object.keys(wish).length;
  changeMilks(turn);
  const products = none ? [] : kept.products.filter((each) => !refusedOf({ ...each, ...turn.milks.get(each.product_id) }).length);
  const said = saidBeside(turn);
  // The server has not said that there is nothing where only what was kept is all left out.
  const isAnswered = products.length > 0 || !kept.products.length;
  const asked = isAnswered ? wishWords({ ...kept, wish, products }, said) : "";
  const words = none ? freshest(WAYS.open, said) : asked;
  turn.asks = products.length > 0;
  turn.words.textContent = words;
  turn.dots.hidden = true;
  turn.answer.hidden = false;
  turn.trouble.textContent = trouble;
  turn.trouble.hidden = !trouble;
  turn.questions.hidden = !none;
  turn.cards = products.map((product) => wishCard(turn, product));
  turn.list.replaceChildren(...turn.cards.map(({ node }) => node));
  showLabels(turn);
  showChange(turn);
  talk.shown = turn.cards.map(({ chosen }) => chosen);
  const names = products.length ? `${listed(talk.shown.map(named))}.` : "";
  tell([words, names, turn.price.note.textContent, trouble].filter(Boolean).join(" "));
}

// The elements of an answer to a wish. They are made once, a label for every field there is, so
// that the focus stays on them when the wish and the products change.
function makeWish(turn) {
  turn.milks = new Map(); // the milk that the customer has chosen on a card, by its product
  turn.labels = FIELDS.map((field) => {
    const label = makeLabel(field, () => removeLabel(turn, field).catch(explain));
    return { ...label, item: make("li", "", label.button) };
  });
  turn.refinements = ["served", "caffeine", "max_cents"].map((field) => {
    const button = chip("", () => refine(turn, field, refinement(field, turn).value).catch(explain));
    return { field, words: button.children[0], item: make("li", "", button) };
  });
  const cheap = chip("", () => refine(turn, "max_cents", lowPrice(turn.wish)).catch(explain));
  turn.price = { ...checkRow("", [cheap]), words: cheap.children[0] };
  turn.trouble = make("p", "check-note", "");
  turn.list = make("ul", "picks");
  turn.questions = make("div", "chips", ...answersToPress());
  turn.rest.replaceChildren(turn.trouble, turn.price.node, turn.list, turn.questions,
    make("ul", "chips", ...[...turn.labels, ...turn.refinements].map(({ item }) => item)));
}

// The answer to a wish (ADR 0014, Section 6): each part of it as a label that can be removed, at
// most three products to add, and up to three presses that ask for something else. Nothing goes
// into the basket by itself. A price that was not understood stays so until there is one. `out` is
// what it asks for that is left out.
function showWish(turn, answer, out = []) {
  Object.assign(turn, { kept: answer, wish: answer.wish, taken: [] });
  turn.unsure = turn.unsure || answer.marks.includes("price");
  if (!turn.labels) {
    makeWish(turn);
  }
  showProducts(turn, stillOut(out, saidBeside(turn)));
}

// Whether the control that has the focus was reached with the keyboard, and not pressed with a pointer.
function isByKey() {
  return document.activeElement.matches(":focus-visible");
}

// Choose again without one part of the wish: the focus goes to the label beside it, or when the answer
// has no other, to one above the field. What it refused is taken back with it, for the whole talk.
function removeLabel(turn, field) {
  const isKeyed = isByKey(); // as long as the label is there
  const { [field]: gone, ...wish } = turn.wish;
  if (gone === "no" && talk.refused[field]) {
    takeBack(field);
    turn.taken.push(field);
  }
  const left = FIELDS.filter((each) => each in wish);
  const here = left.filter((each) => !isAbove(each, wish));
  const next = here.find((each) => FIELDS.indexOf(each) > FIELDS.indexOf(field));
  return chooseAgain(turn, wish, next || here.at(-1) || left.at(-1), isKeyed);
}

// The label above the field was pressed. An answer that stands last without it is chosen again.
async function removeRefused(field) {
  const turn = talk.turns.at(-1);
  if (turn && turn.wish && turn.wish[field] === "no") {
    await removeLabel(turn, field);
  } else {
    takeBack(field);
    $("assistant-text").focus(); // the label is gone
  }
}

// Choose again with one part of the wish more, or another value of it: the focus goes to its label.
function refine(turn, field, value) {
  refuse({ [field]: value });
  return chooseAgain(turn, { ...turn.wish, [field]: value }, field);
}

// Choose again for another wish. The model is not asked, so this takes no time. What was refused
// since the answer that it changes is a part of it too, and has its label.
async function chooseAgain(turn, wish, next, isKeyed = isByKey()) {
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
  talk.follows = turn; // what comes of the press is seen
  // What stands there was chosen for other labels than are shown now.
  turn.words.textContent = "";
  turn.list.replaceChildren();
  turn.cards = [];
  talk.shown = [];
  turn.dots.hidden = false;
  const { button } = (isAbove(next, turn.wish) ? standing : turn.labels).find(({ field }) => field === next);
  button.focus({ preventScroll: !isKeyed }); // a click never moves the page
  try {
    const answer = await chosenFor(wish);
    if (asked === turn.asked && isThere(turn)) { // nothing else was pressed meanwhile
      showWish(turn, answer);
      keepInSight(turn);
    }
  } catch (error) {
    if (!(error instanceof Refused)) {
      throw error;
    }
    if (asked !== turn.asked || !isThere(turn)) {
      return;
    }
    // It is as it was before the first press without an answer, but for what was refused since.
    refuse(Object.fromEntries(turn.taken.map((field) => [field, "no"])));
    turn.taken = [];
    const { wish: before } = turn.kept;
    turn.wish = heeding(before);
    const out = Object.keys(REFUSABLE).filter((field) => turn.wish[field] !== before[field]);
    const why = out.length ? `That did not work. ${stillOut(out, saidBeside(turn))}` : "That did not work, so nothing has changed.";
    const isEnded = endsSession(error); // then the page says why
    showProducts(turn, isEnded ? "" : `${why} ${messageOf(error)}`);
    if (!(next in turn.wish)) { // its label is gone
      (turn.words.textContent ? turn.words : $("assistant-text")).focus();
    }
    if (isEnded) {
      throw error;
    }
  }
}

// Ask for a wish with one press, as if it had been said. The model is not asked.
async function askWish(text, wish) {
  const turn = addTurn(text);
  refuse(wish);
  say("");
  tell("");
  try {
    const answer = await chosenFor(wish);
    if (isThere(turn)) {
      showWish(turn, answer);
    }
  } catch (error) {
    if (!(error instanceof Refused)) {
      throw error;
    }
    if (!isThere(turn)) {
      return;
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
  turn.asks = true;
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
// without a word of milk chose what is on the card. A milk that the text itself asks for is right as the
// server gives it, with every mark of the server's (#306). But the default is what each product without a
// named milk comes with, so its name may be another product's: it counts only where the answer has this
// product alone and none is missing. Any other milk than the card's is to be checked, and so is one that
// is not the default or has a mark: the server had a reason for it.
function asOnCard(line, shown, text, isAlone) {
  const card = shown.find(({ product_id }) => product_id === line.product_id);
  if (!card || isAlike(card, line)) {
    return line;
  }
  const { options } = shop.products.get(line.product_id);
  const isDefault = options[0].option_id === line.option_id;
  if ((!isDefault || (isAlone && !line.marks.includes("missing"))) && asksFor(line, text)) {
    return line;
  }
  const silent = isDefault && !line.marks.includes("milk") && !OF_MILK.test(text);
  return silent
    ? { ...line, option_id: card.option_id, option_name: card.option_name }
    : { ...line, marks: [...new Set([...line.marks, "milk"])] };
}

function showAnswer(turn, answer, shown, out) {
  if (answer.refusal) {
    giveBack(turn.text);
    if (answer.refusal.startsWith("model_")) { // the barista's failure, not the text's
      answerFailed(turn, answer.reason);
    } else {
      askBack(turn, answer);
    }
  } else if (answer.wish) {
    showWish(turn, answer, out);
  } else {
    const isAlone = answer.lines.length === 1;
    fill(turn, answer.lines.map((line) => asRefused(asOnCard(line, shown, turn.text, isAlone), turn.text)));
  }
}

// Send a text, with what was shown before it, and show what comes of it. An answer that is not
// waited for any more, since it was stopped or its session has ended, changes nothing.
async function askBarista(text) {
  const { shown } = talk;
  const turn = addTurn(text);
  turn.heard = refusedIn(text);
  refuse(turn.heard, turn); // it counts at once, whatever comes of the text
  if (Object.keys(turn.heard).length) {
    goToBarista(); // its question may take room above, which not every browser makes up for
  }
  const isAwaited = () => talk.waiting === turn;
  tell("");
  waitFor(turn);
  let [answer, out] = [null, []];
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
        const { wish } = answer;
        out = Object.keys(refused()).filter((field) => wish[field] === "yes");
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
    showAnswer(turn, answer, shown, out);
  }
}

async function sendMessage() {
  const text = $("assistant-text").value;
  if (!text.trim()) {
    say(MESSAGES.invalid_text);
    return;
  }
  $("assistant-text").value = "";
  if ((NO.test(text.trim()) && answerNo(text)) || (YES.test(text.trim()) && answerYes(text))) {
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

const standing = Object.keys(REFUSABLE).map((field) =>
  makeLabel(field, () => removeRefused(field).catch(explain), `no ${field}`));
$("assistant-refused").append(...standing.map(({ button }) => button));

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
$("assistant-new").addEventListener("click", beginAnew);
$("assistant-newest").addEventListener("click", () => {
  keepInSight(talk.turns.at(-1));
  $("assistant-talk-region").focus({ preventScroll: true }); // the button is gone
});
$("nav-barista").addEventListener("click", (event) => {
  event.preventDefault();
  goToBarista();
  $("assistant-text").focus(); // which brings it into sight where the window is too low for all of it
});
$("assistant-talk-region").addEventListener("scroll", hasScrolled);
const sizes = new ResizeObserver(hasResized);
for (const id of ["assistant-talk-region", "assistant-talk", "notices"]) {
  sizes.observe($(id));
}
$("assistant-text").addEventListener("keydown", (event) => {
  // A key that ends the writing of a character, as of Japanese, sends nothing.
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("assistant-form").requestSubmit();
  }
});

// Begin a new talk: the messages and the refusals go, and an answer that is awaited is given up, as with
// Stop. The basket, its last change, the orders and a payment that goes on are not the talk's and stay, and
// so does a question at a line of the basket. What is being written was not sent, so it stays too.
function beginAnew() {
  const { value } = $("assistant-text");
  if (talk.waiting) {
    release($("assistant-button"));
  }
  keepAsking();
  forgetTalk();
  $("assistant-text").value = value;
  tell("A new talk has begun. Your basket is as it was.");
  $("assistant-text").focus(); // the button is gone
}

function forgetTalk() {
  waitFor(null);
  talk.turns = [];
  talk.shown = [];
  talk.refused = {};
  Object.assign(talk, { follows: null, placed: 0, held: null });
  showRefused();
  $("assistant-talk").replaceChildren();
  $("assistant-art").replaceChildren(drawing({ product_id: "flat" }));
  showTalk();
  for (const id of ["assistant-said", "assistant-clock"]) {
    $(id).textContent = "";
  }
  $("assistant-text").value = "";
}
