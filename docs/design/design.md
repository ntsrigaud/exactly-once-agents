---
title: "An Online Shop Whose Payment Agent Pays Once"
author: "[NAME: TO BE FILLED IN]"
student-id: "[NUMBER: TO BE FILLED IN]"
course: "CSIE52400/CSIE71900/CSIEM0140 Distributed Systems, National Dong Hwa University"
instructor: "Prof. Shiow-yang Wu"
document: "Analysis and design documentation"
date: "December 2026"
lang: en
---

\sloppy

# Introduction {#sec:introduction}

This document describes the application of the term project: an online coffee shop in which a software agent makes the payment. It says what the application must do, how it is built, what it stores about a person, how that is protected, and what is not protected.

The problem behind it is short. An agent asks a payment service to charge a card. The service charges it, and then the agent crashes before it has written down that it paid. A new agent takes over, finds no trace of the payment, and pays again. The customer made one order and is charged twice. The application shows this problem, and the fix for it, in a use that everybody knows.

There are two documents. The project report describes the experiment: how often such double payments happen, when, and what the fix costs. This one describes the application around it, and points to the report where the experiment is meant. Its source is `docs/report/report.md`.

**How to read the references.** The program and its documents are in one repository. A name such as `src/eoa/app/web.py` is a file in it. An *ADR* (architectural decision record) is a numbered document in `docs/adr/` that holds one decision with its reasons. "ADR 0012, Section 5" is a section of the record 0012. The statements below rest on the ADRs, on the code, or on what was recorded of runs and tests, and each section names its sources. A test, `docker/tests/test_design.py`, checks that what is named here exists.

**What will change.** This document describes version 0.3.0. Sections \ref{sec:path} and \ref{sec:ai}, on the path of an order and on the use of AI, belong to that version alone. The other sections describe parts that depend little on what the shop sells. What they list is of version 0.3.0 too: the columns of the tables, the text of the consent, the one measurement of the assistant, and the decision records.

These words are used throughout:

- **Agent**: a program that carries out a task in steps and calls other services to do so.
- **Run**: one execution of the agent, here for one confirmed order.
- **Worker**: the process in which the agent runs. It can die, and another worker can continue its run.
- **Tool service**: a service whose calls have an effect outside the agent. Here there are two, for the payment and for the email.
- **Ledger**: the list a tool service keeps of every call it performed. It is the truth about what happened: two rows for one order are two charges.
- **Checkpoint**: the saved state of a run, from which a new worker continues.
- **Idempotency key**: a name for one intended action. A service that gets the same name twice can tell that it is the same action.

No real card, email or product is involved. The payment service and the email service only write rows in a database.

# Requirements {#sec:requirements}

The course's guide states four requirements. Table \ref{tab:requirements} gives each one the part of the application that meets it. The file `docs/guide-traceability.md` lists the tests that show it.

| | What the guide asks | What the application does | Section |
|--|------------------|------------------------------|-----|
| R1 | A distributed application: several entities coordinate over a network | Six services, each in a container of its own, work together so that, with the fix on, an order is charged once | \ref{sec:architecture}, \ref{sec:once} |
| R2 | The use of AI in the application | A language model reads an order typed in plain words | \ref{sec:ai} |
| R3 | For an application with several users: registration, user name and password | Accounts with a password, and sessions | \ref{sec:accounts} |
| R4 | Consent before personal information is collected, and protection against disclosure | A consent that is asked for first, and rules for storing, showing and deleting | \ref{sec:consent}, \ref{sec:personal} |

: The requirements of the course. \label{tab:requirements}

The project adds five requirements of its own:

1. **An order is charged once**, also when the agent's worker dies in the middle or an answer is lost. This holds with the fix switched on, under the conditions of Section \ref{sec:limits}.
2. **The problem can be seen.** A user can switch the fix off, choose a failure, and see the second charge. A shop that only worked would not show what the project is about (ADR 0013).
3. **The shop works without the language model.** Products can be added by hand, so a slow or stopped model stops no order (ADR 0013, Section 2).
4. **The experiment is not touched.** The application uses the same agent, services and fix as the experiment and changes none of them, so the measured results still describe the program that runs here (ADR 0013).
5. **It runs on one ordinary Linux computer with Docker**, without a graphics card and without an account at a provider (ADR 0012, Sections 1 and 9).

Some things are left out on purpose: stock, delivery, a real payment provider, and an administrator who sees the orders of all users (ADR 0013, Section 1).

# Architecture {#sec:architecture}

## The six services

The application is six services. Each runs in a container, a closed environment with its own files and its own network address. They speak HTTP with each other, and the Postgres protocol with the database. The file `deploy/compose.app.yaml` declares them, and Docker Compose, a tool that starts several containers together, starts them from it. The arrows below go from the one who asks to the one who answers.

