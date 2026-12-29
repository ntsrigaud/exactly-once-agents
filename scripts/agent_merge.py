#!/usr/bin/env python3
"""Verified agent merges (template ADRs 0007 and 0008).

Merges one pull request only if every gate holds, then records the gates on the PR:

  1. route      allowed by delivery_mode: nothing in supervised; ticket → sprint and the sprint
                changelog in delegated (template ADR 0011: docs/sprint-<N>-changelog → its
                sprint, CHANGELOG.md only; refused while sprint_changelog_pr is false, and any
                PR refused while it is not a boolean); also sprint → proto/<name> in prototype.
                Never dev, main. The hotfix lane's PRs (template ADR 0043) are refused in every
                mode with a refusal that names them: a hotfix/X.Y.Z-<slug> PR, the back-merge
                (main or chore/hotfix-X.Y.Z-into-dev → dev), and the catch-up dev → sprint
  2. pause      no open issue carries the agents-paused label
  3. protected  no changed file, and no old path of a renamed file, is under protected_paths
                (agent rules, CI). Absent or null is the template default; a value that is
                not a list of non-empty path strings, or an entry that can never match a
                changed path (blank, a leading /, an empty, . or .. segment), refuses every
                PR; a leading ./ is ignored; [] protects nothing. One exception (template ADR
                0051): a ticket PR into a sprint branch, in delegated or prototype mode, whose
                only protected change is .agents/config.json passes when the parsed file at its
                merge base and at its head differ only in SAFE_CONFIG_KEYS (added, removed, or
                changed top-level keys). Any other key, a duplicate key, unparsable JSON, a
                rename, an unreadable file, a file that is not a regular blob (a symlink) at
                either side, a safe key value that turns its check off, a head behind its base,
                a file list that differs from the compare at the head, or protected_paths
                naming the file itself refuses, naming the cause. The compare reads the
                base tip's sha, pinned, and the merge is refused when the base no longer
                points at it right before merging (#512)
  3b. rules     no live ruleset on the base restricts updates where the mode delegates the merge
                (`scripts/lib/branches.py`, as `scripts/governance_check.py` checks it); the
                refusal names the ruleset file to apply. Unreadable rules refuse. With
                rulesets set to unavailable (a plan without rulesets, #226) it passes as not
                applicable without reading them; any value but available or unavailable refuses
  4. state      open, not a draft, GitHub merge state CLEAN. While GitHub reports UNKNOWN (it
                computes the state again for 20 to 160 seconds after the base moves), the
                helper prints that it waits and reads the whole PR again, at most STATE_READS
                times STATE_WAIT_SECONDS apart, running gates 1 to 4 on each read; the gates
                after it judge the last read. Any other state refuses at once
  5. checks     every check on the current head SHA completed and passed. A check is one job
                of one workflow for one event, and the newest run of that key wins (#541): a
                re-run, or the new run of a reopened PR or an edited PR body, supersedes the
                older run of its event, while a push run and a pull_request run stay two checks
                and each must pass. A skipped or neutral entry proves nothing, so it never
                supersedes an entry that did not pass. Every page of the check runs is read, and
                the head's runs (`actions/runs?head_sha=`) give each check suite its workflow
                and event; a failed, malformed, or partial read of either refuses. A check
                outside those runs is its own check, keyed by check suite and name. When
                `Universal Quality Gate` has entries on the head and each is skipped or neutral,
                no gate ran, so it refuses (template ADR 0055): a skip of the `pull_request` run
                with no push run behind it. A head with no such entry is not touched: a project
                may have no such job
  6. current    the head contains the latest base (otherwise: rebase first), or, on a sprint
                base with max_behind_commits above 0 (default 0: always rebase first), is behind
                it while the paths changed on the base since the PR's merge base (rename old
                paths included) are disjoint from the PR's: no shared_paths entry changed by
                either side, no file changed by both outside merge_overlap_exempt, and a base
                file list under GitHub's compare cap; and at most max_behind_commits PRs were
                merged into the base since that merge base (template ADR 0022): each merge
                commit on the base's first-parent line is one PR, each other commit on it
                counts once per PR merged into the base that GitHub links to it (squash and
                rebase merges), and a commit linked to no such PR counts as one. Over that
                count, a passed merge check (#1244) stands for the rebase: the newest
                completed dispatched run of ci.yml among the last MERGE_CHECK_WINDOW, named
                at dispatch for the PR and a merge, whose gate job's notice (#1621) names the
                PR and its current head, which must have succeeded, record exactly one merge
                check notice, name the merge of the run's name, a merge commit whose
                parents are the tested base and the head, run a ci.yml commit with the tested
                base's .github tree and GATE_KEYS, and have tested a base on the base branch at
                most max_behind_commits merged PRs behind its tip. A PR that changes .github/
                or .agents/config.json takes no merge check
  6b. tip       only for a PR merged while behind (gate 6): the newest conclusive push-triggered
                Quality Gate (ci.yml) on the sprint base passed, and at most
                max_unverified_merges (default 3) merges landed on the base since that run's
                commit; cancelled, skipped, stale, and unfinished runs prove nothing. Gate
                `tip` also validates max_behind_commits on every merge into a sprint base, behind
                or not: an invalid value refuses
  7. review     the newest verdict is APPROVE for the current head SHA: a REVIEW-VERDICT the policy
                hook recorded when a reviewer agent posted it (template ADRs 0014 and 0063); no
                other line counts, and without a recorded verdict the maintainer merges the PR by
                hand. A verdict for an earlier head covers the
                current head when both carry the identical patch against the base (a rebase that
                changed nothing); any git error during that comparison refuses
  7b. criteria  that same verdict carries the Reviewer's own table (#1165; `agent-delivery`
                Section 3 states the line format): for every criterion id (`scripts/lib/
                acceptance.py`) of each ticket the PR body closes (`Closes #<n>`, read with
                `scripts/lib/closing.py`, PR Hygiene's reader: `owner/repo#<n>` and issue URLs
                of this repository too, fences skipped), a MET answer and no other answer for
                that id, and a MET answer for the story: a row of the strict table
                `| Criterion | Result | Evidence |` (#1771, `scripts/lib/verdicts.py`) or a
                plain `AC<n>: MET` line of a verdict posted before it; an omitted id, a PARTIAL
                or NOT MET answer, no `STORY: MET`, or a MET row with an empty Evidence cell
                refuses, naming each id and what is missing. The table is read only from
                the verdict gate 7 accepted, never from another comment (template ADRs 0014
                and 0063); when a record of that APPROVE on its head is void, the record ties
                no comment to the clean session, so every APPROVE on that head must pass, else
                it refuses naming the void record and the comment (#1735). Skipped with a note for a sprint, changelog, or release PR (by head
                and base, as PR Hygiene exempts them), a PR that closes no issue, and tickets
                without criterion ids; a ticket that cannot be read refuses, and so does a
                closing reference to another repository, naming it (#1337)
  8. iterations at most max_review_iterations CHANGES verdicts (otherwise: the maintainer decides),
                counted by `changes_rounds` of `scripts/lib/verdicts.py`: a body-only round,
                marked `REVIEW-SCOPE: body` and followed by a verdict on the same head, is none
                (#1790)
  9. size       ticket PRs change at most max_pr_lines code lines: additions plus deletions of
                files that are neither tests nor matched by a pr_size_exclude glob (default
                ["**/*.md", "docs/**"]; [] counts every non-test file); an invalid
                pr_size_exclude refuses every merge. Over the cap, pr_size_moves (#1330;
                default once) reads git's move detection on the diff from the merge base,
                limited to the counted paths: once counts a moved line on its added side
                only, free not at all, twice as both (git is not read): moved lines are
                subtracted from the payload's count, which only goes down. A git error, a
                parse that disagrees with --numstat, or git totals in the counted paths that
                differ from the payload's (a file local gitattributes make binary) refuses
                naming it; an invalid pr_size_moves refuses every merge
  10. attribution  no AI co-author trailer or "Generated with" line, and no commit author that
                is an AI identity (AGENTS.md §8; scripts/pr_checks.py, a required check, also
                checks committers); subjects: no non-merge commit subject is longer than
                commit_subject_max (default 75); one longer than commit_subject_target
                (default 70) passes with a warning naming the commit. Unlike pr_checks.py, a
                range with a merge commit is still checked: the PR payload has no parents, and
                a subject alone must not waive the rule for the whole range
  11. integrity the shared git directory and the main checkout's trust roots are as expected
                (template ADR 0070, decision 3; #1720), run last, right before the merge, with
                the integrity core (`.agents/policy/integrity.py`) on the main checkout of the
                git directory the helper runs from, which must be the checkout that holds the
                helper, else it refuses naming both: (a) no non-sample hook and (b) no program
                key in the shared git directory, then the main checkout must have the branch
                the Lead's code comes from checked out (a ticket or changelog PR's base sprint
                branch; a sprint PR's head sprint branch, never `proto/<name>`), else it
                refuses naming the `git -C <main checkout> switch <branch>`; E is origin's tip
                of that branch (`git ls-remote`, 10 s), and a failed or timed-out ls-remote
                refuses (fail closed); HEAD must be E (else `next:` names the Lead's pull),
                and (c) the protected files and code directories match E and (d) no role was
                launched while a Claude Code subagent ran, since the sprint's start (the first
                line of the branch's reflog; every record when there is none). Each finding
                is named; any one refuses. The Lead's pull and `git fsck` before the merge are
                `agent-delivery` Section 11 (template ADR 0074)

Usage: scripts/agent_merge.py <pr-number> [--dry-run] [--config PATH] [--verdict-record PATH]
                              [--decision-log PATH]
       scripts/agent_merge.py <pr-number> --criteria

`--criteria` (#1850) runs gate 7b alone, in any delivery mode, `supervised` included, and on a PR
that changes protected paths, where the merge never reaches it: it reads the PR and the tickets
it closes, compares the newest verdict's table, whatever its word, with their ids, and exits 1
naming each omitted or unmet id (or a PR without a verdict), else 0. It reads no verdict record,
runs no other gate, and writes nothing, not even a decision line.

A PR merged while behind still needs a verdict for its current head (gate 7): no review is
skipped, only the rebase.

A dry run that refuses ends with one `next:` line naming the next action (#700): `next: rebase`
for gate `current`, or `next: python3 scripts/verify_merge.py <pr>` when only the count refused
and no passed merge check covers the head and a base within the cap, `next: wait for the
sprint tip` for gate `tip`, `next: review <sha>` for gate `review`, `next: fix CI` for gate
`checks`; NEXT_ACTIONS maps the other gates.

The verdict record defaults to `agents/verdicts.jsonl` under the git common directory, which the
policy hook writes and every worktree shares. A recorded verdict does not count when every
record of it is void, or names a session with a `deny_redo` record in the agent records
(`.agents/state/agent_records.jsonl` in the main checkout, or `AGENT_RECORDS_FILE`): the
Reviewer re-ran a denied command, and gate `review` asks for a fresh Reviewer (#1638). With
`agent_records` on (the default), an agent records file that is missing or cannot be read
refuses a recorded verdict, naming the file, instead of reading as a history without a
`deny_redo` record (#1735). Every
run appends its decision (merged, queued,
unknown, refused, or dry-run; PR, head, reason, time) as one JSON line to
`agents/merge-decisions.jsonl` there.

After `gh pr merge` the helper reads the PR back (#759), at most MERGE_READS times
MERGE_WAIT_SECONDS apart, since GitHub can answer before the PR shows merged or after only
queueing it. Only MERGED at the checked head logs `merged`, posts the audit comment, and prints
MERGED; a PR still open with auto-merge is `queued`, anything else `unknown` with the state read,
and both exit 1. Nothing is logged between the merge and the read-back, so a run that dies there
claims nothing and the next run reads the state (gate `state` refuses a merged PR).

After MERGED it prints one `HEAD` line about the head branch (#786): the one delete command of
the head, leased at the merged head (#1478), with who runs it left to `agent-delivery` Section
9, Remote ticket heads (#1509; AGENTS.md Section 5: every remote delete is confirmed), only when
the head is a sprint ticket branch, origin still has it at the merged head, and no other open
PR uses it; otherwise why it is kept. It never deletes a branch:
`scripts/agents_clean.py --remote` lists every merged ticket head with one leased delete
command each. With `remote_cleanup` set to `sprint_batch` in .agents/config.json (default
`per_pr`), it prints no per-PR command and reads nothing: the head waits for the sprint's
`scripts/agents_clean.py --remote --delete --sprint <sprint issue>` step, one leased delete per
head, which the Integrator lists with `--remote --sprint <sprint issue>` (#1092); who runs it:
`agent-delivery` Section 9, Remote ticket heads. With `ci` (#1494), it reads nothing either: the
head is deleted by `.github/workflows/sprint-cleanup.yml` when the maintainer merges the sprint
PR, and the line names the sweep and that command only as fallbacks.

The merge uses `--match-head-commit`, so GitHub refuses it if the branch moved after the gates ran.
With the config exception, the helper also reads the base tip again just before the merge and
refuses when it moved from the sha the check compared; the window left is that read to the merge.
This script is a gate for agents, not a security boundary: the boundary is the branch rulesets on
`main`, `dev`, and sprint branches and an agent identity without admin rights.
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.branches import (  # noqa: E402
    CHANGELOG_BRANCH, PROTOTYPE_BRANCH, SETUP_STEP, SPRINT_BRANCH, SPRINT_ID, expected_rules,
    hotfix_lane, restricting_rulesets, ruleset_file, rulesets_available, ticket_kind)
from lib.acceptance import parse as criteria_of  # noqa: E402
# The one reader of the tickets a PR closes and of its exemption, shared with
# scripts/pr_checks.py (#1337).
from lib import closing  # noqa: E402
# Every `gh` call runs through the shared helper (#1620); without a deadline, a rate limit
# refuses at once.
from lib import commands  # noqa: E402
from lib.patch_identity import GIT_OPTIONS, GitError, identical_patch, run_git  # noqa: E402
# The one reader of verdict lines and the criterion table, shared with scripts/flow_metrics.py
# (#1158); scripts/model_route.py reads REVIEWED_HEAD from this module.
from lib.verdicts import (  # noqa: E402
    APPROVE, COMMENT, MET, REVIEW, REVIEWED_HEAD, STORY, changes_rounds, parse as verdict_in,
    table_answers, table_rows)

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / ".agents" / "config.json"
CHANGELOG_FILE = "CHANGELOG.md"
MODES = ("supervised", "delegated", "prototype")
PAUSE_LABEL = "agents-paused"
DEFAULT_MAX_REVIEW_ITERATIONS = 3
# The agents' own rules and CI (template ADR 0008), this helper with the library its review
# gate imports (template ADR 0014), and the Cursor, Grok Build, and Neo hook files that wire in
# the command policy (#769). `scripts/install.sh` reads this name and adds each entry to every
# project's protected_paths (#229).
REQUIRED_PROTECTED_PATHS = (".github/", ".agents/", ".claude/", "AGENTS.md", "CLAUDE.md",
                            "GEMINI.md", "CODEOWNERS", "scripts/agent_merge.py", "scripts/lib/",
                            ".cursor/", ".grok/", ".neo/")
# The template config's default: the required entries, the installer, the PR Hygiene script
# (template ADR 0025), the Reviewer's base check (template ADR 0026), the scripts Release
# Publishing runs with contents: write (template ADR 0052), the scripts that report whether CI
# passed (#562), the script CI runs with sudo (#685), the launcher that binds a role to a
# session (template ADR 0063), the script the sprint cleanup job runs with contents: write
# (#1562), and the job-log reader the read-only allowlist runs as a whole line (#1714). Used
# when a config has no protected_paths (#343); a project's list replaces it (template ADR
# 0027).
DEFAULT_PROTECTED_PATHS = REQUIRED_PROTECTED_PATHS + (
    "scripts/install.sh", "scripts/install_migrations.json", "scripts/pr_checks.py",
    "scripts/review_base.py", "scripts/release_publish.py", "scripts/release_notes.py",
    "scripts/release_tag.py", "scripts/tip_status.py", "scripts/pr_wait.py",
    "scripts/ci_tools.sh", "scripts/agent_launch.py", "scripts/agents_clean.py",
    "scripts/job_log.py")
# Every earlier template default, oldest first: 0.18.0, then installs from dev since #332, the
# 0.26.0 default, the 0.27.0 to 0.34.x one (#1562), and last the 0.35.0 to 0.37.x one (#1714),
# each without the runtime hook entries #769 made required. `scripts/install.sh` reads this
# name as a literal and adds the
# missing default entries to a project list equal to one of them, both sides compared without
# the required entries (template ADR 0028, #769). A change to DEFAULT_PROTECTED_PATHS appends
# the previous list here.
EARLIER_DEFAULT_PROTECTED_PATHS = (
    (".github/", ".agents/", ".claude/", "AGENTS.md", "CLAUDE.md", "GEMINI.md", "CODEOWNERS",
     "scripts/agent_merge.py", "scripts/lib/"),
    (".github/", ".agents/", ".claude/", "AGENTS.md", "CLAUDE.md", "GEMINI.md", "CODEOWNERS",
     "scripts/agent_merge.py", "scripts/lib/", "scripts/install.sh",
     "scripts/install_migrations.json", "scripts/pr_checks.py"),
    (".github/", ".agents/", ".claude/", "AGENTS.md", "CLAUDE.md", "GEMINI.md", "CODEOWNERS",
     "scripts/agent_merge.py", "scripts/lib/", "scripts/install.sh",
     "scripts/install_migrations.json", "scripts/pr_checks.py", "scripts/review_base.py"),
    (".github/", ".agents/", ".claude/", "AGENTS.md", "CLAUDE.md", "GEMINI.md", "CODEOWNERS",
     "scripts/agent_merge.py", "scripts/lib/", "scripts/install.sh",
     "scripts/install_migrations.json", "scripts/pr_checks.py", "scripts/review_base.py",
     "scripts/release_publish.py", "scripts/release_notes.py", "scripts/release_tag.py"),
    (".github/", ".agents/", ".claude/", "AGENTS.md", "CLAUDE.md", "GEMINI.md", "CODEOWNERS",
     "scripts/agent_merge.py", "scripts/lib/", "scripts/install.sh",
     "scripts/install_migrations.json", "scripts/pr_checks.py", "scripts/review_base.py",
     "scripts/release_publish.py", "scripts/release_notes.py", "scripts/release_tag.py",
     "scripts/tip_status.py", "scripts/pr_wait.py"),
    (".github/", ".agents/", ".claude/", "AGENTS.md", "CLAUDE.md", "GEMINI.md", "CODEOWNERS",
     "scripts/agent_merge.py", "scripts/lib/", "scripts/install.sh",
     "scripts/install_migrations.json", "scripts/pr_checks.py", "scripts/review_base.py",
     "scripts/release_publish.py", "scripts/release_notes.py", "scripts/release_tag.py",
     "scripts/tip_status.py", "scripts/pr_wait.py", "scripts/ci_tools.sh"),
    (".github/", ".agents/", ".claude/", "AGENTS.md", "CLAUDE.md", "GEMINI.md", "CODEOWNERS",
     "scripts/agent_merge.py", "scripts/lib/", "scripts/install.sh",
     "scripts/install_migrations.json", "scripts/pr_checks.py", "scripts/review_base.py",
     "scripts/release_publish.py", "scripts/release_notes.py", "scripts/release_tag.py",
     "scripts/tip_status.py", "scripts/pr_wait.py", "scripts/ci_tools.sh",
     "scripts/agent_launch.py"),
    (".github/", ".agents/", ".claude/", "AGENTS.md", "CLAUDE.md", "GEMINI.md", "CODEOWNERS",
     "scripts/agent_merge.py", "scripts/lib/", "scripts/install.sh",
     "scripts/install_migrations.json", "scripts/pr_checks.py", "scripts/review_base.py",
     "scripts/release_publish.py", "scripts/release_notes.py", "scripts/release_tag.py",
     "scripts/tip_status.py", "scripts/pr_wait.py", "scripts/ci_tools.sh",
     "scripts/agent_launch.py", "scripts/agents_clean.py"),
)
# template ADR 0051: the only .agents/config.json keys a ticket PR into a sprint branch may change
# without the maintainer. Each shapes text or a CI timeout, never a gate, a role, or the command
# policy. It is code, not config, so a PR cannot widen it; this file is itself protected.
CONFIG_FILE = ".agents/config.json"
SAFE_CONFIG_KEYS = ("git_scopes", "release_title_name", "release_notes_max_bullets",
                    "release_notes_max_line_length", "release_notes_max_lines",
                    "ci_timeout_minutes", "ci_setup_timeout_minutes")
# Each safe key's valid head value, and its description: a value that turns a check off (no
# scope list, a null or zero limit) needs the maintainer.
SAFE_CONFIG_VALUES = {
    "git_scopes": (lambda v: type(v) is list and bool(v)
                   and all(type(s) is str and s.strip() for s in v),
                   "a non-empty list of scope names"),
    "release_title_name": (lambda v: v is None or (type(v) is str and bool(v.strip())
                                                   and not any(c in v for c in "\r\n")),
                           "null or a one-line name"),
    "release_notes_max_bullets": (lambda v: positive_whole(v), "a positive whole number"),
    "release_notes_max_line_length": (lambda v: positive_whole(v), "a positive whole number"),
    "release_notes_max_lines": (lambda v: positive_whole(v), "a positive whole number"),
    "ci_timeout_minutes": (lambda v: positive_whole(v), "a positive whole number"),
    "ci_setup_timeout_minutes": (lambda v: positive_whole(v), "a positive whole number"),
}
# The tree entry modes of a regular file: a symlink (120000) is refused, since the contents API
# would follow it to another, unprotected file.
REGULAR_FILE_MODES = ("100644", "100755")
PASSING = {"success", "neutral", "skipped"}
UNPROVEN = {"neutral", "skipped"}  # passes, but the check did not prove the code passed
NOT_STARTED = "0001-01-01T00:00:00Z"
ACTIONS_RUN = re.compile(r"^https?://[^/]+/[^/]+/[^/]+/actions/runs/(\d+)(?:[/?#]|$)")
# Merges while behind (gate 6) and the sprint tip (gate 6b), off while max_behind_commits is 0.
# A change to a shared path by either side forces a rebase; files under an exempt prefix may
# change on both sides. A project's list replaces the default one.
DEFAULT_SHARED_PATHS = (".agents/config.json", "Makefile")
DEFAULT_MERGE_OVERLAP_EXEMPT = ("docs/",)
DEFAULT_MAX_UNVERIFIED_MERGES = 3
# GitHub lists at most 300 files in a compare; a list that long may be cut short.
COMPARE_FILE_CAP = 300
# GitHub lists at most 250 commits in a compare without pagination.
COMPARE_COMMIT_CAP = 250
# Gate `current` names the merged PRs it counted when there are at most this many.
LISTED_PRS = 5
# git's default subject for a PR merged with a merge commit.
MERGE_PR = re.compile(r"^Merge pull request #(\d+)\b")
CI_WORKFLOW = "ci.yml"
GATE_JOB = "Universal Quality Gate"  # a test keeps it equal to the job name in ci.yml
PUSH_RUN_WINDOW = 30
# A workflow run with one of these conclusions was superseded or did not run: it proves nothing.
INCONCLUSIVE = {"cancelled", "skipped", "stale"}
# A merge check (#1244): scripts/verify_merge.py dispatches ci.yml, whose gate job writes one
# notice naming the PR, the merge, the head and the base it tested (#1621). Gate `current` reads
# the newest MERGE_CHECK_WINDOW dispatched runs.
MERGE_CHECK_WINDOW = 20
MERGE_CHECK_PREFIX = "Merge check of PR #"
MERGE_CHECK = re.compile(r"^Merge check of PR #(\d+): merge ([0-9a-f]{40}) of head "
                         r"([0-9a-f]{40}) into base ([0-9a-f]{40})\.$")
# The run name ci.yml's `run-name` sets from the `pr` and `merge_sha` inputs at dispatch (a test
# keeps them equal): GitHub sets it before any job runs, so no checked-out code can forge it,
# and only a run named for the PR is read (#1244).
MERGE_CHECK_NAME = "Merge check of PR #{0} at {1}"
MERGE_CHECK_NAMED = re.compile(r"^Merge check of PR #(\d+) at ([0-9a-f]{40})$")
WORKFLOW_PATH = f".github/workflows/{CI_WORKFLOW}"
# The keys of .agents/config.json the Quality Gate reads, as in scripts/verify_merge.py (a test
# keeps them equal).
GATE_KEYS = ("lint_command", "test_command", "coverage_command", "coverage_threshold",
             "coverage_runs_tests", "ci_timeout_minutes", "ci_setup_timeout_minutes",
             "policy_skip_paths", "policy_test_paths")
SESSION = commands.Gh(etags=False)
# Gate `state` reads an UNKNOWN merge state again at most this often, this many seconds apart: 150
# seconds of waiting in all, well under a 10-minute command limit.
STATE_READS = 6
STATE_WAIT_SECONDS = 30
# After `gh pr merge`, the PR is read back at most this often, this many seconds apart (#759).
MERGE_READS = 3
MERGE_WAIT_SECONDS = 5
MERGED_FIELDS = "state,headRefOid,mergeCommit,autoMergeRequest"
TEST_PATH = re.compile(r"(^|/)(tests?/|test_[^/]*$|[^/]*_test\.[^/]+$)")
# Paths that do not count against max_pr_lines when pr_size_exclude is absent or null (#300).
DEFAULT_PR_SIZE_EXCLUDE = ["**/*.md", "docs/**"]
# How gate `size` counts a line git's move detection marks as moved (#1330): once, on its added
# side (the default, also for an absent or null key); free, not at all; twice, as an addition
# and a deletion, the count of the PR payload.
PR_SIZE_MOVES = ("once", "free", "twice")
# The colors the moved-line diff paints, set on its command line so that no user or repository
# color setting changes the parse: each counted line opens with its color's escape and sign.
MOVE_COLORS = (("old", "red"), ("new", "green"), ("oldMoved", "magenta"), ("newMoved", "cyan"),
               ("oldMovedAlternative", "magenta"), ("newMovedAlternative", "cyan"),
               ("oldMovedDimmed", "magenta"), ("newMovedDimmed", "cyan"),
               ("oldMovedAlternativeDimmed", "magenta"), ("newMovedAlternativeDimmed", "cyan"),
               ("meta", "blue"), ("frag", "blue"), ("func", "blue"), ("commit", "blue"),
               ("whitespace", "blue"))
MOVE_LINES = {b"\x1b[31m-": "deleted", b"\x1b[32m+": "added",
              b"\x1b[35m-": "moved deleted", b"\x1b[36m+": "moved added"}
# Options both diffs of the move count share, each one overriding a setting that would change
# which lines they show; blocks keeps git's minimum of 20 alphanumeric characters per moved block.
MOVE_DIFF_COMMON = ("--no-ext-diff", "--no-textconv", "--no-relative", "--find-renames",
                    "--ignore-submodules=none", "--submodule=short", "--diff-algorithm=myers")
MOVE_DIFF_OPTIONS = MOVE_DIFF_COMMON + (
    "--color=always", "--color-moved=blocks", "--color-moved-ws=no", "--ws-error-highlight=none",
    "--src-prefix=a/", "--dst-prefix=b/")
# The context both diffs run with (#1840): git's default of 3 lines, which `--numstat` and the
# PR payload's totals count. With zero context git trims the files' common tail before diffing,
# which can match a repeated line differently and count fewer changed lines. Set as
# configuration, since --unified would add a patch to the --numstat output.
MOVE_DIFF_CONTEXT = ("-c", "diff.context=3", "-c", "diff.interHunkContext=0")
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
VERDICT_RECORD = "agents/verdicts.jsonl"
# The unblock paths when no recorded reviewer verdict covers the head (template ADR 0063).
NO_REVIEWER_VERDICT = ("start a reviewer, or the maintainer merges the PR by hand "
                       "(template ADR 0063)")
# The agent records the hooks write (.agents/policy/session_records.py, RECORDS_FILE and
# ENV_FILE), read for the `deny_redo` records that void a verdict (#1638).
AGENT_RECORDS = ".agents/state/agent_records.jsonl"
AGENT_RECORDS_ENV = "AGENT_RECORDS_FILE"
# One JSON line per run, next to the verdict record; agents never write it (template ADR 0014).
MERGE_DECISIONS = "agents/merge-decisions.jsonl"
# Same pattern as scripts/pr_checks.py (a test keeps them identical).
AI_ATTRIBUTION = re.compile(
    r"^co-authored-by:.*(claude|anthropic|openai|chatgpt|gpt-[0-9]|copilot|gemini|codex|cursor|devin|aider)|generated (with|by) \[?(claude|chatgpt|copilot|gemini|codex|cursor|aider)",
    re.IGNORECASE | re.MULTILINE)
# Same pattern as scripts/pr_checks.py (a test keeps them identical): an AI tool's own identity.
AI_IDENTITY = re.compile(
    r"^(?:(?:\d+\+)?(?:github |[a-z0-9_-]*[-_])?(?:claude|anthropic|openai|chatgpt|gpt-[0-9]|copilot|gemini|codex|cursor|devin|aider)(?:[-_][a-z0-9_-]*)?(?: code| agent)?(?:\[bot\])?(?:@users\.noreply\.github\.com)?|noreply@(?:anthropic|openai)\.com|claude (?:opus|sonnet|haiku|code)(?: [a-z0-9.-]+)*|anthropic claude|openai codex|devin ai|gemini code assist|google-labs-jules(?:\[bot\])?|[^<>@]+ \(aider\))$",
    re.IGNORECASE)
DEFAULT_SUBJECT_TARGET = 70
DEFAULT_SUBJECT_MAX = 75
# `gh pr view` gives no commit parents; a merge commit keeps git's default subject.
MERGE_SUBJECT = re.compile(r"^Merge ")
PR_FIELDS = ("number,state,isDraft,mergeStateStatus,baseRefName,headRefName,headRefOid,"
             "body,comments,reviews,changedFiles,commits,url")


class Refused(Exception):
    """A gate failed; the pull request is not merged. `next` overrides the gate's next action."""

    def __init__(self, gate, reason, next=None):
        super().__init__(f"{gate}: {reason}")
        self.gate, self.reason, self.next = gate, reason, next


