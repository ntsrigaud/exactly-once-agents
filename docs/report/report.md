---
title: "Exactly-Once Tool Calls for LLM Agent Runtimes"
subtitle: "Term project report. CSIE52400/CSIE71900/CSIEM0140 Distributed Systems, National Dong Hwa University"
author: "[AUTHOR NAME AND STUDENT NUMBER: TO BE FILLED IN]"
date: "December 2026"
lang: en
bibliography: references.bib
link-citations: true
---

# Introduction

A customer orders two bags of coffee, and a software agent pays for them. The payment service charges the card, and then the agent crashes, before it has noted that it paid. It is started again, finds no trace of the payment, and pays a second time. The customer made one order and was charged twice.

Agents built on language models can meet this problem, because the runtimes they use save the state of a run and continue it after a crash. The state is saved once. The action on the outside world can still happen twice.

This project does three things:

- **It measures the problem.** An experiment kills the agent at chosen points, or loses the reply of the payment service, and counts what the services really did: 4320 runs of one runtime, LangGraph, on two processor architectures.
- **It removes the duplicates.** The agent writes down what it is going to do before it does it, and the service recognises a payment it has already made. Under the failures that were run, no run with this fix held a duplicate. Section \ref{sec:evaluation} says what it costs.
- **It shows both in an application.** A small online café has accounts and an assistant based on a language model, and an agent makes its payments. One order can be made to fail and be charged twice, or, with the fix, once.

The report first presents the experiment and the fix. Section \ref{sec:application} is about the application and the requirements of the course. The last sections compare the work with that of others and say what it does not show. The design documentation, a second document, describes the parts and the data of the application in detail.

# Background {#sec:background}

## Invocation semantics

A program that calls a service over a network can lose the request, the reply, or the service itself. What the caller may then assume about the call is its *invocation semantics*. The textbook account builds it from three choices: whether the request is sent again, whether the server filters duplicates, and whether a duplicate is executed again or answered with the first reply [@coulouris2012distributed, sec. 5.3].

| Request sent again | Duplicates filtered | On a duplicate | Semantics |
|--------|--------|------------|--------|
| No | Not applicable | Not applicable | Maybe |
| Yes | No | Execute again | At-least-once |
| Yes | Yes | Send the stored reply | At-most-once |

: The three invocation semantics. \label{tab:semantics}

An operation is *idempotent* when doing it twice has the effect of doing it once. At-least-once is harmless for it, as long as no other operation comes between the repeats. For a payment it is not.

*Exactly-once* means that the effect happens once whatever fails. Neither side of the network can give it alone: the caller must go on until it knows the outcome, and the server must recognise a call it has already performed. Then the request may arrive many times and the effect happens once. This is an instance of the end-to-end argument, which has the suppression of duplicate messages among its examples: only the application at the end points can make the function complete [@saltzer1984endtoend].

The usual tool is an *idempotency key*. The caller gives each logical request a name, sends the same name with every retry, and the server keeps the reply under that name. Payment interfaces work this way [@stripe-idempotent], and an Internet-Draft describes an HTTP header for it [@ietf-idempotency-key-09].

## Agents, runtimes and checkpoints

An *agent* is a program in which a large language model (LLM) decides the next action and the program carries it out. An action on the outside world is a *tool call*: charge a card, send an email. An *agent runtime* runs such programs and lets them survive a crash.

LangGraph, the runtime studied here, describes an agent as a graph. A *node* is a function; nodes run in rounds called *super-steps*. After each super-step the runtime can save the state of the run, a *checkpoint*, in a database. A run is identified by its *thread*, and a run that stopped can be resumed from the last checkpoint of its thread. When checkpoints are saved is the *durability mode* [@langgraph-checkpointers]:

- `exit`: only when the run ends. A process that is killed leaves nothing.
- `async`: in the background, while the next super-step runs.
- `sync`: before the next super-step starts.

Under `async` and `sync` the runtime also saves the result of each node as soon as the node finishes, before the checkpoint of its super-step. These are the node's *pending writes*. On a resume, a node with saved writes is skipped and one without is run again. We checked this on the versions we pinned, by killing processes on a real Postgres database (ADR 0002; an ADR is one of the numbered design decisions in the directory `docs/adr` of the repository).

So an action can be executed twice. The documentation says that a node is run again from its start after a crash, and advises to send a stable idempotency key with a side effect [@langgraph-faulttolerance]. The user of the runtime has to provide that key.

## The same gap elsewhere, and what it does