```text
                    Browser, on the same computer
                                  |
                                  |  HTTP on 127.0.0.1:8000
 ===== network "edge" ============|=========================================
                                  v
            +--------------------------------------------------+
            | web                                              |
            | the pages, accounts, orders, the operations page |
            +--------------------------------------------------+
 ===== network "stack" ==|===============|====================|=============
              typed text |               | confirmed run      | accounts,
                         v               v                    | orders
            +----------------+   +----------------------+     |
            | llm            |   | agent-host           |     |
            | the language   |   | a supervisor, and a  |     |
            | model          |   | worker for each try  |     |
            +----------------+   +----------------------+     |
                                     |              |         |
                       charge, send  |              | checkpoints,
                                     v              | intents |
            +----------------------------------+    |         |
            | payments           email         |    |         |
            | the two tool services            |    |         |
            +----------------------------------+    |         |
                                     |              |         |
                 ledgers and replies |              |         |
                                     v              v         v
            +--------------------------------------------------+
            | postgres                                         |
            | one database with all the tables                 |
            +--------------------------------------------------+
```

One arrow is left out of the drawing: before a run starts, `web` tells `payments` and `email` whether the fix is on for this run, and `payments` also whether to lose a reply, when that failure was chosen.

| Service | Port | Image | Networks | CPUs, memory | What it does |
|--------------|------|----------|------------|-----------|--------------------------------------------|
| `postgres` | 5432 | `eoa-app` | `stack` | 1.0, 512m | The database, Postgres 17. It holds the accounts, the orders, the ledgers and the state of the agent |
| `payments` | 8001 | `eoa-app` | `stack` | 0.5, 256m | The tool service that charges: one row in its ledger for each charge |
| `email` | 8002 | `eoa-app` | `stack` | 0.5, 256m | The tool service that sends the receipt: one row for each email |
| `agent-host` | 8003 | `eoa-app` | `stack` | 2.0, 1g | Runs the agent: a supervisor for each run, which starts the workers |
| `llm` | 8080 | `eoa-llm` | `stack` | 4.0, 4g | The language model, behind an HTTP interface |
| `web` | 8000 | `eoa-app` | `stack`, `edge` | 1.0, 512m | The pages and everything they ask for: accounts, consent, orders, the operations page |

: The six services, with their limits of processors and memory. \label{tab:services}

**Why these six.** The payment and the email are services of their own because the problem needs a network between the agent and its effect: a call can succeed while its answer is lost. The agent has a host of its own because its workers must be able to die without taking the web pages with them. The model is apart because it is another program with other needs. The four services `postgres`, `payments`, `email` and `agent-host` are those of the experiment (ADR 0012, Section 1).

## Networks and hardening

All six services are on the network `stack`. Docker marks it as internal: a service that is on it alone can neither reach the outside nor be reached from there. Only `web` is also on the second network, `edge`, which exists so that its port can be published. That port is bound to the address 127.0.0.1, so only programs on the same computer reach it (ADR 0012, Section 1).

Every container runs with few rights (`deploy/compose.app.yaml`). The process is an ordinary user, not the administrator. The file system can only be read, except for one directory in memory. All special rights of the Linux kernel are dropped, and the process cannot gain new ones. Processors, memory and the number of processes are limited, as Table \ref{tab:services} shows for the first two. This limits what a fault in one service can do to the others and to the computer.

## Two images

An *image* is the packed file system from which a container starts. The application has two (ADR 0009):

- `eoa-app` holds the program, its Python packages and Postgres, each at a fixed version. Five services start from it, each told by a word at its start what to run (`docker/entrypoint.sh`). The experiment uses the same image.
- `eoa-llm` holds the server of the language model and the model itself. It is built from `docker/llm/`, where the file `docker/llm/pins.env` fixes the version and the checksum of each part. The build stops when the downloaded model has another checksum.

`make up` builds each image whose files have changed, makes a random password for the database, starts the six services and waits until each reports that it is healthy. `make down` removes them with all their data. In version 0.3.0 these commands are named `app-up`, which always builds both images, and `app-down`; the old names still work.

## The agent, its workers and its supervisor

The agent is a small graph of four steps, run by the library LangGraph: `plan`, `charge`, `notify` and `done`. `plan` decides the two calls, `charge` calls the payment service, `notify` calls the email service (`src/eoa/workloads/w1.py`).

The word "decides" needs care. Inside a run no language model is asked. `plan` uses a *scripted model*, a stand-in that returns the two calls for the amount and the address of the confirmed order (ADR 0006). Section \ref{sec:ai} gives the reason.

For each run the agent host starts a *supervisor*, and the supervisor starts a worker process (`src/eoa/runtime/supervisor.py`). When the worker dies, the supervisor starts another one, at most 3 times. The new worker looks for a checkpoint of the run. If there is one, it continues from there. If there is none, it starts from the beginning. A worker that takes longer than 60 s is stopped, and its run ends as failed.

