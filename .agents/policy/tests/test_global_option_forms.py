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

#1702 extends the reading to docker compose's own options, which cluster the same way
(`-vf x.yml`), and fails closed on a docker or compose option the tables do not know
(`docker --orchestrator swarm stop y`): the command is denied and the reason names it.

#1796 and #1803 (ticket 102.1, #1819): the compose-lifecycle rule read an option value as one
run of characters without a leading dash or a space, so a value of `-` (`-f -`, a file on
standard input) or a quoted value with a space (`-p 'a b'`) hid the verb. The verb is now read
from the words as the shell splits them; an option whose value the shell builds at run time
(`-p "$NAME"`) denies the command for every caller without asking the project's `exempt()`.

#1822 (ticket 108.5, #1843): so does a subcommand word with an unquoted glob character or a
tilde (`docker compose -p x d*`), which the shell may turn into a lifecycle verb.
These tests only classify command strings with policy.evaluate; none is run.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_global_option_forms.py'
"""
import sys
import types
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


class ComposeOptionClustersTest(unittest.TestCase):
    """#1702 AC1: docker compose's own short options cluster as pflag reads them, so a
    cluster gives up its value by compose's arity and the real subcommand is judged."""

    PROGRAMS = ("docker compose", "docker-compose", "docker -D compose", "sudo docker compose",
                "/usr/bin/docker compose")

    def test_an_unread_subcommand_after_a_cluster_is_judged(self):
        # As after `-f x.yml` (#1027): the main session is asked, a subagent denied.
        for program in self.PROGRAMS:
            for form in ("-vf x.yml", "-hvf x.yml", "-vp proj", "-vfx.yml", "-vf=x.yml",
                         "-f x.yml -vp proj"):
                command = f"{program} {form} $VERB y"
                with self.subTest(command=command):
                    self.assertEqual(decision(command).action, "ask")
                    self.assertEqual(decision(command, "implementer").action, "deny")

    def test_a_destructive_subcommand_after_a_cluster_is_denied(self):
        for program in self.PROGRAMS:
            for form in ("-vf x.yml", "-pf x.yml", "-vpproj", "-vf x.yml -pproj"):
                command = f"{program} {form} down"
                for agent in AGENTS:
                    with self.subTest(command=command, agent=agent):
                        self.assertEqual(decision(command, agent).action, "deny")

    def test_reads_after_a_cluster_stay_allowed(self):
        for form in ("-vf x.yml", "-vpproj", "-vfx.yml", "--verbose -f x.yml",
                     "--dry-run -p proj", "--env-file .env -f x.yml"):
            for verb in ("ps", "logs", "config"):
                command = f"docker compose {form} {verb}"
                with self.subTest(command=command):
                    self.assertEqual(decision(command).action, "allow")

    def test_an_unknown_compose_option_is_denied_and_named(self):
        for option in ("-vX", "-X", "--frobnicate", "--frobnicate=1"):
            for sub in ("ps", "x.yml $VERB y", "x.yml down"):
                command = f"docker compose {option} {sub}"
                for agent in AGENTS:
                    with self.subTest(command=command, agent=agent):
                        result = decision(command, agent)
                        self.assertEqual(result.action, "deny")
                        self.assertIn(option, result.reason)


class UnknownDockerLongOptionTest(unittest.TestCase):
    """#1702 AC2: a long docker global option the policy does not know fails closed: it may
    take the next word as its value (`--orchestrator swarm`) and hide the subcommand."""

    def test_an_unknown_long_option_is_denied_and_named(self):
        for option in ("--orchestrator", "--orchestrator=swarm", "--kubeconfig"):
            for sub in ("swarm stop y", "ps", "stop y"):
                for runner in ("docker", "sudo docker", "/usr/bin/docker"):
                    command = f"{runner} {option} {sub}"
                    for agent in AGENTS:
                        with self.subTest(command=command, agent=agent):
                            result = decision(command, agent)
                            self.assertEqual(result.action, "deny")
                            self.assertIn(option, result.reason)

    def test_known_long_options_stay_allowed_for_reads(self):
        for form in ("--debug", "--tls --tlsverify", "--config d", "--host=tcp://x",
                     "--context ctx", "--log-level debug", "--tlscacert ca.pem"):
            for sub in ("ps", "compose ps", "exec y ls", "cp y:/a b"):
                command = f"docker {form} {sub}"
                with self.subTest(command=command):
                    self.assertEqual(decision(command).action, "allow")


def exempting(calls, cleared=None):
    """A project whose exempt() records each segment it is asked about in `calls`, and clears
    every compose-lifecycle command, or only those whose segment ends in `cleared`."""
    def exempt(rule_id, segment, config):
        calls.append(segment)
        return rule_id == "compose-lifecycle" and (cleared is None or segment.endswith(cleared))
    return types.SimpleNamespace(RULES=(), exempt=exempt)


