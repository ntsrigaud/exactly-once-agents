#!/usr/bin/env python3
"""Remove the leftovers of finished agent work: worktrees and branches with no unique work.

Lists the agent worktrees (every worktree under `.claude/worktrees/` of the main checkout, and
any worktree on a sprint ticket branch, `ticket_kind` "sprint" of `scripts/lib/branches.py`;
a patch sprint's `<type>/<slug>` branch is known only by its issue, so it is not one here) and
the agent branches (local ticket branches, the
`worktree-agent-*` branches the runtime makes for agent worktrees, the branch of any
worktree under `.claude/worktrees/`, and the local `docs/sprint-<N>-changelog` and
`chore/release-<version>` branches, #953, deleted only once merged, pushed or not, #1032
item 4), and says for each one whether it would be removed or is kept, and why. Work counts
as merged when its tip is reachable from its base: the ticket's
sprint branch or `dev`, local or remote-tracking (other work is checked against every sprint
branch and `dev`). A tip on the base's own first-parent history was never merged in: that work
has no commits past its base, is reported so, and is removed too, except a worktree whose
directory was created or changed less than an hour ago (`NEW_WORKTREE_SECONDS`): it may belong
to a running agent that has not committed or locked it yet, so it and its branch are kept. A
ticket branch whose remote was deleted after its PR merged also counts as merged when
`gh pr list --head <branch> --state merged` finds a merged PR whose head contains the local tip.
When that `gh` call fails, and nothing else shows the work merged, the branch is kept as
"unjudged (gh failed)": no run deletes work it could not judge.

Before it runs git in a linked worktree (`git status`, `ls-files`, `rev-parse`) and again
before `git worktree remove`, it runs the integrity check on that worktree
(`.agents/policy/integrity.py`, check_worktree; template ADR 0070, decision 3; #1748): a
`.git` file, entry link, hook or config git there would use that the check reports keeps the
worktree for the maintainer, its line naming the finding, and the others are still cleaned. A
copy of this script without that check keeps every worktree it would run git in.

A fix round that made its own branch leaves one no name rule finds once its worktree is gone
(#747). Two more kinds of branch are therefore listed as "fix-round leftover"s: a branch whose
upstream is another ticket branch (`ticket-46.6-nits` tracking `origin/fix/ticket-46.6-x`), and
a branch that a SubagentStop record (`.agents/state/agent_records.jsonl` in the main checkout,
#584) names for a worktree other than the main checkout. Long-lived and `proto/` branches never
are. Such a branch is removed only when every commit of its tip is on a remote-tracking ref and
its tip is in a base or in the final head of a merged PR of the ticket branch it tracks (one
`gh pr list --head <ticket> --state all` call); otherwise it is kept and its line says why (a
commit on no remote ref, an open PR, no merged PR holding it). A failed `gh` call keeps it as
"unjudged (gh failed)". It is deleted with `git update-ref -d` and the tip that was checked,
since `git branch -d` refuses it once its upstream is gone.

Commits that were rewritten (reworded and replayed with `cherry-pick`) before the merge leave
old commits that are not ancestors of the base. Such work counts as merged by exact content:
it has at least one commit past its merge base with a base, none of them a merge commit, and
for every path it changes from the merge base to its tip (`git diff --name-status --no-renames`,
from the top level, without external diff, textconv, or relative paths), the tip's state of
that path (blob id and mode, or absence for a deleted path) is the path's state in the base's
tip or in some commit of the base past the merge base. A later base commit may edit the file
again: the replayed state is still in the base's history. It is reported as "merged as rewritten
commits into <base>". Only the tip's content is compared: the intermediate states of the
branch's own commits are history, not content, and are not kept. Patch ids are not used for
this test of a merge: they ignore line numbers (the same edit to another copy of a repeated
block matches), `git cherry`'s also ignore whitespace and skip merge commits, and a squashed
replay has no matching commit. At most `MAX_BASE_COMMITS` commits of the base past the merge
base are examined; past that, the work is kept and the reason says so. A merge commit past the
merge base (the reason is named), no change from the merge base, a path with no match, or any
git error keeps the work. The same
checks apply as for any work: a dirty, locked, or current worktree is kept. When the base
applied the work and later reverted it, the work counts as merged: its content stays in the
base's history, as with `git branch -d` after a merge and a revert.

Work that is not merged is judged by its owner and its unique work (#953, #1022), since a
Reviewer's worktree detached at a PR head, a superseded head, or a ticket rebased onto a sprint
branch where another PR edited the same file never becomes an ancestor of a base or matches its
blobs. An ended agent's clean worktree that holds no unique work is removed with its branches:
its agent has ended when a final SubagentStop record names its agent id, the Lead's Sessions
table records it as `handed back` or `stopped`, or no running session holds it (unlocked, no
process inside it, unchanged for an hour), and it holds no unique work when its head is on a
fetched `refs/pull/*` head or on a remote-tracking ref whose branch the remote still has at a
tip that contains it (a ref whose remote branch is gone or moved off the head, which
`git fetch --prune` drops, does not count), or every commit past its merge base with a base
has the verbatim patch id of a commit of that base and replaying it onto that commit changes
nothing (#1032). A `lead_stop` record is that
evidence too when it is the last session or lead_stop record for that agent id, so a start
written after it means the session resumed (#1037). In detail: a process inside the
worktree (`session_guard.lingering_processes`) means a session may still hold it, whatever the
records say; a final SubagentStop record is the last session record for that agent id, a stop
with the outcome `stopped`; unchanged means its directory, and the index, HEAD, and HEAD reflog
of its administrative directory, changed more than `NEW_WORKTREE_SECONDS` ago; without `/proc`
and without a record or a Sessions row, whether it ended cannot be told. When the records file
exists but cannot be read, each line the idle heuristic decides says so (#1032 item 5). A
remote-tracking ref
holds a head only while its remote still has that branch with a tip that contains the head
(one `git ls-remote --heads <remote>` per remote and run, no fetch): a ref whose branch is gone
from the remote is dropped by the next `git fetch --prune`, so a head only it holds is unique
work, and a remote that cannot be read leaves the work unjudged (#1032 item 2). Patch ids are
used here
despite the objection above, because the question is another one: not whether a branch merged,
but whether a commit of an agent that will add nothing more exists only here. They are verbatim
(`git patch-id --verbatim` over `git log -p` with the diff options of
`scripts/lib/patch_identity.py`), so whitespace counts and `git cherry`'s weakness does not
apply; a merge commit past the merge base, a commit without a diff, a base with more than
`MAX_PATCH_COMMITS` commits to compare, and any git error leave the work unjudged, and a
squashed replay matches nothing, so it is kept. A patch id ignores line numbers, so the same
edit with the same three context lines at another copy of a repeated block matches too: a
commit counts as held only when replaying it onto a base commit with its patch id changes
nothing (`git merge-tree --write-tree` with the commit's parent as the merge base gives that
base commit's tree), and otherwise it is unique work (#1032 item 1).
A local branch that no kept worktree holds is judged the same way, and one with no unique work
is deleted with `git update-ref -d` and its checked tip. Work an agent may still hold (a
process inside it, or a change within the hour) is kept and judged on a later run.

A dry run by default: nothing changes. --apply first runs `git worktree prune`, which clears the
entries whose directory is missing (git never prunes a locked entry), then removes what the dry
run lists, with `git worktree remove` (never --force) and `git branch -d`. Right before each
removal it lists the worktrees again and refuses, naming the worktree and failing the run, when
the worktree's HEAD or branch changed since the plan: a commit made on a detached head in that
window would be on no other ref (#1032 item 3). `git branch -d` refuses a branch git
does not see as merged; such a refusal is reported and the branch kept. The exceptions are the
branches this script verified against a base other than HEAD (merged into a base, without
commits past it, rewritten commits, a fix-round leftover, or no unique work): `git branch -d`,
which checks only HEAD and the upstream, could refuse them, so `git update-ref -d
refs/heads/<branch> <tip>` deletes them, with the tip that was checked: git refuses if the
branch moved since the check. Its worktree is removed first, and a branch still checked out in a
worktree is not deleted. When an agent's worktree is removed, that agent's turn-budget markers
go with it, its turn warnings and its ignored-output notices (#1251): each regular file or
symlink `<agent_id>-<number>` in the directory the hook names (`turn_budget.state_dir`:
`.agents/state/turn_budget` of the main checkout, or `TURN_BUDGET_STATE_DIR` resolved when
that is set; none without the hook module), the number a warning turn or, from
`turn_budget.NOTICE_BASE` up, a notice. Another agent's markers, and a name that is not one of
that agent's markers, stay (#1037, #1156). The runtime
removes an unchanged worktree itself, so the markers of an agent with no worktree also go when
its last session record is a final stop or its last record a lead_stop; every other agent's
stay, named with why, and a dry run only lists them.
`git worktree remove` checks only that the worktree is unlocked and has no local changes, not
that its commits are merged (this script checks that first). It also deletes the worktree's
gitignored files, such as a research report in `docs/research/` or the task state in
`docs/tasks/<slug>.md` (#581). So a worktree is kept while it holds a gitignored file
(`git ls-files --others --ignored --exclude-standard`) that the main checkout lacks or holds
with other content, and its line names them (the first `MAX_NAMED_FILES`): copy out what you
need, delete the rest, and run the script again. Build and cache noise is never output and is
left out: a directory named in `IGNORED_NOISE_DIRS` (`__pycache__`, `.pytest_cache`,
`.mypy_cache`, `.ruff_cache`, `.venv`, `node_modules`) and a file ending in `.pyc` or `.pyo`.

It never touches remote branches (only --remote --delete deletes some, below), the current
checkout or its branch, `main`, or `dev`. A local
`feat/sprint-*` branch that is merged into `integration_branch` (`.agents/config.json`, default
`dev`) and gone from `origin` is deleted with `git branch -d` when it is not the current branch.
A locked or dirty worktree (uncommitted or untracked files, or gitignored output), or work with
unique commits is kept; a worktree kept only for gitignored output while its work is already
merged, or while its agent has ended, is a `--check` leftover until the files are deleted or
copied out.

A lock is the runtime's sign that an agent still runs, but a finished agent's worktree can stay
locked (#444, template ADR 0040). A locked worktree is still kept, never unlocked here, and its
line says "stale lock" when its work is merged (not merely without commits past its base, as a
new agent's is), when a final SubagentStop record names its agent id, when the process its lock
reason names (`(pid N start S)`, as Claude Code writes it) no longer runs, or when the Lead's
Sessions table records its agent as handed back or stopped:
a `## Sessions` table in a `docs/tasks/*.md` file of the main checkout, with `Agent id`,
`Worktree`, and `State` (or `Status`) columns, and one warning for a table with neither, whose row names the worktree's directory (`agent-<id>`) by its
agent id or its path. Columns are found by their header name, not their position, so the table
reads with or without the `Model` column after `Role` (#718), and other columns are ignored.
Nothing here unlocks: once its agent is confirmed stopped, the Lead runs
`git worktree unlock <path>` with the path the line names, and runs this script again
(template ADR 0040; the evidence to check is `agent-delivery` Section 9, Locks).

The runtime names an agent worktree's branch after its directory: `<agent dir>/agent-<id>` starts
on `worktree-agent-<id>`, and an Implementer then switches to its ticket branch, so the
`worktree-agent-<id>` branch is checked out nowhere and has no commits past its base. Such a
branch is kept while its worktree is: when that worktree is kept (locked, dirty, unmerged, new,
or the current checkout), when its directory still exists without being listed, or when
removing it failed. So --apply is safe to run while other agents work (#423).

An agent directory under `.claude/worktrees/` (`agent-*`) that `git worktree list` does not name
is never deleted: every run names it for the Lead to inspect and delete by hand.

--check is the gate the sprint preflight runs (`scripts/sprint_preflight.py`, #744): it changes
nothing (no ref, worktree entry, or file; `git status` runs without optional locks) and prints
one `Leftover:` line for each item that keeps the repository from being clean, with the command
that clears it: work --apply would remove, a prunable entry (both cleared by
`python3 scripts/agents_clean.py --apply`), stale ephemeral documentation (unarchived PR drafts
under `docs/drafts/prs/` and review verdict files under `docs/tasks/`, cleared by
`python3 scripts/agents_clean.py --apply`), a stale lock (the Lead runs
`git worktree unlock <path>` once the line's evidence shows the agent stopped: a final SubagentStop record for its agent id in
`.agents/state/agent_records.jsonl`, or `stopped` in the Sessions table after a `TaskStop`;
nothing here unlocks, template ADR 0040), an unjudged branch (run again once `gh` works), and an
unregistered agent directory. `--check` fails closed: an ended agent's worktree with changes or
unique commits, anything it cannot judge, and any agent worktree or branch that no running agent
holds and that predates the current sprint branch is a leftover, named with its age, its
evidence, and the command that clears it. The current sprint branch is the highest-numbered
local or remote-tracking `feat/sprint-<N>-*` branch, cut when its oldest reflog entry was
written; a worktree's age is that of its administrative `commondir` file, a branch's that of
its oldest reflog entry, else of its tip commit. A running agent's worktree (locked and not
stale, with a process inside, or changed within the hour) is no leftover, except a locked one
that predates the current sprint branch: a lock alone does not show that its agent still runs.
The main checkout itself is a leftover when it is on a detached HEAD or on a sprint ticket branch
while a local `feat/sprint-*` branch exists (#1136, #1125): the Lead stays on the sprint branch,
which the next dispatch starts from, so the line names `git -C <main checkout> switch <sprint>`,
the ticket's own sprint branch when there is one, else the highest-numbered local one. That
holds only where a Lead delegates tickets (#1269): `delivery_mode` `delegated` or `prototype` in
the main checkout's `.agents/config.json`. In `supervised` mode, the default, the maintainer
works on ticket branches there, so a config without the key, with another value, or that is
missing or cannot be read is no such leftover.

The role launcher's worktrees (`scripts/agent_launch.py`, `<main checkout>/.agents/worktrees/<id>`,
detached at the PR base) are judged by their launch (#937 item 4): the launch record in
`<git common dir>/agents/launches.jsonl` that names the worktree, and the launch's
`agents/launches/<id>/status.json`. A launch whose state is "done" or "failed", or "running"
while its supervisor (the recorded pid and start time, read in `/proc`, or without it through
ps, by the policy's shared reader `process_liveness.py`, #1217) no longer runs, has
ended once its role (`role_pid` with `role_start`, in a process group of its own, so it outlives
a dead supervisor) no longer runs and no process runs inside the worktree
(`session_guard.lingering_processes`), as the launcher's `stop` checks: its worktree is then
judged as any other, with the same checks for local changes and gitignored output, and removed
by --apply (`git worktree remove`, never --force) when its head is merged into a sprint branch
or `dev`, or holds no unique work; kept with local changes, gitignored output, or unique
commits, it is a leftover. A launch that still runs keeps its worktree and is no leftover, nor is
a worktree without a record whose directory is younger than `NEW_WORKTREE_SECONDS` (the
launcher may still be starting it). A worktree that cannot be judged (no launch record,
another worktree on the record, no readable status, an unknown state, a running state without the supervisor's start
time, or no answer on whether the supervisor, the role, or a process inside it runs) is kept, its line names the reason, and --check counts it as a
leftover: inspect it and run `git worktree remove <path>` once its launch has ended.

--remote lists the merged ticket heads on origin (#786): every sprint ticket branch and
`docs/sprint-<N>-changelog` branch (#1194) that `git ls-remote --heads origin` shows (no fetch)
whose tip is the head of a merged PR and that no open PR uses (one
`gh pr list --head <branch> --state all` call each), with one leased delete command per head,
`git push --force-with-lease=refs/heads/<head>:<tip> origin --delete <head>`, and each other
head with why it is kept; who runs those commands: `agent-delivery` Section 9, Remote ticket heads
(#1509). It deletes nothing. Each command deletes its head only while origin
still has it at the tip judged here, and on its own, so a head deleted another way or moved
since blocks no other (#1317). A head `gh` cannot judge is named "unjudged (gh failed)" and
left out of the commands.

--remote --delete runs the same judgement, then deletes each listed head on origin with its
leased command, one push per head, so one failure never blocks the others (#1317). A head
origin no longer has counts as already gone; a head that moved off its judged tip is refused
by the lease (`stale info`) and kept with the reason, as is a head whose push fails otherwise;
after a refused or failed push, origin is read again (`git ls-remote`, no fetch) to tell which.
Each head gets a line, and a summary counts the deleted, already gone, and kept heads. A head
`gh` cannot judge leaves the listing incomplete, so then no head is deleted and it exits 1. It
is a remote ref delete (AGENTS.md Section 5, template ADR 0072): the policy asks the
main session, the prompt being the maintainer's approval for that batch, and denies every
subagent.

--remote --sprint <sprint issue> keeps one sprint's heads only (#1092), for the Integrator's
`### Final cleanup` list in the sprint PR body: the sprint branch is the one the issue's
`**Sprint branch**:` line names (`gh issue view <n> --json body`), a head belongs to it when one
of its PRs has that base, and a head is listed only when the PR merged into it has the head's
tip as its head; each line names that PR and its merge commit. Heads of other sprints are left
out, except the sprint's own changelog head, which is named as kept when no PR into the sprint
branch merged it; `main`, `dev`, `proto/*`, sprint, release and hotfix branches are never
listed. An issue that cannot be read or names no sprint branch (a patch sprint) exits 1.

The sprint cleanup library (#1494, `clean_merged_sprint`, called by a CI job, not a command
line of this script) cleans what a merged sprint PR merged: each head of a PR merged into its
sprint branch (tickets, the lettered heads of split tickets, the changelog head) and the sprint
branch at the sprint PR's head SHA. A ref is deleted, with one leased push, only when its name
matches a ticket, changelog or sprint pattern of `scripts/lib/branches.py` (never `main`,
`dev`, `proto/*`, release, hotfix or back-merge branches), its PR merged, origin's tip still
equals that PR's head, and no open PR uses it as head or base. Its record lists each deleted
ref with its SHA and restore command, each kept ref with its reason, and each failed delete
with its leased hand command; a ref already gone counts as done, a failed delete or read fails
the run, and the reads are injected (`GitHubReads` live), so tests need no network.

--ci is the job of `.github/workflows/sprint-cleanup.yml` (#1494), never an agent's command:
it reads the GitHub event (GITHUB_EVENT_NAME, GITHUB_EVENT_PATH) and acts only under
`remote_cleanup: ci`. A sprint PR (a `feat/sprint-<N>-*` head of this repository) merged into
`dev` or `proto/*` is cleaned with the library; every other event deletes nothing and logs why.
A dispatch sweeps every closed sprint with a branch left on origin, deleting only with its
`delete` input true, and the schedule only lists. Each record goes to the job summary and, for
a run that deleted, to one comment by the workflow's account on the sprint issue the sprint PR
closes (a closed number that cannot be read as an issue is skipped with a warning); a failed
delete prints an `::error::` line with its leased hand command and fails the job. Under
`remote_cleanup: ci`, --remote and --apply's line for a sprint branch still on origin say CI
deletes the branches when the sprint PR merges and name the sweep and the hand commands only
as fallbacks.

Exit codes: 0 dry run done, everything listed removed, --check found no leftover, --remote
judged every head, --remote --delete deleted every listed head or found it already gone, or
--ci deleted or proved every ref it chose; 1 git failed, a removal was refused, --check found a
leftover, --remote could not judge a head, --remote --delete kept a listed head, or --ci could
not delete or prove a ref or read its event; 2 usage error.

Usage: scripts/agents_clean.py [--apply | --check | --remote [--sprint <issue>] [--delete] |
                                --ci]
"""
import argparse
import filecmp
import functools
import importlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.branches import (BACK_MERGE_BRANCH, CHANGELOG_BRANCH, HOTFIX_BRANCH,  # noqa: E402
                          LONG_LIVED, PROTOTYPE_BRANCH, SPRINT_BRANCH, SPRINT_ID,
                          sprint_prefix, ticket_kind)