LangGraph can save its checkpoints at three moments. The application uses the mode `sync`: the state after a step is saved before the next step begins (ADR 0012, Section 2). This is the safest of the three, and it still does not prevent a double payment, since a crash can fall between the payment and the saving. The report compares the three modes.

# How a Payment Is Made Once {#sec:once}

This section gives the idea of the fix as far as the application needs it. The report's section "The Fix" describes it in full, its section "Evaluation" gives the measurements, and ADR 0007 is the protocol.

The fix has two halves that share one key.

**The key.** Each call of the agent gets a name that is the same when the same step is executed again, and different for any other step. It is computed from the run, the number of the step, the name of the step, its place in the graph and the position of the call within the step (`src/eoa/effects/key.py`). An identifier of LangGraph's own for a task would be easier to use, but it can change when a run is continued, which was observed and recorded (ADR 0002).

**The agent's half: write the intention first.** Before a call, the worker writes a row with the key and the state `intended`. After the answer it stores the answer in the same row and sets the state to `committed`. A new worker that comes to the same step finds the row:

- When the state is `committed`, it takes the stored answer and calls nobody.
- When the state is `intended`, nobody knows whether the call was performed. The worker asks the service for an effect with this key. If there is one, that is the answer. If there is none, it sends the call again with the same key.

**The service's half: perform a key once.** The service takes a lock on the key and looks for it in a table of the keys it has performed. If the key is there with the same arguments, the service answers with the stored reply and does nothing else. With other arguments it refuses the call. If the key is not there, it writes the row of the ledger and the stored reply in one transaction. A *transaction* is a group of changes to a database that happen all together or not at all. A second call with the same key that arrives meanwhile waits for at most 3 s and is then told that the first is still at work (ADR 0007, Section 4; `src/eoa/services/dedup.py`).

**Why both halves.** The agent's half alone can be wrong: it asks "did this happen?", gets "no", and the first call may still arrive later. The service's half closes that gap, because both calls carry the same key. The service's half alone already prevents the second effect. The agent's half adds a record on the agent's side, so that a stored result is used without a new call (ADR 0007, Sections 3 and 7).

**One condition.** The service must know that the fix is on for the run. It is told before the run and keeps this in memory only, so a service that restarts during a run no longer prevents the second effect. Section \ref{sec:limits} names this limit.

**Who calls again.** After a crash it is the new worker. After a lost answer it is the same worker: the graph lets a step whose connection broke run again, at most three times in all. Any other error ends the worker (`src/eoa/workloads/w1.py`).

In the application the fix is either on, which means both halves (`both`), or off (`none`). The experiment also measures each half alone.

# The Path of an Order in Version 0.3.0 {#sec:path}

This section follows one order from the text a customer types to the charge on the card, as version 0.3.0 has it. ADR 0013 is its design.

## The steps

```text
  Customer (browser)       web                          Other services
  ---------------------    -------------------------    ------------------------
  1 typed text        -->  check its length         --> llm: choose products
                           check and mark the lines <-- products, quantities
  2 basket            <--  lines with their prices
    change, add, remove
  3 order, address    -->  check again, set prices
                           store order and lines    --> postgres
  4 stored order      <--  the order with its total
    confirm           -->  one transaction:
                           order confirmed, run
                           written as "started"     --> postgres
  5                        tell whether the fix is on > payments, email
                           send the run, once       --> agent-host
  6                                                     worker: charge --> payments
                                                        worker: send   --> email
  7 order, statement  <--  read orders and ledgers  <-- postgres
```

1. **The customer types.** For example: "two bags of dark roast please". The page sends the text to `POST /api/assistant`. The service `web` checks its length and asks the model once. What comes back is checked by code, and each line that the code doubts gets a mark. Nothing is stored in the database.
2. **The basket is in the page only.** The customer sees the lines with their prices, changes quantities, removes lines, or adds products by hand with a button. The marked lines carry a sentence that asks to check them.
3. **The order.** The page sends the lines and the address for the receipt to `POST /api/orders`. This is the only way to make an order, whoever filled the basket. The server checks everything again and takes every price from its own catalogue. A price in the request is not read. The order and its lines are stored in one transaction.
4. **The confirmation.** The page shows the order as the server stored it. The customer confirms it with `POST /api/orders/{order_id}/confirm`. Of this request only the order's number counts: the amount and the address are those of the stored order. In one transaction the server checks that the order belongs to this user, is not confirmed yet and has not expired, counts the runs at work, marks the order as confirmed, and writes the run with the state `started`.
5. **The start.** Only after that transaction does `web` start the run. It tells both tool services whether the fix is on, and `payments` whether to lose a reply, sends the run to the agent host, and waits at most 300 s for the answer (`src/eoa/app/starts.py`).
6. **The payment.** A worker charges the total, then sends the receipt. If it dies, the supervisor starts the next one (Section \ref{sec:architecture}).
7. **The result.** The customer sees the order and a card statement with one line for each charge, from `GET /api/statement`. An order that was charged twice has two lines, and the page says so.

