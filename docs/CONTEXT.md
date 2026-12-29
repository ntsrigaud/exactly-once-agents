# Project Context & Domain Glossary
> Last updated: 2026-12-29

## Project Overview
exactly-once-agents: measuring and fixing duplicate tool effects after crashes in LLM agent runtimes.

## Ubiquitous Language

The terms of the application (ADR 0012) and of its shop (ADR 0013 and ADR 0014). The experiment's terms are defined where they are frozen: ADR 0005 (run, ledger, fault, verdict) and ADR 0007 (key, intent, dedup).

| Term | Definition | Example Usage |
|---|---|---|
| Application | The web application and the model service that milestone M03 adds on top of the experiment's stack (ADR 0012). | "The application runs on Compose only." |
| Experiment | The matrix, the benchmark and what they run on: everything a published result comes from. | "The experiment's stacks keep trust authentication." |
| Barista | The part of the café that reads what a customer types: the live model says what is meant, and code chooses products and fills the basket. Some sentences of the page and the names in the code still say "assistant" (ADR 0014). | "The barista never orders or pays." |
| Request | What a user types to the barista in their own words. It is never stored. | "The request names two products." |
| Wish | What a customer is in the mood for, as facts of the menu and a highest price. The café shows products that fit it and puts none into the basket (ADR 0014). | "The wish was hot, mild and up to $5.00." |
| Proposal | One amount in cents and one recipient, stored to wait for the user's confirmation; it expires. The shop makes one for each order (Order, below). | "The proposal expired before it was confirmed." |
| Refusal | The barista's answer to a request that it cannot use: no lines for the basket and no products, a code and a sentence the user can read. It stores and starts nothing. | "A product the shop does not sell is a refusal." |
| Confirmation | The user's act that turns a proposal into a run. One proposal is confirmed at most once. | "Nothing is charged before the confirmation." |
| Catalogue | The shop's fixed list of products, each with a short id, a name, a description and a price in whole cents. Every price comes from it (ADR 0013). | "The catalogue prices the basket, never the model." |
| Menu | The catalogue as the café shows it: all the products in their four groups, each with its facts and its options (`MENU`; ADR 0014). | "The menu has drinks, pastries, beans and gear." |
| Fact | What the menu states of a product so that code can choose by it: how it is served, its strength, caffeine, milk and sweetness (ADR 0014). | "A product with a fact missing is refused." |
| Option | One way to have a product, such as the milk of a drink. It costs nothing and is a part of what a line is (ADR 0014). | "The same drink with another milk is another line." |
| Basket | The products and quantities a customer has chosen and can still change. It is in the page only and is not stored. | "The barista only fills the basket." |
| Order | A proposal that has lines: products with the option chosen, the quantity, the name and the price at that time, their total and the receipt's address. Its id is the proposal's id, and once confirmed it starts exactly one run. | "One order was confirmed, and its run charged twice." |
| Statement | What the customer's card was charged: one line for each payments ledger row of their orders' runs, each with the order's total. | "The statement shows two lines for one order." |
| Operations page | The page `/operations`, where a user sees their own shop from the operator's side: the fix, the next failure, the timeline of each order, and orders compared with charges. | "The failure for the next order is chosen on the operations page." |
| Run input | The confirmed amount and recipient, the optional fields `amount_cents` and `recipient` of `RunConfig` (ADR 0005, amended 2026-12-26). The matrix's runs have none. | "Every attempt of the run gets the same run input." |
| Recipient | The email address a receipt goes to. It is personal information, and may be another person's. | "The recipient is in the checkpoints in plain text." |
| Live model | The language model served inside the application's stack, reached through `LiveChatModel`. It proposes the lines of a basket, or says what is wished for, before a run and is never called inside one. | "The live model is asked once for each request." |
| Scripted model | `ScriptedChatModel` (ADR 0006): the model of every run. In the experiment it is the control; in the application it replays the run input. | "The worker calls no model but the scripted one." |
| Model service | The container that serves the live model: llama.cpp's server with its weights, image `eoa-llm`. | "The model service is on the internal network alone." |
| Consent version | The version of the consent text a user agreed to, stored with the time in the account's row. | "Registration without the current consent version stores nothing." |
| Personal information | A username, a password's hash, a session, a recipient, and an amount tied to a user (ADR 0012, Section 5). | "No log line holds personal information." |

## Abbreviations & Acronyms
| Abbreviation | Full Form |
|---|---|
| CSRF | Cross-site request forgery: a request another site makes a user's browser send (ADR 0012, Section 3). |
| GGUF | The file format of the model's weights that llama.cpp's server loads. |
