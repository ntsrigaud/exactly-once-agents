## 10. Update Mode

To update the template infrastructure or configuration after initial setup, run the installer from a template checkout at the version to install, with `--target` naming the project:
```bash
/path/to/template/scripts/install.sh --target /path/to/project --update
```
The project's own copy of `scripts/install.sh` cannot update it (the template's `scripts/install_migrations.json` is not installed): run with `--update`, it stops before writing anything and prints the command above (#347). This updates skills, hooks, and guidelines to the latest template version, re-runs configuration prompts (defaulting to existing values), and updates `.agents/config.json` without overwriting committed documentation files.

Before it writes anything, the update prints a report (#295). Read it with the user:
- **New settings**: each config key added since the installed `template_version` that the config lacks, with its default, what that default does, and its template ADR. The update asks for each value; `--non-interactive` writes the defaults and prints them. Check that each default suits the project (for example `sprint_changelog_pr`, `project_sync_schedule`).
- **Locally edited template files**: each file whose SHA-256 differs from `.agents/template-manifest.json` (written by every install and update) and from the new version. The update stops with no files changed. Carry the project's change over (or upstream it to the template), then rerun with `--force`, which keeps each project copy in `.agents/update-backup/<old-version>/<path>` and lists it at the end; merge what is still needed back and delete the backup. A project installed before the manifest existed gets a warning that local edits could not be checked; compare its template files with `git diff` after that first update.
- **Manual steps** the configuration implies, with the command to run (for example, with `"rulesets": "unavailable"` and project sync, `gh variable set PROJECT_SYNC_ENVIRONMENT --body none` if the variable is not set yet; Step 5b).
- **Project test modules** that import or patch a template test by name: check them after the update (Step 5d).
- **The model map and unit tiers** (`model_routing`, #1357): with routing on and no `models` in the project's `model_routing`, the template's map and the command that adds it to `.agents/config.json`; and each unit whose tier is still an earlier template default (`integrate` or `rereview` at `balanced`), with the tier the template now ships, printed at the end of the update and by `--dry-run`. The update writes neither: put the project's own model ids in the map before adding it, and decide each tier.

`<template>/scripts/install.sh --target <project> --update --dry-run` prints the same report and writes nothing. It also prints the `protected_paths` outcome the update would write (#344): required entries it adds, new default entries it adds to a default list, or the notice that it kept the project's list; check that outcome with the user.
