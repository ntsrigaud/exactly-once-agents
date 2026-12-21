# 0023: No `review_commands` Entry Runs a Writing Script or an Unchecked Path

**Date**: 2026-10-24
**Status**: Accepted — Amends [0021](./0021-review-commands-name-repository-scripts.md)

## Context

Template ADR 0021 lets a `review_commands` entry name `python3 scripts/<name>.py` and checks, through the adapter's `is_script`, that the path is a regular file of the checkout reached through no symlink. Two gaps remained, found in the reviews of Sprints 16 and 17 and checked against `main` 15350cb:

- Its residual-risk paragraph says a project lists only scripts that read and print, never one that writes, pushes, or merges, but nothing enforced it: an entry naming `scripts/agent_merge.py` would let the Reviewer merge (#330).
- An entry that runs a script directly (`scripts/x.py *`) was judged by the general matcher of template ADR 0016, which does no `is_script` check, so a symlink committed in the pull request could point the configured line at another file (#331). This predates 0.18.0.

## Decision

1. **The list of writing scripts.** `.agents/policy/policy.py` holds one list, `_WRITING_SCRIPTS`, of the template scripts that write to git, GitHub, or files outside a temporary directory: the scripts in the table below. Each script in `scripts/`, `scripts/lib/`, and `components/` (installed as `.github/scripts/`), and the hooks in `.agents/policy/`, was read for it, and a new template script that writes joins the list in the same pull request.
2. **An entry naming one allows nothing.** A `review_commands` entry any of whose words names a listed script never allows a line, in the `python3 scripts/<name>.py` form, the direct form (`scripts/<name>`), or any other: the match is by file name, compared without regard to case (a case-insensitive filesystem runs `Agent_Merge.py` as `agent_merge.py`), so a spelling of the directory (`./scripts/x.py`, `scripts//x.py`, `scripts/../scripts/x.py`, an absolute path) does not escape it, and a word whose last dotted part names a listed `.py` script (`-m scripts.agent_merge`, `scripts/agent_merge`) counts too. When a line a read-only agent runs is otherwise denied and matches such an entry, the denial names the entry and the script. A line the allowlist itself allows keeps its decision: `scripts/sync-claude-skills.sh --check` stays allowed.
3. **A direct entry on a repository path.** When the command word of a line a `review_commands` entry allows (after any assignments) is a path, a word holding `/`, the line is allowed only when the adapter's `is_script` reports that path a regular file of the checkout reached through no symlink, exactly as for the `python3` form (template ADR 0021, Decision item 3). Without `is_script` such a line is never allowed. An absolute path is never a script of the checkout. A command word without `/`, which the shell finds on `PATH`, is judged as before.
4. **Unchanged.** The main session, agents outside `read_only_agents`, and a project without such entries decide as before. An entry naming a program the allowlist judges itself still adds nothing (template ADR 0016).

| Listed script | What it writes |
|---|---|
| `agent_merge.py` | merges a pull request, comments on it, and appends to its decision log |
| `rebase_ticket.py` | rebases a ticket branch in a worktree it adds and removes, and force-pushes it with a lease |
| `agents_clean.py` | removes worktrees and deletes branches |
| `sprint_sync.py` | resets the local sprint branch to its tip on `origin` |
| `sprint_issues.py` | creates issues, links them as sub-issues, and sets their milestone |
| `agent_threads.py` | posts replies to review threads (`reply`) |
| `project_sync.py` | with `--apply`, adds items to the board, sets statuses, links sub-issues, and closes issues and milestones (installed as `.github/scripts/project_sync.py`) |
| `project_board.py` | with `--apply`, changes board fields and views (installed as `.github/scripts/project_board.py`) |
| `install.sh` | writes the template into a repository |
| `sync-claude-skills.sh` | rewrites `.claude/skills/` when run without `--check` |

Not listed, because they only read and print or are not run from a command line: the hooks `gate_on_stop.py`, `adapter_claude.py` (it appends the verdict record when the runtime calls it), and `adapter_agy.py`, `governance_check.py`, `agent_watch.py`, `pr_wait.py` (which keeps its own checks), `pr_checks.py` (it appends to `GITHUB_STEP_SUMMARY` only when the CI runner sets that variable), and `review_delta.py` (its `git fetch` updates only the remote-tracking refs a Reviewer's own `git fetch` updates).

**Residual risk.** The list bounds the template's own scripts. A project's own script that writes is the project's to keep out of `review_commands`, and an entry naming a general interpreter (`python3.12 *`) still runs whatever the line names: a project lists only commands that read and print.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Treat a listed entry as not allowed, with the allowlist's general denial | The reason would not say that the configured entry is what the policy refuses, and the maintainer would look for a shape error. |
| Match the listed scripts by their exact path `scripts/<name>` | `./scripts/x.py`, `scripts//x.py`, and `-m scripts.<name>` would each need a rule of their own; the file name covers them all. |
| Refuse every line that names a listed script anywhere in its words | Would refuse `ruff check scripts/agent_merge.py` under an entry `ruff check *`, a line that only reads the file. |
| Check a direct entry's path in `policy.py` | The policy stays free of I/O (template ADR 0004); `is_script` already exists for the `python3` form. |

## Consequences

**Positive**:
- A project cannot give its Reviewer a merge, a push, or a branch deletion through `review_commands`, and the denial says which entry to remove.
- A symlink in the pull request cannot point a direct entry at a file outside the checkout.

**Negative / Trade-offs**:
- A direct entry on a repository path is denied under an adapter that does not pass `is_script` (the Antigravity adapter today), as the `python3` form already was.
- An entry that names a listed file name for another purpose is refused too, as is a bare word such as `agent_merge` in `pytest -k agent_merge *`.
- A direct entry whose path is a symlink (`node_modules/.bin/eslint *`, `.venv/bin/python -m pytest *`) or absolute (`/opt/tools/bin/lint *`) is refused. A project lists the tool by its `PATH` form instead (`npx eslint *`, `python3 -m pytest *`, `pytest *`), which is judged as before, or a real file of the checkout.

## Validation

`.agents/policy/tests/test_policy.py`: `ReviewerWritingScriptEntryTest` denies each listed script in both forms and in each spelling for the reviewer, with the entry in the reason, checks that neither matcher allows a listed entry, keeps `scripts/sync-claude-skills.sh --check` and a read-only script in both forms allowed, and keeps the main session and other agents unchanged. `ReviewerDirectScriptEntryTest` allows a direct entry on a regular file, denies it on a symlink, a directory, or a missing file, and without `is_script`, checks the command word is the path asked, and leaves a program found on `PATH` unchecked. `.agents/policy/tests/test_adapters.py` (`ReviewScriptCheckTest`) runs the hook on a real checkout with direct entries on a regular file, a symlinked file, a link out of the checkout, a directory, a missing file, a symlinked `scripts/`, and a directory without `.git`.
