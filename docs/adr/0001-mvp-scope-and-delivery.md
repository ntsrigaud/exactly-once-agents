# 0001: MVP Scope, Template Version and Delivery Mode

**Date**: 2026-12-18
**Status**: Accepted
**Amended**: 2026-12-26 (ticket 5.1, #165): the application of milestone M03 is in scope: accounts, consent, and a live model that proposes before a run (Decision)
**Amended**: 2027-01-01 (ticket 8.4, #23): the repository is public (Decision, Visibility)

## Context

This repository is the term project of the Distributed Systems course (NDHU 115-1). Its proposal, HW1 of September 30, 2026, set out to measure and fix duplicate tool effects in LLM agent runtimes: runtimes checkpoint an agent's state but re-run its actions after a crash, which gives at-least-once tool calls where users assume exactly-once. The October plan for three runtimes was not carried out. On December 18 nine days remained before the submission window (December 28 to 31, no late submission), with the course final and an independent-study video due on December 24.

The maintainer works with AI agents through the agent orchestration template (`ntsrigaud/skills`). Its v0.35.0 release was expected on December 19.

The maintainer accepted this decision on 2026-12-21 with the approving review of the setup PR (https://github.com/ntsrigaud/exactly-once-agents/pull/31#pullrequestreview-6433652348).

## Decision

- **Scope: a measure-then-fix MVP on one runtime.**
  - LangGraph OSS on a Postgres checkpointer, under its three durability modes (`exit`, `async`, `sync`), as three recovery designs.
  - One workload (W1: charge, then notify), tools as HTTP services with an effect ledger, and a scripted, deterministic model. (Amended 2026-12-26, below: the application adds a live model, called before a run.)
  - Crash points T2 to T6, a lost reply and a late commit; a history checker; a matrix of 84 cells × 30 runs on arm64 (the record), replicated on x86_64.
  - The fix: a logical-step idempotency key, a client intent log with reconcile, and server-side deduplication with a stored reply.
  - A reproduction bundle that the grader runs on Linux with Docker.
  - The cut order, the stretch order (Temporal first) and the coverage of HW1 are in the development plan, Sections 3.3 and 10.2.
- **Template**: v0.35.0, tracked in git from the first commit. No implementation starts before it is installed (gate G1).
- **Delivery mode**: `delegated`. Agents merge ticket PRs into sprint branches through `scripts/agent_merge.py`; the maintainer approves each sprint's scope and merges every sprint PR into `dev` and every release into `main`. `max_parallel_implementers` is 3, the template default: the planned waves hold at most 2 tickets, and the third slot fits the 4 heavy CI runners.
- **Visibility**: the repository is private while it is built, so that the Paddock runners serve it (ADR 0004), and public once complete and before submission (ticket 6.3). It has been public since 2027-01-01, the day after the submission, with CI on GitHub-hosted runners (amended 2027-01-01, ticket 8.4, #23; ADR 0004, amended).
- **Namespace**: `eoa` is the project prefix.

**The application is in scope** (amended 2026-12-26, ticket 5.1, #165). The scope above was decided on 2026-12-18. The course's Term Project Guide (`docs/Announcement01-TermPorjectGuide.pdf`) was issued on 2026-12-24 and asks four things of a project: coordination between several entities over a network, AI in the application, user registration with username and password protection for a multi-user application, and consent before any personal information is collected, with its protection against disclosure. The scope above meets the first. Milestone M03 (v0.3.0, Sprint 5, #171) therefore adds an application to it, which [ADR 0012](./0012-application-accounts-consent-and-live-model.md) decides: a web application with accounts and consent, published on the loopback address only, and a small language model served inside the stack, which turns a user's typed request into a proposed payment that the user confirms before a run starts. `docs/guide-traceability.md` maps each requirement of the guide, and each item it asks to submit, to the ticket that meets it.

- **What stays.** Everything decided above: one runtime under its three durability modes, W1, the tool services and their ledger, the crash points, the checker, the matrix and the fix. The scripted model stays the model of every run, the application's included: the live model is called before a run, never inside one (ADR 0006 and ADR 0005, each amended 2026-12-26). The template, the delivery mode, the visibility and the namespace are unchanged.
- **What the trade-off below still says.** "Live models are future work" holds for the experiment: no run of the matrix uses a live model, and what a model that decides inside a run does after a crash is still not measured.
- **What is added to the scope.** The application's services and its Compose file, a second image for the model service (ADR 0009, amended 2026-12-26), the run's input in `RunConfig` (ADR 0005, amended 2026-12-26), and the storage, protection and deletion of personal information (ADR 0012, Sections 3 to 8).

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| The October plan (three runtimes, live models) | Not feasible in nine days; the measure-then-fix loop on one runtime shows every core concept of HW1. |
| A paddock feature (the runner manager) as the term project | It covers fewer course topics (invocation semantics, failures, coordination) than the HW1 topic, and its next milestones are single-host. |
| `supervised` delivery mode | The maintainer has little time around December 24; merging every ticket PR by hand would stall the agents. |
| Starting on template v0.34.0 | Kept as the fallback of the plan's Section 7.4 if v0.35.0 is late, decided at the latest on December 20 at noon. |
| A public repository from the start | Paddock serves private repositories only, and hosted runners would cost the matrix's hours. |

## Consequences

**Positive**:
- The scope fits the fixed dates, with a cut list and checkpoints C1 to C3 to absorb slips.
- The scripted model makes every run deterministic, so the two architectures compare cell by cell and the grader's counts match the report's.

**Negative / Trade-offs**:
- One runtime: the comparison of recovery designs is LangGraph's durability modes, not distinct runtimes, unless stretch S0 (Temporal) is reached.
- The outbox commit, MCP transport, partitions and live models are future work. (Amended 2026-12-26, in the Decision: a live model proposes before a run in the application; inside a run it stays future work.)

## Validation

The scope holds when every sprint of the development plan's Section 8 merges with its exit criteria met, and the submission bundle passes the clean-room check (ticket 6.2).