def judged(command, agent=None, project=None):
    return policy.evaluate(command, {}, project=project, agent=agent)


# The ways a docker compose command reaches the policy (#1819).
COMPOSE_PROGRAMS = ("docker compose", "docker-compose", "sudo docker compose",
                    "docker -D compose", "/usr/bin/docker compose")
LIFECYCLE_VERBS = ("up -d", "down", "stop", "run web ls")
READ_VERBS = ("ps", "logs", "config")


class ComposeStdinFileTest(unittest.TestCase):
    """#1819 AC1 (#1796): `-` is a legal option value, the Compose file on standard input, and
    the lifecycle verb after it is judged."""

    REPORTED = ("docker compose -f - up -d", "docker compose -p other -f - up -d",
                "docker-compose -f - down", "docker compose --file - up")
    FORMS = ("-f -", "--file -", "-p other -f -", "-f - -p other", "-f x.yml -f -",
             "--env-file - -f -", "-vf -")

    def test_the_reported_forms_are_denied(self):
        for command in self.REPORTED:
            for agent in AGENTS:
                with self.subTest(command=command, agent=agent):
                    self.assertEqual(decision(command, agent).action, "deny")

    def test_every_program_and_verb_is_denied(self):
        for program in COMPOSE_PROGRAMS:
            for form in self.FORMS:
                for verb in LIFECYCLE_VERBS:
                    command = f"{program} {form} {verb}"
                    with self.subTest(command=command):
                        self.assertEqual(decision(command, "implementer").action, "deny")

    def test_through_a_pipe_and_a_here_document(self):
        for command in ("cat x.yml | docker compose -f - up -d",
                        "docker compose -f - down <<'EOF'\nservices: {}\nEOF",
                        "printf 'services: {}' | docker-compose -p other -f - stop"):
            for agent in AGENTS:
                with self.subTest(command=command, agent=agent):
                    self.assertEqual(decision(command, agent).action, "deny")

    def test_reads_keep_their_decision(self):
        for program in COMPOSE_PROGRAMS[:2]:
            for form in self.FORMS:
                for verb in READ_VERBS + ("run --no-deps web ls",):
                    command = f"{program} {form} {verb}"
                    with self.subTest(command=command):
                        self.assertEqual(decision(command).action, "allow")


class ComposeQuotedValueTest(unittest.TestCase):
    """#1819 AC2 (#1803): an option value is read after shell unquoting, so a quoted value, a
    value with a space or a backslash escape, and an option and its value written as one
    quoted word do not hide the lifecycle verb."""

    REPORTED = ("docker compose -p 'a b' down", 'docker compose -p "a b" down',
                "docker-compose -p 'a b' stop", "docker compose -f 'my file.yml' up -d",
                "docker compose '--profile=a b' down", "docker compose '-f -' up -d",
                "docker compose -p a\\ b down")
    FORMS = ("-p 'a b'", '-p "a b"', "-p a\\ b", "-p $'a b'", "--project-name 'a b'",
             "--project-name='a b'", "-f 'my file.yml'", "'--profile=a b'", "'-f -'",
             "'-p a b'", "-f 'a b.yml' -p 'c d'", "'--env-file' '.e nv'")

    def test_the_reported_forms_are_denied(self):
        for command in self.REPORTED:
            for agent in AGENTS:
                with self.subTest(command=command, agent=agent):
                    self.assertEqual(decision(command, agent).action, "deny")

    def test_every_program_and_verb_is_denied(self):
        for program in COMPOSE_PROGRAMS:
            for form in self.FORMS:
                for verb in LIFECYCLE_VERBS:
                    command = f"{program} {form} {verb}"
                    with self.subTest(command=command):
                        self.assertEqual(decision(command, "implementer").action, "deny")

    def test_reads_keep_their_decision(self):
        for form in self.FORMS:
            for verb in READ_VERBS:
                command = f"docker compose {form} {verb}"
                with self.subTest(command=command):
                    self.assertEqual(decision(command).action, "allow")

    def test_the_project_exempt_judges_the_unquoted_name(self):
        # exempt() is asked once the name is read, and clears only its own project.
        own, other = [], []
        self.assertEqual(judged("docker compose -p 'a b' down", "implementer",
                                exempting(own, cleared=" down")).action, "allow")
        self.assertEqual(own, ["docker compose -p 'a b' down"])
        self.assertEqual(judged("docker compose -p 'a b' down", "implementer",
                                exempting(other, cleared="-p mine down")).action, "deny")
        self.assertEqual(other, ["docker compose -p 'a b' down"])


