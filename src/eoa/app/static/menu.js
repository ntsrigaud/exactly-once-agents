"use strict";

// The menu of the shop's page (ADR 0014, Sections 2, 4 and 7): the products and their cards, with
// the milk of a drink, and what narrows them. `shop.js` says how the parts go together.
//
// - The other parts use from here: `readProducts`, `drawing` and `askMilk`; `shop.js` also
//   `menuState` and `forgetMenu`.
// - This part uses from `checkout.js`: `addByHand`, with which a card puts a product into the
//   basket. It reads `shop.basket`, and looks again each time the basket's total is written.

// What the page holds of the menu, as a part of `shop`.
const menuState = {
  mostLines: 5, // the limits of an order: those of the catalogue, once it is read
  mostOfOne: 10,
  products: new Map(), // by its id, each product of the menu with the elements of its card
  words: {}, // the menu's words for each value of a fact, and the names of its groups
  filters: [], // the boxes and radios that narrow the menu
  choosing: null, // the drink whose milk is asked for
  milks: [], // the radios of that question
};

// --- the menu ---------------------------------------------------------------------------------

// A copy of the product's drawing, which stands in the page.
function drawing({ product_id: id }) {
  return ($(`art-${id}`) || $("art-any")).content.cloneNode(true);
}

// A radio or a box that looks like a label to press.
function pill(type, name, value, text) {
  const input = make("input", "");
  Object.assign(input, { type, name, value });
  return { input, node: make("label", "pill", input, make("span", "", text)) };
}

// The field for the milk on a drink's card.
function milkField({ name, options }) {
  const select = make("select", "", ...options.map(({ option_id: id, option_name: words }) => {
    const option = make("option", "", words);
    option.value = id;
    return option;
  }));
  return { select, node: make("label", "milk", make("span", "unseen", `Milk of ${name}`), select) };
}

// The first milk is the default.
function resetMilk({ milk, options }) {
  if (milk) {
    milk.value = options[0].option_id;
  }
}

function productCard(product) {
  const { name, description, price_cents, options } = product;
  const field = options.length ? milkField(product) : null;
  const add = make("button", "plain", make("span", "", "Add"), unseen(name));
  add.type = "button";
  add.addEventListener("click", () => {
    const chosen = field ? options.find(({ option_id: id }) => id === field.select.value) : {};
    addByHand({ ...product, ...chosen });
  });
  const told = make("span", "told", "");
  const held = make("p", "held", "");
  const node = make("li", "product",
    make("div", "art", drawing(product)),
    held,
    make("div", "product-what",
      make("h3", "", name),
      make("p", "hint", make("span", "", description), told),
      ...(field ? [field.node] : []),
      make("div", "product-foot", make("strong", "price", money(price_cents)), add)));
  const card = { ...product, node, told, held, milk: field && field.select };
  resetMilk(card);
  return card;
}

// What a card says after the description, in the words of the menu: that something has no caffeine,
// or that it is decaf, which has a little. That a grinder has none is said only while the menu is
// narrowed by it (`narrowed`).
function toldOf({ group, facts: { caffeine } }, narrowed) {
  const thing = group === "beans" && caffeine === "no";
  return caffeine === "yes" || (thing && !narrowed) ? "" : `, ${shop.words.caffeine[caffeine]}`;
}

// Show the products that fit what is ticked: hot or iced, and all the rest together. A drink that
// is decaf fits the box for no caffeine too, and its card says which of the two it is.
function narrow() {
  const ticked = (fact) => shop.filters.filter(({ name, checked }) => name === fact && checked).map(({ value }) => value);
  const [[group], served, [caffeine]] = [ticked("group"), ticked("served"), ticked("caffeine")];
  let count = 0;
  for (const product of shop.products.values()) {
    const { facts, node, told } = product;
    const fits = (!group || product.group === group)
      && (!served.length || served.includes(facts.served))
      && (!caffeine || facts.caffeine !== "yes");
    node.hidden = !fits;
    told.textContent = toldOf(product, Boolean(caffeine));
    count += fits ? 1 : 0;
  }
  const all = shop.products.size;
  // Before the menu is read there is nothing to say of it.
  write("products-count", all ? `${count === all ? "" : `${count} of `}${all} products` : "");
  $("nothing-fits").hidden = count > 0 || !all;
}

