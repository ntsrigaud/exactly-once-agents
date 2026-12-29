### 9. Hotfix Lane (template ADR 0043)

The one way into `main` besides the release PR from `dev`. It is for a production defect in the released version `vX.Y.Z` that cannot wait for the next milestone's release, and the trigger is a check: the defect reproduces on a checkout of the tag `vX.Y.Z`, and the hotfix PR shows it (step 3); a defect that only `dev` holds goes to `dev` (Section 4, item 6, release candidate). The Pressing Issue Protocol (Section 4, item 6) stays for urgent fixes that can ship with the next release. The maintainer approves each hotfix, it is one ticket, and at most one hotfix is open at a time. `X.Y.Z+1` is the next patch version. A project whose versions have four parts (calendar versioning, such as `v0.26.45`) takes the next micro segment instead, `X.Y.Z.1` after `vX.Y.Z` and `X.Y.Z.(N+1)` after `vX.Y.Z.N`, and writes it wherever `X.Y.Z+1` stands below (the helpers read both forms, #613). Agents run steps 1 to 3 and 6 to 7; the maintainer merges every PR into `main` and `dev` and runs step 5. Replace every `<...>` and `X.Y.Z+1` first.

1. **Plan** (the Lead, after the maintainer's approval): a milestone `Hotfix vX.Y.Z+1 — <summary>`, with no `M<nn>`: a hotfix is unplanned work, so it consumes no planned milestone number, and the next planned milestone keeps the next number (`agile-workflow` Section 7, Hotfix lane; template ADRs 0019 and 0043, amendments of 2026-11-09, #613); a patch sprint (no `**Sprint branch**:` line) holding the hotfix ticket, labelled `hotfix`, and the back-merge issue; then link both under the sprint, and set the hotfix ticket's `Class of service` to `Expedite` on the board. The hotfix PR is the patch's release PR, so no separate release issue is needed. The `hotfix` label exists once per repository (`gh label create hotfix --color B60205 --description 'Production fix shipped through the hotfix lane'`); the maintainer creates the board's single-select field `Class of service` (`Standard`, `Expedite`) once, in the GitHub UI, and the board sync never sets it.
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
   git push origin hotfix/X.Y.Z+1-<slug>:refs/heads/hotfix/X.Y.Z+1-<slug>   # no -u: Section 5
   gh pr create --base main --head hotfix/X.Y.Z+1-<slug> --title "fix(<scope>): <summary>" \
     --assignee "@me" --project "<github_project_name>" --label "fix,<scope>,hotfix" \
     --body-file docs/drafts/prs/pr_hotfix-X.Y.Z+1.md
   ```
4. **Review and merge**: a Reviewer agent reviews the hotfix PR (`agent-delivery` Section 3), and only the maintainer merges it, as every PR into `main`. `scripts/agent_merge.py` refuses a hotfix PR in every delivery mode, as it refuses the back-merge and catch-up PRs below (template ADR 0043).
5. **Tag and Release**: as in Post-Merge Release Publishing (Section 10), with the hotfix milestone's title as the tag message. With `release_publishing` set to `ci`, the maintainer's merge of the hotfix PR publishes both, and the commands below are only the fallback; with `manual`, the maintainer runs them (template ADR 0052). The Release title is `<Project> — Hotfix <summary> (vX.Y.Z+1)` (template ADRs 0039 and 0041). The board sync (`--close-merged`) closes the hotfix milestone and its patch sprint once the back-merge (step 6) is Integrated.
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
   git push origin chore/hotfix-X.Y.Z+1-into-dev:refs/heads/chore/hotfix-X.Y.Z+1-into-dev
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
