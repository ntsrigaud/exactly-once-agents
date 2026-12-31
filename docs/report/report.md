---
title: "Exactly-Once Tool Calls for LLM Agent Runtimes"
author: "[NAME: TO BE FILLED IN]"
student-id: "[NUMBER: TO BE FILLED IN]"
course: "CSIE52400/CSIE71900/CSIEM0140 Distributed Systems, term project"
instructor: "Prof. Shiow-yang Wu"
date: "December 2026"
lang: en
bibliography: references.bib
link-citations: true
abstract: |
  Software agents based on large language models now pay for things and send emails. The runtimes that execute them can resume an agent after a crash, but they restore only its state. If the crash comes just after a payment, the resumed agent may pay again. We measured how often this happens in LangGraph, a widely used runtime, and built a fix that works from outside it.

  **Without the fix, the customer was charged twice in every run in which the agent crashed between the payment and its record, and in every run in which the reply of the payment service was lost.** We ran the experiment 4320 times on two processor architectures, with three ways of saving the state and five faults. With the fix, no run had a duplicate. It gives each step a key, writes down the intention to pay before paying, and lets the service recognise a payment it has already made. It added about 5 ms to a call on a workstation and 28 ms on a laptop.

  We then used the fix in an online café, where customers order in their own words from an assistant that runs on a local language model. One order there is charged twice without the fix and once with it.
---

# Introduction

A customer orders two bags of coffee, and a software agent pays for them. The payment service charges the card, but the agent crashes before it can record the payment. When it restarts, it finds no trace of a payment and pays again. The customer placed one order and was charged twice.

Agents based on large language models are exposed to this problem because the runtimes that execute them are built to survive crashes. They save the state of the agent and resume from it. They cannot save what the agent has already done to the outside world, so an action may be repeated.

We study this problem in LangGraph. We first measure it: in 4320 runs, we kill the agent at chosen points or discard the reply of the payment service, and count how many charges the service recorded. We then propose a fix, in which the agent records what it is about to do and the service refuses to do the same thing twice, and measure what it costs. Finally, we build an online café around the same agent. A customer can order from an assistant in plain words, crash the payment on purpose, and see the double charge appear or not.

The report follows this order. The components and the data model of the café are described in a separate design document.

# Background {#sec:background}

## Invocation semantics

A program that calls a service over a network may lose the request, the reply or the service itself. What the caller can then assume about the call is its *invocation semantics*. It depends on three choices: whether the request is sent again, whether the server filters duplicates, and whether a duplicate is executed again or answered with the first reply [@coulouris2012distributed, sec. 5.3].

| Request sent again | Duplicates filtered | On a duplicate | Semantics |
|--------|--------|------------|--------|
| No | Not applicable | Not applicable | Maybe |
| Yes | No | Execute again | At-least-once |
| Yes | Yes | Send the stored reply | At-most-once |

: The three invocation semantics. \label{tab:semantics}

An operation is *idempotent* if performing it twice has the same effect as performing it once. For such an operation, at-least-once semantics do no harm, as long as nothing else happens between the repetitions. A payment is not idempotent.

*Exactly-once* semantics mean that the effect occurs once, whatever fails. Neither side of the network can provide this alone: the caller must continue until it knows the outcome, and the server must recognise a call that it has already performed. The request may then arrive several times while the effect occurs once. This is an instance of the end-to-end argument, which has the suppression of duplicate messages among its examples: the function can be complete only with the help of the application at the end points [@saltzer1984endtoend].

The usual solution is an *idempotency key*: the caller assigns a name to each logical request and sends it with every retry, and the server stores the reply under that name. Payment interfaces follow this approach [@stripe-idempotent], and an Internet-Draft describes an HTTP header for it [@ietf-idempotency-key-09].

## Agents, runtimes and checkpoints

An *agent* is a program in which a large language model (LLM) decides the next action and the program carries it out. An action on the outside world, such as charging a card or sending an email, is a *tool call*. An *agent runtime* executes such programs and allows them to survive a crash.

