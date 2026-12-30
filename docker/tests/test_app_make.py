"""The application's two commands, `make up` and `make down`, against a stand-in `docker`
(ticket 5.5, #169, AC5; ADR 0012, Section 7).

The stand-in notes each call and the password Compose would read, so the tests show that one is
made, that it is the same on a second start, and that it is never printed. No container is
started: no CI job starts the real stack, and the maintainer decides who does (ADR 0012, Section 10).

Run: make docker-test
"""

from __future__ import annotations

import json
import os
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
CLEAN = "down: eoa-app-stub is removed, with its accounts, its payments and its password"
SLOW = "up: starting; the first start can take several minutes on a slow disk"
# What `make down` says of the password's directory when it leaves it (#198).
KEPT_PASSWORD = (
    "down: {secrets} is kept: it still holds the password of eoa-app-other, which this removes"
    ' with its application: {sudo}make down IT_ID=other APP_SECRETS="{secrets}"'
)
KEPT_FILE = (
    "down: {secrets} is kept: it still holds {file}, which `make down` does not remove. If the"
    " directory is to go too, move that away and run the same command again"
)
KEPT_UNSEEN = (
    "down: {secrets} is kept: this user cannot list what is in it. If the directory is to go"
    " too, make it readable and run the same command again"
)
LEFT_EMPTY = (
    "down: {secrets} is left, empty: {why}. If a start cannot use it, name another directory"
    " with APP_SECRETS=<directory>"
)
DOWN_NO_RIGHTS = (
    "down: eoa-app-stub is removed, with its accounts and its payments, but not its password:"
    " this user cannot open {secrets} and write to it, and an earlier start with sudo most likely"
    ' made it. Remove that too with: sudo make down IT_ID=stub APP_SECRETS="{secrets}"\n'
)
STAND_IN = ROOT / "docker" / "tests" / "docker_stand_in.py"
SERVICES = ("postgres", "payments", "email", "agent-host", "llm", "web")
APP_SERVICES = ("payments", "email", "agent-host", "web")
# What docker/machine.sh asks Docker (ticket 5b.3). The stand-in's engine is recent, has 8 CPUs
# and 16 GB, and says that the stack which is asked for already publishes the port: so no test
# depends on which ports are free on the host, but for those of the port check itself.
ENGINE = "version --format {{.Server.Version}}"
MACHINE = "info --format {{.NCPU}} {{.MemTotal}}"
WEB = (
    "ps --filter label=com.docker.compose.project=eoa-app-stub"
    " --filter label=com.docker.compose.service=web --format {{.Ports}}"
)


class Status(int):
    """A return code that knows what the command printed, for `AppStub`'s assertions (#281)."""

    printed = ""


def shown(result):
    """`result`, whose return code is a `Status`."""
    result.returncode = Status(result.returncode)
    result.returncode.printed = f"the command printed:\n{result.stdout}{result.stderr}"
    return result


class AppStub(StubDocker):
    """The application's stand-in for `docker`, and `make` against it."""

    def make(self, *words: str, **env: str):
        result, calls = super().make(*words, **env)
        return shown(result), calls

    def assertEqual(self, first, second, msg=None) -> None:  # noqa: N802
        super().assertEqual(first, second, getattr(first, "printed", msg))

    def assertNotEqual(self, first, second, msg=None) -> None:  # noqa: N802
        super().assertNotEqual(first, second, getattr(first, "printed", msg))

    def setUp(self) -> None:
        super().setUp()
        docker = Path(self.tmp.name) / "bin" / "docker"
        stand_in = STAND_IN.read_text(encoding="utf-8")
        # -S: no site-packages, so it starts quickly.
        docker.write_text(f"#!{sys.executable} -S\n{stand_in}", encoding="utf-8")
        self.secrets = Path(self.tmp.name) / "the app"
        self.env_file = self.secrets / "eoa-app-stub.env"
        for name in ("EOA_PG_PASSWORD", "EOA_APP_PORT", "SUDO_USER"):
            self.env.pop(name, None)

    def app(self, target: str, fail: str = "", *variables: str, **env: str):
        return self.make(target, fail, f"APP_SECRETS={self.secrets}", *variables, **env)

    def read(self, suffix: str) -> list[str]:
        path = Path(f"{self.log}{suffix}")
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def stack(self, project: str = "eoa-app-stub") -> dict[str, dict[str, str]]:
        """The containers of the stand-in, by service."""
        state = json.loads(Path(f"{self.log}.state").read_text(encoding="utf-8"))
        return state["stacks"].get(project, {})

    def replaced(self, before: dict[str, dict[str, str]]) -> list[str]:
        """The services whose container is another one than `before`."""
        after = self.stack()
        return [name for name in SERVICES if after[name]["id"] != before[name]["id"]]

    def close(self, path: Path, mode: int) -> None:
        """Take rights to `path` from this user, as if another one had made it, until the test
        ends."""
        before = stat.S_IMODE(path.stat().st_mode)
        self.addCleanup(lambda: path.exists() and path.chmod(before))
        path.chmod(mode)

    def held(self) -> list[str]:
        return sorted(each.name for each in self.secrets.iterdir())


# Root passes every check of rights, as `sudo make up` must.
NOT_AS_ROOT = unittest.skipIf(
    os.geteuid() == 0, "root may open everything, so no mode stands in for another user's directory"
)