# The one action a dry run names after a refusal, by gate (#700); a refusal may name its own.
# "{head}" is the PR's head sha.
NEXT_ACTIONS = {
    "config": "fix .agents/config.json",
    "github": "run the dry run again",
    "route": "the maintainer merges",
    "pause": "wait until no issue is labelled agents-paused",
    "protected": "the maintainer merges",
    "rules": "the maintainer fixes the base's rules",
    "state": "run the dry run again",
    "checks": "fix CI",
    "current": "rebase",
    "tip": "wait for the sprint tip",
    "review": "review {head}",
    "criteria": "review {head}",
    "iterations": "the maintainer decides",
    "size": "split the PR",
    "attribution": "rewrite the commits",
    "subjects": "reword the commit subjects",
    "integrity": "the maintainer inspects each finding",
}
CONFIG_ERROR = "fix .agents/config.json"
# Gate `tip`: its `next:` line names the wait; a rebase also passes it (agent-delivery Section 11).
WAIT_OR_REBASE = "wait for the sprint tip, or rebase"


def next_action(refusal, head):
    """The `next:` line a dry run prints after a refusal."""
    action = refusal.next or NEXT_ACTIONS.get(refusal.gate, "run the dry run again")
    return f"next: {action.format(head=head)}"


def gh(*args):
    try:
        return SESSION(*args, timeout=None)
    except commands.GhError as error:
        raise Refused("github", str(error))


