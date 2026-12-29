"""Tests for scripts/agent_merge.py, the verified agent merge helper (template ADRs 0007, 0008).

A fake `gh` on PATH serves canned pull request, changed-file, check-run, and compare data from a
scenario file and records every call, so each gate can be exercised without GitHub.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import atexit
import errno
import importlib.util
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from pathlib import Path
from unittest import mock

# The Grok adapter run in process judges the template's rules, never a project's file (#1314).
from policy_isolation import setUpModule  # noqa: F401
from python_fake import write_python_fake
import runtime_table
from script_harness import QUIET_GIT, bare_push_target, copy_of_fixture, run_script


BRANCH_PATTERNS = ("SPRINT_BRANCH", "TICKET_BRANCH", "HOTFIX_BRANCH", "BACK_MERGE_BRANCH")


def load_module(path, name):
    """Import the module at `path` under `name` without touching sys.path."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def pattern_drift(shared, copy, names):
    """The names whose compiled pattern is missing from `copy` or differs from `shared`."""
    return [name for name in names if getattr(copy, name, None) is None
            or getattr(shared, name).pattern != getattr(copy, name).pattern]


REPO_ROOT = Path(__file__).resolve().parents[3]
HELPER = REPO_ROOT / "scripts" / "agent_merge.py"
VERDICTS = REPO_ROOT / "scripts" / "lib" / "verdicts.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
HEAD = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
# The helper's bound on reading an UNKNOWN merge state again (ticket 16.3).
STATE_READS, STATE_WAIT_SECONDS = 6, 30
# The helper's bound on reading the PR back after `gh pr merge` (ticket 46.2).
MERGE_READS, MERGE_WAIT_SECONDS = 3, 5
RELAXATION_OFF = {"max_behind_commits": 0, "max_unverified_merges": 3,
                  "shared_paths": [".agents/config.json", "Makefile"],
                  "merge_overlap_exempt": ["docs/"]}


def installer_relaxation_defaults(installer):
    """Return the relaxation values `scripts/install.sh` writes into a config that lacks them."""
    found = re.findall(r'^config\.setdefault\("(\w+)", (.+)\)$', installer.read_text(), re.M)
    return {key: json.loads(value) for key, value in found if key in RELAXATION_OFF}


def template_config(root):
    """Return root's config when root is the template repository, else None.

    The template's config is the shipped default: the installer copies it into a new project and
    then names the project, and refuses to target the template itself, so only the template
    keeps the `{{PROJECT_NAME}}` placeholder.
    """
    config = json.loads((root / ".agents" / "config.json").read_text())
    return config if config.get("project_name") == "{{PROJECT_NAME}}" else None

def load_helper():
    """Import scripts/agent_merge.py as a module, to test one of its functions directly."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("agent_merge_under_test", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FAKE_GH = textwrap.dedent('''\
    import json, os, sys
    args = sys.argv[1:]
    scenario = json.load(open(os.environ["FAKE_GH_SCENARIO"]))
    with open(os.environ["FAKE_GH_LOG"], "a") as log:
        log.write(json.dumps(args) + "\\n")
    raw = scenario.get("raw", {})

    def nth_read(reads, same_call):
        """The answer to this read: the n-th call like it in the log, the last one repeating."""
        with open(os.environ["FAKE_GH_LOG"]) as log:
            n = sum(same_call(json.loads(line)) for line in log)
        return reads[min(n, len(reads)) - 1]

    if args[:2] == ["pr", "view"]:
        # `pr_reads` changes the PR on each read (the last one repeats): this read is the n-th
        # `pr view` in the log, which already holds this call.
        reads = scenario.get("pr_reads", [{}])
        with open(os.environ["FAKE_GH_LOG"]) as log:
            calls = [json.loads(line) for line in log]
        merges = [i for i, call in enumerate(calls) if call[:2] == ["pr", "merge"]]
        if merges:
            # The read-back after `pr merge`: `merged_reads` answers each one in turn (the last
            # repeats; `null` is a server error), by default MERGED at the head the PR had.
            n = sum(call[:2] == ["pr", "view"] for call in calls[merges[-1]:])
            after = scenario.get("merged_reads", [{"state": "MERGED"}])
            read = after[min(n, len(after)) - 1]
            if read is None:
                sys.exit("gh: Server Error (HTTP 502)")
            print(json.dumps({**scenario["pr"], **reads[-1], "autoMergeRequest": None,
                              "mergeCommit": {"oid": "c" * 40}, **read}))
            sys.exit(0)
        n = sum(call[:2] == ["pr", "view"] for call in calls)
        pr = {**scenario["pr"], **reads[min(n, len(reads)) - 1]}
        print(raw["pr"] if "pr" in raw else json.dumps(pr))
    elif args[0] == "api" and "/pulls/12/files" in args[-1]:
        # REST pages of 100, written back to back as older gh releases do with --paginate.
        # `files_reads` changes the list on each read, as `pr_reads` does.
        files = nth_read(scenario.get("files_reads", [scenario["files"]]),
                         lambda call: call[0] == "api" and "/pulls/12/files" in call[-1])
        pages = [files[i:i + 100] for i in range(0, len(files), 100)] or [[]]
        if "--paginate" not in args:
            pages = pages[:1]
        print(raw["files"] if "files" in raw
              else "".join(json.dumps(page) for page in pages))
    elif args[0] == "api" and "/actions/runs?head_sha=" in args[-1]:
        # REST pages of 100, as one object each, the way gh writes them with --paginate;
        # `head_runs: null` answers with a server error, `head_runs_total` overrides the count.
        runs = scenario.get("head_runs", [])
        if runs is None:
            sys.exit("gh: Server Error (HTTP 502)")
        pages = [runs[i:i + 100] for i in range(0, len(runs), 100)] or [[]]
        if "--paginate" not in args:
            pages = pages[:1]
        total = scenario.get("head_runs_total", len(runs))
        print(raw["head_runs"] if "head_runs" in raw else "".join(
            json.dumps({"total_count": total, "workflow_runs": page}) for page in pages))
    elif args[0] == "api" and "/actions/runs/" in args[-1] and "/jobs" in args[-1]:
        # The jobs of a merge check (#1244): `run_jobs` maps a run id to its jobs, by default
        # the gate job with the run's id; `null` answers with a server error.
        run_id = args[-1].split("/actions/runs/", 1)[1].split("/", 1)[0]
        jobs = scenario.get("run_jobs", {}).get(
            run_id, [{"id": int(run_id), "name": "Universal Quality Gate"}])
        if jobs is None:
            sys.exit("gh: Server Error (HTTP 502)")
        print(json.dumps({"total_count": len(jobs), "jobs": jobs}))
    elif args[0] == "api" and "/check-runs/" in args[-1] and "/annotations" in args[-1]:
        # `annotations` maps a check run id to its annotations, by default none; `null` answers
        # with a server error.
        check = args[-1].split("/check-runs/", 1)[1].split("/", 1)[0]
        notes = scenario.get("annotations", {}).get(check, [])
        if notes is None:
            sys.exit("gh: Server Error (HTTP 502)")
        print(json.dumps(notes))
    elif args[0] == "api" and "/check-runs" in args[-1]:
        # REST pages of 100, as one object each; `checks_total` overrides the count.
        checks = scenario["checks"]
        pages = [checks[i:i + 100] for i in range(0, len(checks), 100)] or [[]]
        if "--paginate" not in args:
            pages = pages[:1]
        total = scenario.get("checks_total", len(checks))
        print(raw["checks"] if "checks" in raw else "".join(
            json.dumps({"total_count": total, "check_runs": page}) for page in pages))
    elif args[0] == "api" and "/commits/" in args[1] and args[1].endswith("/pulls"):
        # The PRs GitHub links to one commit on the base; `null` answers with a server error.
        sha = args[1].split("/commits/", 1)[1].split("/", 1)[0]
        pulls = scenario.get("commit_pulls", {}).get(sha, [])
        if pulls is None:
            sys.exit("gh: Server Error (HTTP 502)")
        print(json.dumps(pulls))
    elif args[0] == "api" and "/compare/" in args[1]:
        # `compares` answers by the left side: a merge base, or the commit a push gate verified.
        left = args[1].split("/compare/", 1)[1].split("...", 1)[0]
        compares = scenario.get("compares", {})
        if left in compares and compares[left] is None:
            sys.exit("gh: Server Error (HTTP 502)")
        print(json.dumps(compares[left] if left in compares else scenario["compare"]))
    elif args[0] == "api" and "/git/trees/" in args[1]:
        # `trees` maps a commit or tree SHA to its entries; a missing SHA is a 404.
        sha = args[1].split("/git/trees/", 1)[1]
        entries = scenario.get("trees", {}).get(sha)
        if entries is None:
            sys.exit("gh: Not Found (HTTP 404)")
        print(json.dumps({"sha": sha, "tree": entries,
                          "truncated": sha in scenario.get("truncated", [])}))
    elif (args[0] == "api" and "/git/ref/heads/" in args[1] and args[1].split("/git/ref/heads/",
            1)[1] == {**scenario["pr"], **scenario.get("pr_reads", [{}])[-1]}["headRefName"]):
        # The PR's head branch on origin after the merge (#786): `head_tips`, by default the
        # checked head; `null` is a 404, as for a branch GitHub already deleted.
        tip = scenario.get("head_tips", [scenario["pr"]["headRefOid"]])[-1]
        if tip is None:
            sys.exit("gh: Not Found (HTTP 404)")
        ref = args[1].split("/git/ref/", 1)[1]
        print(json.dumps({"ref": "refs/" + ref, "object": {"sha": tip, "type": "commit"}}))
    elif args[0] == "api" and "/git/ref/heads/" in args[1]:
        # `base_tips` answers each read of the base branch tip in turn (the last repeats);
        # `null` answers with a server error.
        tip = nth_read(scenario.get("base_tips", ["b" * 40]),
                       lambda call: call[0] == "api" and "/git/ref/heads/" in call[1])
        if tip is None:
            sys.exit("gh: Server Error (HTTP 502)")
        ref = args[1].split("/git/ref/", 1)[1]
        print(json.dumps({"ref": "refs/" + ref, "object": {"sha": tip, "type": "commit"}}))
    elif args[0] == "api" and "/git/blobs/" in args[1]:
        # `blobs` maps a blob SHA to its text, served base64 as the REST blobs API does.
        import base64
        text = scenario.get("blobs", {}).get(args[1].split("/git/blobs/", 1)[1])
        if text is None:
            sys.exit("gh: Not Found (HTTP 404)")
        print(json.dumps({"encoding": "base64",
                          "content": base64.b64encode(text.encode()).decode()}))
    elif args[0] == "api" and "/git/commits/" in args[1]:
        # `merge_parents` maps a commit SHA to its parents; a missing SHA is a 404.
        sha = args[1].split("/git/commits/", 1)[1]
        parents = scenario.get("merge_parents", {}).get(sha)
        if parents is None:
            sys.exit("gh: Not Found (HTTP 404)")
        print(json.dumps({"sha": sha, "parents": [{"sha": parent} for parent in parents]}))
    elif (args[0] == "api" and "/actions/workflows/" in args[1]
            and "event=workflow_dispatch" in args[1]):
        # The merge checks of ci.yml (#1244): `dispatch_runs`, by default none; `null` answers
        # with a server error.
        runs = scenario.get("dispatch_runs", [])
        if runs is None:
            sys.exit("gh: Server Error (HTTP 502)")
        print(json.dumps({"total_count": len(runs), "workflow_runs": runs}))
    elif args[0] == "api" and "/actions/workflows/" in args[1]:
        if "push_runs" not in scenario:
            sys.exit("gh: Not Found (HTTP 404)")
        print(json.dumps({"workflow_runs": scenario["push_runs"]}))
    elif args[0] == "api" and "/rules/branches/" in args[1]:
        if "rules" not in scenario:
            sys.exit("gh: Resource not accessible by integration (HTTP 403)")
        print(raw["rules"] if "rules" in raw else json.dumps(scenario["rules"]))
    elif args[:2] == ["issue", "list"]:
        print(json.dumps(nth_read(scenario.get("paused_reads", [scenario.get("paused", [])]),
                                  lambda call: call[:2] == ["issue", "list"])))
    elif args[:2] == ["pr", "list"]:
        # The open PRs on a head branch (#786): `open_prs`, by default none; `null` is an error.
        pulls = scenario.get("open_prs", [])
        if pulls is None:
            sys.exit("gh: Server Error (HTTP 502)")
        print(json.dumps(pulls))
    elif args[:2] == ["issue", "view"]:
        # The ticket a PR closes (#1165): `tickets` maps its number to the issue, by default one
        # without criterion ids; `null` answers with a server error.
        tickets = scenario.get("tickets", {})
        if args[2] in tickets and tickets[args[2]] is None:
            sys.exit("gh: Server Error (HTTP 502)")
        print(json.dumps(tickets.get(args[2], {"body": ""})))
    elif args[:2] in (["pr", "merge"], ["pr", "comment"]):
        pass
    else:
        sys.exit("fake gh: unexpected call " + " ".join(args))
''')


def approve(head=HEAD, when="2026-09-28T12:00:00Z"):
    return {"body": f"Findings: none.\n\nREVIEW-VERDICT: APPROVE\nREVIEWED-HEAD: {head}",
            "createdAt": when}


# A ticket with criterion ids (#1163), one of them a (doc) criterion, and the Reviewer's own
# table per criterion and story on an approval (#1165; `agent-delivery` Section 3).
TICKET_BODY = ("## User Story\nAs the maintainer,\nI want the node advertised,\n"
               "so that peers find it.\n\n## Acceptance Criteria\n"
               "- **AC1** Given a node, When it starts, Then it advertises itself.\n"
               "- **AC2** (doc) Given the README, Then it names the advertisement.\n")
FULL_TABLE = ("AC1: MET", "AC2: MET", "STORY: MET")
# The strict table of #1771: its header and delimiter rows, then a row per id and the story.
STRICT_HEADER = ("| Criterion | Result | Evidence |", "|---|---|---|")
STRICT_TABLE = (*STRICT_HEADER, "| AC1 | MET | test_advertise passes |",
                "| AC2 | MET | the README names the advertisement |",
                "| STORY | MET | peers find the node |")


def approve_table(*lines, head=HEAD, when="2026-09-28T12:00:00Z"):
    """An approval whose body carries `lines`, the Reviewer's table."""
    table = "\n".join(lines)
    return {"body": f"Findings: none.\n\n{table}\n\nREVIEW-VERDICT: APPROVE\n"
                    f"REVIEWED-HEAD: {head}", "createdAt": when}


def ticketed(comments, body=TICKET_BODY, **overrides):
    """A ticket PR closing #7, whose body is `body`, with `comments` on the PR."""
    return scenario(pr={"comments": comments}, tickets={"7": {"body": body}}, **overrides)


def changes(round_number):
    return {"body": f"1. Fix it.\n\nREVIEW-VERDICT: CHANGES\nREVIEWED-HEAD: {'0' * 40}",
            "createdAt": f"2026-09-28T0{round_number}:00:00Z"}


def changed(path, additions=1, deletions=0, previous=None):
    """One entry of REST `pulls/<n>/files`; `previous` makes it a rename."""
    entry = {"filename": path, "status": "renamed" if previous else "modified",
             "additions": additions, "deletions": deletions}
    if previous:
        entry["previous_filename"] = previous
    return entry


# The rules GitHub reports on a sprint branch under .agents/rulesets/sprint-branches.json, and
# under sprint-branches.supervised.json (restricted updates).
DELEGATED_SPRINT_RULES = ["non_fast_forward", "pull_request", "required_status_checks"]
SUPERVISED_SPRINT_RULES = DELEGATED_SPRINT_RULES + ["update"]


def branch_rules(types, ruleset_id=7):
    """REST `rules/branches/<branch>`: one entry per active rule."""
    return [{"type": t, "ruleset_source_type": "Repository", "ruleset_id": ruleset_id}
            for t in types]


GATE = "Universal Quality Gate"
WORKFLOW, WORKFLOW_ID = "Quality Gate & CI/CD Pipeline", 390154267
HYGIENE, HYGIENE_ID = "PR Hygiene", 390154266
PR_RUN, PR_SUITE = 41953823593, 113685014936  # ntsrigaud/paddock #518, head e66f89d3
PUSH_RUN, PUSH_SUITE = 41953816635, 113684997057
OLD_HYGIENE, OLD_HYGIENE_SUITE = 41953823656, 113685015148  # its two PR Hygiene runs
NEW_HYGIENE, NEW_HYGIENE_SUITE = 41955656191, 113689735479
THIRD_HYGIENE, THIRD_HYGIENE_SUITE = 41955700000, 113689800000  # one more run of that key
EARLY, LATE = "2026-11-05T02:13:55Z", "2026-11-05T02:16:28Z"
NOT_STARTED = "0001-01-01T00:00:00Z"


JOB_IDS = itertools.count(127000000000)


def rest_run(name, conclusion, run_id, suite, started, job=None):
    """One entry of REST `commits/<sha>/check-runs`; a job without an id gets its own, as
    GitHub's check run ids are unique."""
    job = next(JOB_IDS) if job is None else job
    return {"id": job, "name": name, "status": "completed", "conclusion": conclusion,
            "started_at": started, "completed_at": started, "check_suite": {"id": suite},
            "details_url": f"https://github.com/ntsrigaud/paddock/actions/runs/{run_id}/job/{job}"}


def head_run(run_id, suite, event="pull_request", workflow=WORKFLOW, workflow_id=WORKFLOW_ID):
    """One entry of REST `actions/runs?head_sha=`, as paddock e66f89d3 returns it."""
    return {"id": run_id, "check_suite_id": suite, "name": workflow, "workflow_id": workflow_id,
            "event": event, "status": "completed", "conclusion": "success", "run_attempt": 1}


# The Quality Gate as `pull_request` and as `push`, and the two PR Hygiene runs of one head.
GATE_RUNS = [head_run(PR_RUN, PR_SUITE), head_run(PUSH_RUN, PUSH_SUITE, "push")]
HYGIENE_RUNS = [head_run(OLD_HYGIENE, OLD_HYGIENE_SUITE, workflow=HYGIENE, workflow_id=HYGIENE_ID),
                head_run(NEW_HYGIENE, NEW_HYGIENE_SUITE, workflow=HYGIENE, workflow_id=HYGIENE_ID)]
THREE_HYGIENE_RUNS = [*HYGIENE_RUNS, head_run(THIRD_HYGIENE, THIRD_HYGIENE_SUITE, workflow=HYGIENE,
                                              workflow_id=HYGIENE_ID)]
PR_GATE, PUSH_GATE = f"{WORKFLOW} / {GATE} (pull_request)", f"{WORKFLOW} / {GATE} (push)"
HYGIENE_NAME = f"{HYGIENE} / {HYGIENE} (pull_request)"


def hygiene_check(conclusion, old=True, started=EARLY, job=None, **fields):
    """One PR Hygiene job, of the older or the newer run on the head."""
    run_id, suite = ((OLD_HYGIENE, OLD_HYGIENE_SUITE) if old
                     else (NEW_HYGIENE, NEW_HYGIENE_SUITE))
    return {**rest_run(HYGIENE, conclusion, run_id, suite, started, job), **fields}


def scenario(files=None, **overrides):
    files = files if files is not None else [changed("src/zco/discovery.py", 120, 10),
                                             changed("tests/test_discovery.py", 500, 0)]
    pr = {
        "number": 12, "state": "OPEN", "isDraft": False, "mergeStateStatus": "CLEAN",
        "baseRefName": "feat/sprint-1-discovery", "headRefName": "feat/ticket-1.2-advertise",
        "headRefOid": HEAD, "body": "Closes #7", "comments": [approve()], "reviews": [],
        "changedFiles": len(files),
        "commits": [{"messageHeadline": "feat(discovery): advertise the node",
                     "messageBody": ""}],
    }
    pr.update(overrides.pop("pr", {}))
    data = {"pr": pr, "files": files,
            "checks": [{"name": "Universal Quality Gate", "status": "completed",
                        "conclusion": "success"}],
            "compare": {"behind_by": 0},
            "rules": branch_rules(DELEGATED_SPRINT_RULES)}
    data.update(overrides)
    return data


CONFIG = {"delivery_mode": "delegated", "max_pr_lines": 400}
# What the policy hook recorded when reviewer agents posted the verdicts above (template ADR 0014).
RECORDED = [{"verdict": verdict, "head": head, "agent_type": "reviewer"}
            for verdict in ("APPROVE", "CHANGES") for head in (HEAD, "0" * 40)]
PROTOTYPE = {**CONFIG, "delivery_mode": "prototype"}
SPRINT_INTO_PROTO = {"baseRefName": "proto/offline-demo", "headRefName": "feat/sprint-1-discovery"}
GIT_ENV = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
           "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", **QUIET_GIT}
SPRINT, TICKET = "feat/sprint-1-discovery", "feat/ticket-1.2-advertise"
# The config a main checkout commits so that check (c) of gate `integrity` reads its protected
# paths at E, not the merge helper's default, which these fixtures do not carry (#1720).
CLEAN_CONFIG = (".agents/config.json", json.dumps({"protected_paths": []}) + "\n")
# The helper and every module it can import, copied into each CleanCheckout and tracked there:
# gate `integrity` checks only the main checkout that holds the running helper (#1720).
HELPER_FILES = ("scripts/agent_merge.py",
                *(f"scripts/lib/{path.name}"
                  for path in sorted((REPO_ROOT / "scripts" / "lib").glob("*.py"))),
                *(f".agents/policy/{path.name}"
                  for path in sorted((REPO_ROOT / ".agents" / "policy").glob("*.py"))))


def copy_helper(work):
    """Copy HELPER_FILES into the checkout `work` and stage them for its first commit, so the
    helper `run_helper` runs from `work` is the copy `work` tracks."""
    for name in HELPER_FILES:
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO_ROOT / name, work / name)
    subprocess.run(["git", "add", "--", *HELPER_FILES], cwd=work, capture_output=True,
                   text=True, env={**os.environ, **GIT_ENV}, check=True, timeout=30)


class CleanCheckout:
    """A main checkout on the sprint branch at E, origin's tip, in which gate `integrity` finds
    nothing (template ADR 0070, decision 3; #1720): the state the other gates are tested in.

    Its config protects nothing, and it tracks `scripts/tool.py`, which check (c) hashes
    whatever protected_paths says, and a copy of the helper and its modules (HELPER_FILES),
    which `run_helper` runs when it runs from the checkout. `work` is the checkout, on
    `branch`, and `origin` the bare remote.
    """

    def __init__(self, root, branch=SPRINT):
        root = Path(root)
        self.work, self.origin = root / "work", root / "origin.git"
        bare_push_target(self.origin, env={**os.environ, **GIT_ENV})
        self.work.mkdir()
        self.git("init", "-q", "-b", branch)
        self.git("remote", "add", "origin", str(self.origin))
        for name, text in (CLEAN_CONFIG, ("scripts/tool.py", "print('tool')\n")):
            (self.work / name).parent.mkdir(parents=True, exist_ok=True)
            (self.work / name).write_text(text)
            self.git("add", name)
        copy_helper(self.work)
        self.git("commit", "-q", "-m", "chore: start")
        self.git("push", "-q", "origin", branch)

    @classmethod
    def copied_to(cls, root):
        """The checkout in `root`, a copy of one built elsewhere; it reads the copied origin."""
        checkout = cls.__new__(cls)
        root = Path(root)
        checkout.work, checkout.origin = root / "work", root / "origin.git"
        checkout.git("remote", "set-url", "origin", str(checkout.origin))
        return checkout

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.work, capture_output=True, text=True,
                              env={**os.environ, **GIT_ENV}, check=True,
                              timeout=30).stdout.strip()


_clean_checkouts = {}


def integrity_branch(data):
    """The branch gate `integrity` wants the main checkout on for the PR of scenario `data`:
    the head of a PR into `proto/<name>`, else the base; SPRINT for a payload with no names."""
    pr = data.get("pr")
    if not isinstance(pr, dict) or not isinstance(pr.get("baseRefName"), str):
        return SPRINT
    if pr["baseRefName"].startswith("proto/") and isinstance(pr.get("headRefName"), str):
        return pr["headRefName"]
    return pr["baseRefName"]


def clean_checkout(branch=SPRINT):
    """The work directory of one CleanCheckout on `branch` per test process, which `run_helper`
    runs from by default: built on first use, removed when the process ends. The helper only
    reads it. A name git refuses as a branch gets the SPRINT checkout: no route merges it."""
    valid = subprocess.run(["git", "check-ref-format", "--branch", branch], capture_output=True,
                           check=False, timeout=30).returncode == 0
    branch = branch if valid else SPRINT
    if branch not in _clean_checkouts:
        root = Path(tempfile.mkdtemp(prefix="clean-main-checkout-")).resolve()
        atexit.register(shutil.rmtree, root)
        _clean_checkouts[branch] = CleanCheckout(root, branch).work
    return _clean_checkouts[branch]


class RebasedTicket:
    """A real clone whose ticket branch was approved, then rebased onto a moved sprint branch.

    `reviewed` is the approved head, `rebased` the same change on top of the moved base; both
    are pushed to a bare `origin`, as a reviewer and an implementer working in worktrees leave
    them. The clone ends on the sprint branch at origin's tip, a main checkout gate
    `integrity` passes (#1720).
    """

    def __init__(self, root):
        root = Path(root)
        self.work = root / "work"
        bare_push_target(root / "origin.git", env={**os.environ, **GIT_ENV})
        self.work.mkdir()
        self.git("init", "-q", "-b", SPRINT)
        self.git("remote", "add", "origin", str(root / "origin.git"))
        (self.work / ".agents").mkdir()
        (self.work / CLEAN_CONFIG[0]).write_text(CLEAN_CONFIG[1])
        self.git("add", CLEAN_CONFIG[0])
        copy_helper(self.work)
        self.commit("discovery.py", "def advertise():\n    return None\n", "chore: start")
        self.git("push", "-q", "origin", SPRINT)
        self.git("switch", "-q", "-c", TICKET)
        self.reviewed = self.commit("discovery.py", "def advertise():\n    return 'node'\n",
                                    "feat(discovery): advertise the node")
        self.git("push", "-q", "origin", TICKET)
        # Another ticket merges into the sprint branch; the ticket is rebased onto it.
        self.git("switch", "-q", SPRINT)
        self.commit("README.md", "Discovery\n", "docs(readme): describe discovery")
        self.git("push", "-q", "origin", SPRINT)
        self.git("switch", "-q", TICKET)
        self.git("rebase", "-q", SPRINT)
        self.rebased = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "--force", "origin", TICKET)
        self.git("switch", "-q", SPRINT)
        (root / "heads.json").write_text(json.dumps([self.reviewed, self.rebased]))

    @classmethod
    def copied_to(cls, root):
        """The ticket in `root`, a copy of one built elsewhere; it pushes to the copied origin."""
        ticket = cls.__new__(cls)
        root = Path(root)
        ticket.work = root / "work"
        ticket.git("remote", "set-url", "origin", str(root / "origin.git"))
        ticket.reviewed, ticket.rebased = json.loads((root / "heads.json").read_text())
        return ticket

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.work, capture_output=True, text=True,
                              env={**os.environ, **GIT_ENV}, check=True,
                              timeout=30).stdout.strip()

    def commit(self, name, text, message):
        (self.work / name).write_text(text)
        self.git("add", name)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def amend_a_line(self):
        """Push a rebased head that also changes one line of the reviewed change."""
        self.git("switch", "-q", TICKET)
        self.rebased = self.commit("discovery.py", "def advertise():\n    return 'nodes'\n",
                                   "fix(discovery): pluralize")
        self.git("push", "-q", "origin", TICKET)
        self.git("switch", "-q", SPRINT)