The Model Context Protocol (MCP) is a common way to connect agents to tools. Its version of 28 July 2026 removed the means to resume a broken stream. The change log states: "A broken response stream loses the in-flight request; clients **MUST** re-issue it as a new request with a new request ID" [@mcp-2026-07-28]. The server then sees a new request. In the pages we read, the protocol defines no key by which it could recognise the first one.

Li measured duplicate effects of LLM agents in a sandbox of simulated services, named LIMBO, that injects faults [@li2026exactlyonce]. With frontier models, 56% of the episodes in which a write committed late ended with a duplicate, and 74% of those in which a write was delivered twice. Over all the faults it compared, offering an idempotency key on every write lowered the duplicate rate from 28% to 4%. The paper marks these last runs as exploratory, since they were added after its hypotheses were registered.

The paper also gives a limit. Its abstract states: "We prove that no verification-only policy is exactly-once under late commits without a bound on in-flight time." A *late commit* is a write that is performed after its caller gave up waiting. A *verification-only* policy looks at the service to find out whether the write happened, and sends it again if not. In the full text the claim is Proposition 1, with its proof. It concerns us directly, because half of our fix is such a policy (Section \ref{sec:fix}).

# Problem and Research Questions

An agent charges a customer and then sends a confirmation. The payment service commits the charge and replies. The process that runs the agent, the *worker*, is killed before the runtime has saved the result. A new worker finds no result for the node, runs it again, and charges a second time. In the end the state of the agent holds one charge and the payment service two: two records of one fact disagree. We ask when this happens, how to remove it, and at what cost.

The three hypotheses were written in the project plan of 18 December 2026, before the experiment was run, and are shortened here with no claim changed. Section \ref{sec:evaluation} answers them, also where they were wrong or not tested. H1 was no blind guess: a probe of the same day had killed and resumed a small LangGraph graph. T2 to T6 name the faults of Table \ref{tab:faults}.

**RQ1: at which crash points does the runtime duplicate or lose a tool effect, under each durability mode?**

**H1.** Under `exit` nothing is durable until the run ends, so every crash after the charge commits (T4, T5, T6) restarts the whole run and duplicates the charge. Under `async` and `sync`, a crash after the tool commits and before the node's writes are saved (T4) and a lost reply (T3) duplicate the effect in close to 100% of the runs. A crash after the writes are saved (T5) does not. `sync` changes when checkpoints become durable, not whether a committed call is run again.

**RQ2: do a key for the logical step, a log of intentions in the client and deduplication in the server bring the duplicate rate to zero, without a change to the model or the workload, and at what cost?**

**H2.** With both halves of the fix the duplicate rate is 0 in every cell; at 30 runs the upper bound of the 95% interval is about 11%. The added median time per tool call is under 10 ms on a local Postgres.

**RQ3: which half of the fix is necessary under which fault?**

**H3.** The client half alone fails under a late commit. The server half alone fails when the key is not stable across a resume. Both together succeed in every cell.

# Coverage of the Project Proposal

The proposal of 30 September 2026 (HW1) planned a study of three runtimes. This project carries out its core on one runtime. Table \ref{tab:proposal} says what was done and what was left out.

| Concept of the proposal | In this project |
|---------------------|-----------------------------------|
| Runtimes save state once but run actions again | Shown: a crash after the reply gives two charges |
| Faults, a ledger of effects, a checker and a matrix of durability modes | Done |
| Several recovery designs under the same faults | Three durability modes of one runtime. `exit` starts the run again, `async` and `sync` resume it. A second runtime is future work |
| Faults: killed worker, dropped stream, database failover, partition | Killed worker and lost reply. A late commit was planned and cut. Database failover and partitions are future work |
| Fix: log of intentions, deterministic key, reconcile on resume | Done, with a key for the logical step in place of the runtime's own checkpoint and task ids |
| Fix: deduplication in the server | Done |
| Fix: one transaction for the tool's result and the runtime's pending writes | Future work |
| MCP: a broken stream is sent again under a new id | Argued from the specification only. Our tools speak plain HTTP |

: The proposal and what this project covers of it. \label{tab:proposal}

The time left in December allowed one runtime to be studied with care, not three, and LangGraph's durability modes already are different recovery designs. The application of Section \ref{sec:application} was added later, for the course's guide of 24 December.

# Harness and Docker Design {#sec:harness}

## The workload and its model

The workload, W1, is a LangGraph graph of four nodes: `plan`, `charge`, `notify` and `done`. In `plan` a model decides two tool calls. `charge` calls the payment service, `notify` calls the email service. The correct outcome of a run is one charge and one email.

W1 also gives `charge` and `notify` a *retry policy*, a setting that LangGraph offers and the workload chooses: after a connection error the same worker runs the node again, at most three times in all. Any other error, a timeout included, ends the worker. This policy makes the second call after a lost reply (T3 in Table \ref{tab:faults}).