from lib.closing import read as closing_refs  # noqa: E402
from lib.patch_identity import DIFF_OPTIONS, GIT_OPTIONS, GitError, run_git  # noqa: E402

# The branch the runtime makes for an agent's worktree under .claude/worktrees/.
AGENT_BRANCH = re.compile(r"^worktree-agent-")
# The release issue's version-bump branch (`scripts/sprint_issues.py`): with the Integrator's
# `docs/sprint-<N>-changelog` branch, deleted like a ticket branch once merged (#953).
RELEASE_BRANCH = re.compile(r"^chore/release-v?\d+\.\d+\.\d+$")
AGENT_WORKTREES = os.path.join(".claude", "worktrees")
# A worktree with no commits past its base whose directory is younger than this, in seconds, may
# belong to an agent that is still running and has not locked it: it is kept.
NEW_WORKTREE_SECONDS = 3600
# The most commits of a base past a merge base examined for rewritten work; past it, it is kept.
MAX_BASE_COMMITS = 500
NO_COMMITS = "no commits past"
MERGED_INTO = "merged into"
# The Lead's registry of the sessions it started (agent-task-state, template ADR 0040).
TASK_FILES = os.path.join("docs", "tasks")
SESSIONS_HEADING = re.compile(r"^#+\s+Sessions\s*$", re.IGNORECASE)
FINISHED_STATES = ("handed back", "stopped")
# The Sessions column that holds a session's state, by the start of its header name.
STATE_COLUMNS = ("state", "status")
REWRITTEN = "merged as rewritten commits into"
# The reason of work an ended agent left that is on a remote ref or patch-equivalent to a base.
NO_UNIQUE = "no unique work"
# The most commits of a base past a merge base whose patch ids are compared; past it, the work
# cannot be judged against that base.
MAX_PATCH_COMMITS = 2000
# The most unique commits a kept item's line names; the rest are counted.
MAX_NAMED_COMMITS = 5
# Seconds one `git merge-tree` replay check may take before its item stays unjudged.
MERGE_TREE_TIMEOUT = 60
UNJUDGED = "unjudged (gh failed)"
# A branch a fix round left: it tracks another ticket branch, or a stop record names it (#747).
FIX_ROUND = "fix-round leftover"
# The agent records of the main checkout (`.agents/policy/session_records.py`, #584), and the
# variable that names another file, as there.
RECORDS_FILE = os.path.join(".agents", "state", "agent_records.jsonl")
RECORDS_ENV = "AGENT_RECORDS_FILE"
CONFIG_FILE = os.path.join(".agents", "config.json")
# Under `remote_cleanup: ci` (#1494) the sprint cleanup workflow deletes what a sprint merged
# when the maintainer merges the sprint PR; the sweep and the hand commands are fallbacks only.
CI_DELETES = ("deleted by CI when the maintainer merges the sprint PR (remote_cleanup is ci: "
              "`.github/workflows/sprint-cleanup.yml`, one leased delete each, recorded on the "
              "sprint issue)")
CI_SWEEP = "`gh workflow run sprint-cleanup.yml -f delete=true`"
# The `delivery_mode` values in which a Lead delegates tickets: `preflight.DELIVERY_MODES` of
# the policy, which a copy of this script cannot import (#1070); a test compares the two.
DELIVERY_MODES = ("delegated", "prototype")
# The role launcher's worktrees and launch state (`scripts/agent_launch.py`, #937 item 4): the
# worktree directory under the main checkout, and the record and state under the git common dir.
LAUNCHER_WORKTREES = os.path.join(".agents", "worktrees")
LAUNCH_RECORDS = os.path.join("agents", "launches.jsonl")
LAUNCH_STATE = os.path.join("agents", "launches")
LAUNCH_ID = re.compile(r"[0-9a-f]{16}")
LAUNCH_ENDED = ("done", "failed")
PROC = "/proc"
# The session a runtime names in its lock reason: `claude agent agent-<id> (pid N start S)`.
LOCK_OWNER = re.compile(r"\(pid (\d+) start (\d+)\)")
POLICY_DIR = ".agents/policy"  # the process guard, session_guard.py
# Ephemeral documentation directories and patterns cleaned before sprint dispatch (#868).
DRAFTS_PRS_DIR = os.path.join("docs", "drafts", "prs")
TASK_VERDICT_GLOB = "*-verdict*.txt"
# The command that clears a leftover --apply removes, as each --check line names it.
APPLY = "python3 scripts/agents_clean.py --apply"
IGNORED_MERGED_LEFTOVER = ("delete the gitignored files this line names (or copy them out), "
                           f"then `{APPLY}`")
RETRY_GH = "run this check again once `gh` works"
DIRECTORY_REASON = ("not a registered worktree (`git worktree list` does not name it); inspect "
                    "it and delete it by hand: this script never deletes it")
# Gitignored build and cache noise, never an agent's output: a directory with one of these
# names, or a file with one of these suffixes, does not keep a worktree (#581).
IGNORED_NOISE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
                                ".venv", "node_modules"})
IGNORED_NOISE_SUFFIXES = (".pyc", ".pyo")
# The most ignored files a kept worktree's line names; the rest are counted.
MAX_NAMED_FILES = 10


class CleanError(Exception):
    """git could not be read."""


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True,
                            errors="surrogateescape", check=False)
    if result.returncode != 0:
        raise CleanError(f"`git {' '.join(args)}` failed: {result.stderr.strip()}")
    return result.stdout


def try_git(*args):
    """Run a git command that may be refused; return (succeeded, its message)."""
    result = subprocess.run(["git", *args], capture_output=True, text=True,
                            errors="surrogateescape", check=False)
    return result.returncode == 0, (result.stderr or result.stdout).strip()


def worktrees():
    """Parse `git worktree list --porcelain`; the first entry is the main checkout."""
    entries, entry = [], {}
    for line in git("worktree", "list", "--porcelain").splitlines() + [""]:
        if not line:
            if entry:
                entries.append(entry)
            entry = {}
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            entry["path"] = os.path.realpath(value)
        elif key == "HEAD":
            entry["head"] = value
        elif key == "branch":
            entry["branch"] = value.removeprefix("refs/heads/")
        elif key == "locked":
            entry["locked"], entry["lock_reason"] = True, value
        elif key in ("prunable", "bare", "detached"):
            entry[key] = True
    return entries


def read_config(main_path):
    """The main checkout's config as a dict; {} when it is missing, unreadable, or no object."""
    path = os.path.join(main_path, CONFIG_FILE)
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    return config if isinstance(config, dict) else {}


def integration_branch(main_path):
    """The branch local sprint branches must be merged into before deletion (#825)."""
    value = read_config(main_path).get("integration_branch")
    return value if isinstance(value, str) and value.strip() else "dev"


def delegating(main_path):
    """Whether a Lead delegates tickets from the main checkout (#1269): its `delivery_mode` is
    one of DELIVERY_MODES. `supervised`, the default, is every other config, a missing or
    unreadable one included."""
    return read_config(main_path).get("delivery_mode") in DELIVERY_MODES


def origin_has(branch):
    """Whether `origin` has a branch ref (no fetch)."""
    return try_git("show-ref", "--verify", "--quiet", f"refs/remotes/origin/{branch}")[0]


def sprint_branch_actions(main_path, current_branch):
    """(name, tip, label, remove, reason, leftover) for each local sprint branch (#825). One
    still on origin is kept; under `remote_cleanup: ci` its reason says CI deletes it when the
    sprint PR merges and names the sweep and its leased hand delete as fallbacks (#1494)."""
    integration = integration_branch(main_path)
    if not try_git("show-ref", "--verify", "--quiet", f"refs/heads/{integration}")[0]:
        return []
    ci = read_config(main_path).get("remote_cleanup") == CI_CLEANUP
    found = []
    for line in git("for-each-ref", "--format=%(refname:short) %(objectname)",
                    "refs/heads").splitlines():
        branch, tip = line.split()
        if not SPRINT_BRANCH.match(branch):
            continue
        label = f"sprint branch {branch}"
        if branch == current_branch:
            found.append((branch, tip, label, False, "the branch of the current checkout", None))
            continue
        if origin_has(branch):
            reason = "still on origin"
            if ci:
                on_origin = git("rev-parse", f"refs/remotes/origin/{branch}").strip()
                reason += (f"; it is {CI_DELETES}, and --apply then deletes it here; only as "
                           f"fallbacks, when that run kept it: the sweep {CI_SWEEP}, or `"
                           + " ".join(leased_delete(branch, on_origin)) + "`; who runs them: "
                           "`agent-delivery` Section 9, Remote ticket heads")
            found.append((branch, tip, label, False, reason, None))
            continue
        if not is_ancestor(tip, integration):
            found.append((branch, tip, label, False, f"not merged into {integration}", None))
            continue
        found.append((branch, tip, label, True,
                        f"merged into {integration} and gone from origin", None))
    return found


def base_refs():
    """Local and remote-tracking `dev` and sprint branches, as (ref, branch name) pairs."""
    refs = []
    for ref in git("for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes").split():
        if ref.startswith("refs/heads/"):
            short = name = ref.removeprefix("refs/heads/")
        else:
            short = ref.removeprefix("refs/remotes/")
            name = short.partition("/")[2]
        if name == "dev" or SPRINT_BRANCH.match(name):
            refs.append((short, name))
    # Sprint branches before dev, local branches before remote-tracking ones.
    return sorted(refs, key=lambda r: (r[1] == "dev", r[0] != r[1], r[0]))


def bases_for(branch, refs):
    sprint = sprint_prefix(branch)
    if not sprint:
        return [short for short, _ in refs]
    return [short for short, name in refs if name == "dev" or name.startswith(sprint)]


def is_ancestor(commit, ref):
    return try_git("merge-base", "--is-ancestor", commit, ref)[0]


@functools.lru_cache(maxsize=None)
def first_parent_history(ref):
    """The commits of `ref` itself: its first-parent history, without what merges brought in."""
    return frozenset(git("rev-list", "--first-parent", ref).split())


def pull_requests(branch, state, fields):
    """Return (the PRs `gh pr list --head <branch> --state <state>` lists, as dicts, or None;
    why the `gh` call failed, or None)."""
    try:
        result = subprocess.run(["gh", "pr", "list", "--head", branch, "--state", state,
                                 "--json", fields],
                                capture_output=True, text=True, check=False)
    except OSError as error:
        return None, f"`gh` could not run ({error.strerror or error})"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        return None, f"`gh pr list` failed ({detail[-1] if detail else 'no output'})"
    try:
        pulls = json.loads(result.stdout)
    except ValueError:
        return None, "`gh pr list` printed no JSON"
    if not isinstance(pulls, list):
        return None, "`gh pr list` printed no list"
    return [pull for pull in pulls if isinstance(pull, dict)], None


def contains(head, tip):
    """Whether the PR head `head` contains the commit `tip`."""
    return bool(head) and (head == tip or is_ancestor(tip, head))


def merged_pr(branch, tip):
    """Return (the number of a merged PR from `branch` whose head contains `tip`, or None;
    why the `gh` call failed, or None)."""
    pulls, failure = pull_requests(branch, "merged", "number,headRefOid")
    for pull in pulls or []:
        if contains(pull.get("headRefOid"), tip):
            return pull.get("number"), None
    return None, failure


@functools.lru_cache(maxsize=None)
def top_level():
    return git("rev-parse", "--show-toplevel").strip()


@functools.lru_cache(maxsize=None)
def path_states(commit):
    """Every file of `commit`'s tree, from the top level: {path: (mode, object id)}."""
    states = {}
    for record in git("-C", top_level(), "ls-tree", "-r", "-z", "--full-tree",
                      commit).split("\0"):
        if not record:
            continue
        info, _, path = record.partition("\t")
        mode, _, oid = info.split(" ")
        states[path] = (mode, oid)
    return states


def changed_paths(merge_base, tip):
    """The paths `tip` changes from `merge_base`, with no renames or configured diff options."""
    fields = git("-C", top_level(), "diff", "--name-status", "--no-renames", "-z",
                 "--no-ext-diff", "--no-textconv", "--no-relative", "--ignore-submodules=none",
                 merge_base, tip, "--").split("\0")
    if fields and not fields[-1]:
        fields.pop()
    if len(fields) % 2:
        raise CleanError(f"unexpected `git diff --name-status` output for {tip}")
    return fields[1::2]


