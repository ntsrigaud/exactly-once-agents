---
title: "Exactly-Once Tool Calls for LLM Agent Runtimes"
author: "[NAME: TO BE FILLED IN]"
student-id: "[NUMBER: TO BE FILLED IN]"
course: "CSIEM0140 Distributed Systems, term project"
instructor: "Prof. Shiow-yang Wu"
date: "December 2026"
video: "<https://youtu.be/pDyNkzvmQEY>"
repository: "<https://github.com/ntsrigaud/exactly-once-agents>"
lang: en
bibliography: references.bib
link-citations: true
abstract: |
  Software agents based on large language models now make payments and send emails. The runtimes that execute them can resume an agent after a crash, but they restore only its state. If the crash comes just after a payment, the resumed agent may pay again. We measured how often this happens in LangGraph, a widely used runtime, and built a fix that works from outside it.

  **Without the fix, the customer was charged twice in every run in which the agent crashed between the payment and its record, and in every run in which the reply of the payment service was lost.** We ran the experiment 4320 times on two processor architectures, with three ways of saving the state and five faults. With the fix, no run had a duplicate. The fix gives each step a key, records the intention to pay before paying, and lets the service recognise a payment it has already made. It added about 5 ms to a call on a workstation and 28 ms on a laptop.

  We then applied the fix in a distributed application, an online café in which customers order in their own words from an assistant that runs on a local language model. This report presents the experiment, the fix, and the design of the application.
---

# Introduction

A customer orders two bags of coffee, and a software agent pays for them. The payment service charges the card, but the agent crashes before it can record the payment. When it restarts, it finds no trace of a payment and pays again. The customer placed one order and was charged twice.

Agents based on large language models (LLMs) are exposed to this problem because their runtimes are built to survive crashes. A runtime saves the state of the agent and resumes from it. It cannot save what the agent has already done to the outside world, so an action may be repeated.

This project makes three contributions. First, we measure the problem in LangGraph: in 4320 runs, we stop the agent at chosen points or discard the reply of the payment service, and count the charges that the service recorded. Second, we build a fix outside the runtime and measure its cost. Third, we apply the fix in an online café, a distributed application of six services in which a user can provoke the failure and observe its effect.

Sections \ref{sec:background} to \ref{sec:evaluation} present the problem, the fix and the experiment. Section \ref{sec:application} describes the design of the application, and Section \ref{sec:use} its tests and its behaviour in use.

# Background {#sec:background}

## Invocation semantics

A program that calls a service over a network may lose the request, the reply or the service itself. What the caller can then assume about the call is its *invocation semantics*. It depends on whether the request is sent again, whether the server filters duplicates, and how a duplicate is answered [@coulouris2012distributed, sec. 5.3].

| Request sent again | Duplicates filtered | On a duplicate | Semantics |
|--------|--------|------------|--------|
| No | Not applicable | Not applicable | Maybe |
| Yes | No | Execute again | At-least-once |
| Yes | Yes | Send the stored reply | At-most-once |

: The three invocation semantics. \label{tab:semantics}

At-least-once semantics are harmless for an *idempotent* operation, which has the same effect whether it is performed once or several times. A payment is not idempotent. It needs *exactly-once* semantics, under which the effect occurs once whatever fails. Neither side can provide this alone: the caller must continue until it knows the outcome, and the server must recognise a call that it has already performed. This is an instance of the end-to-end argument [@saltzer1984endtoend]. The usual solution is an *idempotency key*, a name that the caller assigns to each logical request and sends with every retry. Payment interfaces follow this approach [@stripe-idempotent], and an Internet-Draft describes an HTTP header for it [@ietf-idempotency-key-09].

## Agent runtimes and checkpoints

An *agent* is a program in which an LLM decides the next action and the program carries it out. An action on the outside world is a *tool call*. LangGraph, the runtime studied here, describes an agent as a graph whose *nodes* are functions that run in rounds called *super-steps*. After a super-step, the runtime can save the state of the run in a database as a *checkpoint*, from which an interrupted run is resumed. The *durability mode* determines when this happens [@langgraph-checkpointers]:

- `exit`: only when the run ends, so that a killed process leaves nothing.
- `async`: in the background, while the next super-step runs.
- `sync`: before the next super-step starts.

Under `async` and `sync`, the runtime also saves the result of each node as soon as the node finishes. On a resume, a node with a saved result is skipped, and one without is run again from its start. A tool call inside it can therefore be executed twice. The documentation advises developers to send a stable idempotency key with a side effect [@langgraph-faulttolerance], but providing that key is left to them.