LangGraph, the runtime studied here, describes an agent as a graph. A *node* is a function; nodes run in rounds called *super-steps*. After each super-step the runtime can save the state of the run, a *checkpoint*, in a database. A run is identified by its *thread*, and an interrupted run can be resumed from the last checkpoint of its thread. The *durability mode* determines when checkpoints are saved [@langgraph-checkpointers]:

- `exit`: only when the run ends, so that a killed process leaves nothing.
- `async`: in the background, while the next super-step runs.
- `sync`: before the next super-step starts.

Under `async` and `sync` the runtime also saves the result of each node as soon as the node finishes, before the checkpoint of its super-step. These are the node's *pending writes*. On a resume, a node with saved writes is skipped and one without is run again. We confirmed this by killing processes that used a real Postgres database.

An action can therefore be executed twice. The documentation states that a node is run again from its start after a crash, and advises developers to send a stable idempotency key with a side effect [@langgraph-faulttolerance]. Providing that key is left to the developer.

## Duplicates in other systems

The Model Context Protocol (MCP) is a common way to connect agents to tools. Its version of 28 July 2026 removed the means to resume a broken stream. The change log states: "A broken response stream loses the in-flight request; clients **MUST** re-issue it as a new request with a new request ID" [@mcp-2026-07-28]. The server then receives what looks like a new request, and in the pages we read we found no key by which it could recognise the first one.

Li measured duplicate effects of LLM agents in LIMBO, a sandbox of simulated services that injects faults [@li2026exactlyonce]. With frontier models, 56% of the episodes in which a write committed late ended with a duplicate, and 74% of those in which a write was delivered twice. Over all the faults it compared, offering an idempotency key on every write lowered the duplicate rate from 28% to 4%. The author calls these last runs exploratory, since they were added after the hypotheses had been registered.

The same paper proves a limit. In the words of its abstract: "We prove that no verification-only policy is exactly-once under late commits without a bound on in-flight time." A *late commit* is a write that is performed after its caller gave up waiting. A *verification-only* policy queries the service to determine whether the write occurred, and sends it again if it did not. This matters here because one half of our fix is such a policy (Section \ref{sec:fix}).

# Problem and Research Questions

An agent charges a customer and then sends a confirmation. The payment service commits the charge and replies. The process that runs the agent, the *worker*, is killed before the runtime has saved the result. A new worker finds no result for the node, runs it again, and charges a second time. The final state of the agent then holds one charge and the payment service holds two. We investigate when this occurs, how it can be prevented, and at what cost.

We wrote down three hypotheses before running the experiment, after a small trial in which we killed and resumed a LangGraph program. They refer to the faults T2 to T6 of Table \ref{tab:faults}.

**RQ1: at which crash points does the runtime duplicate or lose a tool effect, under each durability mode?**

**H1.** Under `exit` nothing is durable until the run ends, so every crash after the charge commits (T4, T5, T6) restarts the whole run and duplicates the charge. Under `async` and `sync`, a crash after the tool commits and before the node's writes are saved (T4) and a lost reply (T3) duplicate the effect in close to 100% of the runs. A crash after the writes are saved (T5) does not. `sync` changes when checkpoints become durable, not whether a committed call is run again.

**RQ2: do a key for the logical step, a log of intentions in the client and deduplication in the server bring the duplicate rate to zero, without a change to the model or the workload, and at what cost?**

**H2.** With both halves of the fix the duplicate rate is 0 in every cell; at 30 runs the upper bound of the 95% interval is about 11%. The added median time per tool call is under 10 ms on a local Postgres.

**RQ3: which half of the fix is necessary under which fault?**

**H3.** The client half alone fails under a late commit. The server half alone fails when the key is not stable across a resume. Both together succeed in every cell.

Our proposal in Assignment 1 was wider. It planned to compare three runtimes and to include database failover and network partitions. We chose to study one runtime carefully, since the three durability modes of LangGraph already recover in different ways, and left the other runtimes and faults for future work.

