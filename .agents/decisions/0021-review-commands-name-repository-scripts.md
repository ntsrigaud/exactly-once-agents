# 0021: A `review_commands` Entry May Name a Repository Script

**Date**: 2026-10-24
**Status**: Accepted — Amends [0016](./0016-read-only-allowlist.md)
**Amended by**: [0023](./0023-review-commands-never-run-writing-scripts.md)
**Amended**: 2026-12-24 (issues #1600 and #1205): every adapter passes `is_script`: Claude Code, Grok Build, Antigravity, and Neo (the amendment below).

## Context

Template ADR 0016 (amendment of 2026-10-21, #231) lets a project give the agents in `read_only_agents` its own commands through `.agents/config.json → "review_commands"`. An entry whose command word the allowlist judges itself adds nothing, and `python3` is one of those commands: the allowlist runs a `python3` script only from a temporary directory. So `"python3 scripts/governance_check.py"` added nothing, and with that entry configured the line was still denied.

Neo (ntsrigaud/Neo, template 0.17.0, Sprint 27, PR ntsrigaud/Neo#920) found this when its reviewers could not run the project's own read-only checks, such as a governance check or a wrapper that prints lint errors, and reported them as "not run" (#298). The project names the program in a protected file the maintainer controls; what the policy must keep is that the line runs that program and nothing else.

A path in the line is resolved in the checkout the reviewer runs in, which is the pull request under review. A symlink committed as `scripts/x.py`, or a `scripts` directory that is itself a symlink, would make the same configured line run a file elsewhere on the reviewer's machine. The policy itself does no I/O (template ADR 0004): the adapter supplies `is_directory` and `read_file`, and neither can tell a symlink from the file it points to, because both follow links.

## Decision

1. **The form.** A `review_commands` entry may name `python3 scripts/<name>.py`, exactly or followed by `*`. A line is allowed for an agent in `read_only_agents` when it is the entry's words exactly or, for an entry ending in `*`, the entry's words followed by literal arguments. The line and the entry pass the shape checks of every entry (template ADR 0016): no redirection, pipe, chain, substitution, expansion, comment, or line break, and no unquoted glob or brace in the line.
2. **What the path may be.** `python3` and the path are unquoted literal words, and nothing comes between them: no option to python3 (`-c`, `-m`, `-I`, `-u`, `-X`, ...), no assignment or wrapper before it (`PYTHONPATH=...`, `env`, `timeout`), no other interpreter path (`/usr/bin/python3`). The path is one file name ending in `.py` directly under `scripts/`: `scripts/../x.py`, `./scripts/x.py`, an absolute path, and `scripts/sub/x.py` name nothing. `scripts/pr_wait.py` keeps its own checks (#299), so an entry cannot widen the wait.
3. **The file, checked when the line is judged.** The adapter supplies a new callback, `is_script(path)`, which `policy.evaluate` takes as it takes `read_file`. It is True when the command's working directory is a checkout (it holds `.git`) and the path, relative to it, is a regular file reached through no symlink: neither the file nor any directory between the checkout and it is a symlink (`os.lstat`). The Claude Code adapter passes it, resolved against the hook's `cwd`. An adapter that does not pass it (the Antigravity adapter today) and every direct caller get the old decision: the form is never allowed. The predicate runs only for a line that matches an entry.
4. **Tracked files are not checked.** Whether the file is tracked by git cannot be checked without running git from the hook in the checkout under review. The check is a regular, non-symlink file under the checkout's `scripts/` instead. A file the pull request adds is tracked anyway; an untracked file there could only be written by someone with write access to the reviewer's worktree, and a read-only agent writes only below the temporary directories, through no `.git` component (template ADR 0016).
5. **Cost.** A line whose first two words are not `python3 scripts/...` returns before any lexing, as `_check_wait` does, so no other command a reviewer runs costs more.

**Residual risk.** The reviewer runs code from the pull request under review, as it already does for the configured gates and `python3 -m unittest`: a pull request that changes a listed script changes what the reviewer runs. A project lists only scripts that read and print, never one that writes, pushes, or merges (`scripts/agent_merge.py`, `scripts/rebase_ticket.py`), and a reviewer reads the diff of a listed script before running it on a head that changes it.

## Alternatives Considered

| Alternative | Reason Not Chosen |
|---|---|
| Let an entry name any `python3` line (`"python3 *"`, `"python3 tools/x.py"`) | Reopens `python3 -c` and a script outside the checkout, which template ADR 0016 denies; the entry would no longer bound what runs. |
| A separate config key listing repository scripts | A second list with the same shape checks as `review_commands`; the existing key already holds the project's reviewer commands. |
| Check the symlink with the existing `read_file` or `is_directory` callbacks | Both follow symlinks, so a link to a file elsewhere passes. |
| Run `git ls-files` from the hook to check that the file is tracked | Runs git with the configuration of the checkout under review on every matching line; the regular-file check under `scripts/` bounds the path without it. |
| Do the file check inside `policy.py` | The policy stays free of I/O and of the hook's working directory (template ADR 0004); the adapter knows both. |

## Consequences

**Positive**:
- A project's reviewers run its own read-only checks (`python3 scripts/governance_check.py`) as exact configured lines, and report them instead of "not run".
- A link in the pull request cannot point a configured line at a file outside the checkout.
- A project without such entries, the main session, and every other agent decide as before.

**Negative / Trade-offs**:
- The reviewer runs the script the pull request contains; the policy bounds which file runs, not what it does.
- Only the Claude Code adapter passes `is_script`, so the form is denied under Antigravity until its adapter passes one.
- A script in a subdirectory of `scripts/`, or a module run with `-m`, cannot be listed this way.

## Validation

`.agents/policy/tests/test_policy.py` (`ReviewerRepositoryScriptTest`) allows an exact entry and a `*` prefix entry for the reviewer, denies each variant in Decision items 1 and 2, a symlink, and a missing file, denies the form without `is_script`, keeps a project without script entries and the main session as before, and checks that another line is not lexed for the form. `.agents/policy/tests/test_adapters.py` (`ReviewScriptCheckTest`) checks the adapter's predicate on a regular file, a symlinked file, a symlinked `scripts/` directory, a missing file, and a directory without `.git`. The policy's 100 KB brace timing test still passes.

## Amendment: Every Adapter Passes `is_script` (2026-12-24, issues #1600 and #1205)

**Context.** Decision item 3 and the second trade-off say only the Claude Code adapter passes `is_script`, so the form was denied under every other runtime. The Grok Build adapter has passed it since #1162. Under Antigravity, bound Reviewers were denied the configured `python3 scripts/rule_repeats.py` and `python3 scripts/pr_checks.py --local ...` lines in Sprint 91 (#1600), and Neo passed no predicate either (#1205).

**Decision.**

1. Every adapter passes `is_script`: Claude Code, Grok Build, Antigravity, and Neo. The predicate keeps one home, `script_predicate` in `.agents/policy/adapter_claude.py`; each other adapter imports it and resolves it against the directory the command runs in (Grok Build: the payload's `cwd`; Antigravity: the command's `Cwd`; Neo: the command's `cwd` below the workspace; each falls back to the workspace). An adapter whose import of it fails passes `None` and gets the old decision: the form is never allowed.
2. Under Neo the predicate changes no decision yet: Neo's payload names no agent, so every call is judged as the main session's and no line is judged for an agent in `read_only_agents`. It takes effect once the payload names the agent.
3. Decision item 3's sentence "An adapter that does not pass it (the Antigravity adapter today)" and the trade-off "Only the Claude Code adapter passes `is_script`" no longer hold; the form is denied only to a direct caller of `policy.evaluate` that passes no predicate.

**Validation.** `.agents/policy/tests/test_adapter_agy.py` (`AgyReviewScriptTest`) lets a bound Antigravity Reviewer run both scripts, checks that the predicate passed is the Claude adapter's, and that an import failure denies as before; `.agents/policy/tests/test_adapter_neo.py` (`NeoReviewScriptTest`) checks the same pass-through and fallback for Neo.
