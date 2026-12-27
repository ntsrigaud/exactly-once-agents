"""The application's two commands, `make app-up` and `make app-down`, against a stand-in `docker`
(ticket 5.5, #169, AC5; ADR 0012, Section 7).

The stand-in notes each call and the password Compose would read, so the tests show that one is
made, that it is the same on a second start, and that it is never printed. No container is
started: the maintainer starts the real stack.

Run: make docker-test
"""

from __future__ import annotations

import re
import stat
import subprocess
import unittest
from pathlib import Path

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
    *"$STUB_FAIL"*) echo "stub docker: $* fails" >&2; exit 1 ;;
  esac
fi
case "$*" in
  "ps -a "*) printf '%s' "${STUB_LEFT:-}" ;;
esac
exit 0
"""


class AppTargets(StubDocker):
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

    # --- the start -------------------------------------------------------------------------------

    def test_app_up_builds_both_images_then_starts_the_stack_and_waits_for_it(self) -> None:
        result, calls = self.app("app-up")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 4, calls)
        self.assertEqual(calls[0], COMPOSE_CHECK)
        self.assertEqual(calls[1], "build -f docker/Dockerfile -t eoa-app:stub .")
        self.assertRegex(calls[2], r"^build .* -t eoa-llm:stub docker/llm$")
        self.assertEqual(
            calls[3],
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


if __name__ == "__main__":
    unittest.main()