class UnreadComposeOptionTest(unittest.TestCase):
    """#1819 AC3: an option before a lifecycle verb whose value, or the option itself, the
    policy cannot read denies the command for every caller, names the option, and is never
    shown to the project's exempt(), which is asked only about a name the policy read."""

    # Each form with the option the reason names.
    FORMS = (('-p "$NAME"', "-p"), ("-p $NAME", "-p"), ("-p ${NAME}", "-p"),
             ('-p "$(cat name)"', "-p"), ("-p `cat name`", "-p"), ('-f "$FILE"', "-f"),
             ('--project-name="$NAME"', "--project-name"), ('-f x.yml -p"$NAME"', "-p"),
             ('--env-file "$(pwd)/.env"', "--env-file"), ("-p a$(id -u)", "-p"),
             ("--frobnicate x", "--frobnicate"), ("-vX x", "-vX"),
             # A process substitution, which _split cuts out of its word (review of PR #1821).
             ("-f <(cat x.yml)", "-f"), ("-p a -f <(cat x.yml)", "-f"),
             ("--env-file <(cat e)", "--env-file"), ("-f >(cat)", "-f"),
             ("--file=<(cat x.yml)", "--file"),
             # A value the shell expands without a `$` or a backtick: a tilde prefix, a glob
             # character, a brace expansion.
             ("-p ~", "-p"), ("-p ~user", "-p"), ("-p a*", "-p"), ("-p 'a'*", "-p"),
             ("-p a?", "-p"), ("-p {a,b}", "-p"), ("-p x{a,}", "-p"), ("-p{a,b}", "-p"),
             ("-f x.yml --project-name=~", "--project-name"))

    # The review's process-substitution lines, each with the option the reason names.
    SUBSTITUTED = (("docker compose -f <(cat x.yml) down", "-f"),
                   ("docker compose -f <(cat x.yml) up -d", "-f"),
                   ("docker compose -p a -f <(cat x.yml) stop", "-f"),
                   ("docker compose --env-file <(cat e) down", "--env-file"),
                   ("docker compose -f >(cat) down", "-f"),
                   ("docker-compose -f <(cat x.yml) down", "-f"))

    def test_a_process_substitution_value_is_denied_and_never_exempted(self):
        for command, option in self.SUBSTITUTED:
            for agent in AGENTS:
                calls = []
                with self.subTest(command=command, agent=agent):
                    result = judged(command, agent, exempting(calls))
                    self.assertEqual(result.action, "deny")
                    self.assertIn(option, result.reason)
                    self.assertEqual(calls, [])

    def test_a_process_substitution_value_denies_any_verb(self):
        # A new decision (review of PR #1821), not an AC4 one: the cut leaves the verb in a
        # command of its own, so a read verb after a process substitution is denied too.
        for command in ("docker compose -f <(cat x.yml) ps", "docker compose -f >(cat) logs"):
            for agent in AGENTS:
                with self.subTest(command=command, agent=agent):
                    result = decision(command, agent)
                    self.assertEqual(result.action, "deny")
                    self.assertIn("global option -f", result.reason)

    def test_a_glob_before_a_lifecycle_verb_names_the_option(self):
        # The older check names the word (`a*`); on a lifecycle line the option is named.
        for agent in AGENTS:
            with self.subTest(agent=agent):
                result = decision("docker compose -p a* down", agent)
                self.assertEqual(result.action, "deny")
                self.assertIn("global option -p", result.reason)

    def test_a_quoted_shell_character_is_read_and_exempted(self):
        # Quoted, a tilde, a glob character, or a brace is part of the name the policy reads.
        for command in ("docker compose -p '~' down", "docker compose -p 'a*' down",
                        'docker compose -p "{a,b}" down', "docker compose -p a\\? down"):
            calls = []
            with self.subTest(command=command):
                self.assertEqual(judged(command).action, "deny")
                self.assertEqual(judged(command, "implementer", exempting(calls)).action,
                                 "allow")
                self.assertEqual(len(calls), 1)

    def test_denied_for_every_caller_and_named(self):
        for program in COMPOSE_PROGRAMS:
            for form, option in self.FORMS:
                for verb in ("down", "up -d"):
                    command = f"{program} {form} {verb}"
                    for agent in AGENTS:
                        with self.subTest(command=command, agent=agent):
                            result = decision(command, agent)
                            self.assertEqual(result.action, "deny")
                            self.assertIn(option, result.reason)

    def test_the_project_exempt_is_not_asked(self):
        for form, option in self.FORMS:
            command = f"docker compose {form} down"
            calls = []
            with self.subTest(command=command):
                result = judged(command, "implementer", exempting(calls))
                self.assertEqual(result.action, "deny")
                self.assertIn(option, result.reason)
                self.assertEqual(calls, [])

    def test_a_read_name_is_still_exempted(self):
        # The reference row: a plain name reaches exempt(), which clears it.
        for command in ("docker compose -p ab down", "docker compose -p 'a b' -f - up -d"):
            calls = []
            with self.subTest(command=command):
                self.assertEqual(judged(command).action, "deny")
                self.assertEqual(judged(command, "implementer", exempting(calls)).action,
                                 "allow")
                self.assertEqual(len(calls), 1)

    def test_reads_with_an_unread_value_keep_their_decision(self):
        for command in ('docker compose -p "$NAME" ps', 'docker compose -f "$FILE" logs',
                        'docker compose -p "$(cat name)" config', "docker compose -p ~ ps",
                        "docker compose -p ~user logs", "docker compose -p {a,b} config"):
            with self.subTest(command=command):
                self.assertEqual(decision(command).action, "allow")