def gh_json(*args):
    try:
        return json.loads(gh(*args))
    except json.JSONDecodeError as error:
        raise Refused("github", f"`gh {' '.join(args[:2])}` returned malformed JSON: {error}")


def field(obj, key, what):
    """obj[key] for decoded GitHub data; a missing key or a non-object is a refusal."""
    if not isinstance(obj, dict):
        raise Refused("github", f"{what} is not an object (got {type(obj).__name__})")
    if key not in obj:
        raise Refused("github", f"{what} is missing {key!r}")
    return obj[key]


PR_REQUIRED = ("number", "state", "isDraft", "mergeStateStatus", "baseRefName", "headRefName",
               "headRefOid", "comments", "reviews", "changedFiles", "commits")


def pr_view(number):
    pr = gh_json("pr", "view", number, "--json", PR_FIELDS)
    for key in PR_REQUIRED:
        field(pr, key, "pr view payload")
    for key in ("comments", "reviews", "commits"):
        for entry in pr[key]:
            if not isinstance(entry, dict):
                raise Refused("github", f"pr view {key} entry is not an object "
                                        f"(got {type(entry).__name__})")
    return pr


def json_pages(text, what):
    """The JSON values `gh api --paginate` writes back to back, one per page."""
    decoder, pages, index = json.JSONDecoder(), [], 0
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        try:
            page, index = decoder.raw_decode(text, index)
        except json.JSONDecodeError as error:
            raise Refused("github", f"{what} is malformed JSON: {error}")
        pages.append(page)
    return pages


def decode_pages(text):
    """The JSON arrays `gh api --paginate` writes: one merged array, or one per page."""
    items = []
    for page in json_pages(text, "the changed-file list"):
        if not isinstance(page, list):
            raise Refused("github", "the changed-file list is not a JSON array")
        items.extend(page)
    return items


def changed_files(pr):
    """Every changed file, read from REST: unlike `gh pr view`, it names a rename's old path."""
    pages = gh("api", "--paginate",
               f"repos/{{owner}}/{{repo}}/pulls/{pr['number']}/files?per_page=100")
    files = [{"path": field(f, "filename", "changed-file entry"),
              "previousPath": f.get("previous_filename"),
              "additions": field(f, "additions", "changed-file entry"),
              "deletions": field(f, "deletions", "changed-file entry")}
             for f in decode_pages(pages)]
    # GitHub lists at most 3000 files; a file it leaves out cannot be checked.
    if len(files) != pr["changedFiles"]:
        raise Refused("protected", f"{pr['changedFiles']} changed files, but {len(files)} were "
                                   "read; the maintainer reviews and merges this PR")
    return files


def touched_paths(files):
    """Each changed path, and the old path of each renamed file."""
    return {f["path"] for f in files} | {f["previousPath"] for f in files if f["previousPath"]}


def is_sprint_changelog(base, head):
    sprint, changelog = SPRINT_ID.match(base), CHANGELOG_BRANCH.match(head)
    return bool(sprint and changelog and sprint.group(1) == changelog.group(1))


def sprint_changelog_pr(config):
    """Whether the Integrator lands the changelog through a PR (template ADR 0011); default on."""
    value = config.get("sprint_changelog_pr", True)
    if not isinstance(value, bool):
        raise Refused("route", f"sprint_changelog_pr must be true or false in "
                               f".agents/config.json, not {value!r}")
    return value


# Which command a merged ticket head's remote delete takes (#1092): `per_pr`, one leased command
# after each merge (the default); `sprint_batch`, the sprint's `scripts/agents_clean.py --remote
# --delete --sprint` step, one leased delete per head, listed by the Integrator with `--remote
# --sprint`; `ci`, the sprint cleanup workflow's leased deletes when the maintainer merges the
# sprint PR (#1494). Who runs it: `agent-delivery` Section 9, Remote ticket heads.
REMOTE_CLEANUP = ("per_pr", "sprint_batch", "ci")


# template ADR 0043: the maintainer merges each PR of the hotfix lane, in every delivery mode.
HOTFIX_LANE_REFUSALS = {
    "hotfix": "a hotfix PR goes into main, and agents never merge into main: the maintainer "
              "merges it",
    "back-merge": "the hotfix back-merge PR into dev is the maintainer's: the maintainer merges "
                  "it with a merge commit",
    "catch-up": "a catch-up PR from dev into a sprint branch brings released code into the "
                "sprint: the maintainer merges it in every delivery mode",
}


def check_route(pr, config):
    base, head = pr["baseRefName"], pr["headRefName"]
    mode = config.get("delivery_mode", "supervised")
    if mode not in MODES:
        raise Refused("route", f"unknown delivery_mode {mode!r} in .agents/config.json")
    changelog_pr = sprint_changelog_pr(config)
    lane = hotfix_lane(head, base)
    if lane:
        raise Refused("route", f"{HOTFIX_LANE_REFUSALS[lane]} ({head} -> {base}, "
                               "template ADR 0043)")
    if base in ("dev", "main"):
        raise Refused("route", f"merges into {base} are maintainer-only in every delivery mode")
    if mode == "supervised":
        raise Refused("route", "delivery_mode is supervised: the maintainer merges every PR")
    # A patch sprint ticket (`<type>/<slug>`) goes into dev, which only the maintainer merges.
    if SPRINT_BRANCH.match(base) and ticket_kind(head) == "sprint":
        kind = "ticket"
    elif is_sprint_changelog(base, head):
        if not changelog_pr:
            raise Refused("route", "sprint_changelog_pr is false in .agents/config.json: this "
                                   "project writes CHANGELOG.md at release time, so no sprint "
                                   "changelog PR merges")
        if touched_paths(pr["files"]) != {CHANGELOG_FILE} or len(pr["files"]) != 1:
            raise Refused("route", f"a sprint changelog PR changes only {CHANGELOG_FILE}")
        kind = "changelog"
    elif PROTOTYPE_BRANCH.match(base) and SPRINT_BRANCH.match(head):
        if mode != "prototype":
            raise Refused("route", "sprint merges into a prototype branch need prototype mode")
        kind = "sprint"
    else:
        raise Refused("route", f"no agent merge route for {head} -> {base}")
    return kind, f"{kind} PR {head} -> {base} ({mode} mode)"


def check_pause():
    paused = gh_json("issue", "list", "--label", PAUSE_LABEL, "--state", "open",
                     "--json", "number", "--limit", "1")
    if paused:
        raise Refused("pause", f"issue #{paused[0]['number']} is labelled {PAUSE_LABEL}")
    return f"no open {PAUSE_LABEL} issue"


def is_protected(path, entry):
    if entry.endswith("/"):
        return path.startswith(entry)
    return path == entry or path.endswith("/" + entry)


def normalised_entry(entry):
    """A protected_paths entry without its leading `./`, as the installer's path_key reads it."""
    while entry.startswith("./"):
        entry = entry[2:]
    return entry


def protected_entry_problem(entry):
    """Why a protected_paths entry can never match a changed path, or None when it can (#378).

    GitHub lists changed paths relative to the repository root, with no empty, `.` or `..`
    segment. `scripts/install.sh` imports this function, so both refuse the same entries.
    """
    path = normalised_entry(entry)
    if not path.strip():
        return "it names no path"
    if path.startswith("/"):
        return "it starts with /, but changed paths are relative to the repository root"
    if any(part in ("", ".", "..") for part in path.removesuffix("/").split("/")):
        return "it has an empty, . or .. segment, which no changed path has"
    return None


def protected_paths_problem(entries):
    """Why a protected_paths value is refused, or None; null is the default (#365, #378).

    A string would iterate its characters and protect almost nothing, so it is refused rather
    than coerced; so is an entry that can never match. `scripts/install.sh` imports this too.
    """
    if entries is None:
        return None
    if not isinstance(entries, list) or not all(
            isinstance(entry, str) and entry for entry in entries):
        return ("protected_paths must be a list of non-empty path strings, "
                f"or null for the template default, not {entries!r}")
    for entry in entries:
        problem = protected_entry_problem(entry)
        if problem:
            return f"protected_paths entry {entry!r} can never match a changed path: {problem}"
    return None


def protected_entries(config):
    """The protected_paths list, `./` stripped; absent or null is the default (#365, #378)."""
    entries = config.get("protected_paths")
    if entries is None:
        return DEFAULT_PROTECTED_PATHS
    problem = protected_paths_problem(entries)
    if problem:
        raise Refused("protected", problem)
    return [normalised_entry(entry) for entry in entries]


def unique_keys(pairs):
    """A JSON object's dict; a key given twice refuses (parsers disagree on which one wins)."""
    keys = [key for key, _ in pairs]
    twice = sorted({key for key in keys if keys.count(key) > 1})
    if twice:
        raise ValueError(f"duplicate key(s) {', '.join(twice)}")
    return dict(pairs)


def no_constant(name):
    raise ValueError(f"{name} is not JSON")


def tree_entry(tree, name, kind, modes):
    """The SHA of entry `name` in git tree `tree` (a commit or tree SHA), which must be of type
    `kind` with one of `modes`; else a refusal naming what the entry is."""
    payload = gh_json("api", f"repos/{{owner}}/{{repo}}/git/trees/{tree}")
    if field(payload, "truncated", "tree payload") is not False:
        raise Refused("protected", "the tree listing is truncated")
    entries = field(payload, "tree", "tree payload")
    found = [entry for entry in entries if isinstance(entry, dict) and entry.get("path") == name]
    if not found:
        raise Refused("protected", f"no {name} entry")
    if found[0].get("type") != kind or found[0].get("mode") not in modes:
        raise Refused("protected", f"{name} is a {found[0].get('type')} with mode "
                                   f"{found[0].get('mode')}, not a regular {kind}")
    return field(found[0], "sha", "tree entry")


def config_at(sha, where):
    """The parsed .agents/config.json at `sha`: a JSON object with unique keys, or a refusal.

    Read through the git trees and blobs, never the contents API, which follows a symlink:
    `.agents` must be a directory and `config.json` a regular file (template ADR 0051).
    """
    try:
        agents = tree_entry(sha, ".agents", "tree", ("040000",))
        blob = tree_entry(agents, "config.json", "blob", REGULAR_FILE_MODES)
        payload = gh_json("api", f"repos/{{owner}}/{{repo}}/git/blobs/{blob}")
        if field(payload, "encoding", "blob payload") != "base64":
            raise Refused("protected", "the blobs API did not return it as base64")
        raw = base64.b64decode(field(payload, "content", "blob payload"), validate=False)
        text = raw.decode("utf-8")
    except (Refused, ValueError, TypeError) as error:
        reason = error.reason if isinstance(error, Refused) else error
        raise Refused("protected", f"it could not be read at {where} ({reason})")
    try:
        value = json.loads(text, object_pairs_hook=unique_keys, parse_constant=no_constant)
    except ValueError as error:
        raise Refused("protected", f"it is not valid JSON at {where} ({error})")
    if not isinstance(value, dict):
        raise Refused("protected", f"it is not a JSON object at {where}")
    return value


def positive_whole(value):
    return type(value) is int and value > 0


def invalid_safe_values(keys, after):
    """Each changed safe key whose head value would turn its check off, and the value it needs.

    A removed key takes its default, except git_scopes: without it there is no scope check.
    """
    invalid = []
    for key in keys:
        valid, needs = SAFE_CONFIG_VALUES[key]
        if key not in after:
            if key == "git_scopes":
                invalid.append(f"{key} is removed (it must stay {needs})")
        elif not valid(after[key]):
            invalid.append(f"{key} must be {needs}, not {canonical(after[key])}")
    return invalid