## The limits

| What | Limit | Held by |
|--------------------------|--------------------------------|----------------------------------|
| Text for the assistant | 1 to 500 characters | `src/eoa/app/proposals.py` |
| Lines of an order | 1 to 5, each for another product | `src/eoa/shop/catalogue.py` |
| Quantity of a line | 1 to 10 | `src/eoa/shop/catalogue.py` |
| Total of an order | 1 to 1,000,000 cents | `src/eoa/shop/catalogue.py` |
| Address of the receipt | One address, at most 254 characters | `src/eoa/services/contract.py` |
| Time to confirm an order | 600 s after the order was made | `src/eoa/app/proposals.py` |
| Runs that have not ended | 4, over all users | `src/eoa/app/store.py` |

: The limits of an order (ADR 0013, Section 3). \label{tab:limits}

An order that is refused gets one code that names the first check that failed, and nothing is stored (ADR 0013, Section 5). When four runs are at work, a confirmation is answered with "busy" and the order stays as it was, to be confirmed again.

## One confirmation, one run

The web application is itself a place where a payment could be doubled. Three rules prevent it (ADR 0012, Section 2):

- **An order starts at most one run.** Two confirmations at the same moment wait for one lock in the database. The second one finds the order confirmed and is refused. The table of runs also accepts an order only once.
- **A run is sent at most once.** When the answer to the sending is lost, `web` does not send again, because the run may have started. It marks the run as `interrupted`, which means "the end is not known".
- **A run ends on evidence, never on a timer.** Its end is recorded only when the agent host reported it, when the agent host's own record of events shows it, or when the run certainly never began. Otherwise it stays open (`src/eoa/app/runs.py`).

The last rule has a price, which Section \ref{sec:limits} names: a run whose end can never be shown stays open for as long as the application runs.

## The operations page

The page at `GET /operations` shows the same orders as the operator of the shop would see them. Each user sees and sets only their own. It offers three things (ADR 0013, Section 8):

- **The settings.** The fix can be switched on or off for all later orders. A failure can be chosen for the next order only: the agent crashes just after the payment, or the answer to the payment is lost.
- **The timeline.** For each order it lists the steps with their times: charged, crashed, started again, charged again, receipt sent. They are put together from the ledgers, from the agent's intentions and from the events of the agent host (`src/eoa/app/timeline.py`).
- **The comparison.** It counts orders and charges and shows how much was charged too much.

Three steps of the timeline are concluded and not read, because no record says them: that an answer was lost, that a stored result was used, and that an earlier payment was found. The page says of each that it is worked out from the other steps.

Table \ref{tab:failures} is one recorded trial of version 0.3.0 with the real model: one order of \$64.50, made four times on one arm64 computer. The four orders cost \$258.00 together, and \$387.00 was charged. The trial ran the program of commit `44287e6`, and its page is `docs/app/recorded-run.md` as commit `ff01f91` of the repository holds it. The page there now is of the version after it, which repeated the same order with the same charges and sums.

| Failure | Fix | Charges | Receipts | What the agent did after the failure |
|------------------------------|-----|---------|----------|--------------------------------------|
| The agent crashes just after the payment | Off | 2 | 1 | The new worker found no record of the payment and paid again |
| The agent crashes just after the payment | On | 1 | 1 | The new worker found the result in the agent's own record |
| The payment's reply is lost | Off | 2 | 1 | The same worker tried again and paid again |
| The payment's reply is lost | On | 1 | 1 | The worker asked the payment service and found the first payment |

: One order with each failure, without and with the fix. \label{tab:failures}

The last row is weaker evidence than the others. With the fix on, the records look the same whether or not the answer was really lost, so what happened there is known from the failure that was chosen. How often each failure doubles a payment is measured in the report's section "Evaluation", not here.

# The Use of AI in Version 0.3.0 {#sec:ai}

This section describes the assistant of the shop as version 0.3.0 has it. The design is in ADR 0013, Section 2, and the choice of the model in ADR 0012, Section 9.

## What the model does

The assistant turns a typed order into lines of the basket. The model is Qwen2.5-3B-Instruct, a language model with three billion parameters. It is stored in a reduced precision (Q4_K_M), so that it fits in the memory of an ordinary computer: its file has 2,104,932,768 bytes. The program llama.cpp runs it on the processor, without a graphics card. Its licence allows non-commercial use only, which it defines as "for research or evaluation purposes only". The build downloads the model from its publisher, and the project does not pass it on (`docs/testing.md`).

The model runs inside the application's own network. What a customer types therefore goes to no other company and to no other computer.

