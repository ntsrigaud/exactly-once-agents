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

*This section waits for the application and is written with it (ticket 7.2, issue #20).*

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

*Exactly-once* means that the effect happens once whatever fails. Neither side of the network can give it alone: the caller must go on until it knows the outcome, and the server must recognise a call it has already performed. Together they give what practitioners call *effectively-once*: the request may arrive many times and the effect happens once. This is an instance of the end-to-end argument, which names the suppression of duplicate messages among its examples: the function can be complete only with the help of the application at the end points [@saltzer1984endtoend].

The usual tool is an *idempotency key*. The caller gives each logical request a name, sends the same name with every retry, and the server keeps the reply under that name. Payment interfaces work this way [@stripe-idempotent], and an Internet-Draft describes an HTTP header for it [@ietf-idempotency-key-09].

## Agents, runtimes and checkpoints

An *agent* is a program in which a large language model (LLM) decides the next action and the program carries it out. An action on the outside world is a *tool call*: charge a card, send an email. An *agent runtime* runs such programs and lets them survive a crash.

LangGraph, the runtime studied here, describes an agent as a graph. A *node* is a function; nodes run in rounds called *super-steps*. After each super-step the runtime can save the state of the run, a *checkpoint*, in a database. A run is identified by its *thread*, and a run that stopped can be resumed from the last checkpoint of its thread. When checkpoints are saved is the *durability mode* [@langgraph-checkpointers]:

- `exit`: only when the run ends. A process that is killed leaves nothing.
- `async`: in the background, while the next super-step runs.
- `sync`: before the next super-step starts.

Under `async` and `sync` the runtime also saves the result of each node as soon as the node finishes, before the checkpoint of its super-step. These are the node's *pending writes*. On a resume, a node with saved writes is skipped and one without is run again. We checked this on the versions we pinned, by killing processes on a real Postgres database (ADR 0002; an ADR is one of the numbered design decisions in the directory `docs/adr` of the repository).

The state is therefore saved once, but an action can be executed twice. The documentation says that a node is run again from its start after a crash, and advises to send a stable idempotency key with a side effect [@langgraph-faulttolerance]. The user of the runtime has to provide that key.

## The same gap in the tool protocol

The Model Context Protocol (MCP) is a common way to connect agents to tools. Its version of 28 July 2026 removed the means to resume a broken stream. The change log states: "A broken response stream loses the in-flight request; clients **MUST** re-issue it as a new request with a new request ID" [@mcp-2026-07-28]. The server then sees a new request. In the pages we read, the protocol defines no key by which it could recognise the first one.

## Evidence that the gap matters

Li measured duplicate effects of LLM agents in a sandbox of simulated services, named LIMBO, that injects faults [@li2026exactlyonce]. With frontier models, 56% of the episodes in which a write committed late ended with a duplicate, and 74% of those in which a write was delivered twice. Over all the faults it compared, offering an idempotency key on every write lowered the duplicate rate from 28% to 4%. The paper marks these last runs as exploratory, since they were added after its hypotheses were registered.

The paper also gives a limit. Its abstract states: "We prove that no verification-only policy is exactly-once under late commits without a bound on in-flight time." A *late commit* is a write that is performed after its caller gave up waiting. A *verification-only* policy looks at the service to find out whether the write happened, and sends it again if not. In the full text the claim is Proposition 1, with its proof. It concerns us directly, because half of our fix is such a policy (Section \ref{sec:fix}).

LogAct makes agents reliable with a shared log [@balakrishnan2026logact]. In its words, "An intention must be appended durably to the log – along with a quorum of votes – before the agent executes it." We use the first half of this idea, to write the intention down before acting.

# Problem and Research Questions

Consider an agent that charges a customer and then sends a confirmation. The payment service commits the charge and replies. The process that runs the agent, the *worker*, is killed before the runtime has saved the result. The runtime starts a new worker, which finds no result for the node, runs it again, and charges the customer a second time. The final state of the agent then holds one charge. The payment service holds two.

This is a disagreement between two records of one fact: what the agent's saved state says it did, and what the service did. We ask when it arises, how to remove it, and at what cost.

The three hypotheses below were written in the project plan of 18 December 2026, before the experiment was run. They are shortened here, with no claim changed, and answered in Section \ref{sec:evaluation}, also where they turned out wrong or were not tested. H1 was no blind guess: the plan also records a probe of the same day, which killed and resumed a small LangGraph graph. T2 to T6 name the faults of Table \ref{tab:faults}.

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

There are two reasons for the smaller scope. The time left in December allowed one runtime to be studied with care, not three. And LangGraph's three durability modes already are different recovery designs, which can be compared on identical code.

# Harness and Docker Design {#sec:harness}

## The workload and its model

The workload, W1, is a LangGraph graph of four nodes: `plan`, `charge`, `notify` and `done`. In `plan` a model decides two tool calls. `charge` calls the payment service, `notify` calls the email service. The correct outcome of a run is one charge and one email.

W1 also gives `charge` and `notify` a *retry policy*, a setting that LangGraph offers and the workload chooses: after a connection error the same worker runs the node again, at most three times in all. Any other error, a timeout included, ends the worker. This policy makes the second call after a lost reply (T3 in Table \ref{tab:faults}).

The model of the experiment is *scripted*: it returns the same two tool calls in every run. It is a control. Our question is what the runtime does with a call the model has already decided, so the decision must not vary. With a live model, a difference between two runs could come from the model as well as from the fault. With the scripted one, it comes from the fault and from what the runtime and the retry policy do about it, and the same matrix can be compared cell by cell on two processor architectures. The scripted model has the interface of a real chat model, so the graph is the one a real model would drive (ADR 0006). The live model of this project belongs to the application: it reads a user's request before a run starts and takes no part in the experiment (Section \ref{sec:application}).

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

T2, T4, T5 and T6 end the worker with the signal `SIGKILL`, which a process cannot catch: no cleanup code runs. Only the worker dies. The services and the database go on. Under `exit` nothing is saved during a run, so T5 and T6 are the same moments of the program but nothing has been recorded there.

## From a run to a rate

A *cell* is one combination of durability mode, fix and fault. After each run a checker reads the ledgers, the final state of the agent and the events of the supervisor. It decides three things by fixed rules (ADR 0008). A *duplicate* is a ledger row beyond the expected one. A *missing* effect is an expected one without a row. A *belief mismatch* is a run whose final state says "done" but names other effects than the ledger.

Each rate is given with its 95% Wilson score interval [@wilson1927probable]. We chose this interval because most cells were expected at 0 or at 1, where the usual normal approximation shrinks to a single point and claims a certainty that a few runs cannot give.

## One image, two ways to start it

All code, its locked dependencies and the Postgres server are in one Docker image. The base image is pinned by digest and the packages by version (Python 3.12.16, LangGraph 1.3.4, Postgres 17.12). The image is started in two ways. With Docker Compose each process has a container of its own, on an internal network, without administrator rights and with a read-only file system. This is the reference for development and demonstration. In continuous integration (CI) the same processes run in one container, because a CI job there cannot start others. **All results of this report come from the second way.** Each run records the commit, the image and the machine's architecture beside its result.

The runs were made on two classes of machines. Class arm64 is one workstation, an NVIDIA GB10 with 20 cores. Class amd64 is two laptops, with Intel Core i7-7500U and i5-6300U processors of two cores each. A job had at most 4 processors and 8 GiB of memory on the first class, and 2 processors and 4 GiB on the second. All three machines also served other work.

# The Fix {#sec:fix}

The fix has two halves that share one key. Neither changes the workload or the business logic of the services: the client half wraps the tool call, the server half sits in front of the ledger. ADR 0007 is the full protocol.

## A key for the logical step

The key must be the same when a step is executed again, and different for every other step. It is a hash of five values: the thread, the number of the super-step, the name of the node, the path of its task in the graph, and the position of the call within the node. The first four are visible to a node in LangGraph.

The runtime has an identifier of its own for a task, and it would be the obvious choice. It is the wrong one. The task's id is derived from the checkpoint the step started from. Under `async` that checkpoint may not have been saved when the worker died. The step then runs again with a new id. We forced this case and saw the id change while the five values above did not (ADR 0002).

## Client half: write the intention first

The client keeps a table of *intents* in the agent's database. For each call it does the following:

1. Insert the key with the state `intended`, and commit.
2. Send the request with the key.
3. When the reply arrives, store it and set the state to `committed`.

A step that is executed again finds its row. If the state is `committed`, the stored reply is returned and no request is sent. If it is `intended`, the outcome is not known, and the client *reconciles*: it asks the service for an effect with this key (*read-back*). If there is one, it is taken as the result. If there is none, the request is sent again. A client that can neither ask nor rely on the server reports the outcome as unknown and does not send.

## Server half: perform a key once

The service keeps a table of the keys it has performed, each with its reply. For each request it takes a lock on the key, in one database transaction. If the key is known, it answers with the stored reply. Otherwise it writes the ledger row and the reply together and commits. A second request with the same key that arrives in the meantime waits for the lock, for at most three seconds. The ledger row and the stored reply cannot exist without each other, and two simultaneous requests cannot both be performed. A key that comes back with other arguments is refused.

All this has one condition: the service must know that deduplication is on for the run. It is told so before the run and holds it in memory only. A service that restarts in the middle of a run forgets it, and performs a repeated call again although its table still holds the key. This limit is known (Section \ref{sec:threats}).

While the condition holds, this is the third row of Table \ref{tab:semantics}: filter duplicates and send the stored reply. The repeated execution adds what at-most-once lacks, a caller that tries again. It does not try for ever, since the supervisor starts at most three new workers. So the effect happens at most once, and exactly once if one of the attempts completes.

## What each half can do alone

The experiment runs each half alone and both together. Table \ref{tab:fix} names the four cases.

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

T3 is not a crash. The worker lives and sees a broken connection, and the retry policy of the workload makes the second call. No durability mode can help there, because no checkpoint is involved. Of the 240 runs per class with a duplicate, 90 are those of T3. The other 150 follow a crash, after which the step is executed again. So RQ1 has two answers: resuming or restarting a run repeats the effect at T4 in every mode, and at T5 and T6 under `exit`. At T3 the policy repeats it. The matrix was not run without it.

In each of the 240 runs, the final state of the agent also contradicts the ledger. The agent reports success and holds one charge. Nothing in its state hints at the other.

![Runs with a duplicate effect under `exit`. Each cell gives the rate, its interval and the count. \label{fig:exit}](../../experiments/figures/heatmap-exit.svg){width=80%}

## RQ2: what the fix removes and what it costs

Figures \ref{fig:exit}, \ref{fig:async} and \ref{fig:sync} show the whole matrix, one figure for each durability mode. Each value of the fix has 540 runs per class. Without a fix 240 of them hold a duplicate. With `client`, `server` or `both` the number is 0. The faults still happen: a killed worker is still restarted, and a lost reply is still followed by a second attempt. Only the second charge is gone.

Zero in 30 runs is not a rate of zero. The Wilson interval of such a cell is [0.0000, 0.1135]: a true rate of up to 0.1135 would be compatible with what we saw. The cells that always duplicate have the interval [0.8865, 1.0000]. The two are far apart, so the effect of the fix is not in doubt, but these runs alone do not prove that a duplicate is impossible. The argument for that is the protocol itself: with `server` and `both`, one transaction per key. It holds only as long as the service knows that deduplication is on for the run, so not across a restart of the service. No run of the matrix restarts one (Section \ref{sec:threats}).

![Runs with a duplicate effect under `async`. \label{fig:async}](../../experiments/figures/heatmap-async.svg){width=80%}

![Runs with a duplicate effect under `sync`. The counts are those of `async`. \label{fig:sync}](../../experiments/figures/heatmap-sync.svg){width=80%}

The cost was measured apart from the matrix. A benchmark timed single calls of the payment tool, without a fault, under `sync`: 5 repetitions of 200 calls for each value of the fix, 1000 calls in all. The four values took turns within each repetition. Figures \ref{fig:arm64} and \ref{fig:amd64} give the median (p50) and the time that all but one call in a hundred stay within (p99).

![Time of one call on class arm64. \label{fig:arm64}](../../experiments/figures/latency-arm64.svg){width=80%}

![Time of one call on class amd64. The axis is not that of Figure \ref{fig:arm64}. \label{fig:amd64}](../../experiments/figures/latency-amd64.svg){width=80%}

**H2** has two parts. The first, no duplicate in any cell with both halves, is confirmed within the interval above. The second, less than 10 ms of added median time, holds on arm64 and does not hold on amd64. With both halves the median grows by 5.026 ms on arm64 and by 28.450 ms on amd64.

The data explain the difference only in part. The laptops are slower before any fix: a plain call takes 25.726 ms there, 4.2 times the 6.100 ms of the workstation. Relative to the plain call, a call with both halves takes 1.82 times as long on arm64 and 2.11 times as long on amd64. The two factors are much closer than the two differences, so most of the gap goes with the slower machine. The hypothesis set an absolute bound and named no machine, which was its mistake. We did not measure the parts of a call, so we cannot say which of them is slow on the laptops.

We draw no conclusion from the p99. On amd64 the p99 of a plain call, 191.653 ms, is above that of a call with `server`, 107.558 ms, although the second does more work. The tail there shows the noise of the machine more than the cost of the fix.

| Class | 0 | 1 | 2 | 3 | 4 |
|--------|--------|--------|--------|--------|--------|
| arm64 | +5.591 | +4.717 | +5.189 | +4.972 | +4.678 |
| amd64 | -3.161 | +28.463 | +28.772 | +28.651 | +28.587 |

: Median of `both` minus median of `none`, in ms, in each repetition. \label{tab:repetitions}

Table \ref{tab:repetitions} shows how stable the result is. On arm64 every repetition agrees. On amd64 four of the five agree, and the first one, numbered 0, does not. In that repetition a plain call had a median of 57.287 ms and a call with `client` one of 197.618 ms, far above their later values. We do not know what disturbed it. The machine also served other work. The four quiet repetitions lead to the same conclusion.

## RQ3: which half is needed

**H3** is confirmed in one of its three parts and was not tested by the matrix in the two others.

- *Both halves together succeed in every cell.* Confirmed, within the interval above. But `client` alone and `server` alone also succeed in every cell. The matrix shows no fault that needs both.
- *The client half alone fails under a late commit.* The late commit was not measured. It was planned as a seventh column of the matrix and was cut from the scope before the matrix was run. No fault that was run leaves a request on its way. A test of the repository does build such a case: it holds the first request in the database until the client has given up and asked. The ledger then holds more than one charge under `client` and exactly one under `both`. This shows that the case exists. It gives no rate.
- *The server half alone fails when the key is not stable.* Not measured either. Our key was stable in every cell, so `server` never met an unstable one. A test shows that a key built from the runtime's task id does change across a crash under `async`. We did not run the matrix with such a key.

What we can say is narrower than H3. Under a killed worker and a lost reply, either half is enough. The reason to use both is the late commit, and it rests on the protocol, on that one test, and on the proposition of Li, not on the matrix. If only one half can be built, the server half is the better one: it covers the late commit, as long as the service does not restart in the middle of the run, and it adds less to the median on both classes. It needs a service whose owner agrees to build it. The client half needs only a service that can be asked.

## Two architectures

All 72 cells have the same counts on both classes. We expected this, since the crash points are built for it: where the path of a run depends on what was saved, the worker waits for that save before it is killed, so a slower machine takes the same path. Equal counts show that the result held on both classes, not that timing can never matter. The speed does differ: the medians of the recovery time, from the crash to the end of the run, lie between 773.028 and 923.253 ms in the cells of arm64 and between 1880.391 and 2027.786 ms in those of amd64.

## Summary

Table \ref{tab:summary} sets each hypothesis beside its outcome.

| Hypothesis | Outcome |
|-------------|---------------------------------------|
| H1 | Confirmed in every cell it names |
| H2, no duplicate | Confirmed: none in any cell with `both`, with an upper bound of 0.1135 on the rate of a cell |
| H2, added time | Holds on arm64 (+5.026 ms). Does not hold on amd64 (+28.450 ms) |
| H3, both succeed | Confirmed, but either half alone succeeds too under the faults that were run |
| H3, each half fails alone | Not measured by the matrix. The late commit was cut, and the key was always stable |

: The hypotheses and what was measured. \label{tab:summary}

# The Application {#sec:application}

*This section waits for the application and is written with it (ticket 7.2, issue #20).*

# Related Work

**Duplicate effects of LLM agents.** Li's study is the closest to ours [@li2026exactlyonce]. It varies the model, the harness and the contract of the tool, and injects faults in the services. We hold the model fixed and kill the process that runs the agent at named points inside a checkpointing runtime. The two agree on the remedy: a key that the service honours. Mansoor, Phadke and Rana wrap tool calls with a check of the postcondition, a check before each retry, and idempotency keys, and evaluate the wrapper in simulation [@mansoor2026verified]. Our client half does the same kind of check, and Section \ref{sec:fix} says where it fails.

**Transactions and logs for agents.** Atomix holds back the effects of an agent until no earlier conflicting work can still arrive, and compensates reversible effects when it aborts [@mohammadi2026atomix]. LogAct puts intentions in a shared log before they are executed [@balakrishnan2026logact]. Both change how an agent is executed. We leave the runtime as it is and wrap the call. The idea of compensating what cannot be undone goes back to sagas [@garciamolina1987sagas]. A saga answers another question: what to do when a later step fails for good. A compensation, too, is an effect that must not happen twice.

**Security.** Two works treat repeated execution as an attack. ACRFence observes that an agent restored from a checkpoint may form a slightly different request, which the server takes for a new one [@zheng2026acrfence]. Our key does not depend on the arguments, so there our fix refuses the call instead of performing it again. Xu and others store an authorization durably against reuse [@xu2026caplease].

**Testing by faults.** Our method follows a tradition in distributed databases: inject faults, record a history, and let a checker judge it. Elle, for example, infers anomalies between transactions from what clients observed [@kingsbury2020elle]. Our checker is simpler: it knows the right outcome.

**Keys in practice.** The rules of our server half are close to published ones. The Internet-Draft proposes status 400 for a missing key, 422 for a key reused with another request, and 409 while the first request is still in progress [@ietf-idempotency-key-09]. Our service answers the same. Stripe also compares the parameters of a repeated request, and in version 1 of its API it removes keys once they are at least 24 hours old [@stripe-idempotent]. Ours keeps every key for the life of the stack, which a real service could not do.

The contribution of this project is not the key, which is old. It is the measurement: at which exact points one widely used runtime repeats an effect after a crash, that a common retry policy repeats it after a lost reply, and that a fix built outside the runtime removes the duplicate at those points at a cost we state.

# Threats to Validity of the Experiment {#sec:threats}

**One runtime and one workload.** The results hold for LangGraph 1.3.4 and two tool calls in sequence, and those of T3 for W1's retry policy. Parallel branches, subgraphs and long runs were not tried. LangGraph does not document two values of our key, super-step and path, as stable: an upgrade must be tested.

**A scripted model.** A live model could decide another call when its node runs again. This is untested.

**Simulated services.** Our services write a row and reply. Real payment and email services have their own delays, limits and failures, and many offer no way to ask for an effect by its key.

**Faults placed by hand.** Each run has one fault, on the first tool call, at a chosen point. The matrix shows what happens at these points, not how often a crash strikes there in practice. A second crash in one run was not tried, nor a failure of a service (below), of Postgres or of the network between machines. To place T5 exactly, the harness waits until the node's writes are saved. A real crash can fall between the end of the node and that save. It then acts like T4, under `async` and `sync` (ADR 0002).

**No late commit.** The one fault that separates the two halves of the fix is not in the matrix. A service that stops for longer than the client's timeout of ten seconds could cause it in practice.

**A service that restarts.** This known limit (ADR 0007) breaks the fix. The matrix does not try it. A service holds in memory that deduplication and read-back are on for a run. After a restart in the middle of the run it takes both to be off. Under `server` and `both` it then performs a repeated call again, and the ledger holds two rows for one key. Under `client` it refuses the read-back, so the client reports an unknown outcome and sends nothing. Storing the setting with the keys would close the gap.

**Deterministic runs.** The interval assumes independent runs with one underlying rate. Ours repeat one path by design, so 30 equal results mostly show that this path is repeatable. Other timings may differ.

**Time on shared machines.** The machines had other work, and one repetition of the benchmark on amd64 was visibly disturbed. The benchmark times one tool, without faults and in one durability mode. We compared medians and tested nothing for significance. Postgres ran with its default settings on files inside the container, so each commit waits for a disk that was not recorded, and the client half adds two commits to each call. The amd64 class is two machines, and a result does not say which made it.

**One host.** Every run took place in one container on one machine: no message crossed a real network.

# Limits of the Whole

*This section waits for the application and is written with it (ticket 7.2, issue #20).*

# Conclusion

*This section waits for the application and is written with it (ticket 7.2, issue #20).*

# References {.unnumbered}