## Duplicate effects and late commits

The problem is not limited to one runtime. The Model Context Protocol, a common way to connect agents to tools, removed the means to resume a broken stream in its version of 28 July 2026: a client must send a lost request again under a new identifier [@mcp-2026-07-28], so the server receives what looks like a new request. Li measured duplicate effects of LLM agents in a sandbox of simulated services [@li2026exactlyonce]. With frontier models, 56% of the episodes in which a write committed late ended with a duplicate.

The same paper proves a limit that matters for our design. A *late commit* is a write that is performed after its caller has stopped waiting. A *verification-only* policy asks the service whether the write occurred, and sends it again if it did not. No such policy is exactly-once under late commits without a bound on the time a request may be in flight.

# Research Questions

In the case we study, an agent charges a customer and then sends a confirmation. The payment service commits the charge and replies, but the process that runs the agent, the *worker*, is killed before the runtime has saved the result. We wrote down three hypotheses before running the experiment. They refer to the faults T2 to T6 of Table \ref{tab:faults}.

**RQ1: at which crash points does the runtime duplicate or lose a tool effect, under each durability mode?** *H1:* under `exit`, every crash after the charge (T4, T5, T6) duplicates it. Under `async` and `sync`, a crash before the result is saved (T4) and a lost reply (T3) duplicate it in close to 100% of the runs, and a later crash does not.

**RQ2: does a fix outside the runtime bring the duplicate rate to zero, and at what cost?** *H2:* with both halves of the fix, no run has a duplicate, and the added median time per call is under 10 ms.

**RQ3: which half of the fix is necessary under which fault?** *H3:* the client half alone fails under a late commit, and the server half alone fails when the key changes across a resume. Both together always succeed.

Our proposal in Assignment 1 also included other runtimes, database failover and network partitions. We chose to study one runtime carefully and left these for future work.

# Experimental Setup {#sec:harness}

**Workload.** The agent is a LangGraph graph of four nodes. In `plan` a model decides two tool calls, `charge` calls the payment service, `notify` calls the email service, and `done` ends the run. The correct outcome is one charge and one email. A *retry policy*, a setting offered by LangGraph, runs `charge` or `notify` again in the same worker after a connection error, at most three times in all.

**Scripted model.** In the experiment, the model is a stand-in that returns the same two calls in every run. A difference between two runs can then come only from the fault and not from the model.

**Processes.** The processes communicate over HTTP and the Postgres protocol. The payment and email services write every call they perform as one row of a *ledger*, which never filters duplicates and is the record that we count. The *agent host* starts a supervisor for each run, which starts the worker, notices its death and starts a new one, at most three times. A new worker resumes from the last checkpoint, or from the beginning if there is none. Postgres holds the checkpoints, the ledgers and the tables of the fix.

**Faults.** Each run contains at most one fault, at a chosen point and never at random, so that the experiment can be repeated. T2, T4, T5 and T6 end the worker with the signal `SIGKILL`, which a process cannot intercept.

| Fault | Where it strikes | What it stands for |
|------|------------------------|----------------------|
| T2 | Worker, before the request is sent | A crash before any effect |
| T3 | Service, after the commit: the connection is reset | A lost reply; the worker lives and tries again |
| T4 | Worker, after the reply, before the node ends | A crash between the effect and its record |
| T5 | Worker, after the node's result is saved | A crash after the first record |
| T6 | Worker, after the checkpoint | A crash after the full record |

: The faults. Each strikes the first tool call of a run, the charge. \label{tab:faults}

**Measures.** A *cell* is one combination of durability mode, fix and fault. After each run, a checker compares the ledgers with the final state of the agent. A *duplicate* is a ledger row beyond the expected one. Each rate is given with its 95% Wilson score interval [@wilson1927probable], which remains meaningful for rates of 0 and 1.

**Environment.** The code and Postgres 17.12 are in one Docker image with pinned versions (Python 3.12.16, LangGraph 1.3.4). For the experiment, all processes ran together in one container, because our continuous integration jobs, which carried out the runs, cannot start further ones. The arm64 machine is a workstation, an NVIDIA GB10 with 20 cores. The amd64 machines are two laptops with two cores each, an Intel Core i7-7500U and a Core i5-6300U. All three were also doing other work.

# The Fix {#sec:fix}

The fix has two halves that share one key. The client half wraps the tool call, and the server half sits in front of the ledger. Neither changes the runtime or the business logic.

