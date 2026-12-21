# 0006: Optional Project Board Sync Component

**Date**: 2026-09-28
**Status**: Accepted (superseded in part by [0010](./0010-board-reconciler.md): the event model is replaced by a reconciler; packaging and security model kept); amended 2026-10-21 (issue #223): the token-bearing job checks out the default branch on every event and reads `PROJECT_TOKEN` from the `project-sync` environment, with a repository-secret opt-out for private repositories on GitHub Free

## Context

The `agile-workflow` skill tracks each sprint as a parent issue with its tickets as sub-issues, and defines a board status flow: Backlog, Ready, In progress, In review, Integrated, Done. Applying those moves by hand is error-prone, and one of them cannot happen by itself: GitHub acts on closing keywords (`Closes #12`) only in pull requests into the default branch, so neither a ticket PR into its sprint branch nor a sprint PR into `dev` closes any issue.

The downstream Neo project automated the flow with a `project-sync` workflow and script: branch and pull request events move issues on the board, merging a sprint PR into `dev` closes the sprint issue and its tickets, and publishing a release closes its milestone. It has a pure planning function with unit tests and a hardened `pull_request_target` workflow.

It also has requirements that not every project can meet: a personal access token with project access (the workflow token cannot reach a user- or organization-owned project), a board with a Status field and specific options, and the milestone naming convention `... (vX.Y.Z)`.

## Decision

We will ship the board sync as an **optional install component**, installed only on request.

1. The component lives in `components/project-sync/` in the template, not in `.github/`, so it never runs on the template repository itself. `scripts/install.sh --with-project-sync` copies it to `.github/workflows/project-sync.yml`, `.github/scripts/project_sync.py`, and `.github/scripts/tests/`. `--update` refreshes an installed component and never adds one.
2. The board number is read from `.agents/config.json → github_project_number`, which the installer asks for when the component is installed.
3. Security model:
   - The workflow uses `pull_request_target`, so it runs the workflow as it is on the default branch. It checks out only `.github/scripts` and `.agents/config.json`, from the default branch on every event (amendment below), with `persist-credentials: false`, and never checks out pull request code.
   - Permissions are `contents: read` and `issues: write`. Issues are closed with the workflow's `GITHUB_TOKEN`; `PROJECT_TOKEN` is used only for the Projects GraphQL API. It is a secret of the `project-sync` environment, which only the `sync` job declares (amendment below).
   - Without `PROJECT_TOKEN`, status moves are skipped with a warning and issue closing still works.
   - Actions are pinned by commit SHA.
4. Both user- and organization-owned boards are supported (`repositoryOwner` with a fragment for each owner type). Missing boards, Status fields, or options fail with a message naming what to add.
5. Installed projects run the component's tests in CI (Gate 1b runs `.github/scripts/tests`), and the template CI runs them from `components/`.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Install it by default | It needs a secret and board setup; without them every event warns or fails, which is noise for projects that do not use boards. |
| A GitHub App instead of a personal access token | Stronger (short-lived tokens, no personal account), but it needs app registration and hosting that a template cannot provide. A project can switch by supplying an app token as `PROJECT_TOKEN`. |
| Manual moves only | Already documented in `agile-workflow`; the automation removes the most error-prone step, closing tickets after the sprint merge. |
| Keep the files in `.github/` in the template | The workflow would run on the template repository's own events. |

## Consequences

**Positive**:
- Projects that use boards get Neo's automation with one flag, and the sprint merge closes the sprint and its tickets without a manual step.
- The same tests run in the template and in every installed project.

**Negative / Trade-offs**:
- `PROJECT_TOKEN` is a long-lived credential; it must be scoped to project access and rotated.
- Because of `pull_request_target`, a change to the workflow affects pull request events only after it reaches the default branch. Branch and tag creation, release, and manual events run the workflow file on their own ref. That is a credential exposure, not a timing detail: before the amendment below, the job also checked out the script from that ref and read a repository secret, so anyone who could push a branch could run their own code with `PROJECT_TOKEN`.
- The status names and the milestone title convention are fixed by the script.

## Amendment: the token-bearing job runs default-branch code only

**Date**: 2026-10-21 (issue #223)

**Context.** The `sync` job receives `PROJECT_TOKEN`, but its checkout set no `ref:`. `create` (a new branch or tag), `release`, and `workflow_dispatch --ref <branch>` run on a ref the pusher chooses, and `pull_request_target` checks out the tip of the PR's base branch (`dev` or a sprint branch), not the default branch. On those events the job ran `.github/scripts/project_sync.py` from that ref. Changing that script needs no `workflow` permission, so an identity with the Write role but without `workflow`, such as an agent, could read the token. A maintainer-issued classic token (`repo`, `project`) grants the maintainer's access to every repository they own.

**Decision.**

1. The checkout pins `ref: ${{ github.event.repository.default_branch }}`, so every event runs the default branch's script and config. A branch can remove the pin only by changing the workflow file, which needs the `workflow` permission that setup withholds from agents.
2. `PROJECT_TOKEN` moves from a repository secret to a secret of the `project-sync` environment, and the `sync` job declares `environment: project-sync`. An environment secret reaches only a job that declares that environment. Workflow files from before this amendment do not, so once the repository secret is deleted, a branch or tag created from an older commit, or a manual run on such a ref, gets no token. A workflow file that declares the environment also carries the pin, and changing either needs the `workflow` permission. The pin closes new refs, and the environment closes old ones.
3. No deployment-branch policy on the environment, and no `if:` on the event's ref. With the pin and the environment, the code that receives the token is the default branch's on every ref, so restricting the ref adds no protection. It would stop branch creation from moving a ticket to In progress and tag pushes and releases from syncing (milestone closing, #238), or fail those runs red. `create`, `release`, `pull_request_target`, `schedule`, and `workflow_dispatch` all stay. A maintainer may still add a deployment-branch policy, but it must allow every branch and tag the triggers run on: `pull_request_target` is evaluated against the pull request's base branch (`dev`, `feat/sprint-*`), and `create` against the new branch or `v*` tag. A run the policy refuses fails before it starts.
4. `PROJECT_TOKEN` is issued from an identity with no more access than the agents already hold (in `delegated` and `prototype` mode, the agent identity with board access), not from the maintainer's account (`setup` Step 5b), and stored as the environment's secret, with the repository secret deleted. Existing installs move the secret the same way.
5. Private repositories on GitHub Free have no environment secrets ("you must use GitHub Pro, GitHub Team, or GitHub Enterprise" for them in private repositories), so the environment is the default with an opt-out: the repository variable `PROJECT_SYNC_ENVIRONMENT` set to `none`. `sync` runs when the variable is anything else, unset included (an unset variable reads as an empty string), and declares the environment; `sync-repository-secret` runs only on `none`, with the same steps and no environment, and reads the repository secret. Each job's `if:` is documented syntax; an empty `environment:` expression is not documented to mean "no environment", and what a job naming an environment does on a plan without environments is not documented either, so the opt-out never relies on them: the job that names the environment is skipped. The variable chooses a job, not the token's reach: the opt-out job gets a token only if a repository secret exists. Repository variables can be set by anyone with write access (a collaborator on a personal repository), not only admins, so agents' tokens should not carry the Variables permission; but setting `none` where the token lives in the environment only runs the sync without a token.

**Consequences.**
- Older commits still carry the unpinned workflow, but without `environment:` their runs get no token. That holds only once the repository-level `PROJECT_TOKEN` is deleted: while it exists, a branch created from an older commit can still read it. Rotate the token if an untrusted identity could push branches before the move.
- Known gap on the opt-out (decision 5): with a repository secret, a workflow file from before this amendment, run from a branch or tag created from an older commit, reads the token with that ref's script, the exposure the environment closes elsewhere. Like the ruleset gap of private Free repositories (#226), it is accepted, not closed: the token is issued from the agent identity with the least scope, so it reaches nothing the pushers do not already hold, or the project runs the sync locally only. Moving to a paid plan or making the repository public removes the gap (`setup` Step 5b).
- An organization secret named `PROJECT_TOKEN` that this repository can read behaves like a repository secret toward older workflow files; remove the repository from its access.
- Each run of `sync` records a deployment in the `project-sync` environment, so the repository's Deployments list shows one entry per sync run.
- The first run creates the environment if it is missing, but without a secret: setup (and the upgrade of an existing install) needs a repository admin to add the secret to it and delete the repository one. Until then the job runs without a token: the board is not changed (a warning is printed) and closing still happens.

## Validation

- `python3 -m unittest discover -s components/project-sync/tests` passes in the template.
- `components/project-sync/tests/test_workflow.py` asserts that every checkout in both sync jobs pins the default branch, that `create` still triggers it, that the job declares the `project-sync` environment by default, that `PROJECT_SYNC_ENVIRONMENT=none` runs only `sync-repository-secret` with the same steps and no environment, and that no other job reads `secrets.PROJECT_TOKEN`.
- A fresh install without the flag has no component files; one with `--with-project-sync` has them, records the board number, and passes the component tests; `--update` keeps them.

## References

- [ADR 0003](./0003-hierarchical-branching-and-context-governance.md): sprint and ticket branching.
- [ADR 0005](./0005-opt-in-delivery-controls.md): opt-in delivery controls.
- `agile-workflow` skill, Board Status Flow.
- Neo `project-sync` workflow (downstream project), the source of this component.