# Experimental Setup {#sec:harness}

## The workload and its model

The workload, W1, is a LangGraph graph of four nodes: `plan`, `charge`, `notify` and `done`. In `plan` a model decides two tool calls. `charge` calls the payment service, `notify` calls the email service. The correct outcome of a run is one charge and one email.

W1 also assigns `charge` and `notify` a *retry policy*, a setting that LangGraph offers and the workload selects: after a connection error, the same worker runs the node again, at most three times in all. Any other error, a timeout included, ends the worker. This policy issues the second call after a lost reply (T3 in Table \ref{tab:faults}).

The model of the experiment is *scripted*: it returns the same two tool calls in every run. It serves as a control. We want to know what the runtime does with a call that the model has already decided. With a live model, two runs could differ because of the model and not because of the fault. The scripted model has the same interface as a real chat model, so the graph does not know the difference. The café does use a live model, which reads the customer's text before a run starts (Section \ref{sec:application}).

## Services, ledger and supervisor

The system consists of the following processes, which communicate over HTTP and the Postgres protocol:

- **Two tool services**, payments and email. Each writes every call it performs as one row of its *ledger*, with the run, a hash of the arguments and the key if there is one. The ledger never filters duplicates by itself; it is the record that we count.
- **The agent host.** For each run it starts a *supervisor*, which starts the worker, notices its death, and starts a new one, at most three times. A new worker resumes the thread when it holds a checkpoint. When it holds none, the worker submits the input again.
- **Postgres 17**, which holds the checkpoints, the ledgers and the tables of the fix.
- **The harness**, which configures the services for a run, starts it, and collects the evidence.

## Faults

Each run contains at most one fault, injected at a named point and never at random, so that anyone can repeat the experiment.

| Fault | Where it strikes | What it stands for |
|------|------------------------|----------------------|
| T2 | Worker, before the request is sent | A crash before any effect |
| T3 | Service, after the commit: the connection is reset. The worker lives, and W1's retry policy calls again | A lost reply |
| T4 | Worker, after the reply, before the node ends | A crash between the effect and its record |
| T5 | Worker, after the node's writes are saved, before the checkpoint | A crash after the first record |
| T6 | Worker, after the checkpoint | A crash after the full record |

: The faults. Each strikes the first tool call of a run, the charge. \label{tab:faults}

T2, T4, T5 and T6 end the worker with the signal `SIGKILL`, which a process cannot intercept, so no cleanup code runs. The services and the database continue. Under `exit` nothing is saved during a run: T5 and T6 are then the same moments of the program, but nothing has been recorded.

## Counting duplicates

A *cell* is one combination of durability mode, fix and fault. After each run a checker reads the ledgers, the final state of the agent and the events of the supervisor. A *duplicate* is a ledger row beyond the expected one. A *missing* effect is an expected one without a row. A *belief mismatch* is a run whose final state says "done" but names other effects than the ledger.

Each rate is given with its 95% Wilson score interval [@wilson1927probable], because we expected most rates to be 0 or 1, where the usual normal approximation gives an interval of zero width.

## Execution environment

All code, its locked dependencies and the Postgres server are in one Docker image. The base image is pinned by digest and the packages by version (Python 3.12.16, LangGraph 1.3.4, Postgres 17.12). With Docker Compose, each process runs in its own container on an internal network. For the experiment we ran the same processes together in one container, because our continuous integration jobs, which carried out the runs, cannot start further containers. **All results of the experiment come from this second setup.**

We used two kinds of machines. The arm64 machine is a workstation, an NVIDIA GB10 with 20 cores. The amd64 machines are two laptops with two cores each, a Dell Inspiron 5566 (Intel Core i7-7500U) and a ThinkPad X270 (Intel Core i5-6300U). Each job was limited to 4 processors and 8 GiB of memory on the workstation, and to 2 processors and 4 GiB on the laptops. All three machines were also doing other work at the time.

