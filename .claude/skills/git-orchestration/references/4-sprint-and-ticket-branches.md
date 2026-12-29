### 4. Hierarchical Sprint & Ticket Sub-Branching Model

To ensure transparency, auditability, and clean Git history across multi-sprint agile delivery:
1. **Branch Hierarchy**:
   - `main`: Production release branch. Only receives direct promotion merges from `dev` upon full milestone/MVP releases, and hotfix PRs (Hotfix Lane, Section 9).
   - `hotfix/X.Y.Z+1-<slug>`: Hotfix branch, cut from the release tag `vX.Y.Z` on `main` and merged back into `main` by the maintainer (template ADR 0043). It is not a ticket branch.
   - `dev`: Persistent development & staging integration branch. Aggregates all completed sprint PRs before milestone release to `main`.
   - `feat/sprint-<N>-<slug>`: Sprint integration branch (branched from `dev`, or from the prototype branch in `prototype` delivery mode).
   - `proto/<name>`: Prototype integration branch (branched from `dev`; `prototype` mode only). It plays the role of `dev` for the prototype's sprints, and reaches `dev` in one PR that the maintainer merges.
   - `<type>/ticket-<N>.<M>-<slug>`: Ticket sub-branch (branched from its parent sprint branch), where `<type>` is the ticket's Conventional Commit type (`feat`, `fix`, `docs`, `ci`, ...). A ticket split over several PRs by the size cap adds one lower-case letter after its number on each later branch (`<type>/ticket-36.1b-<slug>`, then `36.1c`); its earlier PRs say `Refs #<ticket>` and the last one `Closes #<ticket>` (`agile-workflow` Section 2, `agent-delivery` Section 7).
2. **Ticket Isolation Invariant**:
   - Never dump implementation work directly into a sprint branch, `dev`, or `main`.
   - Each ticket MUST be developed, tested, and validated on its dedicated `<type>/ticket-<N>.<M>-<slug>` sub-branch.
