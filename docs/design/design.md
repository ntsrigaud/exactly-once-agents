---
title: "An Online Café Whose Payment Agent Pays Once"
author: "[NAME: TO BE FILLED IN]"
student-id: "[NUMBER: TO BE FILLED IN]"
course: "CSIEM0140 Distributed Systems, National Dong Hwa University"
instructor: "Prof. Shiow-yang Wu"
document: "Analysis and design documentation"
date: "December 2026"
lang: en
---

\sloppy

# Introduction {#sec:introduction}

This document describes the design of an online café in which a software agent makes the payments. A customer orders in plain words from an assistant, checks the basket and pays. The agent then charges the card and sends the receipt. The products are invented, no card is charged and no email leaves the computer: the two services that would do so only write down what they were asked to do.

We built the café to show one problem. An agent asks a payment service to charge a card. The service does so, but the agent crashes before it has recorded the payment. A new agent takes over, finds no trace of a payment and pays again. The customer placed one order and was charged twice. In the café this can be provoked with a click, with our fix switched off or on, and the card statement shows the result.

The project report describes the experiment behind the café: how often such double payments occur, when, and what the fix costs. This document explains how the café is built and why. File names refer to the project's repository, which also holds the full reasons for our decisions and the alternatives we rejected.

We use a few words in a fixed sense. An *agent* is a program that carries out a task in steps and calls other services to do so. A *run* is one execution of the agent, here for one paid order. The *worker* is the process in which the agent runs; it can die, and another worker can continue its run from a *checkpoint*, the saved state of the run. A *ledger* is the list a service keeps of every call it has performed. It is our record of the truth: two rows for one order in the payment ledger are two charges.

# What the Café Has to Do {#sec:requirements}

The first requirement comes from the problem itself. **An order must be charged once**, even if the agent dies in the middle of the payment or the reply of the payment service is lost. This has to hold between services that only share a network, since that is where the problem arises.

A café that only worked would not show what we are interested in. **The problem must therefore be visible.** The user can switch the fix off, choose a failure for the next order, and compare what was ordered with what was charged.

**Customers order in their own words.** Many people do not know what they want, so the assistant should understand a wish as well as an order. A language model can be wrong, however, and an error must not cost money. The customer therefore always sees the basket and its total before paying, and can fill the basket by hand. The café has to work when the model is slow or stopped.

**Each customer has an account of their own.** An order says something about a person, and the receipt needs an email address. The café has to separate its users, ask for consent before it stores anything about them, protect what it stores, and delete it on request.

Two further requirements come from our own situation. The café uses the agent, the services and the fix of the experiment without a second implementation, so that the results of the report describe the program that runs here. And it must run on one ordinary computer with Docker, without a graphics card and without an account at a cloud provider, so that anyone can try it.

We left out stock, delivery, a real payment provider, and an administrator who can see the orders of all users. None of them would add to the question we study, and the last one would weaken the separation between users.

# Architecture {#sec:architecture}

## Six services

The café consists of six services, each in its own container (Figure \ref{fig:architecture}). They speak HTTP with each other and the Postgres protocol with the database. Docker Compose starts them from the file `deploy/compose.app.yaml`.

![The six services and their two networks. An arrow goes from the service that asks to the one that answers. Before a run, `web` also tells the two dark services whether the fix is on; that arrow is left out. \label{fig:architecture}](figures/architecture.svg){width=100%}

| Service | What it does | Why it is a service of its own |
|-----------|---------------------------------|--------------------------------------------|
| `web` | Serves the two pages; keeps accounts, orders and settings | It is the only one that faces the user |
| `llm` | Runs the language model | It is a different program, and by far the slowest and largest |
| `agent-host` | Starts and restarts the workers | A worker must be able to die without taking the web pages with it |
| `payments` | Charges the card: one ledger row for each charge | The problem needs a network between the agent and the effect |
| `email` | Sends the receipt: one ledger row for each email | It is a second effect, which must not be repeated either |
| `postgres` | Stores the accounts, orders, ledgers and checkpoints | The state has to survive the death of a worker |