# The Fix {#sec:fix}

The fix has two halves that share one key. Neither changes the workload or the business logic of the services: the client half wraps the tool call, and the server half sits in front of the ledger.

## A key for the logical step

The key must be the same when a step is executed again, and different for every other step. It is a hash of five values: the thread, the number of the super-step, the name of the node, the path of its task in the graph, and the position of the call within the node. The first four are visible to a node in LangGraph.

The obvious choice would be the runtime's own identifier of a task, but it does not work. It is derived from the checkpoint the step started from. Under `async` that checkpoint may not have been saved when the worker died, and the step then runs again with a new id. We reproduced this case: the id changed, and the five values above did not.

## Client half: intent log and read-back

The client keeps a table of *intents* in the agent's database. For each call it does the following:

1. Insert the key with the state `intended`, and commit.
2. Send the request with the key.
3. When the reply arrives, store it and set the state to `committed`.

A step that is executed again finds its row. If the state is `committed`, the stored reply is returned and no request is sent. If it is `intended`, the outcome is not known, and the client *reconciles*: it asks the service for an effect with this key (*read-back*). If there is one, it is taken as the result. If there is none, the request is sent again. A client that can neither ask nor rely on the server reports the outcome as unknown and does not send.

## Server half: deduplication by key

The service keeps a table of the keys it has performed, each with its reply. For each request it takes a lock on the key, in one database transaction. If the key is known, it answers with the stored reply. Otherwise it writes the ledger row and the reply together and commits. A second request with the same key that arrives in the meantime waits for the lock, for at most three seconds. The ledger row and the stored reply cannot exist without each other, and two simultaneous requests cannot both be performed. A key that comes back with other arguments is refused.

There is one condition. The service is told before a run that deduplication is on, and it keeps this setting only in memory. If the service itself restarts in the middle of a run, it forgets the setting and performs a repeated call again, although its table still holds the key. Section \ref{sec:threats} returns to this.

As long as the service does not restart, this is the third row of Table \ref{tab:semantics}: the effect happens at most once. It happens exactly once if one of the attempts succeeds.

## What each half can do alone

The experiment runs each half alone and both together (Table \ref{tab:fix}).

| Fix | Key sent | Intent log and read-back | Server deduplicates |
|----------|--------|----------------|--------------|
| `none` | no | no | no |
| `client` | yes | yes | no |
| `server` | yes | no | yes |
| `both` | yes | yes | yes |

: The four values of the fix. \label{tab:fix}

With `client` alone, an empty answer to read-back is taken to mean "it did not happen". That is wrong while an earlier request is still on its way: it can commit after the question was asked. This is the late commit of Section \ref{sec:background}, and `client` is a verification-only policy in the sense used there. With `server` or `both`, the late request and the repeated one carry the same key, and the service performs only one of them.

# Evaluation {#sec:evaluation}

## Experimental matrix

We combined three durability modes, four values of the fix, and six columns of faults, one of them without a fault. This gives 72 cells. Each cell was run 30 times on each architecture, which makes 2160 runs per architecture and 4320 in all. Every run finished, and none lost a charge or an email.

## RQ1: crash points that duplicate an effect

Table \ref{tab:baseline} shows the runs without a fix. The counts were the same on both architectures.

| Durability | No fault | T2 | T3 | T4 | T5 | T6 |
|---------|--------|--------|--------|--------|--------|--------|
| `exit` | 0 of 30 | 0 of 30 | 30 of 30 | 30 of 30 | 30 of 30 | 30 of 30 |
| `async` | 0 of 30 | 0 of 30 | 30 of 30 | 30 of 30 | 0 of 30 | 0 of 30 |
| `sync` | 0 of 30 | 0 of 30 | 30 of 30 | 30 of 30 | 0 of 30 | 0 of 30 |

: Runs with a duplicate charge, without a fix, on each architecture. \label{tab:baseline}

