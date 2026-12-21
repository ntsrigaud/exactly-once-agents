---
name: project-context
description: >-
  Maintain the project's shared domain language, glossary, and ubiquitous terminology.
  Activate when onboarding to a new codebase, when naming inconsistencies are discovered,
  or when an agent uses 20 words where a project-specific term would serve.
---

## Why a Shared Domain Language Matters

Without a shared language, agents use generic terminology where the project has specific, precise terms. This causes verbosity, misalignment, and hallucinations across sessions.

A `docs/CONTEXT.md` file establishes the "ubiquitous language" of the project — derived from Domain-Driven Design — so every agent session speaks the same vocabulary from session 2 onward.

---

## 1. When to Update `docs/CONTEXT.md`

Update the glossary whenever:
- A new domain concept is introduced or renamed.
- An agent uses a long description where a single project term would suffice.
- A naming inconsistency is discovered between components or modules.
- A `/setup` or alignment session produces new agreed-upon terminology.

---

## 2. `docs/CONTEXT.md` Format

```markdown
# Project Context & Domain Glossary
> Last updated: <ISO 8601 date>

## Project Overview
One paragraph: what this project does, who it's for, and its primary domain.

## Ubiquitous Language

| Term | Definition | Example Usage |
|---|---|---|
| <Term> | <Precise definition in project context> | "<Example sentence using the term>" |

## Key Architectural Concepts
Brief descriptions of non-obvious structural concepts that differ from conventions.

## Abbreviations & Acronyms
| Abbreviation | Full Form |
|---|---|
```

---

## 3. Glossary Entry Rules

**Write an entry when**:
- A term is used more than twice per session.
- The term has a project-specific meaning that differs from its generic usage.
- An agent would otherwise use a multi-word phrase to describe it.

**Good entry**: `Materialization` — The process by which a lesson moves from a virtual plan entry to a real file on disk. Example: "The materialization cascade failed."

**Bad entry**: `Function` — A callable unit of code. (Too generic; no project-specific meaning.)

---

## 4. Integration with Agent Sessions

At the start of each new session on a task that involves domain concepts:
1. Read `docs/CONTEXT.md` before reading any source files.
2. Use the exact terms defined there in all reasoning, output, and code.
3. If a term used in the codebase is not in `docs/CONTEXT.md`, add it before proceeding.

---

## 5. `docs/CONTEXT.md` Location & Versioning

- Location: `docs/CONTEXT.md` — **committed to version control**.
- Never store it in `docs/tasks/` (that is gitignored).
- Treat it as a living document; update it in the same commit as the feature that introduces the new terminology.
- Commit message format: `docs(context): add <term> to project glossary`
