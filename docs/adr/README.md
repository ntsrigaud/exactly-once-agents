# Architectural Decision Records

This project's own decisions. Template decisions live in `.agents/decisions/`, are refreshed by `scripts/install.sh --update`, and are cited as "template ADR NNNN".

The Status column follows each ADR's own header, and `tests/unit/test_adr_index.py` fails a row that does not: the status word, then in brackets, where they apply, the ADR it amends (`amends NNNN`, from its `**Status**:` line), the ADRs that amend it (`amended by MMMM`, from its `**Amended by**:` line) and the date of its latest amendment in place (`amended YYYY-MM-DD`, from its last dated `**Amended**:` line).

| # | Title | Status | Date |
|---|---|---|---|
| 0001 | [MVP Scope, Template Version and Delivery Mode](./0001-mvp-scope-and-delivery.md) | Accepted (amended 2026-12-26) | 2026-12-18 |
| 0002 | [Logical-Step Key Fields and the LangGraph Facts They Rest On](./0002-logical-step-key-and-langgraph-facts.md) | Accepted | 2026-12-21 |
| 0003 | [Docker Images, Launchers and the Agent Exemption for eoa- Projects](./0003-docker-images-launchers-and-agent-exemption.md) | Accepted (amended by 0009; amended 2026-12-29) | 2026-12-21 |
| 0004 | [Self-Hosted Runner Classes on Four Paddock Hosts](./0004-self-hosted-runner-classes.md) | Accepted (amended 2027-01-01) | 2026-12-18 |
| 0005 | [Frozen Harness Interfaces: Ledger, Crash Points, Run Protocol, Run Directory, Verdict](./0005-frozen-harness-interfaces.md) | Accepted (amended by 0007; amended 2026-12-26) | 2026-12-22 |
| 0006 | [The Scripted Model Adapter Is the Only Model of the MVP](./0006-scripted-model-adapter.md) | Accepted (amended by 0012; amended 2026-12-28) | 2026-12-22 |
| 0007 | [The Fix Protocol: Keyed Calls, an Intent Log with Reconcile, and Server Dedup with a Stored Reply](./0007-fix-protocol-intent-log-and-server-dedup.md) | Accepted (amends 0005; amended 2026-12-26) | 2026-12-24 |
| 0008 | [Statistics: 30 Runs per Cell, Wilson 95% Intervals, What Counts as a Duplicate, Cross-Architecture Comparison](./0008-statistics-wilson-intervals-and-verdict-definitions.md) | Accepted (amended 2026-12-24) | 2026-12-22 |
| 0009 | [One Image, Two Launchers: Compose and All-in-One](./0009-one-image-two-launchers.md) | Accepted (amends 0003; amended 2026-12-26) | 2026-12-21 |
| 0010 | [Where the Gates Run: the Host Through eoa-app, CI Through uv, Never a Silent Skip](./0010-where-the-gates-run.md) | Accepted (amended 2026-12-31) | 2026-12-22 |
| 0011 | [The Compose Launcher Stays Local: No Runner Class Can Run Docker Compose](./0011-compose-launcher-stays-local.md) | Accepted (amended 2026-12-24) | 2026-12-22 |
| 0012 | [The Application: Accounts, Consent, and a Live Model That Proposes Before the Run](./0012-application-accounts-consent-and-live-model.md) | Accepted (amends 0006; amended 2026-12-31) | 2026-12-26 |
| 0013 | [The Shop: Orders for Products Around the Payment Agent, and an Operations Page](./0013-the-shop.md) | Accepted (amended 2026-12-30) | 2026-12-27 |
| 0014 | [The Café: a Menu with Facts and Milk, and a Barista That Only Says What Was Asked For](./0014-the-cafe.md) | Accepted (amended 2026-12-31) | 2026-12-28 |
