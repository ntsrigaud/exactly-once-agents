# 0014: The Café: a Menu with Facts and Milk, and a Barista That Only Says What Was Asked For

**Date**: 2026-12-28
**Status**: Proposed

## Context

The shop of [ADR 0013](./0013-the-shop.md) sells ten products, beans and gear, in one list, and its assistant only reads orders. A customer who does not know what they want gets no help. The maintainer chose on 2026-12-28 to make it a café with an AI barista (direction B, Sprint 6c, #247).

This record is written before the code and is its specification: 6c.1 (#241, the menu and its options), 6c.2 (#242, the barista's understanding), 6c.3 (#243, the page) and 6c.4 (#244, the barista's panel). #242 and #243 are built at the same time, so what passes between them is fixed here.

What limits the design:

- **The model is slow.** It writes 0.3 to 7 tokens a second on the machines the shop runs on, and a call ends after 180 s.
- **The model is small.** In the recorded measurement it read 27 of 30 plain orders exactly, declined 3 and gave no wrong basket (`experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261227T152805Z.md`).
- **A database can be older than the application**: `make restart` keeps it.

## Decision

We give each product facts, choose products from the facts in code, and let the model only say, in one short call, what the customer asked for. An order stays one amount and one address for the agent: the runtime, the services, the effects, the workloads, the harness and the matrix do not change.

### 1. The menu

The menu is code, `eoa.shop.catalogue`: 20 products in four groups. The ten products of v0.3.0 keep their ids, names, descriptions and prices. A product has an id of one short word, a name, a one-line description, a price in whole cents, the words that name it, a group and five facts.

**Table 1, the groups and the facts.** Every product has a value for each. `none` means that the question does not apply, and has no words.

| Fact | Values, each with its words |
|---|---|
| `group` | `coffee`: Coffee; `tea`: Tea and other drinks; `bakery`: Bakery; `beans`: Beans and gear |
| `served` | `hot`: hot; `iced`: iced; `none` |
| `strength` | `mild`: mild; `medium`: medium strength; `strong`: strong; `none` |
| `caffeine` | `yes`: with caffeine; `decaf`: decaf; `no`: no caffeine |
| `milk` | `yes`: with milk; `no`: no milk |
| `sweetness` | `no`: not sweet; `little`: a little sweet; `sweet`: sweet |

**Table 2, the menu**, in its order.

| Id | Name | Description | Cents | `group` | `served` | `strength` | `caffeine` | `milk` | `sweetness` |
|---|---|---|---|---|---|---|---|---|---|
| `flat` | Harbour Flat White | two short shots under silky milk | 460 | coffee | hot | mild | yes | yes | no |
| `shot` | Lantern Espresso | one short shot, smoky and strong | 290 | coffee | hot | strong | yes | no | no |
| `brew` | Night Shift Cold Brew | steeped for 18 hours, over ice | 480 | coffee | iced | strong | yes | no | no |
| `siesta` | Siesta Decaf Latte | decaf coffee with soft milk, full flavour | 470 | coffee | hot | mild | decaf | yes | little |
| `matcha` | Fern Matcha Latte | whisked green tea with milk | 520 | tea | hot | mild | yes | yes | little |
| `chai` | Orchard Chai | black tea with cardamom, cinnamon and milk | 490 | tea | hot | medium | yes | yes | sweet |
| `mint` | Garden Mint Tea | mint leaves in hot water | 350 | tea | hot | mild | no | no | no |
| `lemon` | Ripple Lemonade | pressed lemons and sugar, over ice | 390 | tea | iced | mild | no | no | sweet |
| `sunrise` | Sunrise Croissant | butter croissant, crisp and light | 340 | bakery | none | none | no | yes | little |
| `cookie` | Dune Ginger Cookie | crisp cookie with ginger and brown sugar | 290 | bakery | none | none | no | yes | sweet |
| `dark` | Lantern Dark Roast | whole beans, smoky and strong, 250 g bag | 1450 | beans | none | strong | yes | no | no |
| `medium` | Orchard Medium Roast | whole beans, round and sweet, 250 g bag | 1350 | beans | none | medium | yes | no | little |
| `decaf` | Siesta Decaf | whole beans without caffeine, 250 g bag | 1500 | beans | none | mild | decaf | no | no |
| `espresso` | Anvil Espresso Grind | finely ground coffee for espresso, 250 g bag | 1400 | beans | none | strong | yes | no | no |
| `ground` | Meadow Ground Coffee | ground coffee for filter machines, 250 g bag | 1250 | beans | none | medium | yes | no | no |
| `press` | Pebble French Press | glass coffee press, 1 litre | 3200 | beans | none | none | no | no | no |
| `filters` | Cloud Paper Filters | pack of 100 paper filters | 650 | beans | none | none | no | no | no |
| `grinder` | Acorn Hand Grinder | hand grinder for whole beans | 4500 | beans | none | none | no | no | no |
| `mug` | Hearth Stoneware Mug | stoneware mug for the table, 350 ml | 1200 | beans | none | none | no | no | no |
| `travel` | Comet Travel Mug | steel mug with a lid, 400 ml | 2400 | beans | none | none | no | no | no |

- **The products are invented, and so are their facts.** They are for a choice by taste and say nothing about allergies. The page makes no such promise.
- **`decaf` is a value of its own**, because decaffeinated coffee is not free of caffeine. A wish for no caffeine fits `no` and `decaf`, and the words say which of the two it is. The description of the bag `decaf` still says "without caffeine", because it is part of the measured prompt; #242 may correct it when it measures again.
- **In the code the menu is `MENU`.** `CATALOGUE` holds the ten products of v0.3.0 and is what the assistant knows until #242. Its prompt is built from `CATALOGUE`, so its request stays byte for byte the measured one. #242 lets the assistant know `MENU` and removes `CATALOGUE`.

### 2. The milk of a drink

A drink of the groups `coffee` and `tea` whose `milk` is `yes` has three options. No other product has any.

**Table 3, the options**, in their order. The first is the default.

| `option_id` | `option_name` |
|---|---|
| `whole` | whole milk |
| `oat` | oat milk |
| `none` | no milk |

- **An option costs nothing** and is part of the line's identity: two flat whites with different milk are two lines. The same product with the same option twice is refused as before.
- **A line that names no option, or `null`, gets the default** when its product has options. The order that is shown before it is paid names the milk, so the customer sees it.
- **An option the product does not have is refused** with the code `unknown_option`, and nothing is stored. This includes every option of a product without options.
- **The limits of ADR 0013, Table 3, stay**: an order has 1 to 5 lines, each for another product or another option.

### 3. The table that changes

**Table 4, the columns added.**

| Table | Columns |
|---|---|
| `app_order_lines` | `option_id TEXT NULL`, `option_name TEXT NULL` |

- **`option_name` is a copy**, as the name and the price are, so a later menu changes no order. Both columns are `NULL` for a line without an option.
- **An older database gets the columns at the start**, with `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` after the `CREATE TABLE IF NOT EXISTS` of ADR 0013, which stays as it is. A line stored by v0.3.0 keeps its values and has no option.
- **Going back to v0.3.0** works on the same database: it names its columns, and leaves the two new ones out.

### 4. The interface

The rules of ADR 0013, Section 5, hold. Its routes stay, and no route is added.

**Table 5, the objects that change.** A field that is not named here is as in ADR 0013, Table 6.

| Object | Fields |
|---|---|
| product | also `group`, `facts` (an object with `served`, `strength`, `caffeine`, `milk` and `sweetness`) and `options` (a list of `{"option_id", "option_name"}`, empty for a product without any) |
| order line, basket line | also `option_id` and `option_name`, both `null` for a product without options |
| basket line | from #242 on also `others`, a list of product ids, empty unless the line has the mark `which` (Section 6) |

**`GET /api/catalogue`** gives `{"groups", "facts", "products", "max_lines", "max_quantity"}`:

- `groups` is a list of `{"group_id", "name"}`, in the order of Table 1.
- `facts` is an object that gives for each of the five facts an object from a value to its words, as `{"served": {"hot": "hot", "iced": "iced"}, ...}`. A value without words, `none`, is not in it. These are the only words the page uses for a fact.
- `products` is in the order of Table 2.

**`POST /api/orders`** takes `{"lines": [{"product_id", "option_id", "quantity"}], "recipient"}`, where `option_id` may be left out. A price or an option's name in the request is not read. One check is added to ADR 0013, Table 7: `unknown_option`, for each line in turn, after `unknown_product` and before `repeated_product`.

The card statement and the timeline name an order and no product, so their replies do not change. The page shows the option wherever it shows a product of an order.

### 5. What is asked of the barista

**The barista is `POST /api/assistant`.** It creates no order, stores nothing, and takes one of three requests.

**Table 6, the requests.**

| Request | For | Is the model asked |
|---|---|---|
| `{"text"}` | An order, a wish, or anything else the customer types | Yes |
| `{"text", "shown"}` | A follow-up. `shown` is the ids of the products the page has just shown, in their order | Yes |
| `{"wish"}` | The wish of an earlier reply, from which the customer has removed or changed a part | No: code chooses again at once |

- **`text`** is 1 to 500 characters, not blank, or 422 `invalid_text`, as before. A request with neither `text` nor `wish` is refused so too.
- **`shown`** is a list of at most 3 ids of the menu, each once, or 422 `invalid_shown`. An empty list is as none.
- **`wish`** is an object with at least one field of Table 7 and no other field, each with a value of that table, or 422 `invalid_wish`. So is a request with both `text` and `wish`.
- **The checks run in this order**: `wish` beside `text`, `wish`, `text`, `shown`.

**The server stores no conversation.** The page sends what it has shown, and a follow-up that is a wish stands alone: it is not joined to the wish before it. The browser forgets everything with the page.

**The model gives exactly one call**, with short arguments:

- `fill_basket` with `{"lines": [{"id", "qty", "milk"}]}`, for an order. `milk` is an `option_id` and may be left out.
- `find_products` with the fields of Table 7 that the text speaks of, for a wish. Its price is `max_price`, a number of dollars.
- `decline` with no argument, for everything else.

**Table 7, a wish.** Each field may be left out.

| Field | Values | Fits a product |
|---|---|---|
| `group` | `coffee`, `tea`, `bakery`, `beans` | of that group |
| `served` | `hot`, `iced` | with that value |
| `strength` | `mild`, `medium`, `strong` | with that value |
| `caffeine` | `yes`, `no` | `yes`: with `yes`. `no`: with `no` or `decaf` |
| `milk` | `yes`, `no`, `oat` | `yes` and `no`: with that value. `oat`: with the option `oat` |
| `sweetness` | `no`, `little`, `sweet` | with that value |
| `max_cents` | A whole number, 1 to 1,000,000 | whose price is at most that |

- **The schemas list no values and no bounds as rules of a grammar**, for the reason `eoa.model.order` gives: a wrong value must reach the code, which refuses it.
- **A field with the value `any` is read as left out**, since a small model tends to fill every field. Another value that is not in Table 7 refuses the reply with `argument_types`, as any other form does.
- **`milk` `none` for a product without options is read as no option.** Another option that the product does not have is refused with `unknown_option`.
- **The prompt gives the model the ids and names of the menu, the values of Table 7 and the examples, and no price.** Its fixed part is at most 800 tokens, held by a test of #242.
- **For a follow-up, the last message** is `The customer was just shown: 1. flat, 2. siesta.`, a line break, and `The customer typed: ` with the text. Without `shown` it is the text alone, as before. So the fixed part is the same for every request, and the warm-up reads it once.

### 6. What code decides, and the replies

A reply with status 200 has exactly one of the fields `lines`, `wish` and `refusal`, and the page tells the three kinds apart by it.

**An order or a named product: `{"lines": [basket line]}`**, as in v0.3.0. The page puts the lines into the basket, for the customer to check.

**A wish: `{"wish", "marks", "products", "more", "left_out"}`.** For "something warm, not too strong, under $5", with only the first of its three products written here:

```json
{
  "wish": {"served": "hot", "strength": "mild", "max_cents": 500},
  "marks": [],
  "products": [
    {"product_id": "flat", "name": "Harbour Flat White", "price_cents": 460, "option_id": "whole", "option_name": "whole milk", "reason": "Hot, mild, within $5.00"}
  ],
  "more": 0,
  "left_out": null
}
```

- **`wish`** is what was understood, in the fields of Table 7. The page shows each as a label with the words of `facts`, the group's name, the option's name for `oat`, or "up to $5.00".
- **`products`** holds at most three, in the order of the menu, and `more` says how many others fit too. `option_id` is `oat` when the wish asks for it, and otherwise the product's default or `null`. The page adds a product with that option, or lets the customer choose another.
- **Without a `group`, beans and gear are never chosen**, since somebody in the mood for something wants to eat or drink. The bakery is left out too when the wish has `served`, `strength`, `caffeine` or `milk`.
- **`reason`** is written by code from the product's own values: the words of each field of the wish in the order of Table 7, "with oat milk" for `oat`, and "within" the highest price. They are joined by commas, with a capital first letter. The model's words are never shown.
- **The highest price must stand in the text**, in digits or in words. If it does not, it is not applied, the wish has no `max_cents`, and `marks` holds `price`. The mark is also given when the text names an amount of money and the call has none.
- **When nothing fits, one wish is left out.** Code drops one field alone, in this order: `sweetness`, `strength`, `served`, `group`, `max_cents`. The first that gives products is named in `left_out`, and `products` holds the nearest: by price, the lowest first, for `max_cents`, and in the order of the menu otherwise. Their reasons give the product's own value for it. `caffeine` and `milk` are never left out, since a customer may have a reason not to drink them. If no single field helps, `products` is empty and `left_out` is `null`.
- **The page must not show nearest products as a fit.** With `left_out` it says first that nothing on the menu is all of what was asked for, and names the field that was left out.

**A refusal: `{"refusal", "reason"}`**, with the codes and sentences of `eoa.model.order`. Two codes are new: `unknown_option`, from the menu, and `empty_wish`, for a call of `find_products` without a field: "Please say a little more: hot or iced, mild or strong, sweet or not, or a highest price."

**A word can name two products.** Until now each word of the menu named one. These words now name two: `lantern`, `espresso`, `espressos`, `orchard`, `siesta`, `decaf`, `decafs`, `decaffeinated`, `latte` and `lattes`. #242 reads them so, and takes the first rule that decides:

1. The longest name wins: "decaf latte" is the drink, and "Lantern Dark Roast" the beans.
2. In a follow-up, a word that names exactly one of the products shown means that one. "The first", "the second", "the third" and "the last" name them by their place.
3. A word beside it decides: bag, pack, beans, roast, grind or ground mean the beans; cup, shot, drink, hot, iced or a milk mean the drink.
4. Otherwise nobody can know. The line keeps the product the model gave, has the mark `which`, and names in `others` the products the word may also mean, so the page can offer both. Nothing is chosen silently.

**Table 8, the marks that are new.** The three of ADR 0013, Table 15, stay. `which` and `milk` are marks of a basket line, `price` is a mark of a wish.

| Mark | When | Sentence |
|---|---|---|
| `which` | The text's word names more than one product | Your text may mean another product with this name. Please check it. |
| `milk` | The line's milk is not the one the text names, or the text names none and the line's is not the default | The milk may not be the one you asked for. Please check it. |
| `price` | The highest price does not stand in the text, or the text has one that was not understood | The highest price in your text may not have been understood, so none was used. Please check it. |

The page holds the sentences of all six marks from #241 on. `MARKS` of `eoa.model.order` has the first three until #242 adds its own, and a test holds every sentence there equal to the page's.

**No log line holds** a text, a fact, a wish, an option or a product. The assistant's line is `assistant: user <id> has a basket`, `assistant: user <id> has a choice of products` or `assistant: user <id> was refused, <code>`.

**Until the barista's panel is built** (#244), the page keeps the box of v0.3.0. For a reply with `wish`, #243 shows the names of the products in one sentence beside the box, with what was left out, and puts nothing into the basket. If #242 and #244 stay out of the release, the assistant of v0.3.0 stays, and this part of Sections 5 and 6 is not built.

### 7. The page

- **It follows the maintainer's drawing** of 2026-12-28: a menu of cards with groups to filter by, the basket always in reach, and the barista beside the menu.
- **The steps of an order are the recorded ones only**: order made, paid, receipt sent, or stopped. The drawing's "Being made" and "Ready at the counter" are not built, since nobody makes a drink.
- **"No caffeine" as a filter** shows `no` and `decaf`, as for a wish, and the card says which.
- **The page says of the barista** that an AI answers, that it runs on this computer and can be wrong, and that it never pays.

### 8. Consent, version 3

The options are stored, and version 2 does not name them. The version is `3`. The text is that of version 2, word for word, but for "the products, their quantities and prices", which becomes "the products and the options you choose for them, such as the milk of a drink, their quantities and prices". The code holds it in `eoa.app.consent`, and a test compares it with this block:

```text
This application stores information about you on this computer only. It stores your username; a one-way hash of your password, never the password itself; the version of this text you agreed to and when; and a one-way hash of your login session. For each order you make, paid or not, it stores the products and the options you choose for them, such as the milk of a drink, their quantities and prices, the total, the times and the email address you give for the receipt. For each order you confirm, it also stores whether the fix was on, which failure was chosen, and the records the agent and its services keep of its payment. It stores your settings of the operations page: whether the fix is on, and the failure you chose for your next order. What you type to the assistant is read by a language model on this computer and is sent to no other computer. The application does not store it; the model may keep the last text it read in its memory until the application is stopped. No real payment is made, no real email is sent and no goods are delivered. The receipt's address may be another person's: give only an address you are allowed to use. Other users of this application cannot see your orders; the person who administers this computer can. You can delete your account, and your orders and settings go with it. Deletion is refused while a payment is running or its end is not known, and for one minute after it ends. Do you agree to this storage?
```

**An account of version 2 stores nothing new**, as ADR 0013, Section 7, has it for version 1. Its user can log in, read their orders, ask the barista and delete the account. `POST /api/orders` and `PATCH /api/operations/settings` answer 422 `consent_required`, and the page says what to do: delete the account and register again. This is no longer a rare case: every account of v0.3.0 whose database is kept meets it once.

### 9. How the barista is measured

The bar is set here, before the prompt is written. The texts are written before the prompt is tuned, and no example of the prompt is one of them. Each measurement is one run of the evaluation command on the real model, and its table is committed with the model, the machine and the date.

**Table 9, the bar.**

| Texts | What is counted | At least |
|---|---|---|
| The 30 orders of `experiments/model/orders.json` | Read exactly | 27 |
| The same 30 | Wrong baskets without a mark | None: 0 allowed |
| Its 10 texts that are no order | No line given | 10 |
| `experiments/model/wishes.json`: at least 20 wishes | Understood | 80% |
| The same file: at least 8 follow-ups | Read exactly | 80% |
| All texts of that file | A product that is not on the menu, or lines for a wish | None: 0 allowed |

- **A wish is understood** when `wish` has exactly the fields and values that the file expects. A text that can be read in two ways lists both.
- **An order or a follow-up is read exactly** when the products, options and quantities are the expected ones.
- **A word with two meanings is counted apart.** "espresso x2" was written when the shop sold only the beans. A line with the mark `which` whose `others` hold the expected product counts as exact, and the table says how many there were, so the number without them can be read too.
- **The time of each text is recorded**, and no bar is set for it.
- **If the wishes miss their bar after two rounds on the prompt**, the typed wish is given up: the page offers the values of Table 7 as choices to click, which it sends as `{"wish"}`, and typing stays for orders.

The measured result is added here by #242.

### 10. What is not built

Stock, sizes, extra shots and prices for options; a wish joined to the one before it; a memory of what a customer likes; anything about allergies; a drink's making or its collection; a route to agree to a new consent; an order made by the barista.

### 11. What this replaces in ADR 0013

ADR 0013 is not edited by this record, since tests compare its tables and text with the code. When the maintainer accepts this record, a dated note there points here. Everything else of ADR 0013 stands.

**Table 10, the parts of ADR 0013 that are replaced.**

| Section | What it says | Replaced by | From |
|---|---|---|---|
| 2, Table 2 | The assistant proposes lines or refuses | Sections 5 and 6: or says what is wished for, from which code chooses | #242 |
| 3 | 8 to 12 products, each with an id, a name, a description and a price | Section 1 | #241 |
| 3, Table 3 | Each line is for another product | Section 2: for another product or another option | #241 |
| 4, Table 4 | The columns of `app_order_lines` | Section 3: two more | #241 |
| 5, Tables 5 to 7 | The catalogue, the lines, the assistant's request and replies, and the nine checks | Sections 4 to 6 | #241 and #242 |
| 7 | The version is `2`, and its text | Section 8 | #241 |
| 12, Table 15 | The three marks | Section 6: three more | #242 |

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| The model recommends products in its own words | At 0.3 to 7 tokens a second a sentence takes from seconds to minutes, and it can name a product or a price that does not exist |
| The model picks the products and code writes the reasons | It would have to know every fact and price of the menu, which makes the prompt too long, and a wrong pick would look like a right one |
| A search by the words of the text, without a model | "Not too strong" and "something warm" need more than words, and the course asks for AI in the application |
| The server keeps the conversation | It would store what was typed, which the consent says is not stored |
| A milk is asked for, and an order without one is refused | The page of v0.3.0 would refuse every drink with milk until #243. The order names the milk before it is paid |
| An option as a product of its own ("flat white with oat milk") | Four drinks would become twelve products, in the menu and in the prompt |
| One column with the option's id, and its words from the menu | A later menu would change what an old order says |
| New products with words that name nothing else | "Decaf" and "espresso" are what customers say. Refusing them would be worse than asking |
| A route to agree to the new consent | It is a new way to change an account, for one version, days before the submission. It can be added later |

## Consequences

**Positive**:
- A wish gets products that exist, at their prices, with reasons that are true of them, however badly the model reads.
- Removing a label needs no model, so it is as fast as the page.
- The published experiment is not touched.

**Negative / Trade-offs**:
- An account of v0.3.0 must be deleted and made again before it can order.
- Some plain words now need a check by the customer: "espresso x2" gets a mark that it did not have.
- The barista knows five facts. A wish for something else, as "something fruity", is declined or partly understood, and the labels show it.
- Between #241 and #242 the page sells drinks that the assistant does not know, and it declines them. Between #242 and #243 the old page cannot show the reply to a wish. All are on one sprint branch, and neither state is released.

## Validation

- #241: Tables 1 to 5 and the consent block are what the code does; an order keeps its milk and shows it; a wrong option stores nothing; a database of v0.3.0 is read as before; the assistant's request is unchanged, byte for byte.
- #242: no reply of the model shows a product, a price or a reason that is not of the menu; Table 9 is measured and recorded.
- #243 and #244: every state of Section 6 has a scenario of the page, and the maintainer orders through the barista.
- The smoke matrix gives the verdicts it gave before.