**H1** is confirmed. A crash right after the payment (T4) and a lost reply (T3) duplicated the charge in every run, whatever the durability mode. The later crashes, T5 and T6, did so only under `exit`, where nothing had been saved. The safer mode `sync` was no better than `async`: at T4 the crash comes before there is anything to save.

T3 is different from the others because nothing crashes. The worker is alive, and the retry policy of the workload makes the second call, so no durability mode can help. Of the 240 runs with a duplicate on each architecture, 90 are of this kind. The other 150 follow a crash.

In all 240 runs, the agent reported success and its final state held one charge. Nothing in that state hints at the second one, which only the ledger of the payment service shows.

![Runs with a duplicate effect under `exit`. Each cell gives the rate, its interval and the count. \label{fig:exit}](../../experiments/figures/heatmap-exit.svg){width=72%}

## RQ2: effectiveness and cost of the fix

Figures \ref{fig:exit}, \ref{fig:async} and \ref{fig:sync} show all 72 cells, one figure for each durability mode. Without a fix, 240 of the 540 runs on each architecture had a duplicate. With `client`, `server` or `both`, none had. The faults still happened: a killed worker was restarted, and a lost reply was followed by a second attempt, but the card was not charged again.

Zero in 30 runs does not prove a rate of zero. The Wilson interval for such a cell is [0.000, 0.114], so a true rate of up to 11.4% would be compatible with what we saw. The cells that always duplicate have the interval [0.886, 1.000], so the effect of the fix is not in doubt. The stronger argument is the protocol itself: with `server` and `both`, the service performs a key in a single transaction. This holds as long as the service does not restart during a run, a case that the experiment does not include (Section \ref{sec:threats}).

![Runs with a duplicate effect under `async`. \label{fig:async}](../../experiments/figures/heatmap-async.svg){width=72%}

![Runs with a duplicate effect under `sync`. The counts are those of `async`. \label{fig:sync}](../../experiments/figures/heatmap-sync.svg){width=72%}

We measured the cost separately, by timing single calls of the payment tool without a fault, under `sync`. For each value of the fix we made 5 repetitions of 200 calls, on the workstation and on one of the two laptops. Figures \ref{fig:arm64} and \ref{fig:amd64} show the median (p50) and the 99th percentile (p99).

![Time of one call on the workstation (arm64). \label{fig:arm64}](../../experiments/figures/latency-arm64.svg){width=72%}

![Time of one call on a laptop (amd64). The axis is not that of Figure \ref{fig:arm64}. \label{fig:amd64}](../../experiments/figures/latency-amd64.svg){width=72%}

**H2** is only partly confirmed. No cell with both halves had a duplicate, as we expected. We also expected the fix to add less than 10 ms to the median call. It added 5.0 ms on the workstation, but 28.4 ms on the laptop.

Much of this gap comes from the laptop being slower. Even without a fix, a call takes 25.7 ms there, 4.2 times the 6.1 ms of the workstation. In relative terms the two are closer: a call with both halves takes 1.8 times as long on the workstation and 2.1 times as long on the laptop. In hindsight, a limit in milliseconds made little sense without naming a machine.

On the workstation, the added time was between 4.7 and 5.6 ms in all five repetitions. On the laptop it was between 28.5 and 28.8 ms in four of them. In the first repetition, the plain calls took 57.3 ms, about twice as long as later and even longer than those with both halves. We do not know what disturbed the machine at that moment. For the same reason we draw no conclusion from the p99 on the laptop, where a plain call (191.7 ms) looks slower than one with `server` (107.6 ms).

## RQ3: necessity of each half

**H3** could not be settled. Both halves together had no duplicate, but neither had `client` alone or `server` alone, so the faults that we ran do not show why one would need both.

The case that should separate them is a late commit, and the late commit was not measured: we had planned it as a seventh column and dropped it before the runs. We only have a test that builds the case once, by holding the first request in the database until the client has given up and asked. The client half alone then charges more than once, and both halves together charge once. This shows that the case exists, but not how often it occurs. In the same way, the server half alone should fail when the key changes between two attempts. Our key never changed. A second test shows that a key built from the runtime's own task id does change after a crash under `async`.