class ExpandedComposeVerbTest(unittest.TestCase):
    """#1822 (ticket 108.5, #1843): a docker compose subcommand word with an unquoted glob
    character or tilde, which the shell may turn into a lifecycle verb from a file name, is
    denied for every caller, names the word as typed, and is never shown to exempt(). Braces
    in the verb position, a quoted verb, another program's glob and a glob after a read verb
    keep their decision (AC3, AC4). Each command is classified, never run."""

    # AC1: the seven reported forms, each with the verb word the reason names.
    REPORTED = (("docker compose -p x d*", "d*"), ("docker compose -p x dow?", "dow?"),
                ("docker compose -p x [d]own", "[d]own"),
                ("docker compose -p x ~/down", "~/down"), ("docker compose d*", "d*"),
                ("docker-compose -p x d*", "d*"), ("docker-compose dow?", "dow?"))
    # Verb words the shell expands, each with the word as typed in the reason.
    VERBS = (("d*", "d*"), ("u?", "u?"), ("[s]top", "[s]top"), ("~", "~"),
             ("~/down", "~/down"), ("\\d*", "d*"), ("'d'*", "d*"), ("{d*,ps}", "d*"))
    FORMS = ("", "-p x", "-f x.yml -p x", "--project-name=x")

    def test_the_reported_forms_are_denied_and_named(self):
        for command, word in self.REPORTED:
            for agent in AGENTS:
                with self.subTest(command=command, agent=agent):
                    result = decision(command, agent)
                    self.assertEqual(result.action, "deny")
                    self.assertIn(f"docker compose subcommand {word}:", result.reason)

    def test_every_program_and_form_is_denied(self):
        for program in COMPOSE_PROGRAMS:
            for form in self.FORMS:
                for verb, word in self.VERBS:
                    command = " ".join(part for part in (program, form, verb) if part)
                    for agent in AGENTS:
                        with self.subTest(command=command, agent=agent):
                            result = decision(command, agent)
                            self.assertEqual(result.action, "deny")
                            self.assertIn(f"subcommand {word}:", result.reason)

    def test_the_project_exempt_is_not_asked(self):
        # AC2: exempt() clears every compose-lifecycle command it is shown, the project `x`
        # included, yet it is never asked and the command stays denied.
        for command, word in self.REPORTED:
            for agent in AGENTS:
                calls = []
                with self.subTest(command=command, agent=agent):
                    result = judged(command, agent, exempting(calls))
                    self.assertEqual(result.action, "deny")
                    self.assertIn(f"subcommand {word}:", result.reason)
                    self.assertEqual(calls, [])

    def test_a_brace_in_the_verb_position_stays_denied(self):
        # AC3, a pin: the policy reads the words a brace makes, as on the base.
        for program in ("docker compose", "docker-compose"):
            for verb in ("{down,ps}", "d{own,}"):
                command = f"{program} -p x {verb}"
                for agent in AGENTS:
                    with self.subTest(command=command, agent=agent):
                        result = decision(command, agent)
                        self.assertEqual(result.action, "deny")
                        self.assertIn("Destructive docker compose", result.reason)

    def test_other_globs_keep_their_decision(self):
        # AC4, a pin: the decisions of the base for a quoted verb, another program's glob and
        # a glob after a read verb, for the main session and a subagent.
        for command, expected in (("docker compose -p x 'd*'", ("ask", "deny")),
                                  ('docker compose -p x "dow?"', ("ask", "deny")),
                                  ("docker-compose '[d]own'", ("ask", "deny")),
                                  ("docker ps*", ("ask", "deny")),
                                  ("docker compose -p x logs web*", ("allow", "allow")),
                                  ("docker compose ps ~/x", ("allow", "allow")),
                                  ("docker-compose -p x config d*", ("allow", "allow"))):
            for agent, action in zip(AGENTS, expected):
                with self.subTest(command=command, agent=agent):
                    self.assertEqual(decision(command, agent).action, action)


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
