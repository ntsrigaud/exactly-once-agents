"""Tests for scripts/verify_merge.py, the CI run of a PR's merge with its base's tip (#1621).

A fake `gh`, given to the script's `commands.Gh` as its `run`, serves each call by its endpoint,
so every exit code and the waits run without GitHub; the sleep and the clock are injected, so
no test waits. A real dispatch needs ci.yml with the `pr` input on the default branch, so none
is made here: test_ci_workflow.py tests the workflow side by its YAML.

Run: python3 -m unittest discover -s .agents/policy/tests -v
"""
import base64
import importlib.util
import io
import json
import re
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
HELPER = REPO_ROOT / "scripts" / "verify_merge.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
PR, RUN = "12", 4242
HEAD, BASE, MERGE = "a" * 40, "b" * 40, "c" * 40
NEW_HEAD, OLD_BASE, OLD_MERGE = "d" * 40, "e" * 40, "f" * 40
MAIN, BASE_TREE, MAIN_TREE = "9" * 40, "7" * 40, "8" * 40
SPRINT, BRANCH = "feat/sprint-94-x", "feat/ticket-94.3-x"


def pull(head=HEAD, mergeable=True, merge=MERGE, state="open"):
    return {"state": state, "mergeable": mergeable, "merge_commit_sha": merge,
            "head": {"sha": head, "ref": BRANCH}, "base": {"ref": SPRINT}}


def files(*names, previous=None):
    entries = [{"filename": name, "status": "modified"} for name in names]
    if previous:
        entries.append({"filename": previous[1], "previous_filename": previous[0],
                        "status": "renamed"})
    return entries


def ref(sha=BASE):
    return {"object": {"sha": sha, "type": "commit"}}


def refs(by_branch):
    """The `git/ref/heads/<branch>` route: each branch's tip."""
    def answer(url):
        return ref(by_branch[url.split("/git/ref/heads/", 1)[1]])
    return answer


def commit_of(parents, trees=None):
    """The `git/commits/<sha>` route: each commit's parents and root tree by its sha."""
    def answer(url):
        sha = url.rsplit("/", 1)[1]
        return {"sha": sha, "parents": [{"sha": parent} for parent in parents[sha]],
                "tree": {"sha": (trees or {}).get(sha, "0" * 40)}}
    return answer


def tree_of(github):
    """The `git/trees/<sha>` route: a root tree whose .github entry is github[<sha>]."""
    def answer(url):
        return {"sha": url.rsplit("/", 1)[1], "truncated": False,
                "tree": [{"path": "README.md", "type": "blob", "sha": "1" * 40},
                         {"path": ".github", "type": "tree", "sha": github[url.rsplit("/", 1)[1]]}]}
    return answer


def run(status="completed", conclusion="success", event="workflow_dispatch",
        path=".github/workflows/ci.yml", title=f"Merge check of PR #{PR} at {MERGE}"):
    """A run of ci.yml; `title` is the name its `run-name` gave it at dispatch."""
    return {"id": RUN, "status": status, "conclusion": conclusion, "event": event,
            "path": path, "display_title": title,
            "html_url": f"https://github.com/o/r/actions/runs/{RUN}"}


GATE_JOB_ID = 77


def notice(pr=PR, merge=MERGE, head=HEAD, base=BASE, level="notice"):
    """The annotation ci.yml's gate job writes for a merge check (#1621)."""
    return {"annotation_level": level,
            "message": f"Merge check of PR #{pr}: merge {merge} of head {head} into base {base}."}


def configs(by_ref):
    """The `contents/.agents/config.json?ref=<sha>` route: the config at each ref, or None for
    a ref that has no such file (404)."""
    def answer(url):
        config = by_ref[url.rsplit("=", 1)[1]]
        if config is None:
            return Failure("gh: Not Found (HTTP 404)")
        return {"encoding": "base64",
                "content": base64.b64encode(json.dumps(config).encode()).decode()}
    return answer


class Failure:
    def __init__(self, stderr):
        self.stderr = stderr


def green(**overrides):
    """A PR GitHub has merged with the base tip, a dispatch, and a run that passed."""
    return {"pull": [pull()], "files": [files("scripts/x.py")], "ref": [ref()],
            "commit": [commit_of({MERGE: [BASE, HEAD], OLD_MERGE: [OLD_BASE, HEAD]})],
            "repo": [{"default_branch": "main"}],
            "dispatch": [{"workflow_run_id": RUN, "run_url": "u", "html_url": "h"}],
            "run": [run()],
            "jobs": [{"jobs": [{"id": 76, "name": "Prepare"},
                               {"id": GATE_JOB_ID, "name": "Universal Quality Gate"}]}],
            "annotations": [[notice()]], **overrides}


