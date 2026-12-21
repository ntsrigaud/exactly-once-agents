## 9. Confirm Setup Complete

Output a confirmation summary:
```
Setup complete for <project-name>.

Configuration written to: .agents/config.json
Domain glossary created: docs/CONTEXT.md
ADR index created: docs/adr/README.md
First ADR created: docs/adr/0001-agent-orchestration-design.md
Setup merged through PR #<n>; persistent branches: main (releases) and dev (integration)
Repository settings: rulesets for <delivery_mode> (governance_check.py: no drift); merge commits only

Recommended next steps:
  1. Run a /grill-me alignment session to refine docs/CONTEXT.md.
  2. Create your first sprint branch: git checkout dev && git checkout -b feat/sprint-1-<slug> dev.
  3. Create your first ticket with gh issue create.
  4. Use tdd-discipline skill when implementing your first feature.
```

---
