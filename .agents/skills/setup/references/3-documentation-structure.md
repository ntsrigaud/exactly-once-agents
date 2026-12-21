## 3. Create Documentation Structure

Create the following directories and stub files:

```
docs/
  CONTEXT.md          ← Domain glossary stub
  adr/
    README.md         ← ADR index
    0001-agent-orchestration-design.md  ← First ADR (see adr-management skill)
```

**`docs/CONTEXT.md` stub**:
```markdown
# Project Context & Domain Glossary
> Last updated: <today's date>

## Project Overview
<Project name>: <One-sentence description. Update this after your first /grill-me session.>

## Ubiquitous Language

| Term | Definition | Example Usage |
|---|---|---|
| (add terms here as they emerge) | | |

## Abbreviations & Acronyms
| Abbreviation | Full Form |
|---|---|
```

**`docs/adr/README.md` stub**:
```markdown
# Architectural Decision Records

| # | Title | Status | Date |
|---|---|---|---|
| 0001 | [Agent Orchestration Design](./0001-agent-orchestration-design.md) | Accepted | <today> |
```
