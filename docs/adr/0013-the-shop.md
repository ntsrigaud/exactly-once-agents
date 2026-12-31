# 0013: The Shop: Orders for Products Around the Payment Agent, and an Operations Page

**Date**: 2026-12-27
**Status**: Accepted
**Amended**: 2026-12-28 (ticket 5d.4, #210): the sentence of `started` (Table 9); two more cases of `events_incomplete` (Table 10); what the `product` mark covers (Table 2); the final sentences of the five notes and of the three marks (Tables 14 and 15); which time names an order on both pages, and the words of the operations page (Section 12)
**Amended**: 2026-12-29 (ticket 6c.2, #242): the maintainer accepted [ADR 0014](./0014-the-cafe.md), the café, which replaces the parts of this record that its Section 11 lists (Table 10 there). The text below is as it was, since tests compare it with the code; what that table does not name stands
**Amended**: 2026-12-30 (ticket 6d.1, #269): the page's files (Section 5). What the shop's page now looks like and how an order is paid with one press is in ADR 0014, Section 7

## Context

The application of [ADR 0012](./0012-application-accounts-consent-and-live-model.md) takes a typed payment: an amount and an address. It shows a double charge, but nobody pays that way, so a viewer must be told why it matters. The maintainer decided on 2026-12-27 that v0.3.0 waits until the problem and the fix are shown in a realistic use, and chose an online coffee shop with an AI ordering assistant (#212).

This record is written before the shop's code. The tickets that build it are reviewed against it: 5c.1 (#203, the assistant), 5c.3 (#205, the server), 5c.4 (#206, the page), 5d.1 (#207, the operations data), 5d.2 (#208, the operations page) and 5d.5 (#211, the old request removed).

What the code holds today, read at `669ae13`:

- **A run needs an amount and an address, and nothing else of an order.** `RunConfig` has `amount_cents` (1 to 1,000,000) and `recipient` (`src/eoa/services/contract.py`).
- **A proposal is already a draft order.** A row of `app_proposals` can be confirmed for 10 minutes (`LIFETIME_S = 600`), and `app_runs.proposal_id` is unique, so it starts at most one run.
- **The payments ledger holds no amount.** Its columns are `effect_id`, `tool`, `args_hash`, `idempotency_key`, `run_id` and `committed_at`.
- **The runtime and the services know the lost reply, `T3`, already.** `RunConfig.service_variants()` gives it to the payments service. Only the application's own list, `FAULTS = ("none", "T4")`, leaves it out.
- **The database is in memory** and goes with the stack, so new tables need no migration.

## Decision

We build an online coffee shop around the payment agent. The shop is part of the web application: it adds tables, routes and pages there, and it changes nothing in the runtime, the services, the effects, the workload, the harness or the matrix.

### 1. What the shop is, and what it is not

A customer fills a basket from a small catalogue, by typing to an assistant or with Add buttons, checks it, and pays. They then see their orders and a card statement. A second page, `/operations`, shows the same orders as the shop's operator sees them (reworded 2026-12-28).

**Not part of it**: stock, delivery, a real payment provider, a new service, an administrator role. No goods, no card and no email are real.

**Table 1, the use that was chosen and those that were not.**

| Use | Reason |
|---|---|
| Online shop with an ordering assistant | Chosen. A customer charged twice for one order is a problem everybody understands, and the run needs no change |
| Support agent that refunds | Rejected. The shop loses the money and the customer does not complain, so the problem is harder to see. It needs a new effect, and with it a change of a service, its ledger and the matrix |
| Travel or ticket booking | Rejected. It needs a third service that holds an inventory |
| Payment of supplier invoices | Rejected. The hard part would be reading documents, which we expect a model of 3 billion parameters to do badly (not measured) |

The comparison was made from public descriptions of such systems: the checkout specification of Section 9, and the documentation of [Stripe's idempotent requests](https://docs.stripe.com/api/idempotent_requests) and of [LangGraph's interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts). Only the first was read again for this record, and nothing here rests on the other two.

### 2. Who decides what

**Table 2, each decision and who makes it.**

| Decision | Who | How |
|---|---|---|
| Which products, and how many | The customer | They type to the assistant, or use the Add buttons. They can change every quantity and remove every line before the order |
| What a typed text means | The assistant | It proposes basket lines or refuses. It creates no order, and it names no price, no total and no address |
| Whether a proposed line is sure | Code | It compares the lines with the text and marks what the customer should check: a product the text does not name, or names only to refuse it (amended 2026-12-28, Section 12), a quantity that may not be the text's, and a product the text names that has no line. The rules are those of `eoa.model.order` |
| Every price and total | Code | From the catalogue, in whole cents. A price or a total in a request is not read |
| Where the receipt goes | The customer | A field of the checkout. It is never taken from the assistant |
| Whether to pay | The customer | The page shows the order as the server stored it. Nothing is charged before that order is confirmed |
| The amount and address of the run | Code | The stored order's, whatever the confirmation holds |

**One route makes an order**, `POST /api/orders`, from lines, whoever filled them. So a line of the assistant and a line added by hand pass the same checks, and the shop works when the model is slow, busy or off.

**The basket lives in the page only.** The server stores nothing of it. When the assistant proposes a product that is in the basket, the page adds the quantities; it keeps within the limits of Table 3 and says so when it had to.

**The run is as before**: `durability` `sync`, `occurrence` 1, `seed` 0, the order's total and the receipt's address. The agent and its services never see a product, so the receipt names the total alone.

### 3. The catalogue and the limits

The catalogue is code, `eoa.shop.catalogue`: 8 to 12 products, each with a short id, a name, a one-line description and a price in whole cents. It cannot be changed while the application runs.

**Table 3, the limits.**

| What | Limit |
|---|---|
| Lines of an order | 1 to 5, each for another product |
| Quantity of a line | A whole number, 1 to 10 |
| Total of an order | 1 to 1,000,000 cents, the bound of a run |
| Receipt's address | One email address of at most 254 characters, by the rule of a run (`RECIPIENT_PATTERN`) |
| Text typed to the assistant | 1 to 500 characters, not blank |
| Time in which an order can be confirmed | 10 minutes (600 s) from its creation |
| Wait for the assistant | 180 s, the bound of ADR 0012, Section 11 |
| Runs not ended at once, of all users | 4, as before |

**An order is a proposal that has lines.** Its id is the `proposal_id`, its total is `amount_cents` and its receipt's address is `recipient`. It starts at most one run.

### 4. The tables

Two tables are added to the four of ADR 0012, Section 3, and are created with them at the start.

**Table 4, the new tables.**

| Table | Built by | Columns |
|---|---|---|
| `app_order_lines` | #205 | `proposal_id TEXT NOT NULL REFERENCES app_proposals ON DELETE CASCADE`, `position INTEGER NOT NULL`, `product_id TEXT NOT NULL`, `name TEXT NOT NULL`, `price_cents INTEGER NOT NULL`, `quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 10)`, `PRIMARY KEY (proposal_id, position)` |
| `app_shop_settings` | #207 | `user_id BIGINT PRIMARY KEY REFERENCES app_users ON DELETE CASCADE`, `fix TEXT NOT NULL CHECK (fix IN ('both', 'none'))`, `next_fault TEXT NOT NULL CHECK (next_fault IN ('none', 'T3', 'T4'))` |

- **`name` and `price_cents` are copies**, made when the order is made. A later version of the catalogue changes no order. `price_cents` is the price of one.
- **`position`** starts at 1 and is the order of the lines in the request.
- **Order and lines are written in one transaction**, and `app_proposals.amount_cents` is the sum of `price_cents` times `quantity`.
- **Both tables go with the account**, by cascade: the settings from the user's row, the lines from the user's proposals. `RUN_TABLES`, what a deletion removes by run, stays at its eight names.
- **An order that expired unconfirmed is deleted with its lines at its user's next order**, by today's `EXPIRE_PROPOSALS`. That deletion stays a transaction of its own, committed before the one that writes the new order. In one transaction, the new order could wait for the user's row, held by the deletion of the account, while it holds expired orders that this deletion needs.
- **Every value is checked by code before the statement**, so the three `CHECK`s are second guards. A constraint that fails would write the row to Postgres's log (ADR 0012, Section 6).
- **No row of settings means the default**: `fix` `both` and `next_fault` `none`. The first change writes the row, inserted from the user's row as a proposal is, so that an account deleted meanwhile gives no error.

### 5. The routes

The rules of ADR 0012, Section 3, hold for every new route: the `Host` allowlist, the forgery checks, the limit of a body, the reply headers, and errors of the form `{"error": "<code>"}`. Every new route under `/api/` but the catalogue needs a session and answers 401 `unauthenticated` without one. An order that is unknown, another user's, or a proposal without lines is answered 404 `not_found`. Times are ISO 8601 in UTC, and lists are oldest first.

**Table 5, the new routes.**

| Method and path | Built by | Request | Reply | Errors of its own |
|---|---|---|---|---|
| `GET /api/catalogue` | #205 | | 200 `{"products": [product], "max_lines", "max_quantity"}` | |
| `POST /api/assistant` | #205 | `{"text"}` | 200 `{"lines": [basket line]}`, or 200 `{"refusal", "reason"}` | 422 `invalid_text` |
| `POST /api/orders` | #205 | `{"lines": [{"product_id", "quantity"}], "recipient"}` | 201, the order | 422, Table 7 |
| `GET /api/orders` | #205 | | 200 `{"orders": [order]}` | |
| `GET /api/orders/{order_id}` | #205 | | 200, the order with its `ledger` | 404 `not_found` |
| `POST /api/orders/{order_id}/confirm` | #205 | `{"fix", "fault"}` until #207, then nothing is read | 202 `{"run_id"}` | 404 `not_found`; 409 `not_confirmable`; 503 `busy`; until #207 also 422 `invalid_fix`, `invalid_fault` |
| `GET /api/statement` | #205 | | 200 `{"lines": [statement line], "total_cents"}` | |
| `GET /api/operations/settings` | #207 | | 200 `{"fix", "next_fault"}` | |
| `PATCH /api/operations/settings` | #207 | `{"fix"}`, `{"next_fault"}` or both | 200 `{"fix", "next_fault"}` | 422 `invalid_request`, `invalid_fix`, `invalid_fault`, `consent_required` |
| `GET /api/operations/orders/{order_id}/timeline` | #207 | | 200, the timeline (Section 8) | 404 `not_found` |
| `GET /api/operations/comparison` | #207 | | 200, the comparison (Section 8) | |
| `GET /operations` | #208 | | The static page of the operator | |

**Table 6, the objects in the replies.**

| Object | Fields |
|---|---|
| product | `product_id`, `name`, `description`, `price_cents` |
| basket line | `product_id`, `name`, `price_cents`, `quantity`, `line_cents`, `marks`: a list of `product`, `quantity` and `missing`, in this order, empty when there is nothing to check |
| order | `order_id`, `state`, `created_at`, `expires_at`, `total_cents`, `recipient`, `lines` (order lines), `run` (`null`, or a run) |
| order line | `product_id`, `name`, `price_cents`, `quantity`, `line_cents` |
| run | `run_id`, `status`, `started_at`, `ended_at` |
| `ledger` entry | `service`, `effect_id`, `tool`, `committed_at`, as `GET /api/runs/{run_id}` gives it today |
| statement line | `effect_id`, `order_id`, `amount_cents`, `charged_at` |

- **The marks** are the codes of `eoa.model.order`, which holds one fixed sentence for each. `product` and `quantity` are about their own line. `missing` is about the whole basket: the text may name another product that has no line. It belongs to no single line, so every line of the reply carries it, and the reply has no other field for it. The page says it once. The reply carries the codes and no sentence: the page owns the sentence it shows for each code, which is the reason in words of #206 (amended 2026-12-28, Section 12: it is a copy of the sentence of `eoa.model.order`, word for word).
- **`ledger`** is a list of `ledger` entries, and is empty for an order without a run.
- **`state`** is `proposed`, `expired` (not confirmed in time) or `confirmed`. How the payment went is `run.status`: `started`, `interrupted`, `run_complete` or `run_failed`.
- **An order names no fix and no failure**, since the customer's side knows none. The operations routes give them.
- **`POST /api/orders` ignores every other field**, a price or a total among them. It does not read the assistant's marks: the customer has seen the basket. A request sent twice makes two orders, of which one is left to expire, and charges nothing.
- **A confirmation sent twice starts one run**, as for a proposal today. A page that lost the answer reads the order: a `run` that is not `null` has started.
- **The reads of an order and of the operations look up runs that are not ended**, as `GET /api/runs` does (ADR 0012, Section 2, The lookup).
- **The assistant's refusal** has a code and one fixed sentence, both from `eoa.model.order`, which lists them. `model_unavailable`, `model_timeout` and `model_error` mean what they mean today. The model's own words are never shown.

**Table 7, why an order is refused.** All are 422. The checks run in this order, the first that fails is the answer, and nothing is stored.

| # | Code | Checked over | When |
|---|---|---|---|
| 1 | `consent_required` | The account | It agreed to another version of the consent (Section 7) |
| 2 | `invalid_lines` | The whole list | `lines` is not a list of objects that each have a `product_id` of text |
| 3 | `no_lines` | The whole list | The list is empty |
| 4 | `too_many_lines` | The whole list | More than 5 lines |
| 5 | `unknown_product` | Each line in turn | Its `product_id` is not in the catalogue |
| 6 | `repeated_product` | Each line in turn | A line before it names the same product |
| 7 | `quantity_out_of_range` | Each line in turn | Its quantity is missing or is no whole number from 1 to 10; `true` and `1.0` are none |
| 8 | `total_out_of_range` | The whole list | The total is outside 1 to 1,000,000 cents |
| 9 | `invalid_recipient` | The address | It is missing or is not one email address of at most 254 characters |

- **Checks 3 to 8 are `price` of `eoa.shop.catalogue`**, which the assistant's lines pass too. Checks 5 to 7 are made on the first line, then on the second, and so on: a first line with quantity 0 before a second with an unknown product gives `quantity_out_of_range`.
- **A body that is no JSON** is refused with `invalid_request` before these checks, as on every route today. A body that is JSON but no object has no `lines`, so it gives `invalid_lines`.

**The checks of `PATCH /api/operations/settings`** run in this order: `consent_required`; `invalid_request`, for a body that is no object or has neither field; `invalid_fix`, when `fix` is there and is not `both` or `none`; `invalid_fault`, when `next_fault` is there and is not `none`, `T3` or `T4`. The first that fails is the answer and nothing is stored, so one invalid field keeps the other from being stored too. Every other field is ignored.

**The page's files** are `/` (the shop) and `/operations`, with `/app.js` and `/app.css` (what both need). The shop has a script for each of its parts, `/menu.js`, `/barista.js` and `/checkout.js`, with a style sheet of the same name, and `/shop.js`, which holds the account and starts the page; the operations page has `/operations.js` (amended 2026-12-30). They hold nothing of a user, so they need no session: what they show comes from the routes above.

**Expand, then contract.** The new routes stand beside the old ones, the page switches in 5c.4, and 5d.5 removes `POST /api/proposals` and its `confirm`. Until then the two kinds do not mix: the old `confirm` answers 404 for an order, and the order routes answer 404 for a proposal without lines. `GET /api/runs` and `GET /api/runs/{run_id}` stay and give the runs of both.

### 6. The card statement

The statement has one line for each row of `payments_ledger` whose run is of one of the user's orders. An order that was charged twice has two lines.

**The amount of a line is the order's total.** The ledger holds no amount, only a hash of the arguments. Every attempt of a run sends the same amount, the one in its `RunConfig`, so each charge of an order is a charge of its total. The page of the shop says in one sentence when an order was charged more than once.

### 7. Consent, version 2

The shop stores more than version 1 names, so the text is a new version. The version is `2`. The code holds the text once, in `eoa.app.consent`, and a test of #205 compares it with this block:

```text
This application stores information about you on this computer only. It stores your username; a one-way hash of your password, never the password itself; the version of this text you agreed to and when; and a one-way hash of your login session. For each order you make, paid or not, it stores the products, their quantities and prices, the total, the times and the email address you give for the receipt. For each order you confirm, it also stores whether the fix was on, which failure was chosen, and the records the agent and its services keep of its payment. It stores your settings of the operations page: whether the fix is on, and the failure you chose for your next order. What you type to the assistant is read by a language model on this computer and is sent to no other computer. The application does not store it; the model may keep the last text it read in its memory until the application is stopped. No real payment is made, no real email is sent and no goods are delivered. The receipt's address may be another person's: give only an address you are allowed to use. Other users of this application cannot see your orders; the person who administers this computer can. You can delete your account, and your orders and settings go with it. Deletion is refused while a payment is running or its end is not known, and for one minute after it ends. Do you agree to this storage?
```

- **It is asked for as version 1 was**: at registration, before anything is stored (ADR 0012, Section 4). A registration with version `1` is refused with 422 `consent_required`, and the page then asks the user to reload and read the new text.
- **It names the operations settings from Sprint 5c on**, though they are stored only from Sprint 5d. So the text does not change again between the two.
- **A user registered under version 1** normally finds no account: accounts are in memory and go with the stack, and a new version of the application starts a new one. Their login is answered as an unknown username, and they register again and are shown version 2.
- **If only the `web` container was replaced**, a version 1 account is still there. Its user can log in, read what they have, use the assistant, which stores nothing, and delete the account. `POST /api/orders` and `PATCH /api/operations/settings` refuse with 422 `consent_required`, so nothing is stored that version 1 does not name. The page says that the text has changed, and that they can delete the account and register again. There is no route to agree again: it would serve this one case.

### 8. The operations page

**Each user sees and sets only their own shop.** There is no administrator, so the separation of users and the consent hold as they are.

- **The fix stays as set**: `fix` `both` (on) or `none` (off), for every later order of the user.
- **A failure is for the next order only**: `next_fault` `none`, `T4` (the agent crashes just after the payment) or `T3` (the payment's reply is lost). The confirmation reads the settings, starts the run with them and sets `next_fault` to `none` in its one transaction, with the row of the settings locked. A confirmation that is refused changes nothing. So one choice never reaches two orders.
- **A field left out of the `PATCH` stays as it is.** A page that changes the fix therefore cannot bring back a failure that an order has just used. A body with neither field is refused with `invalid_request`.
- **From #207 on the confirmation reads no `fix` and no `fault` from its request.** In Sprint 5c, before the settings exist, it takes `fix` `both` or `none` and `fault` `none` or `T4`, with today's defaults.

**Table 8, the two failures with and without the fix**, under `sync`. The steps are those of Table 9.

| Failure | Fix | What happens, step by step | Charges | Receipts | Restarts |
|---|---|---|---|---|---|
| `T4` | `none` | `started`, `charged`, `crashed`, `restarted`, `charged_again`, `receipt_sent`, `completed` | 2 | 1 | 1 |
| `T4` | `both` | `started`, `charged`, `crashed`, `restarted`, `result_known`, `receipt_sent`, `completed` | 1 | 1 | 1 |
| `T3` | `none` | `started`, `charged`, `reply_lost`, `charged_again`, `receipt_sent`, `completed` | 2 | 1 | 0 |
| `T3` | `both` | `started`, `charged`, `reply_lost`, `payment_found`, `receipt_sent`, `completed` | 1 | 1 | 0 |

- **`T4` with the fix**: the worker had the reply and had marked its intent `committed` before it died. The restarted worker finds that result in the intent log and calls nobody.
- **`T3` with the fix**: the worker has no reply, so its intent is still `intended`. It tries again, asks the payments service for the charge by its key, finds it, and does not pay.
- **`T3` leaves no `crash` and no `restart` event.** The second try is made by the same worker, so its story comes from the ledger, the intent log and the choice recorded for the order (`app_runs.fault`).

**Table 9, the steps of a timeline**, each with its source and its sentence.

| Step | Source | Shown when | `at` | Sentence |
|---|---|---|---|---|
| `started` | `run`: the row of `app_runs` | The order has a run | `started_at` | The order was confirmed and its run was recorded. |
| `charged` | `ledger`: `payments_ledger` | The run has a first row there | `committed_at` | The card was charged. |
| `reply_lost` | `choice`: `app_runs.fault` | The run has ended, its `fault` is `T3` and it has a charge; with `fix` `none`, two charges | `null` | The payment service's answer was lost, as chosen for this order, so the agent did not know that it had paid. |
| `crashed` | `events`: `crash` | Each such event | `ts` | With `point` `T4`: The agent crashed just after the payment. Otherwise: The agent stopped unexpectedly. |
| `restarted` | `events`: `restart` | Each such event | `ts` | The agent was started again. |
| `result_known` | `intent`: `effect_intents` | The run has ended, with one charge and a receipt; the intent of `payments.charge` was committed before a `crash` whose `point` is `T4` and whose `node` is `charge`; and a `restart` follows it | `null` | The agent found the result of the payment in its own record and did not pay again. |
| `payment_found` | `choice`: `app_runs.fault`, beside the intent in `effect_intents` | The run has ended, its `fault` is `T3`, it has one charge and no `crash`, and the intent of `payments.charge` is committed | `null` | The agent asked the payment service, found the earlier payment and did not pay again. |
| `charged_again` | `ledger`: `payments_ledger` | Each further row of the run | `committed_at` | The card was charged again for the same order. |
| `receipt_sent` | `ledger`: `email_ledger` | Each row of the run | `committed_at` | The receipt was sent. |
| `completed` | `events`: `run_complete` | The run ended so | `ts` | The order was completed. |
| `failed` | `events`: `run_failed` | The run ended so | `ts` | The agent gave up on the order. |

- **The reply** is `{"order_id", "status", "fix", "fault", "restarts", "steps", "notes"}`. A step is `{"step", "source", "at", "text"}` and a note is `{"code", "text"}`. For an order without a run, `status`, `fix`, `fault` and `restarts` are `null` and `steps` is empty.
- **The order of the steps** is that of their times, which come from one machine's clock. Steps with one time keep the order of the table. A step without a time stands right after the step it follows: `reply_lost` after `charged`, `payment_found` after `reply_lost`, `result_known` after the first `restarted` that follows its crash.
- **Three steps are concluded, not read**: `reply_lost`, `result_known` and `payment_found`. No record says that a reply was lost, that a stored result was used, or that a charge was read back. They are therefore shown only once the run has ended (`run_complete` or `run_failed`), and their `at` is `null`. In the place of a time, the page says that the step is worked out from the other steps (amended 2026-12-28, Section 12).
  - **`reply_lost`** rests on the choice of `T3`. With the fix off the second charge supports it. With the fix on, one charge and a committed intent look the same whether or not the reply was really lost.
  - **`payment_found`** rests on the same choice. The decorator commits the intent in the same way after a first reply and after a charge it read back, and no column of `effect_intents` tells the two apart. So a committed intent shows that the agent has the result, not how it got it, and its `committed_at` is not given as the time of this step.
  - **`result_known`** rests on the order of the records: the intent was committed before the crash, the agent was started again, and the receipt was sent with no second charge. Without a receipt the restarted agent may have failed before it looked, so the step is left out.
- **The timeline shows no** key, hash, process id, run id or address.

**Table 10, what is shown when a source is missing.** No step is invented: a step whose source is missing is left out, and a note says so, with the sentence of Table 14.

| Note | When | What is shown |
|---|---|---|
| `run_not_ended` | The run is `started` or `interrupted` | The steps so far, without the three that are concluded: `reply_lost`, `result_known` and `payment_found` |
| `events_unavailable` | The agent host does not answer 200 within 5 s, as after it stopped alone | The charges and receipts of the ledgers. `completed` or `failed` comes from `app_runs` (`source` `run`, `at` its `ended_at`, the time the application learned it). No crash and no restart, but `restarts` when the row has it. `reply_lost` as in Table 9, since it needs no event; not `result_known` and not `payment_found`, whose conditions name a crash |
| `events_incomplete` | A line is cut short, is no JSON or has an event that `contract.EVENTS` does not name. Or the run has ended and the lines that can be read show no end, or another end than its row (amended 2026-12-28, Section 12) | The steps of the lines that can be read. Not `payment_found`: a line that cannot be read may be a crash. When the run has ended but its `run_complete` or `run_failed` is not among the lines that can be read, `completed` or `failed` comes from `app_runs`, as for `events_unavailable` |
| `intent_unavailable` | The run has ended, the fix is on and there is a charge, but its intent is not there or is still `intended`, so no record says that the agent had the result | The other steps, and not why there was no second charge: neither `result_known` nor `payment_found` |
| `failure_not_seen` | The run has ended, its events can be read, and the chosen failure left no trace: `T4` without its `crash`, or `T3` with the fix off and one charge. For `T4` it is not given beside `events_incomplete`: the line that cannot be read may be the crash | The steps that did happen |

**The comparison** is `{"orders", "charges", "expected_cents", "charged_cents", "not_ended", "rows"}`. A row is `{"order_id", "started_at", "status", "fix", "fault", "total_cents", "charges", "over_cents", "as_expected"}`, one for each confirmed order.

- **An order is expected to have exactly one charge once its run has ended.** `as_expected` is then `true` or `false`, and `over_cents` is what was charged for the order minus its total: negative for an order that was not charged.
- **A run that is not ended is counted in `not_ended` and in no sum**, and its `as_expected` and `over_cents` are `null`: its charge may still come.
- **`orders`, `charges`, `expected_cents` and `charged_cents`** are sums over the orders whose run has ended.
- **Two orders for the same products are two payments** and no error. Orders are compared with charges by their run, never by their products.

### 9. The services beside the Agentic Commerce Protocol

The Agentic Commerce Protocol describes how an agent buys at a merchant. Section 6 of its [checkout specification](https://github.com/agentic-commerce-protocol/agentic-commerce-protocol/blob/7fdd78df677a94dce04c770644b0fbbb1401272b/rfcs/rfc.agentic_checkout.md) says how a repeated request is answered. It was read on 2026-12-27 at commit `7fdd78df677a94dce04c770644b0fbbb1401272b`; its status is Draft, and its change log lists the present Section 6 as unreleased.

Table 11 compares it with `POST /effects` of the payments and email services when the fix is on (`dedup` `on`; [ADR 0007](./0007-fix-protocol-intent-log-and-server-dedup.md), Section 4). **Nothing beyond this table is claimed.** The services do not conform to the protocol, and the shop's own routes do not implement it: they have no checkout session and take no key.

**Table 11, Section 6 of the specification and the two services.**

| Section | The specification | The services | Agrees |
|---|---|---|---|
| 6.1 | "A POST request **without** an `Idempotency-Key` header **MUST** be rejected", with 400 | 400, after the arguments are validated | The status |
| 6.4 | "Same key, different body": 422 | 422, for other arguments or another run | The status |
| 6.4 | "Same key, original request still in flight": 409 | 409, after a wait of at most 3 s | The status |
| 6.4 | The codes `idempotency_key_required`, `idempotency_conflict` and `idempotency_in_flight`, with `type` `invalid_request` | `missing_key`, `key_reused` and `in_flight`, inside `detail` | No |
| 6.4 | "Servers **SHOULD** include a `Retry-After` header" with the 409 | None is sent | No |
| 6.3 | "server **MUST** return the **original response** with the **same HTTP status code**" | The stored body of the first reply, byte for byte, with 200 | Yes |
| 6.3 | "Servers **MUST NOT** re-execute side effects" on a replay | The stored reply is returned and no row is written | Yes |
| 6.3 | "The replayed response **SHOULD** include the header `Idempotent-Replayed: true`" | None is sent | No |
| 6.8 | The key's record and the operation "**SHOULD** be committed in the **same ACID transaction**" | The ledger row and the stored reply are one transaction | Yes |
| 6.5 | 5xx responses "**MUST NOT** be cached against the idempotency key" | A failed transaction stores nothing, and the next call is performed | Yes |
| 6.2 | Bodies are compared by "semantic JSON equality", whatever the order of the keys | A SHA-256 of the validated arguments with sorted keys is compared. `1.0` for `1` is refused as an argument, where the specification calls the two equal | In part |
| 6.1 | Keys are scoped "to the **authenticated identity + endpoint path**" | Keys are scoped to the service. A caller has no identity | No |
| 6.1 | A key has at most 255 characters | The length is not checked | No |
| 6.6 | Keys are kept "for **at least 24 hours**" | Until the account is deleted or the stack is removed, which can be sooner | No |

### 10. What the course's guide asks

**Table 12, the guide's requirements that the shop touches.**

| Requirement | How the shop keeps it |
|---|---|
| "Must use AI in the application" | The assistant is the application's use of AI: a language model inside the stack turns a typed text into basket lines. It stays in the application whatever ticket 5c.1 measures; a poor result moves it from the head of the page to a help beside the products |
| "user registration and username/password protection" | Unchanged (ADR 0012, Section 3). Every new route that gives or takes anything of a user needs a session |
| "user consent before collecting any personal information" | Version 2 is agreed to at registration, before anything is stored, and an account of another version can store nothing new (Section 7) |
| "protect personal information against accidental or malicious disclosure" | Another user's order is answered as unknown. The new tables go with the account. No log line holds a product, a quantity, a total, an address, a typed text or a username; it names a user by `user_id` and a run by `run_id`. Every value is shown as text. The port stays on the loopback address |

What an order tells about a person is personal information: the products, the quantities, the prices, the total and the receipt's address. What ADR 0012, Section 8, lists as not protected is still not protected.

### 11. What this replaces in ADR 0012

ADR 0012 is not edited by this record: tests compare its tables and text blocks with the code. Its sentences below are replaced once the ticket named has merged. Ticket 5d.5 (#211) then adds a dated amendment to ADR 0012 that says so. Everything else of ADR 0012 stands.

**Table 13, the parts of ADR 0012 that are replaced.**

| Section | What it says | Replaced by | From |
|---|---|---|---|
| 2, step 1 | A typed request becomes a proposal of one amount and one address | Sections 2 and 5: lines become an order | #205; the old way goes with #211 |
| 2, The fix and the fault | Both are chosen at the confirmation, and `fault` is `none` or `T4` | Section 8: the settings, and `T3` | #207 |
| 3, The tables | There are four tables | Section 4: six | #205, #207 |
| 3, The routes | `POST /api/proposals` and its `confirm` | Section 5 | #205; removed by #211 |
| 4 | The version is `1`, and its text | Section 7 | #205 |
| 5, the table | What is stored, and where | Two rows more: `app_order_lines` and `app_shop_settings`, by cascade | #205, #207 |
| 6 | What is never written to a log | Section 10: the products and quantities too | #205 |
| 9 and 10 | What the model is asked, the twelve rules and the fourteen codes | The assistant of `eoa.model.order` (#203). The recorded evaluations stay as records of the earlier application | #211 |
| 11, The warm-up | It sends the payment request's fixed part | It sends the assistant's, under the same bounds | #205 |

### 12. What was built and tried since

Amended 2026-12-28 (ticket 5d.4, #210). Accepting this section, with the places above that name it, is the maintainer's step on the ticket's pull request. It states what #203, #205, #207 and #208 built where the sections above said less or said it otherwise, and what the maintainer's trial of the operations page changed (#234). No table of the database, no route and no field of a reply changes.

- **`started`** (Table 9) said "The order was confirmed and the agent started." The run is recorded before it is sent, and the agent host may never receive it: such a run is `interrupted` (ADR 0012, Section 2). The sentence now says only what the row of `app_runs` proves.
- **`events_incomplete`** (Table 10) is also given for an ended run when every line can be read but none is its end, or when the end they show is not the one of its row. The agent host always writes the end, so such a file is not whole. `completed` or `failed` then comes from `app_runs`.
- **The notes** have the sentences of Table 14. Each is true in every state that gives the note: a run that is not ended may be dead or may never have started, and the row may count a restart that the steps do not show.

**Table 14, the sentence of each note.** They are `NOTES` of `eoa.app.timeline`, and a test compares the two.

| Note | Sentence |
|---|---|
| `run_not_ended` | The end of this order is not known yet. These are the steps known so far, without those that can only be concluded after the end. |
| `events_unavailable` | The agent's own record of its work could not be read. The charges and receipts are those of the services. If the agent stopped or was started again, the steps do not show it. |
| `events_incomplete` | A part of the agent's own record of its work is missing, could not be read or does not fit how the order ended. If that part tells of a crash or a restart, the steps do not show it. |
| `intent_unavailable` | No record says that the agent had the result of the payment, so why it did or did not pay again is not known. |
| `failure_not_seen` | No record shows that the failure chosen for this order happened, so it may not have happened. |

**Table 15, the sentence of each mark.** They are `MARKS` of `eoa.model.order`. The shop's page holds a copy, since the reply carries the codes alone, and a test compares the three.

| Mark | Sentence |
|---|---|
| `product` | Your text does not clearly name this product. Please check it. |
| `quantity` | This quantity may not be the one in your text. Please check it. |
| `missing` | Your text may name another product that is not in the basket. Please check it. |

- **`product`** is also given to a product that the text names only to refuse it, as the filters in "a mug, no filters". Its sentence fits both cases.
- **One time names an order on both pages**: `created_at`, when it was made. The operations page named it by `started_at`, when it was confirmed some seconds later, so two orders of the same products could not be matched between the pages. It reads `created_at` from `GET /api/orders`. When the card was charged, or the order confirmed, is still said beside it, by that name.
- **A step without a time** says "worked out from the other steps", and below the steps the page says why it has no time. It said "concluded", which a reader could take for a doubt.
- **The page says in one sentence how the fix works**, in its two halves (ADR 0007): the agent's own record of each payment, which it looks up before it tries again, and the payment service, which charges for the same payment only once.
- **The part on two orders** advises to order the same products, so that only the fix makes the amounts differ.

## Alternatives Considered

The other uses of the agent are in Table 1. The alternatives inside the shop:

| Alternative | Reason Not Chosen |
|---|---|
| The assistant makes the order itself | A misread text would be one click from a payment, and there would be two ways to make an order to check |
| The assistant reads the receipt's address too | A small model can change an address, and a field needs no model |
| The order's lines go into the run | The runtime, the workload and the matrix would change, for nothing the payment needs |
| A table of orders beside the proposals | Expiry, the one confirmation and the deletion would be written a second time |
| Prices joined from the catalogue when an order is shown | A new version would change what an old order says it cost |
| An amount in the payments ledger, for the statement | It changes a table that ADR 0005 froze, to store what the order already says |
| A failure that stays chosen until it is switched off | The orders after it would fail too, without the user having meant it |
| One operator who sees all shops | It needs a role, and one user's orders would be shown to another |
| A new event for a lost reply, a stored result or a payment read back | It changes the runtime that the matrix measures. The timeline says instead what it concludes and from what |

## Consequences

**Positive**:
- The problem is seen as a customer sees it: one order, two lines on the card statement.
- The published experiment is not touched: same runtime, services, fix and matrix.
- The shop works without the model, and no price or address ever comes from it.
- The deletion of an account covers the new tables without new code.

**Negative / Trade-offs**:
- Whether the model can choose products is not known yet. Ticket 5c.1 measures it first.
- The timeline concludes three of its steps, which are not seen while the order runs, and loses the crash and the restart when the agent host has stopped alone.
- An account of consent version 1 cannot agree again: it is deleted and made anew.
- Between 5c.3 and 5c.4 the old page is shown with the new consent text, which says that a typed text is not stored, while the old request stores the amount and the address it reads from it. Between 5d.1 and 5d.2 the page's choices of fix and failure are not read. Each pair is on one sprint branch, and neither state is released.
- Until 5d.5 two ways to ask for a payment stand side by side, and the model is warmed up for the assistant only.

## Validation

- #203: the assistant's measurement is recorded, with its bar met or the page led by the products.
- #205: Tables 4 to 7 and the consent block are what the code does; a price in a request changes nothing; two confirmations at once start one run; an order charged twice has two statement lines; after an account's deletion no table holds a trace of its orders; and the logs hold nothing of Section 10.
- #207: the four rows of Table 8 come out so on the real services; one choice of a failure reaches one order; each note of Table 10 has its test.
- #206 and #208: the maintainer buys by typing and by hand, and goes through the four cases on the page.
- The smoke matrix gives the verdicts it gave before the shop.