**The key** must stay the same when a step is executed again and differ for every other step. It is a hash of five values: the thread that identifies the run, the number of the super-step, the name of the node, the path of its task in the graph, and the position of the call within the node. The runtime's own task identifier would be simpler but is not stable: under `async`, we observed that it changed after a crash, while the five values did not.

**The client half** keeps a log of intentions. Before a call, it stores the key with the state `intended`. When the reply arrives, it stores the reply and sets the state to `committed`. A step that is executed again finds this row. If the state is `committed`, the stored reply is used and nothing is sent. If it is `intended`, the outcome is unknown, and the client asks the service for an effect with this key (*read-back*). If there is one, it is taken as the result. If not, the request is sent again.

**The server half** keeps a table of the keys it has performed, each with its reply. For each request it takes a lock on the key within one database transaction. A known key is answered with the stored reply. Otherwise the ledger row and the reply are written together, so neither can exist without the other. A second request with the same key waits for the lock, for at most three seconds. A known key with other arguments is refused. The effect thus happens at most once (Table \ref{tab:semantics}), and exactly once if one of the attempts succeeds.

**Each half alone.** The experiment runs four values of the fix: `none`, `client`, `server` and `both`. The client half alone is a verification-only policy. If an earlier request is still on its way, read-back finds nothing and the client pays again. With the server half, both requests carry the same key, and only one is performed.

# Evaluation {#sec:evaluation}

Three durability modes, four values of the fix and six fault columns, one of them without a fault, give 72 cells. Each cell was run 30 times on each architecture, 4320 runs in all. Every run finished, and none lost a charge or an email. The counts were identical on both architectures in every cell.

## RQ1: crash points that duplicate an effect

| Durability | No fault | T2 | T3 | T4 | T5 | T6 |
|---------|--------|--------|--------|--------|--------|--------|
| `exit` | 0 of 30 | 0 of 30 | 30 of 30 | 30 of 30 | 30 of 30 | 30 of 30 |
| `async` | 0 of 30 | 0 of 30 | 30 of 30 | 30 of 30 | 0 of 30 | 0 of 30 |
| `sync` | 0 of 30 | 0 of 30 | 30 of 30 | 30 of 30 | 0 of 30 | 0 of 30 |

: Runs with a duplicate charge, without a fix, on each architecture. \label{tab:baseline}

**H1 is confirmed** (Table \ref{tab:baseline}). A crash right after the payment (T4) and a lost reply (T3) duplicated the charge in every run, whatever the durability mode. The later crashes did so only under `exit`, where nothing had been saved. The safest mode, `sync`, was no better than `async`: at T4, the crash comes before there is anything to save. At T3 nothing crashes, and the retry policy itself makes the second call, so no durability mode can help.

In all 240 runs with a duplicate on each architecture, the agent reported success and its final state held one charge. Only the ledger of the payment service shows the second one.

## RQ2: effectiveness and cost of the fix

Without a fix, 240 of the 540 runs on each architecture had a duplicate. With `client`, `server` or `both`, none had. Figure \ref{fig:exit} shows the mode `exit`, in which most faults cause a duplicate; the other two modes give the same picture for T3 and T4. The faults still occurred: a killed worker was restarted and a lost reply was followed by a second attempt, but the card was not charged again.

![Runs with a duplicate effect under `exit`. Each cell gives the rate, its interval and the count. \label{fig:exit}](../../experiments/figures/heatmap-exit.svg){width=68%}

Zero in 30 runs does not prove a rate of zero. The Wilson interval of such a cell is [0.000, 0.114], so a true rate of up to 11.4% would be compatible with our results. The stronger argument is the protocol, since the service performs a key in a single transaction.

The cost was measured separately by timing single calls without a fault, under `sync`, on the workstation and on one of the laptops, with 5 repetitions of 200 calls for each value of the fix.

| Fix | Workstation: median | Added | Laptop: median | Added |
|----------|------------|--------|------------|--------|
| `none` | 6.1 ms | | 25.7 ms | |
| `client` | 9.5 ms | 3.4 ms | 43.2 ms | 17.5 ms |
| `server` | 7.3 ms | 1.2 ms | 33.4 ms | 7.7 ms |
| `both` | 11.1 ms | 5.0 ms | 54.2 ms | 28.4 ms |

: Median time of one payment call. The added time is computed before rounding. \label{tab:cost}