def rewritten(tip, base):
    """Return (whether `base` holds the content `tip` changes past their merge base, a note).

    Every path `tip` changes from the merge base must have, at `tip`, the same state (mode and
    blob, or absence) as in `base`'s tip or in a commit of `base` past the merge base. Merge
    commits on `tip`, no change, more than MAX_BASE_COMMITS base commits to examine, a path
    with no match, or any git error keep the work.
    """
    try:
        merge_base = git("merge-base", base, tip).strip()
        if git("rev-list", "--min-parents=2", f"{merge_base}..{tip}").strip():
            return False, f"it has merge commits past its merge base with {base}"
        if not git("rev-list", f"{merge_base}..{tip}").strip():
            return False, None
        paths = changed_paths(merge_base, tip)
        if not paths:
            return False, None
        base_commits = git("rev-list", f"--max-count={MAX_BASE_COMMITS + 1}",
                           f"{merge_base}..{base}").split()
        if len(base_commits) > MAX_BASE_COMMITS:
            return False, (f"{base} has more than {MAX_BASE_COMMITS} commits past its merge "
                           "base, too many to examine")
        base_tip = git("rev-parse", "--verify", f"{base}^{{commit}}").strip()
        if base_tip not in base_commits:
            base_commits.insert(0, base_tip)
        tip_states = path_states(tip)
        unmatched = {path: tip_states.get(path) for path in paths}
        for commit in base_commits:
            states = path_states(commit)
            for path in [p for p, state in unmatched.items() if states.get(p) == state]:
                del unmatched[path]
            if not unmatched:
                return True, None
        return False, None
    except CleanError:
        return False, None


def rewritten_into(tip, bases):
    """The first base that holds every commit of `tip` past it, and the notes of the others."""
    notes = []
    for base in bases:
        ok, note = rewritten(tip, base)
        if ok:
            return base, notes
        if note and note not in notes:
            notes.append(note)
    return None, notes


def merged(branch, tip, refs):
    """Return (whether the work at `tip` counts as merged, why)."""
    bases = bases_for(branch, refs)
    for base in bases:
        if is_ancestor(tip, base):
            if tip in first_parent_history(base):
                return True, f"{NO_COMMITS} {base}"
            return True, f"merged into {base}"
    gh_failure = None
    if ticket_kind(branch) == "sprint":
        number, gh_failure = merged_pr(branch, tip)
        if number is not None:
            return True, f"PR #{number} merged"
    base, notes = rewritten_into(tip, bases)
    if base:
        return True, f"{REWRITTEN} {base}"
    if gh_failure:
        return False, f"{UNJUDGED}: {gh_failure}, so whether its PR merged is unknown"
    reason = f"not merged into {', '.join(bases) or 'a sprint branch or dev'}"
    if notes:
        reason += f" ({'; '.join(notes)}, so it cannot count as rewritten commits)"
    return False, reason


def is_long_lived(branch):
    return branch in LONG_LIVED or bool(SPRINT_BRANCH.match(branch or ""))


def judge_leftover(branch, tip, refs, ticket):
    """Return (whether the fix-round leftover `branch` at `tip` can go, why).

    `ticket` is the ticket branch it tracks, or None when only a stop record names it. It can
    go only when every commit of `tip` is on a remote-tracking ref, and `tip` is in a base or
    in the final head of a merged PR of `ticket`. A `gh` failure keeps it unjudged.
    """
    origin = f"{FIX_ROUND} tracking {ticket}" if ticket else f"{FIX_ROUND} named on a stop record"
    unpushed = git("rev-list", "--max-count=1", tip, "--not", "--remotes").strip()
    if unpushed:
        return False, f"{origin}: commit {unpushed[:12]} is on no remote ref"
    bases = bases_for(ticket or branch, refs)
    for base in bases:
        if is_ancestor(tip, base):
            return True, f"{origin}: merged into {base}"
    where = f"not merged into {', '.join(bases) or 'a sprint branch or dev'}"
    if not ticket:
        return False, f"{origin}: {where}"
    pulls, failure = pull_requests(ticket, "all", "number,state,headRefOid")
    if failure:
        return False, (f"{UNJUDGED}: {failure}, so whether a merged PR of {ticket} holds this "
                       f"{FIX_ROUND} is unknown")
    for pull in pulls:
        if pull.get("state") == "MERGED" and contains(pull.get("headRefOid"), tip):
            return True, f"{origin}: in the final head of merged PR #{pull.get('number')}"
    for pull in pulls:
        if pull.get("state") == "OPEN":
            return False, f"{origin}: its PR #{pull.get('number')} is open"
    return False, f"{origin}: in the final head of no merged PR of {ticket}, and {where}"


def judge(branch, tip, refs, leftovers):
    """`judge_leftover` for a fix-round leftover (`leftovers` maps it to its ticket or None), else
    `merged`."""
    if branch in leftovers:
        return judge_leftover(branch, tip, refs, leftovers[branch])
    return merged(branch, tip, refs)


