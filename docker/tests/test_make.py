"""Checks of the Makefile's image and Compose targets: ticket 1.1, AC4 (ADR 0009).

Every Compose command names an `eoa-` project and the file under deploy/, the one form the
command policy exempts (ADR 0003), and `it-down` fails while any container, network or volume
of the project remains. `make -n` prints the recipes without running them.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import clean_environment  # noqa: F401
import yaml

ROOT = Path(__file__).resolve().parents[2]


def recipe(target, *variables):
    result = subprocess.run(
        ["make", "--no-print-directory", "-n", "-C", str(ROOT), target, *variables],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def compose_lines(text):
    return [line for line in text.splitlines() if "docker compose" in line]


class MakeTargets(unittest.TestCase):
    def test_compose_targets_exist(self):
        for target in ("it-up", "it-down", "it", "image", "image-check", "docker-test", "lock"):
            with self.subTest(target=target):
                recipe(target)

    def test_compose_commands_name_an_eoa_project_and_the_deploy_file(self):
        for target in ("it-up", "it-down", "it"):
            lines = compose_lines(recipe(target))
            self.assertTrue(lines, target)
            for line in lines:
                with self.subTest(target=target, line=line):
                    self.assertRegex(
                        line, r"docker compose -p eoa-[a-z0-9][a-z0-9_-]* -f deploy/compose\.yaml "
                    )

    def test_project_name_follows_the_it_id(self):
        lines = compose_lines(recipe("it-up", "IT_ID=s42"))
        self.assertIn("-p eoa-it-s42 ", lines[0])

    def test_it_up_waits_for_every_service_to_be_healthy(self):
        self.assertRegex(recipe("it-up"), r" up --detach --wait\b")

    def test_it_up_uses_the_image_tagged_with_the_commit(self):
        text = recipe("it-up", "EOA_TAG=abc123")
        self.assertIn("-t eoa-app:abc123 ", text)
        self.assertIn("EOA_TAG=abc123 docker compose", text)

    def test_it_down_removes_volumes_and_orphans_then_checks_for_leftovers(self):
        text = recipe("it-down", "IT_ID=s42")
        self.assertRegex(text, r" down --volumes --remove-orphans\b")
        for kind in ("ps -a", "network ls", "volume ls"):
            with self.subTest(kind=kind):
                self.assertRegex(
                    text,
                    rf"docker {kind} -q --filter label=com\.docker\.compose\.project=eoa-it-s42",
                )

    def test_it_takes_the_stack_down_whatever_the_outcome(self):
        text = recipe("it")
        self.assertIn(" exec -T runner /app/docker/entrypoint.sh it", text)
        self.assertRegex(text, re.compile(r"it-down.*exit", re.S))

    def test_quality_gates_are_unchanged(self):
        self.assertIn("python3 -m unittest discover -s .agents/policy/tests", recipe("test"))
        self.assertIn("./scripts/sync-claude-skills.sh --check", recipe("lint"))

    def test_gate_targets_keep_the_template_checks(self):
        # Ticket 2b.1, AC2: the configured test gate still runs the template's policy tests,
        # and the lint gate the template's lint, wherever the project's checks run.
        for actions in ("GITHUB_ACTIONS=", "GITHUB_ACTIONS=true"):
            with self.subTest(variables=actions):
                self.assertIn(
                    "python3 -m unittest discover -s .agents/policy/tests",
                    recipe("gate-test", actions),
                )
                self.assertIn(
                    "./scripts/sync-claude-skills.sh --check", recipe("gate-lint", actions)
                )

    def test_coverage_reads_coverage_threshold(self):
        # The Quality Gate warns when a `make` coverage_command's Makefile never names
        # coverage_threshold; this one compares it with pyproject.toml's fail_under.
        self.assertIn("coverage_threshold", recipe("coverage", "GITHUB_ACTIONS=true"))


class MatrixTargets(unittest.TestCase):
    """`make matrix MATRIX=<name> SHARD=i/n` and `make cell CELL=<durability>/<fix>/<fault>`
    (ticket 3.2, AC4 and AC5): a shard of a matrix, or one cell, in the runner of a stack of its
    own. docker/tests/test_makefile.py runs both against a stub `docker`."""

    CELL = "CELL=sync/none/T4"

    def test_the_targets_exist(self):
        recipe("matrix")
        recipe("cell", self.CELL)

    def test_compose_commands_name_an_eoa_project_and_the_deploy_file(self):
        for target in ("matrix", "cell"):
            lines = compose_lines(recipe(target, self.CELL))
            self.assertTrue(lines, target)
            for line in lines:
                with self.subTest(target=target, line=line):
                    self.assertRegex(
                        line, r"docker compose -p eoa-[a-z0-9][a-z0-9_-]* -f deploy/compose\.yaml "
                    )

    def test_the_stack_is_named_after_the_session_and_the_shard(self):
        # Shards of one matrix run side by side on a host, each in a stack of its own, apart
        # from the stack of `make it`.
        text = recipe("matrix", "IT_ID=s42", "SHARD=3/8")
        for line in compose_lines(text):
            self.assertIn("-p eoa-mx-s42-3of8 ", line)
        self.assertIn("label=com.docker.compose.project=eoa-mx-s42-3of8", text)
        self.assertIn("-p eoa-it-s42 ", compose_lines(recipe("it", "IT_ID=s42"))[0])

    def test_the_default_is_the_whole_baseline_matrix(self):
        self.assertIn(
            " exec -T runner /app/docker/entrypoint.sh matrix baseline "
            '--shard 1/1 --prefix "$prefix" || status=',
            recipe("matrix"),
        )

    def test_matrix_names_the_matrix_the_shard_and_the_prefix(self):
        text = recipe("matrix", "MATRIX=smoke", "SHARD=3/8", "RUN_PREFIX=p1")
        self.assertIn(
            " exec -T runner /app/docker/entrypoint.sh matrix smoke "
            '--shard 3/8 --prefix "$prefix" || status=',
            text,
        )
        self.assertIn('prefix="p1"; ', text)

    def test_the_recipe_names_the_prefix_when_none_is_given(self):
        # The execution's directory on the host is named after the prefix, so the recipe, not
        # the harness, takes the UTC time when RUN_PREFIX is unset: the form the harness uses.
        text = recipe("matrix")
        self.assertIn('prefix=""; ', text)
        self.assertIn('[ -n "$prefix" ] || prefix="$(date -u +%Y%m%dT%H%M%SZ)"', text)

    def test_cell_runs_that_cell_of_the_baseline_matrix(self):
        self.assertIn(
            " exec -T runner /app/docker/entrypoint.sh matrix baseline "
            '--shard 1/1 --prefix "$prefix" --cell sync/none/T4 || status=',
            recipe("cell", self.CELL),
        )

    def test_the_stack_is_given_the_id_of_the_image_it_starts_from(self):
        # ticket 3.2, the story: every result is tied to an image digest. The id is read from
        # the image that carries the tag, after `image` built it, and handed to the stack's
        # start, where deploy/compose.yaml gives it to the runner. A failing inspect fails the
        # start (`&&`): the stack never runs without the id.
        for target in ("matrix", "cell", "it", "it-up"):
            with self.subTest(target=target):
                text = recipe(target, self.CELL, "EOA_TAG=abc123")
                self.assertIn(
                    "image_id=\"$(docker image inspect --format '{{.Id}}' "
                    'eoa-app:abc123)" && EOA_IMAGE_ID="$image_id" EOA_GIT_SHA=',
                    text,
                )
                self.assertEqual(text.count(" up --detach"), 1, text)
                self.assertRegex(
                    text,
                    r'EOA_IMAGE_ID="\$image_id" EOA_GIT_SHA=[0-9a-f]{40} EOA_TAG=abc123 '
                    r"docker compose -p eoa-[a-z0-9-]+ -f deploy/compose\.yaml up --detach ",
                )
                self.assertLess(text.index("docker build "), text.index("docker image inspect"))

    def test_the_stack_must_run_the_image_whose_id_the_runner_was_given(self):
        # The id is read from the tag before the start, and the tag may move before Compose
        # creates the containers. Once the stack is up, the image of every container is
        # compared with that id; the harness and the integration run come after, and only on
        # a stack that agrees. For `matrix` and `cell` a stack that differs is status 2.
        for target in ("matrix", "cell", "it", "it-up"):
            with self.subTest(target=target):
                text = recipe(target, self.CELL, "EOA_TAG=abc123")
                self.assertRegex(
                    text,
                    r'containers="\$\(EOA_GIT_SHA=[0-9a-f]{40} EOA_TAG=abc123 docker compose '
                    r'-p eoa-[a-z0-9-]+ -f deploy/compose\.yaml ps --all --quiet\)" && ',
                )
                self.assertIn(
                    "running=\"$(docker inspect --format '{{.Image}}' $containers)\"", text
                )
                self.assertIn('[ "$id" = "$image_id" ] || ', text)
                self.assertLess(text.index(" up --detach"), text.index(" ps --all --quiet"))
                if target != "it-up":
                    self.assertLess(
                        text.index('[ "$id" = "$image_id" ]'), text.index(" exec -T runner ")
                    )
        for target in ("matrix", "cell"):
            with self.subTest(target=target):
                self.assertRegex(
                    recipe(target, self.CELL),
                    r"the id given to the runner\"; fi; \}; \} \|\| status=2; fi; ",
                )

    def test_the_harness_reads_the_matrix_file_of_the_image(self):
        # The image carries experiments/matrix.yaml (docker/Dockerfile.dockerignore) and
        # `make matrix` builds it from this tree, so the harness is given no file: neither
        # `--file` nor the checkout's file on its standard input, which could differ from the
        # image a run's versions.json names.
        for target in ("matrix", "cell"):
            with self.subTest(target=target):
                text = recipe(target, self.CELL, "RUN_PREFIX=p1")
                self.assertNotIn("--file", text)
                self.assertNotIn("/dev/stdin", text)
                self.assertNotIn("EOA_MATRIX_FILE", text)
                self.assertNotRegex(text, r"<\s*\S*matrix\.yaml")

    def test_the_stack_is_given_the_commit_of_the_checkout(self):
        # deploy/compose.yaml hands EOA_GIT_SHA to the runner; the harness records it in each
        # run's versions.json and refuses to run without it. CommitOfTheCheckout, below, shows
        # where the value comes from.
        self.assertRegex(recipe("matrix"), r"EOA_GIT_SHA=[0-9a-f]{40} EOA_TAG=\S+ docker compose ")

    def test_the_stack_is_built_started_and_taken_down_whatever_the_outcome(self):
        for target in ("matrix", "cell"):
            with self.subTest(target=target):
                text = recipe(target, self.CELL, "EOA_TAG=abc123")
                self.assertIn("-t eoa-app:abc123 ", text)
                self.assertRegex(text, r" up --detach --wait\b")
                self.assertRegex(text, r" down --volumes --remove-orphans\b")
                self.assertRegex(text, re.compile(r"it-down.*exit", re.S))

    def test_the_runs_are_copied_out_of_the_runner_as_an_archive(self):
        # The runner's /tmp is a tmpfs, which `docker cp` cannot read: tar writes the run
        # directories and the aggregate to a file of the host. The execution's own directory is
        # experiments/runs/<prefix>/.
        text = recipe("matrix")
        self.assertIn(" exec -T runner tar -C /tmp/eoa-harness/experiments/runs -cf - . >", text)
        self.assertIn('out="experiments/runs/$prefix"; ', text)
        self.assertIn('out="/elsewhere/$prefix"; ', recipe("matrix", "RUNS_OUT=/elsewhere"))

    def test_the_archive_is_unpacked_into_a_directory_of_this_shard_alone(self):
        # Never into the execution's directory, which its shards share (PR #93, review of
        # 6382e1f, finding 1): a fresh directory beside it, on the same file system, so each
        # run directory then moves whole, by one rename.
        text = recipe("matrix", "SHARD=3/8")
        self.assertIn(
            'stage="$(mktemp -d "experiments/runs/$prefix.unplaced-3of8.XXXXXX")" && '
            'tar -C "$stage" -xf "$archive"',
            text,
        )
        self.assertNotIn('tar -C "$out"', text)
        self.assertEqual(text.count(" -xf "), 1, text)

    def test_nothing_under_the_prefix_is_overwritten(self):
        # Every name of the shard is looked for among the results and among the incomplete
        # runs before anything moves; one that is there ends the copy with 4, which the
        # recipe turns into status 3 whatever the harness's own status was.
        text = recipe("matrix")
        self.assertIn(
            'for there in "$out/$name" "$out.incomplete/$name"; do '
            'if [ -e "$there" ]; then taken=1; ',
            text,
        )
        self.assertRegex(text, r"if \[ \$taken -ne 0 \]; then .*return 4; fi; moved=0; ")
        self.assertIn("4) status=3 ;; ", text)
        self.assertLess(text.index("return 4; fi; "), text.index(' mv "$item" '))
        # The check and the moves of one shard are one turn: no other copy under the prefix
        # moves anything between them.
        self.assertIn('turn="$out.lock"; ', text)
        self.assertLess(text.index('until mkdir "$turn"; do '), text.index("for there in "))
        self.assertLess(text.index(' mv "$item" '), text.index('rmdir "$turn" || moved=1; '))
        self.assertIn("-ge 30 ]; then ", text)
        self.assertIn("-ge 5 ]; then ", recipe("matrix", "COPY_TURN_WAIT=5"))

    def test_a_run_directory_without_a_verdict_is_moved_out_of_the_results(self):
        # `-s`: a verdict.json that is there and empty, which a harness killed between
        # opening and writing it leaves, is no verdict either (#98, AC11).
        text = recipe("matrix")
        self.assertIn(
            'if [ -d "$item" ] && [ ! -s "$item/verdict.json" ]; then dest="$out.incomplete"; ',
            text,
        )
        self.assertIn('mv "$item" "$dest/$name" || moved=1; ', text)
        # Only what this shard unpacked is ever classified.
        self.assertNotRegex(text, r'for \w+ in "\$out"')

    def test_the_recipe_never_ends_with_status_1_of_its_own(self):
        # Status 1 is the harness's alone: a run off its expectation, or failed. What the recipe
        # itself can fail at ends with 2 (a prefix used already) or 3.
        text = recipe("matrix")
        self.assertNotRegex(text, r"exit 1\b")
        self.assertNotRegex(text, r"status=1\b")
        self.assertIn("--wait-timeout 180; } || status=3; ", text)
        self.assertIn("[ $status -ne 0 ] || status=3 ;; esac; ", text)
        self.assertRegex(text, r"remains\" \|\| exit 3; exit \$status")


class BenchTarget(unittest.TestCase):
    """`make bench` (ticket 4c.1, #16, AC1 and AC3): the benchmark of the fix's per-call
    overhead in the runner of a stack of its own, by the rules of `make matrix`.
    docker/tests/test_makefile.py runs it against a stub `docker`."""

    def test_compose_commands_name_an_eoa_project_and_the_deploy_file(self):
        lines = compose_lines(recipe("bench"))
        self.assertTrue(lines)
        for line in lines:
            with self.subTest(line=line):
                self.assertRegex(
                    line, r"docker compose -p eoa-[a-z0-9][a-z0-9_-]* -f deploy/compose\.yaml "
                )

    def test_the_stack_is_the_benchmarks_own_named_after_the_session(self):
        # Apart from the stack of `make it` and from every shard's of `make matrix`.
        text = recipe("bench", "IT_ID=s42")
        for line in compose_lines(text):
            self.assertIn("-p eoa-bench-s42 ", line)
        self.assertIn("label=com.docker.compose.project=eoa-bench-s42", text)

    def test_bench_runs_the_bench_role_with_the_prefix_and_no_count(self):
        # The counts are the benchmark's own, 5 repetitions of 200 calls: no variable of make
        # names another, so `make bench` is always the whole benchmark.
        text = recipe("bench", "RUN_PREFIX=p1", "CALLS=3", "REPETITIONS=1", "BENCH_CALLS=3")
        run = ' exec -T runner /app/docker/entrypoint.sh bench --prefix "$prefix" || status=$?; '
        self.assertIn(run, text)
        self.assertNotIn("--calls", text)
        self.assertNotIn("--repetitions", text)
        self.assertIn('prefix="p1"; ', text)
        self.assertIn('[ -n "$prefix" ] || prefix="$(date -u +%Y%m%dT%H%M%SZ)"; ', text)

    def test_the_output_lands_under_experiments_bench_and_its_prefix(self):
        text = recipe("bench")
        self.assertIn('out="experiments/bench/$prefix"; ', text)
        self.assertIn(
            ' exec -T runner tar -C /tmp/eoa-harness/experiments/bench -cf - "$prefix" > ', text
        )
        # The summary moves last: a directory that holds a bench.csv holds the whole copy.
        self.assertIn('mv "$stage/$prefix/bench.csv" "$out/bench.csv"', text)

    def test_the_stack_is_built_started_checked_and_taken_down_whatever_the_outcome(self):
        text = recipe("bench")
        self.assertIn("docker build -f docker/Dockerfile -t eoa-app:", text)
        self.assertRegex(text, r" up --detach --wait\b")
        self.assertIn("docker image inspect --format '{{.Id}}' eoa-app:", text)
        self.assertIn("docker inspect --format '{{.Image}}' $containers", text)
        self.assertRegex(text, r"remains\" \|\| exit 3; exit \$status")

    def test_the_recipe_never_ends_with_status_1_of_its_own(self):
        # Status 1 is the benchmark's alone: a measurement that failed.
        text = recipe("bench")
        self.assertNotRegex(text, r"exit 1\b")
        self.assertNotRegex(text, r"status=1\b")

    def test_the_experiments_bench_directory_ignores_what_a_benchmark_leaves_in_it(self):
        # The output of `make bench` is no file of the repository: the directory ignores its
        # own content, so a benchmark leaves `git status` clean.
        ignore = (ROOT / "experiments" / "bench" / ".gitignore").read_text(encoding="utf-8")
        rules = [line for line in ignore.splitlines() if line and not line.startswith("#")]
        self.assertEqual(rules, ["*", "!.gitignore"])


def git_head():
    result = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    return result.stdout.strip() if result.returncode == 0 else ""


HEAD = git_head()
STALE = "0123456789abcdef0123456789abcdef01234567"
# Every target that builds or starts the image, which the commit names.
NAMED_BY_THE_COMMIT = (
    "image",
    "image-check",
    "unit",
    "check",
    "it-up",
    "it",
    "matrix",
    "cell",
    "bench",
)


def attempt(target, *variables, root=ROOT, **env):
    """`make -n <target>` with neither variable in the environment unless `env` sets it."""
    clean = {
        key: value
        for key, value in os.environ.items()
        if key not in ("EOA_GIT_SHA", "EOA_TAG", "MAKEFLAGS", "MAKELEVEL")
    }
    return subprocess.run(
        ["make", "--no-print-directory", "-n", "-C", str(root), target, *variables],
        capture_output=True,
        text=True,
        check=False,
        env=dict(clean, **env),
    )


@unittest.skipUnless(HEAD, "no git checkout here")
class CommitOfTheCheckout(unittest.TestCase):
    """EOA_GIT_SHA and EOA_TAG name the commit of the checkout (PR #93, review of 6382e1f).

    They were set with `?=`, so a variable left in the shell that calls make named another
    commit in every result. The Makefile now reads both from the checkout. A value given to
    it that names another commit is refused, wherever it comes from, for every target the
    commit names; one that agrees changes nothing. EOA_TAG on the command line stays: it names
    the local image and claims nothing, since each result carries the image's id."""

    CELL = "CELL=sync/none/T4"

    def test_the_commit_and_the_tag_are_read_from_the_checkout(self):
        self.assertIn(
            f"EOA_GIT_SHA={HEAD} EOA_TAG={HEAD[:12]} docker compose ", attempt("matrix").stdout
        )
        self.assertIn(f" -t eoa-app:{HEAD[:12]} ", attempt("image").stdout)

    def test_a_commit_that_is_not_the_checkouts_is_refused(self):
        for target in NAMED_BY_THE_COMMIT:
            for how, variables, env in (
                ("environment", (), {"EOA_GIT_SHA": STALE}),
                ("command line", (f"EOA_GIT_SHA={STALE}",), {}),
            ):
                with self.subTest(target=target, how=how):
                    result = attempt(target, self.CELL, *variables, **env)
                    self.assertEqual(result.returncode, 2, result.stdout)
                    self.assertEqual(result.stdout, "")
                    self.assertIn(f"EOA_GIT_SHA={STALE}", result.stderr)
                    self.assertIn(f"from the {how}", result.stderr)
                    self.assertIn(f"is not the commit of this checkout, {HEAD}", result.stderr)

    def test_a_short_form_of_the_commit_is_refused_too(self):
        # Only the whole commit agrees: versions.json records what the runner is given.
        result = attempt("matrix", EOA_GIT_SHA=HEAD[:12])
        self.assertEqual(result.returncode, 2, result.stdout)

    def test_a_tag_of_the_environment_that_is_not_the_checkouts_is_refused(self):
        for target in NAMED_BY_THE_COMMIT:
            with self.subTest(target=target):
                result = attempt(target, self.CELL, EOA_TAG="abc123")
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertEqual(result.stdout, "")
                self.assertIn("EOA_TAG=abc123 from the environment", result.stderr)
                self.assertIn(HEAD[:12], result.stderr)

    def test_values_that_agree_with_the_checkout_change_nothing(self):
        plain = attempt("matrix").stdout
        self.assertTrue(plain)
        for variables, env in (
            ((), {"EOA_GIT_SHA": HEAD, "EOA_TAG": HEAD[:12]}),
            ((f"EOA_GIT_SHA={HEAD}", f"EOA_TAG={HEAD[:12]}"), {}),
        ):
            with self.subTest(variables=variables, env=env):
                result = attempt("matrix", *variables, **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, plain)

    def test_a_tag_on_the_command_line_names_the_image_and_not_the_commit(self):
        result = attempt("matrix", "EOA_TAG=t1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(" -t eoa-app:t1 ", result.stdout)
        self.assertIn(f"EOA_GIT_SHA={HEAD} EOA_TAG=t1 docker compose ", result.stdout)

    def test_the_environment_cannot_take_the_makefiles_place(self):
        # `make -e` lets the environment override a Makefile's assignments.
        result = attempt("it-down", "-e", EOA_GIT_SHA=STALE, EOA_TAG="abc123")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"EOA_GIT_SHA={HEAD} EOA_TAG={HEAD[:12]} docker compose ", result.stdout)
        self.assertEqual(attempt("matrix", "-e", EOA_GIT_SHA=STALE).returncode, 2)

    def test_the_other_targets_are_never_refused_and_name_the_checkouts_commit(self):
        # A stack is taken down, and the gates run, whatever the shell exports.
        for target in ("it-down", "help", "lint", "docker-test", "coverage-threshold"):
            with self.subTest(target=target):
                result = attempt(target, EOA_GIT_SHA=STALE, EOA_TAG="abc123")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn(STALE, result.stdout)
                self.assertNotIn("abc123", result.stdout)
        down = attempt("it-down", EOA_GIT_SHA=STALE, EOA_TAG="abc123").stdout
        self.assertIn(f"EOA_GIT_SHA={HEAD} EOA_TAG={HEAD[:12]} docker compose ", down)


class CommitWithoutACheckout(unittest.TestCase):
    """Where there is no git checkout (a source archive, a job without git), the caller names
    the commit: EOA_GIT_SHA is then required, and the tag is that commit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "tree"
        self.root.mkdir()
        shutil.copy2(ROOT / "Makefile", self.root / "Makefile")
        # No repository above the copy is the copy's.
        self.git = {"GIT_CEILING_DIRECTORIES": self.tmp.name}

    def test_without_a_checkout_the_commit_must_be_given(self):
        result = attempt("it-up", root=self.root, **self.git)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertIn("no git checkout", result.stderr)
        self.assertIn("EOA_GIT_SHA", result.stderr)

    def test_without_a_checkout_the_given_commit_is_used(self):
        for how, variables, env in (
            ("environment", (), {"EOA_GIT_SHA": STALE}),
            ("command line", (f"EOA_GIT_SHA={STALE}",), {}),
        ):
            with self.subTest(how=how):
                result = attempt("it-up", *variables, root=self.root, **self.git, **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f" -t eoa-app:{STALE} ", result.stdout)
                self.assertIn(f"EOA_GIT_SHA={STALE} EOA_TAG={STALE} docker compose ", result.stdout)

    def test_without_a_checkout_a_value_that_is_no_commit_is_refused(self):
        for value in ("main", "abc123; echo x", "$(id)", "ABCDEF0", "0123456789abcdef"):
            with self.subTest(value=value):
                result = attempt("it-up", root=self.root, EOA_GIT_SHA=value, **self.git)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertEqual(result.stdout, "")
                self.assertIn("40 hexadecimal digits", result.stderr)

    def test_without_a_checkout_the_other_targets_still_run(self):
        result = attempt("help", root=self.root, **self.git)
        self.assertEqual(result.returncode, 0, result.stderr)


@unittest.skipUnless(shutil.which("git"), "no git here")
class CommitInsideAnotherCheckout(unittest.TestCase):
    """A source tree that is not itself a git checkout, unpacked inside one (ticket 4a.1,
    #98, AC1): `git rev-parse HEAD` answers there with the commit of the repository above,
    which is not the tree's. The Makefile takes the commit of a checkout only where its own
    directory is the top of that checkout; anywhere else the caller names the commit, as
    without a checkout."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.above = Path(self.tmp.name).resolve() / "above"
        self.root = self.above / "unpacked" / "tree"
        self.root.mkdir(parents=True)
        shutil.copy2(ROOT / "Makefile", self.root / "Makefile")
        # A repository of this test alone: no configuration of the host signs or names its
        # commit, and no repository above the temporary directory is looked at.
        self.git = {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_CEILING_DIRECTORIES": str(Path(self.tmp.name).resolve()),
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
        self.repository(self.above, "the checkout above")
        self.enclosing = self.head(self.root)

    def repository(self, directory, message):
        """Make `directory` the top of a repository with one commit, and give that commit."""
        directory.mkdir(parents=True, exist_ok=True)
        for command in (
            ("init", "--quiet"),
            ("commit", "--quiet", "--allow-empty", "-m", message),
        ):
            subprocess.run(
                ["git", "-C", str(directory), *command],
                check=True,
                capture_output=True,
                env=dict(self.clean(), **self.git),
            )
        return self.head(directory)

    def head(self, directory):
        return subprocess.run(
            ["git", "-C", str(directory), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            env=dict(self.clean(), **self.git),
        ).stdout.strip()

    @staticmethod
    def clean():
        return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

    def named_by_the_environment(self):
        """What a caller may export that names a repository or its work tree to git, each
        with a value that makes git answer in the tree as at the top of a checkout."""
        return (("GIT_DIR", str(self.above / ".git")), ("GIT_WORK_TREE", str(self.root)))

    def test_a_repository_the_environment_names_does_not_make_the_tree_a_checkout(self):
        # #98, AC7. With GIT_DIR exported by the caller, git takes the directory it runs in
        # as the top of that repository's work tree, wherever it is, and with GIT_WORK_TREE
        # it takes the one named: the tree then looked like the top of a checkout, and the
        # commit of the repository above was taken as the tree's. The Makefile asks git
        # without either, so the tree is judged by what it holds, and is still refused.
        for name, value in self.named_by_the_environment():
            for target in NAMED_BY_THE_COMMIT:
                with self.subTest(variable=name, target=target):
                    result = attempt(
                        target, "CELL=sync/none/T4", root=self.root, **self.git, **{name: value}
                    )
                    self.assertEqual(result.returncode, 2, result.stdout)
                    self.assertEqual(result.stdout, "")
                    self.assertIn("is not itself a git checkout", result.stderr)
                    self.assertIn(str(self.above), result.stderr)
                    self.assertIn("40 hexadecimal digits", result.stderr)
                    # The refusal says that the variable was there and was not read.
                    self.assertIn(name, result.stderr)
                    self.assertNotIn(self.enclosing, result.stderr)

    def test_a_tree_outside_every_checkout_is_refused_whatever_git_dir_names(self):
        # The same tree beside the repository, not inside it: no checkout at all, and
        # GIT_DIR alone made git answer there with that repository's commit.
        outside = Path(self.tmp.name).resolve() / "outside"
        outside.mkdir()
        shutil.copy2(ROOT / "Makefile", outside / "Makefile")
        git_dir = str(self.above / ".git")
        result = attempt("it-up", root=outside, **self.git, GIT_DIR=git_dir)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertIn("no git checkout", result.stderr)
        self.assertIn("GIT_DIR", result.stderr)
        self.assertNotIn(self.enclosing, result.stderr)
        # The commit the caller names is used there, as without the variable.
        result = attempt("it-up", root=outside, **self.git, GIT_DIR=git_dir, EOA_GIT_SHA=STALE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"EOA_GIT_SHA={STALE} EOA_TAG={STALE} docker compose ", result.stdout)
        self.assertNotIn(self.enclosing[:12], result.stdout)

    def test_the_top_of_a_checkout_reads_its_own_commit_whatever_git_dir_names(self):
        # A checkout's commit is its own also when the caller's GIT_DIR names another
        # repository, as a hook of that repository exports it.
        other = Path(self.tmp.name).resolve() / "other"
        foreign = self.repository(other, "another repository")
        self.assertNotEqual(foreign, self.enclosing)
        shutil.copy2(ROOT / "Makefile", self.above / "Makefile")
        result = attempt("it-up", root=self.above, **self.git, GIT_DIR=str(other / ".git"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"EOA_GIT_SHA={self.enclosing} EOA_TAG={self.enclosing[:12]} docker compose ",
            result.stdout,
        )
        self.assertNotIn(foreign[:12], result.stdout)

    def test_git_answers_in_the_tree_with_the_commit_of_the_checkout_above(self):
        # What the Makefile must not take: the tree has no commit of its own.
        self.assertRegex(self.enclosing, r"^[0-9a-f]{40}$")

    def test_a_commit_target_refuses_the_commit_of_the_enclosing_checkout(self):
        for target in NAMED_BY_THE_COMMIT:
            with self.subTest(target=target):
                result = attempt(target, "CELL=sync/none/T4", root=self.root, **self.git)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertEqual(result.stdout, "")
                self.assertNotIn(self.enclosing, result.stdout)
                self.assertIn("is not itself a git checkout", result.stderr)
                self.assertIn(str(self.above), result.stderr)
                self.assertIn("EOA_GIT_SHA", result.stderr)
                self.assertIn("40 hexadecimal digits", result.stderr)

    def test_the_commit_the_caller_names_is_used_and_never_the_enclosing_one(self):
        for how, variables, env in (
            ("environment", (), {"EOA_GIT_SHA": STALE}),
            ("command line", (f"EOA_GIT_SHA={STALE}",), {}),
        ):
            with self.subTest(how=how):
                result = attempt("it-up", *variables, root=self.root, **self.git, **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f" -t eoa-app:{STALE} ", result.stdout)
                self.assertIn(f"EOA_GIT_SHA={STALE} EOA_TAG={STALE} docker compose ", result.stdout)
                self.assertNotIn(self.enclosing, result.stdout)
                self.assertNotIn(self.enclosing[:12], result.stdout)

    def test_the_other_targets_still_run_and_name_no_enclosing_commit(self):
        for target in ("help", "it-down"):
            with self.subTest(target=target):
                result = attempt(target, root=self.root, **self.git)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn(self.enclosing, result.stdout)
                self.assertNotIn(self.enclosing[:12], result.stdout)

    def test_the_top_of_a_checkout_is_still_read(self):
        # The same Makefile at the top of the repository above takes that commit.
        shutil.copy2(ROOT / "Makefile", self.above / "Makefile")
        result = attempt("it-up", root=self.above, **self.git)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"EOA_GIT_SHA={self.enclosing} EOA_TAG={self.enclosing[:12]} docker compose ",
            result.stdout,
        )


# A `docker` with an image store: `image inspect` finds what STUB_STORE lists, for the platform
# STUB_HELD, and `pull` adds to it, but for its first STUB_PULL_FAILS calls, which fail as the
# registry did on the laptop of #188. STUB_NO_SERVER: no daemon answers.
STORE_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_LOG"
for last in "$@"; do :; done
case "$*" in
  "version "*)
    if [ -n "${STUB_NO_SERVER:-}" ]; then
      echo "Cannot connect to the Docker daemon" >&2; exit 1
    fi
    echo linux/arm64 ;;
  "image inspect "*)
    if ! grep -qxF -- "$last" "$STUB_STORE"; then
      echo "Error response from daemon: No such image: $last" >&2; exit 1
    fi
    echo "${STUB_HELD:-linux/arm64}" ;;
  "pull "*)
    if [ "$(grep -c '^pull ' "$STUB_LOG")" -le "${STUB_PULL_FAILS:-0}" ]; then
      echo "Error response from daemon: failed to resolve \\"$last\\": $last: not found" >&2
      exit 1
    fi
    printf '%s\\n' "$last" >> "$STUB_STORE" ;;
esac
"""


class TheFirstBuild(unittest.TestCase):
    """`make image` pulls the base images that are missing, and tries again when a pull fails
    (ticket 5b.2, #188): a registry that answers "not found" once does not end the first start."""

    TRIES = 3
    BUILD = "build -f docker/Dockerfile -t eoa-app:stub ."

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "bin").mkdir()
        docker = self.dir / "bin" / "docker"
        docker.write_text(STORE_STUB, encoding="utf-8")
        docker.chmod(0o755)
        self.log = self.dir / "docker.log"
        self.store = self.dir / "store"
        self.store.write_text("", encoding="utf-8")
        text = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
        # The two images docker/Dockerfile names, in the order its stages take them.
        self.bases = [
            re.search(rf"^ARG {name}=(\S+@sha256:[0-9a-f]{{64}})$", text, re.M).group(1)
            for name in ("UV_IMAGE", "PYTHON_IMAGE")
        ]

    def image(self, *variables, root=ROOT, **env):
        """`make image` against the stub: its result, and the docker commands it ran."""
        kept = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("EOA_", "PULL_", "DOCKER_", "MAKE"))
        }
        command = ["make", "--no-print-directory", "-C", str(root), "image", "EOA_TAG=stub"]
        result = subprocess.run(
            [*command, f"PULL_TRIES={self.TRIES}", "PULL_WAIT=0", *variables],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            env={
                **kept,
                "PATH": f"{self.dir / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "STUB_LOG": str(self.log),
                "STUB_STORE": str(self.store),
                **env,
            },
        )
        return result, self.log.read_text(encoding="utf-8").splitlines()

    @staticmethod
    def pulls(calls):
        return [call for call in calls if call.startswith("pull ")]

    def test_each_base_image_is_pulled_by_its_digest_before_the_build(self):
        result, calls = self.image()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pulls(calls), [f"pull {base}" for base in self.bases])
        self.assertEqual(calls[-1], self.BUILD)
        # An image that is not here yet is no error to show to a reader.
        self.assertNotIn("No such image", result.stdout + result.stderr)

    def test_the_references_are_the_dockerfiles_own(self):
        # Written nowhere else: another pin in the Dockerfile is the one that is pulled.
        for name in ("Makefile", "docker/pull.sh"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("sha256:5b5f", text)
            self.assertNotIn("astral-sh", text)
        root = self.dir / "tree"
        (root / "docker").mkdir(parents=True)
        shutil.copy2(ROOT / "Makefile", root / "Makefile")
        shutil.copy2(ROOT / "docker" / "pull.sh", root / "docker" / "pull.sh")
        one, other = (f"registry.invalid/{name}@sha256:{name[0] * 64}" for name in ("a", "b"))
        (root / "docker" / "Dockerfile").write_text(
            f"ARG ONE={one}\nFROM ${{ONE}} AS first\nARG ONE\nFROM first AS second\n"
            f"FROM {other} as third\nFROM ${{ONE}}\nCOPY --from=first /a /b\n",
            encoding="utf-8",
        )
        git = {"GIT_CEILING_DIRECTORIES": str(self.dir), "EOA_GIT_SHA": STALE}
        result, calls = self.image(root=root, **git)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pulls(calls), [f"pull {one}", f"pull {other}"])

    def test_an_image_without_a_digest_is_refused_before_any_pull(self):
        root = self.dir / "tree"
        (root / "docker").mkdir(parents=True)
        shutil.copy2(ROOT / "Makefile", root / "Makefile")
        shutil.copy2(ROOT / "docker" / "pull.sh", root / "docker" / "pull.sh")
        git = {"GIT_CEILING_DIRECTORIES": str(self.dir), "EOA_GIT_SHA": STALE}
        for line in ("FROM python:3.12", "FROM ${NEVER_GIVEN}", "FROM --platform=linux/amd64 x"):
            with self.subTest(line):
                self.log.unlink(missing_ok=True)
                (root / "docker" / "Dockerfile").write_text(line + "\n", encoding="utf-8")
                result, calls = self.image(root=root, **git)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.pulls(calls), [])
                self.assertNotIn(self.BUILD, calls)
                self.assertIn("docker/Dockerfile", result.stderr)

    def test_a_pull_that_fails_once_is_tried_again_and_the_build_goes_on(self):
        result, calls = self.image(STUB_PULL_FAILS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        first, second = self.bases
        self.assertEqual(self.pulls(calls), [f"pull {each}" for each in (first, first, second)])
        self.assertEqual(calls[-1], self.BUILD)
        self.assertIn(f"try 1 of {self.TRIES}", result.stderr)

    def test_a_pull_that_always_fails_stops_before_any_build_and_says_what_to_do(self):
        result, calls = self.image(STUB_PULL_FAILS="99")
        self.assertNotEqual(result.returncode, 0)
        base = self.bases[0]
        self.assertEqual(self.pulls(calls), [f"pull {base}"] * self.TRIES)
        self.assertNotIn(self.BUILD, calls)
        # Docker's own error, whole.
        said = f'Error response from daemon: failed to resolve "{base}": {base}: not found'
        self.assertIn(said, result.stderr.splitlines())
        # The last line but make's own.
        last = [line for line in result.stderr.splitlines() if not line.startswith("make")][-1]
        for words in (base, "3 tries", "check the network and run the same command again"):
            self.assertIn(words, last)
        # 3: nothing was started, as NEED_BUILDX says it.
        self.assertRegex(result.stderr, r"(?m)^make: \*\*\* .* Error 3$")

    def test_base_images_that_are_here_need_no_pull(self):
        self.store.write_text("\n".join(self.bases) + "\n", encoding="utf-8")
        result, calls = self.image(STUB_PULL_FAILS="99")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pulls(calls), [])
        self.assertEqual(calls[-1], self.BUILD)
        self.assertEqual(
            [call.split()[-1] for call in calls if call.startswith("image inspect ")], self.bases
        )

    def test_an_image_that_is_here_for_another_platform_is_pulled(self):
        # The digest names an index of several platforms, and the store may hold another one.
        self.store.write_text("\n".join(self.bases) + "\n", encoding="utf-8")
        _, calls = self.image(STUB_HELD="linux/amd64")
        self.assertEqual(self.pulls(calls), [f"pull {base}" for base in self.bases])
        # What `docker build` builds for is what counts: the caller may have named it.
        for asked in ("linux/amd64", "linux/x86_64"):
            with self.subTest(asked):
                self.log.unlink()
                _, calls = self.image(STUB_HELD="linux/amd64", DOCKER_DEFAULT_PLATFORM=asked)
                self.assertEqual(self.pulls(calls), [])

    def test_a_docker_that_does_not_answer_is_named_and_the_network_is_not_blamed(self):
        result, calls = self.image(STUB_NO_SERVER="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.pulls(calls), [])
        self.assertNotIn(self.BUILD, calls)
        self.assertIn("Cannot connect to the Docker daemon", result.stderr)
        self.assertNotIn("network", result.stderr)

    def test_a_count_that_is_no_number_is_refused(self):
        for variable in ("PULL_TRIES=", "PULL_TRIES=0", "PULL_TRIES=x", "PULL_WAIT=x"):
            with self.subTest(variable):
                self.log.unlink(missing_ok=True)
                result, calls = self.image(variable, STUB_PULL_FAILS="99")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.pulls(calls), [])
                self.assertIn("PULL_TRIES", result.stderr)

    def test_the_tries_and_the_wait_are_named_once(self):
        text = (ROOT / "Makefile").read_text(encoding="utf-8")
        for name in ("PULL_TRIES", "PULL_WAIT"):
            self.assertEqual(len(re.findall(rf"^{name} \?= [1-9][0-9]*$", text, re.M)), 1, name)