**H2 is only partly confirmed.** No run with both halves had a duplicate, but the added time stayed below 10 ms only on the workstation (Table \ref{tab:cost}). The laptop is slower in general. In relative terms, a call with both halves takes 1.8 times as long on the workstation and 2.1 times as long on the laptop.

The added time was stable on the workstation, between 4.7 and 5.6 ms in all five repetitions. On the laptop it was between 28.5 and 28.8 ms in four of them. In the first repetition the plain calls took 57.3 ms, about twice as long as later, for a reason we do not know. We therefore draw no conclusion from the slowest calls on that machine.

## RQ3: necessity of each half

**H3 could not be settled.** Both halves together had no duplicate, but neither had each half alone, so our faults do not show why one would need both. The late commit, which should separate them, had been planned as a seventh column and was dropped before the runs. A single test constructs the case once: there the client half alone charges more than once, and both halves together charge once. This shows that the case exists, not how often it occurs.

For a crashed worker or a lost reply, either half is therefore enough. If only one can be built, we recommend the server half, which also covers the late commit and is faster. It must be built by the owner of the service, however, whereas the client half needs only a service that can answer questions about past payments.

# The Application {#sec:application}

The application is an online café. A customer orders in plain words from an assistant, checks the basket and pays, and the agent charges the card and sends the receipt. The products are invented, no card is charged and no email leaves the computer: the two services only write rows to their ledgers.

## Requirements and architecture

The café must charge an order once, even if the agent or the network fails. It must make the problem visible: the user can switch the fix off, choose a failure for the next order, and compare the order with the charges. It must understand orders in natural language without letting an error of the model cost money. Finally, it must identify its users, ask for their consent and protect their data.

The café consists of six services, each in its own container (Figure \ref{fig:architecture}). Four of them, `agent-host`, `payments`, `email` and `postgres`, are those of the experiment, with the same agent and the same fix, so the results of Section \ref{sec:evaluation} describe the program that runs here. We added `web`, which serves the pages and keeps accounts and orders, and `llm`, which runs the language model. All runs use the mode `sync`.

![The six services and their two networks. An arrow goes from the service that asks to the one that answers. \label{fig:architecture}](figures/architecture.svg){width=78%}

The division follows the failures. A worker must be able to die without taking the web pages with it, and the payment must lie across a network from the agent, since that is where the problem arises. The services share a closed network that cannot be reached from outside. Only `web` publishes a port, on the address 127.0.0.1. Each container runs as an ordinary user with a read-only file system and limits on its processors and memory.

**Starting the application.** One command builds and starts the whole system. In a clone of the repository, as in the video, it is `make up`. The submitted archive has no Git history from which to read the version, so there the version is taken from the file `COMMIT`:

```
tar -xzf eoa-submission-0.4.0.tar.gz
cd eoa-submission-0.4.0
make up EOA_GIT_SHA=$(cat COMMIT)
```

The command `sh scripts/reproduce.sh app` starts the same application on a machine without `make` or Python. Both need Docker with its Buildx and Compose plugins, 4 processors and about 8 GB of memory. The first start downloads the language model (2.1 GB), which can take an hour. The café is then at `http://127.0.0.1:8000`.

## From the order to the payment

The customer types an order or a wish, or adds products from the menu. The basket shows every line and the total, and exists only in the browser until the customer pays. When the customer presses the button, the page sends the products and quantities but no price. The server takes each price from its own menu, stores the order and returns it. The page confirms it only if it equals what was shown, and otherwise asks again. The confirmation contains only the number of the stored order, so nothing sent by the browser can change the amount. Figure \ref{fig:path} shows this path, and Figure \ref{fig:cafe-order} the interface.

![The path of an order. The two dark steps have an effect outside the café. \label{fig:path}](figures/order-path.svg){width=80%}

::: {.side-by-side width=94%}
![](../app/cafe-barista.png){crop="220 56 816 813"}
![](../app/cafe-paid-twice.png){crop="440 0 816 813"}

The café. Left: the assistant answers a wish. Right: the result of an order whose agent crashed just after the payment, with the fix off. \label{fig:cafe-order}
:::

The web application stands between the customer and the agent and could itself double a payment. Three rules prevent this:

- *An order starts at most one run.* The confirmation checks and writes under a lock in one transaction, so a second confirmation is refused.
- *A run is sent to the agent host at most once.* If the answer is lost, the run is marked as unknown and looked for, but not sent again.
- *A run ends on evidence, never after a time limit.* A long silence does not prove that a worker is dead.