The model of the experiment is *scripted*: it returns the same two tool calls in every run. It is a control. Our question is what the runtime does with a call the model has already decided, so the decision must not vary. With a live model, a difference between two runs could come from the model as well as from the fault. The scripted model has the interface of a real chat model, so the graph is the one a real model would drive (ADR 0006). The live model of this project belongs to the application: it reads a customer's text before a run starts and takes no part in the experiment (Section \ref{sec:application}).

## Services, ledger and supervisor

The stack has these processes, which speak HTTP and the Postgres protocol:

- **Two tool services**, payments and email. Each writes every call it performs as one row of its *ledger*, with the run, a hash of the arguments and the key if there is one. The ledger never filters duplicates by itself. It is what we count.
- **The agent host.** For each run it starts a *supervisor*, which starts the worker, notices its death, and starts a new one, at most three times. A new worker resumes the thread when it holds a checkpoint. When it holds none, the worker submits the input again. The decision does not depend on the durability mode.
- **Postgres 17**, which holds the checkpoints, the ledgers and the tables of the fix.
- **The harness**, which configures the services for a run, starts it, and collects the evidence.

## Faults

A run has at most one fault, injected at a named point and never at random, so a cell can be repeated.

| Fault | Where it strikes | What it stands for |
|------|------------------------|----------------------|
| T2 | Worker, before the request is sent | A crash before any effect |
| T3 | Service, after the commit: the connection is reset. The worker lives, and W1's retry policy calls again | A lost reply |
| T4 | Worker, after the reply, before the node ends | A crash between the effect and its record |
| T5 | Worker, after the node's writes are saved, before the checkpoint | A crash after the first record |
| T6 | Worker, after the checkpoint | A crash after the full record |

: The faults. Each strikes the first tool call of a run, the charge. \label{tab:faults}

T2, T4, T5 and T6 end the worker with the signal `SIGKILL`, which a process cannot catch: no cleanup code runs. The services and the database go on. Under `exit` nothing is saved during a run, so T5 and T6 are the same moments of the program but nothing has been recorded there.

## From a run to a rate

A *cell* is one combination of durability mode, fix and fault. After each run a checker reads the ledgers, the final state of the agent and the events of the supervisor. It decides three things by fixed rules (ADR 0008). A *duplicate* is a ledger row beyond the expected one. A *missing* effect is an expected one without a row. A *belief mismatch* is a run whose final state says "done" but names other effects than the ledger.

Each rate is given with its 95% Wilson score interval [@wilson1927probable], because most cells were expected at 0 or at 1, where the usual normal approximation shrinks to a single point.

## One image, two ways to start it

All code, its locked dependencies and the Postgres server are in one Docker image. The base image is pinned by digest and the packages by version (Python 3.12.16, LangGraph 1.3.4, Postgres 17.12). The image is started in two ways. With Docker Compose each process has a container of its own, on an internal network, without administrator rights and with a read-only file system. In continuous integration (CI) the same processes run in one container, because a CI job there cannot start others. **All results of the experiment come from the second way.** Each run records the commit, the image and the machine's architecture beside its result.

The runs were made on two classes of machines. Class arm64 is one workstation, an NVIDIA GB10 with 20 cores. Class amd64 is two laptops of two cores each, a Dell Inspiron 5566 (Intel Core i7-7500U) and a ThinkPad X270 (Intel Core i5-6300U). A job had at most 4 processors and 8 GiB of memory on the first class, and 2 processors and 4 GiB on the second. All three machines also served other work.

# The Fix {#sec:fix}

The fix has two halves that share one key. Neither changes the workload or the business logic of the services: the client half wraps the tool call, the server half sits in front of the ledger. ADR 0007 is the full protocol.

## A key for the logical step

The key must be the same when a step is executed again, and different for every other step. It is a hash of five values: the thread, the number of the super-step, the name of the node, the path of its task in the graph, and the position of the call within the node. The first four are visible to a node in LangGraph.

The runtime's own identifier of a task would be the obvious choice, and it is the wrong one. It is derived from the checkpoint the step started from. Under `async` that checkpoint may not have been saved when the worker died, and the step then runs again with a new id. We forced this case and saw the id change while the five values above did not (ADR 0002).

## Client half: write the intention first

The client keeps a table of *intents* in the agent's database. For each call it does the following:

1. Insert the key with the state `intended`, and commit.
2. Send the request with the key.
3. When the reply arrives, store it and set the state to `committed`.