def kind_of(args):
    url = next(arg for arg in args if arg.startswith("repos/"))
    path = url.split("?")[0]
    if path.endswith("/dispatches"):
        return "dispatch", url
    for kind, pattern in (("files", r"/pulls/\d+/files$"), ("pull", r"/pulls/\d+$"),
                          ("ref", r"/git/ref/heads/"), ("commit", r"/git/commits/"),
                          ("tree", r"/git/trees/"),
                          ("config", r"/contents/\.agents/config\.json$"),
                          ("run", r"/actions/runs/\d+$"), ("jobs", r"/actions/runs/\d+/jobs$"),
                          ("annotations", r"/check-runs/\d+/annotations$"),
                          ("repo", r"^repos/\{owner\}/\{repo\}$")):
        if re.search(pattern, path):
            return kind, url
    raise AssertionError(f"fake gh: unexpected call {args}")


class FakeGh:
    """The `run` of commands.Gh: each kind of call answers its responses in turn, the last one
    repeating; a callable answers from the URL, a Failure fails with its stderr."""

    def __init__(self, scenario):
        self.scenario, self.calls = scenario, []

    def __call__(self, argv, **kwargs):
        if argv[:2] != ["gh", "api"]:
            raise AssertionError(f"fake gh: not an api call {argv}")
        kind, url = kind_of(argv[2:])
        self.calls.append((kind, argv[2:]))
        responses = self.scenario[kind]
        response = responses[min(sum(k == kind for k, _ in self.calls), len(responses)) - 1]
        if callable(response):
            response = response(url)
        if isinstance(response, Failure):
            return subprocess.CompletedProcess(argv, 1, "", response.stderr)
        return subprocess.CompletedProcess(argv, 0, json.dumps(response), "")

    def kinds(self):
        return [kind for kind, _ in self.calls]


