"use strict";

// The menu of the shop's page (ADR 0014, Sections 2, 4 and 7): the products and their cards, what
// narrows them, and the question for the milk of a drink. `shop.js` says how the parts go together.
//
// - The other parts use from here: `readProducts`, `drawing` and `askMilk`; `shop.js` also
//   `menuState` and `forgetMenu`.
// - This part uses from `checkout.js`: `addByHand`, with which a card puts a product into the basket.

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

function productCard(product) {
  const { name, description, price_cents, options } = product;
  const add = options.length
    ? make("button", "plain", make("span", "", "Choose"), unseen(`the milk of ${name}`))
    : make("button", "plain", make("span", "", "Add"), unseen(name));
  add.type = "button";
  add.addEventListener("click", () => (options.length ? askMilk(product) : addByHand(product)));
  const told = make("p", "told", "");
  const node = make("li", "product",
    make("div", "art", drawing(product)),
    make("div", "product-what",
      make("h3", "", name),
      make("p", "hint", description),
      told,
      make("div", "product-foot", make("strong", "price", money(price_cents)), add)));
  return { ...product, node, told };
}

// What a card says of a product beside its description, in the words of the menu. That a grinder
// has no caffeine is said only while the menu is narrowed by it (`caffeine`).
function toldOf({ group, facts }, caffeine) {
  const thing = group === "beans" && facts.caffeine === "no";
  const said = facts.caffeine !== "yes" && (caffeine || !thing) ? ["caffeine"] : [];
  return ["served", "strength", ...said].map((fact) => shop.words[fact][facts[fact]]).filter(Boolean).join(", ");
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

// Show one part of the menu, or all of it.
function showPart(group) {
  for (const filter of shop.filters) {
    filter.checked = filter.name === "group" && filter.value === group;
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
  for (const input of shop.filters) {
    input.addEventListener("change", narrow);
  }
  $("filter-groups").replaceChildren(...parts.map(({ node }) => node));
  $("filter-facts").replaceChildren(...facts.map(({ node }) => node));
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
    showPart("");
  } finally {
    $("products-none").hidden = shop.products.size > 0;
  }
}

// --- the milk of a drink ------------------------------------------------------------------------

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
  $("choice").close(); // the browser gives the focus back to the button of the card
  addByHand({ ...product, ...product.options[chosen] });
}

// --- what each control does, and what goes with the user --------------------------------------------

$("nav-menu").addEventListener("click", () => showPart(""));
$("nav-beans").addEventListener("click", () => showPart("beans"));
$("show-all").addEventListener("click", () => {
  showPart("");
  goTo($("products-title")); // the button is gone
});
$("choice-form").addEventListener("submit", addWithMilk);
$("choice-cancel").addEventListener("click", () => $("choice").close());

function forgetMenu() {
  $("choice").close();
  showPart("");
}
