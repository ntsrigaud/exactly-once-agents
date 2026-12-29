## 3. Sprint Planning & Hierarchical Branching

**Who plans** depends on `.agents/config.json → "delivery_mode"` (template ADR 0008):

| Mode | Milestones and sprint scope | Tickets |
|---|---|---|
| `supervised` | The maintainer | The maintainer writes them; agents may draft them with the label `proposed` for the maintainer to accept |
| `delegated` | Agents draft the sprint issue; the maintainer approves the scope (removes the `proposed` label) before work starts | Agents decompose the approved scope |
| `prototype` | Agents, within the maintainer's brief | Agents |

In `prototype` mode, sprints branch from and merge into `proto/<name>` instead of `dev`; the maintainer reviews the whole prototype in one PR into `dev` (`git-orchestration` Section 4).

Each sprint is one **sprint issue** (the parent) and each ticket is a **sub-issue** of it. Reviewers follow a sprint from its issue: the sub-issue list shows every ticket, its state, and its progress bar; milestones group sprints into releases.

**Every PR has its own issue**, a sub-issue of a sprint issue in the release's milestone, so the board's Sprints view shows all the work of every release. This includes fixes made by the pressing-issue protocol, patch releases, hotfixes and their back-merges, and release PRs. Keep the issue concise: the context (why), the scope, and checkable acceptance criteria. The PR body names it with `Closes #<issue>`, or `Refs #<issue>` for a PR that does not complete it; CI (PR Hygiene) fails a PR that names none.

**Milestones** are named `M<nn> — <Description> (vX.Y.Z)`: `M`, a zero-padded number of at least two digits, an em dash (U+2014) with one space on each side, the description, then the release version in parentheses (for example `M05 — Policy and verdict hardening (v0.13.1)`). The earlier form without the dash, `M<nn> <Description> (vX.Y.Z)`, stays accepted, so a project renames at its own pace (template ADR 0035). `nn` numbers the planned milestones in release order (a hotfix milestone takes no number, Section 7, Hotfix lane), zero-padded to two digits (`M01` ... `M99`): GitHub Projects orders milestones by title as text, so `M10` would sort before `M2`. The Sprints view, grouped by milestone, then lists releases in order and shows how many there have been; the parentheses hold only the version of the release that closes the milestone (template ADR 0019). A project that reaches M100 renames its milestones to three digits once. The release `vX.Y.Z` closes that milestone once it reaches the default branch: its pushed annotated tag or its published GitHub Release (both name the tag; template ADR 0037), whose commit the default branch contains (template ADR 0033). The board sync names each open milestone named otherwise, with the padded title for a one-digit `M<n>` (keeping its dash), and warns when open milestones mix number widths.

Patch sprints, the hotfix lane and the release issue are in Section 7, Releases and the Board.

