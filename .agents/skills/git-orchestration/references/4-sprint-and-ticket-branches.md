### 4. Hierarchical Sprint & Ticket Sub-Branching Model

To ensure transparency, auditability, and clean Git history across multi-sprint agile delivery:
1. **Branch Hierarchy**:
   - `main`: Production release branch. Only receives direct promotion merges from `dev` upon full milestone/MVP releases, and hotfix PRs (Hotfix Lane, below).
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
        A reviewer that finds problems posts `REVIEW-VERDICT: CHANGES` with numbered findings. Only a Reviewer agent posts it, and only a recorded verdict counts; without one, the maintainer merges by hand. The author of a PR never reviews it (`agent-delivery` Sections 2 and 3). Any push after the review needs a new verdict, except a rebase or history rewrite that keeps the identical patch, whose approval the merge helper carries over (`agent-delivery` Section 7, step 5).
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
6. **Pressing Issue Protocol**: for urgent fixes that can ship with the next release. A production defect in the released version that cannot wait for the next release takes the Hotfix Lane instead (below). If an urgent issue is discovered mid-task:
   1. Stash or preserve uncommitted feature work.
   2. Open a concise issue for it in the release's milestone, as a sub-issue of that milestone's sprint issue (a patch sprint when the release has no sprint branch; create one if none exists), so the board tracks it (`agile-workflow` Section 3). `git checkout dev && git checkout -b <type>/<pressing-issue> dev`.
   3. Implement atomically, validate, push, and submit a dedicated PR targeting `dev`.
   4. Rebase/sync active sprint branches with `dev` after the fix is merged. Before it merges, rebase or reword the `<type>/<pressing-issue>` branch only with `python3 scripts/rebase_ticket.py <branch>` (onto `origin/dev`), never a plain force push; the helper takes it once the `**Ticket branch**:` line of its open ticket under the patch sprint names it (`agent-delivery` Section 8, Which branch shapes the helpers take).

   **A defect found while verifying a release candidate** (on `dev`, before or during the release PR into `main`) is decided by the released tag, never by its urgency (template ADR 0043, amendment of 2026-11-09, #612). Run its reproduction on a checkout of the latest release tag, `git switch --detach vX.Y.Z`. If it reproduces on the tag, production has it: the Hotfix Lane (below), once the maintainer approves it. If it does not reproduce there, only `dev` holds it: this protocol, a branch from `dev` and a PR into `dev`, which the release PR then carries with no extra version. A hotfix there would change on `main` lines that `dev` holds differently, and the release PR would conflict. Its ticket goes under the release milestone's patch sprint: the sprint issue that holds the release issue when it has no `**Sprint branch**:` line, else that milestone's branchless patch sprint (`agile-workflow` Section 3, Patch sprints). The fix never opens a new sprint branch. One command opens the ticket, and the sprint helper links it:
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
   - Deleting the merged remote branch is maintainer-confirmed (template ADR 0046: it asks every caller), leased: `git push origin --force-with-lease=refs/heads/<branch>:<sha> --delete <branch>`. Who runs it: `agent-delivery` Section 9, One cleanup path. No agent runs it unprompted.
   - Ticket heads under `remote_cleanup` (`.agents/config.json`, #1092): `per_pr` (default): each delete `scripts/agent_merge.py` prints, run as above; `sprint_batch`: it forwards no per-PR delete line; after the maintainer merges the sprint PR, it runs `python3 scripts/agents_clean.py --remote --delete --sprint <sprint issue>`, one leased delete per head the sprint PR's `### Final cleanup` lists, which the policy asks of the main session and denies to every subagent (`agent-delivery` Section 7, item 6; #1317). `ci` (template ADR 0073): the sprint PR's merge runs `.github/workflows/sprint-cleanup.yml`, which deletes those heads and the sprint branch, leased, and records them on the sprint issue; its sweep and that command are fallbacks.
   - Ticket branches: clean up right after their PR merges into the sprint branch.
   - Sprint branches: clean up after the maintainer merges the sprint PR into `dev`.
   - **Never delete** `dev` or `main`, and never delete a sprint branch while any of its tickets are still open.
   - Use `git branch -d` (not `-D`), which refuses an unmerged branch.
   - GitHub's automatic head-branch delete (`delete_branch_on_merge`) stays off: the head stays until the delete `remote_cleanup` sets (#1092). A branch that `git fetch --prune` already removed is not an error; skip its deletion.

#### Hotfix Lane (template ADR 0043)

The one way into `main` besides the release PR from `dev`. It is for a production defect in the released version `vX.Y.Z` that cannot wait for the next milestone's release, and the trigger is a check: the defect reproduces on a checkout of the tag `vX.Y.Z`, and the hotfix PR shows it (step 3); a defect that only `dev` holds goes to `dev` (item 6, release candidate). The Pressing Issue Protocol (item 6) stays for urgent fixes that can ship with the next release. The maintainer approves each hotfix, it is one ticket, and at most one hotfix is open at a time. `X.Y.Z+1` is the next patch version. A project whose versions have four parts (calendar versioning, such as `v0.26.45`) takes the next micro segment instead, `X.Y.Z.1` after `vX.Y.Z` and `X.Y.Z.(N+1)` after `vX.Y.Z.N`, and writes it wherever `X.Y.Z+1` stands below (the helpers read both forms, #613). Agents run steps 1 to 3 and 6 to 7; the maintainer merges every PR into `main` and `dev` and runs step 5. Replace every `<...>` and `X.Y.Z+1` first.

1. **Plan** (the Lead, after the maintainer's approval): a milestone `Hotfix vX.Y.Z+1 — <summary>`, with no `M<nn>`: a hotfix is unplanned work, so it consumes no planned milestone number, and the next planned milestone keeps the next number (`agile-workflow` Section 3; template ADRs 0019 and 0043, amendments of 2026-11-09, #613); a patch sprint (no `**Sprint branch**:` line) holding the hotfix ticket, labelled `hotfix`, and the back-merge issue; then link both under the sprint, and set the hotfix ticket's `Class of service` to `Expedite` on the board. The hotfix PR is the patch's release PR, so no separate release issue is needed. The `hotfix` label exists once per repository (`gh label create hotfix --color B60205 --description 'Production fix shipped through the hotfix lane'`); the maintainer creates the board's single-select field `Class of service` (`Standard`, `Expedite`) once, in the GitHub UI, and the board sync never sets it.
   ```bash
   gh api repos/<owner>/<repo>/milestones -f title='Hotfix vX.Y.Z+1 — <summary>'
   gh issue create --title 'Hotfix X.Y.Z+1: <summary>' --label sprint \
     --milestone 'Hotfix vX.Y.Z+1 — <summary>' --project '<github_project_name>' --assignee '@me' \
     --body '**Goal**: ship the fix for <defect> as vX.Y.Z+1 and bring it into `dev`.'
   gh issue create --title 'fix(<scope>): <summary>' --label 'fix,<scope>,hotfix' \
     --milestone 'Hotfix vX.Y.Z+1 — <summary>' --project '<github_project_name>' --assignee '@me' \
     --body '**Ticket branch**: `hotfix/X.Y.Z+1-<slug>`

   <the defect in production, how to reproduce it, and checkable acceptance criteria>'
   gh issue create --title 'chore(<scope>): bring the X.Y.Z+1 hotfix into dev' --label 'chore,<scope>' \
     --milestone 'Hotfix vX.Y.Z+1 — <summary>' --project '<github_project_name>' --assignee '@me' \
     --body '**Ticket branch**: `chore/hotfix-X.Y.Z+1-into-dev`

   Back-merge of vX.Y.Z+1 from `main` into `dev` (template ADR 0043).'
   gh api repos/<owner>/<repo>/issues/<ticket> --jq .id                    # prints the ticket's id
   gh api -X POST repos/<owner>/<repo>/issues/<sprint>/sub_issues -F sub_issue_id=<ticket id>
   gh api repos/<owner>/<repo>/issues/<back-merge issue> --jq .id
   gh api -X POST repos/<owner>/<repo>/issues/<sprint>/sub_issues -F sub_issue_id=<back-merge issue id>
   gh project view <project number> --owner <owner> --format json --jq .id   # the project id
   gh project field-list <project number> --owner <owner> --format json \
     --jq '.fields[] | select(.name == "Class of service")'                   # field and option ids
   gh project item-list <project number> --owner <owner> --format json \
     --jq '.items[] | select(.content.number == <ticket>) | .id'              # the ticket's item id
   gh project item-edit --project-id <project id> --id <item id> --field-id <field id> \
     --single-select-option-id <Expedite option id>
   ```
2. **Branch from the tag** (the Implementer): `hotfix/X.Y.Z+1-<slug>` from the release tag `vX.Y.Z` on `main`, never from `dev`. The helpers know the branch (`HOTFIX_BRANCH` in `scripts/lib/branches.py`): PR Hygiene fails a hotfix PR whose base is not `main`, whose version is not the next patch (or micro segment) of the latest release tag, or whose branch name is malformed, and a `chore/hotfix-X.Y.Z+1-into-dev` PR whose base is not `dev`; the rebase helper refuses both branches.
   ```bash
   git fetch origin --tags
   git switch -c hotfix/X.Y.Z+1-<slug> vX.Y.Z
   ```
3. **The hotfix PR into `main`** (the Implementer), in single-file commits: the failing test, then the fix (`tdd-discipline`); the version bump (the project's version file, if it has one; a release of the template itself also bumps `.agents/config.json → template_version`, template ADR 0049); and the `## [X.Y.Z+1] - YYYY-MM-DD` section of `CHANGELOG.md`, placed below `## [Unreleased]` and above `## [X.Y.Z]`, opening with its `### Highlights` block and holding the entry in the entry style (Section 6, Changelog Synchronization), committed as `docs(changelog): release X.Y.Z+1`. The PR is its own release PR, so its entry lands under the version (Section 6, rules 3 and 4). The PR body uses the Section 5 headings and adds a `## Reproduces on vX.Y.Z` section, naming the release the hotfix patches, with the command run on a checkout of that tag and its failing output, each in a fenced block. PR Hygiene fails a hotfix PR whose body lacks it, names another tag, or holds no fenced command and output (`Hotfix Reproduction` row); it cannot run the command, so the Reviewer runs it on the tag (`agent-delivery` Section 3). A hotfix is published by the pipeline of its tag: its merge runs the Release workflow and the release scripts as `main` holds them, not as `dev` does, so a fix to them on `dev` since the tag is absent (template ADRs 0043 and 0052, amendments of 2026-11-10, #620). PR Hygiene's `Pipeline Parity` row warns when `dev` changed a file in `release_pipeline_paths` since `main`: port what the hotfix needs into this PR, or say in the body why not. Run the release dry run on the hotfix branch and put its printed `Tag message:` and `Release title:` lines in a `## Release Dry Run` section of the PR body; the Reviewer checks them against the hotfix milestone `Hotfix vX.Y.Z+1 — <summary>` and the title `<Project> — Hotfix <summary> (vX.Y.Z+1)`, and a mismatch is a blocking finding. Check the notes and the PR, then push and open it with `Closes #<hotfix ticket>`, which closes the ticket when the maintainer merges, since `main` is the default branch:
   ```bash
   python3 scripts/release_notes.py X.Y.Z+1 --ref HEAD
   python3 scripts/release_publish.py --dry-run          # the Tag message and Release title lines
   python3 scripts/pr_checks.py --local main --title "fix(<scope>): <summary>"
   git push -u origin hotfix/X.Y.Z+1-<slug>
   gh pr create --base main --head hotfix/X.Y.Z+1-<slug> --title "fix(<scope>): <summary>" \
     --assignee "@me" --project "<github_project_name>" --label "fix,<scope>,hotfix" \
     --body-file docs/drafts/prs/pr_hotfix-X.Y.Z+1.md
   ```
4. **Review and merge**: a Reviewer agent reviews the hotfix PR (`agent-delivery` Section 3), and only the maintainer merges it, as every PR into `main`. `scripts/agent_merge.py` refuses a hotfix PR in every delivery mode, as it refuses the back-merge and catch-up PRs below (template ADR 0043).
5. **Tag and Release**: as in Post-Merge Release Publishing (Section 6), with the hotfix milestone's title as the tag message. With `release_publishing` set to `ci`, the maintainer's merge of the hotfix PR publishes both, and the commands below are only the fallback; with `manual`, the maintainer runs them (template ADR 0052). The Release title is `<Project> — Hotfix <summary> (vX.Y.Z+1)` (template ADRs 0039 and 0041). The board sync (`--close-merged`) closes the hotfix milestone and its patch sprint once the back-merge (step 6) is Integrated.
   ```bash
   git checkout main && git pull origin main
   git tag -a vX.Y.Z+1 -m "Hotfix vX.Y.Z+1 — <summary>"
   python3 scripts/release_tag.py X.Y.Z+1 --milestone "Hotfix vX.Y.Z+1 — <summary>"
   git push origin vX.Y.Z+1
   python3 scripts/release_notes.py X.Y.Z+1 --title
   python3 scripts/release_notes.py X.Y.Z+1 > docs/drafts/releases/vX.Y.Z+1-notes.md && \
   gh release create vX.Y.Z+1 --verify-tag \
     --title "<the title the previous line printed>" \
     --notes-file docs/drafts/releases/vX.Y.Z+1-notes.md
   ```
6. **Back-merge at once** (the Lead opens it, the maintainer merges it): right after the release, a PR from `main` into `dev`, whose body uses the Section 5 headings with `Closes #<back-merge issue>` as its Issue Reference. The maintainer merges it with a merge commit, never squash or rebase, so `dev` contains the tagged commit and `## [Unreleased]` stays above `## [X.Y.Z+1]` in `CHANGELOG.md`. The back-merge is never deferred to a later sprint; the sync tracks it (#443): it marks the back-merge issue Integrated when this PR merges, and warns while a released hotfix has no merged back-merge. It finds the back-merge issue by its `**Ticket branch**:` line naming `chore/hotfix-X.Y.Z+1-into-dev`, which the issue carries even when the PR comes from `main`; any other open issue in the hotfix milestone keeps that milestone open. A missed back-merge fails the next release early: PR Hygiene fails a release PR into `main` while `main` holds a non-merge commit its head lacks (`Release Base` row), and names this step (#612). When the hotfix merges into `main` while a release PR is already open, the maintainer re-runs PR Hygiene on that release PR: its run reads `base.sha`, which is `main` as of the PR's last event, so the earlier run passed without the hotfix commit (#613).
   ```bash
   gh pr create --base dev --head main --title "chore(<scope>): bring the X.Y.Z+1 hotfix into dev" \
     --assignee "@me" --project "<github_project_name>" --label "chore,<scope>" \
     --body-file docs/drafts/prs/pr_hotfix-X.Y.Z+1-into-dev.md
   ```
   When GitHub reports a conflict, usually in `CHANGELOG.md` where `dev`'s `## [Unreleased]` entries meet the new section, the maintainer resolves it on a branch cut from `main`, never on `main` itself, and opens the PR from that branch instead; that `chore/hotfix-X.Y.Z+1-into-dev` PR also merges with a merge commit (agents never run `git merge`):
   ```bash
   git fetch origin
   git switch -c chore/hotfix-X.Y.Z+1-into-dev origin/main
   git merge origin/dev        # keep ## [Unreleased] with dev's entries above ## [X.Y.Z+1]
   git push -u origin chore/hotfix-X.Y.Z+1-into-dev
   gh pr create --base dev --head chore/hotfix-X.Y.Z+1-into-dev --title "chore(<scope>): bring the X.Y.Z+1 hotfix into dev" \
     --assignee "@me" --project "<github_project_name>" --label "chore,<scope>" \
     --body-file docs/drafts/prs/pr_hotfix-X.Y.Z+1-into-dev.md
   ```
7. **Open sprints take the fix**: once the back-merge has merged, every open sprint branch takes the fix from `dev` through a catch-up PR from `dev` into it. `scripts/agent_merge.py` refuses a PR from `dev` into a sprint branch, and the PR brings released code into the sprint, so the maintainer merges the catch-up PRs in every delivery mode. Each catch-up PR body uses the Section 5 headings, and the catch-up PR body carries `Refs #<back-merge issue>` as its Issue Reference, since PR Hygiene fails a body that names no issue (a sprint branch is never rebased in place: its ruleset refuses a force push); then each open ticket branch rebases on its sprint branch with the rebase helper, which rebases `origin/<branch>` when there is no local ticket branch, as after detached Implementer rounds (`agent-delivery` Section 8, Rebasing a detached ticket).
   ```bash
   gh pr create --base feat/sprint-<N>-<slug> --head dev --title "chore(<scope>): bring the X.Y.Z+1 hotfix into sprint <N>" \
     --assignee "@me" --project "<github_project_name>" --label "chore,<scope>" \
     --body-file docs/drafts/prs/pr_hotfix-X.Y.Z+1-into-sprint-<N>.md
   python3 scripts/rebase_ticket.py <type>/ticket-<N>.<M>-<slug>
   ```
8. **Retrospective**: the next sprint review carries a note on the hotfix: why the defect escaped, and a follow-up ticket when the root cause needs one (`agile-workflow` Section 5).
