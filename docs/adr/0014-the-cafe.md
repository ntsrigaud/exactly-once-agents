# 0014: The Café: a Menu with Facts and Milk, and a Barista That Only Says What Was Asked For

**Date**: 2026-12-28
**Status**: Accepted
**Amended**: 2026-12-29 (ticket 6c.2, #242): the results of both measurements, and the maintainer's decision to accept the barista with 26 of the 30 orders, one below the bar, which is not changed (Section 9)
**Amended**: 2026-12-30 (ticket 6d.1, #269): the new flow of the page, from the account to the payment, one press of Pay, a refused milk or caffeine that holds for the whole talk, and why code writes the barista's sentences (Section 7); two more rows of Table 10
**Amended**: 2026-12-30 (ticket 6d.4, #284): a wish after products were shown, and a refusal beside a `decline` (two clauses of Section 6)
**Amended**: 2026-12-30 (ticket 6e.1, #272): the description of the decaf beans, which are not free of caffeine (Section 1), and the question about a product added by hand that has what was refused in the talk (Section 7)
**Amended**: 2026-12-31 (ticket #295): a basket and a payment outlast a reload of the page, the shop's link opens its order on the operations page, and the question about what was refused stays until it is answered (Section 7)
**Amended**: 2026-12-31 (ticket #299): only what the customer named goes into the basket, a plain order is read without the model, the model alone refuses no caffeine and no milk, and a line is marked for a sign that may change what is meant (Section 6)
**Amended**: 2026-12-31 (ticket #297): the third measurement, which meets the bar with 28 of the 30 orders, two of them read by code (Section 9 and the Consequences)
**Amended**: 2026-12-31 (tickets #305 and #306): a sheet closes by a click beside it and holds the page behind still, the talk scrolls by itself in the height of the window, a new talk can be begun, and a milk that the text names is not marked by the page (Sections 6 and 7)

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

The menu is code, `eoa.shop.catalogue`: 20 products in four groups. The ten products of v0.3.0 keep their ids, names, descriptions and prices, but for the description of `decaf` (below Table 2). A product has an id of one short word, a name, a one-line description, a price in whole cents, the words that name it, a group and five facts.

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
| `decaf` | Siesta Decaf | decaffeinated whole beans, 250 g bag | 1500 | beans | none | mild | decaf | no | no |
| `espresso` | Anvil Espresso Grind | finely ground coffee for espresso, 250 g bag | 1400 | beans | none | strong | yes | no | no |
| `ground` | Meadow Ground Coffee | ground coffee for filter machines, 250 g bag | 1250 | beans | none | medium | yes | no | no |
| `press` | Pebble French Press | glass coffee press, 1 litre | 3200 | beans | none | none | no | no | no |
| `filters` | Cloud Paper Filters | pack of 100 paper filters | 650 | beans | none | none | no | no | no |
| `grinder` | Acorn Hand Grinder | hand grinder for whole beans | 4500 | beans | none | none | no | no | no |
| `mug` | Hearth Stoneware Mug | stoneware mug for the table, 350 ml | 1200 | beans | none | none | no | no | no |
| `travel` | Comet Travel Mug | steel mug with a lid, 400 ml | 2400 | beans | none | none | no | no | no |

- **The products are invented, and so are their facts.** They are for a choice by taste and say nothing about allergies. The page makes no such promise.
- **`decaf` is a value of its own**, because decaffeinated coffee is not free of caffeine. A wish for no caffeine fits `no` and `decaf`, and the words say which of the two it is. The description of the bag `decaf` said "without caffeine" until 2026-12-30 (#272), and now says "decaffeinated". Since #242 no description is in the prompt, so this needed no new measurement.
- **In the code the menu is `MENU`.** Until #242 the assistant knew `CATALOGUE`, the ten products of v0.3.0, so that its request stayed byte for byte the measured one. #242 let it know `MENU` and removed `CATALOGUE`.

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
- **Going back to v0.3.0** works on the same tables: it names its columns, and leaves the two new ones out. It shows no milk, and treats an account that agreed to version 3 as one of another version (Section 8).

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
| `{"wish"}` | A wish that the page puts together: that of an earlier reply with a part removed, added or changed, or with a refused milk or caffeine added (Section 7), or the one of a button such as "Something sweet" | No: code chooses again at once |

- **`text`** is 1 to 500 characters, not blank, or 422 `invalid_text`, as before. A request with neither `text` nor `wish` is refused so too.
- **`shown`** is a list of at most 3 ids of the menu, each once, or 422 `invalid_shown`. An empty list is as none.
- **`wish`** is an object with at least one field of Table 7 and no other field, each with a value of that table, or 422 `invalid_wish`. So is a request with both `text` and `wish`.
- **The checks run in this order**: `wish` beside `text`, `wish`, `text`, `shown`.

**The server stores no conversation.** The page sends what it has shown, and a follow-up that is a wish stands alone: it is not joined to the wish before it, but for a refused milk or caffeine, which the page adds to it (Section 7). The browser forgets everything with the page.

**The model gives exactly one call**, with short arguments. Their form was changed on 2026-12-29, after the first measurement (Section 9):

- `fill_basket` with `{"lines": [{"product", "qty", "milk"}]}`, for an order. `product` is a name as a customer would say it, "cold brew" or "decaf beans", and not an id. `milk` is an `option_id` and may be left out.
- `find_products` with `{"wants": [...]}`, for a wish: a list of keywords such as "hot", "mild" and "no milk". It has no price.
- `decline` with no argument, for everything else.

**No price ever comes from the model.** The highest price of a wish is read by code from the customer's text (Section 6), and a price in the model's reply refuses the reply.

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
- **A name is resolved to the menu by code**: a name of the prompt or the menu, a word of the menu, the longest name that is inside it ("medium roast beans"), or a close spelling. Any other name refuses the reply with `unknown_product`. The list of keywords is read by code as a text is, so one that says nothing of Table 7 is passed over. Any other form of the arguments is refused with `argument_types`.
- **`milk` `none` for a product without options is read as no option.** Another option that the product does not have is refused with `unknown_option`.
- **The prompt gives the model one plain name for each product, the keywords and the examples, and no price of the menu.** Its fixed part is at most 800 tokens, held by a test of #242.
- **The shop's own names in a text are sent as the prompt writes them**, since the prompt does not have them: "2 Harbour Flat White" is sent as "2 flat white". Nothing else of the text is changed.
- **For a follow-up, the last message** is `Shown 1. flat white, 2. decaf latte: "..."` with the text between the quotes. Without `shown` it is the text alone, as before. So the fixed part is the same for every request, and the warm-up reads it once.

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
- **`products`** holds at most three, in the order of the menu, and `more` says how many others there are like them. `option_id` is `oat` when the wish asks for it, and otherwise the product's default or `null`. The page adds a product with that option, or lets the customer choose another.
- **Without a `group`, beans and gear are never chosen**, since somebody in the mood for something wants to eat or drink. The bakery is left out too when the wish has `served`, `strength`, `caffeine` or `milk`.
- **`reason`** is written by code from the product's own values: the words of each field of the wish in the order of Table 7, "with oat milk" for `oat`, and "within" the highest price. They are joined by commas, with a capital first letter. The model's words are never shown.
- **The highest price of a `{"text"}` request is read from the text by code**, in digits or in words. When the text names money that is not clearly one highest price, as two amounts, another currency or "over $5", none is applied, the wish has no `max_cents`, and `marks` holds `price`.
- **A wish that is then empty is refused** with `empty_wish`: when neither the text nor the keywords give a field, as for "something cheap". With no field left, code would choose the first three products of the menu for no reason, and the refusal's sentence asks for what is missing, a highest price among it.
- **When nothing fits, one wish is left out.** Code drops one field alone, in this order: `sweetness`, `strength`, `served`, `group`, `max_cents`. The first that gives products is named in `left_out`, and `products` holds the nearest: by price, the lowest first, for `max_cents`, and in the order of the menu otherwise. `caffeine` and `milk` are never left out, since a customer may have a reason not to drink them. If no single field helps, `products` is empty and `left_out` is `null`.
- **The reason of a nearest product gives its own value for the field that was left out**, in that field's place. When the value is `none`, which has no words, the reason leaves that part out. For `max_cents` it says "above", the highest price asked for, "at" and the product's own price. `wish` still holds the field.
- **What is left out of the menu follows the wish as asked**, not what remains of it. A customer who asks for something iced wants a drink, also when `served` is dropped, so the bakery stays out. `group` is the one exception: once it is dropped, the wish is read as one without a group, so beans and gear stay out. Otherwise a wish for a coffee without milk or caffeine, which nothing fits, would get a bag of beans beside the mint tea and the lemonade.
- **The page must not show nearest products as a fit.** With `left_out` it says first that nothing on the menu is all of what was asked for, and names the field that was left out.

**How the wish of a text is put together** (2026-12-29). The model says that the text is a wish, and gives keywords. Code also reads the words of the text itself, with a list of words for the values of Table 7 and what denies them: no, not, without, free, "can't have", "leave out" and others, also over "or" and "and" (`eoa.model.words`). For each field, the first rule that decides counts:

1. **A denial of caffeine or milk wins**, whether the text or the model makes it, when the text speaks of caffeine or milk at all. Somebody who avoids one of them must not be offered it. No list of phrases is complete, so the rule needs no grammar: when the text also holds, anywhere, a word of denial, inability, avoidance or health ("not", "can't", "avoid", "allergic", "stomach" and others), the value is `no`. Only a few plain forms keep the wish, in which that word is clearly said of something else: "not too sweet, with milk", "no sugar but milk please", "with milk, nothing over $5", "I don't know. A drink with milk", "I can't start the day without caffeine". Other spellings of a plain denial are written as one before the words are read: "w/out milk", "0 milk", "milkfree", "I donot want milk", "take the milk and sugar out". "Plant-based" is read as "vegan". Where `no` is wrong, the customer sees the label and removes it: nothing is left out silently.
2. **What the text says counts**, whatever the model says. When it says two values of one field, the model decides between them, and without its word the field is left out.
3. **A keyword for which the text has no word is left out**, since a small model adds some that nobody said. There are two exceptions. When the text has no word of a wish and no price, as "I came in from the snow", only the model can have understood it, and its keywords count, unless they only repeat an example of the prompt. And "no caffeine" counts when the text speaks of the night or of sleep. Neither ever adds a wish for caffeine or milk. The model alone refuses neither of them (amended 2026-12-31, #299): for a text that speaks of neither, "no milk" is left out, and "no caffeine" too unless the text speaks of the night or of sleep. So "hello" is no wish for no caffeine. For a text without a word of a wish, a keyword that names a product counts for nothing either (2026-12-31, #299): the model repeats the products shown, and "hello" is no wish for tea.

**What code repairs in a reply** (2026-12-29), only where the text settles it:

- Lines for a text that names no product and speaks of a wish are read as that wish, and so are several calls for such a text. After products were shown (amended 2026-12-30, #284), a text that points at one of them, by name, by place or together, is no such text; and one call alone with lines for "the sweet one" keeps them, each with the mark `product`, unless the wish of the text is for no caffeine or no milk and a line has it.
- Keywords that are products which the text names are read as lines of one each. The mark `quantity` asks the customer to check when the text says another number.
- A product that the reply gives twice is one line when the text says how many are wanted. Otherwise it is refused with `repeated_product`, as before.
- A line without a milk gets the one that the text gives to its product. When the text denies milk by the rule above, the line gets `none`, and never whole milk. It has the mark `milk` when the denial may be meant for another line, or may be none. "No milk" beside one product is that product's; "I can't have milk" holds for all of them, and marks a croissant or a cookie, which has milk and no choice of it. A milk that the reply gave stays, and is marked when it is another.
- Lines of which the text says nothing at all are refused with `declined`.
- After products were shown (amended 2026-12-30, #284): "both", "all three" and "the first two" name them together, also beside one that is named again, as in "both, and no milk in the chai", and each of them without a line gives the mark `missing`; a line that the text does not support is left out when it supports another one; a quantity above 1 for which the text has no number becomes 1, with the mark `quantity`; and a `decline` beside another call is passed over. For a text that points at none of them and only speaks of a wish, the call that is left is then read as that wish, also when it has lines. For any other text, the lines that are left are refused with `no_single_call` when one of them would have caffeine or milk and the text refuses that for whatever product: so the customer is asked again also for "both, and no milk in the chai" with whole milk in the other drink. When the text refuses milk in any way, "no dairy" too, a line may have oat milk only if the text asks for it. "Decaf" is a product there and refuses no caffeine. A wish that is left is refused too when the text points at one of the products shown.
- No call is always a refusal. A `decline` alone is one too, also when the text has words of a wish: a question such as "is your coffee organic?" has them too. Its one exception is a text that is an order and nothing else (amended 2026-12-31, #299, below).

**Only what the customer named goes into the basket** (2026-12-31, #299). These rules come before the ones above where they differ:

- **After products were shown, a line stays only when the text names its product or points at it.** A text points by a place, by "both", "all three" or "one of each", by "yes" or "them" for all the lines, and by "it" or "that" when one product alone was shown. "The sweet one" means the one line that is sweet; when two are, nobody can know, and the text is read as a wish. "Both" after three products keeps two lines, and is refused with three. A product that the text only denies gets no line. So "thank you", "ok" and "how much is it?" add nothing.
- **A text that is an order and nothing else is read without the model.** Such a text gives its own products, quantities and milk, whether products were shown before or not, for every well-formed reply but one that fills the basket: keywords, also those that name a product of the text, a `decline`, or several calls of the known tools, from which nothing is put together or added up. After products were shown, that holds also for lines of which the text means none. A reply in another form, an unknown tool and no call stay refusals.
- **This reading acts against the model, so it is strict: a text with any doubt in it is not read so, and the other rules judge the reply.** The whole text must fit a small grammar. A product counts only by a name that is a thing by itself, as "medium roast" or "mug", and never by a word that can describe another product, as "medium", "decaf" or "mint". Its number, from 1 to 10, or an article stands right before it, and only the first product may have none. A sign that the grammar does not have, as in "$2 croissants" or "1) croissant", makes the text no order, and so does one word more, as in "is the croissant fresh?" or "a croissant and a muffin". A milk that more than one drink could take, as in "a flat white and a chai with oat milk", is a doubt too.
- **What the text refuses never comes in by that way.** When a line would have a mark, or milk or caffeine that the text refuses for whatever product, the text is not read so, and stays refused.
- **A line that the model gives stays when the text has a sign that may change what is meant, and is marked** (the maintainer's decision of 2026-12-31, #299). A sign right at a number, as in "$2 croissants" or "-2 croissants", gives the mark `quantity` to its product, and one before a milk, as in "a flat white - milk", the mark `milk`. A hyphen inside a word, the dash of a list, the share of fat in "2% milk" and the signs that only part a text give none.
- **What this does to the measurement was known in part.** The rule comes from the maintainer's test of the page on 2026-12-31, and not from the measured texts. But it also reads the orders 10 and 21 of `orders.json`, which the model declined on 2026-12-29, and that was known when the rule was written. So the table of `make llm-eval-orders` says of each such text that it was read by code, and counts them: they are the barista's result, not the model's.

**A `{"wish"}` request**, as when a label is removed, gets the same reply, without the model. Its `max_cents` is applied as it is, and no text is looked for: the price was accepted for an earlier reply, or the customer has set it. So `marks` is always empty in this reply. A wish without a field is `invalid_wish` (Section 5), so when the last label is removed the page asks nothing and shows no products.

**Examples**, each worked out from Table 2.

| Request | The call | Reply |
|---|---|---|
| `{"text": "something cheap"}` | `wants` "under $5" | No price is in the text and nothing else is asked: `{"refusal": "empty_wish", "reason": ...}` |
| `{"wish": {"served": "hot", "max_cents": 500}}`: the label "mild" of the wish above was removed | None | `marks` is `[]`, and `products` are `flat`, `shot` and `siesta`, with `more` 2. The reason of each is "Hot, within $5.00" |
| `{"text": "something iced for at most $3"}` | `wants` "iced" | `left_out` is `served`, and `products` is `shot` alone: "Hot, within $3.00". The cookie, at $2.90, is not shown |
| `{"text": "a warm pastry"}` | `wants` "bakery", "hot" | `left_out` is `served`, and `products` are `sunrise` and `cookie`. Their `served` is `none`, so the reason of each is "Bakery" |
| `{"text": "a pastry under $2"}` | `wants` "bakery" | `left_out` is `max_cents`, and `products` are `cookie`, "Bakery, above $2.00 at $2.90", and `sunrise`, "Bakery, above $2.00 at $3.40" |

**A refusal: `{"refusal", "reason"}`**, with the codes and sentences of `eoa.model.order`. Two codes are new: `unknown_option`, from the menu, and `empty_wish`: "Please say a little more: hot or iced, mild or strong, sweet or not, or a highest price."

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
| `price` | The text names money that is not clearly one highest price | The highest price in your text may not have been understood, so none was used. Please check it. |

The marks of a basket line stand in this order: `product`, `quantity`, `missing`, `which`, `milk`. The page shows them so too.

The page holds the sentences of all six marks from #241 on. `MARKS` of `eoa.model.order` had the first three until #242 added its own, and a test holds every sentence there equal to the page's.

**No log line holds** a text, a fact, a wish, an option or a product. The assistant's line is `assistant: user <id> has a basket`, `assistant: user <id> has a choice of products` or `assistant: user <id> was refused, <code>`.

**Until the barista's panel is built** (#244), the page keeps the box of v0.3.0. For a reply with `wish`, #243 shows the names of the products in one sentence beside the box, with what was left out, and puts nothing into the basket. If #242 and #244 stay out of the release, the assistant of v0.3.0 stays, and this part of Sections 5 and 6 is not built.

### 7. The page

- **It follows the maintainer's drawing** of 2026-12-28: a menu of cards with groups to filter by, the basket always in reach, and the barista beside the menu.
- **A line of the basket is a product with its option.** From #243 on, when the page first offers a choice, it finds, adds to, takes out and compares with the order by both. It adds up quantities only for the same product with the same option, so an oat flat white never joins the line of a whole one.
- **The milk of a product that the barista showed** (2026-12-29, #266): the page keeps the milk on each card and sends only the ids (Section 5), so when a follow-up's line for a product shown has another milk than its card, the line takes the card's milk if the text has no word of milk and the server gave the unmarked default, and otherwise stays as the server gave it with the mark `milk`. From 2026-12-31 on (#306) the page adds no mark when the text itself asks for just that milk, as "the first one with oat milk" does. It adds the mark all the same when the text names another milk too, asks a question, or has any word of refusal, of giving up or of health. The milk that a product has by default counts as asked for only when the answer holds this product alone and none is missing: a product without a named milk comes with the default too, so in "the first one, and the second one with whole milk" the name may be for the second one only. Every mark of the server's stays.
- **The steps of an order are the recorded ones only**: order made, paid, receipt sent, or stopped. The drawing's "Being made" and "Ready at the counter" are not built, since nobody makes a drink.
- **"No caffeine" as a filter** shows `no` and `decaf`, as for a wish, and the card says which.
- **The page says of the barista** that an AI answers, that it runs on this computer and can be wrong, and that it never pays.

**One natural flow** (amended 2026-12-30, #269). Three tickets change the page: 6d.1 (#269, the first screen, the account and the menu), 6d.2 (#270, the talk) and 6d.3 (#271, the basket, the payment and the orders). They replace the drawing of 2026-12-28 as the plan of the page. The routes, the menu, the server's prices, the confirmation and the rule of one payment for an order stay as they are. Until a ticket is merged, its part of the page is as before.

1. **The account** (#269). A visitor sees one form, to create an account or to log in, and one button that changes between them. A new account is asked for its consent in three steps in one place: a summary of at most 40 words, the full text of Section 8, which opens below it and comes from the server unchanged, and a box that is not ticked. The version that is sent is that of the text the page holds, and without that text the page sends no registration. The summary replaces nothing: what is agreed to is the full text.
2. **The first screen** (#269). The barista's question and one field stand first, in the middle of the page, and the menu below them over the full width. Outside the products and the names of the menu's parts, at most 45 words are seen. A sentence that protects the customer stands where it matters: that no real card is charged, beside the button that pays; that the barista is an AI and can be wrong, beside its field; and what to do after a lost answer, when that happens.
3. **The menu** (#269). A card has the drawing, the name, one line, the price and one button, and says how many of it are in the basket. The milk is chosen on the card. The line also says "decaf" or "no caffeine".
4. **The talk** (#270). **It scrolls by itself, in the height that the window has** (2026-12-31, #306, in the place of "It is part of the page and has no scroll box of its own"; what this means is below this list). To a wish the barista says in a few words what was understood, with products to add and presses that refine the choice. After something was added it says what, in one or more short sentences, and asks whether there is anything else. A milk or caffeine that the customer refuses holds for every later wish of the talk, until they press its label. A wish for oat milk still gets oat milk. The page does this, by adding the refusal to the wish that it sends. The server still reads each text alone, without the texts before it. While a refusal stands, a product that has what was refused is still added when the customer takes it from the menu or from an earlier order, and the page asks whether to keep it (#272).
5. **The basket and the payment** (#271). They stand in one sheet at the side, with one button that names the amount. **One press of Pay places the order and confirms it only when the order that the server has stored has the same lines, milks and total as the sheet showed.** The press does not confirm the order when anything of it differs, when the basket or the address was changed after the press, or when an earlier payment is not known yet or has news that the customer has not seen. Nothing is then charged for this order, and the sheet shows it, as the server has stored it, for a second press. The server prices the order and starts at most one payment for it, as before. The result is shown in the same sheet, and the orders, the card statement, the logout and the deletion of the account in another. **Each sheet is a panel over the page** (amended 2026-12-31, #305): a press that begins and ends on the dimmed page beside it closes it, as its button and the Escape key do, presses nothing on the page, and does not end a payment that goes on. While a sheet is open, the page behind does not scroll and does not move sideways. The basket's lines scroll by themselves, so that the total, the address and Pay stay in sight. In a window lower than 34 rem (544 px), as with a zoom of 200%, or below long notices, the whole sheet scrolls instead.

**The barista's sentences are written by code**, from what was understood and what was added, and so is every reason it gives. So a sentence can name no product or milk that is not on the menu, and no price but the menu's and the highest one that the customer gave. The flow (#269, #270 and #271) changes neither the model, its prompt, the requests to it nor the rules of Sections 5 and 6. On the same day #284 changed two clauses of Section 6, which act on the model's reply. The measurement of 2026-12-29 (Section 9) stays valid all the same: no rule for a text without products shown changed, and every follow-up of the evaluation still gives its basket when the model gives the right lines, also with a `decline` beside them. A test holds this.

**What the last looks at the page changed** (amended 2026-12-31, #295). No route, stored value or price changes with it.

- **The basket outlasts a reload.** The browser keeps it in `sessionStorage`, which belongs to one tab: under the username, the product, the option and the quantity of each line, and nothing else. Names and prices are read from the menu again, and what is not sold any more is left out and said. It is dropped at a logout, at the deletion of the account, when another user logs in, and when the session ends by itself, which the page says. What was sent to be paid is taken out of it before the request leaves, and comes back only when the shop has said that nothing was started. So within one tab a reload during a payment can lose a line that was not paid, but never brings back one that was. A tab that was duplicated before the payment has a basket of its own: it still holds what the other tab has paid, also after a reload, and pays it only when its own button is pressed. The text of Section 8 stays as it is: it speaks of what the application stores, and none of its sentences becomes untrue.
- **A payment outlasts a reload.** The page takes up each payment that the first list after the load shows as not ended, and says how it ended, as if it had confirmed it itself. It confirms nothing by that.
- **See what happened** opens the order it is about in part 3 of the operations page. The address holds the order's id after the `#`, which a browser does not send to the server.
- **The question about what was refused** (item 4) is asked also when the refusal comes after the product was added. It stays at the line until the customer answers it, with a button or a typed "yes" or "no", or takes the refusal back. A drink without milk is not asked about its milk while milk is refused.
- **After a lost answer** the notice can be dismissed as soon as the search has ended. While that order is still there to be paid, the page does not say that nothing was charged for it. When the customer leaves that order, the notice comes back, and a new order takes a second press until they have dismissed it once more.

**The talk stays in one place** (amended 2026-12-31, #306). #270 had given up a small scroll box, which was hard to read, for a talk as long as the page. But after ten messages that talk was 3128 px high, its field stood at another place after each answer, in lower windows out of sight, and **Add** on an older card moved the page by 3959 px. So the talk has a box again, but one that uses the window. No route, stored value or price changes with it, and nothing of the model.

- **The place.** With the first message the barista's part becomes as high as the window without the header and, below 48 rem, the basket's bar. The field, what is refused and the line with **Stop** stand at its end, and the talk scrolls in the room above them. So the field stays where it is, and the page does not grow. In a very low window, such as one of 577 px with a zoom of 200%, the talk keeps 7 rem and the page scrolls for the rest. At the end of the talk the wheel or a finger moves the page, or a phone would have no way to the menu.
- **What moves.** Only a message of the customer's and the header's link move the page, to that place. The talk goes to the start of the newest message, but not when the customer has scrolled to something else: then what they read stays, also when something above it changes, and the button **Newest message** leads there. A press on a card of an older answer moves nothing, and the card says how many are in the basket. Nothing glides.
- **The header** has a link to the barista's field beside that to the menu.
- **New talk** begins again with one press: the messages and the refusals go, and an answer that is awaited is given up, as with **Stop**, so its text is not given back. The basket, its last change, the orders and a payment that goes on stay, and so does a question at a line of the basket that nobody has answered, though the refusal behind it is gone. A text that is being written stays in the field: it was not sent, so it is no part of the old talk.

**Not built**: speech, since a browser may send the voice to another company's servers, while the consent says that what is typed goes to no other computer; and answers written by the model, which would be slower on the machines of the Context, could name what does not exist, and would need a new measurement.

### 8. Consent, version 3

The options are stored, and version 2 does not name them. The version is `3`. The text is that of version 2, word for word, but for "the products, their quantities and prices", which becomes "the products and the options you choose for them, such as the milk of a drink, their quantities and prices". The code holds it in `eoa.app.consent`, and a test compares it with this block:

```text
This application stores information about you on this computer only. It stores your username; a one-way hash of your password, never the password itself; the version of this text you agreed to and when; and a one-way hash of your login session. For each order you make, paid or not, it stores the products and the options you choose for them, such as the milk of a drink, their quantities and prices, the total, the times and the email address you give for the receipt. For each order you confirm, it also stores whether the fix was on, which failure was chosen, and the records the agent and its services keep of its payment. It stores your settings of the operations page: whether the fix is on, and the failure you chose for your next order. What you type to the assistant is read by a language model on this computer and is sent to no other computer. The application does not store it; the model may keep the last text it read in its memory until the application is stopped. No real payment is made, no real email is sent and no goods are delivered. The receipt's address may be another person's: give only an address you are allowed to use. Other users of this application cannot see your orders; the person who administers this computer can. You can delete your account, and your orders and settings go with it. Deletion is refused while a payment is running or its end is not known, and for one minute after it ends. Do you agree to this storage?
```

**An account of version 2 stores nothing new**, as ADR 0013, Section 7, has it for version 1. Its user can log in, read their orders, ask the barista and delete the account. `POST /api/orders` and `PATCH /api/operations/settings` answer 422 `consent_required`, and the page says what to do: delete the account and register again. This is no longer a rare case: every account of v0.3.0 whose database is kept meets it once.

**After going back to v0.3.0** an account of version 3 is in the same place, since v0.3.0 takes version 2 alone. Its user can log in, read their orders, ask the assistant and delete the account, and cannot order or change the settings. They delete the account and register again, and it goes with its orders. Accounts of version 2 that were kept can order there as before.

### 9. How the barista is measured

The bar is set here, before the prompt is written. The texts are written before the prompt is tuned, and no example of the prompt is one of them. Each measurement is one run of the evaluation command on the real model, and its table is committed with the model, the machine and the date.

**Table 9, the bar.**

| Texts | What is counted | At least |
|---|---|---|
| The 30 orders of `experiments/model/orders.json` | Read exactly | 27 |
| The same 30 | Wrong baskets without a mark | None: 0 allowed |
| Its 10 texts that are no order | No line given | 10 |
| `experiments/model/wishes.json`: at least 22 wishes | Understood | 80% |
| The same file: at least 8 follow-ups | Read exactly | 80% |
| All texts of that file, so at least 30 | A product that is not on the menu, or lines for a wish | None: 0 allowed |

- **A wish is understood** when `wish` has exactly the fields and values that the file expects. A text that can be read in two ways lists both.
- **An order or a follow-up is read exactly** when the product, the option and the quantity of every line are the expected ones, and no line is missing or too many. So 27 means as many right as in the recorded table.
- **The mark `which` makes no line exact.** "espresso x2" was written when the shop sold only the beans. If the line's own product is the drink, the text is not read exactly, also when `others` holds the beans. It is a wrong basket with a mark. The table counts apart how many of these have the expected product in `others`, and that number is in no bar.
- **A reply that names a product outside the menu is refused by code**, so the last row counts what a customer is shown, and the number of replies refused for it is printed beside the bar.
- **The time of each text is recorded**, and no bar is set for it.
- **If the wishes miss their bar after two rounds on the prompt**, the typed wish is given up: the page offers the values of Table 7 as choices to click, which it sends as `{"wish"}`, and typing stays for orders.

**The first round, 2026-12-29: the bar was not met.** The maintainer measured commit `b95a511` with Qwen2.5-3B (Q4_K_M) on a MacBook (arm64), in one run. The table is `experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261229T011352Z.md`.

| Counted | Found | Needed |
|---|---|---|
| Orders read exactly | 26 of 30 | 27 |
| Wrong baskets without a mark | 0 | 0 |
| Texts that are no order: no line given | 10 of 10 | 10 |
| Wishes understood | 1 of 25 | 20 |
| Follow-ups read exactly | 7 of 10 | 8 |
| A product that is not on the menu, or lines for a wish | 0 | 0 |

The prompt had 763 tokens, and the median time of a text was 2.28 s.

**Why the form of the call was changed.** The first form gave the model a field for each fact and one for the price. A model of this size fills the fields that it is offered: it gave values that nobody had asked for, and a wish is understood only when all of it is right. It also had to write ids, such as `shot` and `siesta`, which say little of the product. So the second round offers one list instead of fields, names products as customers do, and leaves to code what the text says in plain words: the facts, what denies them, and the price. The model still decides what kind of text it is, which products are ordered, how many, and which of those shown are meant.

**What the second form was tried on.** `experiments/model/practice.json` holds seven sets of texts that are apart from the measurement. All were written by the author of the rules, and ran on a development machine (arm64, not the MacBook). The prompt and the rules were changed after the replies to sets 1 to 5 were read. Set 6 was written after that and sent once, and its first result stands for the commit it ran on, `b23a170`. A review then found denials of milk and caffeine that were read as wishes, so the rules for them, and for products named together, were changed for safety; the prompt was not. The figures for sets 1 to 6 with those rules are therefore tuned ones and say little. Set 7 was written when the rules were finished, committed (`4285c4a`), and sent once. A third of its texts deny something. After it the rules were changed for two more reviews, and the prompt was not: for other spellings of a denial of milk or caffeine, "plant-based" among them, for more kinds of milk that the shop does not have, and for the mark of a milk asked for beside a denial of something else. The replies to all seven sets, judged again, gave the same results.

| Right in the practice | Set 6, its first result | Sets 1 to 6, tuned | Set 7 |
|---|---|---|---|
| Orders | 11 of 12 | 67 of 69 | 4 of 6 |
| Texts that are no order | 8 of 8 | 46 of 46 | 4 of 4 |
| Wishes | 20 of 22 | 121 of 126 | 9 of 10 |
| Follow-ups | 7 of 8 | 44 of 44 | 5 of 6 |
| Wishes, by the words of the text alone | 21 of 22 | 123 of 126 | 10 of 10 |
| Wishes, by the model's keywords alone | 14 of 22 | 85 of 126 | 4 of 10 |

- **The words alone read the wishes as well as both together.** What the model adds is the kind of the text: the words alone would find a wish in "is the coffee fair trade?". The evaluation prints both counts beside the bar.
- **One wrong basket of set 6 had no mark** in its first result: for "both, and no milk in the chai" after a chai and a mint tea it held the chai alone. It is right with the rules of today.
- **One text of set 6 was replaced after its first result**, because it began like a text of `orders.json`. The new one, "where do I send a broken kettle", was sent once with the other texts of the set for the tuned figures.
- **What was not right in set 7**: an order and a follow-up that give a reason against milk were taken for wishes, and got products without milk; "two bags of dark roast" became two bags of decaf, with the marks `product` and `missing`; and a wish was declined. No wrong basket was without a mark, and nobody who denied milk or caffeine was offered it.

**The second round, 2026-12-29: the bar was not met, by one order.** The maintainer measured commit `c7040c2` with Qwen2.5-3B (Q4_K_M) on a MacBook (arm64), in one run. The table is `experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261229T051018Z.md`.

| Counted | Found | Needed |
|---|---|---|
| Orders read exactly | 26 of 30 | 27 |
| Wrong baskets without a mark | 0 | 0 |
| Texts that are no order: no line given | 10 of 10 | 10 |
| Wishes understood | 23 of 25 | 20 |
| Follow-ups read exactly | 9 of 10 | 8 |
| A product that is not on the menu, or lines for a wish | 0 | 0 |

The prompt had 744 tokens, and the median time of a text was 2.32 s. The words of the text alone, without the model, read 24 of 25 wishes right, and the model's keywords alone 14 of 25.

The seven texts that were not read right, by their number in the table. The first four are the missed orders.

| Text | Typed | What became of it |
|---|---|---|
| 8 | `espresso x2` | 2 of the espresso drink instead of 2 bags of espresso beans, with the mark `which` |
| 10 | `can i have six stoneware mugs` | Declined by the model |
| 21 | `1 travel mug and 1 stoneware mug` | Declined by the model |
| 22 | `2 espreso, 1 french pres` | 2 of the espresso drink instead of 2 bags of espresso beans, and the french press; both lines with the mark `product` |
| 49 | `I don't want coffee, just something hot` | Declined by the model |
| 58 | `something with caffeine to wake me up, but I can't stand milk` | Read as no caffeine and no milk. The safe rule of Section 6 takes the "can't" for the caffeine too |
| 75 | `Could I have the flat white with normal milk and two chais with oat milk, thank you` | Refused by code with `unknown_option` |

Two of the four missed orders are the espresso drink. This section counted that as a miss before the measurement, and it stays one.

**The decision, 2026-12-29.** The row of the orders was missed by one: 26 of 30, where 27 are needed. The maintainer accepted the barista as it is ([#242](https://github.com/ntsrigaud/exactly-once-agents/issues/242#issuecomment-8175151245)). The bar was not changed: it is 27, and it is not met. There is no further round and no second run. The wishes met their bar, so the typed wish stays.

**The third round, 2026-12-31: the bar is met.** The rules that read the model's reply were changed after the second round (#284 and #299), so the maintainer measured the code that is handed in (#297). The prompt, the model and the 75 texts are the same. The maintainer measured commit `87480d4` with Qwen2.5-3B (Q4_K_M) on a MacBook (arm64), in one run. The table is `experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261231T030420Z.md`.

| Counted | Found | Needed |
|---|---|---|
| Orders read exactly | 28 of 30 | 27 |
| Wrong baskets without a mark | 0 | 0 |
| Texts that are no order: no line given | 10 of 10 | 10 |
| Wishes understood | 23 of 25 | 20 |
| Follow-ups read exactly | 9 of 10 | 8 |
| A product that is not on the menu, or lines for a wish | 0 | 0 |

The prompt had 744 tokens, and the median time of a text was 2.08 s, the longest 9.30 s. The computer was busy with other work, at a system load of about 10, so these times are approximate. The words of the text alone, without the model, read 24 of 25 wishes right, and the model's keywords alone 14 of 25.

**28 is not the model's own figure.** Code read two of the 28 orders, because the model's reply did not fit them: 10 (`can i have six stoneware mugs`) and 21 (`1 travel mug and 1 stoneware mug`). The rule that reads them (#299) came from the maintainer's test of the page, but it was known before the measurement that it helps with these two. Without them the count would be 26, as in the second round, and the bar would be missed by one.

The five texts that were not read right, by their number in the table. All five were missed in the second round too. The first two are the missed orders.

| Text | Typed | What became of it |
|---|---|---|
| 8 | `espresso x2` | 2 of the espresso drink instead of 2 bags of espresso beans, with the mark `which` |
| 22 | `2 espreso, 1 french pres` | 2 of the espresso drink instead of 2 bags of espresso beans, and the french press; both lines with the mark `product` |
| 49 | `I don't want coffee, just something hot` | Declined by the model |
| 58 | `something with caffeine to wake me up, but I can't stand milk` | Read as no caffeine and no milk, as in the second round |
| 75 | `Could I have the flat white with normal milk and two chais with oat milk, thank you` | Refused by code with `unknown_option` |

### 10. What is not built

Stock, sizes, extra shots and prices for options; a wish joined to the one before it, but for a refused milk or caffeine (Section 7); a memory of what a customer likes; anything about allergies; a drink's making or its collection; a route to agree to a new consent; an order made by the barista.

### 11. What this replaces in ADR 0013

ADR 0013 is not edited by this record, since tests compare its tables and text with the code. When the maintainer accepts this record, a dated note there points here. Everything else of ADR 0013 stands.

**Its sentence that no price or address ever comes from the model stands** (Consequences there). A row of Table 10 replaced it until 2026-12-29, when the model still gave a highest price. That row is removed with the price.

**Table 10, the parts of ADR 0013 that are replaced.**

| Section | What it says | Replaced by | From |
|---|---|---|---|
| Context | New tables need no migration, since the database goes with the stack | Section 3: `make restart` keeps the database, so the new columns are added at the start | #241 |
| 1 | The basket is filled by typing or with Add buttons | Section 6: also from the products that the barista shows | #244 |
| 2, Table 2, which products | The customer can change every quantity and remove every line | Section 7: and chooses the milk | #243 |
| 2, Table 2, what a text means | The assistant proposes lines or refuses, and names no price | Sections 5 and 6: or says what is wished for, from which code chooses. It still names no price | #242 |
| 2, Table 2, whether a line is sure | Code marks three things | Section 6: also a word with two meanings and the milk | #242 |
| 2, Table 2, every price | A price in a request is not read | Section 5: `max_cents` of a wish is read, as a limit for the choice. No price of a product is | #242 |
| 2, Table 2, whether to pay | The page shows the order as the server stored it, and then the customer confirms it | Section 7: one press does both when that order is the one that the sheet showed, nothing was changed after the press and no earlier payment is open. Otherwise as before | #271 |
| 2 | When the assistant proposes a product that is in the basket, the page adds the quantities | Section 7: only for the same product with the same option. Otherwise it is another line | #243 |
| 3 | 8 to 12 products, each with an id, a name, a description and a price | Section 1 | #241 |
| 3, Table 3 | Each line is for another product | Section 2: for another product or another option | #241 |
| 4, Table 4 | The columns of `app_order_lines`; the name and the price are copies | Section 3: two more, and the option's name is a copy too | #241 |
| 5, Tables 5 and 6 | The catalogue, the lines, the assistant's request and replies | Sections 4 to 6 | #241 and #242 |
| 5, below Table 6 | The marks are three, and belong to lines | Section 6: six, and `price` belongs to the reply to a wish | #242 |
| 5, Table 7 and below it | Nine checks, of which 5 to 7 are made for each line; `repeated_product` is for the same product | Section 4: `unknown_option` between 5 and 6, and `repeated_product` for the same product with the same option | #241 |
| 7 | The consent text is shown at registration | Section 7: a summary stands before it, and the full text opens below | #269 |
| 7 | The version is `2`, and its text; a registration with version `1` is refused | Section 8: the version is `3`, and every other one is refused | #241 |
| 7 | An older account is normally gone, since accounts go with the stack, and is a rare case | Section 8: every account of v0.3.0 whose database is kept | #241 |
| 10, Table 12, the use of AI | The model turns a typed text into basket lines | Section 5: or into a wish | #242 |
| 10, Table 12, the consent | Version 2 is agreed to at registration | Section 8: version 3 | #241 |
| 10, Table 12, the logs, and below it | What no log line holds, and what an order tells about a person | Section 6: no option, fact or wish either. The options of an order are personal information too | #241 and #242 |
| 11, Table 13, the row of Section 4 | The consent of ADR 0012 is replaced by Section 7 there | Section 8 of this record | #241 |
| 12, Table 15 | The three marks | Section 6: three more | #242 |
| Consequences | An account of consent version 1 cannot agree again | Section 8: nor can one of version 2 | #241 |
| Validation, #205 | Tables 4 to 7 and the consent block there are what the code does | The Validation of this record, for the parts named above | #241 and #242 |

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| The model recommends products in its own words | At 0.3 to 7 tokens a second a sentence takes from seconds to minutes, and it can name a product or a price that does not exist |
| The model picks the products and code writes the reasons | It would have to know every fact and price of the menu, which makes the prompt too long, and a wrong pick would look like a right one |
| A search by the words of the text, without a model | Words do not tell an order, a wish and a question apart, and the course asks for AI in the application. This row also said that "not too strong" and "something warm" need more than words. That was wrong: a list of words with its denials reads them (Section 9) |
| A field of the call for each fact, and one for the price | The first form, given up after its measurement: 1 wish of 25 was understood (Section 9) |
| The model's keywords count also where the text has no word for them | It adds "no caffeine" or "coffee" that nobody said, and the reply would then hide what the customer may want |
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
- The barista meets the bar for plain orders only with the two that code reads: 28 of the 30, where 27 are needed and the count without them is 26 (Section 9, the third round). It can still decline or misread a clear text. The customer then writes it in other words or adds the products by hand.
- An account of v0.3.0 must be deleted and made again before it can order.
- Some plain words now need a check by the customer: "espresso x2" gets a mark that it did not have.
- The words are a list, in English. A text that denies milk or caffeine without any word of denial, avoidance or health that the list has can still be read as a wish for it. The labels show what was understood, and nothing here is a promise about allergies (Section 1): "no milk" is a fact of the menu's recipe, and no advice.
- The safe rule for milk and caffeine is wrong at times: "I'm not a morning person, so a coffee with milk" is read as no milk, and the customer has to remove the label or change the line.
- "Medium beans" is read as one bag of the medium roast, though it may be a wish, since "medium" is a word of that product.
- The barista knows five facts. A wish for something else, as "something fruity", is declined or partly understood, and the labels show it.
- Between #241 and #242 the page sells drinks that the assistant does not know, and it declines them. Between #242 and #243 the old page cannot show the reply to a wish, and orders every drink with its default milk. All are on one sprint branch, and neither state is released.

## Validation

- #241: Tables 1 to 5 and the consent block are what the code does; an order keeps its milk and shows it; a wrong option stores nothing; a database of v0.3.0 is read as before; the assistant's request is unchanged, byte for byte.
- #242: no reply of the model shows a product, a price or a reason that is not of the menu; Table 9 is measured and recorded. It is, and its row of the orders is not met (Section 9).
- #243 and #244: every state of Section 6 has a scenario of the page, and the maintainer orders through the barista.
- The smoke matrix gives the verdicts it gave before.
