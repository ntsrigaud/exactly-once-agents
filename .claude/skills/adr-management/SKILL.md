---
name: adr-management
description: >-
  Create and manage Architectural Decision Records (ADRs) for hard-to-reverse,
  context-dependent design decisions. Activate when making a significant architectural
  choice that a future reader would question without explanation.
---

## Why ADRs Matter in Agentic Workflows

Agents have no persistent memory of past decisions. Without ADRs, the same architectural trade-offs are re-litigated session after session, wasting context and risking reversals.

ADRs make hard decisions **explicit, committed, and discoverable**.

---

## 1. The Three Criteria for Creating an ADR

Create an ADR **only** when a decision meets ALL three criteria:

1. **Hard to reverse** — The cost of changing this decision later is meaningful (time, risk, migration effort).
2. **Surprising without context** — A future reader (or agent) would reasonably ask: "Why was this done this way? Why not the obvious alternative?"
3. **Result of a genuine trade-off** — There were legitimate alternatives considered, and one was chosen for specific, defensible reasons.

**Do NOT create an ADR for**:
- Trivially reversible implementation choices.
- Decisions with no real alternatives.
- Framework conventions that are self-explanatory.

---

## 2. ADR Location & Numbering

```
docs/adr/NNNN-short-title-in-kebab-case.md
```

- `NNNN` is a zero-padded 4-digit sequence starting at `0001`.
- Short title uses lowercase kebab-case: `0002-use-postgres-over-sqlite.md`.
- ADRs are **committed to version control** — they are permanent records.
- Never leave ADR drafts in `docs/tasks/` — finalize and commit promptly.
- The rules in this skill apply to a project's ADRs in `docs/adr/` and to the template's own decisions in `.agents/decisions/` (cited as "template ADR NNNN"), which follow the same template, lifecycle, and immutability rule.

---

## 3. ADR Template

```markdown
# NNNN: <Short Decision Title>

**Date**: <YYYY-MM-DD>
**Status**: Proposed | Accepted | Accepted — Amends [NNNN](./NNNN-title.md) | Accepted — Supersedes [NNNN](./NNNN-title.md) | Deprecated | Superseded by [MMMM](./MMMM-title.md)
**Amended by**: [MMMM](./MMMM-title.md)

## Context

Describe the situation and forces at play. What problem are we solving? What constraints exist? What is the current state that makes this decision necessary?

## Decision

State the decision clearly in the active voice. "We will use X" or "We have decided to Y."

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| <Alt 1> | <Specific reason> |
| <Alt 2> | <Specific reason> |

## Consequences

**Positive**:
- <Benefit 1>

**Negative / Trade-offs**:
- <Cost or risk accepted>

## Validation
How will we know this decision was correct? What metrics, tests, or milestones will confirm it?
```

Write exactly one of the `**Status**` values. The `**Amended by**` line appears only on an earlier ADR that a later ADR amends; leave it out otherwise.

### Status and Link Lines

`NNNN` is the earlier ADR, `MMMM` the later one. Links are relative to the ADR's own directory.

| Situation | Line in the new ADR (MMMM) | Change to the earlier ADR (NNNN) |
|---|---|---|
| Changes part of NNNN; the rest stands | `**Status**: Accepted — Amends [NNNN](./NNNN-title.md)` | Add, directly under its `**Status**` line: `**Amended by**: [MMMM](./MMMM-title.md)` |
| A later ADR amends NNNN again | `**Status**: Accepted — Amends [NNNN](./NNNN-title.md)` | Append to the same line: `**Amended by**: [MMMM](./MMMM-title.md), [PPPP](./PPPP-title.md)` |
| Replaces NNNN as a whole | `**Status**: Accepted — Supersedes [NNNN](./NNNN-title.md)` | Change its line to `**Status**: Superseded by [MMMM](./MMMM-title.md)` |
| Amends several earlier ADRs | `**Status**: Accepted — Amends [NNNN](./NNNN-title.md), [KKKK](./KKKK-title.md)` | Add the `**Amended by**` line to each |

- While the new ADR is `Proposed`, write `**Status**: Proposed — Amends [NNNN](./NNNN-title.md)` and leave the earlier ADR untouched. Add the `**Amended by**` or `Superseded by` line in the same PR that accepts the new ADR. PR Hygiene (`scripts/pr_checks.py`, row `ADR Links`) fails a PR that adds either line, in `.agents/decisions/` or `docs/adr/`, linking an ADR whose `**Status**` at the PR head is not `Accepted`, and names the file and line. The check reads the status only from the `**Status**:` line form shown in the template: an ADR whose status is a `## Status` heading, or written `**Status:**` with the colon inside the bold, is read as having no status, so a link to it fails with "has no **Status** line".
- An amended ADR stays `Accepted`: its `**Status**` line does not change. In the index (Section 6), its status reads `Accepted (amended by MMMM)`.
- The `**Amended by**` line goes right after the `**Status**` line, before any existing dated `**Amended**:` lines. A downstream project records its own change to a template decision as an ADR in its `docs/adr/`, because `.agents/decisions/` is template-owned.

### Accepting an ADR

Only the maintainer accepts an ADR, first-hand, in one of two ways. There is no verdict token and no script for it.

