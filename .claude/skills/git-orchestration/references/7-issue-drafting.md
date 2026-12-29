### 7. Issue Drafting

- Always use `gh issue create ...` directly — never save issue drafts as local files.
- This section is the one home of the issue rule for `gh issue create`: every issue gets suitable labels (`--label`), an assignee (`--assignee`), and the project (`--project "<github_project_name>"`). Other sections point here and do not restate it.
- Assign suitable labels. Create missing labels first with `gh label create`.
- `--assignee` names the maintainer, or `@me` when the maintainer files the issue, as `--assignee "@me"` does for a PR (`AGENTS.md` Section 8). An issue is never left unassigned.
- `--project "<github_project_name>"` takes the value of `github_project_name` in `.agents/config.json`. Never omit it when a project board exists.
- Issue descriptions must be entirely self-contained — no references to untracked local files.
- A ticket planned from a reported issue names it on a line of its own right after the `**Ticket branch**:` line: `**Resolves**: #<n>`, or `**Resolves**: #<n>, #<m>` for several. Each ticket of a split reported issue carries the line, since the board sync integrates that issue only once all of them land (`agile-workflow` Section 2, A split reported issue). `scripts/sprint_issues.py` and `scripts/sprint_preflight.py` reject a malformed line. Write it in ticket issues only; a PR body names its issues with `Closes #<n>` (Section 5).
- An issue filed for a defect, a missed case, or a claim that did not hold, found after the pull request that introduced it merged, carries `**Escaped from**: #<pr>` (`#<pr>, #<pr>` for several) as a whole line of its own, from the margin, naming that ticket PR, not the sprint PR. Write it when the issue is filed or, once the cause is known, whoever finds it adds it. `scripts/flow_metrics.py` counts these issues (`agile-workflow` Section 5).
- Apply the no-hard-wrapping rule from Section 5 and the no-AI-attribution rule from Section 3 to issue bodies and comments.
