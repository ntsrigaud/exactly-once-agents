## 6. Human-in-the-Loop Gates

The following actions ALWAYS require explicit user confirmation, regardless of agent confidence or delivery mode:
- Closing or deprioritizing a ticket.
- Changing the sprint goal mid-sprint.
- Merging a PR with failing tests (even with partial coverage).
- Starting work on a sprint whose scope the maintainer has not approved (`delegated` mode).
- Merging any PR the delivery mode does not delegate (`AGENTS.md` Section 5).
- Deploying to a production-adjacent environment.
- Publishing a release, pushing git tags, or running `gh release create`.
