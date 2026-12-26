"""Checks of docker/allinone.sh: the all-in-one launcher of ticket 1.1 (ADR 0009).

The launcher itself runs in the built image (`make image-check`, the GB10 job of
`.github/workflows/eoa-ci.yml`); these checks pin what its roles are given.
"""

import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLINONE = ROOT / "docker" / "allinone.sh"
WORKFLOWS = (
    ROOT / ".github" / "workflows" / "eoa-ci.yml",
    ROOT / ".github" / "workflows" / "matrix.yml",
)

# The stub of `initdb`, `pg_ctl` and `python`: logs its name and arguments and starts nothing.
# As `python -m eoa.services.launch <command...>` it runs the command, as the launcher of the
# tool services does once both are healthy.
TOOL_STUB = """#!/bin/sh
name="$(basename "$0")"
printf '%s %s\\n' "${name}" "$*" >> "$STUB_LOG"
if [ "${name}" = python ]; then
  shift 2
  exec "$@"
fi
exit 0
"""

# The stub of entrypoint.sh beside the launcher: logs its arguments. As `agent-host launch
# <command...>` it runs the command, as eoa.runtime.launch does once the agent host is healthy;
# as a role it logs the Postgres it was given and ends with STUB_ROLE_STATUS.
ENTRYPOINT_STUB = """#!/bin/sh
printf 'entrypoint %s\\n' "$*" >> "$STUB_LOG"
if [ "${1:-} ${2:-}" = "agent-host launch" ]; then
  shift 2
  exec "$@"
fi
printf 'given %s %s\\n' "${EOA_PG_DSN:-unset}" "${PGPORT:-unset}" >> "$STUB_LOG"
exit "${STUB_ROLE_STATUS:-0}"
"""

PGPORT = "5499"
DSN = f"postgresql://postgres@127.0.0.1:{PGPORT}/postgres"

# What the launcher starts for a role of the whole stack, in this order (ticket #73, AC2):
# Postgres, the tool services (payments and email, eoa.services.launch), the agent host
# (eoa.runtime.launch), the role; Postgres is stopped last.
WHOLE_STACK = ["initdb", "pg_ctl start", "services", "agent-host", "role", "pg_ctl stop"]

# The roles the measurements run on, with the arguments CI gives them (eoa-ci.yml, matrix.yml,
# and bench.yml, which gives `bench` none: the full counts are the benchmark's own, ticket
# 4c.1, #16).
MEASURING = (
    ("it", "-rs"),
    ("matrix", "smoke"),
    ("matrix", "baseline", "--shard", "1/2"),
    ("bench",),
    ("bench", "--calls", "5", "--repetitions", "2"),
)


class Launcher(unittest.TestCase):
    """Runs of a copy of allinone.sh beside a stub entrypoint, with stub processes on PATH."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        for name in ("initdb", "pg_ctl", "python"):
            self.executable(bin_dir / name, TOOL_STUB)
        docker = self.root / "app" / "docker"
        docker.mkdir(parents=True)
        self.launcher = docker / "allinone.sh"
        shutil.copy2(ALLINONE, self.launcher)
        self.entrypoint = docker / "entrypoint.sh"
        self.executable(self.entrypoint, ENTRYPOINT_STUB)
        self.base = self.root / "allinone"
        self.log = self.root / "calls.log"
        kept = {
            name: value
            for name, value in os.environ.items()
            if not name.startswith(("EOA_", "PG", "STUB_"))
        }
        self.env = dict(
            kept,
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            STUB_LOG=str(self.log),
            EOA_ALLINONE_DIR=str(self.base),
            EOA_ALLINONE_PGPORT=PGPORT,
        )

    @staticmethod
    def executable(path, text):
        path.write_text(text, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def launch(self, *args, **env):
        result = subprocess.run(
            ["bash", str(self.launcher), *args],
            capture_output=True,
            text=True,
            env=dict(self.env, **env),
            check=False,
            cwd=self.root,
        )
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return result, calls

    def events(self, calls):
        """What the launcher started, in order, and the lines the role's stub logged."""
        started, role, given = [], [], []
        for call in calls:
            program, _, arguments = call.partition(" ")
            if program == "initdb":
                started.append("initdb")
            elif program == "pg_ctl":
                started.append(f"pg_ctl {arguments.split()[-1]}")
            elif program == "python":
                self.assertEqual(arguments.split()[:2], ["-m", "eoa.services.launch"], call)
                started.append("services")
            elif program == "entrypoint" and arguments.startswith("agent-host launch "):
                started.append("agent-host")
            elif program == "entrypoint":
                started.append("role")
                role.append(arguments)
            else:
                self.assertEqual(program, "given", call)
                given.append(arguments)
        return started, role, given