1. **Approved in a triage**: when the maintainer approved the decision in a triage before the PR, write the ADR `Accepted` directly and cite that decision in its Context (the issue comment's link, or the triage date). Add the `**Amended by**` or `Superseded by` lines to the earlier ADRs in the same PR.
2. **Otherwise**: write the ADR `Proposed` and add no `**Amended by**` or `Superseded by` line to any other ADR. The PR body lists the lines to add on acceptance, one per earlier ADR. The maintainer accepts it with their own comment on the PR; a decision relayed by an agent does not count. After that comment, an agent sets the `**Status**` line to `Accepted` (citing the comment) and adds the listed lines, in that same PR.

---

## 4. ADR Lifecycle

| Status | Meaning |
|---|---|
| `Proposed` | Under discussion; not yet finalized. |
| `Accepted` | Decision made; implementation follows. |
| `Accepted — Amends [NNNN]` | Decision made; it changes part of the earlier ADR NNNN, whose other parts still stand. |
| `Amended by [MMMM]` | Not a status: a line under the `Accepted` status of an earlier ADR, linking each ADR that changed part of it. |
| `Accepted — Supersedes [NNNN]` | Decision made; it replaces the earlier ADR NNNN as a whole. |
| `Deprecated` | No longer applicable, with no replacement; left for historical record. |
| `Superseded by [MMMM]` | Replaced as a whole by a newer ADR (link to successor). |

### One Decision per ADR

Each ADR records one decision, made in one context. Do not add a second decision to an existing ADR, even a closely related one: a security fix to a contract, a new option, or an exception to an earlier rule has its own context and its own trade-offs, so it gets its own ADR.

- **Amend** when part of an earlier decision changes and the rest still stands: write a new ADR with status `Accepted — Amends [NNNN]`. Its Context says what changed since NNNN; its Decision states only the changed part.
- **Supersede** when the earlier decision is replaced as a whole: write a new ADR with status `Accepted — Supersedes [NNNN]` and mark NNNN `Superseded by [MMMM]`.
- **Deprecate** when the decision no longer applies and nothing replaces it.

### Immutability

An `Accepted` ADR is a record of what was decided, when, and why: do not edit it. The only changes allowed to an accepted ADR are:

- its `**Status**` line (to `Deprecated` or `Superseded by [MMMM]`),
- its `**Amended by**` line,
- typo and broken-link fixes that do not change what it says.

Every other change, however small, is a new ADR that amends or supersedes it. A `Proposed` ADR may be edited freely until it is accepted.

This applies to new changes from now on. Existing ADRs, including the template decisions in `.agents/decisions/` with dated `## Amended (YYYY-MM-DD)` sections or a free-form amendment note in their `**Status**` line, stay as they are: do not rewrite or split them. The next change to one of those decisions is a new amending ADR, and the earlier ADR gains an `**Amended by**` line.

### Decisions vs Living References

An ADR captures a decision once. Some documents must instead describe the **current state** at every merge: an interface or consumer contract, an API or event schema, a configuration reference. Do not use an ADR for those: a reader of an amended ADR has to replay every amendment to learn what holds today.

- Keep such a document as a **living reference document** outside `docs/adr/` (for example `docs/contract.md`), with its own revision number and a change history.
- Edit it in place, and update it in the same PR as the code that changes the interface.
- When a change to it meets the criteria in Section 1, write an ADR that explains why the change was made and links the document and its revision. The document's change history links back to that ADR (or to the PR, for a change that needs no ADR).

Example: a consumer contract, first adopted and later changed by a security fix.

```
docs/contract.md                              Consumer Contract, Revision 2 (current state)
docs/adr/NNNN-consumer-contract.md            Accepted: adopt the contract (revision 1)
                                              Amended by: MMMM
docs/adr/MMMM-per-subscription-isolation.md   Accepted — Amends NNNN: isolate each
                                              subscription (revision 2)
```

`docs/contract.md`:

```markdown
# Consumer Contract

**Revision**: 2 (2026-10-20)

<the contract as it holds today>

## Change History

| Revision | Date | Change | Decision |
|---|---|---|---|
| 1 | 2026-10-01 | Initial contract | [NNNN](./adr/NNNN-consumer-contract.md) |
| 2 | 2026-10-20 | Per-subscription isolation | [MMMM](./adr/MMMM-per-subscription-isolation.md) |
```

ADR NNNN keeps the context and decision of revision 1 unchanged; ADR MMMM records only why revision 2 isolates each subscription. A consumer reads `docs/contract.md`; a maintainer asking "why is it this way?" follows its change history to the ADRs.

---

## 5. Integration with Sessions

When starting a task that involves a major architectural choice:
1. Read existing ADRs in `docs/adr/` relevant to the domain.
2. If making a new qualifying decision, draft the ADR **before implementation**. If it changes an accepted ADR, write it as an amending or superseding ADR (Section 4); never edit the accepted one.
3. Commit the ADR in the same atomic commit as the first implementation file it governs.
4. Commit message: `docs(adr): add NNNN-<title> architectural decision record`

---

## 6. ADR Index

Maintain a `docs/adr/README.md` index that lists all ADRs with their status:

```markdown
# Architectural Decision Records

| # | Title | Status | Date |
|---|---|---|---|
| 0001 | [Agent Orchestration Design](./0001-agent-orchestration-design.md) | Accepted | 2026-09-20 |
```

Update the index in the same PR as the ADR itself, as its own single-file commit (`AGENTS.md` Section 8). When a new ADR amends or supersedes an earlier one, update the earlier ADR's row too: `Accepted (amended by MMMM)` or `Superseded by MMMM`.

---

## 7. Pull Request Checklist

Before opening a PR that records or changes a decision:

- [ ] A new decision is a new ADR; no accepted ADR changed beyond its status, `Amended by`, or typo lines (Section 4).
- [ ] An amending or superseding ADR links the earlier ADR, and the earlier ADR links back once the new ADR is `Accepted`; while it is `Proposed`, the PR body lists the lines to add (Section 3, Accepting an ADR).
- [ ] Touched a public interface → update the reference document and add or link an ADR.
- [ ] The ADR index lists every new ADR and the new status of each earlier one.