class AStatusThatWasNotExpected(AppStub):
    """A return code that is not the one a test wants shows what the command printed (#281)."""

    def test_the_failure_shows_the_output_and_the_errors_of_the_command(self) -> None:
        with self.assertRaises(AssertionError) as caught:
            self.assertEqual(self.app("restart")[0].returncode, 0)
        self.assertIn("runs no postgres and no llm", str(caught.exception))
        with self.assertRaises(AssertionError) as caught:
            self.assertNotEqual(self.app("up")[0].returncode, 0)
        self.assertIn("app: open http://127.0.0.1:8000", str(caught.exception))

    def test_no_command_of_these_tests_is_run_without_that(self) -> None:
        source = Path(__file__).read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"result = subprocess\.run\(", source), [])


class AppTargets(AppStub):
    # --- the start -------------------------------------------------------------------------------

    def test_app_up_builds_both_images_then_starts_the_stack_and_waits_for_it(self) -> None:
        result, calls = self.app("up")
        self.assertEqual(result.returncode, 0, result.stderr)
        # The checks, all of them before the first build; `calls` leaves ENGINE out.
        self.assertEqual(calls[:4], [COMPOSE_CHECK, BUILDX_CHECK, MACHINE, WEB])
        app, llm = (call for call in calls if call.startswith("build "))
        self.assertRegex(app, r"^build --label=\S+ -f docker/Dockerfile -t eoa-app:stub \.$")
        self.assertRegex(llm, r"^build .* -f docker/llm/Dockerfile -t eoa-llm:stub docker/llm$")
        self.assertEqual(
            calls[-1],
            f"compose -p eoa-app-stub --env-file {self.env_file} -f deploy/compose.app.yaml"
            " up --detach --wait --wait-timeout 900",
        )
        self.assertEqual({*self.stack()}, {*SERVICES})
        self.assertIn("app: open http://127.0.0.1:8000 in a browser", result.lines)
        self.assertIn("app: stop and remove it with: make down IT_ID=stub", result.lines)

    def test_app_up_says_before_it_waits_that_a_first_start_can_take_minutes(self) -> None:
        # Once when the start succeeds; when it fails too, so the line comes before the wait;
        # and not when an image is not built, since nothing is then waited for.
        for fail, times in (("-t eoa-llm:stub", 0), (" up --detach", 1), ("", 1)):
            with self.subTest(fail):
                result, _ = self.app("up", fail=fail)
                self.assertEqual(result.lines.count(SLOW), times, result.stdout)

    def test_without_a_plugin_of_docker_nothing_is_built_and_the_plugin_is_named(self) -> None:
        for fail, asked, words in (
            (BUILDX_CHECK, [COMPOSE_CHECK, BUILDX_CHECK], "`docker buildx version` failed"),
            (COMPOSE_CHECK, [COMPOSE_CHECK], "Compose plugin (v2)"),
        ):
            with self.subTest(fail):
                self.log.unlink(missing_ok=True)
                result, calls = self.app("up", fail=fail)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls, asked)
                said = [each for each in result.stderr.splitlines() if words in each]
                self.assertEqual(len(said), 1, result.stderr)
                self.assertIn("README.md, Start the Application", said[0])
                self.assertFalse(self.env_file.exists())

    def test_both_images_are_built_with_buildkit_whatever_the_shell_or_docker_chose(self) -> None:
        # That the plugin is installed does not say that `docker build` uses it: the variable
        # does, and it goes before what the shell exports and what Docker is configured with.
        for number, exported in enumerate(({}, {"DOCKER_BUILDKIT": "0"})):
            with self.subTest(exported):
                self.env.pop("DOCKER_BUILDKIT", None)
                self.log = Path(self.tmp.name) / f"docker-{number}.log"
                self.env["STUB_LOG"] = str(self.log)
                result, _ = self.app("up", **exported)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([line[0] for line in self.read(".buildkit")], ["1", "1"])

    def test_the_readme_names_the_plugins_and_how_to_look_for_them(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        start = readme.partition("\n## Start the Application\n")[2].partition("\n## ")[0]
        needs = start.partition("make up")[0]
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

    def test_the_port_is_the_one_named_to_make(self) -> None:
        result, _ = self.app("up", "", "EOA_APP_PORT=9100")
        self.assertIn("app: open http://127.0.0.1:9100 in a browser", result.lines)
        self.assertTrue(self.read(".seen")[-1].endswith("|stub|9100"))
        # And `web` alone is replaced when the port changes.
        before = self.stack()
        self.app("up", "", "EOA_APP_PORT=9200")
        self.assertEqual(self.replaced(before), ["web"])

    def test_a_setting_the_shell_exports_is_refused_and_never_followed(self) -> None:
        # #246, AC9: `make down` in a shell that still exports IT_ID would remove another shop.
        for target, name in (
            *((each, "EOA_APP_PORT") for each in ("build", "up", "restart", "status", "app-up")),
            *((each, "IT_ID") for each in ("up", "down", "logs", "app-down")),
            ("up", "APP_SECRETS"),
            ("build", "PULL_TRIES"),
            ("logs", "SERVICE"),
        ):
            with self.subTest(target=target, name=name):
                command = ["make", "--no-print-directory", "-C", str(ROOT), target]
                env = {**self.env, name: "9100"}
                result = shown(
                    subprocess.run(command, env=env, capture_output=True, text=True, check=False)
                )
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(f"{name} comes from the environment", result.stderr)
                self.assertEqual(self.read(""), [])
        # A name that such a target does not use is not its business.
        self.assertEqual(self.app("up", SERVICE="nginx")[0].returncode, 0)

    def test_nothing_is_started_when_an_image_is_not_built(self) -> None:
        for image in ("eoa-app:stub", "eoa-llm:stub"):
            with self.subTest(image):
                self.log.unlink(missing_ok=True)
                result, calls = self.app("up", fail=f"-t {image}")
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse([call for call in calls if " up " in call], calls)

    def test_a_start_that_fails_says_how_to_read_the_logs_and_how_to_remove_it(self) -> None:
        result, calls = self.app("up", fail=" up --detach")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("make logs IT_ID=stub", result.stderr)
        self.assertIn("make down IT_ID=stub", result.stderr)
        self.assertNotIn("app: open", result.stdout)
        # What there is to read is kept.
        self.assertFalse([call for call in calls if " down " in call], calls)

    # --- a second start, and the restart (#246) ---------------------------------------------------

    def change(self) -> None:
        """Another application than the one that runs, as a change of the code gives: the
        fingerprint of the images here is no longer that of these files."""
        state = Path(f"{self.log}.state")
        text = state.read_text(encoding="utf-8")
        label = self.stack()["web"]["image"].removeprefix("sha256:")
        state.write_text(text.replace(label, "an-older-build"), encoding="utf-8")

    def test_a_second_start_builds_nothing_and_replaces_no_container(self) -> None:
        self.app("up")
        before = self.stack()
        self.log.unlink()
        result, calls = self.app("up")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([call for call in calls if call.startswith(("build ", "tag "))], [])
        self.assertEqual(self.replaced(before), [])

    def test_a_commit_that_changes_no_input_replaces_no_container(self) -> None:
        self.app("up")
        before = self.stack()
        result, _ = self.app("up", "", "EOA_TAG=next")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.replaced(before), [])
        # Also after a restart, which gives the application's containers the new commit's name.
        self.app("restart", "", "EOA_TAG=next")
        before = self.stack()
        self.app("up", "", "EOA_TAG=next")
        self.assertEqual(self.replaced(before), [])

    def test_a_start_after_a_change_replaces_the_application_and_keeps_the_accounts(self) -> None:
        self.app("up")
        password = self.password()
        self.change()
        before = self.stack()
        result, calls = self.app("up")
        self.assertEqual(result.returncode, 0, result.stderr)
        builds = [call for call in calls if call.startswith("build ")]
        self.assertIn("-t eoa-app:stub .", builds[-1])
        self.assertIn("its files have changed", result.stderr)
        self.assertEqual(self.replaced(before), [*APP_SERVICES])
        self.assertIn("Postgres is running and is left alone", result.stderr)
        self.assertEqual(self.password(), password)

    def test_a_start_after_a_change_of_the_model_replaces_the_model_too(self) -> None:
        self.app("up")
        state = Path(f"{self.log}.state")
        label = self.stack()["llm"]["image"].removeprefix("sha256:")
        text = state.read_text(encoding="utf-8")
        state.write_text(text.replace(label, "an-older-model"), encoding="utf-8")
        before = self.stack()
        self.app("up")
        self.assertEqual(self.replaced(before), ["llm"])

    def test_restart_runs_the_new_code_and_leaves_the_model_and_postgres_alone(self) -> None:
        self.app("up")
        password = self.password()
        self.change()
        before = self.stack()
        self.log.unlink()
        result, calls = self.app("restart")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.replaced(before), [*APP_SERVICES])
        self.assertNotEqual(self.stack()["web"]["image"], before["web"]["image"])
        self.assertEqual(len([call for call in calls if call.startswith("build ")]), 1)
        self.assertEqual(
            calls[-1],
            f"compose -p eoa-app-stub --env-file {self.env_file} -f deploy/compose.app.yaml"
            " up --detach --wait --wait-timeout 900 --no-deps --force-recreate"
            " payments email agent-host web",
        )
        self.assertEqual(self.password(), password)
        self.assertIn("app: open http://127.0.0.1:8000 in a browser", result.lines)

    def test_restart_without_a_change_builds_nothing_and_restarts_the_same_services(self) -> None:
        self.app("up")
        before = self.stack()
        self.log.unlink()
        result, calls = self.app("restart")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([call for call in calls if call.startswith("build ")], [])
        self.assertEqual(self.replaced(before), [*APP_SERVICES])

    def test_after_an_image_without_labels_the_shop_is_built_and_started(self) -> None:
        # `make image` and `make it` give the commit's tag to an image without the label.
        unlabelled = "that image does not say what it was built from"
        self.app("image")
        for target in ("up", "restart"):
            with self.subTest(target):
                result, _ = self.app("status")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"eoa-app: to be built: {unlabelled}", result.lines)
                self.log.unlink()
                result, calls = self.app(target)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"build: eoa-app:stub is built: {unlabelled}", result.stderr)
                self.assertIn(" up --detach ", calls[-1])
                self.assertEqual({*self.stack()}, {*SERVICES})
                self.assertNotEqual(self.stack()["web"]["image"], "sha256:no-label")
                self.app("image")

    def test_restart_keeps_the_port_the_shop_was_started_with(self) -> None:
        self.app("up", "", "EOA_APP_PORT=9100")
        result, _ = self.app("restart", STUB_PORTS="127.0.0.1:9100->8000/tcp")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.stack()["web"]["port"], "9100")
        self.assertIn("app: open http://127.0.0.1:9100 in a browser", result.lines)

    def test_restart_without_a_running_shop_starts_nothing_and_names_make_up(self) -> None:
        result, calls = self.app("restart")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("runs no postgres and no llm: start the shop with `make up`", result.stderr)
        self.assertEqual([call for call in calls if call.startswith(("build ", "pull "))], [])
        self.assertFalse(self.env_file.exists())

    def test_a_running_postgres_whose_password_is_gone_is_not_given_another(self) -> None:
        self.app("up")
        self.env_file.unlink()
        for target in ("up", "restart"):
            with self.subTest(target):
                result, calls = self.app(target)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("remove the shop with `make down`", result.stderr)
                self.assertFalse(self.env_file.exists())
        self.assertEqual(len([call for call in calls if " up " in call]), 1, calls)
        # The way out that it names.
        self.app("down")
        self.assertEqual(self.app("up")[0].returncode, 0)

    def test_restart_builds_the_application_alone_and_says_the_model_goes_on(self) -> None:
        self.app("up")
        state = Path(f"{self.log}.state")
        text = state.read_text(encoding="utf-8")
        for service in ("web", "llm"):
            label = self.stack()[service]["image"].removeprefix("sha256:")
            text = text.replace(label, f"an-older-{service}")
        state.write_text(text, encoding="utf-8")
        before = self.stack()
        self.log.unlink()
        result, calls = self.app("restart")
        self.assertEqual(result.returncode, 0, result.stderr)
        builds = [call for call in calls if call.startswith("build ")]
        self.assertEqual(len(builds), 1, builds)
        self.assertIn("-t eoa-app:stub .", builds[0])
        self.assertEqual(self.replaced(before), [*APP_SERVICES])
        said = "the model service and Postgres go on as they are (`make up` replaces the model"
        self.assertIn(said, result.stdout)

    @NOT_AS_ROOT
    def test_restart_of_a_shop_that_sudo_started_names_the_command_with_sudo(self) -> None:
        for name, mode in ((".", 0o000), ("eoa-app-stub.env", 0o000)):
            with self.subTest(name):
                self.app("up")
                before = self.stack()
                self.close(self.secrets / name, mode)
                self.log.unlink()
                result, calls = self.app("restart")
                self.assertNotEqual(result.returncode, 0)
                command = f'sudo make restart IT_ID=stub APP_SECRETS="{self.secrets}"'
                self.assertIn(f"`{command}`", result.stderr)
                self.assertIn(f"this user cannot read {self.env_file}", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("is gone", result.stderr)
                self.assertEqual([call for call in calls if call.startswith("build ")], [])
                self.assertEqual(self.replaced(before), [])
                (self.secrets / name).chmod(0o700)

    # --- a Postgres that is not simply running (#246) ---------------------------------------------

    def edit(self, service: str, **values: str) -> None:
        """Change what the stand-in holds of a service's container."""
        path = Path(f"{self.log}.state")
        state = json.loads(path.read_text(encoding="utf-8"))
        state["stacks"]["eoa-app-stub"][service].update(values)
        path.write_text(json.dumps(state), encoding="utf-8")

    def beside(self, **values: str) -> None:
        """One more container of Postgres, listed after the stack's own."""
        path = Path(f"{self.log}.state")
        state = json.loads(path.read_text(encoding="utf-8"))
        held = {"service": "postgres", "id": "another", "name": "eoa-app:stub", "image": "sha256:x"}
        state["others"]["eoa-app-stub"] = [{**held, **values}]
        path.write_text(json.dumps(state), encoding="utf-8")

    def test_another_container_of_postgres_does_not_hide_the_one_that_runs(self) -> None:
        for values in (
            {"state": "exited", "oneoff": "True"},
            {"state": "exited"},
            {"state": "created"},
        ):
            with self.subTest(values):
                self.app("up")
                self.beside(**values)
                self.change()
                before = self.stack()
                result, _ = self.app("up")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.replaced(before), [*APP_SERVICES])
                self.assertEqual(self.app("restart")[0].returncode, 0)

    def test_a_postgres_of_compose_run_is_not_the_shop_s(self) -> None:
        self.app("up")
        self.beside(state="running", oneoff="True")
        self.edit("postgres", state="exited")
        result, _ = self.app("restart")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("runs no postgres", result.stderr)

    def test_a_paused_or_restarting_postgres_is_never_replaced(self) -> None:
        for state, words in (
            ("paused", "`docker compose -p eoa-app-stub unpause`"),
            ("restarting", "wait"),
            ("removing", "wait"),
        ):
            for target in ("up", "restart"):
                with self.subTest(state=state, target=target):
                    self.app("up")
                    self.edit("postgres", state=state)
                    before = self.stack()
                    self.log.unlink()
                    result, calls = self.app(target)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"Postgres of eoa-app-stub is {state}", result.stderr)
                    self.assertIn(words, result.stderr)
                    self.assertEqual([call for call in calls if " up " in call], [])
                    self.assertEqual(self.replaced(before), [])
                    self.edit("postgres", state="running")

    def test_a_start_after_postgres_stopped_says_that_the_accounts_are_gone(self) -> None:
        # Its cluster is on a tmpfs of the container (deploy/compose.app.yaml): no volume keeps it.
        text = (ROOT / "deploy" / "compose.app.yaml").read_text(encoding="utf-8")
        stack = yaml.safe_load(text)
        self.assertNotIn("volumes", stack)
        self.assertNotIn("volumes", stack["services"]["postgres"])
        self.app("up")
        self.edit("postgres", state="exited")
        result, calls = self.app("up")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("up: Postgres of eoa-app-stub had stopped, and starts empty", result.stderr)
        self.assertTrue(calls[-1].endswith(" --wait-timeout 900"), calls[-1])
        self.assertEqual({each["state"] for each in self.stack().values()}, {"running"})

    # --- status and logs (#246, AC5) --------------------------------------------------------------

    def test_status_lists_the_containers_and_says_whether_the_images_are_current(self) -> None:
        self.app("up")
        self.log.unlink()
        result, calls = self.app("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[0], "compose -p eoa-app-stub ps --all")
        self.assertIn("eoa-app: up to date with the files here", result.lines)
        self.change()
        result, calls = self.app("status")
        self.assertIn("eoa-app: to be built: its files have changed", result.lines)
        self.assertIn("eoa-llm: up to date with the files here", result.lines)
        self.assertEqual([call for call in calls if call.startswith(("build ", "tag "))], [])

    def test_logs_prints_those_of_every_service_or_of_the_one_named(self) -> None:
        for given, words in (((), ""), (("SERVICE=web",), " web")):
            with self.subTest(given):
                self.log.unlink(missing_ok=True)
                result, calls = self.app("logs", "", *given)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, [f"compose -p eoa-app-stub logs --tail 200{words}"])

    def test_a_docker_that_fails_fails_status_and_logs(self) -> None:
        for target in ("status", "logs"):
            self.assertNotEqual(self.app(target, "compose -p")[0].returncode, 0)

    def test_the_old_names_still_work(self) -> None:
        result, calls = self.app("app-up")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(" up --detach ", calls[-1])
        self.assertEqual({*self.stack()}, {*SERVICES})
        result, _ = self.app("app-down")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(CLEAN, result.lines)
        self.assertEqual(self.stack(), {})
        self.assertFalse(self.secrets.exists())

    # --- the password ----------------------------------------------------------------------------

    def password(self) -> str:
        (line,) = self.env_file.read_text(encoding="utf-8").splitlines()
        found = re.fullmatch(r"EOA_PG_PASSWORD=([0-9a-f]{64})", line)
        self.assertIsNotNone(found)
        return found.group(1)

    def test_the_first_start_makes_a_password_that_is_private_and_never_printed(self) -> None:
        result, calls = self.app("up")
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
        self.app("up")
        first = self.password()
        result, _ = self.app("up")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.password(), first)

    def test_two_stacks_have_two_passwords(self) -> None:
        self.app("up")
        self.app("up", "", "IT_ID=other")
        other = (self.secrets / "eoa-app-other.env").read_text(encoding="utf-8")
        self.assertNotIn(self.password(), other)

    def test_a_password_the_shell_exports_is_not_the_stack_s(self) -> None:
        result, _ = self.app("up", EOA_PG_PASSWORD="exported-by-mistake")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read(".seen")[-1], "unset|stub|8000")
        self.password()

    def test_without_random_bytes_nothing_is_started(self) -> None:
        od = Path(self.tmp.name) / "bin" / "od"
        od.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        od.chmod(0o755)
        result, calls = self.app("up")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.env_file.exists())
        self.assertFalse([call for call in calls if " up " in call], calls)

    def test_the_place_of_the_password_is_ignored_by_git(self) -> None:
        default = subprocess.run(
            ["make", "--no-print-directory", "-C", str(ROOT), "-n", "down", "EOA_TAG=stub"],
            capture_output=True,
            text=True,
            env=self.env,
            check=True,
        ).stdout
        self.assertIn('".eoa-app/eoa-app-local.env"', default)
        # The directory ignores itself, so the repository's .gitignore need not name it.
        self.app("up")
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
        self.app("up")
        self.log.unlink()
        result, calls = self.app("down")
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
        result, _ = self.app("down", EOA_GIT_SHA="0" * 40)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.env_file.exists())
        password, tag, _port = self.read(".seen")[0].split("|")
        self.assertNotIn(password, ("", "unset"))
        self.assertNotIn(tag, ("", "unset"))

    def test_app_down_fails_and_keeps_the_password_while_something_remains(self) -> None:
        self.app("up")
        for failure in ({"fail": " down "}, {"STUB_LEFT": "c1"}, {"fail": "volume ls"}):
            with self.subTest(failure):
                result, _ = self.app("down", **failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(CLEAN, result.lines)
                self.assertTrue(self.env_file.exists())

    # --- the password's directory after the stop (#198) ------------------------------------------

    def test_the_last_app_down_removes_the_directory_of_the_password_too(self) -> None:
        self.app("up")
        result, _ = self.app("down")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.secrets.exists())
        self.assertEqual(result.lines[-1], CLEAN)

    def test_app_down_keeps_the_directory_for_the_password_of_another_application(self) -> None:
        self.app("up")
        self.app("up", "", "IT_ID=other")
        for shell, sudo in (({}, ""), ({"SUDO_USER": "someone"}, "sudo ")):
            with self.subTest(shell):
                result, _ = self.app("down", **shell)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.held(), [".gitignore", "eoa-app-other.env"])
                kept = KEPT_PASSWORD.format(secrets=self.secrets, sudo=sudo)
                self.assertEqual(result.lines[-2:], [CLEAN, kept])
        # The command it names does what it says.
        self.app("down", "", "IT_ID=other")
        self.assertFalse(self.secrets.exists())

    def test_app_down_keeps_a_directory_that_holds_what_no_start_made(self) -> None:
        for name, text in ((".hidden", "mine"), ("a file", "mine"), (".gitignore", "*.log\n")):
            with self.subTest(name):
                self.app("up")
                mine = self.secrets / name
                mine.write_text(text, encoding="utf-8")
                result, _ = self.app("down")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.held(), sorted({".gitignore", name}))
                self.assertEqual(mine.read_text(encoding="utf-8"), text)
                kept = KEPT_FILE.format(secrets=self.secrets, file=mine)
                self.assertEqual(result.lines[-2:], [CLEAN, kept])
                # Once it is moved away, the same command removes the directory.
                mine.unlink()
                self.app("down")
                self.assertFalse(self.secrets.exists())

    def test_app_down_names_every_file_that_keeps_the_directory(self) -> None:
        self.app("up")
        # The second is what a start leaves that ended before it had named its password's file.
        # Another start may be making one right now, so `down` does not remove it.
        others = [self.secrets / name for name in ("a file", "new.a1B2c3", ".hidden")]
        for each in others:
            each.write_text("mine", encoding="utf-8")
        result, _ = self.app("down")
        self.assertEqual(result.returncode, 0, result.stderr)
        named = ", ".join(str(each) for each in others)
        kept = KEPT_FILE.format(secrets=self.secrets, file=named)
        self.assertEqual(result.lines[-2:], [CLEAN, kept])
        self.assertTrue(all(each.exists() for each in others))

    def test_app_down_empties_a_linked_directory_and_keeps_the_link_and_its_target(self) -> None:
        real = Path(self.tmp.name) / "real"
        real.mkdir()
        self.secrets.symlink_to(real)
        for slashes in ("", "/", "//"):
            with self.subTest(slashes):
                named = f"APP_SECRETS={self.secrets}{slashes}"
                self.app("up", "", named)
                self.assertEqual(self.held(), [".gitignore", "eoa-app-stub.env"])
                result, _ = self.app("down", "", named)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(self.secrets.is_symlink())
                self.assertEqual(self.held(), [])
                left = LEFT_EMPTY.format(secrets=self.secrets, why="it is a link")
                self.assertEqual(result.lines[-2:], [CLEAN, left])

    @NOT_AS_ROOT
    def test_an_empty_directory_that_cannot_be_removed_is_said_and_is_no_failure(self) -> None:
        parent = Path(self.tmp.name) / "made by an administrator"
        self.secrets = parent / "the app"
        self.secrets.mkdir(parents=True)
        self.app("up")
        self.close(parent, 0o500)
        result, _ = self.app("down")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.held(), [])
        self.assertEqual(result.lines[-2], CLEAN)
        # The reason is the error of rmdir, whose words differ between Linux and macOS.
        before, after = LEFT_EMPTY.format(secrets=self.secrets, why="|").split("|")
        self.assertTrue(result.lines[-1].startswith(f"{before}rmdir: "), result.lines[-1])
        self.assertTrue(result.lines[-1].endswith(f"Permission denied{after}"), result.lines[-1])

    def test_a_directory_that_still_holds_something_after_the_removal_is_a_failure(self) -> None:
        bin_dir = Path(self.tmp.name) / "bin"
        for tool, script, words in (
            (
                "rm",
                'case "$*" in *.gitignore) echo "stub rm: refused" >&2; exit 1 ;; esac\n'
                'exec /bin/rm "$@"\n',
                "stub rm: refused",
            ),
            # A file that comes between the look into the directory and its removal.
            ("rmdir", ': > "$1/late"\nexec /bin/rmdir "$1"\n', "not empty"),
        ):
            with self.subTest(tool):
                self.app("up")
                stub = bin_dir / tool
                stub.write_text(f"#!/bin/sh\n{script}", encoding="utf-8")
                stub.chmod(0o755)
                result, _ = self.app("down")
                stub.unlink()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(words, result.stderr)
                self.assertNotIn("is left, empty", result.stdout)

    @NOT_AS_ROOT
    def test_a_directory_that_cannot_be_listed_loses_its_password_and_is_kept(self) -> None:
        # `up` accepts it, so `down` does too, but it cannot see what else is there.
        self.app("up")
        self.close(self.secrets, 0o300)
        result, _ = self.app("down")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.lines[-2:], [CLEAN, KEPT_UNSEEN.format(secrets=self.secrets)])
        self.secrets.chmod(0o700)
        self.assertEqual(self.held(), [".gitignore"])

    @NOT_AS_ROOT
    def test_app_down_without_rights_fails_and_says_what_it_removed_and_what_not(self) -> None:
        for mode in (0o000, 0o500, 0o600):
            with self.subTest(oct(mode)):
                self.app("up")
                self.close(self.secrets, mode)
                result, calls = self.app("down")
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue([call for call in calls if " down " in call], calls)
                self.assertNotIn(CLEAN, result.lines)
                self.assertIn(DOWN_NO_RIGHTS.format(secrets=self.secrets), result.stderr)
                self.secrets.chmod(0o700)
                self.assertTrue(self.env_file.exists())

    # --- the rest of the Makefile -----------------------------------------------------------------

    def test_a_start_is_refused_for_another_commit_as_every_image_target_is(self) -> None:
        for target in ("up", "app-up", "build", "restart"):
            with self.subTest(target):
                result, calls = self.app(target, EOA_GIT_SHA="0" * 40)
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
    "up: Docker does not answer (its own error is above). Either Docker is not started: start"
    ' it. Or this user may not use it: on Linux, join the "docker" group and log in again, or use'
    " sudo. Then run the same command again: nothing was built"
)
OLD_ENGINE = (
    "up: Docker Engine {found} is too old: the application needs 25 or later. Update Docker,"
    " then run the same command again"
)
FEW_CPUS = (
    "up: Docker has too few CPUs: {found} found, 4 needed. In Docker Desktop, give it more"
    " (Settings, Resources); otherwise use a machine that has them"
)
PORT_TAKEN = (
    "up: port {port} of 127.0.0.1 is in use by another program. Choose another one, for"
    " example with: "
)
NO_PORT = (
    "up: EOA_APP_PORT={value} is no port: give a whole number from 1 to 65535, for example"
    " with: make up EOA_APP_PORT=8000 IT_ID=stub"
)
LITTLE_MEMORY = (
    "up: warning: Docker has {found} GB of memory, and the README asks for about 8 GB. The"
    " start goes on: a little less has been enough, much less may not be"
)
# What is in the way, and the command that removes it (#198).
NO_RIGHTS = (
    "up: this user cannot {what}: it belongs to the password of the application's Postgres, and"
    " an earlier start with sudo most likely made it. Remove it with `{command}`, which also"
    " removes the application of that start if it is still there, with its accounts and payments."
    "{kept} Then run the same command again: nothing was built"
)
KEPT_HINT = " If `make down` says that it keeps the directory, do first what it says."
NO_DIRECTORY = (
    "up: {secrets} is no directory, and the password of the application's Postgres is kept in"
    " a directory of that name. Move it away, or name another directory with"
    " APP_SECRETS=<directory>. Then run the same command again: nothing was built"
)
NO_PARENT_RIGHTS = (
    "up: this user cannot make {secrets}, the directory for the password of the application's"
    " Postgres: the directory above it cannot be written to. Name another directory with"
    " APP_SECRETS=<directory>. Then run the same command again: nothing was built"
)
MACHINE_SH = ROOT / "docker" / "machine.sh"


