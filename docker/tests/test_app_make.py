"""The application's two commands, `make app-up` and `make app-down`, against a stand-in `docker`
(ticket 5.5, #169, AC5; ADR 0012, Section 7).

The stand-in notes each call and the password Compose would read, so the tests show that one is
made, that it is the same on a second start, and that it is never printed. No container is
started: the maintainer starts the real stack.

Run: make docker-test
"""

from __future__ import annotations

import re
import socket
import stat
import subprocess
import sys
import unittest
from pathlib import Path

import yaml
from test_makefile import BUILDX_CHECK, ROOT, StubDocker

# The first thing a start asks: whether Docker has its Compose plugin.
COMPOSE_CHECK = "compose -p eoa-app-stub version"
CLEAN = "app-down: eoa-app-stub is removed, with its accounts, its payments and its password"
SLOW = "app-up: starting; the first start can take several minutes on a slow disk"
STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_LOG"
previous=""
for argument in "$@"; do
  if [ "$previous" = "--env-file" ]; then cat "$argument" >> "$STUB_LOG.env"; fi
  previous="$argument"
done
seen="${EOA_PG_PASSWORD-unset}|${EOA_TAG-unset}|${EOA_APP_PORT-unset}"
printf '%s\\n' "$seen" >> "$STUB_LOG.seen"
if [ "$1" = build ]; then printf '%s\\n' "${DOCKER_BUILDKIT-unset}" >> "$STUB_LOG.buildkit"; fi
if [ -n "${STUB_FAIL:-}" ]; then
  case "$*" in
    *"$STUB_FAIL"*) sleep "${STUB_FAIL_AFTER:-0}"; echo "stub docker: $* fails" >&2; exit 1 ;;
  esac
fi
case "$*" in
  "ps -a "*) printf '%s' "${STUB_LEFT:-}" ;;
  "version --format {{.Server.Version}}") printf '%s\\n' "${STUB_ENGINE-29.1.3}" ;;
  "info "*) printf '%s\\n' "${STUB_INFO-8 16000000000}" ;;
  "ps --filter label=com.docker.compose.project=${STUB_PROJECT:-}"*)
    printf '%s\\n' "${STUB_PORTS-127.0.0.1:${EOA_APP_PORT:-8000}->8000/tcp}" ;;
esac
exit 0
"""
# What docker/machine.sh asks Docker (ticket 5b.3). The stand-in's engine is recent, has 8 CPUs
# and 16 GB, and says that the stack which is asked for already publishes the port: so no test
# depends on which ports are free on the host, but for those of the port check itself.
ENGINE = "version --format {{.Server.Version}}"
MACHINE = "info --format {{.NCPU}} {{.MemTotal}}"
WEB = (
    "ps --filter label=com.docker.compose.project=eoa-app-stub"
    " --filter label=com.docker.compose.service=web --format {{.Ports}}"
)


class AppStub(StubDocker):
    """The application's stand-in for `docker`, and `make` against it."""

    def setUp(self) -> None:
        super().setUp()
        docker = Path(self.tmp.name) / "bin" / "docker"
        docker.write_text(STUB, encoding="utf-8")
        self.secrets = Path(self.tmp.name) / "the app"
        self.env_file = self.secrets / "eoa-app-stub.env"
        for name in ("EOA_PG_PASSWORD", "EOA_APP_PORT"):
            self.env.pop(name, None)

    def app(self, target: str, fail: str = "", *variables: str, **env: str):
        return self.make(target, fail, f"APP_SECRETS={self.secrets}", *variables, **env)

    def read(self, suffix: str) -> list[str]:
        path = Path(f"{self.log}{suffix}")
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