3. **Merge Gate to Sprint Branch (Ticket Pull Request)**:
   - **No Local Merges**: Never execute a local `git merge` from a ticket sub-branch into a sprint branch.
   - Every ticket completion MUST be submitted via a GitHub Pull Request targeting its parent sprint branch: `gh pr create --base feat/sprint-<N>-<slug> --head <type>/ticket-<N>.<M>-<slug> --title "<type>(<scope>): <summary>" ...`
   - Run quality validation gates before PR submission.
   - **Merge authority** (template ADR 0008) follows `.agents/config.json → "delivery_mode"`: in `supervised` mode the maintainer merges every PR; in `delegated` and `prototype` mode an agent merges a ticket PR into its sprint branch, **only** with `python3 scripts/agent_merge.py <pr>`. Never merge yourself, with `gh pr merge` or through the API, and never retarget a PR's base, write branch refs through the API, or push straight to `dev` or `main`; the command policy asks on all of them (`agent-delivery` Section 10). The helper refuses unless all of these hold:
     1. The delivery mode allows the route, and the base is neither `dev` nor `main`.
     2. No open issue carries the `agents-paused` label (the maintainer's stop switch).
     3. No changed file is under `protected_paths` (by default the agents' own rules and CI, and the installer and PR Hygiene script that write and check them); such a PR goes to the maintainer.
     4. The PR is open, not a draft, and GitHub reports its merge state `CLEAN`.
     5. Every check run on the PR's **current head** completed and passed, and `Universal Quality Gate`, when it has entries there, has one that ran, not only skipped ones (template ADR 0055).
     6. The head contains the latest base branch. If the base moved, rebase and let CI run again.
     7. The newest review verdict on the PR approves that exact head:
        ```text
        REVIEW-VERDICT: APPROVE
        REVIEWED-HEAD: <full or 12+ character head SHA>
        ```
        A reviewer that finds problems posts `REVIEW-VERDICT: CHANGES` with numbered findings. Only a Reviewer agent posts it, and only a recorded verdict counts; without one, the maintainer merges by hand. The author of a PR never reviews it (`agent-delivery` Sections 2 and 3). Any push after the review needs a new verdict, except a rebase or history rewrite that keeps the identical patch, whose approval the merge helper carries over (`agent-delivery` Section 11, Dry run first).
     8. The PR has at most `max_review_iterations` `CHANGES` verdicts. Past that, the review loop has not converged: stop and ask the maintainer.
     9. A ticket PR changes at most `max_pr_lines` code lines, deletions included. Tests and paths matching a `pr_size_exclude` glob (default `**/*.md` and `docs/**`) do not count; the helper prints both counts. `[]` counts every non-test file. Over the cap, a line git's `--color-moved` marks as moved counts once by `pr_size_moves` (`once`, the default; `free`, not at all; `twice`, as before; template ADR 0024). Size a large move under the cap: keep each move in its own commits and put the `--color-moved` evidence in the PR body.
     10. No AI attribution in the PR body or commits. Run `--dry-run` first for the gate report. The helper merges with a merge commit pinned to the reviewed head and posts the report on the PR.
   - **Never stack PRs.** Each PR targets its real base and is merged on its own. A GitHub stack merge can land a ticket's commits on the wrong base (for example `main` instead of `dev`).
4. **Merge Gate to Dev Branch (Sprint Pull Request)**:
   - **No Local Merges**: Never execute a local `git merge` into `dev` or `main`.
   - Each completed sprint branch MUST be integrated into `dev` via a formal GitHub Pull Request: `gh pr create --base dev --head feat/sprint-<N>-<slug> --title "feat(<scope>): Sprint <N> <sprint-goal-summary>" ...`, with `<scope>` from `git_scopes` naming the area the sprint changes most (`template` in the template repository), never `sprint-<N>`, which PR Hygiene rejects. Before `gh pr create`, the Integrator runs `python3 scripts/sprint_integrate.py --preflight --base <base> --title "<title>" --body-file <path>` at the sprint tip, which checks the title, body structure, first-parent commit scopes since the merge base, and `scripts/pr_checks.py --local` on the same inputs with the sprint branch as its head. The preflight finds that branch itself: the checked-out sprint branch, or, when the checkout names none (a detached tip or an agent's own branch), exactly one `origin/feat/sprint-*` ref at HEAD; with any other count it fails: pass `--head <sprint branch>`.
   - All quality gates, regression tests, and acceptance criteria must pass before merging into `dev`.
   - **Merge authority**: only the maintainer merges into `dev`, in every delivery mode. Open the sprint PR once every ticket of the sprint is Integrated, the sprint's changelog PR has merged into the sprint branch (Section 6), and the end-to-end tests and demo evidence are recorded on it, then watch it for review (`AGENTS.md` §5).
   - **Prototype mode**: sprint PRs target `proto/<name>` instead of `dev`, and an agent merges them with `python3 scripts/agent_merge.py <pr>` under the gates of item 3. When the prototype works end to end, open one PR `proto/<name>` → `dev` with the demo steps, the test evidence, and the known gaps; the maintainer reviews and merges it.
5. **Phase-by-Phase Commits**: Commit sequentially as each phase completes within the ticket branch. Never defer.
6. **Pressing Issue Protocol**: for urgent fixes that can ship with the next release. A production defect in the released version that cannot wait for the next release takes the Hotfix Lane instead (Section 9). If an urgent issue is discovered mid-task:
   1. Stash or preserve uncommitted feature work.
   2. Open a concise issue for it in the release's milestone, as a sub-issue of that milestone's sprint issue (a patch sprint when the release has no sprint branch; create one if none exists), so the board tracks it (`agile-workflow` Section 3; patch sprints: Section 7). `git checkout dev && git checkout -b <type>/<pressing-issue> dev`.
   3. Implement atomically, validate, push, and submit a dedicated PR targeting `dev`.
   4. Rebase/sync active sprint branches with `dev` after the fix is merged. Before it merges, rebase or reword the `<type>/<pressing-issue>` branch only with `python3 scripts/rebase_ticket.py <branch>` (onto `origin/dev`), never a plain force push; the helper takes it once the `**Ticket branch**:` line of its open ticket under the patch sprint names it (`agent-delivery` Section 8, Which branch shapes the helpers take).

   **A defect found while verifying a release candidate** (on `dev`, before or during the release PR into `main`) is decided by the released tag, never by its urgency (template ADR 0043, amendment of 2026-11-09, #612). Run its reproduction on a checkout of the latest release tag, `git switch --detach vX.Y.Z`. If it reproduces on the tag, production has it: the Hotfix Lane (Section 9), once the maintainer approves it. If it does not reproduce there, only `dev` holds it: this protocol, a branch from `dev` and a PR into `dev`, which the release PR then carries with no extra version. A hotfix there would change on `main` lines that `dev` holds differently, and the release PR would conflict. Its ticket goes under the release milestone's patch sprint: the sprint issue that holds the release issue when it has no `**Sprint branch**:` line, else that milestone's branchless patch sprint (`agile-workflow` Section 7, Patch sprints). The fix never opens a new sprint branch. One command opens the ticket, and the sprint helper links it:
   ```bash
   gh issue create --title 'fix(<scope>): <summary>' --label 'fix,<scope>' --milestone '<release milestone>' --project '<github_project_name>' --assignee '@me' --body '**Ticket branch**: `fix/<slug>`'
   python3 scripts/sprint_issues.py --apply <sprint issue> <ticket>
   ```
7. **Pre-PR Audit**: `git log --graph --oneline -n <N>` + `git status --short` before submitting the sprint PR to `dev`.
8. **Branch Cleanup After Merge**: once a PR is merged and its head branch will not be reused by following tickets or sprints, delete it locally:
   ```bash
   git fetch --prune origin
   git branch -d <branch>
   ```
   - Deleting the merged remote branch is maintainer-confirmed (template ADR 0046: it asks every caller), leased: `git push origin --force-with-lease=refs/heads/<branch>:<sha> --delete <branch>`. Who runs it: `agent-delivery` Section 9, Remote ticket heads. No agent runs it unprompted.
   - Ticket heads under `remote_cleanup` (`.agents/config.json`, #1092): `per_pr` (default): each delete `scripts/agent_merge.py` prints, run as above; `sprint_batch`: it forwards no per-PR delete line; after the maintainer merges the sprint PR, it runs `python3 scripts/agents_clean.py --remote --delete --sprint <sprint issue>`, one leased delete per head the sprint PR's `### Final cleanup` lists, which the policy asks of the main session and denies to every subagent (`agent-delivery` Section 9, Remote ticket heads; #1317). `ci` (template ADR 0073): the sprint PR's merge runs `.github/workflows/sprint-cleanup.yml`, which deletes those heads and the sprint branch, leased, and records them on the sprint issue; its sweep and that command are fallbacks.
   - Ticket branches: clean up right after their PR merges into the sprint branch.
   - Sprint branches: clean up after the maintainer merges the sprint PR into `dev`.
   - **Never delete** `dev` or `main`, and never delete a sprint branch while any of its tickets are still open.
   - Use `git branch -d` (not `-D`), which refuses an unmerged branch.
   - GitHub's automatic head-branch delete (`delete_branch_on_merge`) stays off: the head stays until the delete `remote_cleanup` sets (#1092). A branch that `git fetch --prune` already removed is not an error; skip its deletion.