A step that is executed again finds its row. If the state is `committed`, the stored reply is returned and no request is sent. If it is `intended`, the outcome is not known, and the client *reconciles*: it asks the service for an effect with this key (*read-back*). If there is one, it is taken as the result. If there is none, the request is sent again. A client that can neither ask nor rely on the server reports the outcome as unknown and does not send.

## Server half: perform a key once

The service keeps a table of the keys it has performed, each with its reply. For each request it takes a lock on the key, in one database transaction. If the key is known, it answers with the stored reply. Otherwise it writes the ledger row and the reply together and commits. A second request with the same key that arrives in the meantime waits for the lock, for at most three seconds. The ledger row and the stored reply cannot exist without each other, and two simultaneous requests cannot both be performed. A key that comes back with other arguments is refused.

All this has one condition: the service must know that deduplication is on for the run. It is told so before the run and holds it in memory only. A service that restarts in the middle of a run forgets it, and performs a repeated call again although its table still holds the key. This limit is known (Section \ref{sec:threats}).

While the condition holds, this is the third row of Table \ref{tab:semantics}: the effect happens at most once. It happens exactly once if one of the attempts completes, and the supervisor starts at most three new workers.

## What each half can do alone

The experiment runs each half alone and both together (Table \ref{tab:fix}).

| Fix | Key sent | Intent log and read-back | Server deduplicates |
|----------|--------|----------------|--------------|
| `none` | no | no | no |
| `client` | yes | yes | no |
| `server` | yes | no | yes |
| `both` | yes | yes | yes |

: The four values of the fix. \label{tab:fix}

With `client` alone, an empty answer to read-back is taken to mean "it did not happen". That is wrong while an earlier request is still on its way: it can commit after the question was asked. This is the late commit of Section \ref{sec:background}, and `client` is a verification-only policy in the sense used there. With `server` or `both`, the late request and the repeated one carry the same key, and the service performs only one of them, under the condition just named.

# Evaluation {#sec:evaluation}

## What was run

The matrix has 72 cells: three durability modes, four values of the fix, and six columns of faults, one of them without a fault. Each cell was run 30 times on each class of machines. That is 2160 runs per class and 4320 in all. No run failed, and no run missed an effect. Every number of this section is computed from the frozen result files in the repository, which hold one row per run.

## RQ1: where an effect is duplicated

Table \ref{tab:baseline} shows the cells without a fix. The two classes gave the same counts, so each is shown once.

| Durability | No fault | T2 | T3 | T4 | T5 | T6 |
|---------|--------|--------|--------|--------|--------|--------|
| `exit` | 0 of 30 | 0 of 30 | 30 of 30 | 30 of 30 | 30 of 30 | 30 of 30 |
| `async` | 0 of 30 | 0 of 30 | 30 of 30 | 30 of 30 | 0 of 30 | 0 of 30 |
| `sync` | 0 of 30 | 0 of 30 | 30 of 30 | 30 of 30 | 0 of 30 | 0 of 30 |

: Runs with a duplicate charge, without a fix, on each class. \label{tab:baseline}

**H1** is confirmed in every cell it names. A crash at T4 and a lost reply at T3 duplicate the charge in every run, under every mode. T5 and T6 duplicate it only under `exit`, where nothing had been saved. Between `async` and `sync` there is no difference in these counts. Waiting for the checkpoint does not help against T4, because the crash comes before there is anything to save.

T3 is not a crash. The worker lives, and the retry policy of the workload makes the second call, so no durability mode can help. Of the 240 runs per class with a duplicate, 90 are those of T3. The other 150 follow a crash, after which the step is executed again. So RQ1 has two answers: resuming or restarting a run repeats the effect at T4 in every mode, and at T5 and T6 under `exit`. At T3 the policy repeats it. The matrix was not run without it.

In each of the 240 runs, the final state of the agent also contradicts the ledger. The agent reports success and holds one charge. Nothing in its state hints at the other.

![Runs with a duplicate effect under `exit`. Each cell gives the rate, its interval and the count. \label{fig:exit}](../../experiments/figures/heatmap-exit.svg){width=72%}

## RQ2: what the fix removes and what it costs

Figures \ref{fig:exit}, \ref{fig:async} and \ref{fig:sync} show the whole matrix, one figure for each durability mode. Each value of the fix has 540 runs per class. Without a fix 240 of them hold a duplicate. With `client`, `server` or `both` the number is 0. The faults still happen: a killed worker is still restarted, and a lost reply is still followed by a second attempt. Only the second charge is gone.