An *operations page* shows the same orders from the side of the shop. Here the user switches the fix on or off and chooses a failure, either a crash just after the payment (T4) or a lost reply (T3). The page then lists what happened step by step, from the ledgers, the agent's log and the events of the agent host (Figure \ref{fig:cafe-compare}).

## The assistant

The assistant, called the *barista*, uses Qwen2.5-3B-Instruct, a language model with three billion parameters that runs on an ordinary processor. It runs inside the closed network, so what a customer types is not sent to any company. A model of this size makes mistakes, so its task is narrow. It turns the text into a structured request: products and quantities for an order, a few keywords for a wish, or a refusal.

Ordinary code does the rest. It matches the products with the menu, sets every price, and selects up to three products for a wish from recorded facts such as temperature, strength and caffeine. It also reads the text itself, and for a wish its reading takes precedence: the maximum price comes only from the text, and if the customer excludes milk or caffeine, the model cannot bring them back. Lines that the text does not clearly support are marked for the customer to check. The model's answer is thus only a proposal. The worst a wrong answer can do is to put a wrong product into the basket, where the customer sees it before paying.

No language model is asked inside a run. A crashed run may execute `plan` again, and a model that is asked twice might decide on a different amount. The customer therefore settles the order first, and the scripted model of Section \ref{sec:harness} then returns the stored amount and address.

## Data, accounts and privacy {#sec:personal}

All data is kept in one Postgres database, except for the events of the agent host. The database is held in memory, and its content is lost when the containers are removed. Table \ref{tab:data} lists the groups of tables. Prices are copied into each order, so that a later change of the menu does not alter it. The ledger deliberately has no rule against a second payment for the same run, since such a rule would hide the problem under study.

| Data | Written by | Personal information | Deleted |
|--------------------|----------------|----------------------------|------------------|
| Accounts and sessions | `web` | User name, hashes of password and session token, consent | With the account |
| Orders and settings | `web` | Products, prices, address for the receipt | With the account |
| Ledgers, stored replies, intentions | Services, worker | A hash of the amount or the address, which a guess could confirm | With the account |
| Checkpoints | LangGraph | Amount and address, readable | With the account |

: The stored data. \label{tab:data}

**Registration and login.** Each user registers with a user name and a password of at least 12 characters, stored only as a salted hash (scrypt). A session ends at the logout or after 8 hours. Every order, run and setting is looked up together with the user of the session, so users see only their own data.

**Consent.** Before anything is stored, the registration page explains what is kept, who can read it, and that a language model on the same computer reads what is typed. The box to agree is not ticked in advance, and the server refuses a registration without consent. The accepted version of the text is recorded with its date.

**Protection and deletion.** The database requires a password, and the logs contain no passwords, addresses, amounts, products or typed text. A user can delete the account, which removes the orders and everything the services and the agent kept about them. The deletion is refused until every run has ended at least 60 seconds ago, so that a payment still in progress cannot write a new row afterwards.

# Testing and Use {#sec:use}

## Software tests

The project has unit and property tests, integration tests that run the agent against the real services and Postgres, and tests of the images, pages and scripts. Continuous integration runs them on every pull request, on arm64 and x86_64, except for the integration tests, which it runs on arm64 only. The tests use a stand-in for the language model. The six containers of the café as a whole were started and tried by hand. The archive contains the tests and their results.

## Accuracy of the assistant

We wrote 75 texts and set a minimum score for each kind before testing the barista. The first version understood only 1 of the 25 wishes. After we had changed the prompt and moved more of the reading into code, only the orders missed their minimum, with 26 of 30. Table \ref{tab:barista} shows the third and final test, made with the same texts after further changes to the code. Since the texts were no longer new to us, it is probably better than what other customers would see.

| Texts | Correct | Minimum |
|--------------------------------------------|----------|-----|
| Orders | 28 of 30 | 27 |
| Wishes | 23 of 25 | 20 |
| Follow-ups | 9 of 10 | 8 |
| Other texts, nothing added to the basket | 10 of 10 | 10 |

: Accuracy of the barista. \label{tab:barista}

All minimums were met, but not by the model alone: two of the 28 orders were read by our code after the model had failed, and we knew before the test that the code would help with these two. In the two orders that remain wrong, the added product was marked for the customer to check. For wishes, our code alone understood 24 of the 25 and the keywords of the model alone 14. The model is needed to tell a wish from other texts and to determine which products are ordered and how many. The median answer took about 2.1 s on a MacBook. On the slower of our laptops, two orders took 8.3 and 16.4 s.