class MatrixFile(unittest.TestCase):
    """experiments/matrix.yaml (ticket 3.2, AC2): the cells actually run.

    Checked here, on the checkout, against PyYAML: the harness reads the file with the standard
    library alone, as it does at run time. The image carries the same file
    (docker/Dockerfile.dockerignore), where tests/unit/harness/test_matrix_file.py pins it at
    the harness's default path."""

    FILE = ROOT / "experiments" / "matrix.yaml"
    DURABILITIES = ("exit", "async", "sync")
    FAULTS = ("none", "T2", "T3", "T4", "T5", "T6")

    @classmethod
    def setUpClass(cls):
        cls.matrices = yaml.safe_load(cls.FILE.read_text(encoding="utf-8"))["matrices"]

    def harness(self, *args):
        result = subprocess.run(
            [sys.executable, "-m", "eoa.harness", *args, "--file", str(self.FILE)],
            capture_output=True,
            text=True,
            check=False,
            cwd=ROOT,
            env=dict(os.environ, PYTHONPATH=str(ROOT / "src")),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    FIXES = ("none", "client", "server", "both")
    SMOKE_FIX_CELLS = ("async/client/T4", "async/server/T4", "async/both/T4")

    def test_the_file_defines_baseline_full_and_smoke(self):
        self.assertEqual(sorted(self.matrices), ["baseline", "full", "smoke"])

    def test_full_is_every_durability_fix_and_fault_thirty_times(self):
        # Ticket 4c.2 (#17), AC1: the 72 cells of ADR 0007, Section 5, with baseline as its
        # cells without a fix, and no expectation: the matrix is the measurement.
        full = self.matrices["full"]
        self.assertEqual(
            full["cells"],
            [
                f"{durability}/{fix}/{fault}"
                for durability in self.DURABILITIES
                for fix in self.FIXES
                for fault in self.FAULTS
            ],
        )
        self.assertEqual(len(full["cells"]), 72)
        self.assertEqual((full["runs"], full["shards"]), (30, 10))
        self.assertNotIn("expect", full)
        self.assertEqual(
            [cell for cell in full["cells"] if "/none/" in cell], self.matrices["baseline"]["cells"]
        )

    def test_baseline_is_every_durability_and_fault_without_a_fix_thirty_times(self):
        baseline = self.matrices["baseline"]
        self.assertEqual(
            baseline["cells"],
            [
                f"{durability}/none/{fault}"
                for durability in self.DURABILITIES
                for fault in self.FAULTS
            ],
        )
        self.assertEqual(len(baseline["cells"]), 18)
        self.assertEqual(baseline["runs"], 30)
        self.assertNotIn("expect", baseline)

    def test_smoke_is_five_cells_of_baseline_and_one_per_fix_three_times(self):
        # Ticket 4c.2 (#17), AC2: the five cells without a fix are unchanged, and each fix
        # value has one cell, the crash at T4 under async.
        smoke = self.matrices["smoke"]
        self.assertEqual(len(smoke["cells"]), 8)
        self.assertEqual(len(set(smoke["cells"])), 8)
        self.assertLessEqual(set(smoke["cells"]), set(self.matrices["full"]["cells"]))
        without_a_fix = [cell for cell in smoke["cells"] if "/none/" in cell]
        self.assertEqual(len(without_a_fix), 5)
        self.assertLessEqual(set(without_a_fix), set(self.matrices["baseline"]["cells"]))
        self.assertEqual(smoke["cells"][5:], list(self.SMOKE_FIX_CELLS))
        self.assertEqual(smoke["runs"], 3)
        for cell in ("sync/none/none", "sync/none/T4"):
            self.assertIn(cell, smoke["cells"])

    def test_smoke_expects_what_adr_0002_and_adr_0007_established(self):
        # No duplicate without a fault, one duplicate charge in every run that crashes at T4
        # (ticket 3.2, AC6); the T5 expectations are those tests/integration/
        # test_w1_faults.py asserts; T3 is the duplicate plan Section 4.3 predicts, a charge
        # sent again in the same worker, so without a restart. With a fix, the crash at T4
        # leaves one charge and one email (ADR 0007, Section 5): no duplicate, and the restart
        # of the cell without a fix.
        expected = self.matrices["smoke"]["expect"]
        self.assertEqual(set(expected), set(self.matrices["smoke"]["cells"]))
        charges = {
            cell: stated["duplicates"]["payments.charge"] for cell, stated in expected.items()
        }
        self.assertEqual(
            charges,
            {
                "sync/none/none": 0,
                "sync/none/T4": 1,
                "exit/none/T5": 1,
                "async/none/T5": 0,
                "async/none/T3": 1,
                "async/client/T4": 0,
                "async/server/T4": 0,
                "async/both/T4": 0,
            },
        )
        for cell, stated in expected.items():
            with self.subTest(cell=cell):
                # The duplicate is named by its tool and is never an email; a duplicate charge
                # is a belief mismatch; only T3 duplicates without a restart.
                self.assertEqual(stated["duplicates"]["email.send"], 0)
                self.assertIs(stated["belief_mismatch"], charges[cell] == 1)
                fault = cell.rsplit("/", 1)[1]
                self.assertEqual(stated["restarts"], 1 if fault in ("T4", "T5") else 0)

    def test_the_harness_reads_the_file_as_pyyaml_does(self):
        for name, matrix in self.matrices.items():
            with self.subTest(matrix=name):
                shown = json.loads(self.harness("show", name))
                self.assertEqual(shown["name"], name)
                self.assertEqual(shown["cells"], matrix["cells"])
                self.assertEqual(
                    (shown["runs"], shown["shards"]), (matrix["runs"], matrix["shards"])
                )
                self.assertEqual(shown["total_runs"], matrix["runs"] * len(matrix["cells"]))
                self.assertEqual(shown["expect"], matrix.get("expect", {}))

    def test_the_matrices_have_540_2160_and_24_runs(self):
        self.assertEqual(json.loads(self.harness("show", "baseline"))["total_runs"], 540)
        self.assertEqual(json.loads(self.harness("show", "full"))["total_runs"], 2160)
        self.assertEqual(json.loads(self.harness("show", "smoke"))["total_runs"], 24)

    def test_the_shards_the_file_names_split_each_matrix_whole(self):
        for name, matrix in self.matrices.items():
            count = matrix["shards"]
            whole = self.harness("list", name, "--prefix", "p1").splitlines()
            shards = [
                self.harness(
                    "list", name, "--prefix", "p1", "--shard", f"{index}/{count}"
                ).splitlines()
                for index in range(1, count + 1)
            ]
            with self.subTest(matrix=name):
                self.assertEqual(len(whole), matrix["runs"] * len(matrix["cells"]))
                self.assertEqual(sorted(run for shard in shards for run in shard), sorted(whole))
                self.assertEqual(len(set(whole)), len(whole))
                self.assertTrue(all(shards))

    def test_the_default_matrix_of_the_makefile_is_in_the_file(self):
        self.assertIn(" matrix baseline ", recipe("matrix"))
        self.assertIn("baseline", self.matrices)


if __name__ == "__main__":
    unittest.main()