Zero in 30 runs is not a rate of zero. The Wilson interval of such a cell is [0.0000, 0.1135]: a true rate of up to 0.1135 would be compatible with what we saw. The cells that always duplicate have the interval [0.8865, 1.0000], so the effect of the fix is not in doubt. But these runs do not prove that a duplicate is impossible. The argument for that is the protocol: with `server` and `both`, one transaction per key. It holds only as long as the service knows that deduplication is on for the run, so not across a restart of the service, which no run of the matrix tries (Section \ref{sec:threats}).

![Runs with a duplicate effect under `async`. \label{fig:async}](../../experiments/figures/heatmap-async.svg){width=72%}

![Runs with a duplicate effect under `sync`. The counts are those of `async`. \label{fig:sync}](../../experiments/figures/heatmap-sync.svg){width=72%}

The cost was measured apart from the matrix. A benchmark timed single calls of the payment tool, without a fault, under `sync`: 5 repetitions of 200 calls for each value of the fix, 1000 calls in all. Figures \ref{fig:arm64} and \ref{fig:amd64} give the median (p50) and the time that all but one call in a hundred stay within (p99).

![Time of one call on class arm64. \label{fig:arm64}](../../experiments/figures/latency-arm64.svg){width=72%}

![Time of one call on class amd64. The axis is not that of Figure \ref{fig:arm64}. \label{fig:amd64}](../../experiments/figures/latency-amd64.svg){width=72%}

**H2** has two parts. The first, no duplicate in any cell with both halves, is confirmed within the interval above. The second, less than 10 ms of added median time, holds on arm64 and does not hold on amd64. With both halves the median grows by 5.026 ms on arm64 and by 28.450 ms on amd64.

The data explain the difference only in part. The laptops are slower before any fix: a plain call takes 25.726 ms there, 4.2 times the 6.100 ms of the workstation. Relative to the plain call, a call with both halves takes 1.82 times as long on arm64 and 2.11 times as long on amd64. So most of the gap goes with the slower machine. The hypothesis set an absolute bound and named no machine, which was its mistake. We did not measure the parts of a call, so we cannot say which of them is slow on the laptops.

We draw no conclusion from the p99. On amd64 the p99 of a plain call, 191.653 ms, is above that of a call with `server`, 107.558 ms, although the second does more work. The tail there shows the noise of the machine more than the cost of the fix.

| Class | 0 | 1 | 2 | 3 | 4 |
|--------|--------|--------|--------|--------|--------|
| arm64 | +5.591 | +4.717 | +5.189 | +4.972 | +4.678 |
| amd64 | -3.161 | +28.463 | +28.772 | +28.651 | +28.587 |

: Median of `both` minus median of `none`, in ms, in each repetition. \label{tab:repetitions}

In Table \ref{tab:repetitions} every repetition agrees on arm64. On amd64 four of the five agree, and the first one, numbered 0, does not. In that repetition a plain call had a median of 57.287 ms and a call with `client` one of 197.618 ms, far above their later values. We do not know what disturbed it. The four others lead to the same conclusion.

## RQ3: which half is needed

**H3** is confirmed in one of its three parts and was not tested by the matrix in the two others.

- *Both halves together succeed in every cell.* Confirmed, within the interval above. But `client` alone and `server` alone also succeed in every cell. The matrix shows no fault that needs both.
- *The client half alone fails under a late commit.* The late commit was not measured. It was planned as a seventh column of the matrix and was cut from the scope before the matrix was run. A test of the repository does build such a case: it holds the first request in the database until the client has given up and asked. The ledger then holds more than one charge under `client` and exactly one under `both`. This shows that the case exists. It gives no rate.
- *The server half alone fails when the key is not stable.* Not measured either. Our key was stable in every cell. A test shows that a key built from the runtime's task id does change across a crash under `async`.

What we can say is narrower than H3. Under a killed worker and a lost reply, either half is enough. The reason to use both is the late commit, and it rests on the protocol, on that one test, and on the proposition of Li, not on the matrix. If only one half can be built, the server half is the better one: it covers the late commit, as long as the service does not restart in the middle of the run, and it adds less to the median on both classes. But the owner of the service has to build it. The client half needs only a service that can be asked.

## Two architectures

All 72 cells have the same counts on both classes. The crash points are built for it: where the path of a run depends on what was saved, the worker waits for that save before it is killed, so a slower machine takes the same path. Equal counts do not show that timing can never matter. The speed does differ: the medians of the recovery time, from the crash to the end of the run, lie between 773.028 and 923.253 ms in the cells of arm64 and between 1880.391 and 2027.786 ms in those of amd64. Table \ref{tab:summary} sums up the evaluation.

