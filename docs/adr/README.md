# Architectural Decision Records

This project's own decisions. Template decisions live in `.agents/decisions/`, are refreshed by `scripts/install.sh --update`, and are cited as "template ADR NNNN".

| # | Title | Status | Date |
|---|---|---|---|
| 0001 | [MVP Scope, Template Version and Delivery Mode](./0001-mvp-scope-and-delivery.md) | Accepted | 2026-12-18 |
| 0002 | [Logical-Step Key Fields and the LangGraph Facts They Rest On](./0002-logical-step-key-and-langgraph-facts.md) | Accepted | 2026-12-21 |
| 0003 | [Docker Images, Launchers and the Agent Exemption for eoa- Projects](./0003-docker-images-launchers-and-agent-exemption.md) | Accepted (amended by 0009) | 2026-12-21 |
| 0004 | [Self-Hosted Runner Classes on Four Paddock Hosts](./0004-self-hosted-runner-classes.md) | Accepted | 2026-12-18 |
| 0005 | [Frozen Harness Interfaces: Ledger, Crash Points, Run Protocol, Run Directory, Verdict](./0005-frozen-harness-interfaces.md) | Accepted | 2026-12-22 |
| 0006 | [The Scripted Model Adapter Is the Only Model of the MVP](./0006-scripted-model-adapter.md) | Accepted | 2026-12-22 |
| 0007 | [The Fix Protocol: Keyed Calls, an Intent Log with Reconcile, and Server Dedup with a Stored Reply](./0007-fix-protocol-intent-log-and-server-dedup.md) | Accepted | 2026-12-24 |
| 0008 | [Statistics: 30 Runs per Cell, Wilson 95% Intervals, What Counts as a Duplicate, Cross-Architecture Comparison](./0008-statistics-wilson-intervals-and-verdict-definitions.md) | Accepted | 2026-12-22 |
| 0009 | [One Image, Two Launchers: Compose and All-in-One](./0009-one-image-two-launchers.md) | Accepted | 2026-12-21 |
| 0010 | [Where the Gates Run: the Host Through eoa-app, CI Through uv, Never a Silent Skip](./0010-where-the-gates-run.md) | Accepted | 2026-12-22 |
| 0011 | [The Compose Launcher Stays Local: No Runner Class Can Run Docker Compose](./0011-compose-launcher-stays-local.md) | Accepted | 2026-12-22 |