: The six services. \label{tab:services}

The services `payments`, `email`, `agent-host` and `postgres` are those of the experiment. We added `web` and `llm`.

All six are attached to a network that Docker keeps closed: nothing outside can reach it, and a service that is on it alone cannot reach the outside. Only `web` is attached to a second network, through which its port is published, and that port listens on the address 127.0.0.1. The café can thus be opened from the same computer and from nowhere else.

We also wanted a fault in one container to stay there. Each runs as an ordinary user, with a read-only file system except for one directory in memory, without the special rights of the Linux kernel, and with a limit on its processors, memory and processes.

The containers start from two images. One holds our program, its Python packages and Postgres, and serves five of the services and the experiment alike. The other holds the server of the language model and the model itself. They are separate because the model takes about two gigabytes and changes hardly ever, while our program changes often. The versions of all parts are fixed, and the build stops if the downloaded model does not have the expected checksum. `make up` builds both images and starts the café; `make down` removes it with all its data.

## The agent and its supervisor

The agent is a small program written with LangGraph, a library that describes an agent as a graph of steps. Ours has four: `plan` decides the two calls, `charge` calls the payment service, `notify` calls the email service, and `done` ends the run. After each step, LangGraph saves a checkpoint to the database before the next step begins. This is the safest of its three modes of saving, and it still does not prevent a double payment, because a crash can fall between the payment and the checkpoint.

For each run, `agent-host` starts a *supervisor*, which in turn starts a worker process. When the worker dies, the supervisor starts a new one, at most three times. The new worker continues from the last checkpoint, or from the beginning if there is none. A worker that takes longer than 60 seconds is stopped, and the run ends as failed.

This is the usual way to make an agent survive a crash, and it is also what causes the problem: a step that was performed but not recorded is performed again.

# The Path of an Order {#sec:path}

Figure \ref{fig:path} follows an order from the typed text to the receipt.

![The path of an order. The arrows follow its course in time. The two dark steps have an effect outside the café. \label{fig:path}](figures/order-path.svg){width=100%}

## From the text to the basket

After the login there is one screen, with the assistant, whom we call the barista, and the menu. The customer can type an order, describe a wish, or add products from the menu by hand. If the text is an order, the products go into the basket. If it is a wish, the barista shows up to three products that fit, and the customer decides which to add. Section \ref{sec:barista} explains how the text is understood.

The basket opens as a sheet over the page. The customer can change quantities, the milk of a drink, and remove lines, and the last change can be undone. A line that may not be what was typed is marked, with a request to check it. The basket exists only in the browser until the customer pays. The server needs nothing of it before then, and what is not stored needs no protection.

## One press to pay

The sheet has a field for the email address of the receipt and a button that names the total, such as "Pay \$4.60". Customers should not have to agree twice to the same thing, so one press is enough. Underneath, it is two steps, because the second protects the customer:

1. The page sends the products, the quantities, the milk and the address to the server. It sends no price. The server checks everything again, takes each price from its own menu, and stores the order.
2. The page compares the stored order with what it showed when the button was pressed: products, quantities, prices, total and address. If all are equal, it confirms the order at once. If anything differs, for example because a price has changed or the basket was edited meanwhile, it shows the stored order and asks the customer to press again. It also asks while the outcome of an earlier payment is unknown or has not been seen.

Only a confirmed order is paid, and what is paid is the stored order. The confirmation contains nothing but its number, so nothing sent by the browser can change the amount at this point.

| What | Limit |
|--------------------------------|------------------------------------------|
| Text for the barista | 1 to 500 characters |
| Lines of an order | 1 to 5, each another product or another milk |
| Quantity of a line | 1 to 10 |
| Total of an order | At most \$10,000 |
| Time to confirm an order | 10 minutes |
| Payments at work at the same time | 4, over all users |

: The limits of an order. \label{tab:limits}

The last limit is the number of runs that the agent host accepts. When it is reached, the customer is told to try again, and the order stays as it was.