The model gets the shop's 10 products, each with its name and a short description, and the typed text. It must answer by calling one of two functions (`src/eoa/model/order.py`):

- `fill_basket`, with the products and their quantities, or
- `decline`, for a text that is no order.

It is asked once, at temperature 0, which makes it choose the most likely words instead of varying them. It is given no price and is asked for none. It is not asked for the address either, which has a field of its own on the page.

## What the model may not decide

A language model can be wrong, and a text can be written to mislead it. So its answer is a proposal, and code and the customer decide:

| Decision | Who makes it |
|------------------------------|--------------------------------------------------------------|
| Which products, and how many | The customer. The assistant only fills in a proposal, which can be changed |
| Whether a proposed line needs a second look | Code. It compares the line with the typed text and marks it |
| Every price and the total | Code, from the catalogue |
| Where the receipt goes | The customer, in a field of the page |
| Whether to pay | The customer, who confirms the order as it was stored |
| What the agent charges | The confirmed order, whatever any model says |

: Who decides what (ADR 0013, Section 2). \label{tab:decides}

**Checks.** An answer that is no single call of a known function, names an unknown product or has a quantity out of range is refused. The customer then sees a fixed sentence of the program, never the words of the model.

**Marks.** A line is marked when the text does not clearly name the product, when the quantity may be another one, or when the text may name a product that has no line. The marks have known blind spots, which `src/eoa/model/order.py` lists. For example, when the text asks for one product the shop sells and one it does not, and the model silently leaves out the second, no mark appears.

**When the model is slow or gone.** The assistant gives up after 180 s, and the page offers to add the products by hand. At the start of the application a fixed text is sent to the model, so that the first customer does not wait for it to read its instructions. The application waits for this warm-up, at most 150 s, before it reports that it is ready (ADR 0012, Section 11; `src/eoa/model/live.py`).

## Why no model is asked during a run

It would be natural to let the model drive the agent itself. The application does not, for a reason that lies in the subject of the project. A run that crashed can execute its first step again. A language model that is asked again may decide something else, for example another amount. Without the fix, this would be a second and different payment. With the fix, the agent would refuse to send the call, because its own record holds other arguments for the same key (ADR 0007, Section 2). So the model is asked before the run, the customer confirms, and the run repeats the confirmed decision exactly (ADR 0012, Section 2).

The experiment uses the scripted model for a second reason: as a control. When the model's decision never varies, a difference between two runs comes from the crash and not from the model (ADR 0006). The report explains this in its section on the harness.

## How well it reads

The assistant was measured once, with the 40 texts of `experiments/model/orders.json`, on one arm64 laptop. The bar was set before: at least 24 of the 30 orders exactly right, at most 1 wrong basket without a mark, and at least 9 of the 10 other texts refused. The record is this file:

```text
experiments/model/results/orders-qwen2.5-3b-instruct-q4_k_m-arm64-20261227T152805Z.md
```

- It read 27 of the 30 orders exactly, declined 3, and gave no wrong basket.
- It refused all 10 texts that are no order.
- The median time was 1.59 s, and the longest 8.95 s, for the first text.

This is one run over a small set of texts, and it proves no rate for other texts. The 40 texts were not run on an x86_64 computer. There, on one older laptop, the assistant read six orders of six correctly and took between 8.4 and 94.5 s for each (`docs/testing.md`).

# Data Model {#sec:data}

The accounts, the orders and the records of the payments are in one Postgres database. The agent host's own record of events is a file in its container. The database has fourteen tables that hold something of a user or of a run: six of the web application, and eight that the services and the agent write.

## The tables of the application

| Table | One row is | Columns |
|--------------------|--------------------------|------------------------------------------------|
| `app_users` | An account | `user_id`, `username`, `password_hash`, `consent_version`, `consented_at`, `created_at` |
| `app_sessions` | A login | `token_hash`, `user_id`, `created_at`, `expires_at` |
| `app_proposals` | An order, confirmed or not | `proposal_id`, `user_id`, `amount_cents`, `recipient`, `state`, `created_at`, `expires_at` |
| `app_order_lines` | One line of an order | `proposal_id`, `position`, `product_id`, `name`, `price_cents`, `quantity` |
| `app_runs` | The run of a confirmed order | `run_id`, `user_id`, `proposal_id`, `fix`, `fault`, `status`, `restarts`, `started_at`, `ended_at` |
| `app_shop_settings` | A user's choices on the operations page | `user_id`, `fix`, `next_fault` |

: The tables of the web application (`src/eoa/app/postgres.py`). \label{tab:app-tables}

They hang together as follows. "1 to n" means that one row on the left can have many on the right.

```text
  app_users --1 to n--> app_sessions
            --1 to 1--> app_shop_settings
            --1 to n--> app_proposals --1 to n--> app_order_lines
                                      --1 to 1--> app_runs --run_id--> the eight
                                                                       tables below
```