def canonical(value):
    """A value's JSON text with sorted keys: `true` and `1` differ, as they do in JSON."""
    return json.dumps(value, sort_keys=True)


def safe_config_change(pr, entries):
    """The keys a ticket PR's .agents/config.json diff changes, all safe; else a refusal.

    The diff is the parsed file at the PR's merge base against the parsed file at its head:
    added, removed, and changed top-level keys (template ADR 0051).
    """
    # A project that lists the file by name (not only under `.agents/`) keeps it maintainer-only.
    if any(is_protected(CONFIG_FILE, entry) and not entry.endswith("/") for entry in entries):
        raise Refused("protected", f"protected_paths names {CONFIG_FILE} itself")
    if any(f["previousPath"] == CONFIG_FILE or (f["path"] == CONFIG_FILE and f["previousPath"])
           for f in pr["files"]):
        raise Refused("protected", "it is renamed")
    try:
        # The base is pinned to its tip's sha (#512): the compare reads that commit, and main
        # merges only while the base is still there (base_unmoved).
        pinned = base_tip(pr["baseRefName"])
        compare = gh_json("api", f"repos/{{owner}}/{{repo}}/compare/"
                                 f"{pinned}...{pr['headRefOid']}")
        merge_base = field(field(compare, "merge_base_commit", "compare payload"), "sha",
                           "merge_base_commit")
        behind = field(compare, "behind_by", "compare payload")
        compared = {name for entry in field(compare, "files", "compare payload")
                    for name in (field(entry, "filename", "compare file entry"),
                                 entry.get("previous_filename")) if name}
    except (Refused, TypeError) as error:
        reason = error.reason if isinstance(error, Refused) else error
        raise Refused("protected", f"the merge base could not be read ({reason})")
    # Behind its base, the merged file is a three-way result, not the head file compared.
    if type(behind) is not int or behind != 0:
        raise Refused("protected", f"the head is {behind} commit(s) behind its base; rebase it "
                                   "so the merged file is the file compared", "rebase")
    # The file list was read after the head SHA; the compare at that SHA must name the same files.
    if compared != touched_paths(pr["files"]):
        raise Refused("protected", "the files changed at the pinned head differ from the PR's "
                                   "file list")
    before = config_at(merge_base, "the merge base")
    after = config_at(pr["headRefOid"], "the PR head")
    changed_keys = sorted(key for key in before.keys() | after.keys()
                          if key not in before or key not in after
                          or canonical(before[key]) != canonical(after[key]))
    unsafe = [key for key in changed_keys if key not in SAFE_CONFIG_KEYS]
    if unsafe:
        raise Refused("protected", f"key(s) outside the safe list: {', '.join(unsafe)}")
    invalid = invalid_safe_values(changed_keys, after)
    if invalid:
        raise Refused("protected", f"a safe key would weaken a check: {'; '.join(invalid)}")
    pr["pinnedBase"] = pinned
    return changed_keys


def base_tip(base):
    """The sha of the tip of branch `base` on GitHub, read through the git refs API."""
    payload = gh_json("api", f"repos/{{owner}}/{{repo}}/git/ref/heads/{base}")
    sha = field(field(payload, "object", "ref payload"), "sha", "ref object")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise Refused("protected", f"the tip of {base} is not a commit sha: {sha!r}")
    return sha


def base_unmoved(pr):
    """Refuse the merge when the base moved since the config check pinned it (#512).

    Behind its base, the merged .agents/config.json is a three-way result, not the head file
    the check compared (template ADR 0051); `--match-head-commit` pins only the head.
    """
    pinned = pr.get("pinnedBase")
    if pinned is None:
        return
    base = pr["baseRefName"]
    try:
        tip = base_tip(base)
    except Refused as error:
        raise Refused("merge", f"the tip of {base} could not be read before the merge "
                               f"({error.reason}); nothing was merged")
    if tip != pinned:
        raise Refused("merge", f"the base {base} moved from {pinned} to {tip} after the "
                               f"{CONFIG_FILE} check; nothing was merged: run the helper again")


def check_protected(pr, config, kind=None):
    entries = protected_entries(config)
    hits = sorted({path for path in touched_paths(pr["files"])
                   for entry in entries if is_protected(path, entry)})
    # template ADR 0051: a ticket PR into a sprint branch (gate `route` gives that kind only in
    # delegated and prototype mode) may change .agents/config.json alone, in safe keys only.
    if (hits == [CONFIG_FILE] and kind == "ticket" and SPRINT_BRANCH.match(pr["baseRefName"])
            and config.get("delivery_mode") in ("delegated", "prototype")):
        try:
            keys = safe_config_change(pr, entries)
        except Refused as refusal:
            raise Refused("protected", f"changes protected path(s) {CONFIG_FILE}; "
                                       f"{refusal.reason}; the maintainer reviews and merges "
                                       "this PR (template ADR 0051)", refusal.next)
        return (f"{CONFIG_FILE} changes only safe key(s) {', '.join(keys) or '(none)'}; no "
                "other protected path changed (template ADR 0051)")
    if hits:
        raise Refused("protected", f"changes protected path(s) {', '.join(hits[:5])}; "
                                   "the maintainer reviews and merges this PR")
    if not entries:
        return "protected_paths is empty: it protects nothing"
    return "no protected paths changed"


def check_rules(pr, config):
    """The live rules on the base, against what the mode expects (template ADR 0008).

    A ruleset that restricts updates where the mode delegates the merge would leave GitHub's
    merge state BLOCKED with no cause named; refuse here and name the ruleset to apply.
    A plan without rulesets, which the maintainer acknowledged in config, has none to read.
    """
    try:
        available = rulesets_available(config)
    except ValueError as error:
        raise Refused("rules", str(error))
    if not available:
        return "not applicable: this plan has no rulesets (maintainer-acknowledged)"
    base, mode = pr["baseRefName"], config.get("delivery_mode", "supervised")
    try:
        found = gh_json("api", f"repos/{{owner}}/{{repo}}/rules/branches/{base}")
    except Refused as refusal:
        raise Refused("rules", f"the rules on {base} could not be read ({refusal.reason}); "
                               "refusing while in doubt")
    if not isinstance(found, list):
        raise Refused("rules", f"the rules on {base} are not a JSON array")
    for rule in found:
        field(rule, "type", "branch rule")
    expected = expected_rules(mode, config.get("require_signed_commits") is True, base)
    blocking = restricting_rulesets(found, expected[1] if expected else set())
    if blocking:
        ids = ", ".join(f"ruleset {ruleset}" if ruleset is not None else "a ruleset"
                        for ruleset in blocking)
        raise Refused("rules", f"{base} restricts updates ({ids}), which blocks the "
                               f"agent merges {mode} mode delegates; apply "
                               f"{ruleset_file(mode, base)} ({SETUP_STEP}), then run "
                               "scripts/governance_check.py until it passes")
    return f"no rule on {base} restricts updates"


def state_pending(pr):
    """An open, ready PR whose merge state GitHub has not computed yet: worth reading again."""
    return pr["state"] == "OPEN" and not pr["isDraft"] and pr["mergeStateStatus"] == "UNKNOWN"


def check_state(pr, reads=1):
    if pr["state"] != "OPEN":
        raise Refused("state", f"the pull request is not open ({pr['state']})",
                      "nothing: the PR is already merged" if pr["state"] == "MERGED"
                      else "the maintainer decides")
    if pr["isDraft"]:
        raise Refused("state", "the pull request is a draft", "mark the PR ready")
    if reads > 1 and state_pending(pr):
        raise Refused("state", f"GitHub merge state is still UNKNOWN after {reads} reads "
                               f"{STATE_WAIT_SECONDS} s apart, not CLEAN; run the helper again "
                               "once GitHub has computed it")
    if pr["mergeStateStatus"] != "CLEAN":
        stale = pr["mergeStateStatus"] in ("BEHIND", "DIRTY")
        raise Refused("state", f"GitHub merge state is {pr['mergeStateStatus']}, not CLEAN",
                      "rebase" if stale else None)
    return "open, ready, merge state CLEAN"


def check_suite_id(run):
    """The id of the check suite a check run belongs to, or None when it cannot be read."""
    suite = run.get("check_suite")
    suite_id = suite.get("id") if isinstance(suite, dict) else None
    return suite_id if isinstance(suite_id, int) else None


def head_runs(sha):
    """The Actions runs of a head by check suite id, every page of them. A list shorter than
    GitHub's `total_count` refuses: a check would lose the run that supersedes it."""
    pages = json_pages(gh("api", "--paginate", f"repos/{{owner}}/{{repo}}/actions/runs"
                                               f"?head_sha={sha}&per_page=100"),
                       "the workflow run list")
    if not pages:
        raise Refused("github", "the workflow run list came back empty")
    runs, total = {}, 0
    for page in pages:
        count = field(page, "total_count", "actions/runs payload")
        entries = field(page, "workflow_runs", "actions/runs payload")
        if not isinstance(count, int):
            raise Refused("github", "actions/runs total_count is not a number")
        if not isinstance(entries, list):
            raise Refused("github", "actions/runs workflow_runs is not a list")
        total = max(total, count)
        for entry in entries:
            for key in ("id", "check_suite_id", "workflow_id"):
                if type(field(entry, key, "actions/runs entry")) is not int:
                    raise Refused("github", f"actions/runs entry {key} is not a number")
            event = field(entry, "event", "actions/runs entry")
            if not isinstance(event, str) or not event:
                raise Refused("github", "actions/runs entry event is not a non-empty string")
            runs[entry["id"]] = entry
    if len(runs) < total:
        raise Refused("checks", f"read {len(runs)} of {total} runs on {sha[:12]}: "
                                "a partial list is not judged")
    suites = {}
    for run in runs.values():
        other = suites.setdefault(run["check_suite_id"], run)
        if other is not run:
            raise Refused("github", f"runs {other['id']} and {run['id']} share check suite "
                                    f"{run['check_suite_id']}: one would hide the other")
    return suites


def check_label(run, suites):
    """A check run's name for a refusal: `workflow / job (event) in run <id>` through its run in
    `suites`; outside them the run id, or the check suite outside Actions, finds it."""
    suite_id = check_suite_id(run)
    workflow_run = suites.get(suite_id)
    if workflow_run is not None:
        workflow = workflow_run.get("name") or "?"
        return f"{workflow} / {run['name']} ({workflow_run['event']}) in run {workflow_run['id']}"
    match = ACTIONS_RUN.match(str(run.get("details_url") or ""))
    if match:
        return f"{run['name']} (run {match.group(1)})"
    return run["name"] if suite_id is None else f"{run['name']} (check suite {suite_id})"


def check_key(run, position, suites):
    """`(workflow, event, job)` through the check's run; outside `suites` its check suite and
    name, and with no readable check suite only this entry, so that it hides nothing."""
    suite_id = check_suite_id(run)
    if suite_id is None:
        return (position,)
    workflow_run = suites.get(suite_id)
    if workflow_run is None:
        return (suite_id, run["name"])
    return (workflow_run["workflow_id"], workflow_run["event"], run["name"])


def check_order(run, position):
    """Start, then completion, then check run id, then position, as pr_wait.py orders them: an
    entry not started yet is the latest, one that finished without starting counts from its
    completion, and an entry not finished yet comes after every finished entry with the same
    start. The id orders a tie: REST lists newest first, and a re-run keeps its run id."""
    started, completed = run.get("started_at") or "", run.get("completed_at") or ""
    if not completed or completed == NOT_STARTED:
        completed = "\uffff"
    if not started or started == NOT_STARTED:
        started = completed
    check_id = run.get("id")
    return (started, completed, check_id if type(check_id) is int else 0, position)


def passed(run):
    return run["status"] == "completed" and run["conclusion"] in PASSING


def judged_entry(entries):
    """The entry a check is judged on, from its entries oldest first: the newest one, unless an
    entry did not pass. A skipped or neutral entry is no proof the code passed, so it then gives
    way to the newest entry that ran."""
    if all(passed(run) for run in entries):
        return entries[-1]
    return [run for run in entries if not (passed(run) and run["conclusion"] in UNPROVEN)][-1]


def latest_per_check(runs, suites):
    """The entry each check (check_key) is judged on (judged_entry): a re-run or a newer run of
    the same workflow and event supersedes the older one, while another event or workflow stays
    its own check."""
    entries = {}
    for position, run in enumerate(runs):
        entries.setdefault(check_key(run, position, suites), []).append(
            (check_order(run, position), run))
    return [judged_entry([run for _, run in sorted(group, key=lambda entry: entry[0])])
            for group in entries.values()]


def head_check_runs(sha):
    """Every check run of a head, every page of them, under REST's default filter. A list
    shorter than GitHub's `total_count` refuses: the entry left out could be a failure."""
    pages = json_pages(gh("api", "--paginate",
                          f"repos/{{owner}}/{{repo}}/commits/{sha}/check-runs?per_page=100"),
                       "the check-run list")
    if not pages:
        raise Refused("github", "the check-run list came back empty")
    runs, total = {}, 0
    for page in pages:
        entries = field(page, "check_runs", "check-runs payload")
        if not isinstance(entries, list):
            raise Refused("github", "check-runs check_runs is not a list")
        for run in entries:
            for key in ("name", "status", "conclusion"):
                field(run, key, "check-runs entry")
        count = field(page, "total_count", "check-runs payload")
        if not isinstance(count, int):
            raise Refused("github", "check-runs total_count is not a number")
        total = max(total, count)
        for run in entries:
            # By id, so a repeat from a page shifted by a re-run counts once; an entry without
            # an id is its own.
            run_id = run.get("id")
            runs[run_id if isinstance(run_id, int) else object()] = run
    if len(runs) < total:
        raise Refused("checks", f"read {len(runs)} of {total} check runs on {sha[:12]}: "
                                "a partial list is not judged")
    return list(runs.values())