## One order, one run

The web application stands between the customer and the agent, so it could double a payment too: a customer may press twice, or an answer may be lost on the way. Three rules prevent this.

*An order starts at most one run.* The confirmation checks in one database transaction, under a lock, that the order belongs to the user, has not expired and has not been confirmed, and writes the run in the same transaction. Of two confirmations that arrive together, the second finds the order confirmed and is refused. The database also refuses a second run for the same order.

*A run is sent to the agent host at most once.* If the answer is lost, `web` does not send the run again, because it may have started. It marks the end as unknown and goes on looking for it.

*A run ends on evidence, never after a time limit.* We regard a run as ended when the agent host says so, when its record of events shows it, or when the run certainly never began. That a run has been silent for a long time does not prove that its worker is dead. The price of this rule is given in Section \ref{sec:limits}.

The page follows the same idea. If the confirmation is not answered, it says that the payment may have started, looks for it among the customer's orders, and warns before another payment is made. Confirming the same order again is safe.

## The result, the statement and the operations page

When the run has ended, the sheet says how the payment went. The customer can also open their orders and a card statement with one line for each charge. An order that was charged twice has two lines, and the page says how much was paid instead of the price.

The *operations page* shows the same orders from the side of the shop. Here the user switches the fix on or off and chooses a failure: the agent crashes just after the payment, or the reply of the payment service is lost. A failure applies to the next order only, so that later orders do not fail by surprise. For each order the page lists what happened, step by step with the times, and it compares what was ordered with what was charged. Each user sees and controls only their own orders here as well.

The steps are put together from the ledgers, the notes of the agent and the events of the agent host. Some facts are in no record: nobody writes down that a reply was lost, since the agent that waited for it does not know. The page marks these steps as worked out from the others and gives them no time.

# How a Payment Is Made Once {#sec:once}

The fix has two halves, one in the agent and one in the service, which share a key. The report describes the protocol in full and measures it; here we give the idea.

**The key.** Each call of the agent gets a name that stays the same when the step is executed again and differs for every other step. We compute it from the run, the number and name of the step, its place in the graph, and the position of the call within the step (`src/eoa/effects/key.py`). LangGraph has an identifier of its own for a step, which would have been simpler to use, but we observed that it can change when a run is resumed. A key that changes protects nothing.

**The agent writes down its intention.** Before a call, the worker stores a row with the key and the state `intended`. When the reply arrives, it adds the reply and sets the state to `committed`. A worker that repeats the step finds this row. If the state is `committed`, it uses the stored reply and calls nobody. If the state is `intended`, the outcome of the first call is unknown, so the worker asks the service whether it has performed a call with this key. If it has, that is the result. If not, the worker sends the call again with the same key.

**The service performs each key once.** It takes a lock on the key and looks for it in a table. A known key is answered with the stored reply. For a new key, the service performs the call and stores the reply in one transaction, so that neither can exist without the other. If the same key arrives a second time meanwhile, the second call waits for at most three seconds and is then told that the first is still at work. A known key with other arguments is refused.

**Why we use both halves.** The agent alone can be mistaken: it may ask whether a payment happened, be told no, and pay again while the first request is still on its way. The service closes this gap, because both requests carry the same key. The service alone would be enough to prevent the second charge. The agent's half lets a new worker use a result it already has without asking again, and it leaves a record on the agent's side.

The second call does not always come from a new worker. If only the connection breaks, the same worker tries the step again, at most three times in all. Table \ref{tab:failures} shows what happens after each of the two failures.

| Failure | Fix | Charges | What the agent does |
|------------------------------|-----|---------|------------------------------------------|
| The agent crashes just after the payment | Off | 2 | A new worker finds no record of the payment and pays again |
| The agent crashes just after the payment | On | 1 | A new worker finds the reply in the agent's own notes |
| The payment's reply is lost | Off | 2 | The same worker tries again and pays again |
| The payment's reply is lost | On | 1 | The same worker asks the payment service and finds the payment |

