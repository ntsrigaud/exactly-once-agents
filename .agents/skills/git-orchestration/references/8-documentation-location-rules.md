### 8. Documentation Location Rules

| Content Type | Location | Committed? |
|---|---|---|
| Architecture blueprints, specs | `docs/` | Yes |
| Domain glossary | `docs/CONTEXT.md` | Yes |
| ADRs | `docs/adr/` | Yes |
| Task plans, checkpoints, execution guides | `docs/tasks/` | No (gitignored) |
| Research reports | `docs/research/` | No (gitignored) |
| PR drafts | `docs/drafts/prs/` | No (gitignored) |
| Release notes drafts | `docs/drafts/releases/` | No (gitignored) |

**CRITICAL**: Never link users to internal conversational brain paths. Always reference workspace paths (`docs/tasks/...`, `docs/adr/...`).