For a crashed worker or a lost reply, then, either half is enough. If only one can be built, we would choose the server half: it also covers the late commit, and it is faster. It must be built by the owner of the service, however, while the client half only needs a service that can answer questions about past payments.

## Two architectures

The counts are identical on both architectures in all 72 cells. This is partly by design: where a run depends on something having been saved, the worker waits for that save before it is killed, so a slower machine takes the same path. The speed does differ. The median time from the crash to the end of the run is 0.8 to 0.9 s on the workstation and 1.9 to 2.0 s on the laptops, depending on the cell. Table \ref{tab:summary} summarises the results.

| Hypothesis | Outcome |
|--------------------|----------------------------------|
| H1: when duplicates occur | Confirmed |
| H2: no duplicate with both halves | Confirmed, with an upper bound of 11.4% on the rate of a cell |
| H2: less than 10 ms added | Confirmed on the workstation (5.0 ms), not on the laptop (28.4 ms) |
| H3: both halves together succeed | Confirmed, but so does each half alone |
| H3: each half alone fails | Not measured |

: Summary of the results. \label{tab:summary}

# The Application {#sec:application}

## Overview

To show what a double charge means for a person, we built an online café with 20 invented products: drinks, pastries, coffee beans and equipment. A customer registers, fills a basket, checks the order and confirms it. An agent then charges the card and sends the receipt. No real card or email address is contacted, since the two tool services only write rows to their ledgers.

The café runs as six services, each in its own container. The agent host, the payment service, the email service and Postgres are those of the experiment, with the same ledgers and the same fix. The web application and the language model were added. The one change to the agent is that a run now receives its amount and address, which were fixed in the experiment. All runs use the mode `sync`. The web application must not duplicate a payment either, so a confirmed order starts at most one run, and that run is sent to the agent host at most once.

For the demonstration, a user can switch the fix off and make the next order fail, either by a crash of the agent just after the payment (T4) or by a lost reply (T3). The application then shows what happened to the order, step by step, from the records of the services and the agent.

## Accounts and personal information

Each user has an account with a user name and a password. Passwords are stored only as salted hashes (scrypt), and users can see only their own orders. Before anything is stored, the registration page explains what information is kept and asks for consent. The server checks that consent was given to the current text and records it with the date. If the text changes, an account that agreed to the old one can still be read and deleted, but nothing new is stored for it, and the user has to register again. Users can delete their account, which also removes their orders and what the services and the agent kept about their payments.

The language model runs on the same computer as the café, so what a customer types is not sent to another company. The café accepts connections only from that computer, the database requires a password, and the logs contain no personal information.

This is enough for a demonstration but not for a real shop. Nothing is encrypted, neither on the network between the services nor on disk, so the administrator of the computer can read everything. Login attempts are not limited, email addresses are not verified, and the model service may keep the last text it read in memory until it is stopped, even if the account is deleted.

## The ordering assistant

Customers can order from the *barista*, an assistant based on the language model Qwen2.5-3B-Instruct. With three billion parameters, the model is small enough to run without a graphics card. A customer can type an order ("two bags of dark roast please"), a wish ("something warm, not too strong, under \$5") or a follow-up on the products just shown.

A model of this size makes mistakes, so we gave it a narrow task. It only turns the text into a structured request: products and quantities for an order, keywords for a wish, or a refusal. Ordinary code does the rest. It chooses the products that match a wish, explains each choice and sets every price. It also reads the text itself, and its reading takes precedence for a wish: the maximum price always comes from the text, and if the customer excludes milk or caffeine, the model cannot bring them back. The customer never sees the model's own words. Lines of the basket that may differ from what was typed are marked, although this does not catch every mistake. Nothing is charged until the customer has seen the total and confirmed the payment.