| Hypothesis | Outcome |
|-------------|---------------------------------------|
| H1 | Confirmed in every cell it names |
| H2, no duplicate | Confirmed: none in any cell with `both`, with an upper bound of 0.1135 on the rate of a cell |
| H2, added time | Holds on arm64 (+5.026 ms). Does not hold on amd64 (+28.450 ms) |
| H3, both succeed | Confirmed, but either half alone succeeds too under the faults that were run |
| H3, each half fails alone | Not measured by the matrix. The late commit was cut, and the key was always stable |

: The hypotheses and what was measured. \label{tab:summary}

# The Application {#sec:application}

## A café whose agent pays

The application is an online café with 20 invented products: drinks, pastries, coffee beans and gear. A customer registers, fills a basket, checks the order and confirms it. An agent then charges the card and sends the receipt. No real card, email or product is involved: the two tool services only write rows in their ledgers. We chose a shop because everybody understands what it means to be charged twice for one order (ADR 0013).

The application is six services in containers of their own. Four are those of the experiment: the agent host, the payment service, the email service and Postgres. The web application and the service of the language model are added. The agent, the ledgers and the fix are not changed, and every run uses the mode `sync`. The web application must not double a payment itself: a confirmed order starts at most one run, and a run is sent to the agent host at most once, even when the answer is lost (ADR 0012).

For the demonstration, a user can switch the fix off and let the next order fail, by a crash of the agent just after the payment (T4) or by a lost reply (T3). The application then lists the steps of the order from the records of the services and the agent.

## Accounts, consent and personal information

Each user has an account with a user name and a password. The password is stored only as a salted hash (scrypt), and the token of a login as a hash too. Users see only their own orders. Another user's order is answered as if it did not exist.

Consent comes before anything is stored. At the registration the user is shown a text that names each kind of information, and has to agree to it. The server checks the version that was agreed to before it looks at the user name, and stores nothing without it. The version and the time are stored with the account. The café's text is version 3, since an order now also holds the options of a product, such as the milk. An account that agreed to an older version can read and delete its data and store nothing new. Deleting an account removes its orders and what the services and the agent stored of its payments.

**What is protected.** The language model runs in the application's own stack, so what a customer types is sent to no other computer. One port is open, for the same computer only. The database asks every service for a password. The logs hold nothing personal.

**What is not.** Whoever administers the computer can read everything, and nothing is encrypted, neither on the connections nor where it is stored. Attempts to log in are not limited. Nobody checks that an address belongs to the user. The model service may keep the last text it read until it is stopped, also after the account is deleted. The file `docs/guide-traceability.md` has the full list.

## The barista: what the model does and what code does

The AI of the application is its *barista*, the language model Qwen2.5-3B-Instruct. It has three billion parameters and runs on the processor of the same computer. Its licence allows research and evaluation only. A customer can type an order ("two bags of dark roast please"), a wish ("something warm, not too strong, under \$5") or a follow-up about products that were just shown.

The model turns the text into exactly one call: the products and quantities of an order, keywords for a wish, or a refusal. The rest is code (ADR 0014):

- It reads the words of the text itself, and for a wish they count before the model's keywords. The highest price is always read by code. If the text says no milk or no caffeine, no keyword can undo it.
- It chooses the products that fit from the facts of the menu, writes the reason for each, and sets every price. The model is given no price, and its own words are never shown.
- It marks a line of the basket that may not be what was typed.

The customer then checks the order and confirms it, and nothing is charged before that.

No language model is asked inside a run. The barista reads the text before the run, and the run gets the amount and the address of the confirmed order. Inside the run the scripted model of Section \ref{sec:harness} repeats this decision. In the experiment it is a control: the decision never varies, so a difference comes from the fault (ADR 0006). In the application it has another reason. A crashed run can execute `plan` again, and a live model that is asked twice may decide on another amount. Without the fix that would be a second, different payment, and with it a refused call.

## How well the barista reads

It was measured once, with 75 typed texts, in one run on a MacBook (arm64). We wrote the texts and set the bar before the measurement.

| Texts | Right | Bar |
|--------------------------------------------|----------|-----|
| Plain orders, read exactly | 26 of 30 | 27 |
| Wishes, understood | 23 of 25 | 20 |
| Follow-ups, read exactly | 9 of 10 | 8 |
| Texts that are no order, nothing put into the basket | 10 of 10 | 10 |

: The measurement of the barista. \label{tab:barista}

The bar for plain orders was missed by one. We did not change the bar, and accepted the barista all the same (ADR 0014, Section 9). Of the four missed orders, two were declined, and two gave another product with a mark that asks the customer to check. Version 0.3.0 of the application, with half the menu and an assistant that read orders only, had read all four correctly. The café understands more kinds of text, and lost these orders.