class AppTargets(AppStub):
    # --- the start -------------------------------------------------------------------------------

    def test_app_up_builds_both_images_then_starts_the_stack_and_waits_for_it(self) -> None:
        result, calls = self.app("app-up")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 7, calls)
        # The checks, all of them before the first build; `calls` leaves ENGINE out.
        self.assertEqual(calls[:4], [COMPOSE_CHECK, BUILDX_CHECK, MACHINE, WEB])
        self.assertEqual(calls[4], "build -f docker/Dockerfile -t eoa-app:stub .")
        self.assertRegex(calls[5], r"^build .* -t eoa-llm:stub docker/llm$")
        self.assertEqual(
            calls[6],
            f"compose -p eoa-app-stub --env-file {self.env_file} -f deploy/compose.app.yaml"
            " up --detach --wait --wait-timeout 900",
        )
        self.assertIn("app: open http://127.0.0.1:8000 in a browser", result.lines)
        self.assertIn("app: stop and remove it with: make app-down IT_ID=stub", result.lines)

    def test_app_up_says_before_it_waits_that_a_first_start_can_take_minutes(self) -> None:
        # Once when the start succeeds; when it fails too, so the line comes before the wait;
        # and not when an image is not built, since nothing is then waited for.
        for fail, times in (("", 1), (" up --detach", 1), ("-t eoa-llm:stub", 0)):
            with self.subTest(fail):
                result, _ = self.app("app-up", fail=fail)
                self.assertEqual(result.lines.count(SLOW), times, result.stdout)

    def test_without_a_plugin_of_docker_nothing_is_built_and_the_plugin_is_named(self) -> None:
        for fail, asked, words in (
            (BUILDX_CHECK, [COMPOSE_CHECK, BUILDX_CHECK], "`docker buildx version` failed"),
            (COMPOSE_CHECK, [COMPOSE_CHECK], "Compose plugin (v2)"),
        ):
            with self.subTest(fail):
                self.log.unlink(missing_ok=True)
                result, calls = self.app("app-up", fail=fail)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls, asked)
                said = [each for each in result.stderr.splitlines() if words in each]
                self.assertEqual(len(said), 1, result.stderr)
                self.assertIn("README.md, Start the Application", said[0])
                self.assertFalse(self.env_file.exists())

    def test_both_images_are_built_with_buildkit_whatever_the_shell_or_docker_chose(self) -> None:
        # That the plugin is installed does not say that `docker build` uses it: the variable
        # does, and it goes before what the shell exports and what Docker is configured with.
        for exported in ({}, {"DOCKER_BUILDKIT": "0"}):
            with self.subTest(exported):
                Path(f"{self.log}.buildkit").unlink(missing_ok=True)
                self.env.pop("DOCKER_BUILDKIT", None)
                result, _ = self.app("app-up", **exported)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.read(".buildkit"), ["1", "1"])

    def test_the_readme_names_the_plugins_and_how_to_look_for_them(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        start = readme.partition("\n## Start the Application\n")[2].partition("\n## ")[0]
        needs = start.partition("make app-up")[0]
        for words in (
            "Buildx plugin",
            "Compose plugin (v2)",
            "docker buildx version",
            "docker compose version",
            "allowed to use Docker",
            "free disk space",
        ):
            with self.subTest(words):
                self.assertIn(words, needs)

    def test_the_port_is_the_one_named_to_make_or_by_the_shell(self) -> None:
        for given in ("command line", "environment"):
            with self.subTest(given):
                if given == "environment":
                    result, _ = self.app("app-up", EOA_APP_PORT="9100")
                else:
                    result, _ = self.app("app-up", "", "EOA_APP_PORT=9100")
                self.assertIn("app: open http://127.0.0.1:9100 in a browser", result.lines)
                self.assertTrue(self.read(".seen")[-1].endswith("|stub|9100"))

    def test_nothing_is_started_when_an_image_is_not_built(self) -> None:
        for image in ("eoa-app:stub", "eoa-llm:stub"):
            with self.subTest(image):
                self.log.unlink(missing_ok=True)
                result, calls = self.app("app-up", fail=f"-t {image}")
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse([call for call in calls if " up " in call], calls)

    def test_a_start_that_fails_says_how_to_read_the_logs_and_how_to_remove_it(self) -> None:
        result, calls = self.app("app-up", fail=" up --detach")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("docker compose -p eoa-app-stub logs", result.stderr)
        self.assertIn("make app-down IT_ID=stub", result.stderr)
        self.assertNotIn("app: open", result.stdout)
        # What there is to read is kept.
        self.assertFalse([call for call in calls if " down " in call], calls)

    # --- the password ----------------------------------------------------------------------------

    def password(self) -> str:
        (line,) = self.env_file.read_text(encoding="utf-8").splitlines()
        found = re.fullmatch(r"EOA_PG_PASSWORD=([0-9a-f]{64})", line)
        self.assertIsNotNone(found)
        return found.group(1)

    def test_the_first_start_makes_a_password_that_is_private_and_never_printed(self) -> None:
        result, calls = self.app("app-up")
        password = self.password()
        self.assertEqual(self.read(".env"), [f"EOA_PG_PASSWORD={password}"])
        self.assertEqual(stat.S_IMODE(self.env_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.secrets.stat().st_mode), 0o700)
        self.assertNotIn(password, result.stdout + result.stderr + "\n".join(calls))
        self.assertEqual(
            sorted(each.name for each in self.secrets.iterdir()),
            [".gitignore", "eoa-app-stub.env"],
        )

    def test_a_second_start_keeps_the_password_and_so_the_accounts(self) -> None:
        self.app("app-up")
        first = self.password()
        result, _ = self.app("app-up")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.password(), first)

    def test_two_stacks_have_two_passwords(self) -> None:
        self.app("app-up")
        self.app("app-up", "", "IT_ID=other")
        other = (self.secrets / "eoa-app-other.env").read_text(encoding="utf-8")
        self.assertNotIn(self.password(), other)

    def test_a_password_the_shell_exports_is_not_the_stack_s(self) -> None:
        result, _ = self.app("app-up", EOA_PG_PASSWORD="exported-by-mistake")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read(".seen")[-1], "unset|stub|8000")
        self.password()

    def test_without_random_bytes_nothing_is_started(self) -> None:
        od = Path(self.tmp.name) / "bin" / "od"
        od.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        od.chmod(0o755)
        result, calls = self.app("app-up")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.env_file.exists())
        self.assertFalse([call for call in calls if " up " in call], calls)

    def test_the_place_of_the_password_is_ignored_by_git(self) -> None:
        default = subprocess.run(
            ["make", "--no-print-directory", "-C", str(ROOT), "-n", "app-down", "EOA_TAG=stub"],
            capture_output=True,
            text=True,
            env=self.env,
            check=True,
        ).stdout
        self.assertIn('".eoa-app/eoa-app-local.env"', default)
        # The directory ignores itself, so the repository's .gitignore need not name it.
        self.app("app-up")
        self.assertEqual((self.secrets / ".gitignore").read_text(encoding="utf-8"), "*\n")
        subprocess.run(["git", "init", "-q", self.tmp.name], check=True, capture_output=True)
        status = subprocess.run(
            ["git", "-C", self.tmp.name, "status", "--short", "--untracked-files=all"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertNotIn("the app", status)

    # --- the stop --------------------------------------------------------------------------------

    def test_app_down_removes_the_stack_its_volumes_and_its_password(self) -> None:
        self.app("app-up")
        self.log.unlink()
        result, calls = self.app("app-down")
        self.assertEqual(result.returncode, 0, result.stderr)
        filters = "-q --filter label=com.docker.compose.project=eoa-app-stub"
        self.assertEqual(
            calls,
            [
                "compose -p eoa-app-stub -f deploy/compose.app.yaml"
                " down --volumes --remove-orphans",
                f"ps -a {filters}",
                f"network ls {filters}",
                f"volume ls {filters}",
            ],
        )
        self.assertIn(CLEAN, result.lines)
        self.assertFalse(self.env_file.exists())

    def test_app_down_needs_neither_the_password_nor_a_commit(self) -> None:
        # The password's file may be gone, and the shell may still name another commit.
        result, _ = self.app("app-down", EOA_GIT_SHA="0" * 40)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.env_file.exists())
        password, tag, _port = self.read(".seen")[0].split("|")
        self.assertNotIn(password, ("", "unset"))
        self.assertNotIn(tag, ("", "unset"))

    def test_app_down_fails_and_keeps_the_password_while_something_remains(self) -> None:
        self.app("app-up")
        for failure in ({"fail": " down "}, {"STUB_LEFT": "c1"}, {"fail": "volume ls"}):
            with self.subTest(failure):
                result, _ = self.app("app-down", **failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(CLEAN, result.lines)
                self.assertTrue(self.env_file.exists())

    # --- the rest of the Makefile -----------------------------------------------------------------

    def test_help_names_the_two_commands(self) -> None:
        result, _ = self.make("help")
        self.assertRegex(result.stdout, r"\n  app-up +\S")
        self.assertRegex(result.stdout, r"\n  app-down +\S")

    def test_a_start_is_refused_for_another_commit_as_every_image_target_is(self) -> None:
        result, calls = self.app("app-up", EOA_GIT_SHA="0" * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])

    def test_the_experiment_s_stack_is_untouched(self) -> None:
        result, calls = self.make("it-down")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(calls[0].startswith("compose -p eoa-it-stub -f deploy/compose.yaml down"))
        self.assertIn(
            "it-down: no container, network or volume of eoa-it-stub remains", result.lines
        )


# The messages of docker/machine.sh, word for word: README.md and docs/testing.md may quote them.
UNANSWERED = (
    "app-up: Docker does not answer (its own error is above). Either Docker is not started: start"
    ' it. Or this user may not use it: on Linux, join the "docker" group and log in again, or use'
    " sudo. Then run the same command again: nothing was built"
)
OLD_ENGINE = (
    "app-up: Docker Engine {found} is too old: the application needs 25 or later. Update Docker,"
    " then run the same command again"
)
FEW_CPUS = (
    "app-up: Docker has too few CPUs: {found} found, 4 needed. In Docker Desktop, give it more"
    " (Settings, Resources); otherwise use a machine that has them"
)
PORT_TAKEN = (
    "app-up: port {port} of 127.0.0.1 is in use by another program. Choose another one, for"
    " example with: "
)
NO_PORT = (
    "app-up: EOA_APP_PORT={value} is no port: give a whole number from 1 to 65535, for example"
    " with: make app-up EOA_APP_PORT=8000 IT_ID=stub"
)
LITTLE_MEMORY = (
    "app-up: warning: Docker has {found} GB of memory, and the README asks for about 8 GB. The"
    " start goes on: a little less has been enough, much less may not be"
)
MACHINE_SH = ROOT / "docker" / "machine.sh"


class MachineChecks(AppStub):
    """`make app-up` says what the machine lacks before it pulls or builds anything (#189)."""

    def said(self, result) -> list[str]:
        return [line for line in result.stderr.splitlines() if line.startswith("app-up: ")]

    def stops(self, *variables: str, fail: str = "", **env: str):
        """`make app-up` that a check stops: one message, and nothing pulled, built or made."""
        self.log.unlink(missing_ok=True)
        result, _ = self.app("app-up", fail, *variables, **env)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        begun = [
            call
            for call in self.read("")
            if call.startswith(("pull ", "build ", "image ")) or " up " in call
        ]
        self.assertEqual(begun, [])
        self.assertFalse(self.secrets.exists())
        said = self.said(result)
        self.assertEqual(len(said), 1, result.stderr)
        self.assertNotIn("pull: ", result.stderr)
        return result, said[0]

    def goes_on(self, *variables: str, **env: str) -> list[str]:
        result, calls = self.app("app-up", "", *variables, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(" up --detach ", calls[-1])
        return self.said(result)

    def listener(self, address: str) -> int:
        """A program that listens on a port of its own, until the test ends."""
        program = socket.socket()
        self.addCleanup(program.close)
        program.bind((address, 0))
        program.listen()
        return program.getsockname()[1]

    # --- Docker ----------------------------------------------------------------------------------

    def test_a_docker_that_does_not_answer_is_said_once_with_its_two_likely_causes(self) -> None:
        for question in (ENGINE, MACHINE):
            with self.subTest(question):
                result, said = self.stops(fail=question)
                self.assertEqual(said, UNANSWERED)
                self.assertIn(f"stub docker: {question} fails", result.stderr.splitlines())

    def test_a_docker_that_answers_with_nothing_and_no_error_is_the_same(self) -> None:
        # A client may end with 0 when no daemon answers, and leave the answer empty.
        for answer in (
            {"STUB_ENGINE": ""},
            {"STUB_ENGINE": "<no value>"},
            {"STUB_INFO": ""},
            {"STUB_INFO": "0 0"},
        ):
            with self.subTest(answer):
                self.assertEqual(self.stops(**answer)[1], UNANSWERED)

    def test_an_engine_older_than_25_stops_the_start(self) -> None:
        for found in ("24.0.7", "20.10.24+dfsg1", "9.0"):
            with self.subTest(found):
                _, said = self.stops(STUB_ENGINE=found)
                self.assertEqual(said, OLD_ENGINE.format(found=found))

    def test_an_engine_from_25_or_one_whose_version_cannot_be_read_goes_on(self) -> None:
        for found in ("25.0.0", "28.0.0-rc.1", "27.5.1+dfsg1", "100.1", "dev", "a warning\n29.1.3"):
            with self.subTest(found):
                self.assertEqual(self.goes_on(STUB_ENGINE=found), [])

    def test_fewer_than_4_cpus_stop_the_start(self) -> None:
        for found in ("1", "2", "3"):
            with self.subTest(found):
                _, said = self.stops(STUB_INFO=f"{found} 16000000000")
                self.assertEqual(said, FEW_CPUS.format(found=found))

    def test_4_cpus_or_a_number_that_cannot_be_read_go_on(self) -> None:
        for answer in ("4 8000000000", "16 8000000000", "? ?"):
            with self.subTest(answer):
                self.assertEqual(self.goes_on(STUB_INFO=answer), [])

    def test_less_memory_than_the_readme_asks_for_is_one_warning_and_no_stop(self) -> None:
        # 7.1 GiB, a laptop that ran the application; and just below the limit, never "8.0".
        for memory, found in (("7623566950", "7.6"), ("7999999999", "7.9"), ("966367641", "0.9")):
            with self.subTest(memory):
                said = self.goes_on(STUB_INFO=f"4 {memory}")
                self.assertEqual(said, [LITTLE_MEMORY.format(found=found)])

    # --- the port --------------------------------------------------------------------------------

    def test_a_port_in_use_stops_the_start_and_the_command_with_another_is_printed(self) -> None:
        # On the loopback address, and on all addresses, which macOS lets another program share.
        for address in ("127.0.0.1", ""):
            with self.subTest(address):
                port = self.listener(address)
                _, said = self.stops(f"EOA_APP_PORT={port}", STUB_PORTS="")
                taken = PORT_TAKEN.format(port=port)
                self.assertTrue(said.startswith(taken), said)
                command = said.removeprefix(taken)
                other = re.fullmatch(r"make app-up EOA_APP_PORT=(\d+) IT_ID=stub", command)
                self.assertIsNotNone(other, said)
                self.assertNotEqual(int(other.group(1)), port)
                self.assertTrue(8000 <= int(other.group(1)) <= 65535, said)

    def test_the_command_names_no_it_id_when_it_is_the_default(self) -> None:
        port = self.listener("127.0.0.1")
        _, said = self.stops(f"EOA_APP_PORT={port}", "IT_ID=local", STUB_PORTS="")
        self.assertRegex(said, r"with: make app-up EOA_APP_PORT=\d+$")

    def test_a_second_start_of_the_stack_that_has_the_port_goes_on(self) -> None:
        port = self.listener("127.0.0.1")
        self.assertEqual(self.goes_on(f"EOA_APP_PORT={port}", STUB_PROJECT="eoa-app-stub "), [])
        self.assertIn(WEB, self.read(""))

    def test_the_port_of_another_stack_or_another_port_of_this_one_is_no_excuse(self) -> None:
        port = self.listener("127.0.0.1")
        for case in (
            {"STUB_PROJECT": "eoa-app-other "},
            {"STUB_PORTS": f"127.0.0.1:1{port}->8000/tcp"},
            {"STUB_PORTS": f"127.0.0.1:{port}1->8000/tcp"},
            {"STUB_PORTS": f"127.0.0.1:1->{port}/tcp"},
        ):
            with self.subTest(case):
                _, said = self.stops(f"EOA_APP_PORT={port}", **case)
                self.assertTrue(said.startswith(PORT_TAKEN.format(port=port)), said)

    def test_a_free_port_goes_on(self) -> None:
        # A port that was free a moment ago: another program of the host may take it before the
        # check, so one of several is enough.
        for _ in range(5):
            with socket.socket() as free:
                free.bind(("127.0.0.1", 0))
                port = free.getsockname()[1]
            result, _ = self.app("app-up", "", f"EOA_APP_PORT={port}", STUB_PORTS="")
            if result.returncode == 0:
                return
        self.fail(result.stderr)

    def test_a_low_port_this_user_may_not_open_is_left_to_docker(self) -> None:
        # Port 1, which no program uses; for root, or where every port is open, it is just free.
        self.assertEqual(self.goes_on("EOA_APP_PORT=1", STUB_PORTS=""), [])

    def test_a_value_that_is_no_port_is_refused_before_docker_is_asked_about_the_machine(self):
        for value in ("abc", "", "0", "65536", "99999999999999999999", "-1", "80 80", "08000"):
            with self.subTest(value):
                _, said = self.stops(f"EOA_APP_PORT={value}")
                self.assertEqual(said, NO_PORT.format(value=value))
                self.assertNotIn(ENGINE, self.read(""))

    # --- the order, the figures and the tools ----------------------------------------------------

    def test_nothing_is_pulled_or_built_before_the_checks_end_when_make_runs_in_parallel(self):
        # The check fails late: a build that did not wait for it would be in the log.
        for check in (COMPOSE_CHECK, BUILDX_CHECK, ENGINE, WEB):
            with self.subTest(check):
                self.stops("-j4", fail=check, STUB_FAIL_AFTER="1")

    def test_an_image_named_beside_app_up_waits_for_the_checks_of_the_application(self) -> None:
        result, _ = self.app("image", "", "app-up")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.read("")
        self.assertEqual(calls[:5], [COMPOSE_CHECK, BUILDX_CHECK, ENGINE, MACHINE, WEB])

    def test_an_image_built_without_the_application_asks_for_none_of_it(self) -> None:
        result, _ = self.app("image", STUB_INFO="1 1", STUB_ENGINE="1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(MACHINE, self.read(""))

    def test_the_figures_are_those_of_the_stack_and_of_the_readme(self) -> None:
        script = MACHINE_SH.read_text(encoding="utf-8")
        figures = {
            name: re.findall(rf"^{name}=(\d+)$", script, re.M)
            for name in ("NEEDS_CPUS", "NEEDS_GB", "NEEDS_ENGINE")
        }
        text = (ROOT / "deploy" / "compose.app.yaml").read_text(encoding="utf-8")
        services = yaml.safe_load(text)["services"]
        limits = {
            name: float(service["deploy"]["resources"]["limits"]["cpus"])
            for name, service in services.items()
        }
        self.assertEqual(max(limits.values()), limits["llm"])
        self.assertEqual(figures["NEEDS_CPUS"], [f"{limits['llm']:g}"])
        # `start_interval` is what needs a recent engine; the file's comment says which.
        self.assertTrue(all("start_interval" in each["healthcheck"] for each in services.values()))
        needs = re.search(r"`start_interval` [^.]* needs Docker\s+#\s+Engine (\d+)\.", text)
        self.assertEqual(figures["NEEDS_ENGINE"], [needs.group(1)])
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        asked = re.search(r"at least (\d+) CPUs and about (\d+) GB of memory for Docker", readme)
        self.assertEqual(
            (figures["NEEDS_CPUS"], figures["NEEDS_GB"]), ([asked.group(1)], [asked.group(2)])
        )

    def test_the_checks_use_no_tool_but_docker_and_python3(self) -> None:
        # A PATH that holds those two alone, so not even `sed` or `tail`.
        bin_dir = Path(self.tmp.name) / "bin"
        python = bin_dir / "python3"
        python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
        python.chmod(0o755)
        port = self.listener("127.0.0.1")
        for memory, ports, status, words in (
            ("7623566950", f"127.0.0.1:{port}->8000/tcp", 0, "warning"),
            ("16000000000", "", 3, f"port {port} "),
        ):
            with self.subTest(words):
                result = subprocess.run(
                    ["/bin/sh", str(MACHINE_SH), "eoa-app-stub", str(port), "stub"],
                    capture_output=True,
                    text=True,
                    check=False,
                    env={
                        "PATH": str(bin_dir),
                        "STUB_LOG": str(self.log),
                        "STUB_INFO": f"4 {memory}",
                        "STUB_PORTS": ports,
                    },
                )
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
                self.assertIn(words, result.stderr)


if __name__ == "__main__":
    unittest.main()
