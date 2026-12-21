## 8. Project Extensions

Never edit template-owned files (`ci.yml`, `pr-checks.yml`, `policy.py`, the adapters, template skills): updates overwrite them. An update that finds one edited since the last install (`.agents/template-manifest.json`) lists it and stops; `--force` overwrites it and keeps the project's copy in `.agents/update-backup/<old-version>/`. Extend instead, in files the installer never touches:

| Need | Where |
|---|---|
| A longer Quality Gate timeout | `.agents/config.json → ci_timeout_minutes` |
| A longer bound on the project setup and teardown steps (default 15 minutes each) | `.agents/config.json → ci_setup_timeout_minutes` |
| CI on a self-hosted or larger runner | repository variables `CI_RUNS_ON`, `CI_LIGHT_RUNS_ON`, `PROJECT_SYNC_RUNS_ON` and `RELEASE_RUNS_ON`, never a file; see "Run CI on self-hosted runners" below |
| Stack tools, service images, or project checks before the gates | `.github/actions/project-setup/action.yml` (a composite action; it may read `vars` and `github.token`) |
| Cleanup after the gates, even on failure | `.github/actions/project-teardown/action.yml` |
| Build steps for a release published from CI (`release_publishing` is `ci`), run before the tag | `.github/actions/project-release/action.yml` (it reads `RELEASE_VERSION`; template ADR 0052). It runs in the publish job, which holds `GITHUB_TOKEN` with `contents: write`: it gets no token in its environment or git config but can read `github.token`, so keep untrusted code out of it; it is under `.github/`, a protected path |
| Extra deny or ask rules for agents | `.agents/policy/project_policy.py` → `RULES`, tested in `.agents/policy/tests/test_project_policy.py` |
| Letting agents operate the project's own services | `project_policy.py` → `exempt(rule_id, segment, config)`, for `compose-lifecycle`, `container-termination`, or `make-infrastructure` only; record it in an ADR |
| A template permission rule removed on purpose from `.claude/settings.json` | `.agents/config.json → permission_exemptions` |
| Project procedures for agents | a project-owned skill, `.agents/skills/<project>-<topic>/` |

To change a template test, add your own test module (for example `.agents/policy/tests/test_<project>_hooks.py`) instead of patching the template test at import time: a patch that names a template test by class and method breaks with an `ImportError` when an update renames it. The template tests are written to accept project extensions where template ADR 0009 allows one, so no replacement is needed. `ClaudeSettingsTest.test_subagents_run_the_same_stop_gate` accepts extra project hooks after the `Stop` hooks in `SubagentStop`. If a template test still rejects a legitimate extension, open an issue on the template instead of overriding it.

A Rust workspace gets `.github/actions/project-setup/action.yml` with the Rust build cache and gate tools on install; it is the project's file from then on.

#### Run CI on self-hosted runners (template ADR 0044)

Repository variables choose every job's runner, so no file in the project changes and no PR is needed, to move or to go back. Each variable is a JSON runner spec, a quoted label or a list of labels; unset, its jobs run on `ubuntu-latest`. The maintainer, who has admin access to the repository, sets them:
- `gh variable set CI_RUNS_ON --repo <owner/repo> --body '"self-hosted"'` moves the Universal Quality Gate.
- When the runner qualifies (template ADR 0012), `CI_LIGHT_RUNS_ON` moves `CI Settings` and `PR Hygiene`, and `PROJECT_SYNC_RUNS_ON` moves Project Sync. A runner named by `CI_RUNS_ON` or `CI_LIGHT_RUNS_ON` runs PR code, so it keeps no state between jobs (no persistent cache volumes) and holds no secrets. On a persistent runner, light jobs share the workspace with heavy jobs when both variables name the same label, so give light jobs a runner label of their own in `CI_LIGHT_RUNS_ON`; the template's partial checkouts each use a folder of their own, so a light job never leaves the next job a sparse tree. A runner named by `PROJECT_SYNC_RUNS_ON` receives `PROJECT_TOKEN`, so it never runs PR code and keeps no state between jobs.
- To go back, or when the self-hosted runners go down, `gh variable delete <NAME> --repo <owner/repo>`: the next run is on `ubuntu-latest`.

The Quality Gate, PR Hygiene, the Release Dry Run and Publish Release (in the template repository also Template Integrity's `static` and `template-tests`) first run `scripts/ci_tools.sh` for the tools they need (`python3` and `git`, with Python 3.11 or later required by the Quality Gate; `make` when a configured command runs it; `gh` in the Release Dry Run, and in Publish Release when `release_publishing` is `ci`). A tool on `PATH` costs nothing; on a self-hosted runner with `apt-get` and password-less `sudo` (or a job running as root), a missing one is installed from the image's Ubuntu archive; otherwise the job fails naming it. CI Settings (sparse checkout), Project Sync and `validate-template` run no tool step, so the runner image must provide `python3` (and `git` where they use it) for them. So the runner image either grants `sudo` and `apt-get` (the upstream `ghcr.io/actions/actions-runner` image does) or carries the tools itself. `scripts/ci_tools.sh` is a default protected path (it runs with `sudo`). The template repository's own `runner-image` job tests it on the pinned upstream runner image (in Docker on a hosted runner, in place on a self-hosted one). Python is set up with `actions/setup-python` only on GitHub-hosted runners (template ADR 0044, amendment of 2026-11-10). The project's own tools (compilers, linters, `cargo`) stay in `.github/actions/project-setup/action.yml` (template ADR 0009). For paddock runners, see its [migration note](https://github.com/ntsrigaud/paddock/blob/main/docs/migrating.md#4-tools-in-the-workflow).

An update removes the retired `ci_runs_on` key and prints the `gh variable set CI_RUNS_ON` command that keeps its value.
