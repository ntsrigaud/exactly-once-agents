# 0044: CI Runners Come From Repository Variables, Never From Code

**Date**: 2026-10-31
**Status**: Accepted — Amends [0009](./0009-project-owned-extensions.md), [0012](./0012-light-job-runner-variables.md)
**Amended**: 2026-12-22 (issues #1614, #1613, #1329): Template Integrity's jobs read three variables, `CI_RUNS_ON`, `CI_LIGHT_RUNS_ON` for the Template Validation & Integrity check, and `RUNNER_IMAGE_RUNS_ON` for `runner-image` (see the amendment of that date below).
**Amended**: 2026-12-09 (issues #1113, #1138): `scripts/ci_tools.sh` takes a minimum version per tool, and the release jobs ask for `gh>=2.45`; a project that needs a newer gh passes its own minimum (see the gh minimum amendment below).
**Amended**: 2026-11-10 (issue #676): jobs on self-hosted runners install the tools they lack through `scripts/ci_tools.sh`, `actions/setup-python` stays hosted-only, and the table of decision 2 lists `RELEASE_RUNS_ON` and the Release Dry Run (see the amendment below).

## Context

GitHub sends a job to a self-hosted runner only when the job's `runs-on` names that runner's labels, and `runs-on` lives in the workflow files the template installs. A runner service, such as paddock (ntsrigaud/paddock#401), registers runners for a repository but cannot change those files.

The light jobs (`CI Settings`, `PR Hygiene`, the board `sync`) read their runner from repository variables since template ADR 0012. Two jobs still took theirs from committed code:

| Workflow | Job | Runner came from |
|---|---|---|
| `ci.yml` (shipped) | Universal Quality Gate | `.agents/config.json → ci_runs_on` (template ADR 0009) |
| `template-ci.yml` (template repository only) | Template Validation & Integrity | hard-coded `ubuntu-latest` |

So moving a project's Quality Gate to a self-hosted runner, or back, needed a pull request in that project, and the template's own Template Integrity job could not move at all. The maintainer decided on #466 (2026-10-31) that a project's CI runners are chosen by repository variables, never by committed code, and that `ci_runs_on` is retired rather than kept as a fallback.

## Decision

Maintainer decision, recorded on #466, 2026-10-31.

1. **The rule.** Every workflow job the template ships, and every job of the template's own repository, takes its runner from a repository variable and falls back to `ubuntu-latest` when the variable is unset or empty. No job hard-codes a runner, and no job reads it from a committed file. Moving CI to self-hosted runners and back needs no pull request and no file change in the project.
2. **The variables**, each an optional JSON runner spec: a quoted label (`"self-hosted"`) or a JSON array of labels (`["self-hosted", "linux"]`).

   | Variable | Jobs |
   |---|---|
   | `CI_RUNS_ON` | Universal Quality Gate (`ci.yml`); Template Validation & Integrity (`template-ci.yml`, template repository only) |
   | `CI_LIGHT_RUNS_ON` | `CI Settings` (`ci.yml`), `PR Hygiene` (`pr-checks.yml`) (template ADR 0012); `Release Dry Run` (`release.yml`, template ADR 0052) |
   | `RELEASE_RUNS_ON` | `Publish Release` (`release.yml`, template ADR 0052) |
   | `PROJECT_SYNC_RUNS_ON` | `sync` (`project-sync.yml`, `template-project-sync.yml`) (template ADR 0012) |

3. **The resolution order.** Each job reads `runs-on: ${{ fromJSON(vars.<VARIABLE> || '"ubuntu-latest"') }}`: the variable when it is set, else `ubuntu-latest`. Nothing else takes part: the `CI Settings` job no longer reads a runner, only `ci_timeout_minutes`, and the gate no longer reads `needs.settings` for its runner. The jobs on `CI_RUNS_ON` set up Python only on GitHub-hosted runners; self-hosted runners bring their own.
4. **`ci_runs_on` is retired, not kept as a fallback.** A fallback in a committed file would keep the PR the rule removes, and two sources for one runner leave a reader guessing which wins. The template config, a fresh install, and the migrations table carry no such key. `scripts/install.sh --update` removes it from a project's config and prints a notice: for a label or a list, the exact command that keeps the project's runner, `gh variable set CI_RUNS_ON --repo <owner/repo> --body '<spec>'`, with the project's value as the JSON spec; for `ubuntu-latest`, that no variable is needed. `--dry-run` prints the same notice. A config without the key is not reported. Until the maintainer sets the variable, the project's gate runs on `ubuntu-latest`.
5. **The rollback** is deleting the variable in the repository settings (`gh variable delete <NAME> --repo <owner/repo>`): its jobs return to `ubuntu-latest` on the next run, with no PR. This replaces the break-glass of template ADR 0012 decision 4, which still needed a PR to set `ci_runs_on` back.
6. **The light-job safety rules of template ADR 0012 still apply** to the runners these variables name. A runner named by `PROJECT_SYNC_RUNS_ON` never executes PR code and keeps no state between jobs, because `sync` holds `PROJECT_TOKEN`. A runner named by `CI_LIGHT_RUNS_ON` runs PR code, so it keeps no state between jobs and holds no secrets. The same holds for `CI_RUNS_ON`: the Quality Gate and Template Integrity check out and run PR code. Only repository admins set or delete variables, and agent identities must not have that access.

Decision 1 of template ADR 0009 names `.agents/config.json → ci_runs_on` as a CI extension point; this ADR supersedes that mention, and `ci_timeout_minutes` stays. Decision 3 of template ADR 0012 ("the gate is unchanged") and its rejected alternative "move the gate's runner to a variable too" are superseded by decision 1 above; the rest of template ADR 0012 stands.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Keep `ci_runs_on` as a fallback after `vars.CI_RUNS_ON` | Switching back still needs a PR where the key is set, and two sources for one runner hide which one a run used. |
| Leave a project's `ci_runs_on` silently dropped | Its gate would move to `ubuntu-latest` without a word; the notice gives the exact command to keep the runner. |
| Set the variable from the installer with `gh variable set` | The installer writes files; setting repository variables needs admin access agents must not have, and is the maintainer's choice. |
| One variable for every job | `sync` holds `PROJECT_TOKEN` and must not share a runner with jobs that run PR code (template ADR 0012). |

## Consequences

**Positive**:
- A runner service can be adopted, and dropped, by setting or deleting variables only.
- The template's own Template Integrity job can run on the same runners as its Quality Gate.
- One source and one expression form for every runner; a test fails on any other.

**Negative / Trade-offs**:
- The gate's runner is a repository setting, not a reviewed config change, and does not show in the repository history.
- A project that set `ci_runs_on` runs its gate on `ubuntu-latest` after the update until the maintainer runs the printed command.
- A wrong value (not valid JSON, or a label no runner has) fails or queues the jobs; the fix is to correct or delete the variable.

## Validation

`.agents/policy/tests/test_ci_workflow.py`: the Quality Gate and Template Integrity read `CI_RUNS_ON`; their runner resolves to the variable when set and to `ubuntu-latest` when unset or empty, and the light-job variable never moves them; `ci.yml` reads no `ci_runs_on`; Template Integrity sets up Python only on hosted runners; and no job in `.github/workflows/*.yml` or `components/project-sync/*.yml` has a `runs-on` other than a `vars.` expression with the `ubuntu-latest` fallback. `tests/test_install_answers.py`, `tests/test_install_update.py`, `tests/test_shipped_files.py`: a fresh install writes no `ci_runs_on`; an update with a label, a list, or the default removes it with the matching notice; an update without the key reports nothing; a dry run reports the removal and writes nothing; the migrations table has no `ci_runs_on` row.

## Amendment: Jobs Install Their Own Tools on Self-Hosted Runners (2026-11-10, issue #676)

Seen on this repository's own CI (#671): with `CI_RUNS_ON` naming a paddock runner, whose image is the upstream `ghcr.io/actions/actions-runner` image, Template Integrity's `test_install_m*.py` part failed with `FileNotFoundError: 'make'`. Decision 3 said that self-hosted runners bring their own Python, and nothing said who brings the other tools: the image carries `python3` (only as a dependency of another package), `git`, `bash`, `curl` and `jq`, but not `make` or `gh`, and it gives the job user password-less `sudo` and `apt-get`. The maintainer decided on Sprint 40 (#677), 2026-11-10:

1. **A job checks and installs its own tools** (amends decision 3). The jobs `static` and `template-tests` of `template-ci.yml`, and the Quality Gate of `ci.yml`, PR Hygiene of `pr-checks.yml`, and the Release Dry Run and Publish Release of `release.yml`, first run `scripts/ci_tools.sh <tool>...` for the tools it needs: `python3` and `git` everywhere, `make` where Template Integrity's tests or a project's configured commands run it, and `gh` in the Release Dry Run and, when `release_publishing` is `ci`, in Publish Release. The script checks that a tool is on `PATH`, not its version: the Quality Gate's tool step checks that `python3` is 3.11 or later. A tool already on `PATH` costs nothing, so GitHub-hosted runners install nothing. CI Settings (a sparse checkout of `.agents/config.json`), Project Sync and `validate-template` run no tool step, so the runner image must provide `python3` (and `git` where they use it) for them. On a self-hosted runner (`RUNNER_ENVIRONMENT` is `self-hosted`) with `apt-get`, and password-less `sudo` or a job that runs as root, a missing tool is installed from the image's Ubuntu archive through a fixed tool-to-package map (`make`, `gh`, `python3`, `git`, `jq`, `shellcheck`, `curl`), never from a PPA, another apt repository, or a download. Otherwise the job fails at that step, naming each missing tool.
2. **`actions/setup-python` stays hosted-only.** On a self-hosted runner `python3` comes from the image or from `scripts/ci_tools.sh`. Running setup-python everywhere was measured on a paddock runner at 8-10 s per job with no reuse between jobs, and it fails on runners without the hosted tool-cache layout.
3. **The runner image contract.** A self-hosted runner image either gives the job user `apt-get` and password-less `sudo` (or runs the job as root), or carries every tool its jobs name. The project's own tools stay in `.github/actions/project-setup/action.yml` (template ADR 0009), which the Quality Gate runs after its tool step and before its configured commands; the gate then fails naming any configured command whose program is still missing. A missing `make` in the Quality Gate only warns in the tool step, so Project setup can still install it. `scripts/ci_tools.sh` is in the default `protected_paths`, since it runs with `sudo` in every job (#686).
4. **The table of decision 2** now lists `RELEASE_RUNS_ON` (`Publish Release`) and the `Release Dry Run` on `CI_LIGHT_RUNS_ON`, which came with release publishing (template ADR 0052) and already follow decision 1.

Validation: `scripts/ci_tools.sh` and its tests (ticket 40.1, #671); `.agents/policy/tests/test_ci_workflow.py`, whose checks of each job's tool step come with tickets 40.2 (#673) and 40.3 (#674); the `runner-image` job of `template-ci.yml` (#675), which runs `scripts/ci_tools.sh` on the pinned upstream runner image (in Docker on a GitHub-hosted runner, in the job's own environment on a self-hosted one) and is required by Template Integrity; `tests/test_install_answers.py` (`test_python_older_than_3_11_is_refused_with_the_minimum`: the installer stops on Python older than 3.11 and names the minimum).

## Amendment: A Minimum gh Version (2026-12-09, issues #1113, #1138)

Seen on a project's self-hosted runners (#1113): Ubuntu 24.04 (noble) archives gh 2.45.0, and `gh variable get` arrived in gh 2.50.0. A runner whose gh came from the archive passed the tool step, since `scripts/ci_tools.sh` checked only that gh was on `PATH`, and the job failed later at the first newer subcommand, while a runner with GitHub's own gh package passed the same job, so the runners looked flaky. The maintainer decided on Sprint 74 (#1145), 2026-12-09:

1. **A tool may name a minimum version** (amends decision 1 of the 2026-11-10 amendment, which checked only that a tool is on `PATH`). An argument `'<tool>>=<version>'` makes `scripts/ci_tools.sh` read the tool's `--version` and fail, naming the tool, the version found, the minimum, and where to get a current one, when that version is lower or cannot be read. The check holds for a tool already on `PATH` and for one it has just installed from the archive; a present tool is never upgraded. A bare `<tool>` keeps checking presence only.
2. **The template's minimum gh is 2.45**, what `scripts/release_publish.py` runs: `release view --json`, `release create --verify-tag --notes-file --latest`, and `api --paginate --jq`, all in noble's archive gh. The Release Dry Run and, in `ci` mode, Publish Release call `scripts/ci_tools.sh` with `'gh>=2.45'`. No other template job checks gh through `scripts/ci_tools.sh`, so `ci.yml` and `pr-checks.yml` are unchanged.
3. **A project's newer subcommands carry their own minimum.** A project whose steps run `gh variable get` (gh 2.50.0) or another subcommand newer than 2.45 passes its own minimum, such as `'gh>=2.50'`, in its own `scripts/ci_tools.sh` call, in `.github/actions/project-setup` or `.github/actions/project-release` (template ADR 0009). An archive gh below that minimum then fails at setup, naming its version, instead of mid-job, which closes the failure #1113 reported.

Validation: `tests/test_ci_tools.py` (a gh below the minimum fails naming the version found, the minimum, and where to get one; one at or above it passes and installs nothing; a missing gh is installed and then checked); `.agents/policy/tests/test_ci_workflow.py` (both release jobs that check gh name `'gh>=2.45'`).

## Amendment: Template Integrity's Runners (2026-12-22, issues #1614, #1613, #1329)

Decision 2 names `CI_RUNS_ON` for Template Validation & Integrity, when Template Integrity was one job. It now runs four (#658, #1613): `static`, `template-tests`, `runner-image`, and `validate-template`, whose check is Template Validation & Integrity and only reads the other three jobs' results. Sprint 92 (#1623, M31) moved that check to the light runner, and `runner-image` got its own variable for a Linux runner with `apt-get` and `sudo` when `CI_RUNS_ON` names one without them, such as a macOS runner (#1329). The rows of decision 2 for Template Integrity read:

| Variable | Jobs (`template-ci.yml`, template repository only) |
|---|---|
| `CI_RUNS_ON` | `static` (Static Checks & Installer Lifecycle), `template-tests` (Template Tests), and `runner-image` while `RUNNER_IMAGE_RUNS_ON` is unset |
| `CI_LIGHT_RUNS_ON` | `validate-template` (Template Validation & Integrity) |
| `RUNNER_IMAGE_RUNS_ON` | `runner-image` (Runner Image Tools (ci_tools.sh)) |

1. **Two variables for one job** (amends decision 3). `runner-image` reads `runs-on: ${{ fromJSON(vars.RUNNER_IMAGE_RUNS_ON || vars.CI_RUNS_ON || '"ubuntu-latest"') }}`: the first variable set, else `ubuntu-latest`. Every other job keeps the one-variable form.
2. **The light-job rules apply to `validate-template`** (decision 6): it checks out no code and runs no PR code, so the runners of `CI_LIGHT_RUNS_ON` serve it. `RUNNER_IMAGE_RUNS_ON` names runners that run PR code with `sudo`, so the rules of `CI_RUNS_ON` apply to them.
3. **The Context table is history.** Its row for Template Validation & Integrity describes the hard-coded runner this record replaced on 2026-10-31.

Validation: `.agents/policy/tests/test_ci_workflow.py` (`TemplateIntegrityJobsTest`; each job's `runs-on` and its fallback); `README.md`, Runners, lists each variable with its jobs.

## References

- [template ADR 0009](./0009-project-owned-extensions.md), [template ADR 0012](./0012-light-job-runner-variables.md).
- Issue #466; ntsrigaud/paddock#401.
- GitHub docs: "Store information in variables" and "Choosing the runner for a job".