class AgentMergeTest(unittest.TestCase):
    def run_helper(self, data, config=CONFIG, *extra, records=RECORDED, cwd=None,
                   decision_log=True, in_process=True, agent_records=(), helper=None):
        """Run the helper; from `cwd` (default: `clean_checkout`, a main checkout on the PR's
        `integrity_branch` in which gate `integrity` finds nothing). The helper run is
        `helper`, else the copy `cwd` holds (a CleanCheckout's), else this repository's.

        In process by default (script_harness); `in_process=False` starts a real interpreter.
        `agent_records` are the agent records (session_records.py) the helper reads, through
        AGENT_RECORDS_FILE, for the `deny_redo` records of a verdict's session (#1638).
        """
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.decision_log = tmp / "decisions.jsonl"
        if decision_log:
            extra = (*extra, "--decision-log", str(self.decision_log))
        (tmp / "verdicts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
        if agent_records is not None:  # None: no agent records file (#1735)
            (tmp / "agent_records.jsonl").write_text(
                "".join(json.dumps(r) + "\n" for r in agent_records))
        (tmp / "bin").mkdir()
        write_python_fake(tmp / "bin" / "gh", FAKE_GH)
        (tmp / "scenario.json").write_text(json.dumps(data))
        (tmp / "config.json").write_text(json.dumps(config))
        log = tmp / "gh.log"
        log.write_text("")
        env = {**os.environ, **GIT_ENV, "GIT_CEILING_DIRECTORIES": str(tmp.parent),
               "PATH": f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "FAKE_GH_SCENARIO": str(tmp / "scenario.json"), "FAKE_GH_LOG": str(log),
               "AGENT_RECORDS_FILE": str(tmp / "agent_records.jsonl")}
        args = ["12", "--config", str(tmp / "config.json"),
                "--verdict-record", str(tmp / "verdicts.jsonl"), *extra]
        cwd = cwd or clean_checkout(integrity_branch(data))
        if helper is None:
            copy = Path(cwd) / "scripts" / "agent_merge.py"
            helper = copy if copy.is_file() else HELPER
        # No compiled cache in the checkout: check (c) refuses one of a file outside P.
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if in_process:
            with mock.patch.object(sys, "dont_write_bytecode", True):
                result = run_script(helper, args, env=env, cwd=cwd)
        else:
            result = subprocess.run([sys.executable, str(helper), *args], env=env,
                                    cwd=cwd, capture_output=True, text=True, timeout=60,
                                    check=False)
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        return result, calls

    def assert_refused(self, data, reason, config=CONFIG, records=RECORDED, agent_records=()):
        result, calls = self.run_helper(data, config, records=records,
                                        agent_records=agent_records)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(reason, result.stdout + result.stderr)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls), "merged despite refusal")

    def test_a_ticket_pr_passing_every_gate_is_merged_at_its_head(self):
        # A real interpreter and a real `gh` process, end to end.
        result, calls = self.run_helper(scenario(), in_process=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(["pr", "merge", "12", "--merge", "--match-head-commit", HEAD], calls)
        self.assertTrue(any(c[:2] == ["pr", "comment"] for c in calls), "no audit comment")

    def assert_merged(self, data, config=CONFIG, records=RECORDED, agent_records=()):
        result, calls = self.run_helper(data, config, records=records,
                                        agent_records=agent_records)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(any(c[:2] == ["pr", "merge"] for c in calls), "not merged")

    def test_restricted_updates_on_the_base_are_refused_before_state(self):
        # Sprint 9: the supervised sprint ruleset stayed live after the switch to delegated, and
        # the merge failed only at gate `state` with "merge state is BLOCKED".
        data = scenario(pr={"mergeStateStatus": "BLOCKED"},
                        rules=branch_rules(SUPERVISED_SPRINT_RULES))
        for mode in ("delegated", "prototype"):
            with self.subTest(mode=mode):
                result, calls = self.run_helper(data, {**CONFIG, "delivery_mode": mode},
                                                "--dry-run")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED rules:", result.stdout)
                self.assertIn("restricts updates", result.stdout)
                self.assertIn("ruleset 7", result.stdout)
                self.assertIn(".agents/rulesets/sprint-branches.json", result.stdout)
                self.assertIn("Step 5c", result.stdout)
                self.assertIn("scripts/governance_check.py", result.stdout)
                self.assertNotIn("state", result.stdout.split("REFUSED")[0])
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))
                self.assertIn(["api", "repos/{owner}/{repo}/rules/branches/" + SPRINT], calls)

    def test_the_delegated_sprint_ruleset_passes_the_rules_gate(self):
        result, _ = self.run_helper(scenario(), CONFIG, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    rules:", result.stdout)
        gates = re.findall(r"^PASS +(\w+):", result.stdout, re.MULTILINE)
        self.assertEqual(gates[gates.index("rules") - 1:gates.index("rules") + 2],
                         ["protected", "rules", "state"])

    def test_restricted_updates_on_a_prototype_branch_are_refused(self):
        data = scenario(pr=SPRINT_INTO_PROTO, rules=branch_rules(SUPERVISED_SPRINT_RULES))
        self.assert_refused(data, "REFUSED rules:", config=PROTOTYPE)
        self.assert_merged(scenario(pr=SPRINT_INTO_PROTO), config=PROTOTYPE)

    def test_unreadable_rules_are_refused_while_in_doubt(self):
        data = scenario()
        del data["rules"]
        result, calls = self.run_helper(data, CONFIG, "--dry-run")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED rules:", result.stdout)
        self.assertIn("could not be read", result.stdout)
        self.assertIn("HTTP 403", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_malformed_rules_are_refused(self):
        for raw in ("{not json", json.dumps({"type": "update"}), json.dumps([{"id": 1}]),
                    json.dumps(["update"])):
            with self.subTest(raw=raw):
                result, _ = self.run_helper(scenario(raw={"rules": raw}), CONFIG, "--dry-run")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertRegex(result.stdout, r"REFUSED (rules|github):")
                self.assertNotIn("Traceback", result.stderr)

    def test_a_plan_without_rulesets_passes_the_rules_gate_unread(self):
        # #226: a private repository on GitHub Free answers rules/branches with HTTP 403.
        data = scenario()
        del data["rules"]
        config = {**CONFIG, "rulesets": "unavailable"}
        result, calls = self.run_helper(data, config, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    rules: not applicable: this plan has no rulesets "
                      "(maintainer-acknowledged)", result.stdout)
        self.assertFalse(any("/rules/branches/" in " ".join(c) for c in calls), calls)
        self.assert_merged(data, config=config)

    def test_a_plan_without_rulesets_keeps_every_other_gate(self):
        config = {**CONFIG, "rulesets": "unavailable"}
        data = scenario(pr={"mergeStateStatus": "BLOCKED"})
        del data["rules"]
        self.assert_refused(data, "REFUSED state:", config=config)
        self.assert_refused(scenario([changed(".agents/config.json")]), "REFUSED protected:",
                            config=config)

    def test_rulesets_available_or_absent_reads_the_rules(self):
        data = scenario()
        del data["rules"]
        for config in (CONFIG, {**CONFIG, "rulesets": "available"}):
            with self.subTest(config=config):
                self.assert_refused(data, "could not be read", config=config)

    def test_an_unknown_rulesets_value_is_refused(self):
        for value in ("none", "Unavailable", True, None, ["unavailable"]):
            with self.subTest(value=value):
                result, calls = self.run_helper(scenario(), {**CONFIG, "rulesets": value},
                                                "--dry-run")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED rules: unknown rulesets value", result.stdout)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse(any("/rules/branches/" in " ".join(c) for c in calls))

    def test_one_reader_of_the_rulesets_setting(self):
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(REPO_ROOT / "scripts"))
        from lib.branches import rulesets_available
        self.assertTrue(rulesets_available({}))
        self.assertTrue(rulesets_available({"rulesets": "available"}))
        self.assertFalse(rulesets_available({"rulesets": "unavailable"}))
        with self.assertRaisesRegex(ValueError, "unknown rulesets value"):
            rulesets_available({"rulesets": "off"})
        for script in ("governance_check.py", "agent_merge.py"):
            with self.subTest(script=script):
                text = (REPO_ROOT / "scripts" / script).read_text(encoding="utf-8")
                self.assertRegex(text, r"from lib\.branches import \([^)]*rulesets_available")
                self.assertNotIn('"unavailable"', text)

    def test_supervised_mode_merges_nothing(self):
        for config in ({"delivery_mode": "supervised"}, {}):
            with self.subTest(config=config):
                self.assert_refused(scenario(), "supervised", config=config)

    def test_legacy_merge_keys_grant_nothing(self):
        # The keys were retired by template ADR 0008; the installer migrates them to delivery_mode.
        self.assert_refused(scenario(), "supervised",
                            config={"agent_ticket_merge": True, "agent_sprint_merge": True})

    def test_an_unknown_mode_is_refused(self):
        self.assert_refused(scenario(), "unknown delivery_mode",
                            config={**CONFIG, "delivery_mode": "autonomous"})

    def test_dev_and_main_are_maintainer_only_in_every_mode(self):
        for mode in ("supervised", "delegated", "prototype"):
            for base, head in (("dev", "feat/sprint-1-discovery"), ("main", "dev"),
                               ("dev", "proto/offline-demo"), ("main", "feat/ticket-1.2-x")):
                with self.subTest(mode=mode, base=base, head=head):
                    self.assert_refused(scenario(pr={"baseRefName": base, "headRefName": head}),
                                        "maintainer-only", config={**CONFIG, "delivery_mode": mode})

    def test_the_hotfix_lane_prs_are_refused_naming_the_maintainer_in_every_mode(self):
        # template ADR 0043: the hotfix PR, the back-merge PR and the catch-up PRs are
        # maintainer-merged; the refusal says which one, not a generic "no route".
        cases = (
            ("main", "hotfix/0.22.1-notes-link", "a hotfix PR"),
            ("dev", "hotfix/0.22.1-notes-link", "a hotfix PR"),
            ("dev", "main", "the hotfix back-merge PR"),
            ("dev", "chore/hotfix-0.22.1-into-dev", "the hotfix back-merge PR"),
            ("feat/sprint-1-discovery", "dev", "a catch-up PR"),
        )
        for mode in ("supervised", "delegated", "prototype"):
            for base, head, reason in cases:
                with self.subTest(mode=mode, base=base, head=head):
                    data = scenario(pr={"baseRefName": base, "headRefName": head})
                    config = {**CONFIG, "delivery_mode": mode}
                    for needle in (reason, "the maintainer merges", "template ADR 0043"):
                        self.assert_refused(data, needle, config=config)
                    result, _ = self.run_helper(data, config)
                    self.assertIn("REFUSED route", result.stdout)

    def test_prototype_mode_merges_tickets_and_sprints_into_the_prototype(self):
        self.assert_merged(scenario(), PROTOTYPE)
        self.assert_merged(scenario(pr=SPRINT_INTO_PROTO), PROTOTYPE)

    def test_delegated_mode_merges_tickets_but_not_sprints(self):
        self.assert_refused(scenario(pr=SPRINT_INTO_PROTO), "prototype mode")

    def test_routes_outside_the_hierarchy_are_refused(self):
        for base, head in (("feat/sprint-1-discovery", "chore/x"),
                           ("proto/offline-demo", "feat/ticket-1.2-advertise"),
                           ("proto/offline-demo", "fix/typo"), ("fix/typo", "feat/ticket-1.2-x")):
            with self.subTest(base=base, head=head):
                self.assert_refused(scenario(pr={"baseRefName": base, "headRefName": head}),
                                    "no agent merge route", config=PROTOTYPE)

    def test_an_inserted_sprint_takes_one_letter(self):
        # A sprint inserted between two others: sprint 2b, tickets 2b.1, 2b.2, ...
        ticket = {"baseRefName": "feat/sprint-2b-ci-runner", "headRefName": "ci/ticket-2b.6-cache"}
        sprint = {"baseRefName": "proto/offline-demo", "headRefName": "feat/sprint-2b-ci-runner"}
        self.assert_merged(scenario(pr=ticket), CONFIG)
        self.assert_merged(scenario(pr=sprint), PROTOTYPE)
        self.assert_refused(scenario(pr=sprint), "prototype mode")

    def test_a_split_ticket_takes_one_letter_after_the_ticket_number(self):
        # A ticket split by the size cap continues its number: 36.1, then 36.1b (#487).
        for base, head in (("feat/sprint-36-replay", "feat/ticket-36.1b-x"),
                           ("feat/sprint-36-replay", "feat/ticket-36.1-x"),
                           ("feat/sprint-2b-ci", "ci/ticket-2b.3c-x")):
            with self.subTest(base=base, head=head):
                self.assert_merged(scenario(pr={"baseRefName": base, "headRefName": head}),
                                   CONFIG)

    def test_two_letters_after_a_number_are_refused(self):
        for base, head in (("feat/sprint-2bc-ci", "ci/ticket-2bc.6-cache"),
                           ("feat/sprint-2b-ci", "ci/ticket-2bc.6-cache"),
                           ("feat/sprint-2b-ci", "ci/ticket-2b.6ab-cache"),
                           ("feat/sprint-36-replay", "feat/ticket-36.1B-x"),
                           ("feat/sprint-36-replay", "feat/split-36.1b-x"),
                           # Each pattern is case-sensitive on its own.
                           ("feat/sprint-2B-ci", "ci/ticket-2b.6-cache"),
                           ("feat/sprint-2b-ci", "ci/ticket-2B.6-cache"),
                           ("proto/offline-demo", "feat/sprint-2B-ci"),
                           ("proto/offline-demo", "feat/sprint-2bc-ci")):
            with self.subTest(base=base, head=head):
                self.assert_refused(scenario(pr={"baseRefName": base, "headRefName": head}),
                                    "no agent merge route", config=PROTOTYPE)

    def test_a_non_ascii_digit_makes_no_route(self):
        # The branch patterns read only ASCII digits (#1504): an Arabic-Indic or fullwidth three.
        for digit in ("٣", "３"):
            for base, head in ((f"feat/sprint-{digit}-x", f"fix/ticket-{digit}.1-y"),
                               ("feat/sprint-3-x", f"fix/ticket-{digit}.1-y"),
                               (f"feat/sprint-{digit}-x", f"docs/sprint-{digit}-changelog"),
                               ("proto/offline-demo", f"feat/sprint-{digit}-x")):
                with self.subTest(base=base, head=head):
                    # The changelog scenario changes only CHANGELOG.md, as a real one does.
                    self.assert_refused(self.changelog(head, base), "no agent merge route",
                                        PROTOTYPE)

    def changelog(self, head="docs/sprint-2-changelog", base="feat/sprint-2-rules", files=None):
        files = files or [changed("CHANGELOG.md", 12)]
        return scenario(files, pr={"baseRefName": base, "headRefName": head})

    def test_the_sprint_changelog_pr_merges_into_its_sprint(self):
        # The Integrator (template ADR 0011) lands the changelog through a PR into the sprint.
        self.assert_merged(self.changelog(), CONFIG)
        self.assert_merged(self.changelog(), PROTOTYPE)

    def test_the_changelog_pr_needs_the_same_sprint(self):
        for head, base in (("docs/sprint-3-changelog", "feat/sprint-2-rules"),
                           ("docs/sprint-2b-changelog", "feat/sprint-2-rules"),
                           ("docs/sprint-2-changelog", "feat/sprint-2b-rules"),
                           ("docs/sprint-2-changelog", "proto/offline-demo"),
                           ("docs/sprint-2-changelog-x", "feat/sprint-2-rules")):
            with self.subTest(head=head, base=base):
                self.assert_refused(self.changelog(head, base), "no agent merge route", PROTOTYPE)

    def test_the_changelog_pr_changes_only_the_changelog(self):
        for files in ([changed("CHANGELOG.md", 3), changed("README.md")],
                      [changed("docs/CHANGELOG.md", 3)],
                      [changed("src/zco/discovery.py")],
                      # A rename into or out of the changelog changes another path too.
                      [changed("CHANGELOG.md", 3, previous="docs/notes.md")],
                      [changed("docs/CHANGELOG.md", previous="CHANGELOG.md")]):
            with self.subTest(files=[f["filename"] for f in files]):
                self.assert_refused(self.changelog(files=files), "only CHANGELOG.md")

    def test_the_changelog_pr_is_the_maintainers_in_supervised_mode(self):
        self.assert_refused(self.changelog(), "supervised", config={"delivery_mode": "supervised"})

    def test_a_lettered_sprint_has_its_changelog_pr(self):
        self.assert_merged(self.changelog("docs/sprint-2b-changelog", "feat/sprint-2b-ci-runner"))

    def test_the_changelog_pr_passes_every_other_gate(self):
        self.assert_refused(self.changelog() | {"paused": [{"number": 5}]}, "agents-paused")
        data = self.changelog()
        data["pr"]["comments"] = [approve(head="0" * 40)]
        self.assert_refused(data, "does not cover the current head")
        self.assert_refused(self.changelog() | {"compare": {"behind_by": 1}}, "rebase")

    def test_the_changelog_pr_merges_while_the_switch_is_on(self):
        # template ADR 0011 amendment: an absent sprint_changelog_pr means true.
        for mode in (CONFIG, PROTOTYPE):
            with self.subTest(mode=mode["delivery_mode"]):
                self.assert_merged(self.changelog(), {**mode, "sprint_changelog_pr": True})

    def test_the_changelog_pr_is_refused_while_the_switch_is_off(self):
        # Projects that write CHANGELOG.md at release time skip the Integrator's step 4.
        for mode in (CONFIG, PROTOTYPE):
            with self.subTest(mode=mode["delivery_mode"]):
                result, calls = self.run_helper(self.changelog(),
                                                {**mode, "sprint_changelog_pr": False})
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED route:", result.stdout)
                self.assertIn("sprint_changelog_pr is false", result.stdout)
                self.assertIn("release time", result.stdout)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_tickets_and_sprints_still_merge_while_the_switch_is_off(self):
        self.assert_merged(scenario(), {**CONFIG, "sprint_changelog_pr": False})
        self.assert_merged(scenario(pr=SPRINT_INTO_PROTO),
                           {**PROTOTYPE, "sprint_changelog_pr": False})

    def test_a_non_boolean_switch_is_refused_at_route(self):
        # Any PR: the value is checked before the route is chosen, like delivery_mode.
        for value in ("false", "true", 0, 1, None, [], {}):
            for data in (scenario(), self.changelog()):
                with self.subTest(value=value, head=data["pr"]["headRefName"]):
                    result, calls = self.run_helper(data,
                                                    {**CONFIG, "sprint_changelog_pr": value})
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("REFUSED route:", result.stdout)
                    self.assertIn("sprint_changelog_pr must be true or false", result.stdout)
                    self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_the_shipped_config_leaves_the_switch_on(self):
        # The template ships the default; the installer copies it into new projects.
        config = template_config(REPO_ROOT)
        if config is None:
            self.skipTest("not the template repository")
        self.assertIs(config.get("sprint_changelog_pr", True), True)

    def test_a_paused_repository_merges_nothing(self):
        self.assert_refused(scenario(paused=[{"number": 5}]), "agents-paused")

    def test_protected_paths_need_the_maintainer(self):
        for path in (".github/workflows/ci.yml", ".agents/config.json", "AGENTS.md",
                     ".claude/settings.json", "scripts/agent_merge.py", "docs/CODEOWNERS",
                     "scripts/lib/patch_identity.py", "scripts/lib/__init__.py"):
            with self.subTest(path=path):
                self.assert_refused(scenario([changed(path)]), "protected path")

    def test_the_runtime_hook_files_need_the_maintainer_in_a_dry_run(self):
        # #769: a PR that only switches off the Cursor, Grok Build, or Neo hook would otherwise
        # turn the command policy off for that runtime without the maintainer.
        config = template_config(REPO_ROOT)
        lists = [CONFIG]
        if config is not None:
            lists.append({**CONFIG, "protected_paths": config["protected_paths"]})
        for listed in lists:
            for path in (".cursor/hooks.json", ".grok/hooks/policy.json", ".neo/config.toml"):
                with self.subTest(path=path, listed="protected_paths" in listed):
                    result, calls = self.run_helper(scenario([changed(path)]), listed,
                                                    "--dry-run")
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIn(f"REFUSED protected: changes protected path(s) {path}",
                                  result.stdout + result.stderr)
                    self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_rename_into_or_out_of_a_protected_path_needs_the_maintainer(self):
        for path, previous in ((".agents/policy/policy.py", "docs/policy.py"),
                               ("docs/policy.py", ".agents/policy/policy.py"),
                               ("ci/ci.yml", ".github/workflows/ci.yml"),
                               ("scripts/merge.py", "scripts/agent_merge.py")):
            with self.subTest(path=path, previous=previous):
                self.assert_refused(scenario([changed(path, previous=previous)]),
                                    "protected path")

    def test_a_rename_between_unprotected_paths_is_merged(self):
        self.assert_merged(scenario([changed("src/zco/advertise.py", previous="src/zco/ad.py")]))

    def test_a_file_list_cut_short_by_github_is_refused(self):
        files = [changed(f"src/m{i}.py") for i in range(100)]
        self.assert_refused(scenario(files, pr={"changedFiles": 140}), "140 changed files")

    def test_a_file_list_that_does_not_match_the_count_is_refused(self):
        files = [changed(f"src/m{i}.py") for i in range(3)]
        self.assert_refused(scenario(files, pr={"changedFiles": 2}), "changed files")

    def test_every_page_of_the_file_list_is_checked(self):
        files = [changed(f"src/m{i}.py") for i in range(240)]
        result, calls = self.run_helper(scenario(files), CONFIG, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(any(c[:2] == ["api", "--paginate"] and "/pulls/12/files" in c[-1]
                            for c in calls), calls)
        files[-1] = changed(".agents/config.json")
        self.assert_refused(scenario(files), "protected path")

    def test_projects_can_protect_files_by_name(self):
        config = {**CONFIG, "protected_paths": ["Cargo.lock", "vendor/"]}
        for path in ("Cargo.lock", "crates/net/Cargo.lock", "vendor/lib.rs"):
            with self.subTest(path=path):
                self.assert_refused(scenario([changed(path)]), "protected path", config)
        # A project list replaces the defaults, and names match whole path segments only.
        files = [changed(p)
                 for p in (".github/workflows/ci.yml", "src/Cargo.lock.md", "docs/vendor.md")]
        self.assert_merged(scenario(files), config)

    def test_a_config_without_protected_paths_protects_the_current_default(self):
        # #343, #1581: the fallback for a missing key is the full default, imported from the
        # helper so this test holds no literal copy of DEFAULT_PROTECTED_PATHS.
        self.assertNotIn("protected_paths", CONFIG)
        helper = load_helper()
        sample = [entry + "file" if entry.endswith("/") else entry
                  for entry in helper.DEFAULT_PROTECTED_PATHS
                  if entry not in helper.REQUIRED_PROTECTED_PATHS]
        sample.append("scripts/lib/patch_identity.py")
        for path in sample:
            with self.subTest(path=path):
                self.assert_refused(scenario([changed(path)]), "protected path")
        self.assert_merged(scenario([changed("scripts/governance_check.py")]))

    def test_the_template_list_protects_the_scripts_that_report_ci(self):
        # #562: a ticket PR could otherwise weaken the check that says CI passed, and merge.
        config = template_config(REPO_ROOT)
        if config is None:
            self.skipTest("installed project: its .agents/config.json holds its own list")
        listed = {**CONFIG, "protected_paths": config["protected_paths"]}
        for path in ("scripts/tip_status.py", "scripts/pr_wait.py", "scripts/ci_tools.sh",
                     "scripts/agent_launch.py"):
            with self.subTest(path=path):
                self.assert_refused(scenario([changed(path)]), "protected path", listed)

    def test_a_protected_paths_that_is_not_a_list_of_paths_refuses_every_merge(self):
        # #365: a string iterates its characters and protects almost nothing (fails open); the
        # helper refuses rather than coerce, in a merge and in a dry run alike.
        for value in ("Cargo.lock", ".github/", 5, True, {"vendor/": True},
                      ["vendor/", 5], ["vendor/", None], ["vendor/", ""], [["vendor/"]]):
            for extra in ((), ("--dry-run",)):
                with self.subTest(value=value, extra=extra):
                    config = {**CONFIG, "protected_paths": value}
                    result, calls = self.run_helper(scenario(), config, *extra)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("REFUSED protected: protected_paths must be a list of "
                                  "non-empty path strings", result.stdout)
                    self.assertIn(repr(value), result.stdout)
                    self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls), calls)

    def test_an_entry_that_can_never_match_refuses_every_merge(self):
        # #378: a blank entry, a leading /, or an empty, . or .. segment matches no changed
        # path and would silently protect nothing; refused in a merge and in a dry run alike.
        for value in ([" "], ["/x"], ["/scripts/x"], ["vendor/", "/x"], ["./"], ["."],
                      ["a//b"], ["x//"], ["../x"], ["a/./b"], ["vendor/", "\t", "x"]):
            for extra in ((), ("--dry-run",)):
                with self.subTest(value=value, extra=extra):
                    config = {**CONFIG, "protected_paths": value}
                    result, calls = self.run_helper(scenario(), config, *extra)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("REFUSED protected: protected_paths entry ", result.stdout)
                    self.assertIn("can never match a changed path", result.stdout)
                    self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls), calls)

    def test_the_refusal_names_the_entry_and_its_shape(self):
        for entry, shape in ((" ", "names no path"), ("/x", "starts with /"),
                             ("a//b", "an empty, . or .. segment")):
            with self.subTest(entry=entry):
                config = {**CONFIG, "protected_paths": ["vendor/", entry]}
                result, _ = self.run_helper(scenario(), config, "--dry-run")
                self.assertIn(f"protected_paths entry {entry!r} can never match a changed "
                              "path", result.stdout)
                self.assertIn(shape, result.stdout)

    def test_a_leading_dot_slash_is_normalised_like_the_installer_does(self):
        # #378: the installer's path_key strips ./ (#229); the helper protects the same path.
        for entry in ("./vendor/", "././vendor/"):
            with self.subTest(entry=entry):
                config = {**CONFIG, "protected_paths": [entry, "./Cargo.lock"]}
                for path in ("vendor/lib.rs", "Cargo.lock", "crates/net/Cargo.lock"):
                    self.assert_refused(scenario([changed(path)]), "protected path", config)
                self.assert_merged(scenario([changed("src/vendor/lib.rs")]), config)

    def test_plain_and_directory_entries_still_match(self):
        config = {**CONFIG, "protected_paths": ["x", "x/"]}
        for path in ("x", "a/x", "x/y"):
            with self.subTest(path=path):
                self.assert_refused(scenario([changed(path)]), "protected path", config)
        self.assert_merged(scenario([changed("xy"), changed("y/x.md")]), config)

    def test_the_entry_predicate_accepts_only_entries_that_can_match(self):
        helper = load_helper()
        for entry in ("x", "x/", "./x", "a/b", "a/b/", ".github/", "a b/", " x"):
            with self.subTest(entry=entry):
                self.assertIsNone(helper.protected_entry_problem(entry))
        for entry in ("", " ", "\t", "/", "/x", "./", ".", "..", "./.", ".//x", "a//b",
                      "x//", "../x", "a/./b", "a/../b", "a/.."):
            with self.subTest(entry=entry):
                self.assertIsNotNone(helper.protected_entry_problem(entry))

    def test_a_config_that_is_not_an_object_refuses_every_merge(self):
        # #379: a list, string, number or null at the top level is refused in one line naming
        # the file and the expected shape, with the exit status of other config errors.
        for value in ([], [{"delivery_mode": "delegated"}], "delegated", 3, 1.5, True, None):
            for extra in ((), ("--dry-run",)):
                with self.subTest(value=value, extra=extra):
                    result, calls = self.run_helper(scenario(), value, *extra)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    lines = [line for line in result.stdout.splitlines()
                             if line.startswith("REFUSED")]
                    self.assertEqual(len(lines), 1, result.stdout)
                    self.assertTrue(lines[0].startswith("REFUSED config: "), lines[0])
                    self.assertIn("config.json", lines[0])
                    self.assertIn("must be a JSON object", lines[0])
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls), calls)
                    decision = json.loads(self.decision_log.read_text().splitlines()[-1])
                    self.assertEqual(decision.get("decision"), "refused", decision)

    def test_an_empty_protected_paths_is_allowed_and_said_to_protect_nothing(self):
        # #365: a project may choose [], and the gate's pass line says what that means.
        config = {**CONFIG, "protected_paths": []}
        for extra in ((), ("--dry-run",)):
            with self.subTest(extra=extra):
                result, calls = self.run_helper(scenario([changed(".github/workflows/ci.yml")]),
                                                config, *extra)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("PASS    protected: protected_paths is empty: it protects "
                              "nothing", result.stdout)
                self.assertEqual(any(c[:2] == ["pr", "merge"] for c in calls), not extra)

    def test_a_null_or_missing_protected_paths_keeps_the_default(self):
        # #365, template ADR 0027: null and a missing key both fall back to the default list.
        for config in (CONFIG, {**CONFIG, "protected_paths": None}):
            for extra in ((), ("--dry-run",)):
                with self.subTest(config=config, extra=extra):
                    result, calls = self.run_helper(scenario([changed("scripts/install.sh")]),
                                                    config, *extra)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("REFUSED protected: changes protected path(s) "
                                  "scripts/install.sh", result.stdout)
                    result, _ = self.run_helper(scenario(), config, *extra)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("PASS    protected: no protected paths changed",
                                  result.stdout)

    def config_change(self, head_changes, base=None, files=None, modes=None, **overrides):
        """A ticket PR whose only change is .agents/config.json, from `base` to `head_changes`.

        `head_changes` maps keys to new values (None removes the key), or is the head's raw
        text; `base` is the merge base's config, a dict or raw text. `modes` maps MERGE_BASE or
        HEAD to the file's tree entry mode (default 100644, a regular file).
        """
        base = base if base is not None else {"delivery_mode": "delegated",
                                              "git_scopes": ["core"], "ci_timeout_minutes": 60,
                                              "ci_setup_timeout_minutes": 15,
                                              "review_agents": ["reviewer"]}
        if isinstance(head_changes, str):
            head_text = head_changes
        else:
            head = {**(base if isinstance(base, dict) else {}), **head_changes}
            head_text = json.dumps({k: v for k, v in head.items() if v is not None}, indent=2)
        base_text = base if isinstance(base, str) else json.dumps(base, indent=2)
        files = files if files is not None else [changed(".agents/config.json")]
        modes = {MERGE_BASE: "100644", HEAD: "100644", **(modes or {})}
        trees, blobs = {}, {}
        for commit, text in ((MERGE_BASE, base_text), (HEAD, head_text)):
            trees[commit] = [{"path": "README.md", "mode": "100644", "type": "blob",
                              "sha": f"readme-{commit}"},
                             {"path": ".agents", "mode": "040000", "type": "tree",
                              "sha": f"agents-{commit}"}]
            trees[f"agents-{commit}"] = [{"path": "config.json", "mode": modes[commit],
                                          "type": "blob", "sha": f"config-{commit}"}]
            blobs[f"config-{commit}"] = text
        data = {"compare": {"behind_by": 0, "merge_base_commit": {"sha": MERGE_BASE},
                            "files": files},
                "trees": trees, "blobs": blobs, **overrides}
        return scenario(files, **data)

    def test_a_ticket_pr_changing_only_safe_config_keys_is_merged(self):
        # template ADR 0051 (#508): commit scopes, the release title and note limits, and the
        # CI timeout, into a sprint branch in delegated and prototype mode.
        for mode in ("delegated", "prototype"):
            for changes in ({"git_scopes": ["core", "network"]},
                            {"release_title_name": "Paddock", "release_notes_max_bullets": 5,
                             "release_notes_max_line_length": 120, "release_notes_max_lines": 9},
                            {"ci_timeout_minutes": 90}, {"ci_timeout_minutes": None},
                            {"ci_setup_timeout_minutes": 30},
                            {"ci_setup_timeout_minutes": None}):
                with self.subTest(mode=mode, changes=changes):
                    config = {**CONFIG, "delivery_mode": mode}
                    result, calls = self.run_helper(self.config_change(changes), config,
                                                    "--dry-run")
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("PASS    protected: .agents/config.json changes only safe "
                                  f"key(s) {', '.join(sorted(changes))}", result.stdout)
                    for ref in (MERGE_BASE, HEAD):
                        for path in (f"git/trees/{ref}", f"git/trees/agents-{ref}",
                                     f"git/blobs/config-{ref}"):
                            self.assertIn(["api", f"repos/{{owner}}/{{repo}}/{path}"], calls)
                    self.assertFalse(any("/contents/" in " ".join(c) for c in calls), calls)
        self.assert_merged(self.config_change({"git_scopes": ["core", "network"]}))

    def test_the_safe_config_keys_are_a_fixed_list_in_the_helper(self):
        self.assertEqual(load_helper().SAFE_CONFIG_KEYS,
                         ("git_scopes", "release_title_name", "release_notes_max_bullets",
                          "release_notes_max_line_length", "release_notes_max_lines",
                          "ci_timeout_minutes", "ci_setup_timeout_minutes"))

    def test_a_config_key_outside_the_safe_list_needs_the_maintainer(self):
        for changes in ({"delivery_mode": "prototype"}, {"review_agents": ["implementer"]},
                        {"protected_paths": []}, {"forbidden_patterns": ["x"]},
                        {"review_agents": None}, {"verdict_provenance": False},
                        {"safe_config_keys": ["delivery_mode"]}):
            with self.subTest(changes=changes):
                key = next(iter(changes))
                self.assert_refused(self.config_change(changes),
                                    "REFUSED protected: changes protected path(s) "
                                    f".agents/config.json; key(s) outside the safe list: {key};")

    def test_a_mixed_config_diff_names_only_the_unsafe_keys(self):
        changes = {"git_scopes": ["core", "network"], "review_agents": ["implementer"],
                   "delivery_mode": "prototype"}
        self.assert_refused(self.config_change(changes),
                            "key(s) outside the safe list: delivery_mode, review_agents;")

    def test_a_value_equal_only_in_python_is_a_change(self):
        # true == 1 in Python: the diff compares canonical JSON, so the change is seen.
        base = {"verdict_provenance": True, "git_scopes": ["core"]}
        self.assert_refused(self.config_change({"verdict_provenance": 1}, base=base),
                            "key(s) outside the safe list: verdict_provenance;")

    def test_another_protected_file_with_safe_config_keys_needs_the_maintainer(self):
        for other in (".agents/policy/policy.py", "AGENTS.md", ".github/workflows/ci.yml"):
            with self.subTest(other=other):
                files = [changed(".agents/config.json"), changed(other)]
                result, calls = self.run_helper(
                    self.config_change({"git_scopes": ["core", "network"]}, files=files),
                    CONFIG, "--dry-run")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED protected: changes protected path(s) ", result.stdout)
                self.assertIn(other, result.stdout)
                self.assertFalse(any("/contents/" in " ".join(c) for c in calls), calls)

    def test_a_renamed_or_removed_config_needs_the_maintainer(self):
        for files in ([changed(".agents/config.json", previous="docs/config.json")],
                      [changed("docs/config.json", previous=".agents/config.json")]):
            with self.subTest(files=files):
                self.assert_refused(self.config_change({"git_scopes": ["x"]}, files=files),
                                    "REFUSED protected: changes protected path(s) "
                                    ".agents/config.json; it is renamed")
        data = self.config_change({"git_scopes": ["x"]})
        data["trees"][f"agents-{HEAD}"] = []
        self.assert_refused(data, "could not be read at the PR head (no config.json entry)")

    def test_safe_config_keys_merge_only_into_a_sprint_branch(self):
        changes = {"git_scopes": ["core", "network"]}
        for pr, config, reason in (
                ({"baseRefName": "dev"}, CONFIG, "REFUSED route: merges into dev"),
                ({"baseRefName": "main"}, CONFIG, "REFUSED route: merges into main"),
                ({}, {**CONFIG, "delivery_mode": "supervised"},
                 "REFUSED route: delivery_mode is supervised"),
                (SPRINT_INTO_PROTO, PROTOTYPE,
                 "REFUSED protected: changes protected path(s) .agents/config.json; the "
                 "maintainer")):
            with self.subTest(pr=pr, config=config):
                self.assert_refused(self.config_change(changes, pr=pr), reason, config=config)

    def test_a_config_protected_by_name_needs_the_maintainer(self):
        for entry in ("./.agents/config.json", "config.json"):
            with self.subTest(entry=entry):
                config = {**CONFIG, "protected_paths": [".agents/", entry]}
                self.assert_refused(self.config_change({"git_scopes": ["x"]}),
                                    "protected_paths names .agents/config.json itself",
                                    config=config)

    def test_an_unreadable_config_diff_needs_the_maintainer(self):
        for head, reason in (("{not json", "is not valid JSON at the PR head"),
                             ('["git_scopes"]', "is not a JSON object at the PR head"),
                             ('{"git_scopes": [], "git_scopes": ["x"]}',
                              "duplicate key(s) git_scopes"),
                             ('{"ci_timeout_minutes": NaN}', "is not valid JSON at the PR head")):
            with self.subTest(head=head):
                self.assert_refused(self.config_change(head), reason)
        self.assert_refused(self.config_change({"git_scopes": ["x"]}, base="{oops"),
                            "is not valid JSON at the merge base")
        data = self.config_change({"git_scopes": ["x"]}, compare={"behind_by": 0})
        self.assert_refused(data, "REFUSED protected: changes protected path(s) "
                                  ".agents/config.json; the merge base could not be read")

    def test_a_config_that_is_not_a_regular_file_needs_the_maintainer(self):
        # #526 review: the contents API follows a symlink, so a PR could point the config at an
        # unprotected file. The tree entry must be a regular blob at both sides.
        changes = {"git_scopes": ["core", "network"]}
        for modes, where in (({HEAD: "120000"}, "the PR head"),
                             ({MERGE_BASE: "120000"}, "the merge base"),
                             ({HEAD: "160000"}, "the PR head")):
            with self.subTest(modes=modes):
                self.assert_refused(
                    self.config_change(changes, modes=modes),
                    f"REFUSED protected: changes protected path(s) .agents/config.json; it could "
                    f"not be read at {where} (config.json is a blob with mode "
                    f"{next(iter(modes.values()))}, not a regular blob)")
        # A mode change alone: the same text, now a symlink.
        self.assert_refused(self.config_change({}, modes={HEAD: "120000"}),
                            "config.json is a blob with mode 120000, not a regular blob")
        data = self.config_change(changes)
        data["trees"][HEAD][1] = {**data["trees"][HEAD][1], "mode": "120000", "type": "blob"}
        self.assert_refused(data, "(.agents is a blob with mode 120000, not a regular tree)")
        # An executable regular file is still a regular file.
        self.assert_merged(self.config_change(changes, modes={HEAD: "100755"}))

    def test_a_safe_key_value_that_weakens_a_check_needs_the_maintainer(self):
        for changes, reason in (
                ({"git_scopes": None}, "git_scopes is removed (it must stay a non-empty list"),
                ({"git_scopes": []}, "git_scopes must be a non-empty list of scope names, not []"),
                ({"git_scopes": "core"}, 'git_scopes must be a non-empty list of scope names'),
                ({"git_scopes": ["core", ""]}, "git_scopes must be a non-empty list"),
                ({"git_scopes": ["core", 1]}, "git_scopes must be a non-empty list"),
                ({"ci_timeout_minutes": 0}, "ci_timeout_minutes must be a positive whole number"),
                ({"ci_timeout_minutes": "90"}, "ci_timeout_minutes must be a positive whole"),
                ({"ci_timeout_minutes": True}, "ci_timeout_minutes must be a positive whole"),
                ({"ci_timeout_minutes": 1.5}, "ci_timeout_minutes must be a positive whole"),
                ({"ci_setup_timeout_minutes": 0},
                 "ci_setup_timeout_minutes must be a positive whole number, not 0"),
                ({"ci_setup_timeout_minutes": -1}, "ci_setup_timeout_minutes must be a positive"),
                ({"ci_setup_timeout_minutes": "15"}, "ci_setup_timeout_minutes must be a positive"),
                ({"ci_setup_timeout_minutes": True}, "ci_setup_timeout_minutes must be a positive"),
                ({"ci_setup_timeout_minutes": 1.5}, "ci_setup_timeout_minutes must be a positive"),
                ({"release_notes_max_lines": -1}, "release_notes_max_lines must be a positive"),
                ({"release_notes_max_bullets": None, "release_notes_max_line_length": 0},
                 "release_notes_max_line_length must be a positive whole number, not 0"),
                ({"release_title_name": "A\nB"}, "release_title_name must be null or a one-line"),
                ({"release_title_name": 7}, "release_title_name must be null or a one-line")):
            with self.subTest(changes=changes):
                result, _ = self.run_helper(self.config_change(changes), CONFIG)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED protected: changes protected path(s) .agents/config.json; "
                              "a safe key would weaken a check: ", result.stdout)
                self.assertIn(reason, result.stdout)
        # null is "no limit" for a release-note limit.
        self.assert_refused(self.config_change('{"git_scopes": ["core"], '
                                               '"release_notes_max_lines": null}',
                                               base={"git_scopes": ["core"]}),
                            "release_notes_max_lines must be a positive whole number, not null")
        self.assert_refused(self.config_change('{"git_scopes": ["core"], '
                                               '"ci_setup_timeout_minutes": null}',
                                               base={"git_scopes": ["core"]}),
                            "ci_setup_timeout_minutes must be a positive whole number, not null")

    def test_a_config_change_behind_its_base_needs_the_maintainer(self):
        # The merged file would be a three-way result, not the head file compared.
        data = self.config_change({"git_scopes": ["core", "network"]})
        data["compare"]["behind_by"] = 2
        config = {**CONFIG, "max_behind_commits": 5, "shared_paths": []}
        self.assert_refused(data, "the head is 2 commit(s) behind its base; rebase it",
                            config=config)

    def test_the_config_check_pins_the_base_tip_and_merges_only_at_it(self):
        # #526 review, #512: the compare names the base tip's sha, not the branch, and the tip
        # is read again right before the merge, so the merged file is the file compared.
        tip, moved = "b" * 40, "c" * 40
        base = "feat/sprint-1-discovery"
        data = self.config_change({"git_scopes": ["core", "network"]}, base_tips=[tip])
        result, calls = self.run_helper(data, CONFIG)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(["api", f"repos/{{owner}}/{{repo}}/compare/{tip}...{HEAD}"], calls)
        reads = [i for i, c in enumerate(calls) if c[:2] == ["api", f"repos/{{owner}}/{{repo}}/"
                                                                    f"git/ref/heads/{base}"]]
        merge = next(i for i, c in enumerate(calls) if c[:2] == ["pr", "merge"])
        self.assertEqual(len(reads), 2, calls)
        self.assertLess(reads[-1], merge)
        for tips, reason in (([tip, moved], f"the base {base} moved from {tip} to {moved}"),
                             ([tip, None], f"the tip of {base} could not be read")):
            with self.subTest(tips=tips):
                data = self.config_change({"git_scopes": ["core", "network"]}, base_tips=tips)
                result, calls = self.run_helper(data, CONFIG)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED merge: ", result.stdout)
                self.assertIn(reason, result.stdout)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls), calls)
        # A dry run merges nothing, so it reads the tip once; a PR without the exception never.
        _, calls = self.run_helper(self.config_change({"git_scopes": ["x"]}), CONFIG, "--dry-run")
        self.assertEqual(sum("/git/ref/heads/" in " ".join(c) for c in calls), 1, calls)
        # No ref is read before the merge; after it, only the head branch's, for its delete
        # command (#786).
        _, calls = self.run_helper(scenario(), CONFIG)
        merge = next(i for i, c in enumerate(calls) if c[:2] == ["pr", "merge"])
        self.assertEqual([c for c in calls[:merge] if "/git/ref/" in " ".join(c)], [], calls)
        self.assertEqual([c for c in calls[merge + 1:] if "/git/ref/" in " ".join(c)],
                         [["api", f"repos/{{owner}}/{{repo}}/git/ref/heads/{TICKET}"]], calls)

    def test_a_truncated_tree_listing_needs_the_maintainer(self):
        for tree, where in ((HEAD, "the PR head"), (f"agents-{MERGE_BASE}", "the merge base")):
            with self.subTest(tree=tree):
                data = self.config_change({"git_scopes": ["core", "network"]}, truncated=[tree])
                self.assert_refused(data, "REFUSED protected: changes protected path(s) "
                                          f".agents/config.json; it could not be read at {where} "
                                          "(the tree listing is truncated)")

    def test_a_file_list_that_differs_at_the_pinned_head_needs_the_maintainer(self):
        data = self.config_change({"git_scopes": ["core", "network"]})
        data["compare"]["files"] = [changed(".agents/config.json"), changed("docs/x.md")]
        self.assert_refused(data, "the files changed at the pinned head differ from the PR's "
                                  "file list")

    def test_the_fallback_is_the_template_default(self):
        # #343: DEFAULT_PROTECTED_PATHS is the template config's list, in its order.
        config = template_config(REPO_ROOT)
        if config is None:
            self.skipTest("installed project: its .agents/config.json holds its own list")
        self.assertEqual(list(load_helper().DEFAULT_PROTECTED_PATHS), config["protected_paths"])

    def test_the_required_entries_start_the_fallback(self):
        # #229, #343, #1581: the installer adds REQUIRED_PROTECTED_PATHS to every project list;
        # the fallback starts with them and adds the non-required default entries recorded in
        # scripts/install_migrations.json without duplicating the lists here.
        helper = load_helper()
        required = helper.REQUIRED_PROTECTED_PATHS
        default = helper.DEFAULT_PROTECTED_PATHS
        self.assertTrue(required)
        self.assertEqual(len(required), len(set(required)))
        self.assertEqual(default[:len(required)], required)
        self.assertEqual(len(default), len(set(default)))
        non_required = list(default[len(required):])
        self.assertTrue(non_required)
        migrations = REPO_ROOT / "scripts" / "install_migrations.json"
        if migrations.is_file():
            rows = json.loads(migrations.read_text())["default_protected_paths"]
            self.assertEqual(non_required, [entry for row in rows for entry in row["paths"]])

    def test_the_earlier_defaults_run_from_the_required_entries_to_the_current_default(self):
        # template ADR 0028, #1581: the installer reads EARLIER_DEFAULT_PROTECTED_PATHS as a
        # literal; each change to the default appends the previous list, so the first is the
        # historical 0.18.0 default (plus #769's runtime hooks equals REQUIRED_PROTECTED_PATHS),
        # every step strictly grows, and the last plus the newest release's additions equals
        # DEFAULT_PROTECTED_PATHS.
        helper = load_helper()
        earlier = helper.EARLIER_DEFAULT_PROTECTED_PATHS
        required = helper.REQUIRED_PROTECTED_PATHS
        default = helper.DEFAULT_PROTECTED_PATHS
        # Historical #769 addition: pinned on purpose because earlier defaults predate it.
        runtime_hooks = (".cursor/", ".grok/", ".neo/")
        self.assertEqual(earlier[0] + runtime_hooks, required)
        for previous, current in zip(earlier, earlier[1:]):
            self.assertEqual(current[:len(previous)], previous)
            self.assertGreater(len(current), len(previous))
        required_set = set(required)
        default_non_required = [entry for entry in default if entry not in required_set]
        last_non_required = [entry for entry in earlier[-1] if entry not in required_set]
        self.assertEqual(default_non_required[:len(last_non_required)], last_non_required)
        self.assertGreater(len(default_non_required), len(last_non_required))
        self.assertNotIn(default, earlier)
        migrations = REPO_ROOT / "scripts" / "install_migrations.json"
        if migrations.is_file():
            rows = json.loads(migrations.read_text())["default_protected_paths"]
            non_required_earlier = [[entry for entry in each if entry not in required_set]
                                    for each in earlier]
            cumulative = []
            for row in rows[:-1]:
                cumulative = cumulative + row["paths"]
                self.assertIn(cumulative, non_required_earlier)
            self.assertEqual(last_non_required + rows[-1]["paths"], default_non_required)

    def test_the_review_loop_escalates_after_max_review_iterations(self):
        three = [changes(1), changes(2), changes(3), approve()]
        self.assert_merged(scenario(pr={"comments": three}))
        self.assert_refused(scenario(pr={"comments": [changes(0)] + three}),
                            "max_review_iterations")
        self.assert_refused(scenario(pr={"comments": [changes(1), approve()]}),
                            "max_review_iterations", config={**CONFIG, "max_review_iterations": 0})

    def test_the_cap_allows_limit_changes_rounds_and_refuses_one_more(self):
        # agent-delivery Section 3 step 4: up to max_review_iterations CHANGES rounds are fixed,
        # a further CHANGES round escalates to the maintainer (#580).
        for limit in (1, 2, 5):
            config = {**CONFIG, "max_review_iterations": limit}
            rounds = [changes(n) for n in range(1, limit + 1)]
            with self.subTest(limit=limit, rounds=limit):
                self.assert_merged(scenario(pr={"comments": rounds + [approve()]}), config=config)
            with self.subTest(limit=limit, rounds=limit + 1):
                self.assert_refused(scenario(pr={"comments": [changes(0)] + rounds + [approve()]}),
                                    f"{limit + 1} CHANGES rounds exceed max_review_iterations "
                                    f"({limit})", config=config)

    def test_a_body_only_round_on_the_approved_head_is_not_counted(self):
        # #1790, #1771 AC6: three code rounds, then a CHANGES marked `REVIEW-SCOPE: body` whose
        # next verdict, the APPROVE, names the same head: the cap of 3 holds.
        def body_only(head, when):
            return {"body": f"1. Fix the PR body.\n\nREVIEW-SCOPE: body\nREVIEW-VERDICT: CHANGES"
                            f"\nREVIEWED-HEAD: {head}", "createdAt": when}
        three = [changes(1), changes(2), changes(3)]
        result, _ = self.run_helper(
            scenario(pr={"comments": [*three, body_only(HEAD, "2026-09-28T04:00:00Z"),
                                      approve()]}), CONFIG, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    iterations: 3 CHANGES round(s) (cap 3)", result.stdout)
        # A marked round whose next verdict is on another head, and an unmarked one, count.
        for extra in (body_only("0" * 40, "2026-09-28T04:00:00Z"), changes(4)):
            with self.subTest(extra=extra["body"]):
                self.assert_refused(scenario(pr={"comments": [*three, extra, approve()]}),
                                    "4 CHANGES rounds exceed max_review_iterations (3)")

    def test_a_changes_verdict_posted_as_a_comment_and_a_review_is_one_round(self):
        # #1158 AC2: the flow metrics and the cap count the same rounds; a pair on one head is
        # one round, two comments (a re-review of the same head) stay two.
        config = {**CONFIG, "max_review_iterations": 1}
        review = {"body": changes(1)["body"], "submittedAt": "2026-09-28T01:00:30Z"}
        self.assert_merged(scenario(pr={"comments": [changes(1), approve()],
                                        "reviews": [review]}), config=config)
        self.assert_refused(scenario(pr={"comments": [changes(1), changes(2), approve()]}),
                            "2 CHANGES rounds exceed max_review_iterations (1)", config=config)

    def test_a_changes_comment_and_review_with_other_bodies_are_two_rounds(self):
        # #1484 review round 1: two Reviewers re-review one head, one by comment and one by PR
        # review, with other findings. Only the same post counts once, so the cap still holds.
        config = {**CONFIG, "max_review_iterations": 1}
        other = changes(1)["body"].replace("1. Fix it.", "1. Fix the other thing.")
        review = {"body": other, "submittedAt": "2026-09-28T01:00:30Z"}
        self.assert_refused(scenario(pr={"comments": [changes(1), approve()],
                                         "reviews": [review]}),
                            "2 CHANGES rounds exceed max_review_iterations (1)", config=config)

    def test_an_unknown_verdict_word_never_approves_and_is_no_round(self):
        # #1158 AC3: `REVIEW-VERDICT: MAYBE` is a verdict. As the newest one it refuses, never
        # falling back to the earlier APPROVE, and it counts no CHANGES round.
        maybe = {"body": f"REVIEW-VERDICT: MAYBE\nREVIEWED-HEAD: {HEAD}",
                 "createdAt": "2026-09-28T13:00:00Z"}
        records = RECORDED + [{"verdict": "MAYBE", "head": HEAD, "agent_type": "reviewer"}]
        self.assert_refused(scenario(pr={"comments": [approve(), maybe]}),
                            "the latest review verdict is MAYBE", records=records)
        self.assert_refused(scenario(pr={"comments": [approve(), maybe]}), "no local record")
        early = {**maybe, "createdAt": "2026-09-28T11:00:00Z"}
        result, _ = self.run_helper(scenario(pr={"comments": [early, approve()]}),
                                    {**CONFIG, "max_review_iterations": 0}, records=records)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("0 CHANGES round(s) (cap 0)", result.stdout)

    def test_drafts_closed_and_blocked_prs_are_refused(self):
        self.assert_refused(scenario(pr={"isDraft": True}), "draft")
        self.assert_refused(scenario(pr={"state": "CLOSED"}), "not open")
        self.assert_refused(scenario(pr={"mergeStateStatus": "BLOCKED"}), "BLOCKED")

    def run_waiting(self, reads, *extra):
        """Run the helper with the PR changing on each read; return (result, calls, sleeps).
        The sleeps are the helper's waits of a second or more: the mock also catches the
        sub-second polls of `subprocess` while git runs, in gate `integrity` and in the
        harness's `clean_checkout` (#1720)."""
        with mock.patch("time.sleep") as sleep:
            result, calls = self.run_helper(scenario(pr_reads=reads), CONFIG, *extra)
        return result, calls, [c.args[0] for c in sleep.call_args_list if c.args[0] >= 1]

    def test_an_unknown_merge_state_is_read_again_until_clean(self):
        # Neo Sprint 27: right after the base moved, GitHub said UNKNOWN for 20 to 160 seconds.
        unknown = {"mergeStateStatus": "UNKNOWN"}
        for extra in ((), ("--dry-run",)):
            with self.subTest(extra=extra):
                result, calls, sleeps = self.run_waiting([unknown, unknown, {}], *extra)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                # The gate reads; a merge then reads the PR back once more (#759).
                self.assertEqual(sum(c[:2] == ["pr", "view"] for c in calls), 3 + (not extra))
                self.assertEqual(sleeps, [STATE_WAIT_SECONDS] * 2)
                self.assertEqual(result.stdout.count("WAITING state:"), 2)
                self.assertIn("PASS    state:", result.stdout)
                self.assertEqual(any(c[:2] == ["pr", "merge"] for c in calls), not extra)

    def test_a_merge_state_unknown_on_every_read_is_refused_after_the_bound(self):
        result, calls, sleeps = self.run_waiting([{"mergeStateStatus": "UNKNOWN"}])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(sum(c[:2] == ["pr", "view"] for c in calls), STATE_READS)
        self.assertEqual(sleeps, [STATE_WAIT_SECONDS] * (STATE_READS - 1))
        self.assertIn(f"REFUSED state: GitHub merge state is still UNKNOWN after {STATE_READS} "
                      "reads", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))
        # The whole wait stays well under a 10-minute command limit.
        self.assertLessEqual(STATE_WAIT_SECONDS * (STATE_READS - 1), 300)

    def test_other_merge_states_are_refused_without_waiting(self):
        for state in ("BLOCKED", "DIRTY", "BEHIND", "UNSTABLE", "HAS_HOOKS"):
            with self.subTest(state=state):
                result, calls, sleeps = self.run_waiting([{"mergeStateStatus": state}])
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f"REFUSED state: GitHub merge state is {state}, not CLEAN",
                              result.stdout)
                self.assertEqual(sleeps, [])
                self.assertEqual(sum(c[:2] == ["pr", "view"] for c in calls), 1)

    def test_a_closed_or_draft_pr_is_refused_without_waiting(self):
        for pr, reason in (({"state": "CLOSED"}, "not open"), ({"isDraft": True}, "draft")):
            with self.subTest(reason=reason):
                result, _, sleeps = self.run_waiting([{**pr, "mergeStateStatus": "UNKNOWN"}])
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(reason, result.stdout)
                self.assertEqual(sleeps, [])

    def test_the_gates_after_the_wait_judge_the_last_read(self):
        # The head moved while GitHub computed the merge state: checks and review see the new one.
        moved = "f" * 40
        result, calls, _ = self.run_waiting(
            [{"mergeStateStatus": "UNKNOWN"}, {"headRefOid": moved}])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(["api", "--paginate",
                       f"repos/{{owner}}/{{repo}}/commits/{moved}/check-runs?per_page=100"], calls)
        self.assertIn("REFUSED review:", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_the_gates_before_the_wait_are_judged_again_on_each_read(self):
        # Reviewer note on #309: a change between reads must refuse, not merge on the first read.
        unknown = {"mergeStateStatus": "UNKNOWN"}
        files = scenario()["files"]
        cases = {
            "retargeted base": ({"pr_reads": [unknown, {"baseRefName": "dev"}]},
                                "REFUSED route: merges into dev are maintainer-only"),
            "protected path added": (
                {"pr_reads": [unknown, {"changedFiles": len(files) + 1}],
                 "files_reads": [files, files + [changed(".agents/config.json")]]},
                "REFUSED protected: changes protected path(s) .agents/config.json"),
            "agents-paused issue opened": ({"pr_reads": [unknown, {}],
                                            "paused_reads": [[], [{"number": 5}]]},
                                           "REFUSED pause: issue #5 is labelled agents-paused"),
        }
        for name, (reads, reason) in cases.items():
            with self.subTest(name), mock.patch("time.sleep"):
                pr_reads = reads.pop("pr_reads")
                result, calls = self.run_helper(scenario(pr_reads=pr_reads, **reads), CONFIG)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("WAITING state:", result.stdout)
                self.assertIn(reason, result.stdout)
                self.assertEqual(sum(c[:2] == ["pr", "view"] for c in calls), 2)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_checks_must_be_complete_and_green_on_the_head(self):
        for checks, reason in (
            ([], "no check runs"),
            ([{"name": "CI", "status": "in_progress", "conclusion": None}], "not completed"),
            ([{"name": "CI", "status": "completed", "conclusion": "failure"}], "failure"),
            ([{"name": "CI", "status": "completed", "conclusion": "skipped"}], "no successful"),
        ):
            with self.subTest(reason=reason):
                self.assert_refused(scenario(checks=checks), reason)

    def test_only_the_latest_run_of_each_check_counts(self):
        # A rerun on the same head supersedes the earlier attempt in the same check suite.
        def run(conclusion, started):
            return {"name": "sync", "status": "completed", "conclusion": conclusion,
                    "started_at": started, "check_suite": {"id": 7}}
        passing = {"name": "Universal Quality Gate", "status": "completed",
                   "conclusion": "success", "started_at": "2026-09-29T19:00:00Z"}
        rerun_passed = [passing, run("failure", "2026-09-29T19:02:00Z"),
                        run("success", "2026-09-29T19:09:00Z")]
        self.assert_merged(scenario(checks=rerun_passed))
        rerun_failed = [passing, run("success", "2026-09-29T19:02:00Z"),
                        run("failure", "2026-09-29T19:09:00Z")]
        self.assert_refused(scenario(checks=rerun_failed),
                            "sync (check suite 7) concluded failure")

    def test_a_failed_run_is_not_hidden_by_a_same_named_run_of_another_event(self):
        # ntsrigaud/paddock #518 at e66f89d3: the pull_request run failed and the push run of
        # the same workflow on the same commit passed (#541).
        for pr_started, push_started in ((EARLY, LATE), (LATE, EARLY)):
            pair = [rest_run(GATE, "failure", PR_RUN, PR_SUITE, pr_started),
                    rest_run(GATE, "success", PUSH_RUN, PUSH_SUITE, push_started)]
            for checks in (pair, pair[::-1]):
                with self.subTest(pr_started=pr_started, first=checks[0]["conclusion"]):
                    self.assert_refused(
                        scenario(checks=checks, head_runs=GATE_RUNS),
                        f"REFUSED checks: {PR_GATE} in run {PR_RUN} concluded failure")

    def test_a_passing_rerun_supersedes_its_failed_attempt(self):
        # Both attempts share the run id and the check suite; only the job id differs.
        first = rest_run(GATE, "failure", PR_RUN, PR_SUITE, EARLY, job=127003854281)
        second = rest_run(GATE, "success", PR_RUN, PR_SUITE, LATE, job=127007134242)
        self.assert_merged(scenario(checks=[first, second], head_runs=GATE_RUNS))
        self.assert_merged(scenario(checks=[second, first], head_runs=GATE_RUNS))
        rerun_failed = [dict(first, conclusion="success"), dict(second, conclusion="failure")]
        self.assert_refused(scenario(checks=rerun_failed, head_runs=GATE_RUNS),
                            f"in run {PR_RUN} concluded failure")

    def test_same_named_jobs_of_two_workflows_are_two_checks(self):
        pair = [rest_run("build", "failure", PR_RUN, PR_SUITE, EARLY),
                rest_run("build", "success", PUSH_RUN, PUSH_SUITE, LATE)]
        runs = [head_run(PR_RUN, PR_SUITE, workflow="Quality", workflow_id=1),
                head_run(PUSH_RUN, PUSH_SUITE, workflow="Release", workflow_id=2)]
        for checks in (pair, pair[::-1]):
            self.assert_refused(scenario(checks=checks, head_runs=runs),
                                f"Quality / build (pull_request) in run {PR_RUN} concluded failure")

    def test_two_passing_events_of_one_check_both_count(self):
        result, _ = self.run_helper(scenario(head_runs=GATE_RUNS, checks=[
            rest_run(GATE, "success", PR_RUN, PR_SUITE, EARLY),
            rest_run(GATE, "success", PUSH_RUN, PUSH_SUITE, LATE)]))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("2 check runs passed", result.stdout)

    def test_a_newer_run_of_the_key_supersedes_an_old_failed_or_cancelled_one(self):
        # An edited PR body or a reopened PR starts a new run on the same head.
        newer = hygiene_check("success", old=False, started=LATE)
        for conclusion in ("failure", "cancelled"):
            older = hygiene_check(conclusion)
            for checks in ([older, newer], [newer, older]):
                with self.subTest(conclusion=conclusion, first=checks[0]["conclusion"]):
                    self.assert_merged(scenario(checks=checks, head_runs=HYGIENE_RUNS))

    def test_a_newer_failed_run_of_the_key_supersedes_an_old_pass(self):
        checks = [hygiene_check("failure", old=False, started=LATE), hygiene_check("success")]
        self.assert_refused(scenario(checks=checks, head_runs=HYGIENE_RUNS),
                            f"{HYGIENE_NAME} in run {NEW_HYGIENE} concluded failure")

    def test_a_newer_run_not_started_yet_refuses_as_not_completed(self):
        for started in (None, NOT_STARTED):
            with self.subTest(started=started):
                queued = hygiene_check(None, old=False, started=started, status="queued",
                                       completed_at=None)
                self.assert_refused(
                    scenario(checks=[hygiene_check("success"), queued], head_runs=HYGIENE_RUNS),
                    f"{HYGIENE_NAME} in run {NEW_HYGIENE} is not completed (queued)")

    def test_a_run_cancelled_before_it_started_is_not_the_latest(self):
        # cancel-in-progress can end a job still queued: it finished, but never started.
        for started in (None, NOT_STARTED):
            with self.subTest(started=started):
                cancelled = hygiene_check("cancelled", started=started, completed_at=EARLY)
                newer = hygiene_check("success", old=False, started=LATE)
                self.assert_merged(scenario(checks=[newer, cancelled], head_runs=HYGIENE_RUNS))
                self.assert_merged(scenario(checks=[cancelled, newer], head_runs=HYGIENE_RUNS))

    def test_a_skipped_same_named_pull_request_run_never_hides_a_failed_push_run(self):
        for failed_started, skipped_started in ((EARLY, LATE), (LATE, EARLY)):
            with self.subTest(failed_started=failed_started):
                pair = [rest_run(GATE, "failure", PUSH_RUN, PUSH_SUITE, failed_started),
                        rest_run(GATE, "skipped", PR_RUN, PR_SUITE, skipped_started)]
                self.assert_refused(scenario(checks=pair, head_runs=GATE_RUNS),
                                    f"{PUSH_GATE} in run {PUSH_RUN} concluded failure")

    def test_a_skipped_pull_request_run_beside_a_green_push_run_passes(self):
        # #542: the push run gates a PR whose head the push filter covers.
        pair = [rest_run(GATE, "success", PUSH_RUN, PUSH_SUITE, EARLY),
                rest_run(GATE, "skipped", PR_RUN, PR_SUITE, LATE)]
        self.assert_merged(scenario(checks=pair, head_runs=GATE_RUNS))

    def test_a_gate_with_only_skipped_entries_is_refused_naming_the_cause(self):
        # Decision 22 on #542: the route the review ran, a head no push run covers into proto.
        hygiene = hygiene_check("success", old=False)
        pr = {**SPRINT_INTO_PROTO, "headRefName": "feat/sprint-1-a/b"}
        for unproven in ("skipped", "neutral"):
            with self.subTest(conclusion=unproven):
                gate = rest_run(GATE, unproven, PR_RUN, PR_SUITE, LATE)
                self.assert_refused(scenario(pr=pr, checks=[gate, hygiene],
                                             head_runs=[*HYGIENE_RUNS, *GATE_RUNS]),
                                    f"{GATE} has only skipped entries", config=PROTOTYPE)

    def test_several_skipped_gate_entries_are_no_real_run_either(self):
        hygiene = hygiene_check("success", old=False)
        gates = [rest_run(GATE, "skipped", PR_RUN, PR_SUITE, EARLY),
                 rest_run(GATE, "skipped", PUSH_RUN, PUSH_SUITE, LATE)]
        self.assert_refused(scenario(checks=[*gates, hygiene],
                                     head_runs=[*HYGIENE_RUNS, *GATE_RUNS]),
                            f"{GATE} has only skipped entries")

    def test_a_real_gate_run_older_than_a_skip_of_its_key_still_merges(self):
        # The entry that ran is on this head, so the gate is not skipped-only. As today, the
        # newest entry stands for the key, so another check brings the success.
        pair = [rest_run(GATE, "success", PR_RUN, PR_SUITE, EARLY),
                rest_run(GATE, "skipped", PR_RUN, PR_SUITE, LATE)]
        self.assert_merged(scenario(checks=[*pair, hygiene_check("success", old=False)],
                                    head_runs=[*HYGIENE_RUNS, *GATE_RUNS]))

    def test_a_head_with_no_gate_entry_stays_as_today(self):
        # A project without the job: another successful check still carries the head.
        checks = [hygiene_check("success", old=False)]
        self.assert_merged(scenario(checks=checks, head_runs=HYGIENE_RUNS))

    def test_a_head_past_a_sprint_slash_merges_on_a_real_gate(self):
        # `SPRINT_BRANCH` has no end anchor; with a push run behind it the head is gated.
        pair = [rest_run(GATE, "success", PUSH_RUN, PUSH_SUITE, EARLY),
                rest_run(GATE, "skipped", PR_RUN, PR_SUITE, LATE)]
        self.assert_merged(scenario(pr={**SPRINT_INTO_PROTO, "headRefName": "feat/sprint-1-a/b"},
                                    checks=pair, head_runs=GATE_RUNS), config=PROTOTYPE)

    def test_a_skipped_or_neutral_run_never_supersedes_a_red_one_of_its_key(self):
        # A job with an `if:` reports skipped on the newer run: that is no proof the code passed.
        push_passed = rest_run(GATE, "success", PUSH_RUN, PUSH_SUITE, LATE)
        for unproven in ("skipped", "neutral"):
            for red in ("failure", "cancelled", "timed_out"):
                pair = [hygiene_check(red), hygiene_check(unproven, old=False, started=LATE)]
                for checks in (pair, pair[::-1]):
                    with self.subTest(unproven=unproven, red=red, first=checks[0]["conclusion"]):
                        self.assert_refused(
                            scenario(checks=[*checks, push_passed],
                                     head_runs=[*HYGIENE_RUNS, *GATE_RUNS]),
                            f"{HYGIENE_NAME} in run {OLD_HYGIENE} concluded {red}")

    def test_a_skipped_run_never_supersedes_an_unfinished_one(self):
        running = hygiene_check(None, status="in_progress", completed_at=None)
        skipped = hygiene_check("skipped", old=False, started=LATE)
        self.assert_refused(
            scenario(checks=[running, skipped, rest_run(GATE, "success", PR_RUN, PR_SUITE, LATE)],
                     head_runs=[*HYGIENE_RUNS, *GATE_RUNS]),
            f"{HYGIENE_NAME} in run {OLD_HYGIENE} is not completed (in_progress)")

    def test_a_later_run_after_a_skipped_one_judges_as_today(self):
        def third(conclusion):
            return rest_run(HYGIENE, conclusion, THIRD_HYGIENE, THIRD_HYGIENE_SUITE,
                            "2026-11-05T02:29:35Z")
        skipped = hygiene_check("skipped", old=False, started=LATE)
        self.assert_merged(scenario(checks=[hygiene_check("failure"), skipped, third("success")],
                                    head_runs=THREE_HYGIENE_RUNS))
        self.assert_refused(scenario(checks=[hygiene_check("success"), skipped, third("failure")],
                                     head_runs=THREE_HYGIENE_RUNS),
                            f"{HYGIENE_NAME} in run {THIRD_HYGIENE} concluded failure")

    def test_a_skipped_run_stays_as_today_when_nothing_of_its_key_is_red(self):
        passed = rest_run(GATE, "success", PR_RUN, PR_SUITE, LATE)
        runs = [*HYGIENE_RUNS, *GATE_RUNS]
        newer = hygiene_check("skipped", old=False, started=LATE)
        for older in ("skipped", "success", "neutral"):
            pair = [hygiene_check(older), newer]
            for checks in (pair, pair[::-1]):
                with self.subTest(older=older, first=checks[0]["conclusion"]):
                    self.assert_merged(scenario(checks=[*checks, passed], head_runs=runs))
        self.assert_merged(scenario(checks=[newer, passed], head_runs=runs))
        # The newest entry still stands for its key, so it adds no success of its own.
        self.assert_refused(scenario(checks=[hygiene_check("success"), newer], head_runs=runs),
                            "no successful check run")

    def test_a_tie_goes_to_the_newer_check_run_id_in_both_list_orders(self):
        # Same second on both: REST lists newest first, so the position favours the older run.
        older = hygiene_check("success", job=127003854281)
        newer = hygiene_check("failure", old=False, job=127007134242)
        for checks in ([older, newer], [newer, older]):
            with self.subTest(first=checks[0]["conclusion"]):
                self.assert_refused(scenario(checks=checks, head_runs=HYGIENE_RUNS),
                                    f"{HYGIENE_NAME} in run {NEW_HYGIENE} concluded failure")
        older, newer = dict(older, conclusion="failure"), dict(newer, conclusion="success")
        for checks in ([older, newer], [newer, older]):
            with self.subTest(first=checks[0]["conclusion"]):
                self.assert_merged(scenario(checks=checks, head_runs=HYGIENE_RUNS))

    def test_a_tie_goes_to_the_check_run_id_over_the_run_id(self):
        # A re-run of the older run keeps its low run id, and its job gets the higher id.
        rerun = hygiene_check("failure", job=127009999999)
        newer_run = hygiene_check("success", old=False, job=127007134242)
        for checks in ([rerun, newer_run], [newer_run, rerun]):
            with self.subTest(first=checks[0]["conclusion"]):
                self.assert_refused(scenario(checks=checks, head_runs=HYGIENE_RUNS),
                                    f"{HYGIENE_NAME} in run {OLD_HYGIENE} concluded failure")

    def test_a_tie_without_check_run_ids_keeps_the_position(self):
        def no_id(conclusion, old):
            return {k: v for k, v in hygiene_check(conclusion, old=old).items() if k != "id"}
        self.assert_merged(scenario(checks=[no_id("failure", True), no_id("success", False)],
                                    head_runs=HYGIENE_RUNS))
        self.assert_refused(scenario(checks=[no_id("success", True), no_id("failure", False)],
                                     head_runs=HYGIENE_RUNS), "concluded failure")

    def test_a_failed_gate_on_the_second_page_of_check_runs_refuses(self):
        passing = [rest_run(f"job {i}", "success", PR_RUN, PR_SUITE, LATE) for i in range(100)]
        checks = [*passing, rest_run(GATE, "failure", PR_RUN, PR_SUITE, EARLY)]
        self.assert_refused(scenario(checks=checks, head_runs=GATE_RUNS),
                            f"{PR_GATE} in run {PR_RUN} concluded failure")

    def test_a_repeated_entry_hiding_a_failed_check_run_refuses(self):
        # A re-run between two page reads shifts the offset: page 2 repeats one entry and the
        # failed one is on neither page, while `total_count` still matches the list length.
        passing = [rest_run(f"job {i}", "success", PR_RUN, PR_SUITE, LATE, job=1000 + i)
                   for i in range(100)]
        self.assert_refused(scenario(checks=[*passing, passing[0]], checks_total=101,
                                     head_runs=GATE_RUNS), "read 100 of 101 check runs")

    def test_two_runs_sharing_a_check_suite_refuse(self):
        # One suite maps to one run: the second would hide the first, and its conclusion.
        clash = head_run(NEW_HYGIENE, PR_SUITE, workflow=HYGIENE, workflow_id=HYGIENE_ID)
        checks = [rest_run(GATE, "success", PR_RUN, PR_SUITE, LATE)]
        self.assert_refused(scenario(checks=checks, head_runs=[*GATE_RUNS, clash]),
                            f"runs {PR_RUN} and {NEW_HYGIENE} share check suite {PR_SUITE}")

    def test_the_same_run_read_twice_does_not_refuse(self):
        checks = [rest_run(GATE, "success", PR_RUN, PR_SUITE, LATE)]
        self.assert_merged(scenario(checks=checks, head_runs=[*GATE_RUNS, GATE_RUNS[0]],
                                    head_runs_total=2))

    def test_a_clean_two_page_read_of_check_runs_passes(self):
        passing = [rest_run(f"job {i}", "success", PR_RUN, PR_SUITE, LATE, job=1000 + i)
                   for i in range(101)]
        self.assert_merged(scenario(checks=passing, head_runs=GATE_RUNS))

    def test_every_page_of_check_runs_counts(self):
        checks = [rest_run(f"job {i}", "success", PR_RUN, PR_SUITE, LATE) for i in range(114)]
        result, _ = self.run_helper(scenario(checks=checks, head_runs=GATE_RUNS))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("114 check runs passed", result.stdout)

    def test_a_partial_list_of_check_runs_refuses(self):
        checks = [rest_run(GATE, "success", PR_RUN, PR_SUITE, LATE)]
        self.assert_refused(scenario(checks=checks, checks_total=2, head_runs=GATE_RUNS),
                            "read 1 of 2 check runs")

    def test_a_malformed_list_of_check_runs_refuses(self):
        cases = {
            "": "the check-run list came back empty",
            "[]": "check-runs payload is not an object (got list)",
            json.dumps({"check_runs": []}): "check-runs payload is missing 'total_count'",
            json.dumps({"total_count": 0, "check_runs": 7}): "check_runs is not a list",
            json.dumps({"total_count": "1", "check_runs": []}): "total_count is not a number",
        }
        for raw, reason in cases.items():
            with self.subTest(raw=raw):
                self.assert_refused(scenario(raw={"checks": raw}), reason)

    def test_a_run_without_a_usable_identity_is_a_malformed_read(self):
        cases = {"event": (None, "", 7), "workflow_id": (None, "390154267", True),
                 "check_suite_id": (None, "113685014936"), "id": (None, "41953823593")}
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assert_refused(
                        scenario(head_runs=[dict(GATE_RUNS[0], **{key: value}), GATE_RUNS[1]]),
                        f"REFUSED github: actions/runs entry {key}")

    def test_the_518_pair_refuses_when_the_runs_lack_their_event_and_workflow(self):
        runs = [dict(run, event=None, workflow_id=None) for run in GATE_RUNS]
        pair = [rest_run(GATE, "failure", PR_RUN, PR_SUITE, EARLY),
                rest_run(GATE, "success", PUSH_RUN, PUSH_SUITE, LATE)]
        self.assert_refused(scenario(checks=pair, head_runs=runs), "REFUSED github: actions/runs")

    def test_a_check_naming_a_run_the_list_does_not_hold_stays_its_own_check(self):
        unknown, suite = 41999999999, 113699999999
        known = rest_run(GATE, "success", PR_RUN, PR_SUITE, LATE)
        failed = rest_run(GATE, "failure", unknown, suite, EARLY)
        for checks in ([known, failed], [failed, known]):
            self.assert_refused(scenario(checks=checks, head_runs=GATE_RUNS),
                                f"{GATE} (run {unknown}) concluded failure")
        checks = [rest_run(GATE, "failure", PR_RUN, PR_SUITE, EARLY),
                  rest_run(GATE, "success", unknown, suite, LATE)]
        self.assert_refused(scenario(checks=checks, head_runs=GATE_RUNS),
                            f"{PR_GATE} in run {PR_RUN} concluded failure")

    def test_the_runs_of_the_head_are_read_after_its_check_runs(self):
        # A check run names a run that already exists, so the later list holds it.
        result, calls = self.run_helper(scenario())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        reads = [c for c in calls if c[0] == "api" and ("/check-runs" in c[-1]
                                                        or "/actions/runs" in c[-1])]
        self.assertEqual(reads, [
            ["api", "--paginate",
             f"repos/{{owner}}/{{repo}}/commits/{HEAD}/check-runs?per_page=100"],
            ["api", "--paginate",
             f"repos/{{owner}}/{{repo}}/actions/runs?head_sha={HEAD}&per_page=100"]])

    def test_a_failed_read_of_the_runs_refuses(self):
        self.assert_refused(scenario(head_runs=None), "HTTP 502")

    def test_a_malformed_read_of_the_runs_refuses(self):
        missing = {k: v for k, v in GATE_RUNS[0].items() if k != "event"}
        page = {"total_count": 1, "workflow_runs": [missing]}
        cases = {
            "not json": "the workflow run list is malformed JSON",
            "": "the workflow run list came back empty",
            "[]": "actions/runs payload is not an object (got list)",
            json.dumps({"workflow_runs": []}): "actions/runs payload is missing 'total_count'",
            json.dumps({"total_count": "1", "workflow_runs": []}): "total_count is not a number",
            json.dumps({"total_count": 0}): "actions/runs payload is missing 'workflow_runs'",
            json.dumps({"total_count": 0, "workflow_runs": 7}): "workflow_runs is not a list",
            json.dumps({"total_count": 1, "workflow_runs": [7]}):
                "actions/runs entry is not an object (got int)",
            json.dumps(page): "actions/runs entry is missing 'event'",
        }
        for raw, reason in cases.items():
            with self.subTest(raw=raw):
                self.assert_refused(scenario(raw={"head_runs": raw}), reason)

    def test_a_partial_list_of_the_runs_refuses(self):
        self.assert_refused(scenario(head_runs=GATE_RUNS, head_runs_total=3),
                            "read 2 of 3 runs")

    def test_every_page_of_the_runs_is_read(self):
        # The run that supersedes the old failure sits on the second page.
        filler = [head_run(i, i, event="schedule", workflow_id=i) for i in range(1, 101)]
        checks = [hygiene_check("failure"), hygiene_check("success", old=False, started=LATE)]
        runs = [HYGIENE_RUNS[0], *filler, HYGIENE_RUNS[1]]
        self.assert_merged(scenario(checks=checks, head_runs=runs))

    def test_a_check_outside_actions_is_named_by_its_check_suite(self):
        checks = [rest_run(GATE, "success", PR_RUN, PR_SUITE, EARLY),
                  dict(rest_run("GitGuardian", "failure", 0, 113684993769, EARLY),
                       details_url="https://dashboard.gitguardian.com")]
        self.assert_refused(scenario(checks=checks),
                            "GitGuardian (check suite 113684993769) concluded failure")

    def test_a_run_without_a_readable_check_suite_stays_its_own_check(self):
        for suite in (None, {}, {"id": None}, "113685014936", {"id": [1]}):
            with self.subTest(suite=suite):
                failed = dict(rest_run(GATE, "failure", PR_RUN, PR_SUITE, EARLY),
                              check_suite=suite)
                later = dict(rest_run(GATE, "success", PR_RUN, PR_SUITE, LATE),
                             check_suite=suite)
                self.assert_refused(scenario(checks=[failed, later]), "concluded failure")

    def test_a_branch_behind_its_base_must_be_rebased(self):
        self.assert_refused(scenario(compare={"behind_by": 2}), "rebase")

    def test_the_review_must_approve_the_current_head(self):
        for comments, reason in (
            ([], "no recorded reviewer verdict"),
            ([approve(head="0" * 40)], "does not cover the current head"),
            ([approve(), {"body": "REVIEW-VERDICT: CHANGES\nREVIEWED-HEAD: " + HEAD,
                          "createdAt": "2026-09-28T13:00:00Z"}], "CHANGES"),
        ):
            with self.subTest(reason=reason):
                self.assert_refused(scenario(pr={"comments": comments}), reason)

    def test_only_a_recorded_review_verdict_counts(self):
        # A REVIEW-VERDICT the policy hook did not record was not posted by a reviewer agent.
        self.assert_refused(scenario(), "no local record", records=[])
        self.assert_refused(scenario(), "no local record",
                            records=[{"verdict": "CHANGES", "head": HEAD}])
        self.assert_refused(scenario(), "no local record",
                            records=[{"verdict": "APPROVE", "head": "0" * 40}])
        self.assert_merged(scenario(), records=[{"verdict": "APPROVE", "head": HEAD[:12]}])
        # A record written before #1389 names the removed Cursor runtime: it still counts.
        self.assert_merged(scenario(),
                           records=[{"verdict": "APPROVE", "head": HEAD[:12], "runtime": "cursor"}])
        self.assert_merged(scenario(),
                           records=[{"verdict": "APPROVE", "head": HEAD[:12],
                                     "runtime": "antigravity"}])

    def test_an_unrecorded_verdict_is_no_recorded_reviewer_verdict(self):
        # The refusal names the one unblock path left: a reviewer run, or a manual merge (#807).
        result, _ = self.run_helper(scenario(), CONFIG, records=[])
        self.assertIn("no recorded reviewer verdict", result.stdout)
        self.assertIn("merges the PR by hand", result.stdout)
        self.assertNotIn("MAINTAINER-VERDICT", result.stdout)

    def test_a_maintainer_verdict_is_no_verdict(self):
        # Per template ADR 0063 decision 1: the line is neither an approval nor a block (#807).
        for verdict in ("APPROVE", "CHANGES"):
            maintainer = {"body": f"MAINTAINER-VERDICT: {verdict}\nREVIEWED-HEAD: {HEAD}",
                          "createdAt": "2026-09-28T13:00:00Z"}
            for records in ([], [{"verdict": verdict, "head": HEAD}]):
                with self.subTest(verdict=verdict, records=records):
                    result, calls = self.run_helper(scenario(pr={"comments": [maintainer]}),
                                                    CONFIG, records=records)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("REFUSED review", result.stdout)
                    self.assertIn("no recorded reviewer verdict", result.stdout)
                    self.assertNotIn("MAINTAINER-VERDICT", result.stdout)
                    self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_later_maintainer_verdict_changes_nothing(self):
        for verdict in ("APPROVE", "CHANGES"):
            later = {"body": f"MAINTAINER-VERDICT: {verdict}\nREVIEWED-HEAD: {HEAD}",
                     "createdAt": "2026-09-28T13:00:00Z"}
            with self.subTest(verdict=verdict):
                self.assert_merged(scenario(pr={"comments": [approve(), later]}))
                self.assert_refused(scenario(pr={"comments": [
                    approve(), {"body": "REVIEW-VERDICT: CHANGES\nREVIEWED-HEAD: " + HEAD,
                                "createdAt": "2026-09-28T12:30:00Z"}, later]}), "CHANGES")

    def test_a_maintainer_line_beside_a_review_verdict_is_ignored(self):
        both = {"body": f"MAINTAINER-VERDICT: CHANGES\nREVIEW-VERDICT: APPROVE\n"
                        f"REVIEWED-HEAD: {HEAD}", "createdAt": "2026-09-28T12:00:00Z"}
        self.assert_merged(scenario(pr={"comments": [both]}))

    def test_maintainer_changes_lines_count_no_review_rounds(self):
        lines = [{"body": f"MAINTAINER-VERDICT: CHANGES\nREVIEWED-HEAD: {'0' * 40}",
                  "createdAt": f"2026-09-27T1{i}:00:00Z"} for i in range(5)]
        self.assert_merged(scenario(pr={"comments": [*lines, approve()]}))

    def test_provenance_off_accepts_any_verdict(self):
        self.assert_merged(scenario(), config={**CONFIG, "verdict_provenance": False}, records=[])

    def test_a_missing_or_malformed_record_is_no_record(self):
        result, _ = self.run_helper(scenario(), CONFIG, records=[])
        self.assertIn("no local record", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    # #1638: the Sprint 92 Reviewer's session, which re-ran the `git diff` part of a denied
    # line, and the `deny_redo` record its stop wrote (session_records.record_deny_redo).
    REDO_SESSION = [{"verdict": "APPROVE", "head": HEAD, "agent_type": "reviewer",
                     "agent_id": "r-redo"}]
    DENY_REDO = {"record": "deny_redo", "v": 1, "time": "2026-12-21T14:51:17+00:00",
                 "runtime": "claude", "agent_type": "reviewer", "agent_id": "r-redo",
                 "route": "command", "tool": "Bash",
                 "command": "git diff origin/feat/x...HEAD -- a.py && for f in a; do :; done",
                 "reason": "for is not an allowed command",
                 "redo": "gh pr diff 12 --name-only && git diff origin/feat/x HEAD -- a.py"}

    def test_a_verdict_whose_session_has_a_deny_redo_record_is_refused(self):
        # #1638 AC2: the refusal names the record and asks for a fresh Reviewer of the head.
        result, calls = self.run_helper(scenario(), records=self.REDO_SESSION,
                                        agent_records=[self.DENY_REDO])
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("REFUSED review", result.stdout)
        self.assertIn("deny_redo", result.stdout)
        self.assertIn(self.DENY_REDO["command"], result.stdout)
        self.assertIn(self.DENY_REDO["redo"], result.stdout)
        self.assertIn("fresh Reviewer", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))
        result, _ = self.run_helper(scenario(), CONFIG, "--dry-run", records=self.REDO_SESSION,
                                    agent_records=[self.DENY_REDO])
        self.assertIn(f"next: review {HEAD}", result.stdout)

    def test_a_verdict_recorded_void_is_refused(self):
        # #1638 AC1 and AC2: the recorder voided the verdict at its post.
        void = "the session re-ran a denied command before this verdict: denied: x"
        records = [dict(self.REDO_SESSION[0], void=void)]
        result, calls = self.run_helper(scenario(), records=records)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(void, result.stdout)
        self.assertIn("fresh Reviewer", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_clean_session_verdict_is_accepted_as_before(self):
        # #1638 AC3: a deny_redo of another session, or a record with no agent id, changes
        # nothing; nor does a void record once a fresh Reviewer's clean one covers the head.
        other = dict(self.DENY_REDO, agent_id="r-other")
        no_id = dict(self.DENY_REDO, agent_id=None)
        self.assert_merged(scenario(), records=self.REDO_SESSION, agent_records=[other, no_id])
        self.assert_merged(scenario(), agent_records=[self.DENY_REDO, no_id])
        fresh = dict(self.REDO_SESSION[0], agent_id="r-fresh")
        void = dict(self.REDO_SESSION[0], void="the session re-ran a denied command")
        self.assert_merged(scenario(), records=[void, fresh], agent_records=[self.DENY_REDO])

    def test_criteria_are_never_accepted_on_a_voided_session_s_table_alone(self):
        # #1735, #1771 AC4: a voided APPROVE and a clean one on the same head, each with its
        # own comment. The record ties no comment to its session, so whenever a record of the
        # approval is void every APPROVE on that head must pass gate `criteria`. On the base
        # the newest comment, the voided session's full table, decided alone.
        fresh = dict(self.REDO_SESSION[0], agent_id="r-fresh")
        void = dict(self.REDO_SESSION[0], void="the session re-ran a denied command")
        clean_short = approve_table(*STRICT_HEADER, *STRICT_TABLE[2:3], STRICT_TABLE[4],
                                    when="2026-09-28T11:00:00Z")
        voided_full = approve_table(*STRICT_TABLE, when="2026-09-28T12:00:00Z")
        for records, agent_records in (([void, fresh], []),
                                       ([self.REDO_SESSION[0], fresh], [self.DENY_REDO])):
            with self.subTest(records=records):
                result, calls = self.run_helper(ticketed([clean_short, voided_full]), CONFIG,
                                                "--dry-run", records=records,
                                                agent_records=agent_records)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("PASS    review:", result.stdout)
                self.assertIn("REFUSED criteria:", result.stdout)
                self.assertIn("omits AC2", result.stdout)
                self.assertIn("2026-09-28T11:00:00Z", result.stdout)
                self.assertIn("void", result.stdout)
                self.assertIn("every APPROVE", result.stdout)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_voided_and_a_clean_approval_that_both_answer_pass_criteria(self):
        # #1771 AC4: with every APPROVE on the head answering, the clean one is among them.
        fresh = dict(self.REDO_SESSION[0], agent_id="r-fresh")
        void = dict(self.REDO_SESSION[0], void="the session re-ran a denied command")
        both = [approve_table(*STRICT_TABLE, when="2026-09-28T11:00:00Z"),
                approve_table(*FULL_TABLE, when="2026-09-28T12:00:00Z")]
        self.assert_merged(ticketed(both), records=[void, fresh])
        # An APPROVE on an older head is no approval of this head and is not read.
        older = approve_table("AC1: MET", head="0" * 40, when="2026-09-28T10:00:00Z")
        self.assert_merged(ticketed([older, *both]), records=[void, fresh])
        # Without a void record, the newest verdict alone decides, as before.
        self.assert_merged(ticketed([approve_table("AC1: MET", when="2026-09-28T11:00:00Z"),
                                     both[1]]))

    def test_a_missing_agent_records_file_refuses_naming_it(self):
        # #1735, #1771 AC5: with verdict_provenance and agent_records on, a records file that
        # is missing is no history without a deny_redo record: gate `review` refuses, naming it.
        result, calls = self.run_helper(scenario(), CONFIG, "--dry-run", agent_records=None)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED review:", result.stdout)
        self.assertIn("agent_records.jsonl", result.stdout)
        self.assertIn("cannot be read", result.stdout)
        self.assertIn(f"next: review {HEAD}", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_an_unreadable_agent_records_file_refuses_naming_it(self):
        # #1771 AC5: a directory or a file that is not UTF-8 at the path cannot be read.
        helper = load_helper()
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        record = tmp / "verdicts.jsonl"
        record.write_text("".join(json.dumps(r) + "\n" for r in RECORDED))
        (tmp / "a-directory").mkdir()
        (tmp / "not-utf-8.jsonl").write_bytes(b"\xff\xfe\n")
        pr = {"comments": [approve()], "reviews": []}
        for name in ("a-directory", "not-utf-8.jsonl", "missing.jsonl"):
            with self.subTest(file=name), mock.patch.dict(
                    os.environ, {"AGENT_RECORDS_FILE": str(tmp / name)}):
                with self.assertRaises(helper.Refused) as refused:
                    helper.check_review(pr, HEAD, {"verdict_provenance": True}, record)
                self.assertEqual(refused.exception.gate, "review")
                self.assertIn(str(tmp / name), refused.exception.reason)

    def test_a_missing_agent_records_file_is_not_read_with_either_setting_off(self):
        # #1771 AC5: `agent_records: false` turns recording off, so no file is expected, and
        # `verdict_provenance: false` reads no record at all.
        for config in ({**CONFIG, "agent_records": False},
                       {**CONFIG, "verdict_provenance": False}):
            with self.subTest(config=config):
                self.assert_merged(scenario(), config=config, agent_records=None)

    def test_verdict_patterns_match_the_policy(self):
        # The helper reads verdicts through scripts/lib/verdicts.py (#1158), whose patterns are
        # the ones the policy hook records with.
        policy_file = REPO_ROOT / ".agents" / "policy" / "policy.py"
        for name, helper_name in (("REVIEW_VERDICT", "VERDICT"),
                                  ("REVIEWED_HEAD", "REVIEWED_HEAD")):
            def pattern(path, var):
                return re.search(rf'^{var} = re.compile\((r".+")', path.read_text(), re.MULTILINE).group(1)
            with self.subTest(name=name):
                self.assertEqual(pattern(policy_file, name), pattern(VERDICTS, helper_name))
        record = re.compile(r'^VERDICT_RECORD = "(.+)"', re.MULTILINE)
        self.assertEqual(record.search(policy_file.read_text()).group(1),
                         record.search(HELPER.read_text()).group(1))

    def test_a_short_head_prefix_is_accepted(self):
        result, _ = self.run_helper(scenario(pr={"comments": [approve(head=HEAD[:12])]}))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_an_approval_answering_every_id_and_the_story_met_passes(self):
        # #1165 AC1: the Reviewer's own table, read from the ticket's ids, passes when full.
        for lines in (FULL_TABLE,
                      ("- AC2: MET - the quoted README line", "- AC1: MET - test_advertise",
                       "- STORY: MET - peers find the node")):
            with self.subTest(lines=lines):
                result, calls = self.run_helper(ticketed([approve_table(*lines)]))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("PASS    criteria:", result.stdout)
                self.assertIn("AC1, AC2", result.stdout)
                self.assertIn(["issue", "view", "7", "--json", "body"], calls)
                self.assertTrue(any(c[:2] == ["pr", "merge"] for c in calls), "not merged")

    def test_an_approval_table_short_of_met_is_refused_naming_it(self):
        # #1165 AC1: an omitted id, a PARTIAL or NOT MET line, or no `STORY: MET` refuses.
        for lines, named in (
            (("AC1: MET", "STORY: MET"), "omits AC2"),
            ((), "omits AC1, AC2"),
            (("AC1: MET", "AC2: PARTIAL", "STORY: MET"), "marks AC2 PARTIAL"),
            (("AC1: NOT MET", "AC2: MET", "STORY: MET"), "marks AC1 NOT MET"),
            (("AC1: MET", "AC1: PARTIAL", "AC2: MET", "STORY: MET"), "marks AC1 PARTIAL"),
            (("AC1: MET", "AC2: MET"), "lacks `STORY: MET`"),
            (("AC1: MET", "AC2: MET", "STORY: PARTIAL"), "marks STORY PARTIAL"),
            (("AC1: MET", "AC2: MET", "STORY: NOT MET"), "marks STORY NOT MET"),
            (("AC1: met", "AC2: MET", "STORY: MET"), "omits AC1"),
        ):
            with self.subTest(lines=lines):
                result, calls = self.run_helper(ticketed([approve_table(*lines)]), CONFIG,
                                                "--dry-run")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED criteria:", result.stdout)
                self.assertIn(named, result.stdout)
                self.assertIn("#7", result.stdout)
                self.assertIn(f"next: review {HEAD}", result.stdout)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_every_closed_ticket_s_ids_need_an_answer(self):
        # #1165 AC1: a PR closing two tickets answers the ids of both.
        second = TICKET_BODY + "- **AC3** Given a peer, Then it lists the node.\n"
        data = scenario(pr={"body": "Closes #7\nCloses #8", "comments": [
            approve_table(*FULL_TABLE)]}, tickets={"7": {"body": TICKET_BODY},
                                                   "8": {"body": second}})
        self.assert_refused(data, "omits AC3")
        data["pr"]["comments"] = [approve_table("AC3: MET", *FULL_TABLE)]
        self.assert_merged(data)

    def test_every_closing_form_of_pr_hygiene_names_the_ticket(self):
        # #1165 AC1: `Closes: #7`, any closing keyword, and any case read as PR Hygiene does.
        for body in ("Closes: #7", "fixes #7", "Resolves: #7", "CLOSES #7", "Fixed: #7",
                     "closed #7"):
            with self.subTest(body=body):
                data = ticketed([approve()])
                data["pr"]["body"] = body
                self.assert_refused(data, "omits AC1, AC2")

    def test_the_qualified_and_url_forms_of_this_repository_name_the_ticket(self):
        # #1337 AC1: `owner/repo#n` and the issue URL of this repository close the ticket, as
        # PR Hygiene reads them through scripts/lib/closing.py; the repository is the PR's url.
        for body in ("Closes ntsrigaud/paddock#7", "Fixes NTSRIGAUD/Paddock#7",
                     "Resolves https://github.com/ntsrigaud/paddock/issues/7"):
            with self.subTest(body=body):
                data = ticketed([approve()])
                data["pr"].update(body=body, url="https://github.com/ntsrigaud/paddock/pull/12")
                self.assert_refused(data, "omits AC1, AC2")

    def test_a_closing_reference_in_code_names_no_ticket(self):
        # #1337 AC1: a fenced block closes nothing on GitHub, and PR Hygiene skips it; so does
        # the merge helper now.
        for body in ("Refs #1\n\n```\nCloses #7\n```", "Refs #1\n\n~~~\nCloses #7\n~~~"):
            with self.subTest(body=body):
                data = ticketed([approve()])
                data["pr"]["body"] = body
                result, calls = self.run_helper(data)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("PASS    criteria: skipped", result.stdout)
                self.assertNotIn(["issue", "view", "7", "--json", "body"], calls)

    def test_a_closing_reference_github_reads_as_text_is_judged(self):
        # #1337: an escaped backtick, a backtick fence with a backtick in its info string, and a
        # fence in a list item hide no reference on GitHub, so gate criteria judges the ticket.
        for body in (r"Refs #1 \`Closes #7\`", "Refs #1\n```a`\nCloses #7",
                     "Refs #1\n- item\n  ```\nCloses #7"):
            with self.subTest(body=body):
                data = ticketed([approve()])
                data["pr"]["body"] = body
                result, calls = self.run_helper(data)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED criteria:", result.stdout)
                self.assertIn("omits AC1, AC2", result.stdout)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_closing_reference_in_an_inline_code_span_is_judged(self):
        # #1337 AC1, amended: no inline span is skipped, so a body whose only closing
        # reference is quoted inline closes the ticket, and gate criteria judges it.
        data = ticketed([approve()])
        data["pr"]["body"] = "Refs #1\n\nAn example: `Closes #7`."
        result, calls = self.run_helper(data)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED criteria:", result.stdout)
        self.assertIn("omits AC1, AC2", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_fence_line_after_a_non_commonmark_line_break_hides_nothing(self):
        # #1337: GitHub ends a line only at LF, CR or CRLF, so a U+2028 or form feed before a
        # fence line leaves it text, and gate criteria judges the ticket the body closes.
        for sep in (" ", "\x0c"):
            with self.subTest(sep=repr(sep)):
                data = ticketed([approve()])
                data["pr"]["body"] = f"Refs #1\n\nx{sep}```\nCloses #7\ny{sep}```"
                result, calls = self.run_helper(data)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED criteria:", result.stdout)
                self.assertIn("omits AC1, AC2", result.stdout)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_closing_reference_to_another_repository_is_refused_naming_it(self):
        # #1337 AC2: the helper cannot read another repository's criteria, so it refuses rather
        # than read the body as closing no ticket; a body that also closes a ticket here too.
        for body in ("Closes other/paddock#7", "Closes #7\nFixes other/paddock#7",
                     "Resolves https://github.com/other/paddock/issues/7",
                     "Closes ntsrigaud/paddock#7"):
            with self.subTest(body=body):
                data = ticketed([approve_table(*FULL_TABLE)])
                data["pr"]["body"] = body
                if "ntsrigaud" not in body:
                    data["pr"]["url"] = "https://github.com/ntsrigaud/paddock/pull/12"
                result, calls = self.run_helper(data, CONFIG, "--dry-run")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED criteria:", result.stdout)
                self.assertIn("paddock#7", result.stdout)
                self.assertIn("another repository", result.stdout)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_prototype_sprint_pr_is_exempt_as_pr_hygiene_exempts_it(self):
        # #1337 AC3: one exemption, by head and base: a sprint PR into proto/<name> closes its
        # tickets by keyword, and each ticket PR carried its own criteria into the sprint.
        data = scenario(pr={**SPRINT_INTO_PROTO, "body": "Closes #7\nCloses #8"},
                        tickets={"7": {"body": TICKET_BODY}, "8": {"body": TICKET_BODY}})
        result, calls = self.run_helper(data, PROTOTYPE)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    criteria: skipped: a sprint PR", result.stdout)
        self.assertFalse(any(c[:2] == ["issue", "view"] for c in calls))
        # A ticket PR into the same sprint branch is still judged.
        self.assert_refused(ticketed([approve()]), "omits AC1, AC2", config=PROTOTYPE)

    def test_a_table_line_inside_a_code_fence_is_no_answer(self):
        # #1165 AC1: as the ids reader does, the table reader skips fenced lines.
        fenced = approve_table("```", *FULL_TABLE, "```")
        self.assert_refused(ticketed([fenced]), "omits AC1, AC2")
        half = approve_table("AC1: MET", "AC2: MET", "```", "STORY: MET", "```")
        self.assert_refused(ticketed([half]), "lacks `STORY: MET`")

    def test_met_with_its_evidence_in_parentheses_reads_as_met(self):
        # #1335 AC1: `MET (evidence)` reads as `MET - evidence` and a bare `MET` do.
        for lines in (
            ("AC1: MET (test_advertise)", "AC2: MET (the quoted README line)",
             "STORY: MET (peers find the node)"),
            ("- AC1: MET (test_advertise)", "- AC2: MET - the quoted README line",
             "- STORY: MET (peers find the node (checked by hand))"),
            ("AC1: MET (test_advertise) - also run by hand", "AC2: MET",
             "STORY: MET (peers find the node) "),
        ):
            with self.subTest(lines=lines):
                result, calls = self.run_helper(ticketed([approve_table(*lines)]))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("PASS    criteria:", result.stdout)
                self.assertTrue(any(c[:2] == ["pr", "merge"] for c in calls), "not merged")

    def test_a_status_short_of_met_refuses_in_every_evidence_form(self):
        # #1335 AC2: `PARTIAL` and `NOT MET` refuse bare, with ` - evidence`, and with
        # ` (evidence)`, alone and beside a `MET` line for the same id or the story. A reader
        # that took the parentheses for `MET` only would pass the line it cannot read.
        for status in ("PARTIAL", "NOT MET"):
            for form in ("", " - a failing run", " (a failing run)", " (MET on the base)"):
                for name in ("AC1", "STORY"):
                    short = f"{name}: {status}{form}"
                    rest = tuple(line for line in FULL_TABLE if not line.startswith(name))
                    with self.subTest(line=short, beside="nothing"):
                        self.assert_refused(ticketed([approve_table(short, *rest)]),
                                            "REFUSED criteria:")
                    for lines in ((*FULL_TABLE, short), (short, *FULL_TABLE)):
                        with self.subTest(line=short, beside=lines):
                            self.assert_refused(ticketed([approve_table(*lines)]),
                                                f"marks {name} {status}")

    def test_an_unknown_status_or_a_longer_word_is_no_answer(self):
        # #1335 AC2: `UNMET`, and a status word with more characters directly after it, answer
        # nothing in any form, so the id counts as omitted.
        for answer in ("UNMET", "UNMET - no test", "UNMET (no test)", "METHOD",
                       "METHOD - a test", "METHOD (a test)", "MET(a test)", "MET-a test",
                       "METHOD NOT MET", "PARTIALLY MET", "PARTIALLY (a test)",
                       "NOT METHOD (a test)", "MET: a test", "MET a test", "MET -",
                       "MET, a test"):
            with self.subTest(answer=answer):
                self.assert_refused(ticketed([approve_table(f"AC1: {answer}", "AC2: MET",
                                                            "STORY: MET")]), "omits AC1;")

    def test_a_line_indented_as_a_code_block_is_no_table_line(self):
        # #1335 AC3: four or more spaces, or a tab, start a Markdown code block.
        for indent in ("    ", "     ", "\t", "  \t", "        "):
            for marker in ("", "- "):
                with self.subTest(indent=indent, marker=marker):
                    one = approve_table(f"{indent}{marker}AC1: MET", "AC2: MET", "STORY: MET")
                    self.assert_refused(ticketed([one]), "omits AC1;")
                    every = approve_table(*(f"{indent}{marker}{line}" for line in FULL_TABLE))
                    result, _ = self.run_helper(ticketed([every]), CONFIG, "--dry-run")
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("omits AC1, AC2", result.stdout)
                    self.assertIn("lacks `STORY: MET`", result.stdout)

    def test_an_indented_short_answer_still_refuses_beside_a_margin_met(self):
        # #1335 AC3: an indented line answers nothing when it says MET, but one that marks an
        # id or the story NOT MET or PARTIAL refuses, as on the base, whatever sits beside it.
        for lines, problem in (
            (("AC1: MET", "    AC1: NOT MET", "AC2: MET", "STORY: MET"), "marks AC1 NOT MET"),
            (("- AC1: MET", "    - AC1: NOT MET", "- AC2: MET", "- STORY: MET"),
             "marks AC1 NOT MET"),
            (("AC1: MET", "\tAC1: PARTIAL", "AC2: MET", "STORY: MET"), "marks AC1 PARTIAL"),
            (("AC1: MET", "AC2: MET", "STORY: MET", "        STORY: PARTIAL (half)"),
             "marks STORY PARTIAL"),
            (("AC1: MET", "AC2: MET", "STORY: MET", "  \t- AC2: NOT MET - no test"),
             "marks AC2 NOT MET"),
            (("AC2: MET", "STORY: MET", "    AC1: NOT MET"), "marks AC1 NOT MET"),
        ):
            with self.subTest(lines=lines):
                self.assert_refused(ticketed([approve_table(*lines)]), problem)

    def test_an_indented_met_answers_nothing_and_a_margin_line_still_does(self):
        # #1335 AC3: an indented MET alone leaves its id omitted; beside a margin MET it
        # changes nothing, so the margin line answers and the gate passes.
        self.assert_refused(ticketed([approve_table("    AC1: MET", "AC2: MET", "STORY: MET")]),
                            "omits AC1;")
        self.assert_refused(ticketed([approve_table("AC1: MET", "AC2: MET", "\tSTORY: MET")]),
                            "lacks `STORY: MET`")
        self.assert_merged(ticketed([approve_table(*FULL_TABLE, "    AC1: MET", "\tSTORY: MET")]))

    def test_a_fenced_short_answer_beside_a_margin_met_is_skipped(self):
        # #1335 AC3: the base skips fenced lines and so does the head: a fenced NOT MET beside
        # a margin MET for the same id leaves the gate passing.
        fenced = approve_table(*FULL_TABLE, "```", "AC1: NOT MET", "    STORY: PARTIAL", "```")
        self.assert_merged(ticketed([fenced]))

    def test_an_unclosed_parenthesis_after_met_reads_as_met(self):
        # #1335 AC3: `MET (` reads as MET, as `MET - x` does.
        self.assert_merged(ticketed([approve_table("AC1: MET (", "AC2: MET - x",
                                                   "STORY: MET")]))

    def test_a_line_indented_up_to_three_spaces_stays_a_table_line(self):
        # #1335 AC3: Markdown reads one to three leading spaces as a paragraph or, with a
        # marker, as a list item nested under the line above; both stay table lines.
        for indent in (" ", "  ", "   "):
            for marker in ("", "- ", "* "):
                with self.subTest(indent=indent, marker=marker):
                    lines = (f"{indent}{marker}AC1: MET", f"{indent}{marker}AC2: MET - a line",
                             f"{indent}{marker}STORY: MET")
                    self.assert_merged(ticketed([approve_table(*lines)]))
                    short = approve_table(*FULL_TABLE, f"{indent}{marker}AC2: PARTIAL")
                    self.assert_refused(ticketed([short]), "marks AC2 PARTIAL")

    def test_a_strict_table_answering_every_id_and_the_story_with_evidence_passes(self):
        # #1771 AC3: the table alone answers the ticket; on the base it answered nothing.
        result, calls = self.run_helper(ticketed([approve_table(*STRICT_TABLE)]))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    criteria: the approval answers AC1, AC2 of #7", result.stdout)
        self.assertTrue(any(c[:2] == ["pr", "merge"] for c in calls), "not merged")

    def test_a_strict_table_short_of_an_id_the_story_or_evidence_is_refused(self):
        # #1771 AC3: an omitted id, no STORY row, or a MET row with an empty evidence cell
        # refuses, naming each id and what is missing.
        ac1, ac2, story = STRICT_TABLE[2:]
        for rows, named in (
            ((ac1, story), ["omits AC2"]),
            ((ac1, ac2), ["lacks `STORY: MET`"]),
            ((ac1, "| AC2 | MET |  |", story), ["gives AC2 no evidence"]),
            ((ac1, "| AC2 | MET | - |", story), ["gives AC2 no evidence"]),
            ((ac1, "| AC2 | MET | <!-- hidden --> |", story), ["gives AC2 no evidence"]),
            (("| AC1 | MET | |", ac2, "| STORY | MET |   |"),
             ["gives AC1, STORY no evidence"]),
            (("| AC1 | MET | |", story), ["omits AC2", "gives AC1 no evidence"]),
        ):
            with self.subTest(rows=rows):
                result, calls = self.run_helper(
                    ticketed([approve_table(*STRICT_HEADER, *rows)]), CONFIG, "--dry-run")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED criteria:", result.stdout)
                for text in named:
                    self.assertIn(text, result.stdout)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_short_table_row_beside_a_plain_met_line_is_refused_naming_it(self):
        # #1771 AC2: the form of verdicts posted before the table, a plain `AC<n>: MET` line,
        # beside a table row marking the same id short of MET; on the base the row was unread.
        for name, short in (("AC1", "NOT MET"), ("AC2", "PARTIAL"), ("STORY", "PARTIAL")):
            for lines in ((*STRICT_HEADER, f"| {name} | {short} | half of it |", "",
                           *FULL_TABLE),
                          (*FULL_TABLE, "", *STRICT_HEADER, f"| {name} | {short} | x |")):
                with self.subTest(name=name, lines=lines):
                    self.assert_refused(ticketed([approve_table(*lines)]),
                                        f"marks {name} {short}")

    def test_every_short_row_github_shows_beside_a_plain_met_line_is_refused(self):
        # #1771 AC2, #1926 round 1: a note after the result in its cell, a `\|` in the result
        # cell, or a last row without its outer pipes, each shown by GitHub as AC1 short of
        # MET, beside a plain `AC1: MET` line; on the round-1 head the gate passed them.
        for short in ("NOT MET", "PARTIAL"):
            for row in (f"| AC1 | {short} (a note) | x |", rf"| AC1 | {short} \| note | x |",
                        f"AC1 | {short} | x"):
                lines = (*STRICT_HEADER, "| AC2 | MET | y |", "| STORY | MET | z |", row, "",
                         "AC1: MET")
                with self.subTest(row=row):
                    self.assert_refused(ticketed([approve_table(*lines)]), f"marks AC1 {short}")

    def test_the_table_is_read_from_the_newest_recorded_verdict_only(self):
        # #1165 AC1 under template ADRs 0014 and 0063: a table outside the verdict counts not.
        later = {"body": "\n".join(FULL_TABLE), "createdAt": "2026-09-28T13:00:00Z"}
        self.assert_refused(ticketed([approve(), later]), "omits AC1, AC2")
        earlier = approve_table(*FULL_TABLE, when="2026-09-28T11:00:00Z")
        self.assert_refused(ticketed([earlier, approve()]), "omits AC1, AC2")

    def test_the_table_check_is_skipped_with_a_note_without_ticket_ids(self):
        # #1165 AC2: a changelog PR, a ticket without ids, or no ticket at all: the other
        # checks decide, and the criteria line says why the table was not read.
        changelog = scenario([changed("CHANGELOG.md", 12)],
                             pr={"baseRefName": "feat/sprint-2-rules",
                                 "headRefName": "docs/sprint-2-changelog"},
                             tickets={"7": {"body": TICKET_BODY}})
        for data, note in (
            (changelog, "a sprint changelog PR"),
            (scenario(), "#7 has no criterion ids"),
            (scenario(tickets={"7": {"body": "## Acceptance Criteria\n- Given x, Then y.\n"}}),
             "#7 has no criterion ids"),
            (scenario(pr={"body": "Refs #7"}, tickets={"7": {"body": TICKET_BODY}}),
             "names no ticket"),
            (scenario(pr={"body": None}), "names no ticket"),
        ):
            with self.subTest(note=note, body=data["pr"]["body"]):
                result, calls = self.run_helper(data)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("PASS    criteria: skipped:", result.stdout)
                self.assertIn(note, result.stdout)
                if note != "#7 has no criterion ids":
                    self.assertFalse(any(c[:2] == ["issue", "view"] for c in calls))

    def test_a_skipped_table_check_leaves_the_other_checks_deciding(self):
        # #1165 AC2: a skip passes only the table; the review gate still refuses a CHANGES.
        rejected = {"body": f"REVIEW-VERDICT: CHANGES\nREVIEWED-HEAD: {HEAD}",
                    "createdAt": "2026-09-28T13:00:00Z"}
        self.assert_refused(scenario(pr={"body": "", "comments": [approve(), rejected]}),
                            "REFUSED review:")

    def test_the_table_format_has_one_home_that_the_helper_reads(self):
        # #1165, #1771 and #1849 AC1: `agent-delivery` Section 3 states the table format, the
        # helper reads its sample, and both Reviewer role files show the table, not the plain
        # answer lines, without restating the format. The Grok file is read only when
        # `runtimes` lists grok (runtime_table.py, #1765).
        home = (REPO_ROOT / ".agents" / "skills" / "agent-delivery" / "references"
                / "3-the-reviewer-loop.md").read_text(encoding="utf-8")
        self.assertIn("the home of its format: the header `| Criterion | Result | Evidence |`",
                      home)
        load_helper()  # puts scripts/ on sys.path, where the helper's table reader lives (#1158)
        verdicts = importlib.import_module("lib.verdicts")

        def sample(text):
            """The rows the helper reads in the ```text block holding the criterion table."""
            blocks = re.findall(r"^ *```text\n(.*?)^ *```", text, re.MULTILINE | re.DOTALL)
            block = next(block for block in blocks if "| Criterion |" in block)
            return [(row.id, row.result) for row in verdicts.table_rows(block)]

        self.assertEqual(sample(home), [("AC1", "MET"), ("AC2", "MET"), ("STORY", "MET")])
        self.assertEqual(verdicts.TABLE_LINE.findall(home), [])
        for runtime in ("claude", "grok"):
            role = REPO_ROOT / f".{runtime}" / "agents" / "reviewer.md"
            with self.subTest(role=role.parent.parent.name):
                if runtime not in runtime_table.listed():
                    self.skipTest(f"{runtime} is not listed in .agents/config.json → runtimes")
                text = role.read_text(encoding="utf-8")
                self.assertIn("criterion table", text)
                self.assertIn("derive your own evidence", text)
                self.assertIn("including each `(doc)` id", text)
                self.assertNotIn("is the home of its format", text)
                self.assertEqual(sample(text), [("AC1", "MET"), ("STORY", "MET")])
                self.assertEqual(verdicts.TABLE_LINE.findall(text), [])

    def test_an_unreadable_ticket_refuses(self):
        # #1165 AC1: the ids cannot be read, so the table cannot be judged (fail closed).
        self.assert_refused(scenario(tickets={"7": None}), "REFUSED github:")

    def test_ticket_prs_over_the_line_cap_are_refused(self):
        self.assert_refused(scenario([changed("src/zco/big.py", 390, 20)]), "max_pr_lines")

    def test_sprint_prs_have_no_line_cap(self):
        big = [changed("src/zco/big.py", 900, 20)]
        self.assert_merged(scenario(big, pr=SPRINT_INTO_PROTO), PROTOTYPE)

    def test_docs_and_markdown_do_not_count_against_the_line_cap_by_default(self):
        # Neo PR #901: 303 code lines and a 108-line ADR and guide were refused as 411 lines.
        files = [changed("src/zco/discovery.py", 290, 13), changed("docs/guide/discovery.md", 100),
                 changed("README.md", 6, 2), changed("tests/test_discovery.py", 500)]
        result, calls = self.run_helper(scenario(files), CONFIG)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    size: 303 code lines (cap 400); 108 lines in pr_size_exclude "
                      "paths not counted", result.stdout)
        self.assertTrue(any(c[:2] == ["pr", "merge"] for c in calls), "not merged")

    def test_code_over_the_line_cap_is_refused_with_both_counts(self):
        files = [changed("src/zco/discovery.py", 401), changed("docs/guide.md", 30)]
        result, _ = self.run_helper(scenario(files), CONFIG)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED size: 401 code lines changed; max_pr_lines is 400 (30 lines in "
                      "pr_size_exclude paths not counted)", result.stdout)

    def test_deleted_code_counts_against_the_line_cap(self):
        self.assert_refused(scenario([changed("src/zco/old.py", 0, 401)]),
                            "401 code lines changed")
        self.assert_merged(scenario([changed("src/zco/old.py", 0, 400)]))

    def test_a_rename_into_an_excluded_path_still_counts_when_the_old_path_is_code(self):
        files = [changed("docs/x.py", 401, 0, previous="scripts/x.py")]
        self.assert_refused(scenario(files), "401 code lines changed")

    def test_a_rename_between_excluded_paths_is_not_counted(self):
        files = [changed("docs/new.md", 401, 0, previous="docs/old.md")]
        self.assert_merged(scenario(files))

    def test_an_empty_exclude_list_restores_the_old_count(self):
        files = [changed("src/zco/discovery.py", 303), changed("docs/guide/discovery.md", 108)]
        self.assert_refused(scenario(files), "411 code lines changed; max_pr_lines is 400 "
                            "(0 lines in pr_size_exclude paths not counted)",
                            config={**CONFIG, "pr_size_exclude": []})

    def test_a_project_may_name_its_own_excluded_paths(self):
        files = [changed("src/zco/discovery.py", 303), changed("notes/plan.txt", 108)]
        self.assert_merged(scenario(files), config={**CONFIG, "pr_size_exclude": ["notes/**"]})
        self.assert_refused(scenario([changed("src/zco/discovery.py", 303),
                                      changed("docs/guide/discovery.md", 108)]),
                            "411 code lines", config={**CONFIG, "pr_size_exclude": ["notes/**"]})

    def test_an_invalid_exclude_list_is_refused(self):
        for value in ("docs/**", ["docs/**", 3], {"docs/**": True}, [None], True):
            with self.subTest(value=value):
                self.assert_refused(scenario(), "REFUSED size: pr_size_exclude must be a list of "
                                    "glob patterns", config={**CONFIG, "pr_size_exclude": value})

    def test_an_absent_or_null_exclude_list_is_the_default(self):
        module = load_helper()
        for config in ({}, {"pr_size_exclude": None}):
            with self.subTest(config=config):
                self.assertEqual(module.size_excludes(config), ["**/*.md", "docs/**"])

    def test_exclude_globs_match_whole_paths_with_double_star_directories(self):
        module = load_helper()
        cases = {
            ("README.md", "**/*.md"): True,
            ("docs/a/b.md", "**/*.md"): True,
            (".agents/decisions/0001-x.md", "**/*.md"): True,
            ("scripts/x.py", "**/*.md"): False,
            ("scripts/x.mdx", "**/*.md"): False,
            ("docs/a/b.md", "docs/**"): True,
            ("docs/diagram.svg", "docs/**"): True,
            ("docs", "docs/**"): False,
            ("src/docs/a.py", "docs/**"): False,
            ("documents/a.py", "docs/**"): False,
            ("README.md", "*.md"): True,
            ("docs/a.md", "*.md"): False,
            ("a/b/c/d.txt", "a/**/d.txt"): True,
            ("a/d.txt", "a/**/d.txt"): True,
            ("a/bd.txt", "a/**/d.txt"): False,
            ("notes/x1.txt", "notes/x?.txt"): True,
            ("notes/x/.txt", "notes/x?.txt"): False,
            ("a+b.md", "a+b.md"): True,
            ("aab.md", "a+b.md"): False,
        }
        for (path, pattern), expected in cases.items():
            with self.subTest(path=path, pattern=pattern):
                self.assertIs(module.glob_match(path, pattern), expected)

    def test_ai_attribution_is_refused(self):
        trailer = [{"messageHeadline": "feat: x",
                    "messageBody": "Co-Authored-By: Claude <noreply@anthropic.com>"}]
        self.assert_refused(scenario(pr={"commits": trailer}), "AI attribution")

    def test_an_ai_commit_author_is_refused(self):
        for author in ({"login": "claude", "name": "claude[bot]",
                        "email": "41898282+claude[bot]@users.noreply.github.com"},
                       {"login": "", "name": "Claude Code", "email": "jane@example.com"},
                       {"login": "copilot-swe-agent[bot]", "name": "Copilot", "email": ""},
                       {"login": "", "name": "Claude Opus 4.5", "email": "noreply@anthropic.com"},
                       {"login": "", "name": "Jane", "email": "noreply@openai.com"},
                       {"login": "", "name": "Claude Sonnet 4", "email": "jane@example.com"},
                       {"login": "", "name": "Anthropic Claude", "email": "jane@example.com"},
                       {"login": "", "name": "OpenAI Codex", "email": "jane@example.com"},
                       {"login": "", "name": "Devin AI", "email": "jane@example.com"},
                       {"login": "", "name": "Gemini Code Assist", "email": "jane@example.com"},
                       {"login": "google-labs-jules[bot]", "name": "Jules", "email": ""},
                       {"login": "", "name": "Jane Doe (aider)", "email": "jane@example.com"}):
            with self.subTest(author=author):
                human = {"login": "jane", "name": "Jane Doe", "email": "jane@example.com"}
                commits = [{"messageHeadline": "feat(core): x", "messageBody": "",
                            "authors": [human, author]}]
                self.assert_refused(scenario(pr={"commits": commits}),
                                    "AI attribution found (AGENTS.md §8)")

    def test_human_and_machine_user_authors_merge(self):
        commits = [{"messageHeadline": "feat(core): x", "messageBody": "",
                    "authors": [{"login": "jane", "name": "Claudette Colvin",
                                 "email": "cc@example.com"},
                                {"login": "deploy-bot", "name": "deploy-bot",
                                 "email": "12345+deploy-bot@users.noreply.github.com"},
                                {"login": "cd", "name": "Claude Dupont",
                                 "email": "claude@anthropic.com"},
                                {"login": "jd", "name": "Jo", "email": "jo@openai.com"}]}]
        self.assert_merged(scenario(pr={"commits": commits}))

    def test_a_commit_subject_of_74_characters_warns_and_76_is_refused(self):
        subject = "feat(core): " + "x" * 64
        commits = [{"oid": "c" * 40, "messageHeadline": subject, "messageBody": ""}]
        self.assert_refused(scenario(pr={"commits": commits}), f"{'c' * 12}: {subject} (76 chars)")
        for length in (75, 74, 71):
            with self.subTest(length=length):
                commits = [{"oid": "d" * 40, "messageHeadline": subject[:length],
                            "messageBody": ""}]
                result, calls = self.run_helper(scenario(pr={"commits": commits}))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(f"WARNING subjects: {'d' * 12}: {subject[:length]} ({length} chars)",
                              result.stdout)
                [comment] = [c for c in calls if c[:2] == ["pr", "comment"]]
                self.assertIn(f"({length} chars)", comment[-1])
        commits = [{"oid": "e" * 40, "messageHeadline": subject[:70], "messageBody": ""}]
        result, _ = self.run_helper(scenario(pr={"commits": commits}))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("WARNING", result.stdout)

    def test_custom_commit_subject_limits_are_honoured(self):
        cases = [({"commit_subject_max": 40}, 41, False, False),
                 ({"commit_subject_max": 40}, 40, True, False),
                 ({"commit_subject_max": 100}, 100, True, True),
                 ({"commit_subject_target": 40, "commit_subject_max": 50}, 45, True, True),
                 ({"commit_subject_target": 40, "commit_subject_max": 50}, 51, False, False),
                 ({"commit_subject_target": 75, "commit_subject_max": 75}, 75, True, False)]
        for keys, length, merges, warns in cases:
            with self.subTest(keys=keys, length=length):
                commits = [{"messageHeadline": "feat(core): " + "x" * (length - 12),
                            "messageBody": ""}]
                data, config = scenario(pr={"commits": commits}), {**CONFIG, **keys}
                if not merges:
                    self.assert_refused(data, f"({length} chars)", config)
                    continue
                result, _ = self.run_helper(data, config)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual("WARNING subjects" in result.stdout, warns, result.stdout)

    def test_invalid_commit_subject_limits_are_refused(self):
        for keys in ({"commit_subject_max": 0}, {"commit_subject_max": "75"},
                     {"commit_subject_max": None}, {"commit_subject_max": True},
                     {"commit_subject_target": 0}, {"commit_subject_target": "70"},
                     {"commit_subject_target": None}, {"commit_subject_target": 80},
                     {"commit_subject_target": 60, "commit_subject_max": 50}):
            with self.subTest(keys=keys):
                self.assert_refused(scenario(), next(iter(keys)), {**CONFIG, **keys})

    def test_a_range_with_a_merge_commit_still_checks_subjects(self):
        # Gate 10 cannot see commit parents, so a subject alone never waives the rule for the
        # range: a commit named "Merge ..." must not switch the checks off (#171).
        commits = [{"messageHeadline": "feat(core): " + "x" * 64, "messageBody": ""},
                   {"messageHeadline": "Merge pull request #3 from o/feat/ticket-1.1-x",
                    "messageBody": ""}]
        self.assert_refused(scenario(pr={"commits": commits}), "(76 chars)")

    def test_long_merge_commit_subjects_are_not_checked(self):
        commits = [{"messageHeadline": "feat(core): x", "messageBody": ""},
                   {"messageHeadline": "Merge branch 'feat/sprint-1-discovery' into "
                                       "feat/ticket-1.2-advertise-the-node", "messageBody": ""}]
        self.assert_merged(scenario(pr={"commits": commits}))

    def test_malformed_github_json_is_refused_not_a_traceback(self):
        for name in ("pr", "files", "checks"):
            with self.subTest(response=name):
                result, calls = self.run_helper(scenario(raw={name: "{not json"}))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED github:", result.stdout)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_github_response_missing_a_key_is_refused_not_a_traceback(self):
        cases = {
            "pr": json.dumps({"number": 12}),
            "files": json.dumps([{"additions": 1, "deletions": 0}]),
            "checks": json.dumps({"total_count": 0}),
        }
        for name, raw in cases.items():
            with self.subTest(response=name):
                result, calls = self.run_helper(scenario(raw={name: raw}))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED github:", result.stdout)
                self.assertIn("missing", result.stdout)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_missing_key_names_the_key_and_the_payload(self):
        cases = {
            "pr": (json.dumps({"number": 12}), "pr view payload is missing 'state'"),
            "files": (json.dumps([{"additions": 1, "deletions": 0}]),
                      "changed-file entry is missing 'filename'"),
            "checks": (json.dumps({"total_count": 0}), "check-runs payload is missing"),
        }
        for name, (raw, reason) in cases.items():
            with self.subTest(response=name):
                result, _ = self.run_helper(scenario(raw={name: raw}))
                self.assertIn(reason, result.stdout)

    def test_a_payload_entry_that_is_not_an_object_is_reported_as_such(self):
        cases = {
            "files": (json.dumps(["README.md"]), "changed-file entry is not an object (got str)"),
            "checks": (json.dumps({"check_runs": [7]}),
                       "check-runs entry is not an object (got int)"),
        }
        for name, (raw, reason) in cases.items():
            with self.subTest(response=name):
                result, _ = self.run_helper(scenario(raw={name: raw}))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(reason, result.stdout)
                self.assertNotIn("string indices", result.stdout)

    def test_a_bug_in_a_gate_propagates_instead_of_being_refused(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("agent_merge_under_test", HELPER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "config.json").write_text(json.dumps(CONFIG))
        pr = scenario()["pr"]

        def broken_gate(*args, **kwargs):
            raise TypeError("a code bug")

        module.gh_json = lambda *args: pr
        module.changed_files = lambda pr: []
        module.check_route = broken_gate
        with self.assertRaises(TypeError):
            module.main(["12", "--config", str(tmp / "config.json"),
                         "--decision-log", str(tmp / "decisions.jsonl")])
        # The run still leaves its one decision line: an error, not a refusal or a merge.
        [error] = self.decisions(tmp / "decisions.jsonl")
        self.assertEqual((error["decision"], error["pr"]), ("error", 12))
        self.assertIn("TypeError: a code bug", error["reason"])

    # ---- Approvals across identical rebases (template ADR 0014 amendment, #122) ------------

    def rebased_ticket(self):
        # Built once per class and copied for each test.
        return RebasedTicket.copied_to(copy_of_fixture(self, RebasedTicket))

    def run_rebased(self, ticket, records=None, comments=None, **kwargs):
        records = records if records is not None else [
            {"verdict": "APPROVE", "head": ticket.reviewed, "agent_type": "reviewer"}]
        comments = comments if comments is not None else [approve(head=ticket.reviewed)]
        data = scenario(pr={"headRefOid": ticket.rebased, "comments": comments})
        return self.run_helper(data, CONFIG, records=records, cwd=ticket.work, **kwargs)

    def test_an_approval_survives_a_rebase_that_changes_nothing(self):
        ticket = self.rebased_ticket()
        result, calls = self.run_rebased(ticket)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(["pr", "merge", "12", "--merge", "--match-head-commit", ticket.rebased],
                      calls)
        self.assertIn(f"approval carried over from {ticket.reviewed}: identical patch",
                      result.stdout)

    def test_a_maintainer_line_carries_nothing_over(self):
        ticket = self.rebased_ticket()
        maintainer = {"body": f"MAINTAINER-VERDICT: APPROVE\nREVIEWED-HEAD: {ticket.reviewed}",
                      "createdAt": "2026-09-28T13:00:00Z"}
        result, calls = self.run_rebased(ticket, records=[], comments=[maintainer])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("no recorded reviewer verdict", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_rebase_that_changes_a_line_needs_a_new_review(self):
        ticket = self.rebased_ticket()
        ticket.amend_a_line()
        result, calls = self.run_rebased(ticket)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED review", result.stdout)
        self.assertIn(ticket.reviewed, result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_the_refusal_after_a_changed_rebase_names_the_verdict_it_needs(self):
        # #577 (Astro #1056): the refusal says the approval did not carry over and that a new
        # verdict is needed on the new head, as agent-delivery Section 3 states the rule.
        ticket = self.rebased_ticket()
        ticket.amend_a_line()
        result, _ = self.run_rebased(ticket)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("not an identical patch, so the approval does not carry over",
                      result.stdout)
        self.assertIn(f"a new verdict is needed on {ticket.rebased[:12]}", result.stdout)
        self.assertIn("agent-delivery Section 3", result.stdout)

    def test_a_git_error_during_the_comparison_refuses(self):
        ticket = self.rebased_ticket()
        for name, data in (
            ("unknown reviewed head", {"comments": [approve(head="f" * 40)]}),
            ("base not on origin", {"baseRefName": "feat/sprint-9-missing"}),
        ):
            with self.subTest(case=name):
                records = [{"verdict": "APPROVE", "head": h, "agent_type": "reviewer"}
                           for h in (ticket.reviewed, "f" * 40)]
                pr = {"headRefOid": ticket.rebased, "comments": [approve(head=ticket.reviewed)],
                      **data}
                result, calls = self.run_helper(scenario(pr=pr), CONFIG, records=records,
                                                cwd=ticket.work)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED", result.stdout)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))
        # Outside any repository, git itself fails: still a refusal.
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        result, _ = self.run_helper(scenario(pr={"comments": [approve(head="0" * 40)]}),
                                    records=[{"verdict": "APPROVE", "head": "0" * 40}],
                                    cwd=outside)
        self.assertIn("REFUSED review", result.stdout)

    def test_only_a_full_reviewed_head_carries_over(self):
        # A prefix names a commit only up to uniqueness in the local object store.
        ticket = self.rebased_ticket()
        short = ticket.reviewed[:12]
        result, calls = self.run_rebased(
            ticket, records=[{"verdict": "APPROVE", "head": short, "agent_type": "reviewer"}],
            comments=[approve(head=short)])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED review", result.stdout)
        self.assertIn("full 40-character", result.stdout)
        self.assertIn(f"a new verdict is needed on {ticket.rebased[:12]}", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_an_unrecorded_earlier_verdict_does_not_carry_over(self):
        ticket = self.rebased_ticket()
        result, _ = self.run_rebased(ticket, records=[])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("no local record", result.stdout)

    # ---- Approvals across a reviewed history rewrite (template ADR 0047, #463) -------------

    def rewritten_ticket(self, tests_text="def test_advertise():\n    pass\n"):
        """The rebased ticket gains a second commit (the reviewed head), then both commits are
        combined into one with a new subject on the same base; `tests_text` sets the test
        file the rewrite leaves. Returns the ticket: `reviewed` is the head of two commits,
        `rebased` the rewritten head."""
        ticket = self.rebased_ticket()
        ticket.git("switch", "-q", TICKET)
        reviewed = ticket.commit("test_discovery.py", "def test_advertise():\n    pass\n",
                                 "test(discovery): cover advertise")
        ticket.git("push", "-q", "origin", TICKET)
        ticket.git("reset", "-q", "--soft", SPRINT)
        (ticket.work / "test_discovery.py").write_text(tests_text)
        ticket.git("add", "test_discovery.py")
        ticket.git("commit", "-q", "-m", "feat(discovery): advertise the node, with its test")
        ticket.git("push", "-q", "--force", "origin", TICKET)
        ticket.reviewed, ticket.rebased = reviewed, ticket.git("rev-parse", "HEAD")
        ticket.git("switch", "-q", SPRINT)
        return ticket

    def test_an_approval_carries_over_to_a_rewrite_with_an_identical_tree(self):
        ticket = self.rewritten_ticket()
        self.assertEqual(ticket.git("rev-parse", f"{ticket.reviewed}^{{tree}}"),
                         ticket.git("rev-parse", f"{ticket.rebased}^{{tree}}"))
        result, calls = self.run_rebased(ticket)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(["pr", "merge", "12", "--merge", "--match-head-commit", ticket.rebased],
                      calls)
        self.assertIn(f"approval carried over from {ticket.reviewed}: identical patch",
                      result.stdout)

    def test_a_rewrite_whose_tree_differs_needs_a_new_review(self):
        ticket = self.rewritten_ticket(tests_text="def test_advertise():\n    assert True\n")
        result, calls = self.run_rebased(ticket)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED review", result.stdout)
        self.assertIn(ticket.reviewed, result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_an_approval_of_another_head_with_the_same_tree_and_base_carries_over(self):
        # The verdict covers the change against the base, not the commits (template ADR 0047):
        # a head never pushed to the PR, with the same tree on the same base, is the same patch.
        ticket = self.rebased_ticket()
        tree = ticket.git("rev-parse", f"{ticket.rebased}^{{tree}}")
        parent = ticket.git("merge-base", ticket.rebased, SPRINT)
        other = ticket.git("commit-tree", tree, "-p", parent, "-m", "feat(discovery): other")
        records = [{"verdict": "APPROVE", "head": other, "agent_type": "reviewer"}]
        result, _ = self.run_rebased(ticket, records=records, comments=[approve(head=other)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"approval carried over from {other}: identical patch", result.stdout)

    def test_an_approval_of_an_unrelated_head_with_the_same_tree_does_not_carry_over(self):
        # A root commit shares no history with the base: it has no merge base, so no patch.
        ticket = self.rebased_ticket()
        tree = ticket.git("rev-parse", f"{ticket.rebased}^{{tree}}")
        orphan = ticket.git("commit-tree", tree, "-m", "feat(discovery): unrelated")
        records = [{"verdict": "APPROVE", "head": orphan, "agent_type": "reviewer"}]
        result, calls = self.run_rebased(ticket, records=records, comments=[approve(head=orphan)])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED review", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    # ---- The merge decision log -------------------------------------------------------------

    def decisions(self, path=None):
        lines = (path or self.decision_log).read_text().splitlines()
        return [json.loads(line) for line in lines]

    def test_each_run_appends_one_decision_line(self):
        result, _ = self.run_helper(scenario())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [merged] = self.decisions()
        self.assertEqual((merged["decision"], merged["pr"], merged["head"]), ("merged", 12, HEAD))
        self.assertRegex(merged["time"], r"^\d{4}-\d\d-\d\dT")
        self.assertIn("reason", merged)

        result, _ = self.run_helper(scenario(compare={"behind_by": 2}))
        [refused] = self.decisions()
        self.assertEqual((refused["decision"], refused["pr"], refused["head"]),
                         ("refused", 12, HEAD))
        self.assertIn("rebase", refused["reason"])
        self.assertEqual(refused["gate"], "current")

        result, _ = self.run_helper(scenario(), CONFIG, "--dry-run")
        self.assertEqual([d["decision"] for d in self.decisions()], ["dry-run"])

    def test_a_crash_is_logged_as_an_error_and_merges_nothing(self):
        result, calls = self.run_helper(scenario(), CONFIG, "--config", "/nonexistent/config")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FileNotFoundError", result.stderr)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))
        [error] = self.decisions()
        self.assertEqual((error["decision"], error["pr"]), ("error", 12))
        self.assertIn("FileNotFoundError", error["reason"])

    def test_an_unwritable_log_refuses_before_merging(self):
        # A merge must never happen without its decision line.
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        result, calls = self.run_helper(scenario(), CONFIG, "--decision-log", str(tmp),
                                        decision_log=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED log", result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(any(c[:2] in (["pr", "merge"], ["pr", "comment"]) for c in calls))

    def test_a_carried_over_approval_is_logged_as_such(self):
        ticket = self.rebased_ticket()
        self.run_rebased(ticket)
        [merged] = self.decisions()
        self.assertEqual(merged["head"], ticket.rebased)
        self.assertIn(f"approval carried over from {ticket.reviewed}", merged["reason"])

    def test_the_log_lives_under_the_git_common_directory(self):
        ticket = self.rebased_ticket()
        self.run_rebased(ticket, decision_log=False)
        self.run_rebased(ticket, records=[], decision_log=False)
        log = ticket.work / ".git" / "agents" / "merge-decisions.jsonl"
        self.assertEqual([d["decision"] for d in self.decisions(log)], ["merged", "refused"])

    def test_the_decision_log_path_matches_the_policy(self):
        policy_file = REPO_ROOT / ".agents" / "policy" / "policy.py"
        name = re.compile(r'^MERGE_DECISIONS = "(.+)"', re.MULTILINE)
        self.assertIsNotNone(name.search(policy_file.read_text()))
        self.assertEqual(name.search(policy_file.read_text()).group(1),
                         name.search(HELPER.read_text()).group(1))

    def test_dry_run_never_merges(self):
        result, calls = self.run_helper(scenario(), CONFIG, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(any(c[:2] in (["pr", "merge"], ["pr", "comment"]) for c in calls))

    # ---- The read-back after the merge (#759) ------------------------------------------------

    def run_merge_reads(self, reads):
        """Merge with the PR read back as `reads` after `gh pr merge`; return (result, calls,
        sleeps). time.sleep is mocked, so the bounded wait never sleeps for real. The sleeps
        are the helper's waits of a second or more: the mock also catches the sub-second
        polls of `subprocess` while git runs, in gate `integrity` and in the harness's
        `clean_checkout` (#1720)."""
        with mock.patch("time.sleep") as sleep:
            result, calls = self.run_helper(scenario(merged_reads=reads))
        return result, calls, [c.args[0] for c in sleep.call_args_list if c.args[0] >= 1]

    def after_merge(self, calls):
        return calls[[c[:2] for c in calls].index(["pr", "merge"]) + 1:]

    def assert_not_reported_merged(self, result, calls, decision):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertNotIn("MERGED  PR", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "comment"] for c in calls), "audited")
        [logged] = self.decisions()
        self.assertEqual((logged["decision"], logged["head"], logged["gate"]),
                         (decision, HEAD, "merge"))

    def test_a_pr_shown_merged_at_the_checked_head_is_reported_and_audited(self):
        result, calls, sleeps = self.run_merge_reads([{"state": "MERGED"}])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"MERGED  PR #12 at {HEAD[:12]}", result.stdout)
        self.assertEqual(sleeps, [])
        after = self.after_merge(calls)
        self.assertEqual([c[:2] for c in after],
                         [["pr", "view"], ["pr", "comment"],
                          ["api", f"repos/{{owner}}/{{repo}}/git/ref/heads/{TICKET}"],
                          ["pr", "list"]])
        self.assertIn(f"`{HEAD}`", after[1][after[1].index("--body") + 1])
        self.assertEqual([d["decision"] for d in self.decisions()], ["merged"])

    def test_a_pr_shown_merged_on_the_third_read_is_merged(self):
        # GitHub's eventual consistency: the merge call returns before the PR reads MERGED.
        result, calls, sleeps = self.run_merge_reads([{"state": "OPEN"}, {"state": "OPEN"},
                                                      {"state": "MERGED"}])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"MERGED  PR #12 at {HEAD[:12]}", result.stdout)
        self.assertEqual(sleeps, [MERGE_WAIT_SECONDS] * 2)
        self.assertEqual(sum(c[:2] == ["pr", "view"] for c in self.after_merge(calls)), 3)
        self.assertTrue(any(c[:2] == ["pr", "comment"] for c in calls), "no audit comment")
        self.assertEqual([d["decision"] for d in self.decisions()], ["merged"])

    def test_a_pr_still_open_with_auto_merge_is_queued(self):
        auto = {"state": "OPEN", "autoMergeRequest": {"mergeMethod": "MERGE"}}
        result, calls, sleeps = self.run_merge_reads([auto])
        self.assert_not_reported_merged(result, calls, "queued")
        self.assertIn(f"QUEUED  merge: PR #12 at {HEAD[:12]}", result.stdout)
        self.assertIn("auto-merge", result.stdout)
        # The read-back is bounded: MERGE_READS reads, MERGE_WAIT_SECONDS apart.
        self.assertEqual(sum(c[:2] == ["pr", "view"] for c in self.after_merge(calls)),
                         MERGE_READS)
        self.assertEqual(sleeps, [MERGE_WAIT_SECONDS] * (MERGE_READS - 1))
        self.assertLessEqual(MERGE_WAIT_SECONDS * (MERGE_READS - 1), 15)

    def test_a_pr_still_open_without_auto_merge_is_unknown(self):
        result, calls, sleeps = self.run_merge_reads([{"state": "OPEN"}])
        self.assert_not_reported_merged(result, calls, "unknown")
        self.assertIn(f"UNKNOWN merge: PR #12 at {HEAD[:12]}", result.stdout)
        self.assertIn("OPEN", result.stdout)
        self.assertEqual(sleeps, [MERGE_WAIT_SECONDS] * (MERGE_READS - 1))

    def test_a_pr_merged_at_another_head_is_not_merged(self):
        moved = "f" * 40
        result, calls, sleeps = self.run_merge_reads([{"state": "MERGED", "headRefOid": moved}])
        self.assert_not_reported_merged(result, calls, "unknown")
        self.assertIn(moved, result.stdout)
        # Another read cannot change the head a merged PR has.
        self.assertEqual(sleeps, [])

    def test_a_closed_pr_after_the_merge_is_unknown(self):
        result, calls, sleeps = self.run_merge_reads([{"state": "CLOSED"}])
        self.assert_not_reported_merged(result, calls, "unknown")
        self.assertIn("CLOSED", result.stdout)
        self.assertEqual(sleeps, [])

    def test_a_read_back_that_keeps_failing_is_unknown(self):
        result, calls, sleeps = self.run_merge_reads([None])
        self.assert_not_reported_merged(result, calls, "unknown")
        self.assertIn("could not be read", result.stdout)
        self.assertEqual(sleeps, [MERGE_WAIT_SECONDS] * (MERGE_READS - 1))

    def test_a_failed_read_then_merged_is_merged(self):
        result, _, sleeps = self.run_merge_reads([None, {"state": "MERGED"}])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sleeps, [MERGE_WAIT_SECONDS])
        self.assertEqual([d["decision"] for d in self.decisions()], ["merged"])

    # ---- The merged head's delete command (#786) ----------------------------------------------

    def run_merged(self, data=None, config=CONFIG):
        """Merge `data` (default: a ticket PR); return (result, calls) after checking that no
        `gh` call writes through the API: the helper prints the delete command, never runs it."""
        result, calls = self.run_helper(data or scenario(), config)
        for call in calls:
            self.assertFalse({"-X", "--method"} & set(call), call)
        return result, calls

    def head_line(self, result):
        lines = [line for line in result.stdout.splitlines() if line.startswith("HEAD ")]
        self.assertEqual(len(lines), 1, result.stdout)
        return lines[0]

    # #1478 AC4: the per_pr command is the leased delete at the merged head, the form
    # `scripts/agents_clean.py --remote` prints, so a head that moved after the merge is kept.
    LEASED = ("git push origin --force-with-lease=refs/heads/feat/ticket-1.2-advertise:"
              f"{HEAD} --delete feat/ticket-1.2-advertise")

    @staticmethod
    def push_lines(result):
        return [line.strip() for line in result.stdout.splitlines() if "git push origin" in line]

    def test_a_confirmed_ticket_merge_prints_the_delete_command_and_deletes_nothing(self):
        result, calls = self.run_merged()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.push_lines(result), [self.LEASED])
        self.assertIn("AGENTS.md Section 5", self.head_line(result))
        self.assertIn(["api", "repos/{owner}/{repo}/git/ref/heads/feat/ticket-1.2-advertise"],
                      calls)
        self.assertIn(["pr", "list", "--head", "feat/ticket-1.2-advertise", "--state", "open",
                       "--json", "number"], calls)
        # The command comes after the MERGED line, which stays the run's verdict.
        self.assertLess(result.stdout.index("MERGED  PR #12"),
                        result.stdout.index("git push origin"))

    def assert_no_delete_command(self, result, reason):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"MERGED  PR #12 at {HEAD[:12]}", result.stdout)
        self.assertEqual(self.push_lines(result), [])
        self.assertIn(reason, self.head_line(result))

    def test_a_head_that_moved_after_the_merge_prints_no_command(self):
        moved = "f" * 40
        result, _ = self.run_merged(scenario(head_tips=[moved]))
        self.assert_no_delete_command(result, moved[:12])

    def test_a_head_already_gone_from_origin_prints_no_command(self):
        result, _ = self.run_merged(scenario(head_tips=[None]))
        self.assert_no_delete_command(result, "could not be read")

    def test_a_head_another_open_pr_uses_prints_no_command(self):
        result, _ = self.run_merged(scenario(open_prs=[{"number": 13}]))
        self.assert_no_delete_command(result, "#13")

    def test_an_unreadable_open_pr_list_prints_no_command(self):
        result, _ = self.run_merged(scenario(open_prs=None))
        self.assert_no_delete_command(result, "could not be read")

    def test_a_non_ticket_head_prints_no_command(self):
        for data, config in ((scenario(pr=SPRINT_INTO_PROTO), PROTOTYPE),
                             (self.changelog(), CONFIG)):
            with self.subTest(head=data["pr"]["headRefName"]):
                result, calls = self.run_merged(data, config)
                self.assert_no_delete_command(result, "not a sprint ticket branch")
                self.assertFalse(any(c[:2] == ["pr", "list"] for c in calls))

    # ---- remote_cleanup: per_pr (the default) or sprint_batch (#1092) -------------------------

    def test_per_pr_set_explicitly_prints_the_delete_command_as_the_default(self):
        result, _ = self.run_merged(config={**CONFIG, "remote_cleanup": "per_pr"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.push_lines(result), [self.LEASED])

    def test_per_pr_names_no_actor_and_points_to_section_9(self):
        # #1509 AC2: the per_pr line names the leased delete and points to agent-delivery
        # Section 9 for who runs it, like the sprint_batch and ci lines: it names no role.
        for config in (CONFIG, {**CONFIG, "remote_cleanup": "per_pr"}):
            with self.subTest(remote_cleanup=config.get("remote_cleanup")):
                result, _ = self.run_merged(config=config)
                self.assertEqual(self.push_lines(result), [self.LEASED])
                line = self.head_line(result)
                self.assertIn("leased at the merged head", line)
                self.assertIn("`agent-delivery` Section 9, Remote ticket heads", line)
                for actor in ("maintainer", "Lead", "Integrator", "Implementer"):
                    self.assertNotIn(actor, line)

    def test_sprint_batch_prints_no_per_pr_command_and_reads_nothing(self):
        result, calls = self.run_merged(config={**CONFIG, "remote_cleanup": "sprint_batch"})
        self.assert_no_delete_command(result, "sprint_batch")
        line = self.head_line(result)
        self.assertIn("scripts/agents_clean.py --remote --sprint", line)
        # The head is left for the sprint's delete step: no read of it or its PRs.
        self.assertNotIn(["api", "repos/{owner}/{repo}/git/ref/heads/feat/ticket-1.2-advertise"],
                         calls)
        self.assertFalse(any(c[:2] == ["pr", "list"] for c in calls))

    def test_sprint_batch_names_the_per_head_leased_delete_and_section_9(self):
        # #1478 AC1: the line names the sprint's delete command, one leased delete per head,
        # after the sprint PR merges, and points to agent-delivery Section 9 for who runs it, so
        # a cleanup that CI runs (#1494) does not make it wrong: it names no role for the delete.
        result, _ = self.run_merged(config={**CONFIG, "remote_cleanup": "sprint_batch"})
        line = self.head_line(result)
        self.assertIn("one leased delete per head", line)
        self.assertIn("`python3 scripts/agents_clean.py --remote --delete --sprint <sprint issue>`",
                      line)
        self.assertIn("after the maintainer merges the sprint PR", line)
        self.assertIn("`agent-delivery` Section 9, Remote ticket heads", line)
        self.assertNotIn("batched", line)
        self.assertNotIn("Lead", line)

    def test_an_unknown_remote_cleanup_value_prints_no_command_and_names_it(self):
        for value in ("sprint_merge", True, None):
            with self.subTest(value=value):
                result, _ = self.run_merged(config={**CONFIG, "remote_cleanup": value})
                self.assert_no_delete_command(result, "remote_cleanup")
                self.assertIn(repr(value), self.head_line(result))
                self.assertIn("per_pr, sprint_batch, ci", self.head_line(result))

    # ---- remote_cleanup: ci, the sprint cleanup workflow (#1494 AC8) ---------------------------

    def test_ci_leaves_the_head_to_the_cleanup_workflow_and_reads_nothing(self):
        result, calls = self.run_merged(config={**CONFIG, "remote_cleanup": "ci"})
        self.assert_no_delete_command(result, "remote_cleanup is ci")
        line = self.head_line(result)
        self.assertNotIn("kept: remote_cleanup must be", line)
        # The head waits for the workflow: no read of it or its PRs.
        self.assertNotIn(["api", "repos/{owner}/{repo}/git/ref/heads/feat/ticket-1.2-advertise"],
                         calls)
        self.assertFalse(any(c[:2] == ["pr", "list"] for c in calls))

    def test_ci_names_the_workflow_first_and_the_sweep_and_hand_command_as_fallbacks(self):
        result, _ = self.run_merged(config={**CONFIG, "remote_cleanup": "ci"})
        line = self.head_line(result)
        self.assertIn("deleted by CI when the maintainer merges the sprint PR", line)
        self.assertIn("`.github/workflows/sprint-cleanup.yml`", line)
        self.assertIn("recorded on the sprint issue", line)
        self.assertIn("only as fallbacks", line)
        self.assertIn("`gh workflow run sprint-cleanup.yml -f delete=true`", line)
        self.assertIn("`python3 scripts/agents_clean.py --remote --delete --sprint <sprint issue>`",
                      line)
        self.assertIn("`agent-delivery` Section 9, Remote ticket heads", line)
        self.assertLess(line.index("deleted by CI"), line.index("only as fallbacks"))
        self.assertLess(line.index("only as fallbacks"), line.index("gh workflow run"))
        self.assertLess(line.index("only as fallbacks"), line.index("--remote --delete"))

    def test_a_queued_or_unknown_merge_prints_no_command(self):
        auto = {"state": "OPEN", "autoMergeRequest": {"mergeMethod": "MERGE"}}
        for reads in ([auto], [{"state": "OPEN"}], [{"state": "CLOSED"}]):
            with self.subTest(reads=reads):
                result, calls, _ = self.run_merge_reads(reads)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(self.push_lines(result), [])
                self.assertNotIn("HEAD ", result.stdout)
                self.assertFalse(any(c[:2] == ["pr", "list"] for c in calls))

    def test_a_dry_run_prints_no_command(self):
        result, calls = self.run_helper(scenario(), CONFIG, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.push_lines(result), [])
        self.assertFalse(any(c[:2] == ["pr", "list"] for c in calls))

    def test_attribution_pattern_matches_the_pr_checks(self):
        checks = REPO_ROOT / "scripts" / "pr_checks.py"
        pattern = re.compile(r'AI_ATTRIBUTION = re.compile\(\s*r"(.+)"')
        self.assertEqual(pattern.search(HELPER.read_text()).group(1),
                         pattern.search(checks.read_text()).group(1))

    def test_identity_pattern_matches_the_pr_checks(self):
        checks = REPO_ROOT / "scripts" / "pr_checks.py"
        pattern = re.compile(r'AI_IDENTITY = re.compile\(\s*r"(.+)"')
        self.assertIsNotNone(pattern.search(HELPER.read_text()), "AI_IDENTITY not in the helper")
        self.assertEqual(pattern.search(HELPER.read_text()).group(1),
                         pattern.search(checks.read_text()).group(1))

    def test_branch_patterns_match_the_project_sync_component(self):
        # Installed projects carry the component under .github/scripts/; the template under
        # components/. Two copies of these patterns drifted once (#42, #43).
        copies = [REPO_ROOT / ".github" / "scripts" / "project_sync.py",
                  REPO_ROOT / "components" / "project-sync" / "project_sync.py"]
        found = [path for path in copies if path.is_file()]
        if not found:
            self.skipTest("the Project Sync component is not installed")
        # The merge helper imports them from scripts/lib/branches.py. Compare the compiled
        # patterns, so the literal form (`r"..."` or `rf"..."`) does not matter.
        shared = load_module(REPO_ROOT / "scripts" / "lib" / "branches.py", "branches_copy")
        for path in found:
            copy = load_module(path, "project_sync_copy")
            with self.subTest(copy=str(path.relative_to(REPO_ROOT))):
                self.assertEqual(pattern_drift(shared, copy, BRANCH_PATTERNS), [])

    def test_a_drifted_pattern_is_found(self):
        shared = types.SimpleNamespace(**{name: re.compile("^a$") for name in BRANCH_PATTERNS})
        copy = types.SimpleNamespace(**{name: re.compile("^a$") for name in BRANCH_PATTERNS})
        self.assertEqual(pattern_drift(shared, copy, BRANCH_PATTERNS), [])
        copy.HOTFIX_BRANCH = re.compile("^a")  # the lax start-only form the component had
        del copy.BACK_MERGE_BRANCH
        self.assertEqual(pattern_drift(shared, copy, BRANCH_PATTERNS),
                         ["HOTFIX_BRANCH", "BACK_MERGE_BRANCH"])


# ---- Merges while behind (gate `current`) and the sprint tip (gate `tip`), #192 -------------

MERGE_BASE = "e" * 40
VERIFIED = "f" * 40
RELAXED = {**CONFIG, "max_behind_commits": 5}


def push_run(conclusion, when="2026-10-19T10:00:00Z", status="completed", sha=VERIFIED):
    """One push-triggered run of ci.yml on the sprint branch."""
    return {"head_sha": sha, "status": status, "conclusion": conclusion, "created_at": when}


def tip_compare(merges, plain=1, status="ahead", ahead=None):
    """`compare/<verified>...<base>`: the commits on the base since its last verified push."""
    commits = ([{"sha": f"{i:040x}", "parents": [{"sha": "1" * 40}, {"sha": "2" * 40}]}
                for i in range(merges)]
               + [{"sha": f"{i + 100:040x}", "parents": [{"sha": "1" * 40}]}
                  for i in range(plain)])
    return {"status": status, "ahead_by": len(commits) if ahead is None else ahead,
            "behind_by": 0 if status == "ahead" else 1, "commits": commits}


def history_sha(n):
    """The SHA of the n-th commit `history` writes, distinct in its first 12 characters."""
    return f"{n:012x}" + "c" * 28


def merged_pr(number, base=SPRINT):
    """One entry of REST `commits/<sha>/pulls`: a PR merged into `base`."""
    return {"number": number, "merged_at": "2026-10-24T10:00:00Z", "base": {"ref": base}}


def history(*events):
    """The commits on the base since MERGE_BASE, oldest first, and the PRs GitHub links to them.

    Each event lands on the base in order: ("merge", pr, commits) is a merge commit whose second
    parent carries the PR's commits, ("squash", pr) one commit, ("rebase", pr, commits) that many
    commits on the first-parent line, and ("direct",) a commit that belongs to no PR.
    """
    commits, pulls, tip = [], {}, MERGE_BASE

    def add(parents, message, pr=None):
        sha = history_sha(len(commits) + 1)
        commits.append({"sha": sha, "parents": [{"sha": parent} for parent in parents],
                        "commit": {"message": message}})
        if pr is not None:
            pulls[sha] = [merged_pr(pr)]
        return sha

    for kind, *rest in events:
        if kind == "merge":
            number, size = rest
            side = tip
            for step in range(size):
                side = add([side], f"feat(core): step {step} of #{number}")
            tip = add([tip, side], f"Merge pull request #{number} from o/ticket-{number}\n\nx")
        elif kind == "squash":
            tip = add([tip], f"feat(core): squashed (#{rest[0]})", rest[0])
        elif kind == "rebase":
            number, size = rest
            for step in range(size):
                tip = add([tip], f"feat(core): step {step}", number)
        else:
            tip = add([tip], "fix(core): a direct commit")
    return commits, pulls


def behind(pr_files, base_files, count=2, events=None, **overrides):
    """A ticket PR behind its sprint base, whose base changed `base_files`.

    By default the base gained one merged PR, #40: `count` commits in all, its merge commit
    included. `events` (see `history`) replaces it. The base's newest push gate is green and one
    merge on the base is not verified yet.
    """
    commits, pulls = history(*(events or [("merge", 40, count - 1)]))
    entries = [f if isinstance(f, dict) else {"filename": f} for f in base_files]
    data = scenario([changed(p) for p in pr_files], pr=overrides.pop("pr", {}),
                    compare={"behind_by": len(commits),
                             "merge_base_commit": {"sha": MERGE_BASE}},
                    push_runs=[push_run("success")],
                    compares={MERGE_BASE: {"files": entries, "ahead_by": len(commits),
                                           "commits": commits},
                              VERIFIED: tip_compare(1)},
                    commit_pulls=pulls)
    data.update(overrides)
    return data


class ReviewerDefinitionRuntimesTest(unittest.TestCase):
    """#1765 AC1 and AC3: the role definition subtests of the table format test read the Claude
    Code Reviewer file always and the Grok one only for a listed runtime (runtime_table.py), so
    the shipped suite passes in a project that installed the template without Grok Build."""

    TEST = "test_the_table_format_has_one_home_that_the_helper_reads"
    GROK = REPO_ROOT / ".grok" / "agents"
    REASON = "grok is not listed in .agents/config.json → runtimes"

    def run_without_grok_agents(self, config):
        """The table format test's result with `config` as the project's config and no
        `.grok/agents/` (each read of a file there raises), and the files it read."""
        real_read, read = Path.read_text, []

        def read_text(path, *args, **kwargs):
            if path.parent == self.GROK:
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(path))
            read.append(path)
            return real_read(path, *args, **kwargs)

        result = unittest.TestResult()
        with mock.patch.object(runtime_table, "project_config", return_value=config), \
                mock.patch.object(Path, "read_text", read_text):
            AgentMergeTest(self.TEST).run(result)
        return result, read

    def test_an_unlisted_grok_skips_its_reviewer_file_and_names_the_reason(self):
        # AC1: the Claude Code file is still read; the Grok one is skipped, naming why.
        result, read = self.run_without_grok_agents({"runtimes": ["claude", "antigravity"]})
        self.assertEqual(result.errors + result.failures, [])
        self.assertEqual([reason for _, reason in result.skipped], [self.REASON])
        self.assertIn(REPO_ROOT / ".claude" / "agents" / "reviewer.md", read)

    def test_a_listed_grok_without_its_reviewer_file_still_fails_naming_it(self):
        # AC3: an absent `runtimes`, or one listing grok, keeps the Grok file required.
        for config in ({}, {"runtimes": ["claude", "grok"]}):
            with self.subTest(config=config):
                result, _ = self.run_without_grok_agents(config)
                self.assertEqual(result.skipped, [])
                self.assertEqual(len(result.errors), 1, result.errors)
                self.assertIn(str(self.GROK / "reviewer.md"), result.errors[0][1])


def handler_lines(edited=()):
    """The 300-line block a ticket moves (#1330); the lines numbered in `edited` changed in it."""
    return "".join(f"def handler_{i:03d}(): return "
                   f"{'changed' if i in edited else 'computed'}_value_{i:03d}()\n"
                   for i in range(300))


# A file whose zero-context diff counts fewer changed lines than its --numstat (#1840): with
# zero context git trims the common tail first, so the `c` line kept in the old head matches
# the new head's `c`, 0 added and 7 deleted; with git's default context the tail's many `c`
# lines make it too common to match, 1 added and 8 deleted, as --numstat and the payload count.
CONTEXT_TAIL = "".join(f"c\ncommon line {i:02d}\n" for i in range(64))
CONTEXT_BEFORE = ("".join(f"old {i}\n" for i in range(3)) + "c\n"
                  + "".join(f"old {i}\n" for i in range(3, 7)) + CONTEXT_TAIL)
CONTEXT_AFTER = "c\n" + CONTEXT_TAIL


class MovedTicket:
    """A real clone whose ticket branches move a 300-line block between files (#1330).

    Each branch moves the block from src/zco/big.py to the new src/zco/moved.py and adds 10
    import lines to src/zco/main.py: `pure` moves it as it is, `edited` changes 50 of its lines
    on the way, `context` moves it as it is and also changes src/zco/context.py from
    CONTEXT_BEFORE to CONTEXT_AFTER (#1840). All are pushed to a bare `origin`. `heads` maps each
    to its head sha and its changed files as the REST API lists them (path, additions,
    deletions).
    """
    BRANCHES = {"pure": TICKET, "edited": "feat/ticket-1.3-move-edited",
                "context": "feat/ticket-1.4-move-context"}

    def __init__(self, root):
        root = Path(root)
        self.work = root / "work"
        bare_push_target(root / "origin.git", env={**os.environ, **GIT_ENV})
        self.work.mkdir()
        self.git("init", "-q", "-b", SPRINT)
        self.git("remote", "add", "origin", str(root / "origin.git"))
        copy_helper(self.work)
        self.commit("chore: start", {"src/zco/big.py": "BIG = 'module'\n" + handler_lines(),
                                     "src/zco/main.py": "import os\n",
                                     "src/zco/context.py": CONTEXT_BEFORE,
                                     CLEAN_CONFIG[0]: CLEAN_CONFIG[1]})
        self.git("push", "-q", "origin", SPRINT)
        imports = "".join(f"from zco.moved import handler_{i:03d}\n" for i in range(10))
        self.heads = {}
        for name, edited, extra in (("pure", (), {}), ("edited", range(125, 175), {}),
                                    ("context", (), {"src/zco/context.py": CONTEXT_AFTER})):
            self.git("switch", "-q", "-c", self.BRANCHES[name], SPRINT)
            sha = self.commit("refactor(zco): move the handlers",
                              {"src/zco/big.py": "BIG = 'module'\n",
                               "src/zco/moved.py": handler_lines(edited),
                               "src/zco/main.py": "import os\n" + imports, **extra})
            self.git("push", "-q", "origin", self.BRANCHES[name])
            numstat = self.git("diff", "--numstat", SPRINT, sha).splitlines()
            files = [(path, int(added), int(deleted))
                     for added, deleted, path in (line.split("\t") for line in numstat)]
            self.heads[name] = {"sha": sha, "files": files}
        # The clone ends on the sprint branch at origin's tip, a main checkout gate `integrity`
        # passes (#1720).
        self.git("switch", "-q", SPRINT)
        (root / "heads.json").write_text(json.dumps(self.heads))

    @classmethod
    def copied_to(cls, root):
        """The ticket in `root`, a copy of one built elsewhere; it fetches the copied origin."""
        ticket = cls.__new__(cls)
        root = Path(root)
        ticket.work = root / "work"
        ticket.git("remote", "set-url", "origin", str(root / "origin.git"))
        ticket.heads = json.loads((root / "heads.json").read_text())
        return ticket

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.work, capture_output=True, text=True,
                              env={**os.environ, **GIT_ENV}, check=True,
                              timeout=30).stdout.strip()

    def commit(self, message, files):
        for name, text in files.items():
            (self.work / name).parent.mkdir(parents=True, exist_ok=True)
            (self.work / name).write_text(text)
            self.git("add", name)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")


class MovedLinesSizeTest(unittest.TestCase):
    """Gate `size` counts a moved line once, read from git's move detection (#1330).

    Real repositories, as the approvals across rebases; the fake-gh runner of AgentMergeTest,
    without running that class's tests again.
    """
    run_helper = AgentMergeTest.run_helper

    def ticket(self):
        # Built once per class and copied for each test.
        return MovedTicket.copied_to(copy_of_fixture(self, MovedTicket))

    def run_moved(self, variant="pure", config=None, ticket=None, head=None, files=None):
        """A dry run on the ticket's `variant` head (or `head`), from the ticket's clone; `files`
        replaces the changed files the PR payload lists."""
        ticket = ticket or self.ticket()
        head = head or ticket.heads[variant]["sha"]
        files = [changed(*entry) for entry in files or ticket.heads[variant]["files"]]
        data = scenario(files, pr={"headRefOid": head, "comments": [approve(head=head)],
                                   "headRefName": MovedTicket.BRANCHES[variant]})
        records = [{"verdict": "APPROVE", "head": head, "agent_type": "reviewer"}]
        result, _ = self.run_helper(data, {**CONFIG, **(config or {})}, "--dry-run",
                                    records=records, cwd=ticket.work)
        return result

    def test_a_moved_block_counts_once_by_default(self):
        # AC1: 300 moved lines and 10 import lines are 310 code lines, under the cap of 400.
        result = self.run_moved()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    size: 310 code lines (300 moved, counted once, 10 other; cap 400)",
                      result.stdout)

    def test_twice_keeps_the_count_of_additions_plus_deletions(self):
        # AC1 and AC3: with twice the same PR counts 610, today's count, and is refused.
        result = self.run_moved(config={"pr_size_moves": "twice"})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED size: 610 code lines changed; max_pr_lines is 400 (0 lines in "
                      "pr_size_exclude paths not counted)", result.stdout)
        [refusal] = [line for line in result.stdout.splitlines() if line.startswith("REFUSED")]
        self.assertNotIn("moved", refusal)
        self.assertEqual(self.run_moved().returncode, 0)

    def test_lines_edited_inside_a_moved_block_count_on_both_sides(self):
        # AC2: 50 of the 300 moved lines were edited: 250 count once, 50 + 50 and the 10
        # imports count as changed code.
        result = self.run_moved("edited")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    size: 360 code lines (250 moved, counted once, 110 other; "
                      "cap 400)", result.stdout)
        refused = self.run_moved("edited", config={"max_pr_lines": 359})
        self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
        self.assertIn("REFUSED size: 360 code lines changed (250 moved, counted once, 110 "
                      "other); max_pr_lines is 359", refused.stdout)

    def test_free_counts_no_moved_line(self):
        result = self.run_moved(config={"pr_size_moves": "free", "max_pr_lines": 20})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    size: 10 code lines (300 moved, not counted; cap 20)",
                      result.stdout)

    def test_the_count_does_not_depend_on_the_clone_color_settings(self):
        ticket = self.ticket()
        for key, value in (("diff.colorMoved", "zebra"), ("diff.colorMovedWS", "ignore-all-space"),
                           ("color.diff.newMoved", "green"), ("color.diff.oldMoved", "red"),
                           ("color.diff.new", "cyan"), ("color.ui", "never")):
            ticket.git("config", key, value)
        result = self.run_moved(ticket=ticket)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("310 code lines (300 moved, counted once, 10 other; cap 400)",
                      result.stdout)

    def test_an_invalid_move_setting_refuses_every_merge(self):
        # AC4: the value is named, on a ticket PR under the cap and on a sprint PR without one.
        cases = ((scenario(), CONFIG), (scenario(pr=SPRINT_INTO_PROTO), PROTOTYPE))
        for value in ("once ", "Twice", "", 2, ["once"]):
            for data, config in cases:
                with self.subTest(value=value, route=data["pr"]["baseRefName"]):
                    result, calls = self.run_helper(data, {**config, "pr_size_moves": value})
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn("REFUSED size: pr_size_moves must be once, free, or twice in "
                                  f".agents/config.json, not {value!r}", result.stdout)
                    self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_git_error_while_counting_moves_refuses_naming_it(self):
        # AC5: a head git cannot read is never counted as moved, and the refusal names the cause.
        result = self.run_moved(head="f" * 40)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED size: 610 code lines changed; max_pr_lines is 400 (0 lines in "
                      "pr_size_exclude paths not counted); moved lines could not be counted: "
                      "git merge-base", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_a_parse_that_disagrees_with_numstat_refuses(self):
        # AC5: the colored diff and --numstat must agree, or the count is in doubt.
        module = load_helper()
        diff = b"\x1b[36m+def handler(): return computed_value()\x1b[m\n"
        self.assertEqual(module.moved_counts(diff, b"1\t0\tsrc/a.py\n"), (1, 0, 0))
        with self.assertRaisesRegex(module.GitError, "1 added and 0 deleted.*2 added and 0"):
            module.moved_counts(diff, b"2\t0\tsrc/a.py\n")

    def test_both_diffs_run_with_the_context_of_numstat(self):
        # #1840 AC1: the colored diff and --numstat run with one context and inter-hunk context,
        # git's default of 3 lines, the context whose totals the PR payload counts.
        module = load_helper()
        calls = []

        def move_git(step, args, cwd=None):
            calls.append((step, args))
            return {"rev-parse": b"/top\n", "merge-base": b"b" * 40 + b"\n"}.get(step, b"")

        context = ("diff.context=", "diff.interHunkContext=")
        options = ("-U", "--unified", "--inter-hunk-context", "-W", "--function-context")
        pr = {"headRefOid": "a" * 40, "baseRefName": SPRINT}
        with mock.patch.object(module, "move_git", move_git), \
                mock.patch.object(module, "fetch_pr_branches", lambda *args, **kwargs: None):
            self.assertEqual(module.count_moves(pr, {"src/a.py"}, (0, 0)), (0, 0, 0))
        read = {}
        for step, args in calls:
            if step.startswith("diff"):
                read[step] = sorted([value for flag, value in zip(args, args[1:])
                                     if flag == "-c" and value.startswith(context)]
                                    + [arg for arg in args if arg.startswith(options)])
        self.assertEqual(sorted(read), ["diff", "diff --numstat"])
        self.assertEqual(read["diff"], read["diff --numstat"])
        self.assertEqual(read["diff"], ["diff.context=3", "diff.interHunkContext=0"])

    def test_a_diff_that_zero_context_counts_lower_still_counts_moves(self):
        # #1840 AC2: src/zco/context.py reads 0 added and 7 deleted lines with zero context and 1
        # and 8 with --numstat; the 300 moved lines still count once: 311 added and 308 deleted
        # are 619 code lines, 300 moved and 19 other, under the cap of 400.
        result = self.run_moved("context")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    size: 319 code lines (300 moved, counted once, 19 other; cap 400)",
                      result.stdout)
        self.assertNotIn("the moved-line diff reads", result.stdout)

    def test_context_lines_count_as_no_change(self):
        # #1840 AC3: a context line, plain or in a color the clone sets, is no added, deleted
        # or moved line.
        module = load_helper()
        diff = (b"\x1b[1;34m@@ -1,3 +1,3 @@\x1b[m\n context line\n\x1b[31m context line\x1b[m\n"
                b"\x1b[31m-old line\x1b[m\n\x1b[32m+new line\x1b[m\n \x1b[36m+context\n")
        self.assertEqual(module.moved_counts(diff, b"1\t1\tsrc/a.py\n"), (0, 0, 2))

    def test_a_file_local_attributes_hide_from_git_still_counts(self):
        # AC5, and #1840 AC4: src/zco/main.py marked -diff in the clone's .git/info/attributes reads as binary
        # to git, so its 10 changed lines vanish from git's diff; the payload still counts them,
        # and the count in doubt is refused, not lowered to 300 under a cap of 305.
        ticket = self.ticket()
        (ticket.work / ".git" / "info").mkdir(parents=True, exist_ok=True)
        (ticket.work / ".git" / "info" / "attributes").write_text("src/zco/main.py -diff\n")
        result = self.run_moved(ticket=ticket, config={"max_pr_lines": 305})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED size: 610 code lines changed; max_pr_lines is 305", result.stdout)
        self.assertIn("moved lines could not be counted: git diff reads 300 added and 300 "
                      "deleted lines in the counted paths, but the PR counts 310 added and 300 "
                      "deleted; git reads 1 of them as binary", result.stdout)

    def test_git_totals_that_differ_from_the_payload_refuse_naming_both(self):
        # AC5: git's diff of the counted paths must count what the PR payload counts.
        ticket = self.ticket()
        files = [(path, added + (10 if path == "src/zco/main.py" else 0), deleted)
                 for path, added, deleted in ticket.heads["pure"]["files"]]
        result = self.run_moved(ticket=ticket, files=files)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("REFUSED size: 620 code lines changed; max_pr_lines is 400", result.stdout)
        self.assertIn("moved lines could not be counted: git diff reads 310 added and 300 "
                      "deleted lines in the counted paths, but the PR counts 320 added and 300 "
                      "deleted", result.stdout)
        self.assertNotIn("binary", result.stdout)


class GrokLaunchedVerdictTest(unittest.TestCase):
    """A verdict the Grok adapter records for a launched Reviewer satisfies the review gate.

    End to end (#748, #896, #1385; template ADR 0063): the real adapter_grok.py hook judges the
    Reviewer's `gh pr comment` and writes the verdict record, and the merge helper reads that
    record as written, so a drift between the two formats fails here.
    """
    run_helper = AgentMergeTest.run_helper
    assert_refused = AgentMergeTest.assert_refused
    LAUNCH_ID = "cd" * 8

    def grok_records(self, head, role="reviewer", launched=True):
        """Post an APPROVE on `head` from a Grok session; return the adapter's answer (None for
        an allow, which writes nothing) and the verdict records it wrote. `launched` binds the
        session through a launch record of `role`, as `scripts/agent_launch.py start` does;
        unlaunched is the Lead's own session."""
        from test_adapter_grok import grok_payload, run_adapter  # puts POLICY_DIR on sys.path
        import policy
        import role_binding
        checkout = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, checkout)
        subprocess.run(["git", "init", "-q", str(checkout)], check=True, env=GIT_ENV)
        (checkout / "verdict.md").write_text(approve(head)["body"], encoding="utf-8")
        env = {k: v for k, v in os.environ.items()
               if k not in ("AGENT_ROLE", "AGENT_LAUNCH_ID", "AGENTS_HOOK_ROOT")}
        env["AGENT_RECORDS_FILE"] = str(checkout / "agent_records.jsonl")
        if launched:
            launch = checkout / ".git" / policy.LAUNCH_RECORD
            launch.parent.mkdir(parents=True, exist_ok=True)
            launch.write_text(json.dumps({
                "id": self.LAUNCH_ID, "role": role, "pr": 12, "base": SPRINT,
                "head_at_start": head, "worktree": str(checkout), "launcher_pid": os.getpid(),
                "time": "2026-11-26T00:00:00Z"}) + "\n", encoding="utf-8")
            env.update(AGENT_ROLE=role, AGENT_LAUNCH_ID=self.LAUNCH_ID,
                       AGENTS_HOOK_ROOT=str(REPO_ROOT))
        # The launcher is this test process: alive, and an ancestor of the hook's process.
        for patch in (mock.patch.object(role_binding, "_pid_alive", return_value=True),
                      mock.patch.object(role_binding, "ancestors",
                                        return_value={os.getpid(), 42})):
            patch.start()
            self.addCleanup(patch.stop)
        result = run_adapter(grok_payload("gh pr comment 12 --body-file verdict.md",
                                          workspace=checkout, cwd=str(checkout)),
                             cwd=checkout, env=env)
        record = checkout / ".git" / policy.VERDICT_RECORD
        lines = record.read_text(encoding="utf-8").splitlines() if record.exists() else []
        answer = json.loads(result.stdout) if result.stdout.strip() else None
        return answer, [json.loads(line) for line in lines]

    def test_a_launched_reviewer_verdict_passes_the_review_gate(self):
        answer, records = self.grok_records(HEAD)
        self.assertIsNone(answer)
        self.assertEqual([(r["verdict"], r["head"], r["runtime"], r["agent_type"], r["agent_id"])
                          for r in records],
                         [("APPROVE", HEAD, "grok", "reviewer", self.LAUNCH_ID)])
        result, calls = self.run_helper(scenario(), CONFIG, "--dry-run", records=records)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("REFUSED", result.stdout)
        self.assertIn(f"approved at {HEAD[:12]}", result.stdout)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_lead_or_implementer_session_records_nothing_the_gate_accepts(self):
        for role, launched in (("lead", False), ("implementer", True)):
            with self.subTest(role=role):
                answer, records = self.grok_records(HEAD, role=role, launched=launched)
                self.assertEqual(answer["decision"], "deny")
                self.assertEqual(records, [])
                result, calls = self.run_helper(scenario(), CONFIG, "--dry-run",
                                                records=records)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED review", result.stdout)
                self.assertIn("no local record", result.stdout)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_a_launched_reviewer_verdict_on_an_older_head_is_refused(self):
        older = "0" * 40
        _, records = self.grok_records(older)
        self.assertEqual([(r["verdict"], r["head"]) for r in records], [("APPROVE", older)])
        for comment, reason in ((approve(older), "does not cover the current head"),
                                (approve(HEAD), "no local record")):
            with self.subTest(reason=reason):
                result, calls = self.run_helper(scenario(pr={"comments": [comment]}), CONFIG,
                                                "--dry-run", records=records)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("REFUSED review", result.stdout)
                self.assertIn(reason, result.stdout)
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))