No language model is asked inside a run. The barista reads the text beforehand, and the scripted model of Section \ref{sec:harness} then repeats the confirmed amount and address to the agent. In the experiment, the scripted model serves as a control. Here it has a second use. A crashed run may plan again, and a live model asked twice might decide on a different amount. Without the fix, that would be a second, different payment.

## Accuracy of the assistant

We wrote 75 texts and set a minimum score for each kind before we tested the barista. Our first version understood only 1 of the 25 wishes. We changed the prompt, moved more of the reading into code, and tested again with the same texts. Now only the orders missed their minimum, with 26 of 30. After further changes to the code we tested a third time. Table \ref{tab:barista} shows this result. Since the texts were no longer new to us, it is probably better than what other customers would see.

| Texts | Correct | Minimum |
|--------------------------------------------|----------|-----|
| Orders | 28 of 30 | 27 |
| Wishes | 23 of 25 | 20 |
| Follow-ups | 9 of 10 | 8 |
| Other texts, nothing added to the basket | 10 of 10 | 10 |

: Accuracy of the barista. \label{tab:barista}

All four minimums were met, but not by the model alone. When we tried out the shop, the model did not read some plain orders, so our code now reads such an order itself. In this test our code read two of the 28 orders after the model had failed. We knew before the test that the change would help with these two, and without them the result would again be 26. In the two orders that are still wrong, the barista added a wrong product but marked it for the customer to check. An earlier version of the shop, with half the products, had read 27 of the 30.

The model helps less with wishes than we expected. Our code alone, reading the words of the text, understood 24 of the 25 wishes, and the keywords of the model alone 14. The model is needed to tell a wish from other texts, such as the question "is the coffee fair trade?", and to work out which products are ordered and how many. The median answer took about 2.1 s on the MacBook, which was also busy with other work. On the ThinkPad X270, two orders took 8.3 and 16.4 s.

## Demonstration

We placed the same order four times on the MacBook, with the live model. The customer typed "I'd like 3 medium roast and one travel mug", and each time the barista put the right products in the basket, for \$64.50. Table \ref{tab:recorded} shows what was charged.

| Failure | Fix | Charges | Charged in all | Receipts |
|-----------------------------------|------|---------|------------|---------|
| The agent crashes just after the payment | Off | 2 | \$129.00 | 1 |
| The agent crashes just after the payment | On | 1 | \$64.50 | 1 |
| The payment's reply is lost | Off | 2 | \$129.00 | 1 |
| The payment's reply is lost | On | 1 | \$64.50 | 1 |

: One order with each failure, without the fix and with it. \label{tab:recorded}

In the first case, a new worker started after the crash, knew nothing of the payment, and charged the card again 1.5 seconds after the first charge. With the fix, the new worker found the stored result and did not pay again. After a lost reply, the same worker tried again. Without the fix it paid twice, and with the fix it first asked the payment service and found the payment. In both cases without the fix, the customer still received only one receipt. The last case is the weakest evidence, since with the fix the records look the same whether or not the reply was really lost.

# Related Work

**Duplicate effects of LLM agents.** The study by Li is the closest to ours [@li2026exactlyonce]. It varies the model, the harness and the contract of the tool, and injects faults in the services. We hold the model fixed and kill the process that runs the agent inside a checkpointing runtime. Both studies point to the same remedy, a key that the service honours. Mansoor, Phadke and Rana wrap tool calls with checks before and after, and with idempotency keys, and evaluate the wrapper in simulation [@mansoor2026verified]. Our client half performs the same kind of check, with the weakness described in Section \ref{sec:fix}.

**Transactions and logs for agents.** Atomix holds back the effects of an agent until no earlier conflicting work can still arrive [@mohammadi2026atomix]. LogAct puts intentions in a shared log before they are executed [@balakrishnan2026logact], an idea that our client half uses too. Both change how an agent is executed. We leave the runtime as it is and wrap the call. Sagas compensate the earlier steps when a later one fails for good [@garciamolina1987sagas]. This answers a different question, and a compensation must not happen twice either.