Some choices need a word:

- **An order is a proposal that has lines.** The table of proposals existed before the shop. Reusing it kept the rules on expiry, on one confirmation and on deletion in one place (ADR 0013, Section 3).
- **The name and the price of a product are copied into the line.** A later change of the catalogue changes no old order. The catalogue itself is code (`src/eoa/shop/catalogue.py`) and no table (ADR 0013, Section 4).
- **Amounts are whole cents**, so no rounding can creep in.
- **Deleting a user's row deletes the rest.** The database removes the sessions, orders, lines, runs and settings of a user together with the row in `app_users`.

## The tables of a run

| Tables | Written by | What they hold |
|--------------------------|----------------------|------------------------------------------|
| `payments_ledger`, `email_ledger` | The tool services | One row for each call performed: a number, the tool, a hash of the arguments, the key, the run, the time |
| `payments_dedup`, `email_dedup` | The tool services, with the fix on | One row for each key performed, with the stored reply |
| `effect_intents` | The worker, with the fix on | One row for each intended call, with its state and its result |
| `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` | LangGraph, in the worker | The saved state of the run after each step |

: The tables that hold something of a run. \label{tab:run-tables}

A *hash* is a fixed-length value computed from data. The same data gives the same hash, and the data cannot be computed back from it, only guessed and compared.

**The ledger has no rule against duplicates, on purpose.** It records what was performed, so that a double payment is visible. A rule that forbids a second row would hide the problem that the project measures (ADR 0005, Section 1; ADR 0007, Section 4). The ledger also has no amount. The card statement shows the total of the order for each charge, which is right because every call of a run sends the same amount (ADR 0013, Section 6).

LangGraph also creates `checkpoint_migrations`, where it notes the version of its own tables. It holds nothing of a run (ADR 0002).

# Accounts and Passwords {#sec:accounts}

The application has many users, so it has registration and a login with a user name and a password. The design is ADR 0012, Section 3.

**Names and passwords.** A user name has 3 to 32 characters: small letters, digits, hyphens and underscores, beginning with a letter or a digit. A password has 12 to 128 characters and no other rule.

**How a password is stored.** It never is. The application stores a hash made with scrypt, a function that is slow and needs much memory on purpose, so that guessing many passwords is expensive (`src/eoa/app/passwords.py`):

- The parameters are `n` = 32768, `r` = 8, `p` = 1. They are stored beside each hash, so they can be raised later.
- Each password gets a new salt of 16 random bytes. A *salt* is added to the password before hashing, so two users with the same password have different hashes.
- At most 4 hashes are computed at a time, which bounds the memory that many logins at once can take.

**The login does not tell which part was wrong.** An unknown user name and a wrong password get the same answer, and one hash is computed in both cases, so that the time gives no clear hint either.

**The session.** After a login the browser gets a token of 256 random bits in a cookie, `eoa_session`. The server stores only a hash of the token, so a copy of the table opens no session. Scripts in the page cannot read the cookie, and the browser does not send it with requests that another site starts. A session ends after 8 hours, however much it is used, or at the logout, which deletes it on the server (`src/eoa/app/sessions.py`).

**Requests from other web sites.** A page on another site could try to make the browser send a request in the user's name. Every request that changes something must therefore pass two checks (`src/eoa/app/guard.py`): its body is declared as JSON, and its origin, when the browser names one, is this application. A request that carries a session must pass a third: it has the header `X-EOA-CSRF` with a value that a page of another site cannot read. A registration, or a login without a session, needs no such header. Every request, except the health check, must also name the application's own address as its host.

**Each user sees only their own.** Every request for an order or a run is looked up together with the user of the session. Another user's order is answered as if it did not exist, so the answer does not even tell that there is one (`src/eoa/app/web.py`). There is no administrator account in the application.

# Consent {#sec:consent}

The guide asks for consent before any personal information is collected. The first information a user gives is the user name, at registration, so the consent stands there (ADR 0012, Section 4).

- **It comes first.** The page shows the text above the form, with a box that is not ticked in advance. The registration carries the version of the text that was agreed to. The server checks it before it looks at the name: without the right version it stores and logs nothing.
- **It is recorded.** The version and the time are stored with the account. Both columns must have a value, so no account can exist without its consent.
- **It is specific.** The text names each kind of information that is stored, says that the typed text is read by a model on this computer and may stay in its memory, says who can see the data and who cannot, and says when a deletion is refused. It asks users to give only an address they are allowed to use, since the address of a receipt may be another person's.
- **It has a version.** The text of version 0.3.0 is version `2`, which was written for the shop because the shop stores more than the application before it (ADR 0013, Section 7). An account that agreed to another version can log in, read its data and delete itself, but it can store no new order and no new setting.

The text is in the code once, in `src/eoa/app/consent.py`, and a test compares it with the ADR word for word. Anyone can read it without an account, with `GET /api/consent`.