When starting a sprint:
1. List candidate tickets from `gh issue list --state open --label sprint-ready`.
2. For each ticket, estimate agent phases (1–3). Reject tickets with no acceptance criteria.
3. Set sprint goal: one-sentence statement of the sprint's primary outcome.
4. **Create the sprint issue** (label `sprint`, the release milestone, the project). Its body names the branch on a line of its own, so the branch-to-issue lookup is mechanical, and lists the tickets in a `## Tickets` table whose `Phases` and `Wave` columns the preflight (step 6) reads for the capacity rule below; a `Wave` cell opens with the wave's number:
   ```markdown
   **Sprint branch**: `feat/sprint-<N>-<slug>`
   **Goal**: <sprint goal>

   ## Tickets
   | Ticket | Issues | Kind | Phases | Wave |
   |---|---|---|---|---|
   | <N>.1 <title> | #<issue> | feat | 2 | 1 |
   | <N>.2 <title> | #<issue> | docs | 1 | 2 (after <N>.1) |
   ```
   **Every open sub-issue of the sprint is a row of this table**, the changelog and release issues excepted: the capacity rule counts only the table, so a linked ticket it does not list is work no total counts (#1336). A ticket taken out of the sprint loses its row and its link together (A ticket taken out of a sprint, below).
5. **Create each ticket as a sub-issue** of the sprint issue, with the same milestone. Its body names its branch the same way, as the first line of the body, and holds the three fields of Section 1 as `##` headings:
   ```markdown
   **Ticket branch**: `<type>/ticket-<N>.<M>-<slug>`
   **Resolves**: #<reported issue>

   ## Context
   ## User Story
   As a <role>,
   I want <capability>,
   so that <outcome / value>.

   ## Acceptance Criteria
   ## Definition of Done

   ## Plan note
   - **Owns**: `<path>`, `<dir>/`
   ```
   The fence only frames the template: in the issue body the user story is the three bare lines, never fenced or joined (Section 1).
   Each ticket needs a `## Plan note` with exactly one `**Owns**:` line (Section 2, Ticket ownership). A ticket split by the size cap keeps this line and adds a letter after the ticket number on its later branches (`36.1b`, Section 2). The `**Resolves**:` line appears only on a ticket planned from a reported issue, and on every ticket of a split one (Section 2, A split reported issue). Schedule a consumer ticket in a later wave and name `(after #<ticket>)` in the sprint table's `Wave` cell when it needs another ticket's merge first (Section 2).
   Then link the tickets and check them with `scripts/sprint_issues.py`:
   ```bash
   python3 scripts/sprint_issues.py <sprint-issue> <ticket-issue>...          # dry run
   python3 scripts/sprint_issues.py --apply <sprint-issue> <ticket-issue>...  # writes
   ```
   It links each ticket as a sub-issue of the sprint issue unless it is already linked, sets the sprint issue's milestone on a ticket without one and on each open issue of this repository its `**Resolves**:` line names without one (so the release closes the reported issue, Section 2, A split reported issue), and is safe to run again. A resolved issue already in another milestone keeps it: a warning names the ticket, the issue and both milestones, and the maintainer decides whether it moves; a closed resolved issue, or one transferred to another repository, is skipped with a note. The preflight (step 6) fails while an open ticket's resolved issue has no milestone, and warns while it is in another. It exits 1 and names each ticket whose first body line is not a `**Ticket branch**:` line naming a `<type>/ticket-<N>.<M>-<slug>`, `docs/sprint-<N>-changelog` (the changelog issue), or `chore/release-<semver>` branch (the release issue; a `v` before the version is accepted), whose `**Resolves**:` line is not `#<n>` or `#<n>, #<m>`, or on which a `gh` call failed: fix the body by hand (the script never writes it) and run it again. The dry run prints each action and changes nothing.
6. **Clean up agent leftovers, then run the preflight**, and cut the sprint branch only when it exits 0:
   ```bash
   python3 scripts/agents_clean.py          # dry run
   python3 scripts/agents_clean.py --apply  # the Lead, or the maintainer
   python3 scripts/sprint_preflight.py <sprint-issue>
   ```
   `--apply` removes merged agent worktrees and their branches (`agent-delivery` Section 9, One cleanup path). For a stale lock it reports, the Lead runs `git worktree unlock <path>` after checking the evidence in `agent-delivery` Section 9, Locks; then `--apply` runs again. The preflight only reads, and exits 1 naming each failure: in `delegated` mode a sprint issue or open ticket still labelled `proposed`; an open ticket without its `**Ticket branch**:` line, with a malformed `**Resolves**:` line, without a well-formed `**Owns**:` line in `## Plan note` (Section 2, Ticket ownership; template ADR 0064), without a `## User Story`, `## Acceptance Criteria` or `## Definition of Done` heading outside a code fence, or whose `## User Story` section is not the three lines of Section 1 outside a code fence (`As a`/`As an`/`As the ...,`, `I want ...,`, `so that ...`); an open issue the `Issues` column of the `## Tickets` table lists that is not a sub-issue of the sprint, which no other check reads, with the `sprint_issues.py --apply` command that links it (#1124); an open sub-issue of the sprint, other than the changelog and release issues, that the `Issues` column does not list, with the `sprint_issues.py --apply --unlink` command that takes it out (#1336); same-wave tickets whose `**Owns**:` items overlap (template ADR 0064); a missing `## Tickets` table or column, `Phases` totalling more than 9, or a wave of more tickets than `max_parallel_implementers`; and each leftover of agent work `scripts/agents_clean.py --check` finds in the current repository (a merged worktree or branch, a prunable entry, a stale lock, a branch `gh` could not judge, an unregistered agent directory), with the command that clears it. It warns, without failing, on an open issue of the sprint's milestone that has no parent, whose `**Ticket branch**:` line names this sprint's number, and that the table does not list: a ticket created by hand and never added, or one returned to the backlog (template ADR 0017). It also warns on a `## Tickets` row whose `Phases` number is above the 3 of a ticket (Section 2; a row may hold two tickets of one issue), and on a total 2 or more phases below the capacity while the milestone holds an open ticket without a parent or the `proposed` label that would fit, naming it. Before each dispatch the Lead runs it again through `scripts/sprint_sync.py --issue <sprint-issue>` (`agent-delivery` Section 7).
7. **Initialize Sprint Branch**:
   ```bash
   git checkout dev
   git pull origin dev
   git checkout -b feat/sprint-<N>-<slug> dev
   ```

**A ticket added to a running sprint** goes through step 5 like the others, since a ticket created by hand mid-sprint is the one most likely to be missed (#1124): create it as a sub-issue of the sprint issue, or link it with `python3 scripts/sprint_issues.py --apply <sprint-issue> <ticket-issue>`; add its row to the `## Tickets` table and update the capacity note under it; then rerun `python3 scripts/sprint_preflight.py <sprint-issue>` before dispatching it. In `delegated` mode a ticket created with `proposed` waits for the maintainer like the sprint's first tickets. The board sync also links a parentless ticket under the one open sprint of its milestone that its branch fits, but it runs from the default branch, which may not yet hold that check, so the Lead never relies on it.

**A ticket taken out of a sprint** (moved to the backlog or a later sprint) leaves the `## Tickets` table and is unlinked with `python3 scripts/sprint_issues.py --apply --unlink <sprint-issue> <ticket-issue>` (without `--apply`, a dry run that prints the action). It removes only the sub-issue link: the ticket keeps its milestone, which the Lead changes by hand when it leaves the release, and a second run changes nothing. Update the capacity note under the table, and link the ticket to its new sprint, if any, with `sprint_issues.py --apply`.

The board status flow and its automation are in Section 7, Board Status Flow.

Every ticket PR names its ticket so the ticket can be found from the PR. A ticket's last PR, the one that completes it, uses a closing keyword (`Closes #<ticket>`); a ticket that takes several PRs names it with `Refs #<ticket>` on the earlier ones. A `Refs #<ticket>` PR is partial even when it comes from the ticket's own branch. A PR from the branch on the ticket's `**Ticket branch**:` line that does not say `Refs #<ticket>` counts as closing even without a keyword. Sub-issues from another repository are not tickets of the sprint. GitHub only acts on closing keywords in PRs into the default branch (usually `main`), so neither a ticket PR into its sprint branch nor a sprint PR into `dev` closes anything by itself. Once the maintainer has merged the sprint PR into `dev`, close the sprint issue and its tickets with `gh issue close <id> --comment "Integrated into dev in PR #<sprint-pr>."` (a human-in-the-loop gate: the command asks for confirmation).

Capacity rule: limit each sprint to tickets totalling ≤ 9 agent phases, planning no more tickets at a time than `max_parallel_implementers` in `.agents/config.json` (`agent-delivery` Section 7 states that limit and its basis). `scripts/sprint_preflight.py` refuses a sprint over either limit, from its `## Tickets` table (step 6).

---
