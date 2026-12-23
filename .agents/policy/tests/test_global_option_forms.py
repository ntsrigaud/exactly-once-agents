"""Every form of a global option leaves the subcommand visible to the deny rules (#1686).

The policy builds the segment its rules match from the command with the program's global
options removed (`_strip_globals`). docker reads its options with pflag, which takes a short
option's value as the next word, attached (`-Htcp://x`), or after `=` (`-H=tcp://x`), and lets
short options cluster (`-DH tcp://x`, `-DHtcp://x`). The parser read a cluster as one flag
without a value, so `docker -DH tcp://x stop y` reached the rules as `docker tcp://x stop y`
and no deny matched.

- AC1: a cluster that ends in a value-taking option, or carries its value attached, gives up
  its value, and the real subcommand is judged.
- AC2: a short-option group the parser does not recognise denies the command, naming the group.
- AC3: decisions that were right stay unchanged (the reads below stay allowed).
- AC4: a table covers clustered and attached forms for docker, docker compose, docker
  container, docker-compose, git, the wrappers (`sudo`, `command`, `exec`, `env`), and a path
  to the binary.

git matches its global options exactly, with no bundled or attached short options (git.c,
handle_options): `git -Cx push` exits with `unknown option`. The policy reads such a word as
an option git does not know, so the main session is asked and a subagent denied (#990).

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_global_option_forms.py'
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import policy  # noqa: E402

AGENTS = (None, "implementer")

# The docker global options before the subcommand, in every form pflag accepts that hides
# the subcommand from a parser that reads a cluster as one flag, or an attached value as none.
DOCKER_FORMS = (
    "-DH tcp://x", "-Dc ctx", "-Dl debug", "-DDH tcp://x", "-vDH tcp://x",
    "-DHtcp://x", "-Htcp://x", "-Dcctx", "-Dldebug",
    "-H=tcp://x", "-DH=tcp://x", "-c=ctx", "-D=true -H tcp://x", "--host=tcp://x",
    "--debug -DH tcp://x", "-D -H tcp://x",
)

# The destructive subcommands, one per rule the docker options could hide.
DOCKER_DENIED = (
    "stop y", "rm -f y", "container stop y", "container rm y", "compose down",
    "compose -f x.yml down", "system prune -f", "image rm z", "service rm s",
)

# The ways a docker command reaches the policy.
RUNNERS = ("docker", "/usr/bin/docker", "sudo docker", "sudo -u root docker",
           "command docker", "exec docker", "env docker", "sudo /usr/bin/docker")

# Reads stay allowed in every form (AC3).
DOCKER_READS = ("ps", "compose ps", "container ls", "images", "compose -f x.yml logs")


def decision(command, agent=None):
    return policy.evaluate(command, {}, project=None, agent=agent)


class ClusteredDockerOptionsTest(unittest.TestCase):
    """AC1 and AC4: every form of a docker global option leaves the subcommand to the rules."""

    def test_the_reported_cases_are_denied(self):
        for command in ("docker -DH tcp://x stop y", "docker -Dc ctx rm -f y",
                        "docker -DH tcp://x compose down"):
            for agent in AGENTS:
                with self.subTest(command=command, agent=agent):
                    self.assertEqual(decision(command, agent).action, "deny")

    def test_every_form_through_every_runner_is_denied(self):
        for runner in RUNNERS:
            for form in DOCKER_FORMS:
                for sub in DOCKER_DENIED:
                    command = f"{runner} {form} {sub}"
                    with self.subTest(command=command):
                        self.assertEqual(decision(command).action, "deny")

    def test_a_subagent_is_denied_every_form(self):
        for form in DOCKER_FORMS:
            for sub in DOCKER_DENIED:
                command = f"docker {form} {sub}"
                with self.subTest(command=command):
                    self.assertEqual(decision(command, "implementer").action, "deny")

    def test_reads_stay_allowed_in_every_form(self):
        for form in DOCKER_FORMS:
            for sub in DOCKER_READS:
                command = f"docker {form} {sub}"
                with self.subTest(command=command):
                    self.assertEqual(decision(command).action, "allow")

    def test_a_subcommand_the_shell_builds_is_unread_after_every_form(self):
        # As after `-H tcp://x` (#1027): the main session is asked, a subagent denied.
        for form in DOCKER_FORMS:
            command = f"docker {form} $VERB y"
            with self.subTest(command=command):
                self.assertEqual(decision(command).action, "ask")
                self.assertEqual(decision(command, "implementer").action, "deny")

    def test_project_rules_see_the_whole_cluster_as_globals(self):
        words = ("docker", "-DH", "tcp://x", "stop", "y")
        self.assertEqual(policy._global_words(words), ("-DH", "tcp://x"))
        self.assertEqual(policy._global_words(("docker", "-DHtcp://x", "stop", "y")),
                         ("-DHtcp://x",))


class ComposeOptionFormsTest(unittest.TestCase):
    """AC4: docker compose's own options, attached to their value, do not hide the verb."""

    def test_attached_compose_options_are_denied(self):
        for program in ("docker compose", "docker-compose", "docker -DH tcp://x compose",
                        "sudo docker compose"):
            for form in ("-fx.yml", "-f./x.yml", "-f/tmp/x.yml", "-pproj", "-p=proj",
                         "--file=./x.yml", "-f x.yml -pproj", "--project-directory=/srv/app"):
                command = f"{program} {form} down"
                with self.subTest(command=command):
                    self.assertEqual(decision(command).action, "deny")

    def test_attached_compose_reads_stay_allowed(self):
        for form in ("-fx.yml", "-f/tmp/x.yml", "-pproj"):
            for verb in ("ps", "logs", "config"):
                command = f"docker compose {form} {verb}"
                with self.subTest(command=command):
                    self.assertEqual(decision(command).action, "allow")


class UnknownDockerGroupTest(unittest.TestCase):
    """AC2: a short-option group the parser does not recognise denies the command."""

    def test_an_unknown_group_is_denied_and_named(self):
        for group in ("-X", "-DX", "-Dx", "-DXH", "-Q=1"):
            for sub in ("ps", "stop y", "tcp://x stop y"):
                command = f"docker {group} {sub}"
                for agent in AGENTS:
                    with self.subTest(command=command, agent=agent):
                        result = decision(command, agent)
                        self.assertEqual(result.action, "deny")
                        self.assertIn(group, result.reason)

    def test_through_a_wrapper_and_a_path(self):
        for command in ("sudo docker -DX tcp://x stop y", "/usr/bin/docker -X tcp://x stop y",
                        "command docker -X ps"):
            with self.subTest(command=command):
                self.assertEqual(decision(command).action, "deny")


class GitOptionFormsTest(unittest.TestCase):
    """AC4: git takes no clustered or attached global options; the policy never allows one."""

    COMMANDS = ("git -Cdir push origin main", "git -C dir -cx=y push origin main",
                "git -cuser.name=x push origin main", "git -pC dir push origin main",
                "git -Pcx=y merge feature", "git -C=dir push origin main",
                "git -Cdir merge feature", "git -pP merge feature")

    def test_main_session_is_asked_and_subagent_denied(self):
        for command in self.COMMANDS:
            with self.subTest(command=command):
                self.assertIn(decision(command).action, ("ask", "deny"))
                self.assertEqual(decision(command, "implementer").action, "deny")


if __name__ == "__main__":
    unittest.main()