# Personal Information {#sec:personal}

Personal information here means the user name, the hash of the password, the session, the address of a receipt, and what a person ordered and paid.

## What is stored, and how it is deleted

| Where | What it holds of a person | How it goes |
|----------------------------|------------------------------------|----------------------------|
| `app_users` | User name, hash of the password, consent | With the account |
| `app_sessions` | A hash of the session's token | At the logout, with the account, or, once expired, at the next login of any user |
| `app_proposals`, `app_order_lines` | The address of the receipt, the total, the products, in plain text | With the account. An order that expired goes when its user makes the next one |
| `app_runs`, `app_shop_settings` | Which runs are the user's, and the user's settings | With the account |
| The ledgers, `payments_dedup`, `email_dedup`, `effect_intents` | A hash of a call's arguments. Who guesses the address and the amount can confirm the guess | With the account |
| `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` | The address and the amount, in plain text | With the account |
| The memory of `llm` | The typed text while it is read, and perhaps the last one after that | When the container stops, not with the account |
| The command line of a worker | The address and the amount | When the worker ends |
| The browser | The session's token, in a cookie | The logout and the deletion of the account end the session. The cookie then opens nothing |
| Logs | Nothing personal: a user is named by a number and a run by a random name | Nothing to delete |

: Where personal information is (ADR 0012, Section 5; ADR 0013, Section 4). \label{tab:stored}

**The services keep it in memory only.** The database has its files in a file system that lives in the computer's memory. Removing the application with `make down` removes every account, order and payment. The price is that accounts do not outlive the containers, which suits a demonstration and would not suit a real shop (ADR 0012, Section 7).

## How an account is deleted

A user deletes the account with `DELETE /api/account` and the password. One transaction removes the rows of every run of the user from the eight tables of Table \ref{tab:run-tables}, and then the user's row, which takes the rest with it. Either everything is deleted or nothing.

A deletion must not race with a payment that is still at work, because a worker could write a new row after the deletion. So it is refused until every run of the user has ended at least 60 s ago. The 60 seconds are for a call that a worker had already sent when it died. They are longer than the known waiting times of the services added together, but they are a margin and not a proof (ADR 0012, Section 5).

## What protects it

- **Against other users**: the rule of Section \ref{sec:accounts}, that an order or a run is looked up together with its user.
- **Against other computers**: one published port, on the local address only. The model runs inside, so no typed text leaves the computer. The page loads nothing from other sites.
- **Against harmful text**: the pages show every value as text and never as part of the page's code, and every reply forbids the browser to run scripts from elsewhere.
- **Against a service that should not be there**: the database asks every connection for a password. The start makes this password at random, stores it in a file that only its owner can read, and never prints it (ADR 0012, Section 7).
- **Against a copy of the accounts**: passwords and tokens are stored as hashes only.
- **Against logs**: no log line holds a password, an address, an amount, a product, a typed text or a user name. An unexpected error is logged by its kind and the name of the route, because the message of an error can hold a value (ADR 0012, Section 6).

Each of these has tests, which `docs/guide-traceability.md` lists one by one.

# What Is Not Protected and What Is Not Proven {#sec:limits}

The application runs on one computer for one demonstration. Some protections that a real shop would need are missing. ADR 0012, Section 8, gives the reasons.

## What is not protected

- **The administrator of the computer sees everything.** So does anyone who may use Docker on it: the database, the memory, the password of the database and the command line of a worker. Nothing is encrypted where it is stored, and the computer can move memory to its disk.
- **The connections are not encrypted**, neither between the browser and the application nor between the services. The first stays on one computer and the second on the internal network.
- **All services that use the database share one user of it**, and each of them could read every table.
- **`web` could open connections to the outside.** Its second network allows it. The program opens none.
- **Attempts to log in are not limited.** Only the slow hash holds them back.
- **Another program on the same computer can get the session.** A browser sends a cookie to every port of an address. A program that serves pages on another port of this computer, and that the user visits, receives the cookie and can act as the user until the session ends.
- **Registration tells whether a name is taken.** A form without an email check cannot avoid it.
- **An address is not verified and a password cannot be reset.** Both would need real email.
- **Deleted rows stay in the memory of the database for a while**, until it reuses the place. No query returns them.
- **The model may keep the last text it read** until its container stops. The deletion of an account does not reach it.
- **A hostile text can make the model answer anything.** What stands between its answer and a payment is the check by code and the customer's confirmation (Section \ref{sec:ai}).

## What is not guaranteed