def check_runs(sha):
    entries = head_check_runs(sha)
    # After the check runs: a run they name already exists, so this list holds it.
    suites = head_runs(sha)
    runs = latest_per_check(entries, suites)
    if not runs:
        raise Refused("checks", f"no check runs on {sha[:12]}", "wait for CI")
    for run in runs:
        if run["status"] != "completed":
            raise Refused("checks", f"{check_label(run, suites)} is not completed "
                                    f"({run['status']})", "wait for CI")
        if run["conclusion"] not in PASSING:
            raise Refused("checks", f"{check_label(run, suites)} concluded {run['conclusion']}")
    # Every entry, not the judged ones: a real run on this head is proof even with a newer skip.
    gates = [run for run in entries if run["name"] == GATE_JOB]
    if gates and all(run["conclusion"] in UNPROVEN for run in gates):
        raise Refused("checks", f"{GATE_JOB} has only skipped entries on {sha[:12]} and no real "
                                "run: no push run covers this head (template ADR 0055)")
    if not any(run["conclusion"] == "success" for run in runs):
        raise Refused("checks", "no successful check run")
    return f"{len(runs)} check runs passed on {sha[:12]}"


def count_setting(config, key, default, gate):
    """A non-negative integer from the config; absent or null is `default`, others refused."""
    value = config.get(key)
    if value is None:
        return default
    if type(value) is not int or value < 0:
        raise Refused(gate, f"{key} must be a non-negative integer, not {value!r}",
                      CONFIG_ERROR)
    return value


def path_list(config, key, default):
    """A list of path entries from the config; absent or null is `default`."""
    value = config.get(key)
    if value is None:
        return default
    if not isinstance(value, list) or not all(isinstance(entry, str) for entry in value):
        raise Refused("current", f"{key} must be a list of paths, not {value!r}", CONFIG_ERROR)
    return value


def relaxed_limit(pr, config, gate):
    """max_behind_commits for this PR's base: 0 unless the base is a sprint branch."""
    if not SPRINT_BRANCH.match(pr["baseRefName"]):
        return 0
    return count_setting(config, "max_behind_commits", 0, gate)


def base_changed_paths(compare):
    """The paths changed on the base since the PR's merge base, with rename old paths."""
    files = field(compare, "files", "base compare payload")
    if not isinstance(files, list):
        raise Refused("github", "base compare files is not a list")
    paths = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise Refused("github", "base compare file entry is not an object "
                                    f"(got {type(entry).__name__})")
        paths.add(field(entry, "filename", "base compare file entry"))
        if entry.get("previous_filename"):
            paths.add(entry["previous_filename"])
    if len(files) >= COMPARE_FILE_CAP:
        raise Refused("current", f"{len(files)} files changed on the base may be a truncated "
                                 "list; rebase first")
    return paths


def merged_into(sha, base):
    """The numbers of the PRs merged into `base` that GitHub links to commit `sha`.

    GitHub also links a commit to open PRs, and to PRs merged elsewhere, that contain it.
    """
    pulls = gh_json("api", f"repos/{{owner}}/{{repo}}/commits/{sha}/pulls")
    if not isinstance(pulls, list):
        raise Refused("github", f"the PRs of commit {sha[:12]} is not a list")
    numbers = []
    for entry in pulls:
        number = field(entry, "number", "commit PR entry")
        ref = entry.get("base")
        if entry.get("merged_at") and isinstance(ref, dict) and ref.get("ref") == base:
            numbers.append(number)
    return numbers


def merged_prs(compare, base):
    """The PRs merged into the base since the PR's merge base, oldest first, one label each.

    Walks the base's first-parent line from its tip: each merge commit counts as one, by its SHA
    (the "#N" in its subject only labels it); any other commit is the PR merged into the base
    that GitHub links to it (a squash or rebase merge), looked up once per commit, or else a
    direct commit that counts as one.
    """
    commits = field(compare, "commits", "base compare payload")
    ahead = field(compare, "ahead_by", "base compare payload")
    if not isinstance(commits, list) or len(commits) != ahead or ahead > COMPARE_COMMIT_CAP:
        raise Refused("current", f"the {ahead} commits on {base} since the merge base could "
                                 "not all be read; rebase first")
    parents_of, messages = {}, {}
    for commit in commits:
        sha = field(commit, "sha", "base compare commit")
        parents = field(commit, "parents", "base compare commit")
        if not isinstance(parents, list):
            raise Refused("github", "base compare commit parents is not a list")
        parents_of[sha] = [field(parent, "sha", "base compare parent") for parent in parents]
        detail = commit.get("commit")
        message = detail.get("message") if isinstance(detail, dict) else None
        messages[sha] = message if isinstance(message, str) else ""
    linked = {parent for parents in parents_of.values() for parent in parents}
    tips = [sha for sha in parents_of if sha not in linked]
    if len(tips) != 1:
        raise Refused("current", f"the commits on {base} since the merge base have no single "
                                 f"tip ({len(tips)} found); rebase first")
    # A merge commit counts once by its SHA: its subject is free text, so the "#N" in it only
    # labels it and never merges two units. A squash or rebase commit counts once per PR that
    # GitHub links to it, apart from merge subjects; a commit without one counts by its SHA.
    found, sha = {}, tips[0]
    while sha in parents_of:
        parents = parents_of[sha]
        if len(parents) > 1:
            match = MERGE_PR.match(messages[sha])
            key = ("merge", sha)
            label = f"#{match.group(1)}" if match else f"merge {sha[:12]}"
        else:
            numbers = merged_into(sha, base)
            key = ("pr", min(numbers)) if numbers else ("direct", sha)
            label = f"#{min(numbers)}" if numbers else f"direct {sha[:12]}"
        found.pop(key, None)
        found[key] = label
        sha = parents[0] if parents else None
    return list(reversed(found.values()))


def prs_behind(labels, limit):
    """The text "N merged PRs behind (cap M)", with their labels when there are few."""
    text = f"{len(labels)} merged PR{'' if len(labels) == 1 else 's'} behind (cap {limit})"
    return f"{text}: {', '.join(labels)}" if len(labels) <= LISTED_PRS else text


def disjointness(mine, theirs, config):
    """None when the PR's paths and the base's cannot interact, else the reason they may."""
    if not theirs:
        return "no changed file could be read from the base"
    shared = path_list(config, "shared_paths", DEFAULT_SHARED_PATHS)
    exempt = path_list(config, "merge_overlap_exempt", DEFAULT_MERGE_OVERLAP_EXEMPT)
    for path in sorted(mine | theirs):
        if any(is_protected(path, entry) for entry in shared):
            return f"{path} is a shared path (shared_paths)"
    both = sorted(path for path in mine & theirs
                  if not any(is_protected(path, entry) for entry in exempt))
    if both:
        return f"both sides change {', '.join(both[:5])}"
    return None


def check_current(pr, sha, config):
    """The gate's detail, and how many base commits the head is missing."""
    base = pr["baseRefName"]
    compare = gh_json("api", f"repos/{{owner}}/{{repo}}/compare/{base}...{sha}")
    behind = field(compare, "behind_by", "compare payload")
    if behind <= 0:
        return f"contains the latest {base}", 0
    # Only a sprint base has a push gate watching its tip (gate `tip`); every other base, and a
    # limit of 0, keeps the rebase-first rule.
    limit = relaxed_limit(pr, config, "current")
    if limit == 0:
        raise Refused("current", f"{behind} base commits missing; rebase first")
    merge_base = field(field(compare, "merge_base_commit", "compare payload"), "sha",
                       "merge_base_commit")
    history = gh_json("api", f"repos/{{owner}}/{{repo}}/compare/{merge_base}...{base}")
    # The overlap refusal runs first and on every merge while behind, whatever the count.
    mine, theirs = touched_paths(pr["files"]), base_changed_paths(history)
    overlap = disjointness(mine, theirs, config)
    if overlap:
        raise Refused("current", f"{behind} base commits missing and {overlap}; rebase first")
    labels = merged_prs(history, base)
    detail = (f"{behind} base commit(s), disjoint: {len(mine)} PR path(s), {len(theirs)} base "
              "path(s), no shared file")
    if len(labels) > limit:
        accepted = verified_merge(pr, sha, limit, prs_behind(labels, limit))
        return f"{accepted}; {detail}", behind
    return f"{prs_behind(labels, limit)}; {detail}", behind


def verified_merge(pr, sha, limit, counted):
    """Gate `current`'s text when a passed merge check stands for the rebase (#1244), else the
    count refusal. The run's own record decides, never verify_merge.py's word: its gate job's
    one notice names this PR, its current head, and a base on the base branch at most `limit`
    merged PRs behind the tip; the merge commit has those parents; and the run's commit has
    the tested base's .github tree and GATE_KEYS."""
    number, base = pr["number"], pr["baseRefName"]
    untestable = sorted(path for path in touched_paths(pr["files"])
                        if path.startswith(".github/") or path == CONFIG_FILE)
    if untestable:
        raise Refused("current", f"{counted}; rebase first ({untestable[0]} cannot be tested "
                                 "by a merge check)")
    found = newest_merge_check(number, sha)
    verify = f"python3 scripts/verify_merge.py {number}"
    if found is None:
        raise Refused("current", f"{counted}; rebase first, or run the merge check: no merge "
                                 f"check of {sha[:12]} among the last {MERGE_CHECK_WINDOW} "
                                 f"dispatched runs of {CI_WORKFLOW}", verify)
    run, merge, tested = found
    run_id = run["id"]
    if run["conclusion"] != "success":
        # A run cut short after its record never finished: a new check may pass.
        cut_short = run["conclusion"] in INCONCLUSIVE | {"timed_out"}
        raise Refused("current", f"{counted}, and the newest merge check of {sha[:12]}, run "
                                 f"{run_id}, concluded {run['conclusion']}; rebase first",
                      verify if cut_short else None)
    parents = [field(parent, "sha", "merge commit parent") for parent in field(
        gh_json("api", f"repos/{{owner}}/{{repo}}/git/commits/{merge}"), "parents",
        "merge commit payload")]
    if parents != [tested, sha]:
        raise Refused("current", f"{counted}; the merge {merge[:12]} that run {run_id} records "
                                 f"is not {sha[:12]} merged into {tested[:12]}; rebase first")
    differs = gate_differences(run["head_sha"], tested)
    if differs:
        raise Refused("current", f"{counted}; run {run_id} ran the gate of "
                                 f"{run['head_sha'][:12]}, which {differs}; rebase first")
    compare = gh_json("api", f"repos/{{owner}}/{{repo}}/compare/{tested}...{base}")
    status = field(compare, "status", "tested base compare payload")
    if status not in ("ahead", "identical"):
        raise Refused("current", f"{counted}; the base {tested[:12]} that run {run_id} tested "
                                 f"is not on {base} ({status}); rebase first")
    since = merged_prs(compare, base) if status == "ahead" else []
    if len(since) > limit:
        raise Refused("current", f"{counted}, and merge check run {run_id} tested a base "
                                 f"{prs_behind(since, limit)}; rebase first, or run the merge "
                                 "check again", verify)
    return (f"{counted}, but merge check run {run_id} passed on {sha[:12]} merged with "
            f"{tested[:12]}, {len(since)} merged PR{'' if len(since) == 1 else 's'} behind "
            f"{base} (cap {limit})")


def newest_merge_check(number, sha):
    """(run, merge, tested base) of the newest completed dispatched run of ci.yml, named for PR
    `number`, whose record names that PR at head `sha`; None when there is none. A run cut short
    after its record counts: an older pass does not decide over it. A record of another merge
    than the run's name refuses."""
    payload = gh_json("api", f"repos/{{owner}}/{{repo}}/actions/workflows/{CI_WORKFLOW}/runs"
                             f"?event=workflow_dispatch&per_page={MERGE_CHECK_WINDOW}")
    runs = field(payload, "workflow_runs", "dispatched runs payload")
    if not isinstance(runs, list):
        raise Refused("github", "dispatched runs is not a list")
    for run in runs:
        for key in ("id", "event", "path", "head_sha", "status", "conclusion", "created_at",
                    "display_title"):
            field(run, key, "dispatched run entry")
    for run in sorted(runs, key=lambda run: run["created_at"] or "", reverse=True):
        named = MERGE_CHECK_NAMED.match(str(run["display_title"]))
        if (run["event"] != "workflow_dispatch" or run["status"] != "completed"
                or str(run["path"]).split("@")[0] != WORKFLOW_PATH
                or named is None or named.group(1) != str(number)):
            continue
        record = merge_record(run["id"], number)
        if record and record[1] == sha:
            if record[0] != named.group(2):
                raise Refused("current", f"run {run['id']} records the merge {record[0][:12]}, "
                                         f"but its name, set at dispatch, names "
                                         f"{named.group(2)}; rebase first")
            return run, record[0], record[2]
    return None


def merge_record(run_id, number):
    """(merge, head, base) that run `run_id`'s gate job records for PR `number`; None when it
    records no merge check of that PR. More than one such notice, or one that does not parse,
    refuses: the PR's own tests run in that job and could write one."""
    jobs = field(gh_json("api", f"repos/{{owner}}/{{repo}}/actions/runs/{run_id}/jobs"
                                "?per_page=100"), "jobs", "run jobs payload")
    if not isinstance(jobs, list):
        raise Refused("github", f"the jobs of run {run_id} is not a list")
    gates = [job for job in jobs if isinstance(job, dict) and job.get("name") == GATE_JOB]
    if len(gates) != 1:
        return None
    check = field(gates[0], "id", "run job entry")
    notes = [note for page in json_pages(
                 gh("api", "--paginate", f"repos/{{owner}}/{{repo}}/check-runs/{check}/"
                                         "annotations?per_page=100"), "the annotations")
             for note in (page if isinstance(page, list) else [page])]
    notes = [note for note in notes if isinstance(note, dict)
             and str(note.get("message") or "").startswith(MERGE_CHECK_PREFIX)]
    if not any(note["message"].startswith(f"{MERGE_CHECK_PREFIX}{number}:") for note in notes):
        return None
    match = (MERGE_CHECK.match(notes[0]["message"])
             if len(notes) == 1 and notes[0].get("annotation_level") == "notice" else None)
    if match is None or match.group(1) != str(number):
        raise Refused("current", f"run {run_id} does not record one merge check of PR "
                                 f"#{number} ({len(notes)} merge check notice(s)); rebase first")
    return match.group(2), match.group(3), match.group(4)


def gate_differences(workflow, tested):
    """None when commit `workflow`, whose ci.yml a dispatched run ran, has the .github tree and
    the GATE_KEYS of the tested base; else what differs."""
    if workflow == tested:
        return None
    try:
        differs = ([".github/"] if tree_entry(workflow, ".github", "tree", ("040000",))
                   != tree_entry(tested, ".github", "tree", ("040000",)) else [])
        before = config_at(tested, "the tested base")
        after = config_at(workflow, "the run's commit")
    except Refused as error:
        if error.gate == "github":
            raise
        return f"could not be compared with the tested base ({error.reason})"
    differs += [key for key in GATE_KEYS
                if canonical(before.get(key)) != canonical(after.get(key))
                or (key in before) != (key in after)]
    return f"differs from the tested base in {', '.join(differs)}" if differs else None