class WholeStackRoles(Launcher):
    """AC2 of ticket #73: `it` and `matrix` start what they started before it, in that order."""

    def test_the_measuring_roles_start_the_whole_stack_in_order(self):
        for args in MEASURING:
            with self.subTest(args=args):
                self.log.unlink(missing_ok=True)
                shutil.rmtree(self.base, ignore_errors=True)
                result, calls = self.launch(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                started, role, given = self.events(calls)
                self.assertEqual(started, WHOLE_STACK)
                self.assertEqual(role, [" ".join(args)])
                self.assertEqual(given, [f"{DSN} {PGPORT}"])

    def test_the_measuring_roles_are_wrapped_by_the_services_then_the_agent_host(self):
        # The one command line that starts everything after Postgres: the services' launcher
        # runs the agent host's launcher, which runs the role.
        _, calls = self.launch("it", "-rs")
        wrapped = f"{self.entrypoint} agent-host launch {self.entrypoint} it -rs"
        self.assertIn(f"python -m eoa.services.launch {wrapped}", calls)
        self.assertIn(f"entrypoint agent-host launch {self.entrypoint} it -rs", calls)

    def test_postgres_is_a_fresh_cluster_on_the_loopback_for_the_measuring_roles(self):
        _, calls = self.launch("matrix", "smoke")
        pgdata = f"--pgdata={self.base}/pgdata"
        self.assertEqual(
            calls[0],
            f"initdb {pgdata} --username=postgres --auth-local=trust --auth-host=trust "
            "--encoding=UTF8 --locale=C.UTF-8",
        )
        self.assertEqual(
            calls[1],
            f"pg_ctl {pgdata} --log={self.base}/postgres.log --wait --timeout=60 "
            f"--options=-c listen_addresses=127.0.0.1 -c port={PGPORT} "
            f"-c unix_socket_directories={self.base} start",
        )
        self.assertEqual(calls[-1], f"pg_ctl {pgdata} --mode=fast --wait stop")

    def test_a_failed_measuring_role_fails_the_launcher_and_postgres_is_stopped(self):
        result, calls = self.launch("it", STUB_ROLE_STATUS="3")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(self.events(calls)[0], WHOLE_STACK)

    def test_a_cluster_directory_that_exists_refuses_the_measuring_roles(self):
        self.base.mkdir()
        result, calls = self.launch("it")
        self.assertEqual(result.returncode, 1)
        self.assertIn("exists already", result.stderr)
        self.assertEqual(calls, [])


# What each role of docker/entrypoint.sh starts under the launcher (ticket #73, AC1). A role
# that uses neither the services nor the agent host starts only what it needs: `hello` reaches
# Postgres and nothing else, and `versions`, `check` and `unit` reach nothing. Every other role
# keeps the whole stack, as before the ticket: the measuring roles, `runner` (any command
# beside the stack), and the roles of the Compose services, which nothing runs under this
# launcher.
POSTGRES_ALONE = ["initdb", "pg_ctl start", "role", "pg_ctl stop"]
NOTHING = ["role"]
STARTS = {
    "postgres": WHOLE_STACK,
    "service": WHOLE_STACK,
    "agent-host": WHOLE_STACK,
    "app": WHOLE_STACK,
    "runner": WHOLE_STACK,
    "allinone": WHOLE_STACK,
    "hello": POSTGRES_ALONE,
    "it": WHOLE_STACK,
    "bench": WHOLE_STACK,
    "matrix": WHOLE_STACK,
    "versions": NOTHING,
    "check": NOTHING,
    "unit": NOTHING,
}
NO_PROCESS = tuple(role for role, starts in STARTS.items() if starts == NOTHING)

ENTRYPOINT_ROLES = re.compile(r"unknown role '\$\{role\}' \(([^)]*)\)")


class ProcessesPerRole(Launcher):
    """AC1 of ticket #73: a role starts only the processes it needs."""

    def test_every_role_of_the_entrypoint_has_its_processes_stated(self):
        # A role added to the entrypoint is decided here before it runs under the launcher.
        entrypoint = (ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
        (roles,) = ENTRYPOINT_ROLES.findall(entrypoint)
        self.assertEqual(roles.split(", "), list(STARTS))

    def test_each_role_starts_its_processes_and_no_other(self):
        for role, starts in STARTS.items():
            with self.subTest(role=role):
                self.log.unlink(missing_ok=True)
                shutil.rmtree(self.base, ignore_errors=True)
                result, calls = self.launch(role, "argument")
                self.assertEqual(result.returncode, 0, result.stderr)
                started, ran, _ = self.events(calls)
                self.assertEqual(started, starts)
                self.assertEqual(ran, [f"{role} argument"])

    def test_a_role_the_entrypoint_does_not_know_keeps_the_whole_stack(self):
        # The default is the whole stack, so a role missing from the launcher's lists loses
        # time, never a process it needs.
        _, calls = self.launch("no-such-role")
        self.assertEqual(self.events(calls)[0], WHOLE_STACK)

    def test_hello_is_the_default_role_and_reaches_postgres_alone(self):
        for args in ((), ("hello",)):
            with self.subTest(args=args):
                self.log.unlink(missing_ok=True)
                shutil.rmtree(self.base, ignore_errors=True)
                result, calls = self.launch(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                started, ran, given = self.events(calls)
                self.assertEqual(started, POSTGRES_ALONE)
                self.assertEqual(ran, ["hello"])
                self.assertEqual(given, [f"{DSN} {PGPORT}"])

    def test_a_failed_hello_fails_the_launcher_and_postgres_is_stopped(self):
        result, calls = self.launch("hello", STUB_ROLE_STATUS="3")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(self.events(calls)[0], POSTGRES_ALONE)

    def test_a_role_without_processes_gets_no_cluster_and_no_postgres_address(self):
        for role in NO_PROCESS:
            with self.subTest(role=role):
                self.log.unlink(missing_ok=True)
                result, calls = self.launch(role)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.events(calls)[2], ["unset unset"])
                self.assertFalse(self.base.exists(), "no cluster directory for this role")

    def test_a_role_without_processes_runs_beside_an_earlier_cluster_directory(self):
        # It uses no cluster, so the directory of an earlier run in the container is no
        # reason to refuse it.
        self.base.mkdir()
        for role in NO_PROCESS:
            with self.subTest(role=role):
                self.log.unlink(missing_ok=True)
                result, calls = self.launch(role)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.events(calls)[0], NOTHING)
                self.assertEqual(list(self.base.iterdir()), [])

    def test_a_role_without_processes_ends_the_launcher_with_its_status(self):
        for role in NO_PROCESS:
            with self.subTest(role=role):
                self.log.unlink(missing_ok=True)
                result, calls = self.launch(role, STUB_ROLE_STATUS="3")
                self.assertEqual(result.returncode, 3)
                self.assertEqual(self.events(calls)[0], NOTHING)


NEEDS_BRANCH = re.compile(r'^if \[ "\$\{needs\}" = (\w+) \]; then$')
ENTRYPOINT_CALL = re.compile(r'^\s*(exec )?"\$\{here\}/entrypoint\.sh"')


def direct_entrypoint_calls(text):
    """Each line of the launcher that calls the entrypoint directly, at any indentation, with
    the branch of `needs` it is in: `nothing` or `postgres` between that branch's `if` and the
    `fi` that closes it at the start of a line, None anywhere else."""
    branch, calls = None, []
    for line in text.splitlines():
        opened = NEEDS_BRANCH.match(line)
        if opened:
            branch = opened.group(1)
        elif line == "fi":
            branch = None
        elif ENTRYPOINT_CALL.match(line):
            calls.append((branch, line.strip()))
    return calls


def calls_outside_the_role_branches(text):
    """The launcher's lines that call the entrypoint directly outside a branch of `needs`."""
    return [line for branch, line in direct_entrypoint_calls(text) if branch is None]


class AllInOne(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = ALLINONE.read_text(encoding="utf-8")

    def test_the_integration_dsn_names_the_launcher_postgres(self):
        # tests/integration/test_langgraph_facts.py skips without EOA_PG_DSN.
        self.assertRegex(
            self.text,
            re.compile(
                r'^export EOA_PG_DSN="\$\{EOA_PG_DSN:-'
                r'postgresql://postgres@127\.0\.0\.1:\$\{port\}/postgres\}"$',
                re.M,
            ),
        )

    def test_the_dsn_is_exported_after_postgres_started(self):
        self.assertLess(
            self.text.index("trap stop_postgres EXIT"), self.text.index("export EOA_PG_DSN=")
        )

    # The tool services of ticket 2.1: eoa.services.launch starts payments and email beside
    # Postgres, waits for their health checks, exports EOA_PAYMENTS_URL and EOA_EMAIL_URL to
    # the role, and stops them when it ends (tests/unit/services/test_service_launch.py).
    LAUNCH = re.compile(
        r'^python -m eoa\.services\.launch "\$\{here\}/entrypoint\.sh" "\$@"$', re.M
    )

    def test_the_whole_stack_runs_the_role_through_the_services_launcher(self):
        self.assertRegex(self.text, self.LAUNCH)

    def test_the_entrypoint_is_called_directly_only_in_the_branches_of_the_lighter_roles(self):
        # Since ticket #73 the roles that need nothing, or Postgres alone, call the entrypoint
        # themselves, each in its branch of `needs`; every other role reaches it through the
        # services' launcher, so no direct call stands outside those two branches.
        calls = direct_entrypoint_calls(self.text)
        self.assertEqual([branch for branch, _ in calls], ["nothing", "postgres"])
        self.assertEqual(calls_outside_the_role_branches(self.text), [])

    # Ticket #53, AC4: the check above must fail on a launcher that calls the entrypoint
    # directly anywhere but in the branches of the roles that need less than the whole stack.
    # Each case is the launcher's own text with one such call put in.
    def mutated(self, old, new):
        self.assertEqual(self.text.count(old), 1, old)
        return self.text.replace(old, new)

    def test_a_direct_call_in_place_of_the_services_launcher_is_found(self):
        call = '"${here}/entrypoint.sh" "$@"'
        text = self.mutated('python -m eoa.services.launch "${here}/entrypoint.sh" "$@"', call)
        self.assertEqual(calls_outside_the_role_branches(text), [call])

    def test_an_indented_direct_call_in_the_default_role_block_is_found(self):
        call = '"${here}/entrypoint.sh" versions'
        text = self.mutated("  set -- hello\n", f"  set -- hello\n  {call}\n")
        self.assertEqual(calls_outside_the_role_branches(text), [call])

    def test_an_indented_direct_call_in_a_block_after_the_role_branches_is_found(self):
        call = 'exec "${here}/entrypoint.sh" "$@"'
        text = self.mutated(
            "trap stop_postgres EXIT\n", f"trap stop_postgres EXIT\nif true; then\n  {call}\nfi\n"
        )
        self.assertEqual(calls_outside_the_role_branches(text), [call])

    def test_the_services_start_once_their_ledger_dsn_is_exported(self):
        launch = self.LAUNCH.search(self.text)
        self.assertIsNotNone(launch)
        self.assertLess(self.text.index("export EOA_PG_DSN="), launch.start())

    # The agent host of ticket 2.3: the role runs through `entrypoint.sh agent-host launch`
    # (eoa.runtime.launch) inside the services' launcher, so the agent host starts once both
    # services are healthy, with their addresses, exports EOA_AGENT_HOST_URL to the role, and is
    # stopped before the services (tests/unit/runtime/test_agent_host.py).
    AGENT_HOST = re.compile(r'^set -- agent-host launch "\$\{here\}/entrypoint\.sh" "\$@"$', re.M)

    def test_the_role_runs_beside_the_agent_host(self):
        self.assertRegex(self.text, self.AGENT_HOST)

    def test_the_agent_host_wraps_the_role_after_its_default_and_inside_the_services(self):
        agent_host = self.AGENT_HOST.search(self.text)
        launch = self.LAUNCH.search(self.text)
        self.assertIsNotNone(agent_host)
        self.assertIsNotNone(launch)
        self.assertLess(self.text.index("set -- hello"), agent_host.start())
        self.assertLess(agent_host.start(), launch.start())

    # The harness of ticket 3.2: `allinone matrix <name>` runs a shard beside these processes.
    # The launcher passes its environment on, so the caller sets what the harness records.
    def test_the_header_names_the_matrix_role_and_what_the_caller_sets_for_it(self):
        header = self.text.split("set -euo pipefail")[0]
        self.assertRegex(header, r"allinone\.sh matrix <name>")
        for name in (
            "EOA_GIT_SHA",
            "EOA_IMAGE_ID",
            "EOA_RUN_PREFIX",
            "EOA_HARNESS_ROOT",
            "EOA_MATRIX_FILE",
        ):
            with self.subTest(name=name):
                self.assertIn(name, header)

    # The benchmark of ticket 4c.1 (#16): `allinone bench` times the calls beside these
    # processes. It reaches the services and Postgres, and the tables the agent host creates
    # at its start, so it is a role of the whole stack.
    def test_the_header_names_the_bench_role_and_what_the_caller_sets_for_it(self):
        header = self.text.split("set -euo pipefail")[0]
        self.assertRegex(header, r"(?m)^#   allinone\.sh bench \[--calls <n>\]")
        joined = re.sub(r"\s*\n#\s*", " ", header)
        role = joined.split("The third form ")[1].split("Environment: ")[0]
        for wanted in (
            "the entrypoint's `bench` role",
            "EOA_GIT_SHA",
            "EOA_IMAGE_ID",
            "EOA_RUN_PREFIX",
            "EOA_HARNESS_ROOT/experiments/bench/<prefix>/",
            "the intent table",
            "bench.csv",
        ):
            with self.subTest(wanted=wanted):
                self.assertIn(wanted, role)
        # The stack's roles are named where the header says which role starts what.
        self.assertRegex(joined, r"the whole stack: it, bench and matrix")

    def test_the_header_says_how_the_caller_gets_the_image_id(self):
        # The story of ticket 3.2: every result is tied to an image digest, which only the
        # caller can know. The Docker form is what `make matrix` runs; the buildah form is the
        # one ticket 3.3 (#75) verified on the GB10 runner (PR #95): 64 bare digits, to which
        # both workflows add `sha256:`.
        header = self.text.split("set -euo pipefail")[0]
        self.assertIn("docker image inspect --format '{{.Id}}' <image>", header)
        self.assertIn("`sha256:` and 64 hexadecimal digits", header)
        self.assertRegex(header, r"buildah inspect .*--type image --format '\{\{\.FromImageID\}\}'")
        self.assertIn("refuses to run without either", header)
        self.assertIn("image_id", header)
        joined = re.sub(r"\s*\n#\s*", " ", header)
        self.assertNotIn("to be verified", joined)
        self.assertNotIn("is expected to print", joined)
        self.assertIn("prints as the 64 digits alone", joined)
        self.assertIn("verified by ticket 3.3 on the GB10 runner, PR #95", joined)
        self.assertIn("the workflows add `sha256:`", joined)

    def test_both_workflows_read_the_image_id_as_the_header_says(self):
        # What the header states is what the callers run: the inspect form, and the prefix
        # added to a value of 64 hexadecimal digits and to no other.
        for workflow in WORKFLOWS:
            with self.subTest(workflow=workflow.name):
                text = workflow.read_text(encoding="utf-8")
                self.assertIn(
                    "sudo buildah inspect --storage-driver vfs --type image "
                    "--format '{{.FromImageID}}' \"${IMAGE}\"",
                    text,
                )
                self.assertIn('if [[ "${printed}" =~ ^[0-9a-f]{64}$ ]]; then', text)
                self.assertIn('image_id="sha256:${printed}"', text)

    def test_the_header_names_the_harness_statuses(self):
        header = self.text.split("set -euo pipefail")[0]
        self.assertRegex(header, r"1 when a run is off its cell's expectation or ended run_failed")
        self.assertIn("70 on an error of its own", header)

    def test_the_header_says_which_run_directories_the_caller_collects(self):
        # The rule binds the caller of `allinone matrix` (ticket 3.3, #75), which copies the
        # runs out itself: since PR #104 it copies every run directory and tells the ones
        # without a verdict apart afterwards. Such a directory is no result, and a prefix is
        # used once, as under `make matrix`.
        header = re.sub(r"\s*\n#\s*", " ", self.text.split("set -euo pipefail")[0])
        self.assertNotIn("collects only the run directories", header)
        self.assertIn(
            "copies every run directory of the shard, also one without a verdict.json", header
        )
        self.assertIn("tells them apart afterwards", header)
        self.assertIn("since PR #104", header)
        self.assertIn(
            "`python -m eoa.checker aggregate` refuses a directory that holds one", header
        )
        self.assertIn("A prefix is used once", header)
        self.assertIn("never over a run directory or an aggregate that is there already", header)

    def test_both_workflows_copy_every_run_directory_and_then_read_the_verdicts(self):
        # What the header states is what the callers run: the archive holds the whole runs
        # directory, and the verdicts are looked for in what arrived.
        for workflow in WORKFLOWS:
            with self.subTest(workflow=workflow.name):
                text = workflow.read_text(encoding="utf-8")
                archived = 'in_container tar -C "${RUNS_DIR}" -cf "${archive}" .'
                self.assertIn(archived, text)
                self.assertLess(
                    text.index(archived), text.index('for verdict in "${DEST}"/*/verdict.json; do')
                )

    def test_the_header_names_the_images_matrix_file_as_the_default(self):
        # `allinone matrix smoke` alone runs: the image carries the file, and nothing asks the
        # caller for it on standard input.
        header = self.text.split("set -euo pipefail")[0]
        self.assertIn("/app/experiments/matrix.yaml", header)
        self.assertNotIn("/dev/stdin", header)
        self.assertIn("matrix_sha256", header)

    def test_the_launcher_sets_none_of_the_harness_variables(self):
        body = self.text.split("set -euo pipefail")[1]
        self.assertNotRegex(body, r"EOA_(GIT_SHA|IMAGE_ID|RUN_PREFIX|HARNESS_ROOT|MATRIX_FILE)")

    def test_postgres_is_stopped_after_the_services(self):
        # No exec: the EXIT trap stops Postgres once the launcher has stopped the services.
        self.assertNotRegex(self.text, re.compile(r"^exec python -m eoa\.services\.launch", re.M))


if __name__ == "__main__":
    unittest.main()