class MergeWhileBehindCase(unittest.TestCase):
    """The fake-gh runner of AgentMergeTest, without running that class's tests again."""
    run_helper = AgentMergeTest.run_helper
    assert_refused = AgentMergeTest.assert_refused

    def refused(self, data, reason, config=RELAXED):
        self.assert_refused(data, reason, config)

    def merged(self, data, config=RELAXED):
        result, calls = self.run_helper(data, config)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(any(c[:2] == ["pr", "merge"] for c in calls), "not merged")
        return result.stdout, calls


class MergeWhileBehindTest(MergeWhileBehindCase):
    def test_disjoint_files_merge_without_a_rebase_and_print_the_evidence(self):
        stdout, calls = self.merged(behind(["src/a.py"], ["src/b.py"]))
        self.assertIn("PASS    current: 1 merged PR behind (cap 5): #40; 2 base commit(s), "
                      "disjoint: 1 PR path(s), 1 base path(s), no shared file", stdout)
        self.assertIn(["api", f"repos/{{owner}}/{{repo}}/compare/{MERGE_BASE}...{SPRINT}"], calls)

    def test_a_file_both_sides_change_needs_a_rebase(self):
        self.refused(behind(["src/a.py", "src/c.py"], ["src/a.py"]),
                     "REFUSED current: 2 base commits missing and both sides change src/a.py; "
                     "rebase first")

    def test_a_shared_path_changed_by_either_side_needs_a_rebase(self):
        # protected_paths emptied so that gate `protected` lets the PR's own change through.
        config = {**RELAXED, "protected_paths": []}
        for name in (".agents/config.json", "Makefile", "tools/Makefile"):
            with self.subTest(side="base", name=name):
                self.refused(behind(["src/a.py"], [name]),
                             f"{name} is a shared path (shared_paths)", config)
            with self.subTest(side="pr", name=name):
                self.refused(behind([name], ["src/b.py"]),
                             f"{name} is a shared path (shared_paths)", config)

    def test_a_project_lists_its_own_shared_paths(self):
        config = {**RELAXED, "shared_paths": ["package-lock.json", "schemas/"]}
        self.refused(behind(["src/a.py"], ["package-lock.json"]), "package-lock.json is a shared",
                     config)
        self.refused(behind(["schemas/user.json"], ["src/b.py"]), "schemas/user.json is a shared",
                     config)
        # The list replaces the default one.
        self.merged(behind(["src/a.py"], ["Makefile"]), config)
        self.merged(behind(["src/a.py"], [".agents/config.json"]),
                    {**RELAXED, "shared_paths": []})

    def test_docs_may_overlap_by_default(self):
        self.merged(behind(["docs/guide.md", "src/a.py"], ["docs/guide.md"]))

    def test_a_project_sets_the_paths_that_may_overlap(self):
        self.refused(behind(["docs/guide.md"], ["docs/guide.md"]),
                     "both sides change docs/guide.md", {**RELAXED, "merge_overlap_exempt": []})
        self.merged(behind(["fixtures/a.json"], ["fixtures/a.json"]),
                    {**RELAXED, "merge_overlap_exempt": ["fixtures/"]})

    def test_a_shared_path_is_not_exempt_from_the_rebase(self):
        self.refused(behind(["docs/Makefile"], ["docs/Makefile"]), "is a shared path")

    def test_a_rename_old_path_counts_on_both_sides(self):
        mine = behind([], [{"filename": "src/old.py"}])
        mine["files"] = [changed("src/new.py", previous="src/old.py")]
        mine["pr"]["changedFiles"] = 1
        self.refused(mine, "both sides change src/old.py")
        theirs = behind(["src/a.py"], [{"filename": "src/new.py", "previous_filename": "src/a.py"}])
        self.refused(theirs, "both sides change src/a.py")

    def test_the_cap_counts_merged_prs_not_commits(self):
        # #304: one ticket of 25 single-file commits is one merged PR, within a cap of 20.
        stdout, calls = self.merged(behind(["src/a.py"], ["src/b.py"], count=26),
                                    {**RELAXED, "max_behind_commits": 20})
        self.assertIn("PASS    current: 1 merged PR behind (cap 20): #40; 26 base commit(s), "
                      "disjoint", stdout)
        # A merge commit names its PR: no commit needs a lookup.
        self.assertFalse(any(c[0] == "api" and c[1].endswith("/pulls") for c in calls), calls)

    def test_the_same_commits_touching_a_shared_file_are_refused(self):
        self.refused(behind(["src/a.py"], ["src/a.py"], count=26),
                     "REFUSED current: 26 base commits missing and both sides change src/a.py; "
                     "rebase first", {**RELAXED, "max_behind_commits": 20})

    def test_more_merged_prs_than_the_cap_need_a_rebase(self):
        events = [("merge", 40, 1), ("merge", 41, 2), ("merge", 42, 1)]
        self.refused(behind(["src/a.py"], ["src/b.py"], events=events),
                     "REFUSED current: 3 merged PRs behind (cap 2): #40, #41, #42; rebase first",
                     {**RELAXED, "max_behind_commits": 2})
        self.merged(behind(["src/a.py"], ["src/b.py"], events=events),
                    {**RELAXED, "max_behind_commits": 3})

    def test_squash_and_rebase_merges_count_once_per_pr(self):
        events = [("squash", 50), ("rebase", 51, 4), ("squash", 52)]
        config = {**RELAXED, "max_behind_commits": 3}
        data = behind(["src/a.py"], ["src/b.py"], events=events)
        stdout, calls = self.merged(data, config)
        self.assertIn("PASS    current: 3 merged PRs behind (cap 3): #50, #51, #52; 6 base "
                      "commit(s)", stdout)
        lookups = [c[1] for c in calls if c[0] == "api" and c[1].endswith("/pulls")]
        self.assertEqual(len(lookups), 6, lookups)
        self.assertEqual(len(set(lookups)), 6, "a commit was looked up twice")
        self.refused(data, "3 merged PRs behind (cap 2)", {**RELAXED, "max_behind_commits": 2})

    def test_a_direct_commit_counts_as_one(self):
        events = [("merge", 40, 3), ("direct",), ("direct",)]
        first, second = history_sha(5), history_sha(6)
        self.refused(behind(["src/a.py"], ["src/b.py"], events=events),
                     f"3 merged PRs behind (cap 2): #40, direct {first[:12]}, direct "
                     f"{second[:12]}; rebase first", {**RELAXED, "max_behind_commits": 2})
        self.merged(behind(["src/a.py"], ["src/b.py"], events=events),
                    {**RELAXED, "max_behind_commits": 3})

    def test_merge_commits_count_by_sha_not_by_the_number_in_their_subject(self):
        # A merge subject is free text: two merges titled "Merge pull request #40" are two units.
        events = [("merge", 40, 1), ("merge", 40, 2)]
        self.refused(behind(["src/a.py"], ["src/b.py"], events=events),
                     "REFUSED current: 2 merged PRs behind (cap 1): #40, #40; rebase first",
                     {**RELAXED, "max_behind_commits": 1})
        self.merged(behind(["src/a.py"], ["src/b.py"], events=events),
                    {**RELAXED, "max_behind_commits": 2})

    def test_a_squash_commit_is_not_absorbed_by_a_merge_subject_naming_its_pr(self):
        events = [("merge", 40, 1), ("squash", 40)]
        self.refused(behind(["src/a.py"], ["src/b.py"], events=events),
                     "REFUSED current: 2 merged PRs behind (cap 1): #40, #40; rebase first",
                     {**RELAXED, "max_behind_commits": 1})
        events = [("squash", 40), ("merge", 40, 1)]
        self.refused(behind(["src/a.py"], ["src/b.py"], events=events),
                     "2 merged PRs behind (cap 1)", {**RELAXED, "max_behind_commits": 1})

    def test_only_prs_merged_into_this_base_count(self):
        # GitHub also links a commit to open PRs, and to PRs merged elsewhere, that contain it.
        data = behind(["src/a.py"], ["src/b.py"], events=[("rebase", 51, 2)])
        first = data["compares"][MERGE_BASE]["commits"][0]["sha"]
        data["commit_pulls"][first] = [{"number": 60, "merged_at": None, "base": {"ref": SPRINT}},
                                       merged_pr(61, base="dev"), merged_pr(51)]
        stdout, _ = self.merged(data, {**RELAXED, "max_behind_commits": 1})
        self.assertIn("1 merged PR behind (cap 1): #51;", stdout)

    def test_many_prs_are_counted_without_a_list(self):
        events = [("merge", 40 + i, 1) for i in range(7)]
        result, _ = self.run_helper(behind(["src/a.py"], ["src/b.py"], events=events), RELAXED)
        self.assertIn("REFUSED current: 7 merged PRs behind (cap 5); rebase first", result.stdout)

    def test_an_unreadable_or_truncated_base_history_fails_closed(self):
        for change, reason in (
                (lambda c: c.update(ahead_by=300), "could not all be read; rebase first"),
                (lambda c: c.update(ahead_by=3), "could not all be read; rebase first"),
                (lambda c: c.pop("commits"), "is missing 'commits'"),
                (lambda c: c["commits"][0].pop("parents"), "is missing 'parents'"),
                (lambda c: c["commits"].append(dict(c["commits"][0], sha="9" * 40)),
                 "no single tip")):
            with self.subTest(reason=reason):
                data = behind(["src/a.py"], ["src/b.py"], events=[("squash", 50), ("squash", 51)])
                change(data["compares"][MERGE_BASE])
                if reason == "no single tip":
                    data["compares"][MERGE_BASE]["ahead_by"] = 3
                self.refused(data, reason)
        data = behind(["src/a.py"], ["src/b.py"], events=[("squash", 50)])
        data["commit_pulls"] = {history_sha(1): None}
        self.refused(data, "REFUSED github:")
        data["commit_pulls"] = {history_sha(1): {"number": 50}}
        self.refused(data, "is not a list")

    def test_zero_or_absent_keeps_the_strict_rule_and_reads_nothing_more(self):
        for config in (CONFIG, {**CONFIG, "max_behind_commits": 0},
                       {**CONFIG, "max_behind_commits": None}):
            with self.subTest(config=config):
                data = behind(["src/a.py"], ["src/b.py"])
                self.refused(data, "REFUSED current: 2 base commits missing; rebase first", config)
                _, calls = self.run_helper(data, config)
                api = [c[1] for c in calls if c[0] == "api"]
                self.assertEqual(sum("/compare/" in url for url in api), 1, api)
                self.assertFalse(any("/actions/" in url for url in api), api)

    def test_an_invalid_limit_is_refused(self):
        for value in (-1, "5", True, 2.5):
            with self.subTest(value=value):
                self.refused(behind(["src/a.py"], ["src/b.py"]),
                             "max_behind_commits must be a non-negative integer",
                             {**RELAXED, "max_behind_commits": value})

    def test_an_invalid_limit_refuses_an_up_to_date_pr_too(self):
        # The setting is validated for every merge, not only when the PR is behind.
        for value in (-1, "5", True, 2.5):
            with self.subTest(value=value):
                self.refused(scenario(compare={"behind_by": 0}),
                             "max_behind_commits must be a non-negative integer",
                             {**RELAXED, "max_behind_commits": value})

    def test_invalid_path_lists_are_refused(self):
        for key in ("shared_paths", "merge_overlap_exempt"):
            for value in ("Makefile", [3], {"a": 1}):
                with self.subTest(key=key, value=value):
                    self.refused(behind(["src/a.py"], ["src/b.py"]),
                                 f"{key} must be a list of paths", {**RELAXED, key: value})

    def test_a_prototype_base_keeps_the_strict_rule(self):
        # No push gate watches proto/<name>, so nothing would verify an unrebased merge there.
        config = {**PROTOTYPE, "max_behind_commits": 5}
        data = behind(["src/a.py"], ["src/b.py"], pr=SPRINT_INTO_PROTO)
        self.refused(data, "REFUSED current: 2 base commits missing; rebase first", config)

    def test_an_empty_base_file_list_needs_a_rebase(self):
        self.refused(behind(["src/a.py"], []), "no changed file could be read from the base")

    def test_a_malformed_base_file_list_fails_closed(self):
        for files, reason in ((["src/b.py"], "base compare file entry is not an object"),
                              ([{"status": "modified"}], "missing 'filename'"),
                              ("src/b.py", "base compare files is not a list")):
            with self.subTest(files=files):
                data = behind(["src/a.py"], [])
                data["compares"][MERGE_BASE] = {"files": files}
                self.refused(data, reason)
        data = behind(["src/a.py"], [])
        data["compares"][MERGE_BASE] = {"status": "ahead"}
        self.refused(data, "is missing 'files'")

    def test_a_missing_merge_base_fails_closed(self):
        data = behind(["src/a.py"], ["src/b.py"])
        data["compare"] = {"behind_by": 2}
        self.refused(data, "is missing 'merge_base_commit'")

    def test_a_base_file_list_at_the_compare_cap_needs_a_rebase(self):
        # GitHub lists at most 300 files in a compare: a list that long may be cut short.
        names = [f"src/b{i}.py" for i in range(300)]
        self.refused(behind(["src/a.py"], names),
                     "300 files changed on the base may be a truncated list; rebase first")
        self.merged(behind(["src/a.py"], names[:299]))

    def test_an_unreadable_base_compare_fails_closed(self):
        data = behind(["src/a.py"], ["src/b.py"])
        data["compares"][MERGE_BASE] = None
        self.refused(data, "REFUSED github:")

    def test_a_behind_pr_still_needs_a_verdict_on_its_current_head(self):
        data = behind(["src/a.py"], ["src/b.py"])
        data["pr"]["comments"] = [approve(head="0" * 40)]
        self.refused(data, "does not cover the current head")

    def test_a_rule_without_a_ruleset_id_is_named_a_ruleset(self):
        data = scenario(rules=[{"type": "update", "ruleset_source_type": "Repository"}])
        result, _ = self.run_helper(data, CONFIG, "--dry-run")
        self.assertIn("restricts updates (a ruleset)", result.stdout)
        self.assertNotIn("None", result.stdout)