: One order with each failure, without and with the fix. \label{tab:failures}

There is one condition. The service is told before each run whether the fix is on, and it keeps this in memory only. A service that restarts during a run forgets it, and can then perform a repeated call again. Section \ref{sec:limits} returns to this.

# The Barista {#sec:barista}

## What the model does

The barista is based on Qwen2.5-3B-Instruct, a language model with three billion parameters. We chose a model of this size because it runs on the processor of an ordinary laptop. It runs inside the café's closed network, so what a customer types goes to no other company. Its licence allows research and evaluation but no commercial use, which suits a course project and would not suit a real shop.

A small model makes mistakes, and it is slow: each word of its answer takes time. We therefore give it a narrow task. It receives the text and the plain names of the 20 products, and answers with one short call:

- for an order, the products, their quantities and the milk;
- for a wish, a few keywords, such as "hot" or "mild";
- for anything else, a refusal.

It writes no sentence that a customer sees, and it is given no price. In a follow-up such as "the second one, with oat milk", it is also given the names of the products that were just shown. The conversation itself stays in the browser and is not stored on the server.

## What our code does

Everything that must be right is decided by code. The products of the menu have facts: their group, whether they are hot or iced, how strong and how sweet they are, and whether they contain caffeine or milk. For a wish, code looks for the products that have the wanted facts, shows at most three, and writes the reason for each from these facts, such as "Hot, mild, within \$5.00". A reason can therefore never praise a product for something it is not.

Code also reads the text itself (`src/eoa/model/words.py`). We added this after our first tests, in which the model filled in wishes that nobody had expressed. Where the text is clear, it now counts more than the model. The highest price is read from the text alone. If the text refuses milk or caffeine, the model cannot bring it back. When in doubt, we read the text as a refusal, because serving milk to someone who avoids it is worse than offering too little.

The customer sees how a wish was understood as a row of labels, such as "hot" and "no milk", and can remove each of them. Code then chooses again at once, without the model. Milk or caffeine that was once refused stays left out of everything the barista suggests afterwards. Its label remains visible until the customer removes it, so nothing is hidden silently and nothing has to be said twice.

If no product has everything, code gives up one part of the wish, for example the sweetness, and the page says so. Milk and caffeine are never given up in this way.

For an order, code matches each product with the menu, sets the prices, and marks the lines that the text does not clearly support. Some names are ambiguous: "decaf" may be a drink or a bag of beans. Such a line gets a mark too, and the customer can choose the other product.

## Who decides

A text can also be written to mislead a model. The model's answer is therefore only ever a proposal. Which products are bought is the customer's decision, and so are the address, which has a field of its own that the model never sees, and the payment. Every price comes from the menu in our code. The worst that a wrong answer can do is to put a wrong product into the basket, where the customer sees it before paying.

If the barista has no answer after 180 seconds, or is not running, the page says so, and the menu can be used without it. The first question after a start would be the slowest, because the model has to read its instructions first. We let it read them while the café starts.

## Why the model is not part of a run

It would seem natural to let the model drive the agent itself. We decided against it because a crashed run may execute its first step again. A model that is asked twice may answer differently, for example with another amount. Without the fix, this would be a second and different payment. With the fix, the call would be refused, because the key is already used for other arguments.

So the model is asked before the run, and the customer settles the order. Inside the run, the step `plan` uses a *scripted model*, a stand-in that returns the two calls for the stored amount and address, always the same. In the experiment it has a second purpose: if the model never varies, a difference between two runs must come from the crash.

# Data Model {#sec:data}

Everything the café stores is in one Postgres database, except for the events of the agent host, which are a file in its container. The tables fall into two groups: those of the web application, and those that the agent and the two services write during a run.