## Demonstration

We placed the same order, for \$64.50, four times on the MacBook with the live model. Table \ref{tab:recorded} shows what was charged, and Figure \ref{fig:cafe-compare} how the operations page presents such a pair of orders.

| Failure | Fix | Charges | Charged in all | Receipts |
|-----------------------------------|------|---------|------------|---------|
| The agent crashes just after the payment | Off | 2 | \$129.00 | 1 |
| The agent crashes just after the payment | On | 1 | \$64.50 | 1 |
| The payment's reply is lost | Off | 2 | \$129.00 | 1 |
| The payment's reply is lost | On | 1 | \$64.50 | 1 |

: One order with each failure, without the fix and with it. \label{tab:recorded}

After the crash without the fix, a new worker knew nothing of the payment and charged the card again. With the fix, the new worker found the stored result and did not pay again. After a lost reply, the same worker tried again: without the fix it paid twice, and with the fix it first asked the payment service and found the payment. In both cases without the fix, the customer still received only one receipt.

![The operations page: another order, for \$12.00, with the same crash, with the fix off (left) and on (right). The two first differ at step 5. \label{fig:cafe-compare}](../app/cafe-operations.png){crop="20 258 1216 850" width=90%}

# Related Work

**Duplicate effects of LLM agents.** The study by Li is the closest to ours [@li2026exactlyonce]. It varies the model and injects faults in the services, whereas we hold the model fixed and kill the process that runs the agent. Both point to the same remedy, a key that the service honours. Mansoor, Phadke and Rana wrap tool calls with checks and idempotency keys and evaluate the wrapper in simulation [@mansoor2026verified].

**Transactions and logs.** Atomix delays the effects of an agent until no conflicting work can arrive [@mohammadi2026atomix], and LogAct records intentions in a shared log before they are executed [@balakrishnan2026logact], an idea that our client half also uses. Both change how an agent is executed, whereas we leave the runtime as it is. Sagas compensate earlier steps when a later one fails [@garciamolina1987sagas], and a compensation must not happen twice either.

**Security and testing.** ACRFence observes that a restored agent may form a slightly different request, which a server takes for a new one [@zheng2026acrfence]. Our key does not depend on the arguments, so the fix refuses such a call. Xu et al. store an authorization durably against reuse [@xu2026caplease]. Our method of injecting faults and judging the recorded history follows work on databases such as Elle [@kingsbury2020elle].

Idempotency keys are not new. Our contribution is to show at which points a widely used runtime repeats an effect, that a common retry policy does the same after a lost reply, and that a fix outside the runtime removes these duplicates, together with its cost.

# Limitations {#sec:threats}

**Restart of the service.** The payment service keeps in memory whether deduplication is on. If it restarts during a run, it forgets this setting and performs a repeated call again. Storing the setting together with the keys would close this gap.

**At most one payment.** The fix prevents a second charge but does not guarantee the first. If the last attempt fails, the order may remain unpaid, and the application says so.

**Scope of the experiment.** The results hold for LangGraph 1.3.4 and two tool calls in sequence. Each run had one fault at a point we chose, so the results show what happens there and not how often it would occur in practice. We did not measure late commits, two crashes in one run, a failure of Postgres or one of the network between machines. Two of the values in our key are not documented as stable, so an upgrade of LangGraph would have to be tested. The machines were shared with other work, which affects the timings.

**The application.** The café is made for demonstration on one computer. Its connections and its database are not encrypted, so the administrator can read everything. Login attempts are not limited, email addresses are not verified, and the model service may keep the last text in memory until it is stopped. If the agent host stops during a run, nobody can show that the run has ended, and the account can then no longer be deleted. The barista was tested with our own texts only and should not be relied on for allergies. Payments in the café were made on arm64 only.

# Conclusion

A runtime that saves the state of an agent does not save what the agent has already done. In our experiment, LangGraph repeated the payment in every run in which the worker was killed between the payment and its record, and no durability mode prevented it. A lost reply had the same result through an ordinary retry policy.

The fix needs no change to the runtime. Each step has a key, the agent records its intention before it acts, and the service performs each key only once. With it, no run had a duplicate. It added 5.0 ms to a call on the workstation and 28.4 ms on the laptop, where we had aimed for less than 10 ms. In the café, the same crash costs the customer \$129.00 without the fix and \$64.50 with it.

Future work should measure the late commit, make the fix survive a restart of the service, and repeat the experiment with a second runtime.

\newpage

# References {.unnumbered}