class TipGateTest(MergeWhileBehindCase):
    def test_a_green_tip_with_few_unverified_merges_passes(self):
        data = behind(["src/a.py"], ["src/b.py"])
        data["compares"][VERIFIED] = tip_compare(3, plain=4)
        stdout, calls = self.merged(data)
        self.assertIn(f"PASS    tip: the newest push gate on {SPRINT} passed at "
                      f"{VERIFIED[:12]}; 3 merge(s) since (cap 3)", stdout)
        self.assertIn(["api", f"repos/{{owner}}/{{repo}}/compare/{VERIFIED}...{SPRINT}"], calls)

    def test_the_query_asks_for_push_runs_of_the_quality_gate_on_the_base(self):
        _, calls = self.run_helper(behind(["src/a.py"], ["src/b.py"]), RELAXED)
        runs = [c[1] for c in calls if c[0] == "api" and "/actions/" in c[1]]
        self.assertEqual(runs, [f"repos/{{owner}}/{{repo}}/actions/workflows/ci.yml/runs"
                                f"?branch={SPRINT}&event=push&per_page=30"])

    def test_a_red_tip_refuses(self):
        for conclusion in ("failure", "timed_out", "startup_failure", "action_required"):
            with self.subTest(conclusion=conclusion):
                self.refused(behind(["src/a.py"], ["src/b.py"],
                                    push_runs=[push_run(conclusion)]),
                             f"REFUSED tip: the newest push gate on {SPRINT} is red "
                             f"({conclusion} at {VERIFIED[:12]})")

    def test_a_newer_green_run_clears_an_older_red_one(self):
        runs = [push_run("failure", "2026-10-19T09:00:00Z", sha="9" * 40),
                push_run("success", "2026-10-19T10:00:00Z")]
        self.merged(behind(["src/a.py"], ["src/b.py"], push_runs=runs))

    def test_cancelled_skipped_and_pending_runs_prove_nothing(self):
        for later in (push_run("cancelled", "2026-10-19T11:00:00Z", sha="8" * 40),
                      push_run("skipped", "2026-10-19T11:00:00Z", sha="8" * 40),
                      push_run(None, "2026-10-19T11:00:00Z", status="in_progress", sha="8" * 40)):
            with self.subTest(later=later):
                red = [push_run("failure", "2026-10-19T10:00:00Z"), later]
                self.refused(behind(["src/a.py"], ["src/b.py"], push_runs=red), "is red")
                green = [push_run("success", "2026-10-19T10:00:00Z"), later]
                self.merged(behind(["src/a.py"], ["src/b.py"], push_runs=green))

    def test_no_conclusive_push_gate_refuses(self):
        for runs in ([], [push_run("cancelled")]):
            with self.subTest(runs=runs):
                self.refused(behind(["src/a.py"], ["src/b.py"], push_runs=runs),
                             f"no conclusive push gate on {SPRINT} among its last 30 runs")

    def test_more_unverified_merges_than_the_limit_refuse(self):
        data = behind(["src/a.py"], ["src/b.py"])
        data["compares"][VERIFIED] = tip_compare(4)
        self.refused(data, f"4 merge(s) on {SPRINT} since its last verified push "
                           f"({VERIFIED[:12]}), more than max_unverified_merges (3)")

    def test_the_limit_comes_from_the_config(self):
        self.refused(behind(["src/a.py"], ["src/b.py"]), "more than max_unverified_merges (0)",
                     {**RELAXED, "max_unverified_merges": 0})
        data = behind(["src/a.py"], ["src/b.py"])
        data["compares"][VERIFIED] = tip_compare(6)
        self.merged(data, {**RELAXED, "max_unverified_merges": 6})

    def test_an_invalid_unverified_limit_is_refused(self):
        self.refused(behind(["src/a.py"], ["src/b.py"]),
                     "max_unverified_merges must be a non-negative integer",
                     {**RELAXED, "max_unverified_merges": "3"})

    def test_a_verified_commit_off_the_base_or_a_truncated_list_fails_closed(self):
        for compare, reason in ((tip_compare(1, status="diverged"), "is not on the base"),
                                (tip_compare(1, ahead=300), "could not all be read")):
            with self.subTest(reason=reason):
                data = behind(["src/a.py"], ["src/b.py"])
                data["compares"][VERIFIED] = compare
                self.refused(data, reason)

    def test_an_api_error_fails_closed(self):
        data = behind(["src/a.py"], ["src/b.py"])
        del data["push_runs"]
        self.refused(data, "REFUSED github:")
        data = behind(["src/a.py"], ["src/b.py"], push_runs=[{"status": "completed"}])
        self.refused(data, "workflow run entry is missing")

    def test_an_up_to_date_pr_needs_no_tip_check(self):
        # Its own checks ran on the merged result, so a fix or revert of a red tip still merges
        # (agent-delivery Section 11).
        data = scenario(push_runs=[push_run("failure")])
        result, calls = self.run_helper(data, RELAXED)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS    tip: not needed: the head contains the latest base", result.stdout)
        self.assertFalse(any(c[0] == "api" and "/actions/" in c[1] for c in calls))

    def test_the_gate_is_off_by_default_and_on_prototype_bases(self):
        for config, pr in ((CONFIG, {}),
                           ({**PROTOTYPE, "max_behind_commits": 5}, SPRINT_INTO_PROTO)):
            with self.subTest(config=config):
                data = scenario(pr=pr, push_runs=[push_run("failure")])
                result, calls = self.run_helper(data, config)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("PASS    tip: not applicable", result.stdout)
                self.assertFalse(any(c[0] == "api" and "/actions/" in c[1] for c in calls))