def check_tip(pr, config, behind):
    """For a PR merged while behind: the sprint base's newest push gate, and merges since."""
    base = pr["baseRefName"]
    if relaxed_limit(pr, config, "tip") == 0:
        return "not applicable (max_behind_commits is 0, or the base is not a sprint branch)"
    if behind == 0:
        return ("not needed: the head contains the latest base, so its checks ran on the "
                "merged result")
    limit = count_setting(config, "max_unverified_merges", DEFAULT_MAX_UNVERIFIED_MERGES, "tip")
    payload = gh_json("api", f"repos/{{owner}}/{{repo}}/actions/workflows/{CI_WORKFLOW}/runs"
                             f"?branch={base}&event=push&per_page={PUSH_RUN_WINDOW}")
    runs = field(payload, "workflow_runs", "workflow runs payload")
    if not isinstance(runs, list):
        raise Refused("github", "workflow runs is not a list")
    for run in runs:
        for key in ("head_sha", "status", "conclusion", "created_at"):
            field(run, key, "workflow run entry")
    done = sorted((run for run in runs if run["status"] == "completed"
                   and run["conclusion"] not in INCONCLUSIVE),
                  key=lambda run: run["created_at"] or "", reverse=True)
    if not done:
        raise Refused("tip", f"no conclusive push gate on {base} among its last "
                             f"{PUSH_RUN_WINDOW} runs; {WAIT_OR_REBASE}")
    newest = done[0]
    verified = newest["head_sha"]
    if newest["conclusion"] != "success":
        raise Refused("tip", f"the newest push gate on {base} is red ({newest['conclusion']} at "
                             f"{verified[:12]}); fix or revert it through a PR first")
    compare = gh_json("api", f"repos/{{owner}}/{{repo}}/compare/{verified}...{base}")
    status = field(compare, "status", "tip compare payload")
    if status not in ("ahead", "identical"):
        raise Refused("tip", f"the verified commit {verified[:12]} is not on the base "
                             f"({status}); {WAIT_OR_REBASE}")
    commits = field(compare, "commits", "tip compare payload")
    ahead = field(compare, "ahead_by", "tip compare payload")
    if not isinstance(commits, list) or len(commits) != ahead or ahead > COMPARE_COMMIT_CAP:
        raise Refused("tip", f"the {ahead} commits on {base} since {verified[:12]} could not "
                             f"all be read; {WAIT_OR_REBASE}")
    merges = 0
    for commit in commits:
        parents = field(commit, "parents", "tip compare commit")
        if not isinstance(parents, list):
            raise Refused("github", "tip compare commit parents is not a list")
        merges += len(parents) > 1
    if merges > limit:
        raise Refused("tip", f"{merges} merge(s) on {base} since its last verified push "
                             f"({verified[:12]}), more than max_unverified_merges ({limit}); "
                             f"{WAIT_OR_REBASE}")
    return (f"the newest push gate on {base} passed at {verified[:12]}; {merges} merge(s) "
            f"since (cap {limit})")


def posts_of(pr):
    """(time, kind, body) of every comment and review, oldest first."""
    posts = [(c.get("createdAt") or "", COMMENT, c.get("body") or "") for c in pr["comments"]]
    posts += [(r.get("submittedAt") or "", REVIEW, r.get("body") or "") for r in pr["reviews"]]
    return sorted(posts, key=lambda post: (post[0], post[2]))


def verdicts_of(pr):
    """(time, body, verdict, by) for every REVIEW-VERDICT comment or review, oldest first.

    Only a REVIEW-VERDICT line is a verdict, so `by` is always "reviewer" (scripts/model_route.py
    reads the same tuples): no other line approves or blocks
    (a MAINTAINER-VERDICT line no longer counts: template ADR 0063, decision 1). Every verdict
    is listed, a comment and review pair too, so gate `review` reads the newest one posted.
    """
    found = []
    for when, _, body in posts_of(pr):
        verdict = verdict_in(body)
        if verdict:
            found.append((when, body, verdict.word, "reviewer"))
    return found


def git_common_dir():
    """The git common directory, shared by every worktree; None outside a repository."""
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True, check=False)
    return Path(common.stdout.strip()) if common.returncode == 0 else None


def json_lines(path, strict=False):
    """The JSON objects of the file at `path`, one per line; a line that is no object gives
    none, and so does a file that cannot be read, unless `strict`, where the read error
    (OSError or UnicodeDecodeError) is raised."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        if strict:
            raise
        return []
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def verdict_entries(path):
    """The records the policy hook wrote for reviewer agents' verdicts, each naming a head."""
    if path is None:
        common = git_common_dir()
        if common is None:
            return []
        path = common / VERDICT_RECORD
    return [entry for entry in json_lines(path) if isinstance(entry.get("head"), str)]


def verdict_record(path):
    """The (verdict, head) pairs the policy hook recorded for reviewer agents."""
    return {(entry.get("verdict"), entry["head"]) for entry in verdict_entries(path)}


def same_head(head, recorded):
    return head.startswith(recorded) or recorded.startswith(head)


def is_recorded(verdict, head, record):
    return any(v == verdict and same_head(head, h) for v, h in record)


def agent_records_path():
    """The agent records file the hooks write (.agents/policy/session_records.py): the file
    AGENT_RECORDS_ENV names, else AGENT_RECORDS in the main checkout; None outside one."""
    if os.environ.get(AGENT_RECORDS_ENV):
        return Path(os.environ[AGENT_RECORDS_ENV])
    common = git_common_dir()
    if common is None or common.name != ".git":
        return None
    return common.parent / AGENT_RECORDS


def agent_records(path):
    """The agent records at `path` for a recorded verdict (#1735): a file that is missing or
    cannot be read is no history without a `deny_redo` record, so it refuses, naming it."""
    if path is None:
        raise Refused("review", f"the agent records file cannot be found: the git common "
                                f"directory is no main checkout's `.git` and "
                                f"{AGENT_RECORDS_ENV} is unset, so the helper cannot tell "
                                f"whether the Reviewer's session re-ran a denied command; run "
                                f"the helper from the main checkout (#1735)")
    try:
        return json_lines(path, strict=True)
    except (OSError, UnicodeDecodeError) as error:
        raise Refused("review", f"the agent records file {path} cannot be read "
                                f"({type(error).__name__}), so the helper cannot tell whether "
                                f"the Reviewer's session re-ran a denied command (#1735): "
                                f"restore the file, or set `agent_records: false` only when "
                                f"the project records no sessions") from None


def records_required(config):
    """Whether a recorded verdict needs a readable agent records file: `agent_records` is on
    (the default; `.agents/policy/session_records.py`)."""
    return config.get("agent_records", True) is not False


def record_voids(verdict, head, record_path=None, records_path=None, required=False):
    """Per record of `verdict` on `head`, oldest first, why it does not count, or None for a
    clean record (#1638): the record is void (the recorder found a deny redo at the post,
    verdict_recorder.py) or comes from a session whose stop wrote a `deny_redo` record
    (gate_on_stop.py). When `required` (`agent_records` on), an agent records file that is
    missing or cannot be read refuses, naming it (`agent_records`); else it reads as empty."""
    matching = [entry for entry in verdict_entries(record_path)
                if entry.get("verdict") == verdict and same_head(head, entry["head"])]
    if not matching:
        return []
    path = agent_records_path() if records_path is None else records_path
    if required:
        entries = agent_records(path)
    else:
        entries = json_lines(path) if path is not None else []
    redos = {}
    for entry in entries:
        agent = entry.get("agent_id")
        if entry.get("record") == "deny_redo" and isinstance(agent, str) and agent:
            redos.setdefault(agent, entry)
    reasons = []
    for entry in matching:
        agent, void = entry.get("agent_id"), entry.get("void")
        if isinstance(void, str) and void:
            reasons.append(f"its record is void: {void}")
        elif isinstance(agent, str) and agent in redos:
            redo = redos[agent]
            done = (f"then ran: {redo.get('redo')}" if redo.get("route") == "command"
                    else f"then {redo.get('tool')}: {redo.get('path')}")
            reasons.append(f"its session {agent} has a deny_redo record ({redo.get('time')}, "
                           f"route {redo.get('route')}): denied: {redo.get('command')} "
                           f"(reason: {redo.get('reason')}); {done}")
        else:
            reasons.append(None)
    return reasons


def void_verdict(verdict, head, record_path=None, records_path=None, required=False):
    """Why the recorded `verdict` on `head` does not count, or None (#1638): every record of
    it is void (`record_voids`). A clean record of the same verdict on the same head, a fresh
    Reviewer's, counts, so the verdict does too."""
    reasons = record_voids(verdict, head, record_path, records_path, required)
    if not reasons or None in reasons:
        return None
    return "; ".join(reasons)


def carries_same_patch(pr, earlier, current):
    """True when `earlier` and `current` carry the identical patch against the PR's base.

    The base and head branches are fetched first, so the comparison uses the base GitHub merges
    into. Any git error fails closed (template ADR 0014, amendment).
    """
    try:
        fetch_pr_branches(pr)
    except GitError:
        return False
    return identical_patch(f"refs/remotes/origin/{pr['baseRefName']}", earlier, current)


def fetch_pr_branches(pr, cwd=None):
    """Fetch the PR's base and head branches from origin; a git error raises GitError."""
    base, head = pr["baseRefName"], pr["headRefName"]
    run_git(["fetch", "--quiet", "--no-tags", "origin",
             f"+refs/heads/{base}:refs/remotes/origin/{base}",
             f"+refs/heads/{head}:refs/remotes/origin/{head}"], cwd=cwd)


def check_review(pr, sha, config, record_path=None, same_patch=None):
    verdicts = verdicts_of(pr)
    if not verdicts:
        raise Refused("review", f"no recorded reviewer verdict: the PR has no REVIEW-VERDICT; "
                                f"{NO_REVIEWER_VERDICT}")
    _, body, verdict, by = verdicts[-1]
    reviewed = REVIEWED_HEAD.search(body)
    if config.get("verdict_provenance", True) is not False:
        if not reviewed or not is_recorded(verdict, reviewed.group(1), verdict_record(record_path)):
            raise Refused("review", f"no recorded reviewer verdict: the latest REVIEW-VERDICT has "
                                    f"no local record, so a reviewer agent did not post it here; "
                                    f"{NO_REVIEWER_VERDICT}")
        void = void_verdict(verdict, reviewed.group(1), record_path,
                            required=records_required(config))
        if void:
            raise Refused("review", f"the latest REVIEW-VERDICT does not count: the Reviewer "
                                    f"session that posted it re-ran a denied command; {void}. "
                                    f"A fresh Reviewer must review the head (agent-delivery "
                                    f"Section 3, #1638)")
    if verdict != "APPROVE":
        raise Refused("review", f"the latest review verdict is {verdict}", "fix round")
    if not reviewed:
        raise Refused("review", "the approval does not cover the current head; review again")
    head = reviewed.group(1)
    if sha.startswith(head):
        return f"approved at {head[:12]} by the {by}"
    # The head moved after the approval: it carries over only to an identical patch, else a new
    # verdict covers the new head (agent-delivery Section 3, After the head moves; #577).
    new_verdict = (f"a new verdict is needed on {sha[:12]}: start a Reviewer on the delta "
                   "(agent-delivery Section 3)")
    if same_patch is not None and not FULL_SHA.match(head):
        # A prefix names a commit only up to uniqueness in the local object store.
        raise Refused("review", f"the approval for {head} does not cover the current head "
                                f"{sha[:12]}, and only a full 40-character REVIEWED-HEAD "
                                f"carries over to an identical patch; {new_verdict}")
    if same_patch is not None and same_patch(head, sha):
        return f"approved by the {by}; approval carried over from {head}: identical patch"
    raise Refused("review", f"the approval for {head} does not cover the current head "
                            f"{sha[:12]}: not an identical patch, so the approval does not carry "
                            f"over (the patches differ, or git could not compare them); "
                            f"{new_verdict}")


def ticket_ids(number):
    """The criterion ids of issue `number`, read with `scripts/lib/acceptance.py`."""
    issue = gh_json("issue", "view", number, "--json", "body")
    body = field(issue, "body", f"issue #{number}")
    if body is not None and not isinstance(body, str):
        raise Refused("github", f"issue #{number} has a body that is not text")
    return [criterion.id for criterion in criteria_of(body or "")]


def criteria_problems(body, ids):
    """What the verdict `body` leaves unanswered of `ids` and the story: an omitted id, an
    answer short of MET, no story answer, or a MET row of the strict table with no evidence
    (#1771); empty when it answers all of them MET."""
    answers = table_answers(body)
    omitted = [i for i in ids if i not in answers]
    problems = [f"omits {', '.join(omitted)}"] if omitted else []
    for name in ids + [STORY]:
        short = [a for a in answers.get(name, ()) if a != MET]
        if short:
            problems.append(f"marks {name} {short[0]}")
    if STORY not in answers:
        problems.append(f"lacks `{STORY}: {MET}`")
    bare = list(dict.fromkeys(row.id for row in table_rows(body)
                              if row.result == MET and not row.evidence))
    if bare:
        problems.append(f"gives {', '.join(bare)} no evidence (a MET row's Evidence cell is "
                        f"empty)")
    return problems