**Security.** ACRFence observes that an agent restored from a checkpoint may form a slightly different request, which the server takes for a new one [@zheng2026acrfence]. Our key does not depend on the arguments, so there our fix refuses the call instead of performing it again. Xu et al. store an authorization durably against reuse [@xu2026caplease].

**Testing by faults.** Our method follows a tradition in distributed databases: inject faults, record a history, and let a checker judge it, as Elle does for transactions [@kingsbury2020elle]. Our checker is simpler, because the correct outcome is known.

**Keys in practice.** The rules of our server half are close to published ones. Our service answers with the status codes that the Internet-Draft proposes for a missing, a reused and a busy key [@ietf-idempotency-key-09]. Stripe, in version 1 of its API, removes keys once they are at least 24 hours old [@stripe-idempotent]. Our service keeps every key for the lifetime of the deployment, which a production service could not do.

**Contribution.** Idempotency keys are not new. Our contribution is to show at which exact points a widely used runtime repeats an effect after a crash, that a common retry policy does the same after a lost reply, and that a fix built outside the runtime removes these duplicates, together with what it costs.

# Limitations {#sec:threats}

**A service that restarts.** The fix does not survive a restart of the payment service in the middle of a run, in the café as well as in the experiment. The service keeps in memory that deduplication is on, so after a restart it performs a repeated call again. With the client half alone, it no longer answers the question about past payments, and the client reports an unknown outcome instead of paying again. Storing the setting together with the keys would close this gap.

**The late commit.** We did not measure the one planned fault that separates the two halves of the fix. In practice, it could occur when a service stops for longer than the ten seconds that the client waits.

**At most one payment.** The fix prevents the second charge but does not guarantee the first. If the last attempt fails, the order may not have been paid.

**Placement of the faults.** Each run has one fault, at a point we chose. The results therefore show what happens at these points, not how often a crash would hit them in practice. Because our runs repeat the same path by design, 30 equal results mainly show that the path is repeatable. We did not try two crashes in one run, a failure of Postgres, or a failure of the network between machines, and each run stayed within one machine. To reach T5, the worker waits until its writes are saved. A real crash can come slightly earlier and then has the effect of T4.

**One runtime and one workload.** The results hold for LangGraph 1.3.4 and two tool calls in sequence. We did not try parallel branches or long runs. Two of the values in our key, the super-step and the path, are not documented as stable, so an upgrade of LangGraph would have to be tested. Our services are also simpler than real ones, many of which offer no way to look up a payment by its key.

**Timing.** The machines were shared with other work, the benchmark covers one tool in one durability mode, and we did not test the differences for statistical significance. The two laptops shared the runs, and the results do not record which of them made a run or which one was timed.

**The café.** We tested the barista with our own texts only. It read 28 of the 30 orders correctly, two of them only through our code, and it should not be relied on for allergies. No payment of the café was made on an x86_64 machine: on the ThinkPad X270 we only started it and let the barista read two orders. All data of the café is held in memory and is lost when the containers are removed.

# Conclusion

A runtime that saves the state of an agent does not save what the agent has already done. In our experiment, LangGraph repeated the payment in every run in which the worker was killed between the payment and its record, and no durability mode prevented it. A lost reply had the same result, through an ordinary retry policy.

The fix needs no change to the runtime. Each step gets a key, the agent writes down its intention before it acts, and the service performs each key only once. With this, no run had a duplicate. It added 5.0 ms to a call on the workstation and 28.4 ms on the laptop, where we had aimed for less than 10 ms. In the café, the same crash costs the customer \$129.00 without the fix and \$64.50 with it.

The next steps are to measure the late commit, to make the fix survive a restart of the service, and to repeat the experiment with a second runtime. A live model inside the run would be the most interesting extension, since a model that is asked again may change its mind.

\Needspace{20\baselineskip}

# References {.unnumbered}