| Table | One row is | Columns |
|--------------------|--------------------------|------------------------------------------------|
| `app_users` | An account | `user_id`, `username`, `password_hash`, `consent_version`, `consented_at`, `created_at` |
| `app_sessions` | A login | `token_hash`, `user_id`, `created_at`, `expires_at` |
| `app_proposals` | An order, confirmed or not | `proposal_id`, `user_id`, `amount_cents`, `recipient`, `state`, `created_at`, `expires_at` |
| `app_order_lines` | One line of an order | `proposal_id`, `position`, `product_id`, `name`, `price_cents`, `quantity`, `option_id`, `option_name` |
| `app_runs` | The run of a confirmed order | `run_id`, `user_id`, `proposal_id`, `fix`, `fault`, `status`, `restarts`, `started_at`, `ended_at` |
| `app_shop_settings` | A user's choices on the operations page | `user_id`, `fix`, `next_fault` |

: The tables of the web application. \label{tab:app-tables}

A user has any number of sessions and orders, and one row of settings. An order has one or more lines and at most one run. When a row of `app_users` is deleted, the database deletes everything that belongs to it in these tables.

The table of orders is called `app_proposals` because an order is no more than a proposal until it is confirmed. The name, the price and the milk of a product are copied into the line of the order: if the menu changes, an old order still says what the customer bought and paid. The menu itself is part of the code (`src/eoa/shop/catalogue.py`), since nobody changes it while the café is open. Amounts are whole cents, so no rounding error can arise.

| Tables | Written by | What they hold |
|--------------------------|----------------------|------------------------------------------|
| `payments_ledger`, `email_ledger` | The two services | One row for each call performed |
| `payments_dedup`, `email_dedup` | The two services, with the fix on | One row for each key performed, with the stored reply |
| `effect_intents` | The worker, with the fix on | One row for each intended call, with its state and its result |
| `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` | LangGraph, in the worker | The saved state of the run |

: The tables of a run. They are linked to `app_runs` by the number of the run. \label{tab:run-tables}

One might expect a rule in the ledger that forbids a second payment for the same run. We left it out on purpose. The ledger records what was performed, and such a rule would hide the very problem we want to see.

A row of the ledger holds no amount and no address, only a *hash* of the call's arguments: a value computed from them that cannot be turned back. The card statement therefore takes the amount from the order. This is correct because every call of a run sends the same amount.

# Accounts, Consent and Personal Information {#sec:personal}

## Accounts

A customer registers with a user name and a password of 12 to 128 characters. We ask for a long password and make no other rule, because length helps more than prescribed signs. The password itself is never stored. We store a hash made with scrypt, a function that is slow and needs much memory by design, so that trying out many passwords is expensive. Each password is hashed together with random bytes of its own, so equal passwords do not look equal. The newer function Argon2id would have been the stronger choice, but scrypt is part of Python and adds no further package.

A login with an unknown name gets the same answer as one with a wrong password, and takes about as long. After the login, the browser receives a random token in a cookie, and the server keeps only a hash of it. We preferred this to a signed token that the server does not store, because such a token cannot be ended at the logout. A session ends at the logout or after 8 hours.

Another web site could try to make the browser of a logged-in customer send a request to the café. The browser does not attach the cookie to requests that start on another site, the server checks where a request comes from, and a request that changes something must carry a second value that a foreign page cannot read.

An order, a run or a setting is always looked up together with the user of the session. If it belongs to somebody else, the answer is the same as if it did not exist.

## Consent

The first thing a person tells the café is a user name, so consent has to come before the registration. The form shows a short summary of what is stored, and the full text opens below it. The full text names each kind of information, says that a language model on this computer reads what is typed, and says who can see the data and who cannot. The box to agree is not ticked in advance. The server checks the consent before it looks at anything else in the request, and without it nothing is stored or logged.

The account records which version of the text was accepted and when. If the text changes, an older account can still log in, read its orders and delete itself, but it can store no new order. To order again, the customer registers anew and reads the new text.

## What is stored, and how it is deleted

Table \ref{tab:stored} shows where something about a person is kept. An order counts as personal information, since it says what somebody eats and drinks and what they paid.