def check_criteria(pr, config=None, record_path=None):
    """Gate `criteria` (#1165): the approval answers every ticket id and the story MET.

    The closed tickets and the exemption come from `scripts/lib/closing.py`, PR Hygiene's
    reader too (#1337): a closing reference to another repository refuses, naming it. When
    `verdict_provenance` is on and a record of the approval on its head is void
    (`record_voids`), every APPROVE comment or review on that head must answer (#1771 AC4).
    """
    config = {} if config is None else config
    exempt = closing.exempt_kind(pr["baseRefName"], pr["headRefName"])
    if exempt:
        label = "sprint changelog" if exempt == "changelog" else exempt
        return (f"skipped: a {label} PR closes no ticket of its own; each ticket PR carried "
                "its own criteria")
    closed = closing.read(pr.get("body") or "", closing.repository_of(pr.get("url")))
    if closed.foreign:
        raise Refused("criteria", f"the PR body closes {', '.join(closed.foreign)} in another "
                                  "repository, whose criteria this helper cannot read (the "
                                  "repository is the PR's url); close a ticket of this "
                                  "repository, name the other with `Refs`, or the maintainer "
                                  "merges the PR")
    tickets = closed.tickets
    if not tickets:
        return "skipped: the PR body names no ticket with `Closes #<n>`"
    named = ", ".join(f"#{n}" for n in tickets)
    ids = list(dict.fromkeys(i for n in tickets for i in ticket_ids(str(n))))
    if not ids:
        return f"skipped: {named} has no criterion ids"
    # Gate `review` accepted the newest verdict: the table is read from it alone, unless a
    # record of that approval is void (#1735).
    verdicts = verdicts_of(pr)
    newest = verdicts[-1][1]
    problems = criteria_problems(newest, ids)
    if problems:
        raise Refused("criteria", f"the approval's criterion table for {named} "
                                  f"{'; '.join(problems)}; a Reviewer posts a verdict answering "
                                  f"each of {', '.join(ids)} and the story MET (`agent-delivery` "
                                  f"Section 3)")
    reviewed = REVIEWED_HEAD.search(newest)
    voids = ([reason for reason in record_voids(APPROVE, reviewed.group(1), record_path,
                                                 required=records_required(config)) if reason]
             if reviewed and config.get("verdict_provenance", True) is not False else [])
    if not voids:
        return f"the approval answers {', '.join(ids)} of {named} and the story MET"
    # The record ties no comment to its session (#1771 AC4): every APPROVE on the approved head
    # must answer, so the clean session's own comment is among those that pass.
    head = reviewed.group(1)
    for when, body, word, _ in verdicts:
        approved = REVIEWED_HEAD.search(body)
        if word != APPROVE or not approved or not same_head(head, approved.group(1)):
            continue
        problems = criteria_problems(body, ids)
        if problems:
            raise Refused("criteria", f"a record of the APPROVE on {head[:12]} is void "
                                      f"({'; '.join(voids)}), and no record ties a comment to "
                                      f"its session, so every APPROVE on that head must answer "
                                      f"the criteria: the APPROVE posted {when or 'at no time'} "
                                      f"for {named} {'; '.join(problems)}; the helper cannot "
                                      f"tell whether the clean record posted it, so the "
                                      f"maintainer merges the PR by hand")
    return (f"every APPROVE on {head[:12]} answers {', '.join(ids)} of {named} and the story MET "
            f"(a record of the approval is void, so none was read alone)")


def criteria_only(number):
    """`--criteria` (#1850 AC6): gate `criteria` alone, in any delivery mode and on any path,
    reading only. It compares the newest verdict's table, whatever its word, with the ids of
    the tickets the PR closes, and prints the gate's line: 0 when it passes or is skipped, 1
    when it refuses or the PR has no verdict. No other gate runs, no verdict record is read,
    and nothing is written: no merge, comment, or decision log."""
    try:
        pr = pr_view(number)
        if not verdicts_of(pr):
            raise Refused("criteria", "the PR has no REVIEW-VERDICT, so no table to compare "
                                      "with its tickets; start a Reviewer (agent-delivery "
                                      "Section 3)")
        detail = check_criteria(pr, {"verdict_provenance": False})
    except Refused as refusal:
        print(f"REFUSED {refusal.gate}: {refusal.reason}")
        return 1
    print(f"PASS    criteria: {detail}")
    return 0


def check_iterations(pr, config):
    limit = config.get("max_review_iterations")
    limit = DEFAULT_MAX_REVIEW_ITERATIONS if limit is None else limit
    # A CHANGES verdict posted as a comment and as a review on one head is one round (#1158).
    rounds = changes_rounds(posts_of(pr))
    if rounds > limit:
        raise Refused("iterations", f"{rounds} CHANGES rounds exceed max_review_iterations "
                                    f"({limit}); escalate to the maintainer")
    return f"{rounds} CHANGES round(s) (cap {limit})"