What does the model add? For the wishes themselves, nothing that we could count: the words of the text, read by code alone gave 24 of the 25, and the model's keywords alone 14. The model tells what kind of text it is. Words alone would find a wish in the question "is the coffee fair trade?". It also says which products are ordered and how many, and which of the products shown are meant.

The median time was 2.32 s. On the ThinkPad X270, the barista read two orders of two correctly, in 8.3 and 16.4 s.

## One order, charged twice and charged once

We recorded one order four times on the MacBook, with the real model (`docs/app/recorded-run.md`). The customer typed "I'd like 3 medium roast and one travel mug", and the barista made the right basket of it each time, for \$64.50.

| Failure | Fix | Charges | Charged in all | Receipts |
|-----------------------------------|------|---------|------------|---------|
| The agent crashes just after the payment | Off | 2 | \$129.00 | 1 |
| The agent crashes just after the payment | On | 1 | \$64.50 | 1 |
| The payment's reply is lost | Off | 2 | \$129.00 | 1 |
| The payment's reply is lost | On | 1 | \$64.50 | 1 |

: One order with each failure, without the fix and with it. \label{tab:recorded}

In the first row the card was charged at 09:44:57.926 and the agent crashed. A new worker started, did not know of the payment, and charged the card again at 09:44:59.396. In the second row the new worker found the stored result and did not pay again. In the third the same worker repeated the call. In the fourth it asked the payment service first and found the payment. The four orders cost \$258.00, and \$387.00 was charged. The last row proves least: with the fix on, the records are the same whether or not the reply was really lost. These are demonstrations. The rates are in Section \ref{sec:evaluation}.

## What the course asks for

Table \ref{tab:guide} follows the four requirements (R) and the seven items to submit (S) of the course's guide. The file `docs/guide-traceability.md` gives the files and tests of each. On 29 December 2026 the video, the public repository with the released image, and the check of the submission on a clean machine were still to be done.

| | The guide's words | What meets it |
|---|-----------------------------------|--------------------------------------|
| R1 | "Must involve the coordination between multiple entities over the networks." | Six services, which charge an order once with the fix on, also when a worker dies |
| R2 | "Must use AI in the application." | The barista |
| R3 | "must include user registration and username/password protection" | Accounts, hashed passwords, sessions |
| R4 | "Must have user consent before collecting any personal information." | Consent with version and time, and the protection described above |
| S1 | "Program files" | `src/eoa/app/`, `src/eoa/runtime/`, `src/eoa/effects/` |
| S2 | "Data files" | `experiments/results/`, `experiments/model/results/` |
| S3 | "Any other resources needed to run your project" | `scripts/reproduce.sh`, `docker/Dockerfile` |
| S4 | "Test cases and results" | `docs/testing.md`, `RESULTS.md` |
| S5 | "Readme (or any other supplementary docs)" | `README.md`, `docs/REPRODUCE.md` |
| S6 | "Analysis/design documentation and final report (in PDF)" | The design documentation, a PDF of its own, and this report |
| S7 | "Demo video" | Shows the application, with an order charged twice and once |

: The course's guide and this project. \label{tab:guide}

# Related Work

**Duplicate effects of LLM agents.** Li's study is the closest to ours [@li2026exactlyonce]. It varies the model, the harness and the contract of the tool, and injects faults in the services. We hold the model fixed and kill the process that runs the agent inside a checkpointing runtime. The two agree on the remedy: a key that the service honours. Mansoor, Phadke and Rana wrap tool calls with checks before and after, and idempotency keys, and evaluate the wrapper in simulation [@mansoor2026verified]. Our client half does the same kind of check, and Section \ref{sec:fix} says where it fails.

**Transactions and logs for agents.** Atomix holds back the effects of an agent until no earlier conflicting work can still arrive [@mohammadi2026atomix]. LogAct puts intentions in a shared log before they are executed [@balakrishnan2026logact], an idea that our client half uses too. Both change how an agent is executed. We leave the runtime as it is and wrap the call. Sagas compensate the earlier steps when a later one fails for good [@garciamolina1987sagas]. That answers another question, and a compensation, too, must not happen twice.

**Security.** ACRFence observes that an agent restored from a checkpoint may form a slightly different request, which the server takes for a new one [@zheng2026acrfence]. Our key does not depend on the arguments, so there our fix refuses the call instead of performing it again. Xu and others store an authorization durably against reuse [@xu2026caplease].

**Testing by faults.** Our method follows a tradition in distributed databases: inject faults, record a history, and let a checker judge it, as Elle does for transactions [@kingsbury2020elle]. Our checker is simpler: it knows the right outcome.

