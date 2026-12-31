# 0006: The Scripted Model Adapter Is the Only Model of the MVP

**Date**: 2026-12-22
**Status**: Accepted
**Amended by**: [0012](./0012-application-accounts-consent-and-live-model.md)
**Amended**: 2026-12-26 (ticket 5.1, #165): the scripted model is the experiment's control and the model of every run; the application's live model proposes before a run, never inside one (Decision)
**Amended**: 2026-12-28 (ticket 5d.5, #211): the live model is no LangChain model any more and is asked for an order's basket (ADR 0012, Section 12)

## Context

The project measures what an agent runtime does with a tool call the model has already decided to make (plan Section 3.1): the faults are runtime faults (a worker killed at T2 to T6, a lost reply, a late commit; plan Section 4.3), not model faults. The matrix runs 84 cells of 30 runs on arm64 and again on x86_64 (plan Section 4.5), compares the two architectures cell by cell, and places each fault at an exact point of the run (plan Section 4.1, rule 4). A live model would add variance in its decisions, a GPU or a paid API to every run, and runs that differ between the two architectures for reasons the study does not measure.

Workload W1 (`src/eoa/workloads/w1.py`, ticket 2.2) is the LangGraph graph `plan` -> `charge` -> `notify` -> `done`: `plan` asks the model for its decision, and the two tool nodes run the tool calls it returned. The graph must stay the graph a live model would drive, so that the results say something about agents built the usual way.

The maintainer accepted this decision on 2026-12-22 with the approving review of PR #59 (https://github.com/ntsrigaud/exactly-once-agents/pull/59#pullrequestreview-6450698967).

## Decision

We will drive every MVP run with one model, the scripted model `eoa.model.scripted.ScriptedChatModel`, and with no live model. (Amended 2026-12-26, below: the application has a live model, which is called before a run.)

- **The interface is LangChain's.** It is a `BaseChatModel` (langchain-core, installed with `langgraph==1.3.4`). W1 binds its tools with `model.bind_tools(...)` and calls `invoke(...)`, as it would for a live chat model, and reads the tool calls of the `AIMessage` the model returns. `build(model, tools)` takes the model as a parameter, so a live model replaces it without a change to the graph.
- **Its decisions are a script.** A script maps `(node, step)` to the tool calls of the reply, in order. The model reads the node and the super-step from the run metadata LangGraph passes to every model call (`langgraph_node`, `langgraph_step`; ADR 0002, fact N0 lists both, and facts N1 and N3 show they stay the same when a crashed node re-runs or an input is re-submitted under `exit`). W1's script (`w1.script(amount_cents, email)`) holds one entry: at `plan`, step 1, call `charge` with the amount, then `notify` with the confirmation email.
- **It is deterministic for a seed.** The tool-call ids and the message id are a BLAKE2b digest of the seed, node, step and call index, so one script and one seed give identical decisions, ids included, in every run, process and architecture. A different seed changes only the ids.
- **It never improvises.** A call outside a LangGraph node, a `(node, step)` the script lacks, a scripted call to a tool that was not bound, and a `tool_choice` each raise `ScriptError` (or `ValueError` for `tool_choice`), so a change to the graph that moves the model call fails the run instead of producing other decisions.

**The scripted model is the control, the live model is the application's** (amended 2026-12-26, ticket 5.1, #165). The decision above stands for every run, of the experiment and of the application: a run is driven by `ScriptedChatModel` alone, and no live model is called inside a run. [ADR 0012](./0012-application-accounts-consent-and-live-model.md) adds a second model beside it, not in its place.

- **The live model.** `eoa.model.live.LiveChatModel` is a `BaseChatModel` too, and its `bind_tools` takes W1's `CHARGE_TOOL` and `NOTIFY_TOOL`. It asks a small language model served inside the application's stack, and its reply holds exactly one `charge` and one `notify` call, or none with the reason of the refusal (ADR 0012, Section 9). The web application calls it once for a user's typed request, before any run and outside any graph. The user then confirms the proposal or does not. (Amended 2026-12-28, ADR 0012, Section 12: `LiveChatModel` is no `BaseChatModel` and has no `bind_tools` any more; it is asked for the basket of a typed order, which the customer checks before they make and confirm the order.)
- **What the scripted model does in an application run.** The confirmed amount and recipient are the run's input (ADR 0005, amended 2026-12-26), and the worker builds W1's script from them, `w1.script(amount_cents, recipient)`. In the experiment the scripted model is the control: it holds the model's decision fixed, so that a difference between runs comes from the runtime and the fault. In the application it replays a decision that was taken before the run: the customer's order, whose lines the live model read from a typed text or the customer added by hand, which code priced and checked, and which the customer confirmed. (Reworded 2026-12-28, ticket 7.1, #19: the sentence named the live model alone, and an order filled by hand never asks it.)
- **Why the live model does not replace it in the graph.** The first bullet above says that a live model replaces the scripted one without a change to the graph. That stays true of the graph, and ADR 0012 does not do it. A resumed or re-submitted run executes `plan` again; a live model asked again could decide another amount; and the idempotency key does not hold the arguments, so the call would be refused under the fix and be a second, different charge without it.
- **What still holds.** The interface, the script keyed by node and step, the determinism for a seed and the refusal to improvise are unchanged. This ADR's title describes the MVP, v0.1.0 and v0.2.0. The trade-off below, that model-side variance is hidden, stands: no run measures a model that decides inside a run.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| A live model on the GB10 with vLLM | Its decisions vary between runs and architectures, it needs a GPU on every runner class, and it adds nothing to a study of runtime faults. Kept as stretch S6 (plan Section 3.1). |
| A hosted model API | Cost and rate limits on 5,040 runs, network faults the harness does not inject, and data leaving the hosts; the same variance as a live local model. |
| LangChain's `FakeMessagesListChatModel` or `GenericFakeChatModel` | They reply from a list in call order and keep their position in memory, so a resumed process starts the list again and the reply depends on how many calls the process made, not on the node and step. Neither implements `bind_tools` (langchain-core 1.9.6), which W1 calls. |
| Hard-code the tool calls in the graph, with no model call | The graph would no longer be the graph a live model drives, and `plan` would not be a model decision. |
| Key the script by the call's order in the process | A resumed worker starts from zero calls, so the key would depend on where the crash fell; node and step are stable across a resume (ADR 0002). |

## Consequences

**Positive**:
- Every run of a cell makes the same tool calls, so a difference between runs, or between arm64 and x86_64, comes from the runtime and the fault, not from the model.
- No GPU, no API key and no network access are needed to run the matrix or the reproduction bundle (plan Section 5.7).
- The workload code is the code of a model-driven agent: `bind_tools`, `invoke`, `AIMessage.tool_calls`, `ToolMessage`.

**Negative / Trade-offs**:
- Model-side variance is hidden: the study says nothing about a model that decides a different call after a crash, or decides the call twice. The report lists this under threats to validity (plan Section 4.5).
- The script is keyed by LangGraph run metadata (`langgraph_node`, `langgraph_step`), which is not a documented stable API; an upgrade of `langgraph` re-runs `tests/unit/model/` and `tests/unit/workloads/` before the pin moves, as ADR 0002 requires for its own fields.
- A script must follow the graph: adding a model call to another node or step needs a script entry, or the run fails with `ScriptError`.

## Validation

`tests/unit/model/test_scripted.py` shows the interface (a `BaseChatModel` that binds tools and returns tool calls), the lookup by node and step inside a LangGraph graph, identical decisions for one seed, and each `ScriptError`. `tests/unit/workloads/test_w1.py` runs W1 end to end with recording doubles and the scripted model and finds one charge and one email, the same decisions on two runs with one seed, and W1's expected-effect multiset. `tests/integration/test_duplicate_repro.py` drives the canonical reproduction with this model and still finds two charges at T4 in 10 of 10 runs under `async`.