def glob_regex(pattern):
    """A regex for a whole-path glob: `**/` is zero or more directories, a final `/**` is
    everything below, `**` elsewhere is any characters; `*` and `?` never cross a `/`."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:[^/]*/)*")
            i += 3
        elif pattern.startswith("/**", i) and i + 3 == len(pattern):
            out.append("/.+")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z", re.DOTALL)


def glob_match(path, pattern):
    """Whether the repository path matches the glob as a whole."""
    return glob_regex(pattern).match(path) is not None


def size_excludes(config):
    """pr_size_exclude: globs that do not count against max_pr_lines; absent or null is the
    default, any other value than a list of strings is refused."""
    value = config.get("pr_size_exclude")
    if value is None:
        return list(DEFAULT_PR_SIZE_EXCLUDE)
    if not isinstance(value, list) or not all(isinstance(entry, str) for entry in value):
        raise Refused("size", f"pr_size_exclude must be a list of glob patterns in "
                              f".agents/config.json, not {value!r}; [] counts every file")
    return value


def size_moves(config):
    """pr_size_moves (#1330): once, free, or twice; absent or null is once, any other value is
    refused."""
    value = config.get("pr_size_moves")
    if value is None:
        return "once"
    if not isinstance(value, str) or value not in PR_SIZE_MOVES:
        raise Refused("size", f"pr_size_moves must be once, free, or twice in "
                              f".agents/config.json, not {value!r}")
    return value


def moved_counts(diff, numstat, payload=None):
    """(moved added, moved deleted, other changed) lines of the colored moved-line diff.

    The added and deleted totals must equal `--numstat` of the same diff (a binary file counts
    no line in either), and `payload`, the (added, deleted) totals the PR payload counts in the
    same paths, when given: any difference raises GitError, since git then did not see what the
    payload counted (a file local gitattributes make binary, for one) and the count is in doubt.
    """
    counts = dict.fromkeys(MOVE_LINES.values(), 0)
    for line in diff.split(b"\n"):
        for opening, kind in MOVE_LINES.items():
            if line.startswith(opening):
                counts[kind] += 1
    added = deleted = binary = 0
    for line in numstat.splitlines():
        fields = line.split(b"\t", 2)
        try:
            if fields[:2] == [b"-", b"-"]:
                binary += 1
            else:
                added, deleted = added + int(fields[0]), deleted + int(fields[1])
        except (ValueError, IndexError):
            raise GitError(f"git diff --numstat: unreadable line {line!r}")
    read = (counts["added"] + counts["moved added"], counts["deleted"] + counts["moved deleted"])
    if read != (added, deleted):
        raise GitError(f"the moved-line diff reads {read[0]} added and {read[1]} deleted lines, "
                       f"but git diff --numstat counts {added} added and {deleted} deleted")
    if payload is not None and tuple(payload) != (added, deleted):
        cause = f"; git reads {binary} of them as binary" if binary else ""
        raise GitError(f"git diff reads {added} added and {deleted} deleted lines in the counted "
                       f"paths, but the PR counts {payload[0]} added and {payload[1]} "
                       f"deleted{cause}")
    return counts["moved added"], counts["moved deleted"], counts["added"] + counts["deleted"]


def move_git(step, args, cwd=None):
    """The output of `git <GIT_OPTIONS> <args>` as bytes; a failure raises GitError naming
    `step`."""
    try:
        return run_git([*GIT_OPTIONS, *args], cwd=cwd, raw=True)
    except GitError as error:
        raise GitError(f"git {step}: {str(error).split(': ', 1)[-1]}") from error


def count_moves(pr, paths, payload):
    """moved_counts of the PR's diff from its merge base with the fetched base to its head,
    limited to `paths` (literal pathspecs) and checked against the payload's (added, deleted)
    totals in them. Any git error raises GitError."""
    top = move_git("rev-parse", ["rev-parse", "--show-toplevel"]).decode().rstrip("\n")
    fetch_pr_branches(pr, cwd=top)
    sha = pr["headRefOid"]
    base = move_git("merge-base", ["merge-base", f"refs/remotes/origin/{pr['baseRefName']}",
                                   sha], cwd=top).decode().strip()
    colors = [arg for key, value in MOVE_COLORS for arg in ("-c", f"color.diff.{key}={value}")]
    pathspecs = ["--", *sorted(paths)]
    diff = move_git("diff", [*MOVE_DIFF_CONTEXT, *colors, "--literal-pathspecs", "diff",
                             *MOVE_DIFF_OPTIONS, base, sha, *pathspecs], cwd=top)
    numstat = move_git("diff --numstat", [*MOVE_DIFF_CONTEXT, "--literal-pathspecs", "diff",
                                          "--numstat", *MOVE_DIFF_COMMON, base, sha, *pathspecs],
                       cwd=top)
    return moved_counts(diff, numstat, payload)


def check_size(pr, kind, config):
    excludes = size_excludes(config)
    moves = size_moves(config)
    limit = config.get("max_pr_lines")
    if kind != "ticket" or not limit:
        return "no line cap for this route"
    excluded = added = deleted = 0
    counted = set()
    for f in pr["files"]:
        if TEST_PATH.search(f["path"]):
            continue
        # A rename counts as excluded only when its old path is excluded too.
        paths = [f["path"]] + ([f["previousPath"]] if f.get("previousPath") else [])
        if all(any(glob_match(p, pattern) for pattern in excludes) for p in paths):
            excluded += f["additions"] + f["deletions"]
        else:
            added, deleted = added + f["additions"], deleted + f["deletions"]
            counted.update(paths)
    code = added + deleted
    not_counted = f"{excluded} lines in pr_size_exclude paths not counted"
    split = ""
    # Moves can only lower the count, so git is read only over the cap (#1330). The payload's
    # count stays the source: git's moved lines are only subtracted from it, and git's totals
    # must match the payload's, so a file git does not see as the payload does never drops out.
    if code > limit and moves != "twice":
        try:
            moved_added, moved_deleted, _ = count_moves(pr, counted, (added, deleted))
        except GitError as error:
            raise Refused("size", f"{code} code lines changed; max_pr_lines is {limit} "
                                  f"({not_counted}); moved lines could not be counted: {error}")
        lowered = code - moved_deleted - (moved_added if moves == "free" else 0)
        lowered = max(0, min(code, lowered))
        other = max(0, code - moved_added - moved_deleted)
        if lowered < code:
            code = lowered
            split = (f"{moved_added} moved, counted once, {other} other" if moves == "once"
                     else f"{moved_added} moved, not counted")
    if code > limit:
        lines = f"{code} code lines changed" + (f" ({split})" if split else "")
        raise Refused("size", f"{lines}; max_pr_lines is {limit} ({not_counted})")
    return f"{code} code lines ({split + '; ' if split else ''}cap {limit}); {not_counted}"


def check_attribution(pr):
    texts = [pr.get("body") or ""]
    texts += [f"{c.get('messageHeadline', '')}\n{c.get('messageBody', '')}" for c in pr["commits"]]
    for text in texts:
        if AI_ATTRIBUTION.search(text):
            raise Refused("attribution", "AI attribution found (AGENTS.md §8)")
    for commit in pr["commits"]:
        for author in commit.get("authors") or []:
            if not isinstance(author, dict):
                raise Refused("github", "a commit author is not an object")
            values = [author.get(key) for key in ("login", "name", "email")]
            if any(AI_IDENTITY.match((value or "").strip()) for value in values):
                raise Refused("attribution", "AI attribution found (AGENTS.md §8): commit "
                                             f"author {author.get('name') or author.get('login')}")
    return "no AI attribution"


def subject_limits(config):
    """(target, max) from the config, as scripts/pr_checks.py reads them; invalid is refused."""
    limit = config.get("commit_subject_max", DEFAULT_SUBJECT_MAX)
    if type(limit) is not int or limit < 1:
        raise Refused("subjects", f"commit_subject_max must be a positive integer, not {limit!r}")
    target = config.get("commit_subject_target", min(DEFAULT_SUBJECT_TARGET, limit))
    if type(target) is not int or target < 1:
        raise Refused("subjects", "commit_subject_target must be a positive integer, "
                                  f"not {target!r}")
    if target > limit:
        raise Refused("subjects", f"commit_subject_target ({target}) must not exceed "
                                  f"commit_subject_max ({limit})")
    return target, limit


def check_subjects(pr, config):
    """The gate's detail and its warnings: subjects over the target, each naming its commit."""
    target, limit = subject_limits(config)
    entries = [(f"{(c.get('oid') or '?')[:12]}: {s} ({len(s)} chars)", len(s))
               for c in pr["commits"]
               for s in [c.get("messageHeadline") or ""] if not MERGE_SUBJECT.match(s)]
    too_long = [entry for entry, length in entries if length > limit]
    if too_long:
        raise Refused("subjects", f"commit subjects longer than {limit} characters "
                                  f"(commit_subject_max): {'; '.join(too_long)}")
    warnings = [entry for entry, length in entries if length > target]
    detail = f"{len(pr['commits'])} commit subjects of at most {limit} characters"
    if warnings:
        detail += (f"; over the {target}-character target (commit_subject_target): "
                   + "; ".join(warnings))
    return detail, warnings


# Gate `integrity` (template ADR 0070, decision 3; #1720): the integrity core and the stop
# check's reader of the sprint's start live in the policy directory beside this helper.
POLICY_DIR = Path(__file__).resolve().parent.parent / ".agents" / "policy"
HELPER_CHECKOUT = Path(__file__).resolve().parents[1]
PULL ="git --no-replace-objects pull --ff-only origin {branch}"


def integrity_modules():
    """(integrity, sprint_start) from the policy directory; Refused when they cannot be
    imported, since the gate fails closed."""
    if str(POLICY_DIR) not in sys.path:
        sys.path.insert(0, str(POLICY_DIR))
    try:
        import integrity
        from gate_on_stop import sprint_start
    except (ImportError, SyntaxError) as error:
        raise Refused("integrity", f"the integrity core in {POLICY_DIR} cannot be imported "
                                   f"({type(error).__name__}: {error})")
    return integrity, sprint_start


def integrity_branch(pr, kind):
    """The branch the Lead's code comes from, which the main checkout must hold: a sprint PR
    into `proto/<name>` (kind "sprint") is its head; a ticket or changelog PR its base."""
    return pr["headRefName"] if kind == "sprint" else pr["baseRefName"]


def check_integrity(pr, kind, start=None):
    """Gate `integrity`: checks (a) to (d) of the integrity core on the main checkout of the git
    directory holding `start` (default: the working directory) against E, origin's tip of
    `integrity_branch`. Every finding, a main checkout other than the one holding this helper,
    off that branch or detached, a failed or timed-out `git ls-remote`, and a HEAD other than
    E refuses, naming it."""
    integrity, sprint_start = integrity_modules()
    branch = integrity_branch(pr, kind)
    start = Path.cwd() if start is None else Path(start)
    try:
        _, common = integrity.git_dirs(start)
    except integrity.IntegrityError as error:
        raise Refused("integrity", f"no main checkout to check from {start}: {error}")
    if common.name != ".git":
        raise Refused("integrity", f"the common git directory {common} is not a main "
                                   "checkout's .git, so there is no main checkout to check")
    main = common.parent
    # A `.git` pointer file at the working directory's top can name any git directory: only
    # the main checkout that holds this helper is checked.
    if main.resolve() != HELPER_CHECKOUT:
        raise Refused("integrity", f"the main checkout found from {start}, {main.resolve()}, is "
                                   f"not {HELPER_CHECKOUT}, the checkout that holds this "
                                   f"helper; run `python3 scripts/agent_merge.py` from "
                                   f"{HELPER_CHECKOUT}")
    findings = integrity.check_git_directory(main)
    if findings:
        raise Refused("integrity", "; ".join(findings))
    switch = f"git -C {main} switch {branch}"
    try:
        ref = integrity._git(main, "rev-parse", "--symbolic-full-name", "HEAD")
    except integrity.IntegrityError as error:
        raise Refused("integrity", f"the main checkout's branch cannot be read: {error}")
    ref = ref.decode("utf-8", "replace").strip()
    if ref != f"refs/heads/{branch}":
        state = "detached" if ref == "HEAD" else f"on {ref.removeprefix('refs/heads/')}"
        raise Refused("integrity", f"the main checkout {main} is {state}, not on {branch}, the "
                                   f"branch the Lead's code comes from for this PR; switch it "
                                   f"back with `{switch}`", next=switch)
    try:
        expected = integrity.expected_commit(main, branch)
    except integrity.RemoteUnavailable as error:
        raise Refused("integrity", f"E is unknown, so the gate fails closed: `git ls-remote "
                                   f"origin refs/heads/{branch}` failed or timed out ({error})",
                      next="run the dry run again once origin answers")
    except integrity.IntegrityError as error:
        raise Refused("integrity", str(error))
    try:
        head = integrity._git(main, "rev-parse", "--verify", "HEAD^{commit}")
    except integrity.IntegrityError as error:
        raise Refused("integrity", f"the main checkout's HEAD cannot be read: {error}")
    head = head.decode("ascii").strip()
    if head != expected:
        pull = PULL.format(branch=branch)
        raise Refused("integrity", f"the main checkout {main} is at {head}, not at E {expected}, "
                                   f"origin's {branch}; the Lead runs `{pull}`, then `git fsck "
                                   f"--no-dangling` (agent-delivery Section 11)", next=pull)
    since = sprint_start(common, branch)
    findings = integrity.check_protected(main, expected) + integrity.check_role_starts(
        common / integrity.LAUNCH_RECORD, main / integrity.SESSION_RECORDS, since=since)
    if findings:
        raise Refused("integrity", "; ".join(findings))
    read = (f"since {since.isoformat(timespec='seconds')}" if since else
            f"every record, since no reflog of {branch} names the sprint's start")
    return (f"the main checkout {main} is on {branch} at E {expected[:12]}; checks (a) to (d) "
            f"found nothing ((d) read {read})")


def log_decision(path, pr, head, decision, reason, gate=None):
    """Append one decision as a JSON line to the merge decision log."""
    entry = {"decision": decision, "pr": int(pr) if str(pr).isdigit() else pr, "head": head,
             "gate": gate, "reason": reason,
             "time": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    with open_log(path) as log:
        log.write(json.dumps(entry) + "\n")


def open_log(path):
    """The merge decision log, opened for append; an OSError means it cannot be written."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return open(path, "a", encoding="utf-8")


def merged_state(number, sha):
    """Read the PR back after `gh pr merge`: ("merged", "queued", or "unknown", detail).

    Only MERGED at the checked head is "merged". An OPEN PR, or a read that fails, is read again
    up to MERGE_READS times; MERGED at another head or CLOSED cannot change, so it ends the reads.
    """
    for reads in range(1, MERGE_READS + 1):
        try:
            pr = gh_json("pr", "view", number, "--json", MERGED_FIELDS)
            state = field(pr, "state", "pr view payload")
            head = field(pr, "headRefOid", "pr view payload")
        except Refused as refusal:
            outcome, detail = "unknown", f"the PR state could not be read ({refusal.reason})"
        else:
            if state == "MERGED":
                if head == sha:
                    return "merged", f"GitHub shows the PR MERGED at {sha}"
                return "unknown", (f"GitHub shows the PR MERGED at {head}, not at the checked "
                                   f"head {sha}")
            if state != "OPEN":
                return "unknown", f"GitHub shows the PR {state}, not MERGED"
            if pr.get("autoMergeRequest"):
                outcome, detail = "queued", "GitHub shows the PR still OPEN with auto-merge on"
            else:
                outcome, detail = "unknown", ("GitHub shows the PR still OPEN without auto-merge "
                                              "(in a merge queue, or not merged yet)")
        if reads < MERGE_READS:
            time.sleep(MERGE_WAIT_SECONDS)
    return outcome, f"{detail} after {MERGE_READS} reads {MERGE_WAIT_SECONDS} s apart"


def merged_head(pr, sha, config=None):
    """The `HEAD` lines a confirmed merge prints about its head branch (#786).

    The one delete command of the head, leased at the merged head `sha` as `agents_clean.py
    --remote` leases each head (#1478), naming no actor: who runs it is `agent-delivery`
    Section 9, Remote ticket heads (#1509; AGENTS.md Section 5: every remote delete is
    confirmed), only when the head is a sprint ticket branch, origin still
    has it at the merged head `sha`, and no other open PR uses it; otherwise one
    line saying why it is kept. With `remote_cleanup` `sprint_batch` (#1092), one line leaving
    the head to the sprint's `--remote --delete --sprint` step, one leased delete per head
    (#1478), with no read; who runs it is `agent-delivery` Section 9, Remote ticket heads. With
    `ci` (#1494), one line leaving the head to the sprint cleanup workflow, which deletes it
    when the maintainer merges the sprint PR, naming the sweep and the hand command only as
    fallbacks, with no read. Any other value prints no command and names it.
    Nothing here deletes or writes.
    """
    head = pr["headRefName"]
    if ticket_kind(head) != "sprint":
        return [f"HEAD    {head} kept: not a sprint ticket branch; nothing to delete"]
    cleanup = (config or {}).get("remote_cleanup", "per_pr")
    if cleanup == "sprint_batch":
        return [f"HEAD    {head} left for the sprint's delete step (remote_cleanup is "
                "sprint_batch): after the maintainer merges the sprint PR, "
                "`python3 scripts/agents_clean.py --remote --delete --sprint <sprint issue>` "
                "runs one leased delete per head; the Integrator lists it with "
                "`scripts/agents_clean.py --remote --sprint <sprint issue>` in the sprint PR; "
                "who runs the delete: `agent-delivery` Section 9, Remote ticket heads"]
    if cleanup == "ci":
        return [f"HEAD    {head} left for the sprint cleanup (remote_cleanup is ci): it is "
                "deleted by CI when the maintainer merges the sprint PR, one leased delete "
                "per head by `.github/workflows/sprint-cleanup.yml`, recorded on the sprint "
                "issue; only as fallbacks, when that run kept it: the sweep "
                "`gh workflow run sprint-cleanup.yml -f delete=true`, or "
                "`python3 scripts/agents_clean.py --remote --delete --sprint <sprint issue>`; "
                "who runs them: `agent-delivery` Section 9, Remote ticket heads"]
    if cleanup not in REMOTE_CLEANUP:
        return [f"HEAD    {head} kept: remote_cleanup must be one of "
                + ", ".join(REMOTE_CLEANUP) + f" in .agents/config.json, not {cleanup!r}; "
                "no delete command printed"]
    try:
        tip = base_tip(head)
    except Refused as refusal:
        return [f"HEAD    {head} kept: its tip on origin could not be read ({refusal.reason})"]
    if tip != sha:
        return [f"HEAD    {head} kept: origin has it at {tip[:12]}, not at the merged head "
                f"{sha[:12]}"]
    try:
        pulls = gh_json("pr", "list", "--head", head, "--state", "open", "--json", "number")
        numbers = [field(pull, "number", "pr list entry") for pull in pulls]
        others = [number for number in numbers if str(number) != str(pr["number"])]
    except (Refused, TypeError) as error:
        reason = getattr(error, "reason", str(error))
        return [f"HEAD    {head} kept: its open PRs could not be read ({reason})"]
    if others:
        return [f"HEAD    {head} kept: open PR "
                + ", ".join(f"#{number}" for number in others) + " uses it"]
    return [f"HEAD    {head} is merged at {sha[:12]} and no open PR uses it; its delete, "
            "leased at the merged head, is this command; who runs it: `agent-delivery` "
            "Section 9, Remote ticket heads (AGENTS.md Section 5: every remote delete is "
            "confirmed; this helper deletes nothing):",
            f"        git push origin --force-with-lease=refs/heads/{head}:{sha} "
            f"--delete {head}"]


def json_shape(value):
    """The JSON name of a parsed value's type, for a refusal that names the shape found (#379)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, (int, float)):
        return "a number"
    return {str: "a string", list: "an array"}.get(type(value), type(value).__name__)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pr", help="pull request number")
    parser.add_argument("--dry-run", action="store_true", help="evaluate the gates only")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--verdict-record", type=Path, default=None,
                        help=f"default: <git common dir>/{VERDICT_RECORD}")
    parser.add_argument("--decision-log", type=Path, default=None,
                        help=f"default: <git common dir>/{MERGE_DECISIONS}")
    parser.add_argument("--criteria", action="store_true",
                        help="run gate criteria alone, in any mode, reading only (#1850)")
    args = parser.parse_args(argv)
    if args.criteria:
        return criteria_only(args.pr)
    log_path = args.decision_log
    if log_path is None:
        common = git_common_dir()
        if common is None:
            print("REFUSED log: no git common directory for the merge decision log; run this "
                  "from the repository")
            return 1
        log_path = common / MERGE_DECISIONS

    passed, sha = [], None
    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise Refused("config", f"{args.config} must be a JSON object ({{...}}) at the top "
                                    f"level, not {json_shape(config)}")
        # Gates 1 to 4 run on each read; the gates after `state` judge the last one, so a head
        # that moved during the wait is the head they check.
        for reads in range(1, STATE_READS + 1):
            passed.clear()
            pr = pr_view(args.pr)
            pr["files"] = changed_files(pr)
            sha = pr["headRefOid"]
            kind, detail = check_route(pr, config)
            passed.append(("route", detail))
            passed.append(("pause", check_pause()))
            passed.append(("protected", check_protected(pr, config, kind)))
            passed.append(("rules", check_rules(pr, config)))
            if not state_pending(pr) or reads == STATE_READS:
                break
            print(f"WAITING state: GitHub merge state is UNKNOWN; reading PR #{args.pr} again "
                  f"in {STATE_WAIT_SECONDS} s (read {reads + 1} of {STATE_READS})", flush=True)
            time.sleep(STATE_WAIT_SECONDS)
        passed.append(("state", check_state(pr, reads)))
        passed.append(("checks", check_runs(sha)))
        detail, behind = check_current(pr, sha, config)
        passed.append(("current", detail))
        passed.append(("tip", check_tip(pr, config, behind)))
        passed.append(("review", check_review(
            pr, sha, config, args.verdict_record,
            same_patch=lambda earlier, current: carries_same_patch(pr, earlier, current))))
        passed.append(("criteria", check_criteria(pr, config, args.verdict_record)))
        passed.append(("iterations", check_iterations(pr, config)))
        passed.append(("size", check_size(pr, kind, config)))
        passed.append(("attribution", check_attribution(pr)))
        detail, warnings = check_subjects(pr, config)
        passed.append(("subjects", detail))
        # Last, right before the merge (template ADR 0070, decision 3; #1720).
        passed.append(("integrity", check_integrity(pr, kind)))
    except Refused as refusal:
        for gate, detail in passed:
            print(f"PASS    {gate}: {detail}")
        print(f"REFUSED {refusal.gate}: {refusal.reason}")
        if args.dry_run:
            print(next_action(refusal, sha))
        log_decision(log_path, args.pr, sha, "refused", refusal.reason, refusal.gate)
        return 1
    except Exception as error:
        # A crash merges nothing, but it still leaves its decision line.
        log_decision(log_path, args.pr, sha, "error", f"{type(error).__name__}: {error}")
        raise

    for gate, detail in passed:
        print(f"PASS    {gate}: {detail}")
    for warning in warnings:
        print(f"WARNING subjects: {warning}")
    review = dict(passed)["review"]
    if args.dry_run:
        print(f"DRY RUN: every gate passed; PR #{args.pr} was not merged.")
        log_decision(log_path, args.pr, sha, "dry-run", f"every gate passed; {review}")
        return 0
    # A merge never happens without its decision line: check the log takes one first.
    try:
        open_log(log_path).close()
    except OSError as error:
        print(f"REFUSED log: the merge decision log cannot be written ({error}); "
              "nothing was merged")
        return 1
    try:
        base_unmoved(pr)
        gh("pr", "merge", args.pr, "--merge", "--match-head-commit", sha)
    except Refused as refusal:
        print(f"REFUSED merge: {refusal.reason}")
        log_decision(log_path, args.pr, sha, "refused", refusal.reason, "merge")
        return 1
    # Report, log, and audit a merge only once GitHub shows it at the checked head (#759).
    outcome, detail = merged_state(args.pr, sha)
    if outcome != "merged":
        print(f"{outcome.upper():<7} merge: PR #{args.pr} at {sha[:12]}: {detail}; read "
              f"`gh pr view {args.pr}` before acting on it as merged")
        log_decision(log_path, args.pr, sha, outcome, detail, "merge")
        return 1
    log_decision(log_path, args.pr, sha, "merged", f"every gate passed; {review}")
    audit = "\n".join(["Merged by `scripts/agent_merge.py` (template ADRs 0007, 0008) at "
                       f"`{sha}` after these gates passed:", ""]
                      + [f"- **{gate}**: {detail}" for gate, detail in passed])
    gh("pr", "comment", args.pr, "--body", audit)
    print(f"MERGED  PR #{args.pr} at {sha[:12]}")
    for line in merged_head(pr, sha, config):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