class MachineChecks(AppStub):
    """`make up` says what the machine lacks before it pulls or builds anything (#189)."""

    def said(self, result) -> list[str]:
        """What docker/machine.sh said; that a running Postgres is kept is no word of it."""
        lines = [line for line in result.stderr.splitlines() if line.startswith("up: ")]
        return [line for line in lines if not line.startswith("up: Postgres is running")]

    def stops(self, *variables: str, fail: str = "", **env: str):
        """`make up` that a check stops: one message, and nothing pulled, built or made."""
        self.log.unlink(missing_ok=True)
        there = self.secrets.exists()
        result, _ = self.app("up", fail, *variables, **env)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        begun = [
            call
            for call in self.read("")
            if call.startswith(("pull ", "build ", "image ")) or " up " in call
        ]
        self.assertEqual(begun, [])
        self.assertEqual(self.secrets.exists(), there)
        said = self.said(result)
        self.assertEqual(len(said), 1, result.stderr)
        self.assertNotIn("pull: ", result.stderr)
        return result, said[0]

    def goes_on(self, *variables: str, **env: str) -> list[str]:
        result, calls = self.app("up", "", *variables, **env)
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
                other = re.fullmatch(r"make up EOA_APP_PORT=(\d+) IT_ID=stub", command)
                self.assertIsNotNone(other, said)
                self.assertNotEqual(int(other.group(1)), port)
                self.assertTrue(8000 <= int(other.group(1)) <= 65535, said)

    def test_the_command_names_no_it_id_when_it_is_the_default(self) -> None:
        port = self.listener("127.0.0.1")
        _, said = self.stops(f"EOA_APP_PORT={port}", "IT_ID=local", STUB_PORTS="")
        self.assertRegex(said, r"with: make up EOA_APP_PORT=\d+$")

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
            result, _ = self.app("up", "", f"EOA_APP_PORT={port}", STUB_PORTS="")
            if result.returncode == 0:
                return
        self.fail(result.returncode.printed)

    def test_a_low_port_this_user_may_not_open_is_left_to_docker(self) -> None:
        # Port 1, which no program uses; for root, or where every port is open, it is just free.
        self.assertEqual(self.goes_on("EOA_APP_PORT=1", STUB_PORTS=""), [])

    def test_a_value_that_is_no_port_is_refused_before_docker_is_asked_about_the_machine(self):
        for value in ("abc", "", "0", "65536", "99999999999999999999", "-1", "80 80", "08000"):
            with self.subTest(value):
                _, said = self.stops(f"EOA_APP_PORT={value}")
                self.assertEqual(said, NO_PORT.format(value=value))
                self.assertNotIn(ENGINE, self.read(""))

    # --- the password's directory (#198) ---------------------------------------------------------

    def no_rights(self, what: str, kept: str = KEPT_HINT) -> str:
        command = f'sudo make down IT_ID=stub APP_SECRETS="{self.secrets}"'
        return NO_RIGHTS.format(what=what, command=command, kept=kept)

    @NOT_AS_ROOT
    def test_a_password_directory_of_another_user_stops_the_start_and_the_way_out_works(self):
        for mode in (0o000, 0o500, 0o600):
            for parallel in ((), ("-j4",)):
                with self.subTest(mode=oct(mode), parallel=parallel):
                    self.app("up")
                    self.close(self.secrets, mode)
                    _, said = self.stops(*parallel, STUB_INFO="8 7000000000")
                    self.assertEqual(said, self.no_rights(f"open {self.secrets} and write to it"))
                    # With its rights back, this user stands in for root: the command that the
                    # message names, then the same start again.
                    self.secrets.chmod(0o700)
                    result, _ = self.app("down")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(self.goes_on(), [])

    @NOT_AS_ROOT
    def test_a_file_of_another_user_in_this_user_s_directory_stops_the_start(self) -> None:
        # What `sudo make up` leaves in a directory this user made: root's password.
        for name, mode, what, kept in (
            ("eoa-app-stub.env", 0o000, "read {}", ""),
            (".gitignore", 0o400, "write to {}", KEPT_HINT),
        ):
            with self.subTest(name):
                self.app("up")
                self.close(self.secrets / name, mode)
                _, said = self.stops()
                self.assertEqual(said, self.no_rights(what.format(self.secrets / name), kept))
                result, _ = self.app("down")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(self.secrets.exists())

    @NOT_AS_ROOT
    def test_the_way_out_works_for_a_linked_directory_too(self) -> None:
        # `sudo make up` in a directory of this user, named by a link: root's .gitignore.
        real = Path(self.tmp.name) / "real"
        real.mkdir()
        self.secrets.symlink_to(real)
        self.app("up")
        self.close(self.secrets / ".gitignore", 0o400)
        _, said = self.stops()
        self.assertEqual(said, self.no_rights(f"write to {self.secrets / '.gitignore'}"))
        result, _ = self.app("down")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.goes_on(), [])

    @NOT_AS_ROOT
    def test_a_directory_this_user_cannot_make_stops_the_start(self) -> None:
        parent = Path(self.tmp.name) / "made by an administrator"
        parent.mkdir()
        self.close(parent, 0o500)
        self.secrets = parent / "the app"
        self.assertEqual(self.stops()[1], NO_PARENT_RIGHTS.format(secrets=self.secrets))

    def test_a_path_that_is_no_directory_stops_the_start_and_is_left_as_it_is(self) -> None:
        self.secrets.write_text("mine", encoding="utf-8")
        self.assertEqual(self.stops()[1], NO_DIRECTORY.format(secrets=self.secrets))
        self.assertEqual(self.secrets.read_text(encoding="utf-8"), "mine")
        self.secrets.unlink()
        self.secrets.symlink_to(Path(self.tmp.name) / "nowhere")
        self.assertEqual(self.stops()[1], NO_DIRECTORY.format(secrets=self.secrets))

    def test_a_directory_this_user_can_write_to_changes_nothing(self) -> None:
        self.assertEqual(self.goes_on(), [])
        self.log.unlink()
        self.assertEqual(self.goes_on(), [])
        first = self.read("")
        for mode in (0o700, 0o755, 0o300):
            with self.subTest(oct(mode)):
                self.secrets.chmod(mode)
                self.log.unlink()
                self.assertEqual(self.goes_on(), [])
                self.assertEqual(self.read(""), first)
        self.secrets.chmod(0o700)
        # An empty file is replaced, whoever may read it, as before, once no Postgres runs.
        self.app("down")
        self.secrets.mkdir(mode=0o700)
        self.env_file.write_text("", encoding="utf-8")
        self.env_file.chmod(0o000)
        self.assertEqual(self.goes_on(), [])
        self.assertGreater(self.env_file.stat().st_size, 64)

    @NOT_AS_ROOT
    def test_the_way_out_names_neither_the_it_id_nor_the_directory_when_they_are_the_defaults(self):
        # The script alone, in a directory of the test: `make` would look at the checkout's own.
        where = Path(self.tmp.name)
        secrets = where / ".eoa-app"
        secrets.mkdir()
        self.close(secrets, 0o000)
        given = ["eoa-app-local", "8000", "local", ".eoa-app", ".eoa-app/eoa-app-local.env"]
        result = shown(
            subprocess.run(
                ["/bin/sh", str(MACHINE_SH), *given],
                capture_output=True,
                text=True,
                check=False,
                cwd=where,
                env=self.env,
            )
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        said = NO_RIGHTS.format(
            what="open .eoa-app and write to it", command="sudo make down", kept=KEPT_HINT
        )
        self.assertEqual(result.stderr, f"{said}\n")

    # --- the order, the figures and the tools ----------------------------------------------------

    def test_nothing_is_pulled_or_built_before_the_checks_end_when_make_runs_in_parallel(self):
        # The check fails late: a build that did not wait for it would be in the log.
        for check in (COMPOSE_CHECK, BUILDX_CHECK, ENGINE, WEB):
            with self.subTest(check):
                self.stops("-j4", fail=check, STUB_FAIL_AFTER="1")

    def test_targets_named_together_run_one_after_the_other_whatever_make_is_told(self) -> None:
        # #246, AC9: `make -j` of `down` and `up` would otherwise start what is being removed.
        for _ in range(3):
            self.app("up")
            self.log.unlink()
            result, calls = self.app("down", "", "up", "-j8")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(" down --volumes", calls[0])
            self.assertIn(" up --detach ", calls[-1])
            self.assertEqual({*self.stack()}, {*SERVICES})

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
                given = ["eoa-app-stub", str(port), "stub", str(self.secrets), str(self.env_file)]
                env = {
                    "PATH": str(bin_dir),
                    "STUB_LOG": str(self.log),
                    "STUB_INFO": f"4 {memory}",
                    "STUB_PORTS": ports,
                }
                command = ["/bin/sh", str(MACHINE_SH), *given]
                result = shown(
                    subprocess.run(command, env=env, capture_output=True, text=True, check=False)
                )
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
                self.assertIn(words, result.stderr)


if __name__ == "__main__":
    unittest.main()