class NextActionTest(MergeWhileBehindCase):
    """A dry run that refuses names the next action on one line (#700)."""
    config_change = AgentMergeTest.config_change

    def next_line(self, data, config=RELAXED, *extra, records=RECORDED):
        result, calls = self.run_helper(data, config, "--dry-run", *extra, records=records)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))
        lines = [line for line in result.stdout.splitlines() if line.startswith("next: ")]
        self.assertEqual(len(lines), 1, result.stdout)
        self.assertEqual(result.stdout.splitlines()[-1], lines[0], "next: is the last line")
        return lines[0]

    def test_gate_current_says_rebase(self):
        self.assertEqual(self.next_line(behind(["src/a.py"], ["src/a.py"])), "next: rebase")

    def test_without_merges_while_behind_any_behind_head_says_rebase(self):
        # max_behind_commits 0 (the default, and this repository's value): text as before.
        result, _ = self.run_helper(behind(["src/a.py"], ["src/b.py"]), CONFIG, "--dry-run")
        self.assertIn("REFUSED current: 2 base commits missing; rebase first", result.stdout)
        self.assertEqual(self.next_line(behind(["src/a.py"], ["src/b.py"]), CONFIG),
                         "next: rebase")

    def test_gate_tip_says_wait_for_the_sprint_tip(self):
        data = behind(["src/a.py"], ["src/b.py"], push_runs=[push_run("failure")])
        self.assertEqual(self.next_line(data), "next: wait for the sprint tip")

    def test_gate_review_names_the_head_to_review(self):
        data = behind(["src/a.py"], ["src/b.py"])
        data["pr"]["comments"] = [approve(head="0" * 40)]
        self.assertEqual(self.next_line(data), f"next: review {HEAD}")
        self.assertEqual(self.next_line(scenario(pr={"comments": []}), CONFIG),
                         f"next: review {HEAD}")

    def test_a_changes_verdict_says_fix_round(self):
        verdict = {"body": f"1. Fix it.\n\nREVIEW-VERDICT: CHANGES\nREVIEWED-HEAD: {HEAD}",
                   "createdAt": "2026-09-28T12:00:00Z"}
        data = scenario(pr={"comments": [verdict]})
        self.assertEqual(self.next_line(data, CONFIG), "next: fix round")

    def test_gate_checks_says_fix_ci_or_wait_for_ci(self):
        failed = [{"name": "CI", "status": "completed", "conclusion": "failure"}]
        self.assertEqual(self.next_line(scenario(checks=failed), CONFIG), "next: fix CI")
        pending = [{"name": "CI", "status": "in_progress", "conclusion": None}]
        self.assertEqual(self.next_line(scenario(checks=pending), CONFIG), "next: wait for CI")

    def test_a_maintainer_route_says_so(self):
        self.assertEqual(self.next_line(scenario(), {**CONFIG, "delivery_mode": "supervised"}),
                         "next: the maintainer merges")

    def test_a_tip_refusal_reason_agrees_with_its_next_line(self):
        data = behind(["src/a.py"], ["src/b.py"], push_runs=[])
        result, _ = self.run_helper(data, RELAXED, "--dry-run")
        self.assertIn("among its last 30 runs; wait for the sprint tip, or rebase", result.stdout)
        self.assertNotIn("rebase first", result.stdout)
        self.assertEqual(self.next_line(data), "next: wait for the sprint tip")

    def test_a_config_change_behind_its_base_says_rebase(self):
        # The protected gate's own `rebase` reaches the output through check_protected.
        data = self.config_change({"git_scopes": ["core", "network"]})
        data["compare"]["behind_by"] = 2
        config = {**CONFIG, "max_behind_commits": 5, "shared_paths": []}
        self.assertEqual(self.next_line(data, config), "next: rebase")

    def test_a_closed_or_draft_pr_names_the_real_action(self):
        for pr, action in (({"state": "CLOSED"}, "the maintainer decides"),
                           ({"state": "MERGED"}, "nothing: the PR is already merged"),
                           ({"isDraft": True}, "mark the PR ready")):
            with self.subTest(pr=pr):
                self.assertEqual(self.next_line(scenario(pr=pr), CONFIG), f"next: {action}")

    def test_the_other_gates_print_their_mapped_action(self):
        trailer = [{"messageHeadline": "feat: x",
                    "messageBody": "Co-Authored-By: Claude <noreply@anthropic.com>"}]
        long_subject = [{"messageHeadline": "feat(discovery): " + "x" * 60, "messageBody": ""}]
        for data, action in (
                (scenario(paused=[{"number": 5}]), "wait until no issue is labelled agents-paused"),
                (scenario([changed("src/zco/discovery.py", 401)]), "split the PR"),
                (scenario(pr={"commits": trailer}), "rewrite the commits"),
                (scenario(pr={"commits": long_subject}), "reword the commit subjects"),
                (scenario(files=[changed(".agents/policy/policy.py")]), "the maintainer merges")):
            with self.subTest(action=action):
                self.assertEqual(self.next_line(data, CONFIG), f"next: {action}")

    def test_every_gate_has_a_next_action(self):
        helper = load_helper()
        gates = set(re.findall(r'Refused\("(\w+)"', HELPER.read_text(encoding="utf-8")))
        self.assertLessEqual(gates - {"merge"}, set(helper.NEXT_ACTIONS))

    def test_a_merge_run_and_a_passing_dry_run_print_no_next_line(self):
        result, _ = self.run_helper(behind(["src/a.py"], ["src/a.py"]), RELAXED)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("next: ", result.stdout)
        result, _ = self.run_helper(scenario(), CONFIG, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("next: ", result.stdout)


# ---- A passed merge check stands for the rebase (gate `current`), #1244 ---------------------

TESTED = "d" * 40  # the base tip a merge check tested
MERGED = "7" * 40  # the merge commit it tested
WORKFLOW_COMMIT = "6" * 40  # the default branch commit whose ci.yml the run ran
CHECK_RUN = 501
THREE_PRS = [("merge", 40, 1), ("merge", 41, 2), ("merge", 42, 1)]
OVER_CAP = {**RELAXED, "max_behind_commits": 2}
VERIFY_NEXT = "next: python3 scripts/verify_merge.py 12"


def merge_note(pr=12, merge=MERGED, head=HEAD, base=TESTED, level="notice"):
    """The notice ci.yml's step "Record the merge under test" writes on the gate job (#1621)."""
    return {"path": ".github", "annotation_level": level,
            "message": f"Merge check of PR #{pr}: merge {merge} of head {head} into base {base}."}


def dispatch_run(run_id=CHECK_RUN, conclusion="success", status="completed",
                 when="2026-12-22T10:00:00Z", workflow=TESTED,
                 title=f"Merge check of PR #12 at {MERGED}"):
    """One workflow_dispatch run of ci.yml, as `actions/workflows/ci.yml/runs` lists it; its
    `display_title` is the run name ci.yml sets from the inputs at dispatch."""
    return {"id": run_id, "event": "workflow_dispatch", "path": ".github/workflows/ci.yml",
            "head_branch": "main", "head_sha": workflow, "status": status,
            "conclusion": conclusion, "created_at": when, "display_title": title}


def since_tested(merges):
    """`compare/<tested>...<base>`: the base gained `merges` merged PRs since the tested tip."""
    if not merges:
        return {"status": "identical", "ahead_by": 0, "behind_by": 0, "commits": []}
    commits, _ = history(*[("merge", 60 + i, 1) for i in range(merges)])
    return {"status": "ahead", "ahead_by": len(commits), "behind_by": 0, "commits": commits}


def checked(pr_files=("src/a.py",), runs=None, notes=None, merges=0, **overrides):
    """A ticket PR three merged PRs behind its base (over a cap of 2), in files disjoint from
    the base's, with merge checks: by default one passed run whose gate job records the PR's
    head merged with TESTED, `merges` merged PRs before the base's tip."""
    data = behind(list(pr_files), ["src/b.py"], events=THREE_PRS, **overrides)
    runs = [dispatch_run()] if runs is None else runs
    data["dispatch_runs"] = runs
    data["annotations"] = ({str(run["id"]): [merge_note()] for run in runs}
                           if notes is None else notes)
    data["merge_parents"] = {MERGED: [TESTED, HEAD]}
    data["compares"][TESTED] = since_tested(merges)
    return data


def gate_trees(github="1" * 40, config=None):
    """Trees and blobs of TESTED and WORKFLOW_COMMIT: the same .github tree and config unless
    `github` or `config` (the workflow commit's config) differ."""
    tested_config = {"test_command": "make test", "git_scopes": ["core"]}
    trees, blobs = {}, {}
    for commit, github_sha, value in ((TESTED, "1" * 40, tested_config),
                                      (WORKFLOW_COMMIT, github, config or tested_config)):
        agents, blob = f"a{commit[:39]}", f"b{commit[:39]}"
        trees[commit] = [{"path": ".github", "type": "tree", "mode": "040000", "sha": github_sha},
                         {"path": ".agents", "type": "tree", "mode": "040000", "sha": agents}]
        trees[agents] = [{"path": "config.json", "type": "blob", "mode": "100644", "sha": blob}]
        blobs[blob] = json.dumps(value)
    return {"trees": trees, "blobs": blobs}


class MergeCheckTest(MergeWhileBehindCase):
    """Gate `current` accepts a passed merge check of scripts/verify_merge.py (#1244)."""
    next_line = NextActionTest.next_line

    # AC1: a PR refused only for the count names the merge check, not a rebase.
    def test_a_pr_refused_only_for_the_count_names_the_merge_check(self):
        data = checked(runs=[])
        self.refused(data, "REFUSED current: 3 merged PRs behind (cap 2): #40, #41, #42; rebase "
                           "first, or run the merge check", OVER_CAP)
        self.assertEqual(self.next_line(data, OVER_CAP), VERIFY_NEXT)

    def test_an_overlap_still_says_rebase(self):
        data = behind(["src/a.py"], ["src/a.py"], events=THREE_PRS)
        self.assertEqual(self.next_line(data, OVER_CAP), "next: rebase")

    def test_a_pr_a_merge_check_cannot_test_says_rebase_and_reads_no_run(self):
        # A dispatched run runs the default branch's ci.yml, and reads the gate commands from
        # .agents/config.json: a PR changing either cannot be tested by it (#1621).
        config = {**OVER_CAP, "protected_paths": [], "shared_paths": []}
        for path in (".github/workflows/ci.yml", ".agents/config.json"):
            with self.subTest(path=path):
                data = checked(pr_files=("src/a.py", path))
                result, calls = self.run_helper(data, config, "--dry-run")
                self.assertIn(f"{path} cannot be tested by a merge check", result.stdout)
                self.assertEqual(result.stdout.splitlines()[-1], "next: rebase")
                self.assertFalse(any(c[0] == "api" and "workflow_dispatch" in c[-1]
                                     for c in calls), calls)

    # AC2: a passed run of the current head with the base tip, or a base within the cap.
    def test_a_passed_check_of_the_head_with_the_base_tip_passes(self):
        stdout, calls = self.merged(checked(), OVER_CAP)
        self.assertIn(f"PASS    current: 3 merged PRs behind (cap 2): #40, #41, #42, but merge "
                      f"check run {CHECK_RUN} passed on {HEAD[:12]} merged with {TESTED[:12]}, "
                      f"0 merged PRs behind {SPRINT} (cap 2)", stdout)
        self.assertIn(["api", "repos/{owner}/{repo}/actions/workflows/ci.yml/runs"
                              "?event=workflow_dispatch&per_page=20"], calls)
        self.assertIn(["api", f"repos/{{owner}}/{{repo}}/git/commits/{MERGED}"], calls)

    def test_a_tested_base_within_the_cap_passes_and_one_beyond_it_refuses(self):
        stdout, _ = self.merged(checked(merges=2), OVER_CAP)
        self.assertIn(f"2 merged PRs behind {SPRINT} (cap 2)", stdout)
        data = checked(merges=3)
        self.refused(data, f"merge check run {CHECK_RUN} tested a base 3 merged PRs behind "
                           f"(cap 2): #60, #61, #62", OVER_CAP)
        self.assertEqual(self.next_line(data, OVER_CAP), VERIFY_NEXT)

    def test_a_run_of_another_default_commit_with_the_same_gate_passes(self):
        # The default branch is dispatched by name: the run's own commit is compared.
        data = checked(runs=[dispatch_run(workflow=WORKFLOW_COMMIT)])
        data.update(gate_trees(config={"test_command": "make test", "git_scopes": ["api"]}))
        self.merged(data, OVER_CAP)

    def test_the_newest_record_of_the_head_decides(self):
        older = dispatch_run(run_id=500, when="2026-12-22T09:00:00Z")
        pending = dispatch_run(run_id=502, status="in_progress", conclusion=None,
                               when="2026-12-22T11:00:00Z")
        # Cancelled while queued, before it recorded anything.
        cancelled = dispatch_run(run_id=503, conclusion="cancelled", when="2026-12-22T12:00:00Z")
        other = dispatch_run(run_id=504, conclusion="failure", when="2026-12-22T13:00:00Z",
                             title=f"Merge check of PR #99 at {MERGED}")
        data = checked(runs=[cancelled, older, other, pending],
                       notes={"500": [merge_note()], "502": [merge_note()],
                              "503": [], "504": [merge_note(pr=99)]})
        stdout, _ = self.merged(data, OVER_CAP)
        self.assertIn("merge check run 500 passed", stdout)

    def test_a_newer_run_cut_short_after_its_record_refuses_over_an_older_pass(self):
        # A run cancelled or timed out after it recorded the head's merge never finished its
        # test: an older pass of that head does not decide over it; a new check may.
        older = dispatch_run(run_id=500, when="2026-12-22T09:00:00Z")
        for conclusion in ("cancelled", "timed_out"):
            with self.subTest(conclusion=conclusion):
                data = checked(runs=[older, dispatch_run(conclusion=conclusion)])
                self.refused(data, f"the newest merge check of {HEAD[:12]}, run {CHECK_RUN}, "
                                   f"concluded {conclusion}", OVER_CAP)
                self.assertEqual(self.next_line(data, OVER_CAP), VERIFY_NEXT)

    # The run name, set from the inputs at dispatch, binds a run to its PR and merge (#1244):
    # checked-out code could write a record naming another PR, never the name.
    def test_a_record_in_a_run_named_for_another_pr_is_not_read(self):
        for title in (f"Merge check of PR #99 at {MERGED}", f"Merge check of PR #120 at {MERGED}",
                      "Quality Gate & CI/CD Pipeline", "Merge check of PR #12 at ", None):
            with self.subTest(title=title):
                data = checked(runs=[dispatch_run(title=title)])
                result, calls = self.run_helper(data, OVER_CAP, "--dry-run")
                self.assertIn("rebase first, or run the merge check: no merge check of "
                              f"{HEAD[:12]}", result.stdout)
                self.assertFalse(any(f"/runs/{CHECK_RUN}/jobs" in c[-1] for c in calls), calls)

    def test_a_record_of_another_merge_than_the_run_name_refuses(self):
        data = checked(runs=[dispatch_run(title=f"Merge check of PR #12 at {'8' * 40}")])
        self.refused(data, f"run {CHECK_RUN} records the merge {MERGED[:12]}, but its name, set "
                           f"at dispatch, names {'8' * 40}; rebase first", OVER_CAP)

    def test_the_run_name_is_the_one_ci_yml_sets(self):
        workflow = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        if not workflow.exists():
            self.skipTest("project has no .github/workflows/ci.yml")
        name = load_helper().MERGE_CHECK_NAME
        self.assertIn(f"\nrun-name: \"${{{{ inputs.pr && format('{name}', inputs.pr, "
                      "inputs.merge_sha) || '' }}\"\n", workflow.read_text())

    # AC3: no run, a failed run, a stale base, a moved head, an untestable PR: refused.
    def test_no_merge_check_refuses(self):
        for notes in ({}, {str(CHECK_RUN): [merge_note(pr=99)]},
                      {str(CHECK_RUN): [merge_note(head="0" * 40)]}):
            with self.subTest(notes=notes):
                self.refused(checked(notes=notes), "rebase first, or run the merge check",
                             OVER_CAP)

    def test_a_failed_check_refuses_even_after_an_older_pass(self):
        older = dispatch_run(run_id=500, when="2026-12-22T09:00:00Z")
        failed = dispatch_run(conclusion="failure")
        data = checked(runs=[older, failed])
        self.refused(data, f"the newest merge check of {HEAD[:12]}, run {CHECK_RUN}, concluded "
                           "failure; rebase first", OVER_CAP)
        self.assertEqual(self.next_line(data, OVER_CAP), "next: rebase")

    def test_a_doubtful_record_refuses(self):
        for notes in ([merge_note(), merge_note()], [merge_note(level="warning")],
                      [merge_note(), {"annotation_level": "notice",
                                      "message": "Merge check of PR #12: forged"}]):
            with self.subTest(notes=notes):
                self.refused(checked(notes={str(CHECK_RUN): notes}),
                             f"run {CHECK_RUN} does not record one merge check of PR #12",
                             OVER_CAP)

    def test_a_merge_commit_with_other_parents_refuses(self):
        data = checked()
        data["merge_parents"] = {MERGED: [TESTED, "0" * 40]}
        self.refused(data, f"the merge {MERGED[:12]} that run {CHECK_RUN} records is not "
                           f"{HEAD[:12]} merged into {TESTED[:12]}", OVER_CAP)

    def test_a_run_of_another_gate_refuses(self):
        for trees, differs in ((gate_trees(github="2" * 40), ".github/"),
                               (gate_trees(config={"test_command": "true"}), "test_command")):
            with self.subTest(differs=differs):
                data = checked(runs=[dispatch_run(workflow=WORKFLOW_COMMIT)])
                data.update(trees)
                self.refused(data, f"run {CHECK_RUN} ran the gate of {WORKFLOW_COMMIT[:12]}, "
                                   f"which differs from the tested base in {differs}", OVER_CAP)
        # A GitHub read that fails is gate `github`, as everywhere else.
        data = checked(runs=[dispatch_run(workflow=WORKFLOW_COMMIT)])
        self.refused(data, "REFUSED github:", OVER_CAP)

    def test_a_tested_base_off_the_base_refuses(self):
        data = checked()
        data["compares"][TESTED] = {"status": "diverged", "ahead_by": 1, "behind_by": 1,
                                    "commits": []}
        self.refused(data, f"the base {TESTED[:12]} that run {CHECK_RUN} tested is not on "
                           f"{SPRINT} (diverged)", OVER_CAP)

    def test_an_unreadable_check_fails_closed(self):
        for change in (lambda d: d.update(dispatch_runs=None),
                       lambda d: d.update(run_jobs={str(CHECK_RUN): None}),
                       lambda d: d.update(annotations={str(CHECK_RUN): None}),
                       lambda d: d.update(merge_parents={})):
            data = checked()
            change(data)
            self.refused(data, "REFUSED github:", OVER_CAP)

    def test_gate_keys_match_verify_merge(self):
        verify = load_module(REPO_ROOT / "scripts" / "verify_merge.py", "verify_merge_1244")
        self.assertEqual(load_helper().GATE_KEYS, verify.GATE_KEYS)

    def test_gh_runs_through_the_shared_helper(self):
        helper = load_helper()
        self.assertEqual(type(helper.SESSION).__name__, "Gh")
        self.assertEqual(type(helper.SESSION).__module__, "lib.commands")


class ShippedRelaxationDefaultsTest(unittest.TestCase):
    """The template ships the relaxation off; a project may tune it (#222).

    These tests ship to every project, where REPO_ROOT is the project, so they check the defaults
    `scripts/install.sh` writes and, only in the template repository, the template's own config.
    """

    def test_the_installer_writes_the_relaxation_off(self):
        self.assertEqual(installer_relaxation_defaults(REPO_ROOT / "scripts" / "install.sh"),
                         RELAXATION_OFF)

    def test_the_template_config_ships_the_relaxation_off(self):
        config = template_config(REPO_ROOT)
        if config is None:
            self.skipTest("installed project: its .agents/config.json holds its own values")
        self.assertEqual({key: config[key] for key in RELAXATION_OFF}, RELAXATION_OFF)

    def test_a_project_may_tune_the_relaxation(self):
        tuned = {"project_name": "utils", "max_behind_commits": 2, "max_unverified_merges": 5,
                 "shared_paths": [".agents/config.json", "Makefile", "pyproject.toml"],
                 "merge_overlap_exempt": ["docs/", "notes/"]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".agents").mkdir()
            (root / ".agents" / "config.json").write_text(json.dumps(tuned))
            self.assertIsNone(template_config(root))
            (root / ".agents" / "config.json").write_text(
                json.dumps({**tuned, "project_name": "{{PROJECT_NAME}}"}))
            self.assertEqual(template_config(root)["max_behind_commits"], 2)


if __name__ == "__main__":
    unittest.main()