- **A service that restarts during a run forgets that the fix is on.** It holds this in memory only. A repeated call is then performed again, although its table still has the key, and the customer can be charged twice with the fix on (ADR 0007, Section 7). The report names this limit in its section "Threats to Validity of the Experiment".
- **Once, or not at all.** The supervisor does not try for ever. After the last attempt a run ends as failed. With the fix on, and outside the case above, its order may have been charged once or never; with the fix off, also more than once. The fix prevents the second charge. It does not promise the first.
- **An account can become impossible to delete.** When the `agent-host` container stops alone, its record of the runs is lost. A run that was at work can then never be shown to have ended. Its user cannot delete the account, and the run keeps one of the four places. The one remedy is to remove the application with all its data.
- **A call of a dead worker can arrive very late.** If a service stands still for longer than the 60 seconds of Section \ref{sec:personal}, the row it then writes outlives the deleted account. With the fix on, it could even be a second charge, because the deletion also removed the key.
- **One web process is assumed.** The limit of four runs counts on it (ADR 0012, Section 2).

## What is not proven

- **There is no mathematical proof of the fix**, only tests and the measurements of the report. These say what happened in the runs that were made, under the failures that were tried.
- **No payment of this shop was made on an x86_64 computer.** There the shop started and the assistant read orders. The payments with each failure were made on one arm64 computer. The version before the shop did take payments on two x86_64 laptops (`docs/testing.md`).
- **No automatic test starts the six containers together.** The machines that test each change cannot run Docker Compose (ADR 0011). They test the web application with the real tool services, agent host and database, and with a stand-in for the model. The whole is started by hand.
- **The quality of the assistant** rests on one measurement with 40 texts (Section \ref{sec:ai}).
- **Why the first answers were slow on the older laptop** is not known. Another program probably kept its processor busy, which was not measured (`docs/testing.md`).

# Decisions and Their Reasons {#sec:decisions}

## The records

The decisions that would be hard to reverse are recorded in `docs/adr/`. Table \ref{tab:decisions} gives all the records of version 0.3.0. They also hold the alternatives that were rejected.

| Record | Decision | Main reason |
|----------|------------------------------------|----------------------------------------------|
| ADR 0001 | Study one agent runtime in depth, measure first and then fix. Later: add an application | The time was fixed, and one runtime shows the whole problem. The course asks for an application with AI, accounts and consent |
| ADR 0002 | Compute the key from the logical step | It stays the same when a run is continued, while the runtime's own identifier can change |
| ADR 0003 | Run everything in Docker, with rules for what automatic helpers may start | One controlled environment for all results |
| ADR 0004 | Test on the project's own machines | They cover both processor architectures, and the repository was private |
| ADR 0005 | Freeze the interfaces between the parts before measuring | Results stay comparable while the parts change |
| ADR 0006 | Use a scripted model inside every run | The model's decision is held fixed, so a difference comes from the failure |
| ADR 0007 | Build the fix in two halves, agent and service | The agent's half alone fails when a call arrives late |
| ADR 0008 | Fix the statistics in advance | Rules chosen after the results could be chosen to suit them |
| ADR 0009 | One image for the program, started in two ways. Later: a second one for the model | Results come from the same program that is demonstrated. The model is large, and no result needs it |
| ADR 0010 | Say where each check runs, and never skip one silently | A check that did not run must not look like one that passed |
| ADR 0011 | Start the full set of containers by hand only | The test machines cannot run Docker Compose |
| ADR 0012 | The application: accounts, consent, a live model before the run | See Table \ref{tab:choices} |
| ADR 0013 | A shop around the agent, with an operations page | A customer charged twice for one order is a problem that everybody understands |

: The decision records of the project. \label{tab:decisions}

## The main choices inside the application

| Choice | Not chosen | Reason |
|------------------------------|------------------------------|----------------------------------------|
| The model is asked before the run | A model that drives the run | Asked again after a crash, it could decide on another payment |
| The model runs on the user's computer | A model of a provider on the internet | What a customer types would leave the computer |
| The assistant fills a basket | The assistant makes the order | A misread text would be one click from a payment |
| Code sets every price | The model names prices | A model can invent a number |
| The address has a field of its own | The assistant reads it from the text | A small model can change an address, and a field needs no model |
| scrypt for passwords | Argon2id | Argon2id is the stronger choice, but needs one more package. scrypt is part of Python |
| A random token, stored as a hash | A signed token that the server does not store | A signed token cannot be ended at the logout |
| Data in memory only | Files on the disk | Personal information would lie unencrypted on the disk |
| A run ends on evidence | A run ends after a time limit | Time does not show that a worker is dead. A wrong guess could delete an account while its payment is at work |
| A failure holds for the next order only | It stays until it is switched off | Later orders would fail without the user meaning it |
| Each user operates their own shop | One operator who sees all | One user's orders would be shown to another |

: Choices of ADR 0012 and ADR 0013 with their reasons. \label{tab:choices}

Two of these choices cost something that a user notices. Data in memory means that every account ends with the application. Ending a run on evidence means that a lost record blocks a deletion for good. In both cases the project preferred a plain limit, which can be stated, to a promise that would sometimes be broken.