def ls_remote_heads(remote):
    """The output of `git ls-remote --heads <remote>` (no fetch), bounded by a timeout and with
    no terminal prompt, or raise CleanError when it fails or times out."""
    try:
        result = subprocess.run(["git", "ls-remote", "--heads", remote], capture_output=True,
                                text=True, errors="surrogateescape", check=False, timeout=60,
                                env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except subprocess.TimeoutExpired:
        raise CleanError(f"`git ls-remote --heads {remote}` timed out") from None
    if result.returncode != 0:
        raise CleanError(f"`git ls-remote --heads {remote}` failed: {result.stderr.strip()}")
    return result.stdout


@functools.lru_cache(maxsize=None)
def remote_tips(remote):
    """{branch: tip} of the branches `remote` has now (`git ls-remote --heads`, no fetch), or
    raise CleanError when it cannot be read."""
    tips = {}
    for line in ls_remote_heads(remote).splitlines():
        tip, _, ref = line.partition("\t")
        tips[ref.removeprefix("refs/heads/")] = tip
    return tips


def remote_holder(commit):
    """Return (the first ref that holds `commit` where it came from, as `origin/<branch>` or
    `refs/pull/<n>/head`, or None; the remote-tracking refs that hold it locally only).

    A remote-tracking ref holds it only while its remote still has the branch with a tip that
    contains `commit`: once the branch is gone from the remote (or moved off `commit`), a later
    `git fetch --prune` drops the ref (#1032 item 2). A fetched PR head ref holds it as it is.
    Raise CleanError when a remote that would decide it cannot be read."""
    remotes = sorted(git("remote").split(), key=len, reverse=True)
    stale, failure = [], None
    for ref in git("for-each-ref", "--contains", commit, "--format=%(refname) %(objectname)",
                   "refs/remotes").splitlines():
        ref, _, tip = ref.partition(" ")
        short = ref.removeprefix("refs/remotes/")
        remote = next((name for name in remotes if short.startswith(name + "/")), None)
        branch = short[len(remote) + 1:] if remote else ""
        if branch == "HEAD":
            continue
        if not remote:
            stale.append(f"{short} (of no configured remote)")
            continue
        try:
            there = remote_tips(remote).get(branch)
        except CleanError as error:
            failure = failure or error
            continue
        if there and (there == tip or (try_git("cat-file", "-e", f"{there}^{{commit}}")[0]
                                       and is_ancestor(commit, there))):
            return short, stale
        stale.append(f"{short} (its branch is no longer on {remote})" if not there
                     else f"{short} (its branch on {remote} moved off it)")
    for ref in git("for-each-ref", "--contains", commit, "--format=%(refname)",
                   "refs/pull").split():
        return ref, stale
    if failure:
        raise failure
    return None, stale


def patch_ids(revisions):
    """{commit: verbatim patch id} of the non-merge commits of `revisions` (`<a>..<b>`), with
    the diff options of `scripts/lib/patch_identity.py`. A commit with no diff has no id."""
    top = top_level()
    log = run_git([*GIT_OPTIONS, "-c", "log.showSignature=false", "log", "--no-merges",
                   "--no-notes", "--format=commit %H", "-p", *DIFF_OPTIONS, revisions, "--"],
                  cwd=top, raw=True)
    if not log.strip():
        return {}
    found = {}
    for line in run_git([*GIT_OPTIONS, "patch-id", "--verbatim"], cwd=top, stdin=log,
                        raw=True).decode().splitlines():
        patch, _, commit = line.partition(" ")
        found[commit.strip()] = patch
    return found


def replays_to_nothing(commit, base_commit):
    """Whether replaying `commit` onto `base_commit` changes nothing: the three-way merge of
    `commit` onto it, with `commit`'s parent as the merge base, is clean and gives the tree of
    `base_commit`. The same edit at another copy of a repeated block has the same patch id, but
    its replay adds that edit, so it does not count (#1032 item 1). Raise CleanError when git
    fails or takes longer than MERGE_TREE_TIMEOUT seconds, so the item stays unjudged (#1130)."""
    try:
        result = subprocess.run(["git", "merge-tree", "--write-tree", "--no-messages",
                                 f"--merge-base={commit}^", base_commit, commit],
                                capture_output=True, text=True, errors="surrogateescape",
                                check=False, timeout=MERGE_TREE_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise CleanError(f"`git merge-tree` of {commit[:12]} onto {base_commit[:12]} timed out "
                         f"after {MERGE_TREE_TIMEOUT} s") from None
    if result.returncode == 1:  # a conflict: the base holds another version of the change
        return False
    if result.returncode != 0:
        raise CleanError(f"`git merge-tree` of {commit[:12]} onto {base_commit[:12]} failed: "
                         f"{result.stderr.strip()}")
    tree = result.stdout.split("\n", 1)[0].strip()
    return tree == git("rev-parse", "--verify", f"{base_commit}^{{tree}}").strip()


def described(commits):
    """`<sha12> <subject>` of the first MAX_NAMED_COMMITS of `commits`, and how many more."""
    named = git("show", "-s", "--no-show-signature", "--format=%H %s",
                *commits[:MAX_NAMED_COMMITS]).splitlines()
    text = ", ".join(f"{line[:12]} {line[41:]}" for line in named)
    if len(commits) > MAX_NAMED_COMMITS:
        text += f", and {len(commits) - MAX_NAMED_COMMITS} more"
    return text


def unique_work(branch, head, refs):
    """Return (whether the work at `head` is held nowhere else: False when it is, True when it
    is not, None when that cannot be judged; why).

    It is held elsewhere when `head` is on a remote-tracking ref or a fetched PR head ref, or
    when every commit past its merge base with a base has the verbatim patch id of a commit of
    that base past the merge base, and replaying it onto that commit changes nothing
    (`replays_to_nothing`). A merge commit past the merge base, a base with more than
    MAX_PATCH_COMMITS commits to compare, or any git error leaves it unjudged.
    """
    try:
        holder, stale = remote_holder(head)
        if holder:
            return False, f"its head is on {holder}"
        local_only = (f"; only {', '.join(stale)} holds its head, which "
                      "`git fetch --prune` drops" if stale else "")
        best, notes, seen = None, [], set()
        for base in bases_for(branch, refs):
            base_tip = git("rev-parse", "--verify", f"{base}^{{commit}}").strip()
            if base_tip in seen:
                continue
            seen.add(base_tip)
            ok, merge_base = try_git("merge-base", base_tip, head)
            if not ok:
                notes.append(f"it shares no history with {base}")
                continue
            if git("rev-list", "--min-parents=2", f"{merge_base}..{head}").strip():
                notes.append(f"it has merge commits past its merge base with {base}")
                continue
            if len(git("rev-list", f"--max-count={MAX_PATCH_COMMITS + 1}",
                       f"{merge_base}..{base_tip}").split()) > MAX_PATCH_COMMITS:
                notes.append(f"{base} has more than {MAX_PATCH_COMMITS} commits past its merge "
                             "base, too many to compare")
                continue
            theirs = {}
            for commit, patch in patch_ids(f"{merge_base}..{base_tip}").items():
                theirs.setdefault(patch, []).append(commit)
            mine = patch_ids(f"{merge_base}..{head}")
            unique = [commit for commit in git("rev-list", f"{merge_base}..{head}").split()
                      if not any(replays_to_nothing(commit, match)
                                 for match in theirs.get(mine.get(commit), ()))]
            if not unique:
                return False, (f"every commit past its merge base with {base} is "
                               f"patch-equivalent to a commit of {base}")
            if best is None or len(unique) < len(best[1]):
                best = (base, unique)
        if notes or best is None:
            return None, ("cannot be judged: "
                          + ("; ".join(notes) or "there is no sprint branch or dev to compare"))
        base, unique = best
        return True, (f"{len(unique)} commit(s) on no remote ref and with no patch-equivalent "
                      f"commit in {base}: {described(unique)}{local_only}")
    except (CleanError, GitError) as error:
        return None, f"cannot be judged: {error}"


INTEGRITY_REFUSAL = "the integrity check refuses to run git in it"
INTEGRITY_LEFTOVER = ("the maintainer inspects its `.git` file and its entry under "
                      f"`.git/worktrees/` (template ADR 0070, decision 3), then runs `{APPLY}`")


def worktree_refusal(path):
    """Why git must not run in the linked worktree at `path`, or None: the findings of the
    integrity check (`.agents/policy/integrity.py`, check_worktree), which reads its `.git`
    file, its entry's links, the hooks and the config git there reads, without a process
    (#1748). A redirected `.git` or `commondir` would otherwise make git run a program the
    worktree's subagent chose. A policy that cannot be imported refuses too."""
    integrity = policy_module("integrity")
    if integrity is None or not hasattr(integrity, "check_worktree"):
        return f"{INTEGRITY_REFUSAL}: {POLICY_DIR}/integrity.py has no check_worktree"
    findings = integrity.check_worktree(path, git_common_dir())
    return f"{INTEGRITY_REFUSAL}: {'; '.join(findings)}" if findings else None


def activity(path):
    """When the worktree at `path` last changed: its directory, and the index, HEAD, and HEAD
    reflog of its administrative directory, which every commit, switch, and add rewrites."""
    times = [os.stat(path).st_mtime]
    refusal = worktree_refusal(path)
    if refusal:
        raise CleanError(refusal)
    admin = git("-C", path, "rev-parse", "--absolute-git-dir").strip()
    for name in ("index", "HEAD", os.path.join("logs", "HEAD")):
        try:
            times.append(os.stat(os.path.join(admin, name)).st_mtime)
        except FileNotFoundError:
            continue
    return max(times)


def owner(entry, sessions, finals, now, unread=None, lead_stops=frozenset()):
    """Return (whether the agent of the unlocked worktree `entry` has ended: True, False while
    a session may still hold it, None when that cannot be told; the evidence).

    `unread` says why the agent records file cannot be read (`records_problem`), or is None:
    each answer that then falls back to the idle heuristic says so (#1032 item 5).
    `lead_stops` is the agent ids whose last session or lead_stop record is a lead_stop
    (`lead_stop_ids`): the Lead ended that session and it did not start again (#1037)."""
    path = entry["path"]
    name = os.path.basename(path)
    lingering = lingering_processes(path)
    if lingering:
        pid, command = lingering[0]
        return False, f"process {pid} ({command}) runs inside it"
    agent_id = name.removeprefix("agent-") if name.startswith("agent-") else None
    if agent_id and agent_id in finals:
        return True, f"a final SubagentStop record for agent id `{agent_id}` in `{RECORDS_FILE}`"
    if agent_id and agent_id in lead_stops:
        return True, f"a lead_stop record for agent id `{agent_id}` in `{RECORDS_FILE}`"
    state, task = sessions.get(name, ("", ""))
    if state in FINISHED_STATES:
        return True, f"its agent is recorded as {state} in {os.path.join(TASK_FILES, task)}"
    fallback = f"; {unread}, so this falls back to the idle heuristic" if unread else ""
    try:
        idle = now - activity(path)
    except (CleanError, OSError) as error:
        return None, f"when it last changed cannot be read ({error}){fallback}"
    if idle < NEW_WORKTREE_SECONDS:
        return False, ("it changed less than an hour ago (it may belong to a running agent)"
                       + fallback)
    if lingering is None:
        return None, (f"there is no {PROC} or process guard ({POLICY_DIR}/session_guard.py) to "
                      f"tell whether a session still holds it{fallback}")
    return True, ("no running session holds it: it is unlocked, no process runs inside it, "
                  f"and it has not changed for an hour{fallback}")


def age_text(seconds):
    """`seconds` as minutes, hours, or days."""
    if seconds < 2 * 3600:
        return f"{int(seconds // 60)} minutes"
    if seconds < 2 * 86400:
        return f"{int(seconds // 3600)} hours"
    return f"{int(seconds // 86400)} days"


def created(path):
    """When the worktree at `path` was added (its administrative `commondir` file, which
    `git worktree add` writes once), or None when that cannot be read or the integrity check
    refuses to run git there."""
    if worktree_refusal(path):
        return None
    ok, admin = try_git("-C", path, "rev-parse", "--absolute-git-dir")
    try:
        return os.stat(os.path.join(admin, "commondir")).st_mtime if ok else None
    except OSError:
        return None


def tip_time(commit):
    """The committer time of `commit`."""
    return int(git("show", "-s", "--no-show-signature", "--format=%ct", commit).strip())


def ref_created(ref):
    """When `ref` was created by its oldest reflog entry, or None without one."""
    ok, output = try_git("log", "-g", "--date=unix", "--format=%gd", ref, "--")
    stamps = re.findall(r"@\{(\d+)\}", output) if ok else []
    return int(stamps[-1]) if stamps else None


def sprint_key(name):
    """The sort key of a sprint branch by its number: `feat/sprint-2b-x` is (2, "b")."""
    number = SPRINT_ID.match(name).group(1)
    digits = re.match(r"\d+", number).group(0)
    return int(digits), number[len(digits):]


def sprint_cut(refs):
    """(name, time) of the current sprint branch, the highest-numbered local or remote-tracking
    sprint branch, cut when its oldest reflog entry was written; None without one."""
    names = {name for _, name in refs if SPRINT_BRANCH.match(name)}
    if not names:
        return None
    name = max(names, key=sprint_key)
    times = [when for when in (ref_created(short) for short, other in refs if other == name)
             if when is not None]
    return (name, min(times)) if times else None


def older_than_sprint(when, cut, now):
    """`created before <sprint> was cut, <age> ago` when `when` predates the sprint cut `cut`
    (`sprint_cut`), else None."""
    if cut is None or when is None or when >= cut[1]:
        return None
    return f"created before {cut[0]} was cut, {age_text(now - when)} ago"


def keep_leftover(path):
    """How the Lead clears an ended agent's worktree that holds unique commits."""
    return (f"its agent has ended, so nothing will push these commits: keep them with "
            f"`git -C {path} push origin HEAD:refs/heads/<branch>` (then `{APPLY}` removes it), "
            f"or remove it by hand once they may go (`git worktree remove {path}`)")


def inspect_leftover(path):
    """How the Lead clears a worktree whose owner or work cannot be judged."""
    return (f"inspect it (`git -C {path} status`, `git -C {path} log -5`), keep or remove it "
            f"by hand, then `{APPLY}`")


def ended_leftover(ended, why, clear, path):
    """Return (why, leftover) for a worktree kept for its own content (`why`): a leftover that
    `clear` clears once its agent has ended, one to inspect when that cannot be told, else
    none."""
    state, evidence = ended
    if state is None:
        return f"{why}; whether its agent has ended cannot be told: {evidence}", \
            inspect_leftover(path)
    if state:
        return f"{why}; its agent has ended ({evidence})", clear
    return why, None


def settle(entry, why, refs, ended):
    """Return (remove, why, leftover) for clean, unmerged work at the agent worktree `entry`,
    judged `why` so far, from its owner `ended` (`owner`) and its unique work."""
    state, evidence = ended
    if state is False:
        return False, f"{why}; its agent may still run: {evidence}", (
            RETRY_GH if why.startswith(UNJUDGED) else None)
    path = entry["path"]
    if state is None:
        return False, f"{why}; whether its agent has ended cannot be told: {evidence}", \
            inspect_leftover(path)
    unique, detail = unique_work(entry.get("branch"), entry["head"], refs)
    if unique is False:
        return True, f"{NO_UNIQUE}: {detail}; its agent has ended: {evidence}", None
    if unique:
        return False, (f"{why}; its agent has ended ({evidence}), and it holds unique work: "
                       f"{detail}"), keep_leftover(path)
    return False, f"{why}; its agent has ended ({evidence}), and its work {detail}", \
        inspect_leftover(path)


def tracked_tickets():
    """{local branch: the other ticket branch it tracks}, for every branch that tracks one."""
    found = {}
    for line in git("for-each-ref", "--format=%(refname:short)%00%(upstream:remoteref)%00"
                    "%(upstream)", "refs/heads").splitlines():
        branch, remote_ref, upstream = line.split("\0")
        ref = remote_ref or upstream
        ticket = ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") else ""
        if ticket and ticket != branch and ticket_kind(ticket) == "sprint":
            found[branch] = ticket
    return found


def records_path(main_path):
    return os.environ.get(RECORDS_ENV) or os.path.join(main_path, RECORDS_FILE)


def records_problem(main_path):
    """Why the agent records file exists but cannot be read, or None (a missing file is no
    problem: nothing has been recorded)."""
    path = records_path(main_path)
    shown = os.environ.get(RECORDS_ENV) or RECORDS_FILE
    if not os.path.lexists(path):
        return None
    if not os.path.isfile(path):
        return f"the records file {shown} cannot be read (it is no regular file)"
    try:
        with open(path, "rb"):
            return None
    except OSError as error:
        return f"the records file {shown} cannot be read ({error.strerror or error})"


def _read_records(main_path, kinds):
    """The records of `kinds` in the agent records file, in order.

    An unreadable file or line gives none (`records_problem` says why a file cannot be read).
    A path that is not a regular file is not opened, so a FIFO cannot block the run."""
    path = records_path(main_path)
    if not os.path.isfile(path):  # never open a FIFO or device, which could block
        return []
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("record") in kinds:
            found.append(record)
    return found


def session_records(main_path):
    """The session records of the agent records file, in order; an unreadable file or line
    gives none (`records_problem` says why a file cannot be read)."""
    return _read_records(main_path, frozenset({"session"}))


def lead_stop_ids(main_path):
    """Agent ids whose last session or lead_stop record is a lead_stop.

    File order is the order they happened, including two records written in one second.
    A start after the lead_stop means the session resumed and the owner has not ended
    (#1037)."""
    last = {}
    for record in _read_records(main_path, frozenset({"session", "lead_stop"})):
        agent = record.get("agent_id")
        if isinstance(agent, str) and agent:
            last[agent] = record
    return {agent for agent, record in last.items() if record.get("record") == "lead_stop"}


def _agent_id(path):
    """The agent id of a worktree directory named `agent-<id>`, else None."""
    name = os.path.basename(os.path.normpath(path))
    if name.startswith("agent-") and len(name) > len("agent-"):
        return name[len("agent-"):]
    return None


def turn_budget_directory(main_path):
    """Where the turn-budget hook keeps markers, as the hook itself names it
    (`turn_budget.state_dir`: `TURN_BUDGET_STATE_DIR` resolved, else the main checkout's
    `.agents/state/turn_budget`), or None without the hook module or a checkout (#1156).

    The hook module is imported here, not at load. Sprint preflight copies this script
    and `scripts/lib` only, then runs `--check`, which must start when `turn_budget` is
    absent (#1070); without it no marker is deleted and nothing fails."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / POLICY_DIR))
    try:
        import turn_budget
        directory = turn_budget.state_dir(main_path)
    except ImportError:
        return None
    finally:
        sys.path.pop(0)
    return str(directory) if directory is not None else None


def turn_markers(main_path):
    """Return ({agent id: its marker names, sorted}, the marker directory, error text or None).

    A marker is a regular file or a symlink named `<agent_id>-<number>`: a turn warning
    `<agent_id>-<turn>`, or an ignored-output notice numbered from `turn_budget.NOTICE_BASE`
    up (#1251). A state directory
    that is itself a symlink is left alone, and so is every other name; without a directory
    (or the hook module) there are none."""
    directory = turn_budget_directory(main_path)
    if directory is None:
        return {}, None, None
    try:
        info = os.lstat(directory)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            return {}, None, None
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return {}, None, None
    except OSError as error:
        return {}, None, error.strerror or str(error)
    found = {}
    for name in names:
        agent_id, _, turn = name.rpartition("-")
        if not (agent_id and turn.isdigit()):
            continue
        try:
            kind = os.lstat(os.path.join(directory, name)).st_mode
        except OSError:
            continue
        if stat.S_ISREG(kind) or stat.S_ISLNK(kind):
            found.setdefault(agent_id, []).append(name)
    return found, directory, None


def unlink_markers(directory, names):
    """Delete the markers `names` under `directory`; return (names deleted, error text or
    None). A marker already gone is skipped."""
    deleted = []
    for name in names:
        try:
            os.unlink(os.path.join(directory, name))
        except FileNotFoundError:
            continue
        except OSError as error:
            return deleted, error.strerror or str(error)
        deleted.append(name)
    return deleted, None


def delete_turn_markers(main_path, entry):
    """Delete the turn-budget markers (`turn_markers`) of the agent whose worktree `entry`
    was removed, its turn warnings and its ignored-output notices alike; return (names
    deleted, error text or None)."""
    agent_id = _agent_id(entry["path"])
    if not agent_id:
        return [], None
    found, directory, problem = turn_markers(main_path)
    if problem or agent_id not in found:
        return [], problem
    return unlink_markers(directory, found[agent_id])


def marker_sweep(main_path, removed, directories):
    """Judge the turn-budget markers of each agent whose worktree this run does not remove
    (#1156). Return (the marker directory, [(agent id, names, delete, why)], error text or
    None).

    An agent whose worktree this run removes, `removed` (its paths), loses its markers with
    it (`delete_turn_markers`). The runtime removes an unchanged worktree itself, so the
    janitor never sees that one: an agent with no listed worktree and no directory in
    `directories` has ended when its last session record is a stop the hook let through
    (`final_stops`) or its last session or lead_stop record is a lead_stop
    (`lead_stop_ids`). Every other agent may still run, and its markers stay."""
    found, directory, problem = turn_markers(main_path)
    if problem or not found:
        return directory, [], problem
    handled = {_agent_id(path) for path in removed}
    holders = {_agent_id(path): path for path in directories}
    holders.update((_agent_id(entry["path"]), entry["path"]) for entry in worktrees()
                   if entry["path"] not in removed)
    finals, lead_stops = final_stops(main_path), lead_stop_ids(main_path)
    unread = records_problem(main_path)
    judged = []
    for agent_id, names in found.items():
        if agent_id in handled:
            continue
        if agent_id in holders:
            judged.append((agent_id, names, False, f"it has a worktree, {holders[agent_id]}"))
        elif agent_id in finals:
            judged.append((agent_id, names, True, f"a final SubagentStop record for agent id "
                                                  f"`{agent_id}` in `{RECORDS_FILE}`"))
        elif agent_id in lead_stops:
            judged.append((agent_id, names, True, f"a lead_stop record for agent id "
                                                  f"`{agent_id}` in `{RECORDS_FILE}`"))
        else:
            why = (f"no final SubagentStop or lead_stop record in `{RECORDS_FILE}` ends it, so "
                   "it may still run") + (f"; {unread}" if unread else "")
            judged.append((agent_id, names, False, why))
    return directory, judged, None


def final_stops(main_path):
    """The agent ids whose last session record is a stop the hook let through (`stopped`, not
    `blocked`): a SubagentStop record after which the agent did not start again."""
    last = {}
    for record in session_records(main_path):
        agent = record.get("agent_id")
        if isinstance(agent, str) and agent:
            last[agent] = record
    return {agent for agent, record in last.items()
            if record.get("event") == "stop" and record.get("outcome") == "stopped"}


def recorded_branches(main_path):
    """The branches the SubagentStop records name for a worktree other than the main checkout.

    A record without a worktree (written before #747) cannot tie its branch to an agent's
    worktree, so it names none; an unreadable file or line names none."""
    found = set()
    for record in session_records(main_path):
        if record.get("event") != "stop":
            continue
        branch, worktree = record.get("branch"), record.get("worktree")
        if (isinstance(branch, str) and branch and isinstance(worktree, str) and worktree
                and os.path.realpath(worktree) != main_path):
            found.add(branch)
    return found


def never_a_leftover(branch):
    """A branch no fix round makes: long-lived or a prototype branch."""
    return is_long_lived(branch) or branch.startswith("proto/")


def is_dirty(path):
    # Without optional locks, `git status` never refreshes the worktree's index: --check writes
    # nothing.
    return bool(git("--no-optional-locks", "-C", path, "status", "--porcelain").strip())


def is_noise(name):
    """Whether the ignored path `name` (relative, `/`-separated) is build or cache noise."""
    parts = name.rstrip("/").split("/")
    return (bool(IGNORED_NOISE_DIRS.intersection(parts))
            or parts[-1].endswith(IGNORED_NOISE_SUFFIXES))


def same_file(path, other):
    """Whether `other` exists with the content of `path` (the target, for a symbolic link)."""
    if os.path.islink(path) or os.path.islink(other):
        return (os.path.islink(path) and os.path.islink(other)
                and os.readlink(path) == os.readlink(other))
    return os.path.isfile(other) and filecmp.cmp(path, other, shallow=False)


def ignored_files(path, name):
    """The files under the ignored directory `name` of the worktree at `path`, without noise."""
    found = []
    for directory, subdirectories, files in os.walk(os.path.join(path, name)):
        subdirectories[:] = [d for d in subdirectories if d not in IGNORED_NOISE_DIRS]
        links = [d for d in subdirectories if os.path.islink(os.path.join(directory, d))]
        for file in sorted(files + links):
            relative = os.path.relpath(os.path.join(directory, file), path).replace(os.sep, "/")
            if not is_noise(relative):
                found.append(relative)
    return found


def ignored_output(path, main_path):
    """The gitignored files of the worktree at `path` that `main_path` lacks or holds otherwise.

    Build and cache noise (IGNORED_NOISE_DIRS, IGNORED_NOISE_SUFFIXES) is left out: it is never
    an agent's output. `git worktree remove` deletes the rest with the worktree.
    """
    found = []
    for name in git("-C", path, "ls-files", "--others", "--ignored", "--exclude-standard",
                    "--directory", "-z").split("\0"):
        if not name or is_noise(name):
            continue
        for file in ignored_files(path, name) if name.endswith("/") else [name]:
            if not same_file(os.path.join(path, file), os.path.join(main_path, file)):
                found.append(file)
    return found


def ignored_reason(files):
    """The reason a worktree holding the ignored output `files` is kept."""
    named = ", ".join(files[:MAX_NAMED_FILES])
    if len(files) > MAX_NAMED_FILES:
        named += f", and {len(files) - MAX_NAMED_FILES} more"
    return (f"has gitignored files that the main checkout lacks or holds otherwise, which "
            f"`git worktree remove` would delete: {named}; copy out what you need, delete the "
            f"rest, and run this script again")


def is_new(path, now):
    """Whether the directory at `path` changed less than NEW_WORKTREE_SECONDS before `now`."""
    return now - os.stat(path).st_mtime < NEW_WORKTREE_SECONDS


def runtime_branch(path, agent_dir):
    """The worktree-agent-<id> branch the runtime made for the worktree <agent dir>/agent-<id>.

    The runtime names the branch after the directory; None for any other worktree.
    """
    if not path.startswith(agent_dir):
        return None
    name = path[len(agent_dir):]
    branch = f"worktree-{name}"
    return branch if os.sep not in name and AGENT_BRANCH.match(branch) else None


def directory_kept(branch, agent_dir, removed_paths):
    """Whether the directory of runtime branch `branch`'s worktree exists and is not removed."""
    own = os.path.join(agent_dir, branch.removeprefix("worktree-"))
    return os.path.isdir(own) and os.path.realpath(own) not in removed_paths


def unregistered_directories(entries):
    """The `agent-*` directories under the agent directory that no worktree entry names."""
    agent_dir = os.path.join(entries[0]["path"], AGENT_WORKTREES)
    listed = {entry["path"] for entry in entries}
    try:
        names = sorted(os.listdir(agent_dir))
    except FileNotFoundError:
        return []
    except OSError as error:
        raise CleanError(f"cannot list {agent_dir}: {error.strerror}") from error
    found = []
    for name in names:
        path = os.path.join(agent_dir, name)
        if (name.startswith("agent-") and os.path.isdir(path)
                and os.path.realpath(path) not in listed):
            found.append(path)
    return found


def _cells(line):
    return [cell.strip().strip("`").strip() for cell in line.strip().strip("|").split("|")]


def recorded_sessions(main_path):
    """{worktree directory name: (state, task file name)} from the Lead's Sessions tables.

    A row is found by its agent id (`agent-<id>`) and by the last part of its worktree path.
    Cells are matched to the header's column names, so the header with the `Model` column and
    the older one without it both read. The state is the `State` column, or else the `Status`
    column; a table with neither gets one warning, on stderr, naming its task file (#747).
    """
    found = {}
    tasks = Path(main_path) / TASK_FILES
    for task in sorted(tasks.glob("*.md")) if tasks.is_dir() else []:
        try:
            lines = task.read_text(errors="replace").splitlines()
        except OSError:
            continue
        columns, in_table = None, False
        for line in lines:
            if SESSIONS_HEADING.match(line):
                columns, in_table = None, True
                continue
            if not in_table:
                continue
            if line.startswith("#") or (columns and not line.lstrip().startswith("|")):
                in_table = False
                continue
            if not line.lstrip().startswith("|"):
                continue
            cells = _cells(line)
            if columns is None:
                columns = [cell.lower() for cell in cells]
                if not any(column.startswith(STATE_COLUMNS) for column in columns):
                    print(f"Warning: {os.path.join(TASK_FILES, task.name)}: its Sessions table "
                          "has no State or Status column, so no stale lock is read from it",
                          file=sys.stderr)
                continue
            if all(set(cell) <= set(":-") for cell in cells):
                continue
            row = dict(zip(columns, cells))
            state = next((v for k, v in row.items() if k.startswith("state")),
                         next((v for k, v in row.items() if k.startswith("status")), "")).lower()
            agent = next((v for k, v in row.items() if k.startswith("agent")), "")
            worktree = next((v for k, v in row.items() if k.startswith("worktree")), "")
            for name in (f"agent-{agent}" if agent else "",
                         os.path.basename(worktree.rstrip("/"))):
                if name:
                    found[name] = (state, task.name)
    return found


def stale_lock(entry, refs, sessions, finals=frozenset()):
    """Why the lock of a locked agent worktree looks stale, or None."""
    name = os.path.basename(entry["path"])
    state, task = sessions.get(name, ("", ""))
    if state in FINISHED_STATES:
        return f"its agent is recorded as {state} in {os.path.join(TASK_FILES, task)}"
    if name.startswith("agent-") and name.removeprefix("agent-") in finals:
        return (f"a final SubagentStop record for agent id `{name.removeprefix('agent-')}` is "
                f"in `{RECORDS_FILE}`")
    owner_match = LOCK_OWNER.search(entry.get("lock_reason") or "")
    if owner_match and process_runs(owner_match[1], owner_match[2]) is False:
        return (f"the process its lock names (pid {owner_match[1]}, start {owner_match[2]}) no "
                "longer runs")
    is_merged, why = merged(entry.get("branch"), entry["head"], refs)
    if is_merged and not why.startswith(NO_COMMITS):
        return f"its work is {why}" if why.startswith("merged") else f"its {why}"
    return None


@functools.lru_cache(maxsize=None)
def git_common_dir():
    return os.path.realpath(git("rev-parse", "--path-format=absolute",
                                "--git-common-dir").strip())


def launch_records(common):
    """{launch id: its record} from the launcher's records file; unreadable lines are skipped."""
    path = os.path.join(common, LAUNCH_RECORDS)
    if not os.path.isfile(path):  # never open a FIFO or device, which could block
        return {}
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return {}
    found = {}
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and isinstance(record.get("id"), str):
            found[record["id"]] = record
    return found


def policy_module(name):
    """The policy module `name` (`.agents/policy/<name>.py` of this checkout), imported only when
    needed; None when this copy of the script has no policy to import it from."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / POLICY_DIR))
    try:
        return importlib.import_module(name)
    except ImportError:
        return None
    finally:
        sys.path.pop(0)


def process_runs(pid, start):
    """Whether the process `pid` with process start identity `start` (the launcher's
    `launcher_pid` and `launcher_start`, `role_pid` and `role_start`, or a lock reason's pid and
    start) still runs: True, False, or None when that cannot be told. It reads through the
    policy's shared reader (`process_liveness.same_process`, #1217): `/proc`, or without it ps,
    where no ps, a ps failure or a timeout is None, never False; None too without the reader.
    Without `/proc` a start that is a `/proc` tick count (all digits, as a lock reason names
    it) cannot be compared with the start time ps prints: a pid that runs is then None."""
    liveness = policy_module("process_liveness")
    if liveness is None:
        return None
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    proc = Path(PROC)
    if not liveness.has_proc(proc) and str(start).isdigit():
        runs = liveness.running(pid, proc)
        return None if runs else runs
    return liveness.same_process(pid, start, proc)


def launch_state(path, records, common, now):
    """Return (ended, why, leftover) for the launcher worktree at `path`: ended is True once its
    launch is over, False while it runs or may be starting, None when it cannot be judged (then
    `leftover` says how to clear it)."""
    launch_id = os.path.basename(path)
    unjudged = f"inspect it, and once its launch has ended run `git worktree remove {path}`"
    if not LAUNCH_ID.fullmatch(launch_id):
        return None, f"cannot be judged: {launch_id} is not a launch id", unjudged
    record = records.get(launch_id)
    if record is None:
        if is_new(path, now):
            return False, (f"no launch record names launch {launch_id} yet; it may be starting "
                           "(its directory was created or changed less than an hour ago)"), None
        return None, f"cannot be judged: no launch record names launch {launch_id}", unjudged
    named = record.get("worktree")
    if not isinstance(named, str) or os.path.realpath(named) != path:
        return None, (f"cannot be judged: the launch record of {launch_id} names another "
                      f"worktree ({named!r})"), unjudged
    try:
        status = json.loads(Path(common, LAUNCH_STATE, launch_id, "status.json")
                            .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = None
    if not isinstance(status, dict):
        return None, f"cannot be judged: launch {launch_id} has no status file", unjudged
    state = status.get("state")
    if state in LAUNCH_ENDED:
        why = f"launch {launch_id} is {state}"
    elif state != "running":
        return None, f"cannot be judged: launch {launch_id} has the state {state!r}", unjudged
    elif status.get("launcher_start") is None:
        return None, (f"cannot be judged: launch {launch_id} is recorded running with no "
                      "supervisor start time"), unjudged
    else:
        runs = process_runs(status.get("launcher_pid"), status.get("launcher_start"))
        if runs:
            return False, f"launch {launch_id} still runs", None
        if runs is None:
            return None, (f"cannot be judged: launch {launch_id} is recorded running and "
                          f"whether its supervisor still runs cannot be told (no {PROC}, and ps "
                          "cannot tell)"), unjudged
        why = (f"launch {launch_id} is recorded running, but its supervisor ended without a "
               "result")
    return role_activity(path, status, why, unjudged)


def lingering_processes(path):
    """The process guard's [(pid, command line)] of the processes inside `path`, imported only
    when a launcher worktree needs it; None without `/proc` or without the guard to ask."""
    session_guard = policy_module("session_guard")
    if session_guard is None:
        return None
    return session_guard.lingering_processes(path)


def role_activity(path, status, why, unjudged):
    """(ended, why, leftover) for a launch judged over (`why`): still running while its role
    (`role_pid` with `role_start`, which the launcher starts in a process group of its own and
    so outlives a dead supervisor) or any process inside the worktree still runs, as the
    launcher's `stop` checks; None when that cannot be told, as for a role no reader can tell
    about (#1217)."""
    role = status.get("role_pid")
    if role is not None:
        runs = process_runs(role, status.get("role_start"))
        if runs:
            return False, f"{why}, but its role (pid {role}) still runs", None
        if runs is None:
            return None, (f"cannot be judged: {why}, and whether its role (pid {role}) still "
                          "runs cannot be told"), unjudged
    lingering = lingering_processes(path)
    if lingering is None:
        return None, (f"cannot be judged: {why}, and there is no {PROC} or process guard "
                      f"({POLICY_DIR}/session_guard.py) to check for processes inside its "
                      "worktree"), unjudged
    if lingering:
        pid, command = lingering[0]
        return False, f"{why}, but process {pid} ({command}) still runs inside it", None
    return True, why, None


def launcher_action(entry, main_path, refs, records, common, now):
    """Return (remove, why, leftover) for a launcher worktree under `.agents/worktrees/`."""
    path = entry["path"]
    if entry.get("locked"):
        return False, "locked", None
    if entry.get("prunable"):
        return (False, "its directory is missing; `git worktree prune` clears it",
                f"`{APPLY}` prunes it")
    ended, why, leftover = launch_state(path, records, common, now)
    if not ended:
        return False, why, leftover
    if is_dirty(path):
        return False, f"{why}, but it has uncommitted or untracked changes", (
            f"commit and push what it needs or discard it by hand, then `{APPLY}`")
    is_merged, merge_why = merged(entry.get("branch"), entry["head"], refs)
    if ignored := ignored_output(path, main_path):
        return False, f"{why}, but it {ignored_reason(ignored)}", IGNORED_MERGED_LEFTOVER
    if is_merged:
        return True, f"{why}; its head: {merge_why}", None
    unique, detail = unique_work(entry.get("branch"), entry["head"], refs)
    if unique is False:
        return True, f"{NO_UNIQUE}: {detail}; {why}", None
    if unique:
        return False, f"{why}; its head: {merge_why}, and it holds unique work: {detail}", \
            keep_leftover(path)
    return False, f"{why}; its head: {merge_why}, and its work {detail}", inspect_leftover(path)


def plan(current):
    """Return (worktree actions, branch actions, unregistered agent directories).

    A worktree action is (its `git worktree list` entry, label, remove, why, leftover), a branch
    action (name, tip, label, remove, why, leftover). `leftover` says how to clear an item that
    is kept although it keeps the repository from being clean (a prunable entry, a stale lock,
    an unjudged branch), else None; every item to remove is a leftover that --apply clears.
    """
    now = time.time()
    entries = worktrees()
    agent_dir = os.path.join(entries[0]["path"], AGENT_WORKTREES) + os.sep
    refs = base_refs()
    sessions = recorded_sessions(entries[0]["path"])
    leftovers = {branch: ticket for branch, ticket in tracked_tickets().items()
                 if not never_a_leftover(branch)}
    recorded = recorded_branches(entries[0]["path"])
    finals = final_stops(entries[0]["path"])
    ended_by_lead = lead_stop_ids(entries[0]["path"])
    unread = records_problem(entries[0]["path"])
    cut = sprint_cut(refs)
    current_branch = next((e.get("branch") for e in entries if e["path"] == current), None)

    worktree_actions, kept_checkouts, agent_branches = [], {}, set()
    # The runtime's worktree-agent-<id> branch of each kept worktree <agent dir>/agent-<id>.
    kept_runtime_branches = {}
    launcher_dir = os.path.join(entries[0]["path"], LAUNCHER_WORKTREES) + os.sep
    records = launch_records(git_common_dir()) if len(entries) > 1 else {}
    for index, entry in enumerate(entries):
        path, branch = entry["path"], entry.get("branch")
        if index and path.startswith(launcher_dir) and path != current:
            refusal = not entry.get("prunable") and worktree_refusal(path)
            if refusal:
                remove, reason, leftover = False, refusal, INTEGRITY_LEFTOVER
            else:
                remove, reason, leftover = launcher_action(entry, entries[0]["path"], refs,
                                                           records, git_common_dir(), now)
            label = f"launcher worktree {path}" + (f" on {branch}" if branch else " (detached)")
            worktree_actions.append((entry, label, remove, reason, leftover))
            if branch and not remove:
                kept_checkouts[branch] = path
            continue
        is_agent = path.startswith(agent_dir) or ticket_kind(branch) == "sprint"
        if index == 0 or entry.get("bare") or not is_agent:
            if branch:
                kept_checkouts[branch] = path
            continue
        entry["runtime_branch"] = runtime_branch(path, agent_dir)
        if branch and not is_long_lived(branch):
            agent_branches.add(branch)
        label = f"worktree {path}" + (f" on {branch}" if branch else " (detached)")
        remove, leftover = False, None
        if path == current:
            reason = "the current checkout"
        elif not entry.get("prunable") and (refusal := worktree_refusal(path)):
            # Before any git command there: status, ls-files, rev-parse (#1748).
            reason, leftover = refusal, INTEGRITY_LEFTOVER
        elif entry.get("locked"):
            reason = "locked"
            stale = stale_lock(entry, refs, sessions, finals)
            older = None if stale else older_than_sprint(created(path), cut, now)
            if stale:
                reason += f", but a stale lock: {stale}"
            elif older:
                reason += (f", and it was {older}, and nothing shows that its agent still "
                           "runs")
            if stale or older:
                name = os.path.basename(path.rstrip("/"))
                agent_id = name[len("agent-"):] if name.startswith("agent-") else name
                leftover = (f"once its agent is confirmed stopped (a final SubagentStop record "
                            f"for agent id `{agent_id}` in `{RECORDS_FILE}`, or `stopped` in "
                            f"the Sessions table after a `TaskStop`), the Lead runs "
                            f"`git worktree unlock {path}` (nothing in the template unlocks "
                            f"it), then `{APPLY}`")
                reason += f"; {leftover}"
        elif entry.get("prunable"):
            reason = "its directory is missing; `git worktree prune` clears it"
            leftover = f"`{APPLY}` prunes it"
        elif is_long_lived(branch):
            reason = f"on {branch}, a long-lived branch"
        elif is_dirty(path):
            reason = "has uncommitted or untracked changes"
            reason, leftover = ended_leftover(
                owner(entry, sessions, finals, now, unread, ended_by_lead), reason,
                "commit and push what it needs or discard it by hand, then "
                f"`{APPLY}`", path)
        elif ignored := ignored_output(path, entries[0]["path"]):
            reason = ignored_reason(ignored)
            is_merged, merge_why = merged(branch, entry["head"], refs)
            if (is_merged and not merge_why.startswith(NO_COMMITS)
                    and not merge_why.startswith(UNJUDGED)):
                leftover = IGNORED_MERGED_LEFTOVER
            else:
                reason, leftover = ended_leftover(
                    owner(entry, sessions, finals, now, unread, ended_by_lead), reason,
                    IGNORED_MERGED_LEFTOVER, path)
        else:
            remove, reason = judge(branch, entry["head"], refs, leftovers)
            if remove and reason.startswith(NO_COMMITS) and is_new(path, now):
                remove = False
                reason += (", but its directory was created or changed less than an hour ago "
                           "(it may belong to a running agent)")
            elif not remove and branch not in leftovers:
                remove, reason, leftover = settle(
                    entry, reason, refs,
                    owner(entry, sessions, finals, now, unread, ended_by_lead))
            elif reason.startswith(UNJUDGED):
                leftover = RETRY_GH
        worktree_actions.append((entry, label, remove, reason, leftover))
        if branch and not remove:
            kept_checkouts[branch] = path
        if entry["runtime_branch"] and not remove:
            kept_runtime_branches[entry["runtime_branch"]] = (
                f"its worktree {path} is kept" + (" (locked)" if entry.get("locked") else ""))
    removed_paths = {entry["path"] for entry, _, remove, _, _ in worktree_actions if remove}

    branch_actions = []
    for line in git("for-each-ref", "--format=%(refname:short) %(objectname)",
                    "refs/heads").splitlines():
        branch, tip = line.split(" ")
        if not (ticket_kind(branch) == "sprint" or AGENT_BRANCH.match(branch)
                or CHANGELOG_BRANCH.match(branch) or RELEASE_BRANCH.match(branch)
                or branch in agent_branches or branch in leftovers):
            if branch not in recorded or never_a_leftover(branch):
                continue
            leftovers[branch] = None
        held = True  # kept for a checkout; judged once nothing holds it
        if branch == current_branch:
            remove, reason = False, "the branch of the current checkout"
        elif branch in kept_checkouts:
            remove, reason = False, f"checked out in {kept_checkouts[branch]}, which is kept"
        elif branch in kept_runtime_branches:
            remove, reason = False, kept_runtime_branches[branch]
        elif AGENT_BRANCH.match(branch) and directory_kept(branch, agent_dir, removed_paths):
            own = os.path.join(agent_dir, branch.removeprefix("worktree-"))
            remove, reason = False, f"its worktree directory {own} still exists"
        else:
            remove, reason = judge(branch, tip, refs, leftovers)
            held = False
        leftover = RETRY_GH if reason.startswith(UNJUDGED) else None
        merged_only = bool(CHANGELOG_BRANCH.match(branch) or RELEASE_BRANCH.match(branch))
        if merged_only and not (remove or held):
            # A pushed changelog or release branch holds no unique work, but its PR may still
            # be open: only a merged one goes (#1032 item 4).
            reason += "; a changelog or release branch is deleted only once merged"
        elif not (remove or held or branch in leftovers):
            unique, detail = unique_work(branch, tip, refs)
            if unique is False:
                remove, reason, leftover = True, f"{NO_UNIQUE}: {detail}", None
            elif unique:
                reason += f"; it holds unique work: {detail}"
            else:
                reason += f"; its work {detail}"
                leftover = (f"inspect it (`git log -5 {branch}`), keep or delete it by hand, "
                            f"then `{APPLY}`")
        if not (remove or held or leftover):
            when = ref_created(f"refs/heads/{branch}")
            older = older_than_sprint(when if when is not None else tip_time(tip), cut, now)
            if older:
                reason += f"; it was {older}, and no running agent holds it"
                leftover = f"delete it by hand once it may go (`git branch -D {branch}`)"
                if not merged_only:
                    leftover = (f"keep it by pushing it (`git push origin {branch}`, after "
                                f"which `{APPLY}` deletes it), or {leftover}")
        branch_actions.append((branch, tip, f"branch {branch}", remove, reason, leftover))
    sprint_actions = sprint_branch_actions(entries[0]["path"], current_branch)
    return worktree_actions, branch_actions, unregistered_directories(entries), sprint_actions


def ephemeral_actions(main_path):
    """(rel_path, abs_path, label, remove, reason, leftover) for each ephemeral documentation file (#868)."""
    found = []
    root = Path(main_path)
    prs = root / DRAFTS_PRS_DIR
    if prs.is_dir():
        for path in sorted(prs.iterdir()):
            if path.is_file():
                rel = path.relative_to(root).as_posix()
                found.append((rel, str(path), f"unarchived PR draft {rel}", True,
                              f"leftover PR draft in {DRAFTS_PRS_DIR}", None))
    tasks = root / TASK_FILES
    if tasks.is_dir():
        for path in sorted(tasks.glob(TASK_VERDICT_GLOB)):
            if path.is_file():
                rel = path.relative_to(root).as_posix()
                found.append((rel, str(path), f"stale review verdict {rel}", True,
                              f"stale verdict file in {TASK_FILES}", None))
        for path in sorted(tasks.glob("*verdict*")):
            if path.is_file():
                rel = path.relative_to(root).as_posix()
                if not any(f[0] == rel for f in found):
                    found.append((rel, str(path), f"stale review verdict {rel}", True,
                                  f"stale verdict file in {TASK_FILES}", None))
    return found


def delete_branch(branch, tip, reason):
    """Delete `branch`; return (succeeded, git's message).

    `git branch -d` checks only HEAD and the upstream, so it refuses a verified rewritten branch
    (its old commits are not ancestors of the base), a verified fix-round leftover whose
    upstream is gone and whose tip is not in HEAD, a branch with no unique work, and a branch
    merged into a base other than HEAD (a release branch merged into dev while the main
    checkout is on a sprint branch). Those are deleted with `git update-ref -d` and the tip
    that was checked: git refuses if the branch moved since, or if a worktree has it checked
    out. A merged PR's branch (`gh`) still goes through `git branch -d`.
    """
    if not reason.startswith((REWRITTEN, FIX_ROUND, NO_UNIQUE, MERGED_INTO, NO_COMMITS)):
        return try_git("branch", "-d", branch)
    checked_out = [e["path"] for e in worktrees() if e.get("branch") == branch]
    if checked_out:
        return False, f"checked out in {checked_out[0]}"
    return try_git("update-ref", "-d", f"refs/heads/{branch}", tip)


def main_checkout_drift(entry):
    """The leftover line of a main checkout off its sprint branch, or None (#1136, #1125).

    `entry` is the main checkout's `git worktree list` entry. It has drifted when it is
    detached or on a sprint ticket branch while a local sprint branch exists; the line names
    the switch back to the ticket's own sprint branch, else the highest-numbered one."""
    branch = entry.get("branch")
    if entry.get("bare") or not (entry.get("detached") or ticket_kind(branch) == "sprint"):
        return None
    sprints = [name for name in git("for-each-ref", "--format=%(refname:short)",
                                    "refs/heads").split() if SPRINT_BRANCH.match(name)]
    if not sprints:
        return None
    prefix = sprint_prefix(branch)
    own = [name for name in sprints if prefix and name.startswith(prefix)]
    target = max(own or sprints, key=sprint_key)
    state = (f"on the ticket branch {branch}" if branch
             else f"detached at {entry.get('head', '')[:12]}")
    path = entry["path"]
    return (f"main checkout {path}: {state}, not on the sprint branch {target}, which the next "
            f"dispatch starts from; `git -C {path} switch {target}` switches it back "
            f"(agent-delivery Section 7)")


def check(current):
    """Print a `Leftover:` line for each leftover, with what clears it; change nothing."""
    worktree_actions, branch_actions, directories, sprint_actions = plan(current)
    entries = worktrees()
    main_path = entries[0]["path"] if entries else current
    ephemeral = ephemeral_actions(main_path)
    found, now = [], time.time()
    drift = main_checkout_drift(entries[0]) if entries and delegating(main_path) else None
    if drift:
        found.append(drift)
    for entry, label, remove, reason, leftover in worktree_actions:
        when = created(entry["path"]) if os.path.isdir(entry["path"]) else None
        if when is not None:
            label += f" (created {age_text(now - when)} ago)"
        if remove:
            found.append(f"{label}: {reason}; `{APPLY}` removes it")
        elif leftover:
            # A leftover the reason already holds (a lock's unlock instruction) is said once.
            found.append(f"{label}: {reason}" if leftover in reason
                         else f"{label}: {reason}; {leftover}")
    for _, _, label, remove, reason, leftover in branch_actions:
        if remove:
            found.append(f"{label}: {reason}; `{APPLY}` deletes it")
        elif leftover:
            found.append(f"{label}: {reason}; {leftover}")
    for _, _, label, remove, reason, leftover in sprint_actions:
        if remove:
            found.append(f"{label}: {reason}; `{APPLY}` deletes it")
        elif leftover:
            found.append(f"{label}: {reason}; {leftover}")
    for _, _, label, remove, reason, leftover in ephemeral:
        if remove:
            found.append(f"{label}: {reason}; `{APPLY}` removes it")
        elif leftover:
            found.append(f"{label}: {reason}; {leftover}")
    found += [f"directory {path}: {DIRECTORY_REASON}" for path in directories]
    for line in found:
        print(f"Leftover: {line}")
    if found:
        print(f"Check failed: {len(found)} leftover(s) of agent work; clear each as its line "
              "says, then run the check again.")
        return 1
    print("Check passed: no leftover of agent work.")
    return 0


def prune():
    """Run `git worktree prune` when an unlocked entry's directory is missing; name each."""
    missing = [entry["path"] for entry in worktrees()[1:]
               if entry.get("prunable") and not entry.get("locked")]
    if not missing:
        return 0
    ok, message = try_git("worktree", "prune")
    if not ok:
        print(f"Failed to prune worktree entries: {message}")
        return 1
    listed = {entry["path"] for entry in worktrees()}
    for path in missing:
        if path in listed:
            print(f"Keep worktree {path}: its directory is missing, but `git worktree prune` "
                  "kept its entry")
        else:
            print(f"Pruned worktree {path}: its directory was missing")
    return 0


def moved_since_plan(entry):
    """What changed in the worktree `entry` since the plan read it (its HEAD or its branch),
    or None. A commit made on a detached head after the plan is on no other ref, and
    `git worktree remove` would lose it (#1032 item 3)."""
    now = next((e for e in worktrees() if e["path"] == entry["path"]), None)
    if now is None:
        return "it is no longer listed by `git worktree list`"
    if now.get("head") != entry.get("head"):
        return (f"its HEAD moved from {(entry.get('head') or '?')[:12]} to "
                f"{(now.get('head') or '?')[:12]}")
    if now.get("branch") != entry.get("branch"):
        return (f"it switched from {entry.get('branch') or 'a detached HEAD'} to "
                f"{now.get('branch') or 'a detached HEAD'}")
    return None


def run(apply):
    current = os.path.realpath(git("rev-parse", "--show-toplevel").strip())
    failures = prune() if apply else 0
    worktree_actions, branch_actions, directories, sprint_actions = plan(current)
    removable, still_checked_out, gone = 0, set(), set()
    listed = worktrees()
    main_path = listed[0]["path"] if listed else current

    for entry, label, remove, reason, _ in worktree_actions:
        if not remove:
            print(f"Keep {label}: {reason}")
            continue
        removable += 1
        if not apply:
            gone.add(entry["path"])
            print(f"Would remove {label}: {reason}")
            continue
        moved = moved_since_plan(entry)
        if moved:
            failures += 1
            still_checked_out.update((entry.get("branch"), entry.get("runtime_branch")))
            print(f"Keep {label}: {moved} after the plan, so it was not removed; run this "
                  "script again to judge it anew")
            continue
        # `git worktree remove` runs `git status` in the worktree: check it again (#1748).
        refusal = worktree_refusal(entry["path"])
        if refusal:
            failures += 1
            still_checked_out.update((entry.get("branch"), entry.get("runtime_branch")))
            print(f"Keep {label}: {refusal}; {INTEGRITY_LEFTOVER}")
            continue
        ok, message = try_git("worktree", "remove", entry["path"])
        if ok:
            gone.add(entry["path"])
            print(f"Removed {label}: {reason}")
            deleted, problem = delete_turn_markers(main_path, entry)
            agent_id = _agent_id(entry["path"])
            if problem:
                failures += 1
                print(f"Failed to delete turn-budget markers of agent {agent_id}: {problem}")
            elif deleted:
                print(f"Removed turn-budget markers of agent {agent_id}: {', '.join(deleted)}")
        else:
            failures += 1
            still_checked_out.update((entry.get("branch"), entry.get("runtime_branch")))
            print(f"Failed to remove {label}: {message}")

    for branch, tip, label, remove, reason, _ in branch_actions:
        if not remove:
            print(f"Keep {label}: {reason}")
            continue
        removable += 1
        if not apply:
            print(f"Would delete {label}: {reason}")
        elif branch in still_checked_out:
            print(f"Keep {label}: its worktree was not removed")
        else:
            ok, message = delete_branch(branch, tip, reason)
            if ok:
                print(f"Deleted {label}: {reason}")
            else:
                failures += 1
                print(f"Failed to delete {label}: {message}")

    for branch, _, label, remove, reason, _ in sprint_actions:
        if not remove:
            print(f"Keep {label}: {reason}")
            continue
        removable += 1
        if not apply:
            print(f"Would delete {label}: {reason}")
        else:
            ok, message = try_git("branch", "-d", branch)
            if ok:
                print(f"Deleted {label}: {reason}")
            else:
                failures += 1
                print(f"Failed to delete {label}: {message}")

    for path in directories:
        print(f"Keep directory {path}: {DIRECTORY_REASON}")

    directory, judged, problem = marker_sweep(main_path, gone, directories)
    if problem:
        failures += 1
        print(f"Failed to read the turn-budget markers: {problem}")
    for agent_id, names, remove, why in judged:
        if not remove:
            print(f"Keep turn-budget markers of agent {agent_id}: {why}")
            continue
        removable += 1
        if not apply:
            print(f"Would remove turn-budget markers of ended agent {agent_id}: "
                  f"{', '.join(names)} ({why})")
            continue
        deleted, trouble = unlink_markers(directory, names)
        if deleted:
            print(f"Removed turn-budget markers of ended agent {agent_id}: "
                  f"{', '.join(deleted)} ({why})")
        if trouble:
            failures += 1
            print(f"Failed to delete turn-budget markers of agent {agent_id}: {trouble}")

    entries = worktrees()
    main_path = entries[0]["path"] if entries else current
    for rel_path, abs_path, label, remove, reason, _ in ephemeral_actions(main_path):
        if not remove:
            print(f"Keep {label}: {reason}")
            continue
        removable += 1
        if not apply:
            print(f"Would remove {label}: {reason}")
        else:
            try:
                os.unlink(abs_path)
                print(f"Removed {label}: {reason}")
            except OSError as error:
                failures += 1
                print(f"Failed to remove {label}: {error.strerror}")

    if not apply:
        print(f"Dry run: nothing was changed. Run with --apply to remove {removable} item(s).")
    return 1 if failures else 0


def remote_heads():
    """The sprint ticket branches and the Integrator's `docs/sprint-<N>-changelog` branches on
    origin (#1194), as (branch, tip) pairs, read with `git ls-remote` (no fetch: nothing local
    changes; bounded, with no terminal prompt, as `ls_remote_heads` runs it)."""
    heads = []
    for line in ls_remote_heads("origin").splitlines():
        tip, _, ref = line.partition("\t")
        branch = ref.removeprefix("refs/heads/")
        if ticket_kind(branch) == "sprint" or CHANGELOG_BRANCH.match(branch):
            heads.append((branch, tip))
    return sorted(heads)


def own_changelog(branch, base):
    """Whether `branch` is the changelog branch of the sprint whose branch is `base`."""
    changelog, sprint = CHANGELOG_BRANCH.match(branch), SPRINT_ID.match(base or "")
    return bool(changelog and sprint and changelog.group(1) == sprint.group(1))


# Seconds one leased delete may take before its head is judged again and, still there, kept.
PUSH_TIMEOUT = 120


def leased_delete(branch, tip):
    """The push that deletes `branch` on origin only while origin still has it at `tip`: the
    lease makes git refuse the delete of a head that moved since it was judged (#1317)."""
    return ["git", "push", f"--force-with-lease=refs/heads/{branch}:{tip}", "origin",
            "--delete", branch]


def remote_tip(branch):
    """Return (the tip origin has for `branch` now, or None when it has none; why origin could
    not be read, or None). One `git ls-remote`, no fetch, never cached."""
    try:
        result = subprocess.run(["git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}"],
                                capture_output=True, text=True, errors="surrogateescape",
                                check=False, timeout=60,
                                env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except subprocess.TimeoutExpired:
        return None, "`git ls-remote` timed out"
    if result.returncode != 0:
        return None, f"`git ls-remote` failed: {result.stderr.strip()}"
    for line in result.stdout.splitlines():
        tip, _, ref = line.partition("\t")
        if ref == f"refs/heads/{branch}":
            return tip, None
    return None, None


def push_message(stderr):
    """git's own words for a refused push: its ` ! ` status lines, else its last line."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    refused = [line for line in lines if line.startswith("! ")]
    return "; ".join(refused or lines[-1:]) or "no message"


def push_leased_delete(branch, tip):
    """Run the leased delete of `branch` on `tip` (`leased_delete`); return None when git
    deleted it, else git's words for the refusal or failure."""
    try:
        result = subprocess.run(leased_delete(branch, tip), capture_output=True, text=True,
                                errors="surrogateescape", check=False, timeout=PUSH_TIMEOUT,
                                env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except subprocess.TimeoutExpired:
        return f"`git push` timed out after {PUSH_TIMEOUT} s"
    return None if result.returncode == 0 else push_message(result.stderr)


def leased_delete_outcome(branch, tip, push=None, read_tip=None):
    """Delete `branch` on origin with a lease on `tip`; return (outcome, why): "deleted",
    "gone" when origin no longer has it, "moved" when its tip moved, which the lease refused,
    or "failed" with git's words. A refused or failed push is judged by what origin has
    afterwards. `push` (default `push_leased_delete`) and `read_tip` (default `remote_tip`)
    are the two calls, which a test replaces."""
    message = (push or push_leased_delete)(branch, tip)
    if message is None:
        return "deleted", f"was at {tip[:12]}"
    now, problem = (read_tip or remote_tip)(branch)
    if problem:
        return "failed", (f"the delete failed ({message}), and origin could not be read: "
                          f"{problem}")
    if now is None:
        return "gone", "origin no longer has it"
    if now != tip:
        return "moved", (f"its tip moved to {now[:12]} after it was judged at {tip[:12]}, so "
                         f"the lease refused the delete ({message})")
    return "failed", f"the delete failed: {message}"


def delete_remote_head(branch, tip):
    """Delete `branch` on origin with a lease on `tip`; return (outcome, why): "deleted", "gone"
    when origin no longer has it, or "kept" with why (#1317): a head that moved, which the lease
    refused, or a failure git names (`leased_delete_outcome`)."""
    outcome, why = leased_delete_outcome(branch, tip)
    return ("kept" if outcome in ("moved", "failed") else outcome), why


def delete_heads(heads, out):
    """Delete each (branch, tip) of `heads` on its own (`delete_remote_head`), so one failure
    never blocks the others; name each and sum them up. Return 0 when every head was deleted
    or already gone, else 1."""
    done = {"deleted": [], "gone": [], "kept": []}
    for branch, tip in heads:
        outcome, why = delete_remote_head(branch, tip)
        label = {"deleted": "Deleted", "gone": "Already gone", "kept": "Kept"}[outcome]
        out(f"{label}: {branch}: {why}")
        done[outcome].append(branch)
    out(f"Summary: {len(done['deleted'])} deleted, {len(done['gone'])} already gone, "
        f"{len(done['kept'])} kept"
        + "".join(f"; {name}: {', '.join(done[key])}" for key, name in
                  (("deleted", "deleted"), ("gone", "already gone"), ("kept", "kept"))
                  if done[key]))
    return 1 if done["kept"] else 0


# The `**Sprint branch**:` line of a sprint issue (`agile-workflow` Section 3).
SPRINT_ISSUE_LINE = re.compile(r"^\*\*Sprint branch\*\*:\s*`([^`\s]+)`\s*$", re.MULTILINE)
# Why a head is left out of --sprint: no PR of it has the sprint branch as its base.
OTHER_SPRINT = "no PR into the sprint branch"


def sprint_branch_of(issue):
    """The sprint branch the `**Sprint branch**:` line of sprint issue `issue` names; raise
    CleanError when the issue cannot be read or names none (a patch sprint has no line)."""
    try:
        result = subprocess.run(["gh", "issue", "view", str(issue), "--json", "body"],
                                capture_output=True, text=True, check=False)
    except OSError as error:
        raise CleanError(f"`gh` could not run ({error.strerror or error})") from None
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise CleanError(f"sprint issue #{issue} could not be read: `gh issue view` failed "
                         f"({detail[-1] if detail else 'no output'})")
    try:
        body = json.loads(result.stdout).get("body") or ""
    except (ValueError, AttributeError):
        raise CleanError(f"sprint issue #{issue} could not be read: `gh issue view` printed "
                         "no JSON object") from None
    match = SPRINT_ISSUE_LINE.search(body)
    if not match or not SPRINT_BRANCH.match(match.group(1)):
        raise CleanError(f"sprint issue #{issue} has no **Sprint branch**: line naming a "
                         "`feat/sprint-<N>-<slug>` branch (a patch sprint merges its tickets "
                         "into dev: list them with --remote alone)")
    return match.group(1)


def judge_remote(branch, tip, base=None):
    """Return (the merged PR whose head is `tip`, as a dict, or None; why it is kept, or None
    when it is merged). With `base`, only PRs into `base` count, and a head none of whose PRs
    has that base is kept as OTHER_SPRINT."""
    pulls, failure = pull_requests(branch, "all",
                                   "number,state,headRefOid,baseRefName,mergeCommit")
    if pulls is None:
        return None, f"{UNJUDGED}: {failure}"
    if base is not None and not any(pull.get("baseRefName") == base for pull in pulls):
        return None, OTHER_SPRINT
    opened = [pull.get("number") for pull in pulls if pull.get("state") == "OPEN"]
    if opened:
        return None, "open PR " + ", ".join(f"#{number}" for number in opened) + " uses it"
    merged_prs = [pull for pull in pulls if pull.get("state") == "MERGED"
                  and (base is None or pull.get("baseRefName") == base)]
    for pull in merged_prs:
        if pull.get("headRefOid") == tip:
            return pull, None
    if merged_prs:
        return None, ("its tip is not the head of merged PR "
                      + ", ".join(f"#{pull.get('number')}" for pull in merged_prs))
    return None, "no merged PR"


def remote(out=print, sprint=None, delete=False, cleanup=None):
    """List the merged ticket heads on origin, with one leased delete command per head, and
    with `delete` delete them. With `cleanup`, the config's `remote_cleanup`, set to `ci`
    (#1494), the listing says CI deletes them when the sprint PR merges and names the sweep and
    the hand commands only as fallbacks.

    A head counts as merged when a merged PR's head is its tip and no open PR uses it, as
    `scripts/agent_merge.py` judges the head it merged (#786); the sprint's changelog head is
    judged the same way (#1194). With `sprint`, a sprint issue number, only the heads of PRs
    into its sprint branch (#1092), and its own changelog head with no such PR is named as
    kept. Without `delete` it deletes nothing; with it, each listed head is deleted on its own
    (`delete_heads`, #1317), unless `gh` could not judge a head: then the listing is
    incomplete and nothing is deleted (second review of #1474). Return 1 when `gh` could not
    judge a head or a delete kept a head, else 0; raise CleanError when the sprint issue names
    no sprint branch.
    """
    base = sprint_branch_of(sprint) if sprint is not None else None
    if base:
        out(f"Sprint #{sprint}: the ticket heads on origin of PRs into {base}")
    merged_heads, status = [], 0
    for branch, tip in remote_heads():
        pull, kept = judge_remote(branch, tip, base)
        if kept == OTHER_SPRINT:
            if not own_changelog(branch, base):
                continue
            kept = f"no merged PR into {base}"
        if kept:
            out(f"Kept: {branch} at {tip[:12]}: {kept}")
            status = 1 if kept.startswith(UNJUDGED) else status
            continue
        merge = (pull.get("mergeCommit") or {}).get("oid") or ""
        merge_text = f", merge {merge[:12]}" if merge else ""
        out(f"Merged ticket head: {branch} at {tip[:12]} (head of merged PR "
            f"#{pull.get('number')}{merge_text})")
        merged_heads.append((branch, tip))
    if not merged_heads:
        out("No merged ticket head on origin: nothing to delete." if not base else
            f"No merged ticket head of {base} on origin: nothing to delete.")
        return status
    if delete and status:
        out("Deleted nothing: an unjudged head leaves the listing incomplete; run again once "
            "`gh` works.")
        return status
    if delete:
        return delete_heads(merged_heads, out)
    command = "python3 scripts/agents_clean.py --remote --delete" + (
        f" --sprint {sprint}" if sprint is not None else "")
    if cleanup == CI_CLEANUP:
        out(f"They are {CI_DELETES}; only as fallbacks, when that run kept them: the sweep "
            f"{CI_SWEEP}, or `{command}`, or these commands, one per head, each leased on the "
            "tip listed above; who runs them: `agent-delivery` Section 9, Remote ticket heads "
            "(AGENTS.md Section 5: every remote delete is confirmed; this listing deletes "
            "nothing):")
        for branch, tip in merged_heads:
            out("  " + " ".join(leased_delete(branch, tip)))
        return status
    out(f"Delete them with `{command}`, or with these commands, one per head, each leased on "
        "the tip listed above; who runs them: `agent-delivery` Section 9, Remote ticket heads "
        "(AGENTS.md Section 5: every remote delete is confirmed; this listing deletes "
        "nothing):")
    for branch, tip in merged_heads:
        out("  " + " ".join(leased_delete(branch, tip)))
    return status


# The cleanup of a merged sprint (#1494): the library a CI job calls when a sprint PR merges.
# The reads come from an object the caller passes (`GitHubReads`, or a test's own), with
# `merged_into(base)`, `open_pulls()` and `remote_tip(branch)`, so a test needs no network and a
# workflow runs it with its own token, which `gh` reads from GH_TOKEN.

# The most PRs one `gh pr list` call of a cleanup reads: a list that long may be cut short, so
# the run refuses it rather than judge an incomplete list.
CLEANUP_LIST_LIMIT = 1000
CLEANUP_PR_FIELDS = "number,state,headRefName,headRefOid,baseRefName"


class GitHubReads:
    """The live reads of a sprint cleanup: `gh pr list` (with the token `gh` takes from
    GH_TOKEN, a workflow's own) and one `git ls-remote` per branch (`remote_tip`, no fetch).
    A failed or incomplete list raises CleanError: a ref read past would escape its guard.
    `run` is `subprocess.run`, which a test replaces."""

    def __init__(self, run=subprocess.run):
        self.run = run

    def _pulls(self, *args, fields=CLEANUP_PR_FIELDS):
        command = ["gh", "pr", "list", *args, "--limit", str(CLEANUP_LIST_LIMIT),
                   "--json", fields]
        what = f"`gh pr list {' '.join(args)}`"
        try:
            result = self.run(command, capture_output=True, text=True, check=False)
        except OSError as error:
            raise CleanError(f"`gh` could not run ({error.strerror or error})") from None
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            raise CleanError(f"{what} failed ({detail[-1] if detail else 'no output'})")
        try:
            pulls = json.loads(result.stdout)
        except ValueError:
            raise CleanError(f"{what} printed no JSON") from None
        if not isinstance(pulls, list):
            raise CleanError(f"{what} printed no list")
        if len(pulls) >= CLEANUP_LIST_LIMIT:
            raise CleanError(f"{what} listed {len(pulls)} PRs, the limit, so the list may be "
                             "cut short: nothing is judged on it")
        return [pull for pull in pulls if isinstance(pull, dict)]

    def merged_into(self, base):
        """The merged PRs whose base is `base`."""
        return self._pulls("--base", base, "--state", "merged")

    def open_pulls(self):
        """Every open PR, for the guard on heads and bases."""
        return self._pulls("--state", "open")

    def remote_tip(self, branch):
        """(origin's tip of `branch` or None; why origin could not be read, or None)."""
        return remote_tip(branch)

    def head_pulls(self, branch):
        """Every PR, in any state, whose head is `branch` (the sweep), with its body, where a
        sprint PR names the sprint issue it closes."""
        return self._pulls("--head", branch, "--state", "all",
                           fields=CLEANUP_PR_FIELDS + ",body")

    def origin_heads(self):
        """Origin's (branch, tip) pairs (`git ls-remote --heads origin`, the sweep); raise
        CleanError when origin cannot be read."""
        heads = []
        for line in ls_remote_heads("origin").splitlines():
            tip, _, ref = line.partition("\t")
            heads.append((ref.removeprefix("refs/heads/"), tip))
        return sorted(heads)


def cleanup_refusal(branch):
    """Why no cleanup ever deletes `branch`, or None when its name allows a delete: a sprint
    ticket branch (`ticket_kind` "sprint", lettered heads included), a
    `docs/sprint-<N>-changelog` branch, or a `feat/sprint-<N>-<slug>` branch, the patterns of
    `scripts/lib/branches.py`. `main`, `dev`, `proto/*`, release, hotfix and back-merge
    branches are never deleted, whatever their PR."""
    name = branch or ""
    if name in LONG_LIVED:
        return f"{name} is a long-lived branch: never deleted"
    if PROTOTYPE_BRANCH.match(name):
        return "a prototype branch (proto/*): never deleted"
    if name.startswith("chore/release-"):  # RELEASE_BRANCH, and any other version bump
        return "a release branch: never deleted"
    if HOTFIX_BRANCH.match(name) or BACK_MERGE_BRANCH.match(name):
        return "a hotfix branch: never deleted"
    if ticket_kind(name) == "sprint" or CHANGELOG_BRANCH.match(name) or SPRINT_BRANCH.match(name):
        return None
    return ("its name matches no ticket, changelog or sprint pattern of "
            "scripts/lib/branches.py: never deleted")


def open_pr_uses(branch, open_pulls):
    """The open PRs of `open_pulls` that use `branch` as their head or base, as `#<n> (head)`
    texts: deleting it would close or retarget them."""
    return [f"#{pull.get('number')} ({role})" for pull in open_pulls
            for field, role in (("headRefName", "head"), ("baseRefName", "base"))
            if pull.get(field) == branch]


def judge_cleanup_ref(branch, heads, tip, open_pulls):
    """Prove that `branch` may be deleted: `heads` maps the head SHA of each merged PR of it to
    that PR's number, `tip` is the tip origin has for it (None: none), and `open_pulls` lists
    the open PRs. Return (outcome, why): "delete" when its name allows it
    (`cleanup_refusal`), its tip is the head of one of those merged PRs and no open PR uses it,
    "gone" when origin no longer has it (a rerun counts it as done), else "kept" with why."""
    refusal = cleanup_refusal(branch)
    if refusal:
        return "kept", refusal
    if tip is None:
        return "gone", "origin no longer has it"
    if not heads:
        return "kept", "no merged PR"
    if tip not in heads:
        numbers = ", ".join(f"#{number}" for number in sorted(set(heads.values()), key=str))
        return "kept", f"its tip {tip[:12]} moved off the head of merged PR {numbers}"
    uses = open_pr_uses(branch, open_pulls)
    if uses:
        return "kept", f"open PR {', '.join(uses)} uses it"
    return "delete", f"head of merged PR #{heads[tip]}"


def sprint_cleanup_plan(sprint_pr, reads):
    """The refs the merged sprint PR `sprint_pr` (a dict with `number`, `headRefName`,
    `headRefOid` and `state`) cleans, each judged by `judge_cleanup_ref`: every head of a PR
    merged into its sprint branch (its tickets, the lettered heads of split tickets, its
    changelog head), sorted, then the sprint branch itself, leased on the sprint PR's head.
    Return one dict per ref: `branch`, `sha` (origin's tip, None when unread or gone), `pr`,
    `outcome` ("delete", "gone", "kept" or "failed") and `why`. A ref whose name is refused
    is kept without reading origin. Raise CleanError, reading nothing, for a PR whose head is
    not a sprint branch or that did not merge: its tickets have not closed."""
    head, number = sprint_pr.get("headRefName") or "", sprint_pr.get("number")
    if not SPRINT_BRANCH.match(head):
        raise CleanError(f"PR #{number} has the head {head!r}, not a sprint branch "
                         "(feat/sprint-<N>-<slug>): a sprint cleanup cleans nothing for it")
    if sprint_pr.get("state") != "MERGED":
        raise CleanError(f"sprint PR #{number} did not merge: its sprint's branches stay")
    merged = reads.merged_into(head)
    open_pulls = reads.open_pulls()
    heads = {}
    for pull in merged:
        shas = heads.setdefault(pull.get("headRefName") or "", {})
        if pull.get("state") == "MERGED":
            shas[pull.get("headRefOid")] = pull.get("number")
    chosen = sorted(item for item in heads.items() if item[0] != head)
    chosen.append((head, {sprint_pr.get("headRefOid"): number}))
    plan = []
    for branch, shas in chosen:
        refusal = cleanup_refusal(branch)
        if refusal:
            plan.append({"branch": branch, "sha": None, "pr": None, "outcome": "kept",
                         "why": refusal})
            continue
        tip, problem = reads.remote_tip(branch)
        if problem:
            # The hand command leases on the one merged head the tip must equal, if one.
            plan.append({"branch": branch, "sha": None, "pr": None, "outcome": "failed",
                         "why": f"origin could not be read: {problem}",
                         "lease": next(iter(shas)) if len(shas) == 1 else None})
            continue
        outcome, why = judge_cleanup_ref(branch, shas, tip, open_pulls)
        plan.append({"branch": branch, "sha": tip, "pr": shas.get(tip), "outcome": outcome,
                     "why": why})
    return plan


def run_cleanup(plan, reads, delete, push=None):
    """With `delete`, delete each "delete" ref of `plan` with its own leased push
    (`leased_delete_outcome`), so one failure never blocks the others; a ref whose tip moved
    before its push, or that an open PR uses by then (the open PRs are read once more), is
    kept, and a push git cannot run fails that ref only. Return the entries with their
    outcomes; without `delete`, `plan` as it is."""
    results = []
    # Read the open PRs again just before the deletes: one opened since the plan would be
    # closed by the delete, and the lease does not see it, since the tip did not move.
    late = (reads.open_pulls() if delete and any(entry["outcome"] == "delete" for entry in plan)
            else [])
    for entry in plan:
        uses = open_pr_uses(entry["branch"], late) if entry["outcome"] == "delete" else []
        if uses:
            entry = dict(entry, outcome="kept", why=f"open PR {', '.join(uses)} uses it")
        elif delete and entry["outcome"] == "delete":
            try:
                outcome, why = leased_delete_outcome(entry["branch"], entry["sha"], push=push,
                                                     read_tip=reads.remote_tip)
            except OSError as error:
                # git itself could not run: record it and go on, so the record keeps what
                # the run did before.
                outcome, why = "failed", f"`git push` could not run ({error.strerror or error})"
            entry = dict(entry, outcome="kept" if outcome == "moved" else outcome, why=why)
        results.append(entry)
    return results


def cleanup_status(results):
    """1 when a ref could not be deleted or proved (a "failed" outcome), else 0."""
    return 1 if any(entry["outcome"] == "failed" for entry in results) else 0


# The first line of a cleanup record, so a later run can find the comment it posted.
CLEANUP_MARKER = "<!-- agents-clean: sprint cleanup of {branch} -->"
# The account GITHUB_TOKEN writes as: only its comment counts as an earlier record.
CLEANUP_AUTHOR = "github-actions[bot]"


def restore_command(branch, sha):
    """The push that restores the deleted `branch` at `sha`."""
    return f"git push origin {sha}:refs/heads/{branch}"


def record_needed(results):
    """Whether a run changed something worth a record on the sprint issue: a ref deleted, or a
    delete that failed. A rerun that finds every ref gone needs none."""
    return any(entry["outcome"] in ("deleted", "failed") for entry in results)


def _named(entry):
    sha = f" at `{entry['sha'][:12]}`" if entry.get("sha") else ""
    return f"- `{entry['branch']}`{sha}: {entry['why']}"


def _leased(entry):
    return " ".join(leased_delete(entry["branch"], entry.get("sha") or entry.get("lease")))


def cleanup_record(sprint_pr, results):
    """The Markdown record of a cleanup run, for the job summary and the sprint issue: each
    deleted ref with its SHA and restore command, each ref still to delete with its leased
    command (a run without delete), each ref already gone, each kept ref with its reason, and
    each failed delete with the leased command to run by hand."""
    branch = sprint_pr.get("headRefName") or ""
    lines = [CLEANUP_MARKER.format(branch=branch),
             f"### Branch cleanup of `{branch}` (sprint PR #{sprint_pr.get('number')})"]
    groups = {outcome: [entry for entry in results if entry["outcome"] == outcome]
              for outcome in ("deleted", "delete", "gone", "kept", "failed")}
    if groups["deleted"]:
        lines += ["", "Deleted, each restorable with its command or the PR's Restore branch "
                  "button:", "", "| Branch | SHA | Restore |", "|---|---|---|"]
        lines += [f"| `{entry['branch']}` | `{entry['sha']}` | "
                  f"`{restore_command(entry['branch'], entry['sha'])}` |"
                  for entry in groups["deleted"]]
    if groups["delete"]:
        lines += ["", "To delete, each leased on its tip (this run deleted nothing):", ""]
        lines += [f"- `{entry['branch']}`: `{_leased(entry)}`" for entry in groups["delete"]]
    if groups["gone"]:
        lines += ["", "Already gone, counted as done:", ""]
        lines += [_named(entry) for entry in groups["gone"]]
    if groups["kept"]:
        lines += ["", "Kept:", ""] + [_named(entry) for entry in groups["kept"]]
    if groups["failed"]:
        lines += ["", "Not deleted: the delete failed or origin could not be read; delete each "
                  "by hand with its leased command once origin can be read:", ""]
        lines += [_named(entry) + (f"; by hand: `{_leased(entry)}`"
                                   if entry.get("sha") or entry.get("lease") else "")
                  for entry in groups["failed"]]
    if not results:
        lines += ["", "Nothing to clean."]
    return "\n".join(lines) + "\n"


def clean_merged_sprint(sprint_pr, reads, delete=True, push=None):
    """Plan, run and record the cleanup of the merged sprint PR `sprint_pr`; return (status,
    results, record): status 1 when a ref could not be deleted or proved (`cleanup_status`),
    and the record of `cleanup_record`."""
    results = run_cleanup(sprint_cleanup_plan(sprint_pr, reads), reads, delete, push=push)
    return cleanup_status(results), results, cleanup_record(sprint_pr, results)


# The cleanup workflow (#1494, `.github/workflows/sprint-cleanup.yml`) runs `--ci`, which reads
# the event GitHub passes and cleans only under `remote_cleanup: ci`.
CI_CLEANUP = "ci"


def sprint_base(base):
    """Whether a sprint PR into `base` integrates its sprint: `dev` or a `proto/*` branch."""
    return base == "dev" or bool(PROTOTYPE_BRANCH.match(base or ""))


def sprint_pr_from_event(pull):
    """The `pull_request` of a `pull_request_target` payload in gh's field names, which the
    cleanup library takes: `merged` true is state MERGED, `head.ref` is headRefName."""
    head, base = pull.get("head") or {}, pull.get("base") or {}
    return {"number": pull.get("number"), "headRefName": head.get("ref") or "",
            "headRefOid": head.get("sha") or "", "baseRefName": base.get("ref") or "",
            "state": "MERGED" if pull.get("merged") is True else str(pull.get("state")).upper(),
            "body": pull.get("body") or ""}


def ci_cleanup_event(event_name, payload, remote_cleanup):
    """What the cleanup workflow does for event `event_name` with `payload`, the project's
    `remote_cleanup` being `remote_cleanup`: ("sprint", the sprint PR in gh's field names, why)
    for a sprint PR (a `feat/sprint-<N>-*` head of this repository) merged into `dev` or
    `proto/*`; ("sweep", whether to delete, why) for a dispatch (deleting only with its input
    `delete` true) or the schedule (listing only); else ("skip", None, why)."""
    if remote_cleanup != CI_CLEANUP:
        return "skip", None, (f"remote_cleanup is {remote_cleanup!r}, not 'ci': this workflow "
                              "deletes nothing")
    if event_name == "schedule":
        return "sweep", False, "The weekly sweep lists what is left and deletes nothing."
    if event_name == "workflow_dispatch":
        delete = (payload.get("inputs") or {}).get("delete") in (True, "true")
        return "sweep", delete, ("The sweep deletes each ref it lists (started with delete: "
                                 "true)." if delete else "The sweep lists what is left and "
                                 "deletes nothing (started without delete: true).")
    if event_name != "pull_request_target":
        return "skip", None, f"the event {event_name or 'none'} cleans nothing"
    pull = payload.get("pull_request") or {}
    number = pull.get("number")
    if payload.get("action") != "closed":
        return "skip", None, f"PR #{number}: {payload.get('action')!r} is not a close"
    if pull.get("merged") is not True:
        return "skip", None, f"PR #{number} was closed without merging: its branches stay"
    sprint_pr = sprint_pr_from_event(pull)
    head, base = sprint_pr["headRefName"], sprint_pr["baseRefName"]
    if not SPRINT_BRANCH.match(head):
        return "skip", None, (f"PR #{number} has the head {head!r}, not a sprint branch "
                              "(feat/sprint-<N>-<slug>): its branches go when its sprint PR "
                              "merges")
    if not sprint_base(base):
        return "skip", None, (f"sprint PR #{number} merged into {base!r}, not dev or proto/*: "
                              "its sprint is not integrated")
    head_repo = ((pull.get("head") or {}).get("repo") or {}).get("full_name")
    base_repo = ((pull.get("base") or {}).get("repo") or {}).get("full_name")
    if head_repo != base_repo:
        return "skip", None, (f"sprint PR #{number} comes from the fork {head_repo!r}: origin "
                              "has none of its branches")
    return "sprint", sprint_pr, f"Sprint PR #{number} ({head}) merged into {base}: cleaning."


def sweep_sprint_prs(reads):
    """The merged sprint PRs of each closed sprint that left a branch on origin, for the sweep:
    each sprint branch on origin, and the sprint branch each ticket or changelog head on origin
    has a PR into. A sprint counts as closed when a PR of its branch merged into `dev` or
    `proto/*`; the newest such PR is taken. Return (the sprint PRs by branch, a note for each
    sprint still open)."""
    sprints = set()
    for branch, _ in reads.origin_heads():
        if SPRINT_BRANCH.match(branch):
            sprints.add(branch)
        elif ticket_kind(branch) == "sprint" or CHANGELOG_BRANCH.match(branch):
            sprints.update(pull.get("baseRefName") for pull in reads.head_pulls(branch)
                           if SPRINT_BRANCH.match(pull.get("baseRefName") or ""))
    found, notes = [], []
    for sprint in sorted(sprints):
        merged = [pull for pull in reads.head_pulls(sprint) if pull.get("state") == "MERGED"
                  and sprint_base(pull.get("baseRefName"))]
        if merged:
            found.append(max(merged, key=lambda pull: pull.get("number") or 0))
        else:
            notes.append(f"{sprint}: no PR of it merged into dev or proto/*, so its sprint is "
                         "still open: none of its branches is swept")
    return found, notes


class GitHubIssues:
    """The sprint issue reads and comment writes of the cleanup workflow, through `gh` with the
    token it takes from GH_TOKEN; `{owner}/{repo}` is the repository `gh` resolves (GH_REPO).
    A comment's text goes on stdin. A failed call raises CleanError. `run` is
    `subprocess.run`, which a test replaces."""

    def __init__(self, run=subprocess.run):
        self.run = run

    def _gh(self, *args, body=None):
        what = f"`gh {' '.join(args[:3])}`"
        try:
            result = self.run(["gh", *args], capture_output=True, text=True, check=False,
                              input=None if body is None else json.dumps({"body": body}))
        except OSError as error:
            raise CleanError(f"`gh` could not run ({error.strerror or error})") from None
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            raise CleanError(f"{what} failed ({detail[-1] if detail else 'no output'})")
        return result.stdout

    def issue_body(self, number):
        try:
            return json.loads(self._gh("issue", "view", str(number), "--json", "body"))["body"]
        except (ValueError, KeyError, TypeError):
            raise CleanError(f"`gh issue view {number}` printed no body") from None

    def find_comment(self, number, marker):
        """(id, body) of the first comment on issue `number` that the workflow's own account
        (`CLEANUP_AUTHOR`) wrote and that opens with `marker`, or None: a marker copied into
        another author's comment is never edited."""
        ids = self._gh("api", "--paginate", f"repos/{{owner}}/{{repo}}/issues/{number}/comments",
                       "--jq", f".[] | select(.user.login == {json.dumps(CLEANUP_AUTHOR)} and "
                       f"(.body | startswith({json.dumps(marker)}))) | .id")
        first = next((line.strip() for line in ids.splitlines() if line.strip()), None)
        if first is None:
            return None
        body = self._gh("api", f"repos/{{owner}}/{{repo}}/issues/comments/{first}", "--jq",
                        ".body")
        return int(first), body

    def create_comment(self, number, body):
        self._gh("api", "--method", "POST", f"repos/{{owner}}/{{repo}}/issues/{number}/comments",
                 "--input", "-", body=body)

    def edit_comment(self, comment_id, body):
        self._gh("api", "--method", "PATCH",
                 f"repos/{{owner}}/{{repo}}/issues/comments/{comment_id}", "--input", "-",
                 body=body)


def sprint_issue_of(sprint_pr, issues, repository, out=print):
    """The issue the sprint PR closes whose `**Sprint branch**:` line names its head, or
    None. A number that cannot be read (a PR, a missing issue) is skipped with a warning."""
    head = sprint_pr.get("headRefName")
    for number in closing_refs(sprint_pr.get("body") or "", repository).tickets:
        try:
            body = issues.issue_body(number)
        except CleanError as error:
            out(f"::warning::Sprint PR #{sprint_pr.get('number')} closes #{number}, which "
                f"could not be read as an issue ({error}): skipped.")
            continue
        match = SPRINT_ISSUE_LINE.search(body or "")
        if match and match.group(1) == head:
            return number
    return None


def post_cleanup_record(sprint_pr, record, issues, repository, out):
    """Put `record` on the sprint issue as one comment: a new one, or, when an earlier run
    posted one (its first line is the record's marker), that comment with this record added,
    so every deleted ref keeps its restore command. Without a sprint issue, warn."""
    number = sprint_issue_of(sprint_pr, issues, repository, out)
    if number is None:
        out(f"::warning::Sprint PR #{sprint_pr.get('number')} closes no issue whose "
            f"**Sprint branch**: line names {sprint_pr.get('headRefName')}: the record is in "
            "the job summary only.")
        return
    marker, _, rest = record.partition("\n")
    found = issues.find_comment(number, marker)
    if found is None:
        issues.create_comment(number, record)
        out(f"Posted the record on sprint issue #{number}.")
        return
    comment_id, body = found
    issues.edit_comment(comment_id, body.rstrip("\n") + "\n\n" + rest)
    out(f"Added the record to comment {comment_id} on sprint issue #{number}.")


def ci_cleanup(event_name, payload, remote_cleanup, reads, out=print, push=None, issues=None,
               summary=None, repository=None):
    """Run the cleanup workflow's job for one event (`ci_cleanup_event`): log why, clean the
    merged sprint or sweep every closed one, write each record to `summary` (the job summary)
    and, for a run that deleted or failed to delete a ref, to its sprint issue
    (`post_cleanup_record`, with `issues`), and return 1 when a ref could not be deleted or
    proved, else 0."""
    action, value, why = ci_cleanup_event(event_name, payload, remote_cleanup)
    out(why)
    if action == "skip":
        return 0
    if action == "sprint":
        sprint_prs, delete = [value], True
    else:
        sprint_prs, notes = sweep_sprint_prs(reads)
        delete = value
        for note in notes:
            out(note)
        if not sprint_prs:
            out("No closed sprint has a branch left on origin: nothing to sweep.")
            return 0
    status = 0
    for sprint_pr in sprint_prs:
        result, results, record = clean_merged_sprint(sprint_pr, reads, delete=delete,
                                                      push=push)
        out(record)
        if summary is not None:
            summary(record)
        if delete and issues is not None and record_needed(results):
            post_cleanup_record(sprint_pr, record, issues, repository, out)
        for entry in results:
            if entry["outcome"] == "failed":
                out(f"::error::Could not delete {entry['branch']}: {entry['why']}; "
                    + (f"delete it by hand from the main checkout with `{_leased(entry)}`"
                       if entry.get("sha") or entry.get("lease") else
                       "read its tip with `git ls-remote origin refs/heads/"
                       f"{entry['branch']}` and delete it by hand, leased on that tip"))
        status = max(status, result)
    return status


def ci_git_env(environ):
    """The git configuration, as GIT_CONFIG_* variables, that lets git push with GH_TOKEN
    through a credential helper that reads it when git asks, as Release Publishing does
    (template ADR 0052): the token is never on a command line or in .git/config."""
    if not environ.get("GH_TOKEN"):
        return {}
    helper = ('!f() { test "$1" = get || return 0; echo username=x-access-token; '
              'echo "password=$GH_TOKEN"; }; f')
    return {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "credential.helper",
            "GIT_CONFIG_VALUE_0": "", "GIT_CONFIG_KEY_1": "credential.helper",
            "GIT_CONFIG_VALUE_1": helper, "GIT_TERMINAL_PROMPT": "0"}


def append_summary(path):
    """A writer that appends each record to the job summary file `path`, or None."""
    if not path:
        return None

    def write(record):
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(record + "\n")
    return write


def ci_main(environ, root, reads=None, issues=None, push=None, out=print):
    """The `--ci` entry of the cleanup workflow: read the event GitHub passes
    (GITHUB_EVENT_NAME, GITHUB_EVENT_PATH) and `remote_cleanup` from the checkout `root`'s
    config, run `ci_cleanup` with the live reads (the token from GH_TOKEN) unless a test passes
    its own, and fail with an `::error::` line naming what could not be read."""
    try:
        try:
            payload = json.loads(Path(environ.get("GITHUB_EVENT_PATH") or "").read_text(
                encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise CleanError(f"the event payload (GITHUB_EVENT_PATH) could not be read: "
                             f"{error}") from None
        if not isinstance(payload, dict):
            raise CleanError("the event payload (GITHUB_EVENT_PATH) is no JSON object")
        if reads is None:
            os.environ.update(ci_git_env(environ))
            reads, issues = GitHubReads(), GitHubIssues()
        return ci_cleanup(environ.get("GITHUB_EVENT_NAME") or "", payload,
                          read_config(str(root)).get("remote_cleanup"), reads, out=out,
                          push=push, issues=issues,
                          summary=append_summary(environ.get("GITHUB_STEP_SUMMARY")),
                          repository=environ.get("GITHUB_REPOSITORY"))
    except CleanError as error:
        out(f"::error::The sprint cleanup stopped: {error}")
        return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true",
                      help="prune missing worktree entries and remove the merged worktrees and "
                           "branches (default: dry run)")
    mode.add_argument("--check", action="store_true",
                      help="change nothing; exit 1 naming each leftover of agent work")
    mode.add_argument("--remote", action="store_true",
                      help="list the merged ticket heads on origin with one leased delete "
                           "command each; change nothing without --delete")
    mode.add_argument("--ci", action="store_true",
                      help="the sprint cleanup workflow's job: act on the GitHub event "
                           "(GITHUB_EVENT_NAME, GITHUB_EVENT_PATH) under remote_cleanup ci")
    parser.add_argument("--sprint", type=int, metavar="ISSUE",
                        help="with --remote, only the heads of PRs into the sprint branch that "
                             "this sprint issue's **Sprint branch**: line names")
    parser.add_argument("--delete", action="store_true",
                        help="with --remote, delete each listed head on origin, leased on its "
                             "listed tip (a remote ref delete: the maintainer confirms it)")
    args = parser.parse_args(argv)
    if args.sprint is not None and not args.remote:
        parser.error("--sprint needs --remote")
    if args.delete and not args.remote:
        parser.error("--delete needs --remote")
    # Names that are not valid UTF-8 are carried as surrogates: print them escaped, never crash.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    if args.ci:
        return ci_main(os.environ, os.getcwd())
    try:
        if args.remote:
            return remote(sprint=args.sprint, delete=args.delete,
                          cleanup=read_config(worktrees()[0]["path"]).get("remote_cleanup"))
        if args.check:
            return check(os.path.realpath(git("rev-parse", "--show-toplevel").strip()))
        return run(args.apply)
    except CleanError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
