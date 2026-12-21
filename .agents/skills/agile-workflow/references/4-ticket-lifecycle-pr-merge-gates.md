## 4. Ticket Lifecycle & PR Merge Gates

### Ticket Sub-Branching
Always develop each ticket in isolation off its parent sprint branch. The Lead's `python3 scripts/sprint_sync.py --issue <sprint-issue> --ticket <n>` pushes the ticket branch to `origin` at the sprint tip (`agent-delivery` Section 7, step 1); the Implementer works on a detached checkout of it and never creates a local ticket branch (`agent-delivery` Section 8, Every Implementer round is detached):
```bash
git fetch origin <type>/ticket-<N>.<M>-<slug>
git switch --detach origin/<type>/ticket-<N>.<M>-<slug>
```
It pushes each green slice with an explicit ref, `git push origin HEAD:refs/heads/<type>/ticket-<N>.<M>-<slug>`, and opens the PR from that branch.

### Ticket PR Gate (Merge into Sprint Branch)
Once the ticket's Definition of Done is satisfied:
```bash
gh pr create \
  --base feat/sprint-<N>-<slug> \
  --head <type>/ticket-<N>.<M>-<slug> \
  --title "<type>(<scope>): <short description>" \
  --body-file docs/drafts/prs/pr_<name>.md \
  --assignee "@me" \
  --project "<github-project-name>" \
  --label "<type>,<scope>"
```

### Sprint PR Gate (Merge into Dev)
Only the maintainer merges it. After opening it, watch it for review (`agent-delivery` Section 4). In `prototype` mode the base is `proto/<name>` instead of `dev`.

When all sprint tickets are merged into `feat/sprint-<N>-<slug>` and end-to-end tests pass. The title's scope comes from `git_scopes` in `.agents/config.json`: the area the sprint changes most (`template` in the template repository). PR Hygiene rejects `sprint-<N>` as a scope, so the sprint number and goal go in the summary.
```bash
gh pr create \
  --base dev \
  --head feat/sprint-<N>-<slug> \
  --title "feat(<scope>): Sprint <N> <sprint-goal-summary>" \
  --body-file docs/drafts/prs/sprint_<N>.md \
  --assignee "@me" \
  --project "<github-project-name>" \
  --label "feat,sprint"
```

### Issue Management via GitHub CLI

```bash
# Create a new ticket
gh issue create \
  --title "<type>: <short description>" \
  --body "## User Story\n...\n\n## Acceptance Criteria\n...\n\n## Definition of Done\n- [ ] ..." \
  --label "feat,sprint-ready"

# List a sprint's tickets
gh api repos/<owner>/<repo>/issues/<sprint-issue>/sub_issues --jq '.[] | "#\(.number) \(.state) \(.title)"'

# Close tickets only after the maintainer merges the sprint PR into `dev` (Board Status Flow)
gh issue close <id> --comment "Integrated into dev in PR #<sprint-pr>."
```

---