**Keys in practice.** The rules of our server half are close to published ones. Our service answers with the status codes that the Internet-Draft proposes for a missing, a reused and a busy key [@ietf-idempotency-key-09]. Stripe, in version 1 of its API, removes keys once they are at least 24 hours old [@stripe-idempotent]. Ours keeps every key for the life of the stack, which a real service could not do.

The contribution of this project is not the key, which is old. It is the measurement: at which exact points one widely used runtime repeats an effect after a crash, that a common retry policy repeats it after a lost reply, and that a fix built outside the runtime removes the duplicate at those points at a cost we state.

# Threats to Validity of the Experiment {#sec:threats}

**One runtime and one workload.** The results hold for LangGraph 1.3.4 and two tool calls in sequence, and those of T3 for W1's retry policy. Parallel branches, subgraphs and long runs were not tried. LangGraph does not document two values of our key, super-step and path, as stable: an upgrade must be tested.

**A scripted model.** A live model that is asked again after a crash could decide another call. This is untested, also in the application.

**Simulated services.** Our services write a row and reply. Real payment and email services have their own delays, limits and failures, and many offer no way to ask for an effect by its key.

**Faults placed by hand.** Each run has one fault, on the first tool call, at a chosen point. The matrix shows what happens at these points, not how often a crash strikes there in practice. A second crash in one run was not tried, nor a failure of a service (below), of Postgres or of the network between machines. To place T5 exactly, the harness waits until the node's writes are saved. A real crash can fall between the end of the node and that save. It then acts like T4, under `async` and `sync` (ADR 0002).

**No late commit.** Of the faults that were planned, the one that separates the two halves of the fix is not in the matrix. A service that stops for longer than the client's timeout of ten seconds could cause it in practice.

**A service that restarts.** This known limit (ADR 0007) breaks the fix. The matrix does not try it. A service holds in memory that deduplication and read-back are on for a run. After a restart in the middle of the run it takes both to be off. Under `server` and `both` it then performs a repeated call again, and the ledger holds two rows for one key. Under `client` it refuses the read-back, so the client reports an unknown outcome and sends nothing. Storing the setting with the keys would close the gap.

**Deterministic runs.** The interval assumes independent runs with one rate. Ours repeat one path by design, so 30 equal results mostly show that this path is repeatable.

**Time on shared machines.** The machines had other work, and one repetition of the benchmark on amd64 was visibly disturbed. The benchmark times one tool, without faults and in one durability mode, and we tested nothing for significance. Each commit of Postgres waits for a disk that was not recorded, and the client half adds two commits to each call. The amd64 class is two machines, and a result does not say which made it.

**One host.** Every run took place in one container on one machine: no message crossed a real network.

# Limits of the Whole

Section \ref{sec:threats} is about the experiment. These limits are about the whole project.

- **The fix is no guarantee.** A late commit was not measured, and a service that restarts in the middle of a run can still charge twice, in the application too. The fix prevents the second charge and does not promise the first: when the last attempt fails, the order may not have been paid.
- **No payment of the café was made on an x86_64 machine.** There, on the ThinkPad X270, the café started and the barista read two orders. All its payments were made on one MacBook. The experiment did run on both architectures.
- **The barista was measured once**, with 75 texts of our own on one machine. This gives no rate for other texts. It read 26 of the 30 plain orders, below the bar, and it can misread any text. What stands between a misreading and a charge is the customer's check. The barista gives no advice on allergies.
- **It is a demonstration, not a shop.** All data is in memory and goes with the containers. The protections that Section \ref{sec:application} names as missing would be needed first. No automatic test starts the six containers together: that is done by hand.

# Conclusion

We asked at which points an agent runtime repeats a tool call, how to prevent it, and at what cost.

LangGraph repeated the charge in every run in which the worker was killed between the effect and its record. No durability mode prevents this, because at that moment there is nothing to save yet. A common retry policy did the same after a lost reply. The fix gives each logical step a key, writes the intention down first, and lets the service perform a key once. With either half, no run held a duplicate. With both, the median call took 5.026 ms longer on the workstation and 28.450 ms longer on the laptops, above our bound of 10 ms.

The café shows what the numbers mean for one person: the same order, with the same crash, costs \$129.00 without the fix and \$64.50 with it. It also taught us to give a small language model a small task, and to leave prices, checks and the decision to pay to code and to the customer.

The next steps are to measure the late commit, to close the gap of a service that restarts, to try a second runtime, and to put a live model inside the run. What we would tell somebody who builds such an agent is short: saving the state of a program does not save its effects. The caller and the service must agree on a name for each action.

# References {.unnumbered}