function showAll() {
  for (const filter of shop.filters) {
    filter.checked = filter.name === "group" && !filter.value;
  }
  narrow();
}

function showFilters(groups, { served, caffeine }) {
  const parts = [["", "All"], ...groups.map(({ group_id: id, name }) => [id, name])].map(([id, name]) => pill("radio", "group", id, name));
  const facts = [
    ...Object.entries(served).map(([value, words]) => pill("checkbox", "served", value, words)),
    pill("checkbox", "caffeine", "no", caffeine.no),
  ];
  shop.filters = [...parts, ...facts].map(({ input }) => input);
  for (const { input, node } of [...parts, ...facts]) {
    input.addEventListener("change", narrow);
    // On a narrow window the row scrolls: bring all of what the keyboard has reached into sight.
    input.addEventListener("focus", () => node.scrollIntoView({ block: "nearest", inline: "nearest" }));
  }
  $("filter-groups").replaceChildren(...parts.map(({ node }) => node));
  $("filter-facts").replaceChildren(...facts.map(({ node }) => node));
}

// Say on each card how many of it are in the basket, whatever their milk.
function showHeld() {
  for (const { product_id: id, held } of shop.products.values()) {
    const count = shop.basket.reduce((sum, line) => sum + (line.product_id === id ? line.quantity : 0), 0);
    held.textContent = count ? `${count} in basket` : "";
  }
}

// The products are everybody's and do not change while the application runs: one read is enough.
async function readProducts() {
  if (shop.products.size) {
    return;
  }
  try {
    const { groups, facts, products, max_lines: lines, max_quantity: quantity } = await api("GET", "/api/catalogue");
    shop.mostLines = lines;
    shop.mostOfOne = quantity;
    shop.words = { ...facts, group: Object.fromEntries(groups.map(({ group_id: id, name }) => [id, name])) };
    shop.products = new Map(products.map((product) => [product.product_id, productCard(product)]));
    $("products").replaceChildren(...[...shop.products.values()].map(({ node }) => node));
    showFilters(groups, facts);
    showAll();
    showHeld();
  } finally {
    $("products-none").hidden = shop.products.size > 0;
  }
}

// --- the milk of a drink that the barista shows ---------------------------------------------------

// Ask for the milk before the drink is added. The first is the default, for each drink anew;
// `milk` is another to begin with.
function askMilk(product, milk = product.options[0].option_id) {
  shop.choosing = product;
  const milks = product.options.map(({ option_id: id, option_name: name }) => pill("radio", "milk", id, name));
  shop.milks = milks.map(({ input }) => input);
  shop.milks.forEach((input) => { input.checked = input.value === milk; });
  $("choice-title").textContent = product.name;
  $("choice-about").textContent = `${money(product.price_cents)}, with any of them.`;
  $("choice-options").replaceChildren(...milks.map(({ node }) => node));
  $("choice").showModal();
}

function addWithMilk(event) {
  event.preventDefault();
  const { choosing: product, milks } = shop;
  const chosen = milks.findIndex(({ checked }) => checked);
  $("choice").close(); // the browser gives the focus back to the button that asked
  addByHand({ ...product, ...product.options[chosen] });
}

// --- what each control does, and what goes with the user --------------------------------------------

$("nav-menu").addEventListener("click", showAll);
$("show-all").addEventListener("click", () => {
  showAll();
  goTo($("products-title")); // the button is gone
});
$("choice-form").addEventListener("submit", addWithMilk);
$("choice-cancel").addEventListener("click", () => $("choice").close());

// Every change of the basket writes its total, whoever made it.
new MutationObserver(showHeld).observe($("basket-total"), { childList: true });

function forgetMenu() {
  $("choice").close();
  shop.products.forEach(resetMilk);
  showAll();
}