| Where | What it says about a person | When it is deleted |
|----------------------------|------------------------------------|----------------------------|
| The account and its sessions | User name, hashes of the password and of the session's token, the consent | With the account; a session also at the logout |
| The orders and settings | Products and milk, prices, address of the receipt, choices on the operations page | With the account; an order that was not paid in time also at the customer's next order |
| The ledgers, the stored replies and the intentions | A hash of the amount or the address, which a guess could confirm | With the account |
| The checkpoints | The amount and the address, readable | With the account |
| The memory of `llm` | The text while it is read, and perhaps the last one after that | When the container stops |
| The command line of a worker | The amount and the address | When the worker ends |
| The logs | Nothing: users and runs appear as numbers | |

: Where personal information is kept. \label{tab:stored}

The database keeps its files in the memory of the computer and not on its disk. Removing the café thus removes every account and order. This would not do for a real shop, but for a demonstration we preferred it to leaving addresses unencrypted on somebody's disk.

A customer deletes an account with the password. One transaction removes the rows of all their runs, then the account and all that belongs to it, so a deletion is never left half done. It must not overtake a payment, however: a worker that is still running could write a new row afterwards. We therefore refuse the deletion until every run of the customer has ended at least 60 seconds ago. The minute is for a call that a worker had sent just before it died.

## Further protection

The pages show every value as plain text, so a name or an address that contains program code is displayed and not executed. They load nothing from other sites. The database asks every connection for a password, which is made at random at the start and never printed. The logs contain no password, address, amount, product or typed text. When an unexpected error occurs, we log only its kind, because its message could contain a value.

# What Is Not Guaranteed {#sec:limits}

## The payment

**The fix does not survive a restart of the payment service during a run.** The service then forgets that the fix is on, and the customer may be charged twice. We would close this gap by storing the setting beside the keys. The report discusses it in its section "Limitations".

**The fix prevents a second charge but does not promise the first.** The supervisor gives up after its last attempt, and the order may then be unpaid. The result says so.

**A lost record can block an account.** If `agent-host` stops while a run is at work, its record of events is gone, and nobody can show any more that the run has ended. The customer can then no longer delete the account, and the run keeps one of the four places until the café is removed. We accepted this because the alternative, to assume after some time that the run is dead, could delete an account while its payment is still at work.

**A very late call can escape the deletion.** If a service stands still for longer than the 60 seconds and then completes a call, the row outlives the account. With the fix on, it could even be a second charge, because the key was deleted too.

## Personal information

The café is made for one computer. Whoever administers it can read everything, since nothing is encrypted, neither in the database nor on the connections between the browser and the services. All services that use the database share one user of it, so each could read every table. The second network of `web` would let it open connections to the outside; our program opens none. Deleted rows stay in the memory of the database until their place is used again, and the computer may move memory to its disk.

Login attempts are not limited; only the slow hash holds them back. The registration reveals whether a user name is taken. Email addresses are not verified and a forgotten password cannot be reset, as both would need real email. A cookie is not bound to a port, so another program on the same computer that the customer opens in the browser would receive it, and could act for the customer until the session ends. The model may keep the last text it read, which the deletion of an account does not reach.

## The barista

In our test, the barista read 28 of the 30 orders, two of them only through our code, which steps in when the model fails, and 23 of the 25 wishes correctly. We knew before the test that our code would help with these two orders. We had written the texts ourselves, so others may fare worse; the report gives the details. The marks do not find every mistake either. **The barista should not be relied on for allergies.** The facts of the menu describe invented recipes, and a refusal in unusual words may be missed. In the other direction, the cautious reading sometimes leaves out milk that the customer wanted, who then has to remove the label.

On a slow computer an answer can take many seconds, which is one more reason why the menu works without the barista.

## What we have not shown

We have no formal proof of the fix, only the argument of Section \ref{sec:once}, our tests and the measurements of the report. The automatic tests check the web application together with the real services, the agent and the database, but with a stand-in for the language model. The six containers as a whole are started and tried by hand, because the machines that run our tests cannot start them. We made payments with each of the two failures on a computer with an arm64 processor. On an x86_64 laptop we only started the café and let the barista read two orders.