class FakeTime:
    """A clock that moves only when the helper sleeps."""

    def __init__(self):
        self.now, self.sleeps = 1000.0, []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def load_helper():
    spec = importlib.util.spec_from_file_location("verify_merge", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class VerifyMergeCase(unittest.TestCase):
    def verify(self, scenario, *args):
        """Run main() in process: (exit code, stdout + stderr, FakeGh, FakeTime). The jitter's
        source is 0.5, which adds none."""
        helper, gh, fake = load_helper(), FakeGh(scenario), FakeTime()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = helper.main([PR, *args], sleep=fake.sleep, clock=fake.clock,
                               now=lambda: 0.0, rand=lambda: 0.5, run=gh)
        return code, out.getvalue() + err.getvalue(), gh, fake


class DispatchTest(VerifyMergeCase):
    """AC2: it dispatches the run, waits within --timeout, and reports what it tested."""

    def test_a_passing_run_exits_0_naming_the_run_head_base_and_conclusion(self):
        code, output, gh, _ = self.verify(green())
        self.assertEqual(code, 0, output)
        result = output.strip().splitlines()[-1]
        for part in (str(RUN), HEAD, BASE, "success"):
            self.assertIn(part, result)
        self.assertIn("dispatch", gh.kinds())

    def test_the_dispatch_names_the_default_branch_the_pr_and_the_merge(self):
        _, output, gh, _ = self.verify(green())
        dispatch = next(args for kind, args in gh.calls if kind == "dispatch")
        self.assertIn("repos/{owner}/{repo}/actions/workflows/ci.yml/dispatches", dispatch)
        self.assertEqual(dispatch[dispatch.index("-X") + 1], "POST")
        for field in ("ref=main", f"inputs[pr]={PR}", f"inputs[merge_sha]={MERGE}"):
            self.assertEqual(dispatch[dispatch.index(field) - 1], "-f", field)
        self.assertEqual(dispatch[dispatch.index("return_run_details=true") - 1], "-F")
        self.assertIn(f"--run {RUN} --merge {MERGE}", output)

    def test_a_failed_or_cancelled_run_exits_1(self):
        for conclusion in ("failure", "cancelled", "timed_out"):
            with self.subTest(conclusion=conclusion):
                code, output, _, _ = self.verify(green(run=[run(conclusion=conclusion)]))
                self.assertEqual(code, 1, output)
                self.assertIn(conclusion, output.strip().splitlines()[-1])

    def test_it_polls_the_run_with_a_growing_wait(self):
        pending = run(status="in_progress", conclusion=None)
        code, output, gh, fake = self.verify(green(run=[pending, pending, pending, run()]),
                                             "--timeout", "300")
        self.assertEqual(code, 0, output)
        self.assertEqual(gh.kinds().count("run"), 4)
        self.assertEqual(fake.sleeps, [20, 30, 45])

    def test_a_run_pending_at_the_timeout_exits_2_with_the_resume_command(self):
        pending = run(status="queued", conclusion=None)
        code, output, _, fake = self.verify(green(run=[pending]), "--timeout", "60")
        self.assertEqual(code, 2, output)
        self.assertLessEqual(fake.now - 1000.0, 60)
        self.assertIn(f"python3 scripts/verify_merge.py {PR} --run {RUN} --merge {MERGE}",
                      output.strip().splitlines()[-1])

    def test_a_resumed_wait_dispatches_nothing_and_reports_the_merge_it_names(self):
        code, output, gh, _ = self.verify(green(), "--run", str(RUN), "--merge", MERGE)
        self.assertEqual(code, 0, output)
        self.assertNotIn("dispatch", gh.kinds())
        for part in (str(RUN), HEAD, BASE, "success"):
            self.assertIn(part, output.strip().splitlines()[-1])

    def test_run_and_merge_go_together(self):
        for args in (("--run", str(RUN)), ("--merge", MERGE), ("--run", "x", "--merge", MERGE),
                     ("--merge", "xyz", "--run", str(RUN))):
            with self.subTest(args=args):
                code, output, gh, _ = self.verify(green(), *args)
                self.assertEqual(code, 3, output)
                self.assertEqual(gh.calls, [])

    def test_a_head_that_moved_during_the_run_exits_2_naming_both(self):
        code, output, _, _ = self.verify(green(pull=[pull(), pull(head=NEW_HEAD)]))
        self.assertEqual(code, 2, output)
        self.assertIn(HEAD, output)
        self.assertIn(NEW_HEAD, output)

    def test_a_closed_pr_is_an_error(self):
        code, output, gh, _ = self.verify(green(pull=[pull(state="closed")]))
        self.assertEqual(code, 3, output)
        self.assertNotIn("dispatch", gh.kinds())


class ResumeBindingTest(VerifyMergeCase):
    """#1677 AC1: --run takes only a workflow_dispatch run of ci.yml that ci.yml's `run-name`
    named for this PR and the --merge commit; any other refuses at once, naming a fresh check."""

    def assertRefusedAtOnce(self, other):
        code, output, gh, fake = self.verify(green(run=[other]), "--run", str(RUN),
                                             "--merge", MERGE)
        self.assertEqual(code, 1, output)
        self.assertIn("REFUSED", output)
        self.assertIn(str(RUN), output)
        self.assertTrue(output.strip().endswith(f"python3 scripts/verify_merge.py {PR}"), output)
        self.assertEqual(fake.sleeps, [])
        self.assertEqual(gh.kinds().count("run"), 1)
        self.assertNotIn("dispatch", gh.kinds())

    def test_a_run_named_for_another_pr_or_merge_is_refused(self):
        for title in (f"Merge check of PR #13 at {MERGE}", f"Merge check of PR #{PR} at {OLD_MERGE}",
                      f"Merge check of PR #{PR} at {MERGE} ", f"Merge check of PR #1{PR} at {MERGE}",
                      "Quality Gate", "", None):
            for status in ("completed", "in_progress"):
                with self.subTest(title=title, status=status):
                    self.assertRefusedAtOnce(run(status=status, title=title))

    def test_a_run_of_another_workflow_or_event_is_refused(self):
        for other in (run(event="push"), run(event="pull_request"),
                      run(path=".github/workflows/pr-checks.yml"),
                      run(path=".github/workflows/ci.yml.bak")):
            with self.subTest(run=other):
                self.assertRefusedAtOnce(other)

    def test_a_run_named_for_this_pr_and_merge_is_waited_on(self):
        pending = run(status="in_progress", conclusion=None)
        code, output, gh, fake = self.verify(green(run=[pending, run()]), "--run", str(RUN),
                                             "--merge", MERGE)
        self.assertEqual(code, 0, output)
        self.assertEqual(gh.kinds().count("run"), 2)
        self.assertEqual(fake.sleeps, [20])


class MergeRefTest(VerifyMergeCase):
    """AC1: it dispatches only once GitHub's merge ref is the merge of the head and the base's
    current tip."""

    def test_it_waits_until_the_merge_is_recomputed_for_the_base_tip(self):
        scenario = green(pull=[pull(mergeable=None, merge=None), pull(merge=OLD_MERGE), pull()])
        code, output, gh, fake = self.verify(scenario)
        self.assertEqual(code, 0, output)
        dispatch = next(args for kind, args in gh.calls if kind == "dispatch")
        self.assertIn(f"inputs[merge_sha]={MERGE}", dispatch)
        self.assertEqual(len(fake.sleeps[:2]), 2)
        self.assertTrue(all(wait <= 10 for wait in fake.sleeps[:2]), fake.sleeps)

    def test_a_merge_never_recomputed_within_the_timeout_exits_2(self):
        code, output, gh, _ = self.verify(green(pull=[pull(merge=OLD_MERGE)]), "--timeout", "30")
        self.assertEqual(code, 2, output)
        self.assertNotIn("dispatch", gh.kinds())

    def test_a_conflict_exits_1_naming_the_rebase(self):
        code, output, gh, _ = self.verify(green(pull=[pull(mergeable=False, merge=None)]))
        self.assertEqual(code, 1, output)
        self.assertIn("CONFLICT", output)
        self.assertIn(f"python3 scripts/rebase_ticket.py {BRANCH}", output)
        self.assertNotIn("dispatch", gh.kinds())


class RefusalTest(VerifyMergeCase):
    """AC3: a dispatched run uses the default branch's workflow file, so a PR that changes
    .github/ or a gate key of .agents/config.json is refused, naming the rebase; so is a PR
    whose base tip differs there from the default branch's tip, or cannot be compared."""

    def assertRefused(self, scenario, named):
        code, output, gh, _ = self.verify(scenario)
        self.assertEqual(code, 1, output)
        self.assertIn("REFUSED", output)
        self.assertIn(named, output)
        self.assertIn(f"python3 scripts/rebase_ticket.py {BRANCH}", output)
        self.assertNotIn("dispatch", gh.kinds())

    def test_a_change_under_github_is_refused(self):
        for changed in (files("scripts/x.py", ".github/workflows/ci.yml"),
                        files(previous=(".github/actions/a.yml", "docs/a.yml"))):
            with self.subTest(changed=changed):
                self.assertRefused(green(files=[changed]), ".github/")

    def test_a_gate_command_change_is_refused(self):
        scenario = green(files=[files(".agents/config.json")],
                         config=[configs({BASE: {"test_command": "make test"},
                                          MERGE: {"test_command": "make check"}})])
        self.assertRefused(scenario, "test_command")

    def test_a_config_added_or_removed_with_a_gate_key_is_refused(self):
        for by_ref in ({BASE: None, MERGE: {"lint_command": "ruff"}},
                       {BASE: {"coverage_command": "c"}, MERGE: None}):
            with self.subTest(by_ref=by_ref):
                self.assertRefused(green(files=[files(".agents/config.json")],
                                         config=[configs(by_ref)]), "_command")

    def test_another_config_change_is_tested(self):
        scenario = green(files=[files(".agents/config.json")],
                         config=[configs({BASE: {"test_command": "t", "git_scopes": ["a"]},
                                          MERGE: {"test_command": "t", "git_scopes": ["b"]}})])
        code, output, gh, _ = self.verify(scenario)
        self.assertEqual(code, 0, output)
        self.assertIn("dispatch", gh.kinds())

    def sprint_ahead(self, github=("t1", "t1"), gate=({}, {}), **overrides):
        """A base tip, BASE, that is not the default branch's tip, MAIN: `github` gives the
        .github tree of each, `gate` the config of each."""
        trees = {BASE_TREE: github[0], MAIN_TREE: github[1]}
        return green(**{"ref": [refs({SPRINT: BASE, "main": MAIN})],
                        "commit": [commit_of({MERGE: [BASE, HEAD], BASE: [], MAIN: []},
                                             trees={BASE: BASE_TREE, MAIN: MAIN_TREE})],
                        "tree": [tree_of(trees)],
                        "config": [configs({BASE: gate[0], MAIN: gate[1]})], **overrides})

    def test_a_base_whose_github_differs_from_the_default_branch_is_refused(self):
        self.assertRefused(self.sprint_ahead(github=("t1", "t2")), ".github/")

    def test_a_base_whose_gate_command_differs_from_the_default_branch_is_refused(self):
        scenario = self.sprint_ahead(gate=({"test_command": "make check"},
                                           {"test_command": "make test"}))
        self.assertRefused(scenario, "test_command")

    def test_a_base_that_cannot_be_compared_with_the_default_branch_is_refused(self):
        for failing in ("tree", "config"):
            with self.subTest(failing=failing):
                failure = [Failure("gh: Server Error (HTTP 500)")]
                self.assertRefused(self.sprint_ahead(**{failing: failure}), "compare")

    def test_a_base_equal_to_the_default_branch_in_the_gate_is_tested(self):
        scenario = self.sprint_ahead(gate=({"test_command": "t", "git_scopes": ["a"]},
                                           {"test_command": "t", "git_scopes": ["b"]}))
        code, output, gh, _ = self.verify(scenario)
        self.assertEqual(code, 0, output)
        self.assertIn("dispatch", gh.kinds())

    def test_the_gate_keys_are_every_key_the_quality_gate_reads(self):
        text = WORKFLOW.read_text()
        read = set(re.findall(r"get\(['\"]([a-z_]+)['\"]\)", text))
        read |= set(re.findall(r"globs\(config, \"([a-z_]+)\"\)", text))
        read |= set(re.findall(r'KEYS = \(([^)]*)\)', text)[0].replace('"', "").replace(
            ",", " ").split())
        self.assertEqual(set(load_helper().GATE_KEYS), read)


class ResumeRefusalTest(VerifyMergeCase):
    """#1677 AC2: --run makes every refusal of a fresh check before it waits on the run: the
    PR or its base differing from the default branch in .github/ or a gate key, a base that
    cannot be compared, and a conflict."""

    def assertRefused(self, scenario, named, refusal="REFUSED"):
        pending = run(status="in_progress", conclusion=None)
        code, output, gh, fake = self.verify({**scenario, "run": [pending, run()]},
                                             "--run", str(RUN), "--merge", MERGE)
        self.assertEqual(code, 1, output)
        self.assertIn(refusal, output)
        self.assertIn(named, output)
        self.assertIn(f"python3 scripts/rebase_ticket.py {BRANCH}", output)
        self.assertEqual(fake.sleeps, [])
        self.assertEqual(gh.kinds().count("run"), 1)
        self.assertNotIn("dispatch", gh.kinds())

    def test_a_change_under_github_is_refused(self):
        for changed in (files("scripts/x.py", ".github/workflows/ci.yml"),
                        files(previous=(".github/actions/a.yml", "docs/a.yml"))):
            with self.subTest(changed=changed):
                self.assertRefused(green(files=[changed]), ".github/")

    def test_a_gate_key_change_is_refused(self):
        scenario = green(files=[files(".agents/config.json")],
                         config=[configs({BASE: {"test_command": "make test"},
                                          MERGE: {"test_command": "make check"}})])
        self.assertRefused(scenario, "test_command")

    def test_a_base_that_differs_from_the_default_branch_is_refused(self):
        sprint = RefusalTest.sprint_ahead
        for scenario, named in ((sprint(self, github=("t1", "t2")), ".github/"),
                                (sprint(self, gate=({"test_command": "make check"},
                                                    {"test_command": "make test"})),
                                 "test_command"),
                                (sprint(self, tree=[Failure("gh: Server Error (HTTP 500)")]),
                                 "compare")):
            with self.subTest(named=named):
                self.assertRefused(scenario, named)

    def test_a_conflict_is_refused(self):
        self.assertRefused(green(pull=[pull(mergeable=False, merge=None)]), SPRINT, "CONFLICT")

    def test_a_merge_a_fresh_check_would_take_is_waited_on(self):
        scenario = RefusalTest.sprint_ahead(self, gate=({"test_command": "t"},
                                                        {"test_command": "t"}))
        code, output, gh, _ = self.verify(scenario, "--run", str(RUN), "--merge", MERGE)
        self.assertEqual(code, 0, output)
        self.assertIn("files", gh.kinds())
        self.assertNotIn("dispatch", gh.kinds())


class RecordTest(VerifyMergeCase):
    """#1677 AC3: a passed run counts only when its gate job's one merge check notice, read as
    gate `current` reads it, records this PR's merge, head and base; else it refuses."""

    RESUME = ("--run", str(RUN), "--merge", MERGE)

    def assertRefused(self, annotations, named):
        for args in (self.RESUME, ()):
            with self.subTest(args=args, annotations=annotations):
                code, output, _, _ = self.verify(green(annotations=[annotations]), *args)
                self.assertEqual(code, 1, output)
                self.assertIn("REFUSED", output)
                self.assertIn(named, output)
                self.assertTrue(output.strip().endswith(f"python3 scripts/verify_merge.py {PR}"),
                                output)

    def test_a_record_of_another_merge_is_refused(self):
        self.assertRefused([notice(merge=OLD_MERGE)], OLD_MERGE)

    def test_a_record_of_another_head_or_base_is_refused(self):
        self.assertRefused([notice(head=NEW_HEAD)], NEW_HEAD)
        self.assertRefused([notice(base=OLD_BASE)], OLD_BASE)

    def test_a_run_that_records_no_merge_check_of_the_pr_is_refused(self):
        for annotations in ([], [notice(pr="13")], [{"annotation_level": "notice",
                                                      "message": "Coverage 90%"}]):
            self.assertRefused(annotations, f"PR #{PR}")

    def test_a_record_that_does_not_parse_is_refused(self):
        for annotations in ([notice(), notice()], [notice(), notice(merge=OLD_MERGE)],
                            [notice(level="warning")],
                            [{"annotation_level": "notice",
                              "message": f"Merge check of PR #{PR}: merge {MERGE}"}]):
            self.assertRefused(annotations, str(RUN))

    def test_a_passed_run_reads_the_record_of_its_gate_job(self):
        for args in (self.RESUME, ()):
            with self.subTest(args=args):
                code, output, gh, _ = self.verify(green(), *args)
                self.assertEqual(code, 0, output)
                read = next(call for kind, call in gh.calls if kind == "annotations")
                self.assertIn(f"repos/{{owner}}/{{repo}}/check-runs/{GATE_JOB_ID}/annotations"
                              "?per_page=100", read)

    def test_a_failed_run_still_names_its_conclusion(self):
        code, output, gh, _ = self.verify(green(run=[run(conclusion="failure")],
                                                annotations=[[]]), *self.RESUME)
        self.assertEqual(code, 1, output)
        self.assertIn("failure", output.strip().splitlines()[-1])


class NotAvailableTest(VerifyMergeCase):
    """Until ci.yml with the `pr` input is on the default branch, GitHub refuses the dispatch:
    the script names that and exits 2."""

    def test_a_default_branch_without_the_input_exits_2(self):
        for stderr in ('gh: Unexpected inputs provided: ["merge_sha", "pr"] (HTTP 422)',
                       "gh: Workflow does not have 'workflow_dispatch' trigger (HTTP 422)"):
            with self.subTest(stderr=stderr):
                code, output, _, _ = self.verify(green(dispatch=[Failure(stderr)]))
                self.assertEqual(code, 2, output)
                self.assertIn("NOT AVAILABLE", output)
                self.assertIn("main", output)

    def test_a_dispatch_that_names_no_run_is_an_error(self):
        code, output, _, _ = self.verify(green(dispatch=[{}]))
        self.assertEqual(code, 3, output)
        self.assertIn("run id", output)


class CommandsTest(VerifyMergeCase):
    """#1620: every `gh` call goes through scripts/lib/commands.py."""

    def test_the_script_runs_no_process_of_its_own(self):
        source = HELPER.read_text()
        self.assertNotIn("subprocess", source)
        self.assertIn("from lib import commands", source)

    def test_a_rate_limit_past_the_timeout_exits_4(self):
        limited = Failure("gh: API rate limit exceeded for user ID 1. (HTTP 403)")
        code, output, _, _ = self.verify(green(pull=[limited]), "--timeout", "30")
        self.assertEqual(code, 4, output)
        self.assertIn("RATE LIMITED: retry after", output)

    def test_a_rate_limit_on_the_run_record_exits_4_and_a_failed_read_3(self):
        for failure, expected in (("gh: API rate limit exceeded for user ID 1. (HTTP 403)", 4),
                                  ("gh: Server Error (HTTP 500)", 3)):
            with self.subTest(expected=expected):
                code, output, _, _ = self.verify(green(annotations=[Failure(failure)]),
                                                 "--timeout", "30")
                self.assertEqual(code, expected, output)

    def test_it_runs_as_a_real_process(self):
        result = subprocess.run([sys.executable, str(HELPER), "--help"], capture_output=True,
                                text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        for option in ("--timeout", "--run", "--merge", "--interval"):
            self.assertIn(option, result.stdout)
        usage = subprocess.run([sys.executable, str(HELPER), "twelve"], capture_output=True,
                               text=True, timeout=60, check=False)
        self.assertEqual(usage.returncode, 3, usage.stdout + usage.stderr)


if __name__ == "__main__":
    unittest.main()
