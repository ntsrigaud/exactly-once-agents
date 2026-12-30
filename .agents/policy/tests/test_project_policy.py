"""Tests for this project's policy extension, .agents/policy/project_policy.py (ADR 0003).

Agents run this project's own Docker commands, `eoa-` names only (plan Section 5.4, issue #4):
each allowed form is allowed and each other case stays denied, one test per form or case,
the host-reaching forms of the maintainer decisions of 2026-12-21 included, with `-v` limited
to named and anonymous volumes, the `--mount` types and the `docker volume create` options.
The module loads the project file by path, never the policy's default, so the template's
isolation of its own tests (policy_isolation.py) does not reach it.

Run: python3 -m unittest discover -s .agents/policy/tests -p 'test_project_policy.py'
"""
import sys
import unittest
from pathlib import Path

POLICY_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(POLICY_DIR))

import policy  # noqa: E402

PROJECT_FILE = POLICY_DIR / "project_policy.py"
COMPOSE = "docker compose -p eoa-probe -f deploy/compose.yaml"
RUN = "docker run --rm"


class ProjectPolicyTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project = policy.load_project_policy(PROJECT_FILE)

    def decide(self, command, agent=None):
        return policy.evaluate(command, policy.load_config(), project=self.project,
                               agent=agent).action

    def assert_allowed(self, command):
        for agent in (None, "implementer"):
            with self.subTest(command=command, agent=agent):
                self.assertEqual(self.decide(command, agent), "allow")

    def assert_denied(self, command):
        for agent in (None, "implementer"):
            with self.subTest(command=command, agent=agent):
                self.assertEqual(self.decide(command, agent), "deny")

    def without(self, *rule_ids):
        """The project policy as it would be with the named rules deleted from the file: gone
        from `RULES` and from `_SEGMENT_RULES`, which `exempt` reads. Taken out of `RULES`
        alone, a rule still keeps `exempt` from lifting the template's deny, and a form only
        that rule holds back looks denied by the template (#240)."""
        import re
        project = policy.load_project_policy(PROJECT_FILE)
        project.RULES = [rule for rule in project.RULES if rule.id not in rule_ids]
        project._SEGMENT_RULES = tuple(re.compile(rule.pattern) for rule in project.RULES
                                       if rule.assignments is None)
        return project

    def decide_with(self, project, command, agent=None):
        return policy.evaluate(command, policy.load_config(), project=project,
                               agent=agent).action

    def own_reason(self, command):
        """The reason a project rule gives for `command`: the template's `compose-lifecycle`
        rule, which comes first since v0.38.0, is left out."""
        from unittest import mock
        rules = tuple(rule for rule in policy.SHARED_RULES if rule.id != "compose-lifecycle")
        with mock.patch.object(policy, "SHARED_RULES", rules):
            return policy.evaluate(command, policy.load_config(), project=self.project).reason


class ProjectFileTest(ProjectPolicyTestCase):
    def test_the_project_file_defines_exempt(self):
        self.assertIsNotNone(self.project, f"{PROJECT_FILE} is missing")
        self.assertTrue(callable(getattr(self.project, "exempt", None)))


class AllowedFormsTest(ProjectPolicyTestCase):
    """AC1: every command plan Section 5.4 allows is allowed, one test per form."""

    def test_compose_up(self):
        self.assert_allowed(f"{COMPOSE} up -d --wait")

    def test_compose_down(self):
        self.assert_allowed(f"{COMPOSE} down -v --remove-orphans")

    def test_compose_build(self):
        self.assert_allowed(f"{COMPOSE} build")

    def test_compose_stop(self):
        self.assert_allowed(f"{COMPOSE} stop payments")

    def test_compose_restart(self):
        self.assert_allowed(f"{COMPOSE} restart email")

    def test_compose_kill(self):
        self.assert_allowed(f"{COMPOSE} kill agent-host")

    def test_compose_rm(self):
        self.assert_allowed(f"{COMPOSE} rm --stop --force runner")

    def test_compose_create(self):
        self.assert_allowed(f"{COMPOSE} create")

    def test_compose_start(self):
        self.assert_allowed(f"{COMPOSE} start postgres")

    def test_compose_run(self):
        self.assert_allowed(f"{COMPOSE} run --rm runner pytest")

    def test_compose_with_long_options(self):
        self.assert_allowed("docker compose --project-name=eoa-it-s1 --file deploy/compose.yaml "
                            "up -d")

    def test_compose_after_cd_and_with_a_quoted_project(self):
        self.assert_allowed(f"cd /tmp && docker compose -p 'eoa-mx-3' -f ./deploy/compose.yaml down")

    def test_docker_stop(self):
        self.assert_allowed("docker stop -t 5 eoa-dev-postgres-1 eoa-dev-payments-1")

    def test_docker_kill(self):
        self.assert_allowed("docker kill --signal=SIGKILL eoa-dev-runner-1")

    def test_docker_rm(self):
        self.assert_allowed("docker rm -fv eoa-dev-email-1")

    def test_docker_start(self):
        self.assert_allowed("docker start eoa-dev-postgres-1")

    def test_docker_restart(self):
        self.assert_allowed("docker restart eoa-dev-agent-host-1")

    def test_docker_image_rm_of_eoa_app_tags(self):
        self.assert_allowed("docker image rm eoa-app:6b2aa2a eoa-app")

    def test_make_it_up(self):
        self.assert_allowed("make it-up")

    def test_make_it_down(self):
        self.assert_allowed("make it-down")

    def test_make_it(self):
        self.assert_allowed("make it")

    def test_make_matrix_local(self):
        self.assert_allowed("make matrix-local")


class StillDeniedTest(ProjectPolicyTestCase):
    """AC2: the same verbs on anything else, pruning, `--privileged` and the Docker socket
    stay denied, one test per case."""

    def test_compose_on_another_project(self):
        self.assert_denied("docker compose -p shared -f deploy/compose.yaml down")

    def test_compose_on_a_project_that_only_contains_eoa(self):
        self.assert_denied("docker compose -p my-eoa-dev -f deploy/compose.yaml down")

    def test_compose_without_a_project_name(self):
        self.assert_denied("docker compose -f deploy/compose.yaml down")

    def test_compose_without_a_file(self):
        self.assert_denied("docker compose -p eoa-probe down")

    def test_compose_with_a_file_outside_deploy(self):
        self.assert_denied("docker compose -p eoa-probe -f ../other/compose.yaml down")

    def test_compose_with_a_second_file_outside_deploy(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/compose.yaml "
                           "-f /srv/compose.yaml up -d")

    def test_compose_with_a_second_project_after_the_verb(self):
        self.assert_denied(f"{COMPOSE} down -p shared")

    def test_compose_with_an_unknown_global_option(self):
        self.assert_denied("docker compose --project-directory /srv -p eoa-probe "
                           "-f deploy/compose.yaml down")

    def test_compose_verb_outside_the_list(self):
        self.assert_denied(f"{COMPOSE} pause")

    def test_compose_watch(self):
        self.assert_denied(f"{COMPOSE} watch")

    def test_legacy_docker_compose_binary(self):
        self.assert_denied("docker-compose -p eoa-probe -f deploy/compose.yaml down")

    def test_compose_down_then_another_project_in_the_same_line(self):
        self.assert_denied(f"{COMPOSE} down && docker compose -p shared down")

    def test_docker_stop_of_another_container(self):
        self.assert_denied("docker stop shared-postgres")

    def test_docker_kill_of_another_container(self):
        self.assert_denied("docker kill shared-postgres")

    def test_docker_rm_of_another_container(self):
        self.assert_denied("docker rm -f shared-postgres")

    def test_docker_start_of_another_container(self):
        self.assert_denied("docker start shared-postgres")

    def test_docker_restart_of_another_container(self):
        self.assert_denied("docker restart shared-postgres")

    def test_container_list_with_one_other_name(self):
        self.assert_denied("docker stop eoa-dev-postgres-1 shared-postgres")

    def test_container_by_id(self):
        self.assert_denied("docker stop 3f2a9c1d7e4b")

    def test_container_with_an_unknown_option(self):
        self.assert_denied("docker rm --link eoa-dev-postgres-1")

    def test_container_form_of_the_verbs(self):
        self.assert_denied("docker container stop eoa-dev-postgres-1")

    def test_docker_image_rm_of_another_image(self):
        self.assert_denied("docker image rm postgres:17")

    def test_docker_image_rm_of_an_image_that_only_starts_with_eoa_app(self):
        self.assert_denied("docker image rm eoa-app-old:1")

    def test_docker_rmi_of_eoa_app(self):
        self.assert_denied("docker rmi eoa-app:6b2aa2a")

    def test_docker_system_prune(self):
        self.assert_denied("docker system prune -af")

    def test_docker_image_prune(self):
        self.assert_denied("docker image prune -a --filter label=eoa")

    def test_docker_container_prune(self):
        self.assert_denied("docker container prune -f")

    def test_docker_volume_prune(self):
        self.assert_denied("docker volume prune -f")

    def test_docker_network_prune(self):
        self.assert_denied("docker network prune -f")

    def test_docker_builder_prune(self):
        self.assert_denied("docker builder prune -af")

    def test_compose_run_privileged(self):
        self.assert_denied(f"{COMPOSE} run --privileged runner")

    def test_docker_run_privileged(self):
        self.assert_denied("docker run --rm --privileged eoa-app:6b2aa2a")

    def test_compose_run_with_the_docker_socket(self):
        self.assert_denied(f"{COMPOSE} run -v /var/run/docker.sock:/var/run/docker.sock runner")

    def test_docker_run_with_the_docker_socket(self):
        self.assert_denied("docker run --rm -v /var/run/docker.sock:/var/run/docker.sock eoa-app")

    def test_make_infrastructure_targets(self):
        self.assert_denied("make down")

    def test_merge_gate(self):
        self.assertEqual(self.decide("gh pr merge 12"), "ask")

    def test_push_to_dev(self):
        self.assertEqual(self.decide("git push origin HEAD:dev"), "ask")


class ComposeFileTest(ProjectPolicyTestCase):
    """Ticket #89: a Compose command is exempt only when every `-f` or `--file` it names is
    `deploy/compose.yaml`, the one Compose file this project keeps (ADR 0003, amended on
    2026-12-24). The word is compared as written, with no normalisation and no look at the
    disk: `deploy/compose.yaml` or `./deploy/compose.yaml`, and no other spelling. Every other
    word leaves the command to the template's rule, which denies it, one test per form."""

    REPOSITORY = POLICY_DIR.parents[1]

    def test_the_file_as_written(self):
        self.assert_allowed("docker compose -p eoa-probe -f deploy/compose.yaml up -d")

    def test_the_file_with_a_leading_dot_slash(self):
        self.assert_allowed("docker compose -p eoa-probe -f ./deploy/compose.yaml up -d")

    def test_the_file_with_an_attached_long_option(self):
        self.assert_allowed("docker compose -p eoa-probe --file=deploy/compose.yaml up -d")

    def test_the_file_in_quotes(self):
        self.assert_allowed("docker compose -p eoa-probe -f 'deploy/compose.yaml' up -d")

    def test_the_file_named_twice(self):
        self.assert_allowed("docker compose -p eoa-probe -f deploy/compose.yaml "
                            "--file ./deploy/compose.yaml up -d")

    def test_every_exempt_file_exists(self):
        for name in sorted(self.project.COMPOSE_FILES):
            with self.subTest(name=name):
                self.assertTrue((self.REPOSITORY / name).is_file(), f"{name} is not a file")

    def test_the_dropped_developer_override(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/compose.dev.yaml up -d")

    def test_the_dropped_developer_override_after_the_file(self):
        self.assert_denied("docker compose --project-name=eoa-it-s1 --file deploy/compose.yaml "
                           "-f deploy/compose.dev.yaml up -d")

    def test_the_dropped_developer_override_with_an_attached_long_option(self):
        self.assert_denied("docker compose -p eoa-probe --file=deploy/compose.dev.yaml up -d")

    def test_an_override_file_under_deploy(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/compose.yaml "
                           "-f deploy/compose.override.yaml up -d")

    def test_another_compose_file_under_deploy(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/compose-link.yaml up -d")

    def test_the_yml_spelling(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/compose.yml up -d")

    def test_another_letter_case(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/Compose.yaml up -d")

    def test_a_longer_name(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/compose.yaml.bak up -d")

    def test_an_absolute_path_to_the_file(self):
        self.assert_denied(f"docker compose -p eoa-probe "
                           f"-f {self.REPOSITORY / 'deploy' / 'compose.yaml'} up -d")

    def test_a_parent_segment(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/../deploy/compose.yaml up -d")

    def test_a_dot_segment(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/./compose.yaml up -d")

    def test_a_doubled_dot_slash(self):
        self.assert_denied("docker compose -p eoa-probe -f ././deploy/compose.yaml up -d")

    def test_a_doubled_slash(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy//compose.yaml up -d")

    def test_a_trailing_slash(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/compose.yaml/ up -d")

    def test_a_variable_in_the_path(self):
        self.assert_denied('docker compose -p eoa-probe -f "$PWD/deploy/compose.yaml" up -d')

    def test_a_shell_pattern(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/compose*.yaml up -d")


class ComposeFileOnStdinTest(ProjectPolicyTestCase):
    """Ticket #138: a Compose command that names standard input as its file is denied,
    whatever its verb, project name and option order (ADR 0003, amended on 2026-12-24 and
    2026-12-29). Since v0.38.0 the template's `compose-lifecycle` rule reads a bare `-` as an
    option's value (ntsrigaud/skills#1796) and denies `LIFECYCLE_FORMS` itself. The project
    rule `compose-file-on-stdin` stays for `STILL_OPEN_FORMS`: lifecycle commands the
    template allows without it, for any project (#240). When the installed template denies
    those too, `test_the_template_still_allows_the_open_forms` fails and the rule may go.
    `OTHER_VERB_FORMS` is the project's own decision, which the template allows:
    `test_the_other_verb_forms_are_denied_by_the_project_rule_alone` pins what removing the
    rule gives back."""

    RULE = "compose-file-on-stdin"
    # Denied by the template itself since v0.38.0, with or without this project's rule.
    LIFECYCLE_FORMS = (
        "docker compose -f - up -d",
        "docker compose -p other -f - up -d",
        "docker compose -p eoa-probe -f - up -d",
        "docker-compose -f - down",
        "docker compose --file - up",
        "docker compose -f - -p other down",
        "docker compose --profile gpu --env-file .env -p other -f - up -d",
        "docker compose --project-name=other --file - up -d",
        "docker compose --dry-run -f - up",
        "docker compose -f '-' up -d",
        "docker compose -p eoa-probe -f deploy/compose.yaml -f - up -d",
        "docker compose -f - pause",
    )
    # The template takes the first word after a flag, after `--` or after an option's value
    # for the verb and reads no further (ntsrigaud/skills#2067). After `--` and after
    # `--parallel -1`, Compose skips one word that is no option and runs the verb behind it
    # (tested on 2026-12-29 with `version --short` as the verb, Docker Compose 5.0.2). The
    # last two forms were not tested. Only this rule denies them.
    STILL_OPEN_FORMS = (
        "docker compose -- - up -d",
        "docker compose -- y -f - up -d",
        "docker compose -- y -- -f - down",
        "docker compose -p other -- y -p - down",
        "docker compose --parallel -1 y -f - up -d",
        "docker compose -p other --verbose y -p - down",
        "docker compose -p other -v y -p - down",
    )
    # Allowed without this rule too, and harmless: in the same test Compose printed its usage
    # and ran nothing. They are no reason to keep the rule.
    HARMLESS_OPEN_FORMS = (
        "docker compose - up -d",
        "docker compose --dry-run y -f - up -d",
        "docker compose -p other --dry-run y -p - down",
    )
    # Verbs the template allows with any file (`ps`, `logs`, `config`, `exec`,
    # `run --no-deps`): its fix does not deny these, so their deny is this project's alone.
    OTHER_VERB_FORMS = (
        "docker compose -f - run --no-deps app sh",
        "docker compose -f - exec app sh",
        "docker compose -f - ps",
        "docker compose -f - logs",
        "docker compose -f - config",
        "docker compose -p eoa-probe -f - config",
    )

    def test_the_project_has_the_rule(self):
        self.assertIn(self.RULE, [rule.id for rule in self.project.RULES])

    def test_the_template_denies_the_lifecycle_forms_itself(self):
        project = self.without(self.RULE)
        for command in self.LIFECYCLE_FORMS:
            self.assert_denied(command)
            for agent in (None, "implementer", "integrator", "reviewer"):
                with self.subTest(command=command, agent=agent, project="without the rule"):
                    self.assertEqual(self.decide_with(project, command, agent), "deny")

    def test_the_template_still_allows_the_open_forms(self):
        project = self.without(self.RULE)
        for command in self.STILL_OPEN_FORMS + self.HARMLESS_OPEN_FORMS:
            for agent in (None, "implementer", "integrator"):
                with self.subTest(command=command, agent=agent):
                    self.assertEqual(self.decide(command, agent), "deny")
                with self.subTest(command=command, agent=agent, project="without the rule"):
                    self.assertEqual(
                        self.decide_with(project, command, agent), "allow",
                        "The template denies this form itself now: move it to "
                        f"LIFECYCLE_FORMS. When STILL_OPEN_FORMS is empty, the rule {self.RULE} "
                        "may go, by an amendment of ADR 0003 (the passage of ticket #240); the "
                        "forms of OTHER_VERB_FORMS and HARMLESS_OPEN_FORMS are then allowed "
                        "again, unless it keeps their deny.")

    def test_the_other_verb_forms_are_denied_by_the_project_rule_alone(self):
        project = self.without(self.RULE)
        for command in self.OTHER_VERB_FORMS:
            with self.subTest(command=command):
                self.assertEqual(
                    policy.evaluate(command, policy.load_config(), project=project).action,
                    "allow",
                    "The template denies this form itself now: its deny is no longer this "
                    "project's own decision. Say so in ADR 0003 (the passage of ticket #138, "
                    "'The rule is temporary') and take the form out of OTHER_VERB_FORMS.")
                self.assert_denied(command)

    def test_the_tables_share_no_form(self):
        forms = (self.LIFECYCLE_FORMS + self.STILL_OPEN_FORMS + self.HARMLESS_OPEN_FORMS
                 + self.OTHER_VERB_FORMS)
        self.assertEqual(len(forms), len(set(forms)))

    def test_short_option_and_up(self):
        self.assert_denied("docker compose -f - up -d")

    def test_another_project(self):
        self.assert_denied("docker compose -p other -f - up -d")

    def test_an_eoa_project(self):
        self.assert_denied("docker compose -p eoa-probe -f - up -d")

    def test_legacy_binary_and_down(self):
        self.assert_denied("docker-compose -f - down")

    def test_long_option(self):
        self.assert_denied("docker compose --file - up")

    def test_the_file_before_the_project(self):
        self.assert_denied("docker compose -f - -p other down")

    def test_among_profile_and_env_file(self):
        self.assert_denied("docker compose --profile gpu --env-file .env -p other -f - up -d")

    def test_after_an_attached_project_name(self):
        self.assert_denied("docker compose --project-name=other --file - up -d")

    def test_after_a_flag(self):
        self.assert_denied("docker compose --dry-run -f - up")

    def test_a_quoted_dash(self):
        self.assert_denied("docker compose -f '-' up -d")

    def test_after_a_quoted_project_name(self):
        self.assert_denied("docker compose -p 'a b' -f - up -d")

    def test_after_a_project_name_with_an_apostrophe(self):
        self.assert_denied('docker compose -p "it\'s" -f - up -d')

    def test_beside_the_project_file(self):
        self.assert_denied("docker compose -p eoa-probe -f deploy/compose.yaml -f - up -d")

    def test_a_short_option_cluster(self):
        self.assert_denied("docker compose -vf - up")

    def test_the_attached_forms_stay_denied(self):
        self.assert_denied("docker compose -f- up -d")
        self.assert_denied("docker compose --file=- up -d")
        self.assert_denied("docker compose -f=- up -d")

    def test_the_attached_forms_with_a_read_verb(self):
        self.assert_denied("docker compose -f- config")
        self.assert_denied("docker compose --file=- ps")
        self.assert_denied("docker compose -p eoa-probe -f=- logs")
        self.assert_denied("docker compose -f=- config")
        self.assert_denied("docker compose -f=- ps")

    def test_after_a_short_option_with_an_equals_sign(self):
        # `-f=<value>` and `-p=<value>` take no next word, and the options go on after them.
        self.assert_denied("docker compose -p=x -f=- down")
        self.assert_denied("docker compose -p=x -f - down")
        self.assert_denied("docker compose -f=- -p=x up -d")
        self.assert_denied("docker compose -f=x.yml -f - up -d")
        self.assert_denied("docker compose -p=eoa-it-1 -f=deploy/compose.yaml -f - up -d")
        self.assert_denied("docker compose -p=eoa-it-1 -f=deploy/compose.yaml -f=- run --rm app")

    def test_after_a_quoted_option_word(self):
        self.assert_denied("docker compose --file='a b.yml' -f - up -d")
        self.assert_denied("docker compose -f'a b.yml' -f - up -d")
        self.assert_denied("docker compose -p'a b' -f - up -d")
        self.assert_denied("docker compose --project-name=\"it's\" -f - up -d")

    def test_after_a_double_dash(self):
        self.assert_denied("docker compose -- -f - up -d")
        self.assert_denied("docker compose -- - up -d")

    def test_after_a_negative_number(self):
        self.assert_denied("docker compose --parallel -1 -f - up -d")
        self.assert_denied("docker compose -f - --parallel -1 up -d")
        self.assert_denied("docker compose -1 - up -d")

    # A word the rule must not take for the verb (PR #139, review of 0590acf). Compose's verb
    # is found by cobra (`Command.Traverse`), which skips the word after `--`, after a long
    # option without `=` it does not know as a flag, and after a two-character short option,
    # and goes on looking. `y` is then a skipped word, the options go on, and the verb is
    # further right: the rule reads on, as for any option with a value.

    def test_a_word_after_a_double_dash_is_not_the_verb(self):
        self.assert_denied("docker compose -p other -- y -p - down")
        self.assert_denied("docker compose -- y -f - up -d")
        self.assert_denied("docker compose -- y -- -f - down")

    def test_a_word_after_a_dash_and_digits_is_not_the_verb(self):
        self.assert_denied("docker compose --parallel -1 y -f - up -d")
        self.assert_denied("docker compose -1 y -f - up -d")

    def test_a_word_after_a_flag_is_not_the_verb(self):
        # No flag is known to the rule: whether each is a flag of the installed Compose, and
        # known to cobra when it looks for the verb, is not something the rule can check.
        for flag in ("--all-resources", "--compatibility", "--dry-run", "--verbose",
                     "--version", "--help", "--no-ansi", "-v", "-h"):
            self.assert_denied(f"docker compose {flag} y -f - up -d")
            self.assert_denied(f"docker compose -p other {flag} y -p - down")

    def test_pause(self):
        self.assert_denied("docker compose -f - pause")

    def test_run_without_deps(self):
        self.assert_denied("docker compose -f - run --no-deps app sh")

    def test_exec(self):
        self.assert_denied("docker compose -f - exec app sh")

    def test_read_verb_ps(self):
        self.assert_denied("docker compose -f - ps")

    def test_read_verb_logs(self):
        self.assert_denied("docker compose -f - logs")

    def test_read_verb_config(self):
        self.assert_denied("docker compose -f - config")

    def test_read_verb_on_an_eoa_project(self):
        self.assert_denied("docker compose -p eoa-probe -f - config")

    def test_behind_a_pipe(self):
        self.assert_denied("cat x.yml | docker compose -f - up -d")

    def test_behind_a_pipe_with_a_project(self):
        self.assert_denied("cat x.yml | docker compose -p other -f - down")

    def test_with_a_here_document(self):
        self.assert_denied("docker compose -f - up -d <<EOF\nservices: {}\nEOF")

    def test_with_a_here_string(self):
        self.assert_denied("docker compose -f - up -d <<< 'services: {}'")

    def test_with_an_input_redirection(self):
        self.assert_denied("docker compose -f - up -d < x.yml")

    def test_through_sudo(self):
        self.assert_denied("sudo docker compose -f - up -d")
        self.assert_denied("sudo -E docker-compose -f - down")

    def test_through_env(self):
        self.assert_denied("env docker compose -f - up -d")
        self.assert_denied("env X=1 docker compose -f - up -d")

    def test_through_a_shell_string(self):
        self.assert_denied("sh -c 'docker compose -f - up -d'")

    def test_after_cd(self):
        self.assert_denied("cd /tmp && docker compose -f - up -d")

    def test_with_the_program_path_and_a_docker_global_option(self):
        self.assert_denied("/usr/bin/docker compose -f - up -d")
        self.assert_denied("docker --debug compose -f - up -d")

    def test_a_bare_dash_as_another_option_value(self):
        # The template's rule does not read these either: a bare `-` anywhere among the
        # options before the verb hides the verb from it.
        self.assert_denied("docker compose --project-directory - down")
        self.assert_denied("docker compose --profile - up -d")
        self.assert_denied("docker compose --env-file - up -d")
        self.assert_denied("docker compose -p - down")
        self.assert_denied("docker compose - up -d")

    def test_the_reason_names_standard_input_and_the_adr(self):
        for command in ("docker compose -f - up -d", "docker-compose --file - down",
                        "docker compose -p eoa-probe -f - config"):
            with self.subTest(command=command):
                reason = self.own_reason(command)
                self.assertIn("standard input", reason)
                self.assertIn("ADR 0003", reason)

    def test_the_rule_reads_no_dash_after_the_verb(self):
        # The pattern alone, on segments as the policy writes them: the options before the
        # verb end at the first word that is neither an option nor an option's value.
        import re
        pattern = re.compile(next(rule.pattern for rule in self.project.RULES
                                  if rule.id == self.RULE))
        for segment in ("docker compose exec -T postgres psql -f -",
                        "docker compose -p other -f x.yml exec -T postgres psql -f -",
                        "docker compose --file=x.yml -p other run --rm -T app -",
                        "docker compose -pother -fx.yml run --rm -T app -",
                        "docker compose -p 'a b' exec -T app cat -",
                        "docker compose -p=other -f=x.yml run --rm -T app -",
                        "docker compose -f=x.yml exec -T app -",
                        "docker compose -p=other exec -T app -",
                        "docker compose -f= exec -T app -",
                        "docker compose '--file=a b.yml' exec -T app -",
                        "docker compose '--project-name=it'\"'\"'s' exec -T app -",
                        "docker compose '-fa b.yml' exec -T app -",
                        "docker compose '-f=a b.yml' exec -T app -",
                        "docker compose '-pa b' run --rm -T app -",
                        "docker compose '-p'\"'\"'x' exec -T app -",
                        "docker compose up -f -",
                        "docker compose logs -f",
                        "docker run --rm -i eoa-app -",
                        "docker build -f - ."):
            with self.subTest(segment=segment):
                self.assertIsNone(pattern.search(segment))
        for segment in ("docker compose -f - up", "docker-compose --file - down",
                        "docker compose -f- ps", "docker compose --file=- ps",
                        "docker compose -p other -f - exec -T postgres psql",
                        "docker compose -p 'a b' -f - up",
                        "docker compose -f=- up", "docker compose -p=x -f=- down",
                        "docker compose -p=x -f - down",
                        "docker compose '--file=a b.yml' -f - up",
                        "docker compose '-pa b' -f - up",
                        "docker compose -- -f - up", "docker compose -- - up",
                        "docker compose --parallel -1 -f - up", "docker compose -1 - up",
                        "docker compose --unknown value -f - up",
                        "docker compose -- y -f - up", "docker compose -1 y -f - up",
                        "docker compose --dry-run y -f - up", "docker compose -v y -f - up",
                        # Never written by the policy, which leaves `-p` bare: a two-character
                        # word is not an option with its value attached, even in quotes.
                        "docker compose '-p' y -f - up",
                        # The over-denied shapes of `ComposeDashNotAFileTest`.
                        "docker compose --dry-run exec -T app -",
                        "docker compose -- exec -T app -",
                        "docker compose --parallel -1 exec -T app -"):
            with self.subTest(segment=segment):
                self.assertIsNotNone(pattern.search(segment))


class ComposeDashNotAFileTest(ProjectPolicyTestCase):
    """Ticket #138, AC2: a `-` that is not a value among the options before the verb keeps its
    decision, one test per form: after the verb it belongs to the verb or to the command run
    in the container. `COMPOSE_FILE=-` is left to the template's rules, which this pins."""

    OWN = "docker compose -p eoa-it-1 -f deploy/compose.yaml"

    def test_exec_with_a_file_option_of_the_container_command(self):
        self.assert_allowed(f"{self.OWN} exec -T postgres psql -f -")

    def test_exec_behind_a_pipe(self):
        self.assert_allowed(f"cat dump.sql | {self.OWN} exec -T postgres psql -f -")

    def test_exec_with_attached_long_options(self):
        self.assert_allowed("docker compose --project-name=eoa-it-1 --file=deploy/compose.yaml "
                            "exec -T postgres psql -f -")

    def test_exec_after_a_profile(self):
        self.assert_allowed("docker compose --profile gpu -p eoa-it-1 -f deploy/compose.yaml "
                            "exec -T postgres psql -f -")

    def test_exec_with_an_attached_short_project(self):
        self.assert_allowed("docker compose -peoa-it-1 -f deploy/compose.yaml "
                            "exec -T postgres psql -f -")

    def test_exec_with_a_quoted_project(self):
        self.assert_allowed("docker compose -p 'eoa-mx-3' -f ./deploy/compose.yaml "
                            "exec -T runner cat -")

    def test_exec_without_global_options(self):
        self.assert_allowed("docker compose exec -T postgres psql -f -")

    def test_logs_follow(self):
        self.assert_allowed(f"{self.OWN} logs -f")
        self.assert_allowed(f"{self.OWN} logs -f payments")
        self.assert_allowed("docker compose logs -f")

    def test_run_with_a_dash_argument(self):
        self.assert_allowed(f"{self.OWN} run --rm -T app -")
        self.assert_allowed(f"{self.OWN} run --rm --no-deps -T app -")

    def test_run_with_a_dash_argument_and_attached_long_options(self):
        self.assert_allowed("docker compose --project-name=eoa-it-1 --file=deploy/compose.yaml "
                            "run --rm -T app -")

    def test_run_without_deps_and_without_global_options(self):
        self.assert_allowed("docker compose run --no-deps --rm -T app -")

    # The verb right after an option word that holds its own value (PR #139, review of
    # cc5d7bb): the rule must not read the verb as that option's value, or a `-` after the
    # verb falls at an option position. Each form is allowed on `dev`.

    def test_run_after_short_options_with_an_equals_sign(self):
        self.assert_allowed("docker compose -p=eoa-it-1 -f=deploy/compose.yaml run --rm -T app -")
        self.assert_allowed("docker compose -f=deploy/compose.yaml -p=eoa-it-1 run --rm -T app -")

    def test_run_after_a_file_with_an_equals_sign(self):
        self.assert_allowed("docker compose -p eoa-it-1 -f=deploy/compose.yaml run --rm -T app -")

    def test_run_after_a_project_with_an_equals_sign(self):
        self.assert_allowed("docker compose -f deploy/compose.yaml -p=eoa-it-1 run --rm -T app -")
        self.assert_allowed("docker compose -p=eoa-it-1 -f deploy/compose.yaml run --rm -T app -")

    def test_exec_after_short_options_with_an_equals_sign(self):
        self.assert_allowed("docker compose -p=eoa-it-1 -f=deploy/compose.yaml "
                            "exec -T postgres psql -f -")
        self.assert_allowed("docker compose -p=eoa-it-1 -f=deploy/compose.yaml exec -T app -")
        self.assert_allowed("docker compose -f=x.yml exec -T app -")
        self.assert_allowed("docker compose -p=other -f=x.yml run --no-deps --rm -T app -")

    def test_after_an_option_word_the_segment_writes_in_quotes(self):
        # A value holding a space or a quote: the policy writes the whole word in quotes.
        self.assert_allowed("docker compose --file='a b.yml' exec -T app -")
        self.assert_allowed("docker compose --file='a b.yml' run --no-deps --rm -T app -")
        self.assert_allowed("docker compose -f'a b.yml' exec -T app -")
        self.assert_allowed("docker compose -f='a b.yml' exec -T app -")
        self.assert_allowed("docker compose -p'a b' exec -T app -")
        self.assert_allowed("docker compose --project-name=\"it's\" exec -T app -")
        self.assert_allowed("docker compose --profile='a b' exec -T app -")

    def test_after_an_option_word_the_command_writes_in_quotes(self):
        # Quotes the word does not need are gone from the segment: the word is read bare.
        self.assert_allowed("docker compose '--profile=gpu' exec -T app -")
        self.assert_allowed("docker compose -p eoa-it-1 '--file=deploy/compose.yaml' "
                            "run --rm -T app -")

    def test_the_shapes_the_rule_still_denies_by_mistake(self):
        # Known over-denies, each allowed on `dev` (ADR 0003, the passage of ticket #138, which
        # lists these four spellings): the rule does not know whether the word before the verb
        # takes the next word, so it reads the verb as a value, and the `-` after `-T app` at
        # an option position. No command of the `Makefile`, the docs or the tests has these
        # shapes. A test here changes with the rule.
        # 1. An option without a value, a flag Compose documents or not.
        self.assert_denied("docker compose --dry-run exec -T app -")
        self.assert_denied("docker compose -v exec -T app -")
        self.assert_denied("docker compose --frobnicate exec -T app -")
        # 2. `--`.
        self.assert_denied("docker compose -- exec -T app -")
        self.assert_denied("docker compose -- run --no-deps --rm -T app -")
        self.assert_denied("docker compose -p eoa-it-1 -f deploy/compose.yaml -- exec -T app -")
        # 3. An option value that starts with `-`, a number or not.
        self.assert_denied("docker compose --parallel -1 exec -T app -")
        self.assert_denied("docker compose --parallel -1 run --no-deps --rm -T app -")
        self.assert_denied("docker compose -p eoa-it-1 -f deploy/compose.yaml --parallel -1 "
                           "exec -T app -")
        self.assert_denied("docker compose --profile -x exec -T app -")
        self.assert_denied("docker compose --env-file -odd.env exec -T app -")
        # 4. A cluster of short options with a value attached.
        self.assert_denied("docker compose -vf=x.yml exec -T app -")
        self.assert_denied("docker compose -vfx.yml exec -T app -")

    def test_the_same_shapes_without_a_dash_at_an_option_position(self):
        self.assert_allowed("docker compose --dry-run exec -T app cat -")
        # Allowed before template v0.38.0, which denies a global option it does not know.
        self.assert_denied("docker compose --frobnicate exec -T app cat -")
        self.assert_allowed("docker compose -- exec -T app cat -")
        self.assert_allowed("docker compose --parallel -1 exec -T postgres psql -f -")
        self.assert_allowed("docker compose --profile -x exec -T postgres psql -f -")
        self.assert_allowed("docker compose -vf=x.yml exec -T app cat -")

    def test_docker_commands_that_read_standard_input(self):
        self.assert_allowed("docker run --rm -i eoa-app -")
        self.assert_allowed("docker build -t eoa-app:dev -f - .")
        self.assert_allowed("docker exec -i eoa-dev-postgres-1 psql -f -")

    def test_compose_file_variable_with_a_lifecycle_verb(self):
        self.assert_denied("COMPOSE_FILE=- docker compose up -d")
        self.assert_denied("COMPOSE_FILE=- docker compose -p eoa-probe up -d")

    def test_compose_file_variable_with_a_read_verb(self):
        self.assert_allowed("COMPOSE_FILE=- docker compose ps")

    def test_the_standard_input_device_path_with_a_lifecycle_verb(self):
        self.assert_denied("docker compose -f /dev/stdin up -d")
        self.assert_denied("docker compose -p eoa-probe -f /dev/stdin up -d")

    def test_the_standard_input_device_path_with_a_read_verb(self):
        # As on `dev`: the template allows a read verb with any file, and the rule reads
        # only the `-` spellings.
        self.assert_allowed("docker compose -f /dev/stdin config")


class ComposeQuotedOptionValueTest(ProjectPolicyTestCase):
    """Ticket #141: a Compose lifecycle command is denied when a word among its options before
    the verb holds a space as the shell reads it (single or double quotes, `$'...'`, a
    backslash before the space), an option's value or an option and its value in one quoted
    word, or is an option word the policy writes in quotes for any other reason (a character
    outside `A-Za-z0-9_@%+=:,./-`: `(`, `$`, `'`, `;`, `&`, `*`, `~`, a backquote, a non-ASCII
    letter), whatever the project name and the option order (ADR 0003, amended on 2026-12-24
    and 2026-12-29). Since v0.38.0 the template's `compose-lifecycle` rule reads the words as
    the shell splits them (ntsrigaud/skills#1803) and matches every form of
    `LIFECYCLE_FORMS`. The project rule `compose-quoted-option-value` stays for what is
    allowed without it (#240): `OWN_PROJECT_FORMS`, which `exempt` lifts from the template's
    deny as the project's own, and the shapes of `test_the_shapes_the_rule_denies_by_mistake`,
    where the template takes the quoted word, or the word after a flag, for the verb. The
    rule names the template's verbs and no other, so it has no table of other verbs: a read
    verb after such a word keeps its decision."""

    RULE = "compose-quoted-option-value"
    STDIN_RULE = "compose-file-on-stdin"
    OWN = "docker compose -p eoa-it-1 -f deploy/compose.yaml"
    VERBS = ("down", "stop", "restart", "build", "kill", "rm", "up", "create", "start", "pause",
             "unpause", "scale", "watch")
    # The forms of `LIFECYCLE_FORMS` on the project's own stack: `exempt` takes any value for
    # `--profile`, so without this rule it lifts the template's deny of each.
    OWN_PROJECT_FORMS = (
        "docker compose -p eoa-it-1 -f deploy/compose.yaml --profile 'a b' up -d",
        "docker compose --profile 'a b' -p eoa-it-1 -f deploy/compose.yaml down",
        'docker compose -p eoa-it-1 -f deploy/compose.yaml --profile="a(b)" up -d',
    )
    # The nine commands of the ticket's Context list and the Lead's `eoa x`, then other
    # spellings and orders. The template denies each without this project's rule, since
    # v0.38.0, but for `OWN_PROJECT_FORMS`.
    LIFECYCLE_FORMS = (
        "docker compose -p 'a b' down",
        'docker compose -p "a b" down',
        'docker compose -p "$X Y" down',
        "docker compose -p $'a b' down",
        "docker compose -p a\\ b down",
        "docker-compose -p 'a b' stop",
        "docker compose -f 'my file.yml' up -d",
        "docker compose '--profile=a b' down",
        "docker compose '-f -' up -d",
        "docker compose -p 'eoa x' -f deploy/compose.yaml down",
        "docker compose -f deploy/compose.yaml -p 'eoa x' down",
        "docker compose -p eoa-it-1 -f deploy/compose.yaml --profile 'a b' up -d",
        "docker compose --profile 'a b' -p eoa-it-1 -f deploy/compose.yaml down",
        "docker compose -f x.yml -p 'a b' down",
        "docker compose --profile gpu --env-file 'my env' -p other up -d",
        "docker compose --project-name 'a b' down",
        "docker compose --project-name='a b' down",
        "docker compose -p'a b' down",
        "docker compose -f'a b.yml' up -d",
        "docker compose -f='a b.yml' up -d",
        "docker compose --dry-run -p 'a b' down",
        "docker compose -p 'a b' --dry-run down",
        "docker compose -p '-a b' down",
        "docker compose -p 'a  b c' down",
        "docker compose -p $'a\\tb' down",
        'docker compose -p "it\'s mine" down',
        "docker compose -p 'a b' -p 'c d' down",
        "docker compose -p 'a b' run app sh",
        "docker compose -p 'a b' run --rm app",
        "docker-compose --file 'my file.yml' -p other kill",
        # The wider class (the ticket's `Widened` note, the review of PR #143): an option
        # word the policy writes in quotes for another reason than a space. The six commands
        # of the note first, then the other option names, characters, verbs and orders.
        'docker compose --file="x(1)/compose.yaml" down',
        'docker-compose --project-directory="x(1)" stop',
        'docker compose -f="x(1).yml" up -d',
        'docker compose --file="$HOME/other/compose.yaml" down',
        'docker compose --project-name="it\'s" down',
        "docker compose --file=café.yml down",
        'docker-compose --file="x(1)/compose.yaml" down',
        'docker-compose --file="$HOME/other/compose.yaml" rm -f',
        'docker compose --env-file="x(1).env" restart',
        'docker compose --profile="a;b" kill',
        'docker compose -p="a&b" rm -f',
        "docker compose --file='x*.yml' build",
        "docker compose --file='~other/compose.yaml' create",
        "docker compose '--file=x`y.yml' start",
        "docker compose -pé pause",
        'docker compose -f"x(1).yml" unpause',
        'docker compose --project-directory="x#1" scale app=2',
        "docker compose --file='x(1).yml' watch",
        'docker compose --file="x(1).yml" run app sh',
        'docker compose -p other --file="x(1).yml" down',
        'docker compose -f x.yml --project-name="it\'s" stop',
        'docker compose -p eoa-it-1 -f deploy/compose.yaml --profile="a(b)" up -d',
        'docker compose --file="x(1).yml" --project-name="it\'s" down',
        'docker compose --file="x(1).yml" -p other down',
        'docker compose --file="x(1).yml" --dry-run down',
        'docker compose --file="x(1).yml" -- down',
        'docker compose --file="x(1).yml" --parallel -1 down',
        # A quoted option word without `=`: the next word is its value or not, the rule
        # reads on either way.
        "docker compose '--ansi(1)' never up -d",
        "docker compose '--ansi(1)' up -d",
        "docker compose -p other '--ansi(1)' never stop",
    )

    def pattern(self, rule_id):
        import re
        return re.compile(next(rule.pattern for rule in self.project.RULES
                               if rule.id == rule_id))

    def test_the_project_has_the_rule(self):
        self.assertIn(self.RULE, [rule.id for rule in self.project.RULES])

    def test_the_lifecycle_forms(self):
        for command in self.LIFECYCLE_FORMS:
            self.assert_denied(command)

    def test_the_template_denies_the_lifecycle_forms_itself(self):
        project = self.without(self.RULE)
        for command in self.LIFECYCLE_FORMS:
            if command in self.OWN_PROJECT_FORMS:
                continue
            for agent in (None, "implementer", "integrator", "reviewer"):
                with self.subTest(command=command, agent=agent):
                    self.assertEqual(self.decide_with(project, command, agent), "deny")

    def test_exempt_lifts_the_own_project_forms_without_the_rule(self):
        project = self.without(self.RULE)
        for command in self.OWN_PROJECT_FORMS:
            self.assertIn(command, self.LIFECYCLE_FORMS)
            with self.subTest(command=command):
                self.assertEqual(
                    self.decide_with(project, command), "allow",
                    f"This form is denied without the project rule {self.RULE} now: say so in "
                    "ADR 0003 (the passage of ticket #240) and take it out of "
                    "OWN_PROJECT_FORMS.")

    def test_the_template_allows_a_skipped_word_after_a_quoted_value(self):
        # Compose skips the word after `--` or `--parallel -1` and runs the verb behind it
        # (ntsrigaud/skills#2067). The template denies that by its pattern, which a quoted
        # value before it stops: only this rule denies these, on any project.
        project = self.without(self.RULE)
        for command in ("docker compose -f 'my file.yml' -- y down",
                        "docker compose -f 'my file.yml' --parallel -1 y down",
                        "docker compose -f 'my file.yml' -- ps down",
                        "docker compose -p other --env-file 'my env' -- y down"):
            for agent in (None, "implementer", "integrator"):
                with self.subTest(command=command, agent=agent):
                    self.assertEqual(self.decide(command, agent), "deny")
                    self.assertEqual(self.decide_with(project, command, agent), "allow")
        self.assertEqual(
            self.decide_with(project, "docker compose -f x.yml -- y down"), "deny")

    def test_the_rule_names_the_verbs_of_the_template_rule(self):
        template = next(rule.pattern for rule in policy.SHARED_RULES
                        if rule.id == "compose-lifecycle")
        self.assertEqual(self.project.COMPOSE_LIFECYCLE_VERBS, "|".join(self.VERBS))
        self.assertIn(f"({self.project.COMPOSE_LIFECYCLE_VERBS}|{policy._RUN_WITHOUT_DEPS})"
                      r"(\s|$)", template)

    def test_every_verb_of_the_template_rule(self):
        for verb in self.VERBS:
            self.assert_denied(f"docker compose -p 'a b' {verb}")
            self.assert_denied(f"docker-compose '--profile=a b' {verb} app")

    def test_run_without_its_no_deps_option(self):
        self.assert_denied("docker compose -p 'a b' run app sh")
        self.assert_denied("docker compose -p 'a b' run --rm -T app sh")
        # A `--no-deps` after the service is the argument of the command run in it.
        self.assert_denied("docker compose -p 'a b' run app --no-deps")

    def test_a_newline_or_a_tab_in_the_value(self):
        self.assert_denied("docker compose -p 'a\nb' down")
        self.assert_denied("docker compose -p 'a\tb' down")

    def test_behind_a_pipe_a_cd_and_the_runners(self):
        self.assert_denied("cat x.yml | docker compose -p 'a b' down")
        self.assert_denied("cd /tmp && docker compose -p 'a b' down")
        self.assert_denied("sudo docker compose -p 'a b' down")
        self.assert_denied('sudo docker compose -p "$X Y" down')
        self.assert_denied('env X=1 docker-compose -p "$X Y" stop')
        self.assert_denied("sh -c 'docker compose -p \"a b\" down'")
        self.assert_denied("/usr/bin/docker compose -p 'a b' down")
        self.assert_denied("docker --debug compose -p 'a b' down")
        self.assert_denied("EOA_TAG=x docker compose -p 'a b' down")

    def test_the_reason_names_the_quoted_value_and_the_adr(self):
        for command in ("docker compose -p 'a b' down", "docker-compose -p 'a b' stop",
                        "docker compose '--profile=a b' down",
                        "docker compose -p 'eoa x' -f deploy/compose.yaml down"):
            with self.subTest(command=command):
                reason = self.own_reason(command)
                self.assertIn("quoted value", reason)
                self.assertIn("ADR 0003", reason)

    # The wider class: an option word in quotes for another reason than a space.

    def test_the_six_commands_of_the_widened_note(self):
        # Each is in `LIFECYCLE_FORMS` too, so the removal check reads it (AC5).
        for command in ('docker compose --file="x(1)/compose.yaml" down',
                        'docker-compose --project-directory="x(1)" stop',
                        'docker compose -f="x(1).yml" up -d',
                        'docker compose --file="$HOME/other/compose.yaml" down',
                        'docker compose --project-name="it\'s" down',
                        "docker compose --file=café.yml down"):
            self.assertIn(command, self.LIFECYCLE_FORMS)
            self.assert_denied(command)

    def test_every_verb_after_a_quoted_option_word(self):
        for verb in self.VERBS:
            self.assert_denied(f'docker compose --file="x(1).yml" {verb}')
            self.assert_denied(f'docker-compose -p other --project-name="it\'s" {verb} app')
        self.assert_denied('docker compose --file="x(1).yml" run --rm -T app sh')
        self.assert_denied('docker compose --file="x(1).yml" run app --no-deps')

    def test_every_character_that_puts_the_option_word_in_quotes(self):
        # Each word is written as `shlex.quote` writes it, so the shell expands nothing.
        import shlex
        not_denied = []
        for value in ("x(1)", "a;b", "a&b", "a|b", "a<b", "a>b", "x*", "x?", "[x]", "{a,b}",
                      "~other", "a#b", "a!b", "a^b", "it's", 'a"b', "a\\b", "a`b", "$HOME/x",
                      "${X}", "café", "é"):
            for option in ("--file=", "--project-name=", "--project-directory=", "--env-file=",
                           "--profile=", "-f=", "-p=", "-f", "-p"):
                word = shlex.quote(option + value)
                self.assertTrue(word.startswith("'-"), word)
                for command in (f"docker compose {word} down",
                                f"docker-compose -p other {word} stop"):
                    not_denied += [(command, agent) for agent in (None, "implementer")
                                   if self.decide(command, agent) != "deny"]
        self.assertEqual(not_denied, [])

    def test_a_quoted_option_word_behind_a_pipe_a_cd_and_the_runners(self):
        self.assert_denied('cat x.yml | docker compose --file="x(1).yml" down')
        self.assert_denied('cd /tmp && docker compose --file="x(1).yml" down')
        self.assert_denied('sudo docker compose --file="x(1).yml" down')
        self.assert_denied('sudo docker compose --file="$HOME/other/compose.yaml" down')
        self.assert_denied('env X=1 docker-compose --file="$HOME/other/compose.yaml" stop')
        self.assert_denied("sh -c 'docker compose --file=\"x(1).yml\" down'")
        self.assert_denied('/usr/bin/docker compose --file="x(1).yml" down')
        self.assert_denied('docker --debug compose --file="x(1).yml" down')
        self.assert_denied('EOA_TAG=x docker compose --file="x(1).yml" down')

    def test_the_reason_names_the_quoted_option_word_and_the_adr(self):
        for command in ('docker compose --file="x(1)/compose.yaml" down',
                        'docker-compose --project-directory="x(1)" stop',
                        "docker compose --file=café.yml down"):
            with self.subTest(command=command):
                reason = self.own_reason(command)
                self.assertIn("quoted value", reason)
                self.assertIn("in one quoted word", reason)
                self.assertIn("ADR 0003", reason)

    def test_the_reason_is_true_of_a_word_nobody_quoted(self):
        # The second review of PR #143: the reason must hold for a word nobody quoted, for
        # a quoted option word without a value, and for a space behind a backslash too. It
        # names the two classes by what the word holds, and says what to write instead. (The
        # quoted option word without a value, `'--ansi(1)'`, gets the template's reason
        # since v0.38.0: a global option it does not know.)
        for command in ("docker compose --file=café.yml down",
                        "docker compose -pé pause",
                        "docker compose -p a\\ b down",
                        "docker compose -p 'a b' down",
                        'docker compose --file="x(1)/compose.yaml" down'):
            with self.subTest(command=command):
                reason = self.own_reason(command)
                self.assertIn("a word that holds whitespace", reason)
                self.assertIn("quoted value", reason)
                self.assertIn("quoted or not", reason)
                self.assertIn("cannot read such a word as written", reason)
                self.assertIn("plain separate words", reason)
                self.assertIn("ask the maintainer", reason)
                self.assertIn("ADR 0003", reason)

    def test_a_quoted_option_word_the_template_reads_as_a_value_stays_denied(self):
        # After an option word without a value of its own, the template's rule reads the
        # quoted option word as that option's value and reaches the verb: denied on `dev`,
        # with or without the project rule, and still. So are the separated spellings, and
        # a word whose quotes the policy drops.
        project = self.without(self.RULE)
        for command in ('docker compose --dry-run --file="x(1).yml" down',
                        'docker compose -- --file="x(1).yml" down',
                        'docker compose --parallel -1 --file="x(1).yml" down',
                        'docker compose --profile=gpu --file="x(1).yml" down',
                        'docker compose -f "x(1).yml" down',
                        'docker compose -p "$X" down',
                        'docker compose -p "x;y" down',
                        'docker compose -p "a&b" down',
                        "docker compose -p café down",
                        'docker compose --file="x.yml" down',
                        "docker compose '--file=x.yml' down"):
            with self.subTest(command=command):
                self.assertEqual(
                    policy.evaluate(command, policy.load_config(), project=project).action,
                    "deny")
                self.assert_denied(command)

    def test_an_unquoted_expansion_attached_to_an_option(self):
        # The word is an option word in quotes in the segment, so the rule denies it; so does
        # the template since v0.38.0 (it asked before), as the shell builds the value.
        project = self.without(self.RULE)
        for command in ("docker compose -p$X down",
                        "docker compose --file=$HOME/other/compose.yaml down"):
            with self.subTest(command=command):
                self.assertEqual(self.decide_with(project, command), "deny")
                self.assert_denied(command)

    def test_an_expansion_where_compose_looks_for_the_command(self):
        # Not this rule's: the word is no option word as written. The policy asks the
        # maintainer, and denies it to a subagent, on `dev` and still; never allowed.
        for command in ("docker compose $X down",
                        'docker compose "$X" down',
                        "docker compose -p x $OPTS down",
                        'docker compose -p x "$OPTS" stop',
                        "docker compose $(echo -p x) down",
                        'docker compose "$X Y" down'):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), "ask")
                self.assertEqual(self.decide(command, "implementer"), "deny")

    def test_a_read_verb_after_a_quoted_option_word_keeps_its_decision(self):
        self.assert_allowed('docker compose --file="x(1).yml" ps')
        self.assert_allowed('docker compose --file="x(1)/compose.yaml" logs -f')
        self.assert_allowed('docker compose --project-name="it\'s" config')
        self.assert_allowed('docker compose --project-name="it\'s" exec -T app -')
        self.assert_allowed("docker compose --file=café.yml exec app sh")
        self.assert_allowed('docker compose -f="x(1).yml" run --no-deps --rm app sh')
        self.assert_allowed('docker compose --file="$HOME/other/compose.yaml" ps')
        self.assert_allowed('docker compose --file="x(1).yml" exec app stop')
        self.assert_allowed('docker compose -p other --file="x(1).yml" ps start')

    def test_a_quoted_option_word_after_the_verb_keeps_its_decision(self):
        self.assert_allowed(f'{self.OWN} run --rm --env="A=b(1)" runner pytest')
        self.assert_allowed(f'{self.OWN} exec -T --user="u(1)" app sh')
        self.assert_allowed(f'{self.OWN} up -d --scale="a(b)=2"')
        self.assert_allowed('docker compose exec --env="A=$B" app stop')

    def test_a_quoted_word_without_a_space_where_compose_looks_for_the_command(self):
        # As the word with a space there: no option word, and no command of Compose.
        self.assert_allowed("docker compose 'x(1)' down")
        self.assert_allowed("docker compose -p x 'y(1)' down")
        self.assert_allowed("docker compose -p x café stop")

    # AC4: the rule of ticket #138 beside this one.

    def test_the_two_rules_together_deny_a_command_with_both_shapes(self):
        command = "docker compose -p 'a b' -f - up -d"
        self.assert_denied(command)
        for rule_id in (self.RULE, self.STDIN_RULE):
            with self.subTest(rule=rule_id):
                self.assertIsNotNone(self.pattern(rule_id).search(command))
                self.assertEqual(self.decide_with(self.without(rule_id), command), "deny")
        # And the template by itself since v0.38.0, which allowed it before.
        self.assertEqual(
            self.decide_with(self.without(self.RULE, self.STDIN_RULE), command), "deny")

    def test_both_shapes_in_other_orders(self):
        self.assert_denied("docker compose -f - -p 'a b' down")
        self.assert_denied("docker compose '--profile=a b' --file - up")
        self.assert_denied("docker-compose -p 'a b' -f- stop")

    # AC2: what the project and the template decide already keeps its decision.

    def test_a_quoted_value_without_a_space_stays_the_projects_own(self):
        self.assert_allowed("docker compose -p 'eoa-x' -f deploy/compose.yaml down")
        self.assert_allowed("docker compose -p eoa-x -f deploy/compose.yaml down")
        self.assert_allowed("docker compose -p \"eoa-x\" -f 'deploy/compose.yaml' up -d")
        self.assert_allowed("docker compose '--project-name=eoa-x' '--file=deploy/compose.yaml' "
                            "stop")

    def test_what_the_template_denies_already_stays_denied(self):
        self.assert_denied("docker compose -p 'x' down")
        self.assert_denied("docker compose 'down'")
        self.assert_denied("docker compose do\\wn")
        self.assert_denied('docker compose -p x "down"')
        self.assert_denied("docker compose -p 'a$b' down")

    # AC3: a read verb, and a quoted argument after the verb.

    def test_a_read_verb_after_a_quoted_value_keeps_its_decision(self):
        # Allowed on `dev`, and still: the template allows these verbs with any project and
        # file, and `ComposeDashNotAFileTest` pins `--file='a b.yml' exec -T app -` allowed.
        self.assert_allowed("docker compose -p 'a b' ps")
        self.assert_allowed("docker compose -p 'a b' logs -f")
        self.assert_allowed("docker compose -f 'my file.yml' config")
        self.assert_allowed("docker compose '--profile=a b' exec app sh")
        self.assert_allowed("docker compose -p 'a b' run --no-deps --rm app sh")
        self.assert_allowed("docker compose --file='a b.yml' run --rm --no-deps -T app sh")

    def test_a_lifecycle_word_after_a_read_verb_is_not_read(self):
        self.assert_allowed("docker compose -p 'a b' exec app stop")
        self.assert_allowed("docker compose -p 'a b' logs up")
        self.assert_allowed("docker compose -p 'a b' ps start")
        self.assert_allowed("docker compose -f 'my file.yml' -p other exec -T app rm -rf /tmp/x")

    def test_a_quoted_argument_after_the_verb_stays_allowed(self):
        self.assert_allowed("docker compose exec app sh -c 'echo hi'")
        self.assert_allowed("docker compose -p eoa-x -f deploy/compose.yaml exec app sh -c "
                            "'echo a b'")
        self.assert_allowed(f"{self.OWN} exec -T postgres psql -c 'select 1'")
        self.assert_allowed(f"{self.OWN} exec -T runner sh -c 'docker compose -v; echo down'")
        self.assert_allowed(f"{self.OWN} run --rm -e 'A=b c' runner pytest")
        self.assert_allowed(f"{self.OWN} run --rm runner sh -c 'echo a b'")
        self.assert_allowed(f"{self.OWN} stop 'a b'")
        self.assert_allowed(f"{self.OWN} up -d --wait 'my service'")
        self.assert_allowed("docker compose run --no-deps --rm -e 'A=b c' app sh -c 'echo a b'")

    def test_a_quoted_word_where_compose_looks_for_the_command(self):
        # Allowed on `dev`, and still: after the program, after an option's value, or after an
        # option word that holds its own value, the word is where Compose looks for its
        # command, and `a b` is none (ADR 0003, the passage of ticket #138). The rule reads
        # a word with a space only as an option word or an option's value.
        self.assert_allowed("docker compose 'a b' down")
        self.assert_allowed("docker compose -p x 'a b' down")
        self.assert_allowed("docker compose -p=x 'a b' down")
        self.assert_allowed("docker compose --profile=gpu 'a b' stop")

    def test_the_shapes_the_rule_denies_by_mistake(self):
        # Known over-denies, each allowed on `dev` (ADR 0003, the passage of ticket #141, which
        # lists these commands in this order). The rule does not know whether an option word
        # takes the next word, so it reads that word as a value and reads on. No command of
        # the `Makefile`, the docs or the tests has these shapes. A test here changes with
        # the rule.
        over_denied = (
            # 1. The word with a space after an option without a value: Compose looks for
            #    its command there and finds none.
            "docker compose --dry-run 'a b' down",
            "docker compose --verbose 'a b' stop",
            # 2. A read verb read as the value of the option word before it, after a quoted
            #    value: a lifecycle verb's name at an option position after it is read as
            #    the verb. After `--` that is no mistake: Compose skips `logs` and runs `up`
            #    (ADR 0003, the passage of ticket #240).
            "docker compose -p 'a b' --dry-run ps start",
            "docker compose -p 'a b' -- logs up",
            "docker compose -p 'a b' --parallel -1 exec -T app stop",
            "docker compose -f 'my file.yml' -vf=x.yml exec -T app rm",
            # 3. The same, with the space in an option value of the read verb.
            "docker compose --dry-run exec -T 'a b' stop",
            "docker compose -- exec -e 'A=b c' build",
            "docker compose --parallel -1 exec -u 'a b' down",
            "docker compose --profile -x logs --since 'a b' start",
            # 4. Shapes 2 and 3 with an option word in quotes for another reason than a
            #    space.
            'docker compose --file="x(1).yml" --dry-run ps start',
            'docker compose --project-name="it\'s" -- logs up',
            'docker compose --dry-run exec -e"A=b(1)" app stop',
            'docker compose -- exec --user="u(1)" build',
            # 5. Shape 2 with a word that is no read verb in its place.
            'docker compose -p "a b" --dry-run foo down',
            'docker compose --file="x(1).yml" --dry-run foo down',
        )
        project = self.without(self.RULE)
        for command in over_denied:
            self.assert_denied(command)
            with self.subTest(command=command, project="without the rule"):
                self.assertEqual(
                    policy.evaluate(command, policy.load_config(), project=project).action,
                    "allow")
        # Of shape 1, with an option no Compose documents: the template denies it by itself
        # since v0.38.0, as it denies every global option it does not know.
        self.assert_denied("docker compose -p other --frobnicate 'a b' up -d")

    def test_the_same_shapes_without_a_space_are_the_templates_own_denies(self):
        # The template's rule reads the verb as a value the same way: shapes 2 and 3 above
        # without the quoted word are denied on `dev`, with or without the project rule.
        project = self.without(self.RULE)
        for command in ("docker compose -p other --dry-run ps start",
                        "docker compose --dry-run exec -T app stop",
                        "docker compose -- exec -e A=b build"):
            with self.subTest(command=command):
                self.assertEqual(
                    policy.evaluate(command, policy.load_config(), project=project).action,
                    "deny")
                self.assert_denied(command)

    def test_the_same_shapes_without_a_lifecycle_word_at_an_option_position(self):
        self.assert_allowed("docker compose --dry-run 'a b' ps")
        self.assert_allowed("docker compose -p 'a b' --dry-run ps app")
        self.assert_allowed("docker compose -p 'a b' -- logs --tail 5 app")
        self.assert_allowed("docker compose -p 'a b' --parallel -1 exec -T app cat stop")
        self.assert_allowed("docker compose --dry-run exec -T 'a b' cat")
        self.assert_allowed("docker compose -- exec -e 'A=b c' app build")

    def test_where_the_rule_reads(self):
        # The pattern alone, on segments as the policy writes them (`shlex.quote`).
        pattern = self.pattern(self.RULE)
        for segment in ("docker compose -p 'a b' down",
                        "docker-compose -p 'a b' stop",
                        "docker compose -p '$X Y' down",
                        "docker compose -f 'my file.yml' up -d",
                        "docker compose '--profile=a b' down",
                        "docker compose '-f -' up -d",
                        "docker compose '-pa b' down",
                        "docker compose -p 'it'\"'\"'s mine' down",
                        "docker compose -p 'a\nb' down",
                        "docker compose -p x -f 'a b' --profile y down",
                        "docker compose -p 'a b' -f - up",
                        "docker compose --profile '-a b' down",
                        "docker compose -p 'a b' run app",
                        "docker compose '--file=x(1)/compose.yaml' down",
                        "docker-compose '--project-directory=x(1)' stop",
                        "docker compose '-f=x(1).yml' up -d",
                        "docker compose '--file=$HOME/other/compose.yaml' down",
                        "docker compose '--project-name=it'\"'\"'s' down",
                        "docker compose '--file=café.yml' down",
                        "docker compose '-p$X' down",
                        "docker compose -p x '--file=x(1).yml' down",
                        "docker compose --dry-run '--file=x(1).yml' down",
                        "docker compose '--file=x(1).yml' -p 'y(1)' down",
                        "docker compose '--ansi(1)' never up",
                        "docker compose '--ansi(1)' up",
                        "docker compose '-v(1)' ps start",
                        "docker compose '--file=x(1).yml' run app"):
            with self.subTest(segment=segment):
                self.assertIsNotNone(pattern.search(segment))
        for segment in ("docker compose -p x down",
                        "docker compose -p eoa-x -f deploy/compose.yaml down",
                        "docker compose -p eoa-x -f deploy/compose.yaml stop 'a b'",
                        "docker compose -p 'a$b' down",
                        "docker compose -p 'it'\"'\"'s' down",
                        "docker compose -p 'a$b' -f x.yml down 'c d'",
                        "docker compose -p 'a b' ps",
                        "docker compose -p 'a b' exec app down",
                        "docker compose -p 'a b' run --no-deps app",
                        "docker compose 'a b' down",
                        "docker compose -p x 'a b' down",
                        "docker compose -p=x 'a b' down",
                        "docker compose up -d 'a b'",
                        "docker compose -p 'a b' downtown",
                        "docker compose '--file=x(1).yml' ps",
                        "docker compose '--file=x(1).yml' exec app down",
                        "docker compose '--project-name=it'\"'\"'s' exec -T app -",
                        "docker compose '--file=x(1).yml' run --no-deps app",
                        "docker compose '--file=x(1).yml' never down",
                        "docker compose -p 'x(1)' down",
                        "docker compose -p 'x(1)' --profile 'a$b' down",
                        "docker compose 'x(1)' down",
                        "docker compose -p x 'y(1)' down",
                        "docker compose up -d '--scale=a(b)=2'",
                        "docker compose -p eoa-x -f deploy/compose.yaml stop '--x(1)'",
                        "docker compose '--file=x(1).yml' downtown",
                        "docker run --rm '--env=A=b(1)' eoa-app down",
                        "docker run --rm -e 'A=b c' eoa-app down",
                        "docker stop 'a b'"):
            with self.subTest(segment=segment):
                self.assertIsNone(pattern.search(segment))


class MakefileFormsTest(ProjectPolicyTestCase):
    """Ticket #89: the Compose commands the `Makefile` writes for the experiment (`make it`,
    `make it-up`, `make it-down`, `make matrix`, `make cell`) stay allowed, one test per form:
    every one is `$(COMPOSE)`, which names an `eoa-` project and `deploy/compose.yaml`. The
    application's targets write a second form, `$(APP_COMPOSE)`, since PR #184."""

    IT = "EOA_GIT_SHA=6b2aa2a EOA_TAG=6b2aa2a docker compose -p eoa-it-local -f deploy/compose.yaml"
    MX = ("EOA_GIT_SHA=6b2aa2a EOA_TAG=6b2aa2a docker compose -p eoa-mx-local-1of4 "
          "-f deploy/compose.yaml")

    def test_the_makefile_writes_one_compose_form(self):
        lines = (POLICY_DIR.parents[1] / "Makefile").read_text().splitlines()
        self.assertEqual([line for line in lines if "docker compose" in line],
                         ["COMPOSE = EOA_GIT_SHA=$(EOA_GIT_SHA) EOA_TAG=$(EOA_TAG) "
                          "docker compose -p $(IT_PROJECT) -f deploy/compose.yaml",
                          "APP_COMPOSE = docker compose -p $(IT_PROJECT)"])

    def test_it_up(self):
        self.assert_allowed(f'EOA_IMAGE_ID="$image_id" {self.IT} up --detach --wait '
                            "--wait-timeout 180")

    def test_matrix_up(self):
        self.assert_allowed(f'EOA_IMAGE_ID="$image_id" {self.MX} up --detach --wait '
                            "--wait-timeout 180")

    def test_it_down(self):
        self.assert_allowed(f"{self.IT} down --volumes --remove-orphans")

    def test_matrix_down(self):
        self.assert_allowed(f"{self.MX} down --volumes --remove-orphans")

    def test_same_image_listing(self):
        self.assert_allowed(f"{self.IT} ps --all --quiet")

    def test_it_exec(self):
        self.assert_allowed(f"{self.IT} exec -T runner /app/docker/entrypoint.sh it")

    def test_matrix_exec(self):
        self.assert_allowed(f"{self.MX} exec -T runner /app/docker/entrypoint.sh matrix smoke "
                            '--shard 1/4 --prefix "$prefix"')

    def test_matrix_stage(self):
        self.assert_allowed(f"{self.MX} exec -T runner tar -C /runs -cf - .")


class HostMountTest(ProjectPolicyTestCase):
    """AC2: a bind mount of the Docker socket's directory or the host root stays denied, on
    `docker run`, `docker create` and the exempt `docker compose ... run`, in each spelling
    of the option (review of PR #35, finding 1), one test per form. The allowlist of
    MountSourceDeniedTest denies them all; these pin the directories that hold the socket."""

    def test_compose_run_with_var_run(self):
        self.assert_denied(f"{COMPOSE} run -v /var/run:/var/run runner")

    def test_docker_run_with_var_run(self):
        self.assert_denied(f"{RUN} -v /var/run:/var/run eoa-app")

    def test_docker_run_with_the_host_root(self):
        self.assert_denied(f"{RUN} -v /:/host eoa-app")

    def test_compose_run_with_the_host_root(self):
        self.assert_denied(f"{COMPOSE} run -v /:/host runner")

    def test_docker_run_with_run(self):
        self.assert_denied(f"{RUN} -v /run:/run eoa-app")

    def test_compose_run_with_run(self):
        self.assert_denied(f"{COMPOSE} run --volume /run:/run runner")

    def test_docker_run_with_var(self):
        self.assert_denied(f"{RUN} -v /var:/host-var eoa-app")

    def test_docker_run_with_a_trailing_slash(self):
        self.assert_denied(f"{RUN} -v /var/run/:/x eoa-app")

    def test_docker_run_with_a_read_only_suffix(self):
        self.assert_denied(f"{RUN} -v /var/run:/x:ro eoa-app")

    def test_docker_run_with_an_attached_volume(self):
        self.assert_denied(f"{RUN} -v/var/run:/x eoa-app")

    def test_docker_run_with_a_clustered_volume(self):
        self.assert_denied(f"{RUN} -itv /var/run:/x eoa-app")

    def test_docker_run_with_long_volume_and_equals(self):
        self.assert_denied(f"{RUN} --volume=/var/run:/x eoa-app")

    def test_docker_run_with_long_volume_and_a_space(self):
        self.assert_denied(f"{RUN} --volume /var/run:/x eoa-app")

    def test_docker_run_with_the_rootless_socket_directory(self):
        self.assert_denied(f"{RUN} -v /run/user/1000:/x eoa-app")

    def test_docker_run_with_a_parent_segment(self):
        self.assert_denied(f"{RUN} -v /srv/../var/run:/x eoa-app")

    def test_docker_run_with_a_dot_segment(self):
        self.assert_denied(f"{RUN} -v /var/./run:/x eoa-app")

    def test_docker_run_with_a_doubled_slash(self):
        self.assert_denied(f"{RUN} -v //var//run:/x eoa-app")

    def test_docker_run_with_a_variable_source(self):
        self.assert_denied(f'{RUN} -v "$SOCKET_DIR:/x" eoa-app')

    def test_docker_run_with_mount_source(self):
        self.assert_denied(f"{RUN} --mount type=bind,source=/var/run,target=/x eoa-app")

    def test_docker_run_with_mount_src(self):
        self.assert_denied(f"{RUN} --mount type=bind,src=/var/run,dst=/x eoa-app")

    def test_docker_run_with_mount_equals_and_source_first(self):
        self.assert_denied(f"{RUN} --mount=source=/,target=/host,type=bind eoa-app")

    def test_docker_run_with_an_uppercase_mount_key(self):
        self.assert_denied(f"{RUN} --mount type=bind,Source=/run,target=/x eoa-app")

    def test_docker_create_with_mount_source(self):
        self.assert_denied("docker create --mount type=bind,source=/,target=/host eoa-app")

    def test_docker_run_with_a_volume_device(self):
        self.assert_denied(f"{RUN} --mount type=volume,dst=/x,volume-opt=type=none,"
                           "volume-opt=o=bind,volume-opt=device=/var/run eoa-app")

    def test_docker_volume_create_with_a_device(self):
        self.assert_denied("docker volume create --opt type=none --opt o=bind "
                           "--opt device=/var/run eoa-sock")


class MountSourceDeniedTest(ProjectPolicyTestCase):
    """AC2: a mount source off the allowlist is denied, on `docker run`, `docker create` and
    the exempt `docker compose ... run` (maintainer decision of 2026-12-21, which replaced
    the host-source blocklist after review of PR #35, finding 1), one test per form: any
    absolute path, `~`, a `..` segment, an expansion, a quoted source, and every local
    volume device."""

    def test_docker_run_with_proc_1_root_run(self):
        self.assert_denied(f"{RUN} -v /proc/1/root/run:/x eoa-app")

    def test_compose_run_with_proc_1_root_run(self):
        self.assert_denied(f"{COMPOSE} run -v /proc/1/root/run:/x runner")

    def test_docker_run_with_proc_self_root_var_run(self):
        self.assert_denied(f"{RUN} -v /proc/self/root/var/run:/x eoa-app")

    def test_compose_run_with_proc_self_root_var_run(self):
        self.assert_denied(f"{COMPOSE} run -v /proc/self/root/var/run:/x runner")

    def test_docker_run_with_etc(self):
        self.assert_denied(f"{RUN} -v /etc:/x eoa-app")

    def test_compose_run_with_etc(self):
        self.assert_denied(f"{COMPOSE} run -v /etc:/x runner")

    def test_docker_run_with_a_home_directory(self):
        self.assert_denied(f"{RUN} -v /home/nvidia:/x eoa-app")

    def test_compose_run_with_a_home_directory(self):
        self.assert_denied(f"{COMPOSE} run -v /home/nvidia:/x runner")

    def test_docker_run_with_dev(self):
        self.assert_denied(f"{RUN} -v /dev:/x eoa-app")

    def test_compose_run_with_dev(self):
        self.assert_denied(f"{COMPOSE} run -v /dev:/x runner")

    def test_docker_run_with_a_tmp_path(self):
        self.assert_denied(f"{RUN} -v /tmp/x:/x eoa-app")

    def test_compose_run_with_a_tmp_path(self):
        self.assert_denied(f"{COMPOSE} run -v /tmp/x:/x runner")

    def test_compose_run_with_a_bind_under_srv(self):
        self.assert_denied(f"{COMPOSE} run --rm -v /srv/eoa/data:/data runner pytest")

    def test_docker_create_with_etc(self):
        self.assert_denied("docker create -v /etc:/x eoa-app")

    def test_docker_container_run_with_etc(self):
        self.assert_denied("docker container run --rm -v /etc:/x eoa-app")

    def test_attached_volume(self):
        self.assert_denied(f"{RUN} -v/etc:/x eoa-app")

    def test_volume_with_equals(self):
        self.assert_denied(f"{RUN} -v=/etc:/x eoa-app")

    def test_clustered_volume(self):
        self.assert_denied(f"{RUN} -itv /etc:/x eoa-app")

    def test_long_volume_with_a_space(self):
        self.assert_denied(f"{RUN} --volume /etc:/x eoa-app")

    def test_long_volume_with_equals(self):
        self.assert_denied(f"{COMPOSE} run --volume=/etc:/x runner")

    def test_home_shorthand(self):
        self.assert_denied(f"{RUN} -v ~/.ssh:/x eoa-app")

    def test_home_shorthand_alone(self):
        self.assert_denied(f"{RUN} -v ~:/x eoa-app")

    def test_quoted_source_with_a_space(self):
        self.assert_denied(f"{RUN} -v '/etc/a b:/x' eoa-app")

    def test_quoted_attached_source_with_a_space(self):
        self.assert_denied(f"{RUN} '-v/etc/a b:/x' eoa-app")

    def test_quoted_source_with_an_apostrophe(self):
        self.assert_denied(f"{RUN} -v \"/etc/a'b:/x\" eoa-app")

    def test_a_backtick_source(self):
        self.assert_denied(f"{RUN} -v \"`pwd`/data:/x\" eoa-app")

    def test_the_working_directory_itself(self):
        self.assert_denied(f"{RUN} -v .:/x eoa-app")

    def test_mount_bind_with_proc(self):
        self.assert_denied(f"{RUN} --mount type=bind,source=/proc/1/root/run,target=/x eoa-app")

    def test_compose_run_mount_bind_with_etc(self):
        self.assert_denied(f"{COMPOSE} run --mount type=bind,src=/etc,dst=/x runner")

    def test_mount_with_an_uppercase_src_key(self):
        self.assert_denied(f"{RUN} --mount type=bind,SRC=/home/nvidia,dst=/x eoa-app")

    def test_mount_with_the_source_last(self):
        self.assert_denied(f"{RUN} --mount target=/x,type=bind,source=/dev eoa-app")

    def test_mount_with_a_csv_quoted_source(self):
        self.assert_denied(f"{RUN} --mount 'type=bind,\"source=/etc\",target=/x' eoa-app")

    def test_mount_with_a_home_source(self):
        self.assert_denied(f"{RUN} --mount type=bind,source=~/x,target=/x eoa-app")

    def test_relative_volume_device(self):
        self.assert_denied(f"{RUN} --mount type=volume,dst=/x,volume-opt=type=none,"
                           "volume-opt=o=bind,volume-opt=device=./data eoa-app")

    def test_volume_create_with_a_relative_device(self):
        self.assert_denied("docker volume create --opt type=none --opt o=bind "
                           "--opt device=data/x eoa-data")

    def test_volume_create_with_a_short_opt_device(self):
        self.assert_denied("docker volume create -o type=none -o o=bind -o device=etc eoa-data")


class RelativeVolumeDeniedTest(ProjectPolicyTestCase):
    """AC2: `-v` and `--volume` take no bind source at all, relative ones included, on
    `docker run` and the exempt `docker compose ... run` (maintainer decision of 2026-12-21,
    named volumes only, after review of PR #35, round 4, finding 1): a relative source
    resolves against the shell's working directory, which a `cd`, `pushd` or `env -C` before
    the command moves anywhere, and the policy cannot track it. One test per form; the bind
    mounts the experiments need are declared in `deploy/compose.yaml`."""

    def test_docker_run_with_the_working_directory_slash(self):
        self.assert_denied(f"{RUN} -v ./:/x eoa-app")

    def test_compose_run_with_the_working_directory_slash(self):
        self.assert_denied(f"{COMPOSE} run --rm -v ./:/x runner")

    def test_compose_run_with_the_working_directory(self):
        self.assert_denied(f"{COMPOSE} run --rm -v .:/x runner")

    def test_docker_run_with_a_dotted_relative_bind(self):
        self.assert_denied(f"{RUN} -v ./data:/data eoa-app")

    def test_compose_run_with_a_dotted_relative_bind(self):
        self.assert_denied(f"{COMPOSE} run --rm -v ./data:/data runner pytest")

    def test_docker_run_with_a_relative_bind_without_a_dot(self):
        self.assert_denied(f"{RUN} -v data/x:/y eoa-app")

    def test_compose_run_with_a_relative_bind_without_a_dot(self):
        self.assert_denied(f"{COMPOSE} run --rm -v data/x:/y runner")

    def test_docker_run_with_long_volume_and_equals(self):
        self.assert_denied(f"{RUN} --volume=./x:/y eoa-app")

    def test_compose_run_with_long_volume_and_equals(self):
        self.assert_denied(f"{COMPOSE} run --rm --volume=./x:/y runner")

    def test_docker_run_after_cd_to_run(self):
        self.assert_denied(f"cd /run && {RUN} -v ./:/x eoa-app")

    def test_compose_run_after_cd_to_run(self):
        self.assert_denied(f"cd /run && {COMPOSE} run --rm -v ./:/x runner")

    def test_docker_run_after_cd_to_the_host_root(self):
        self.assert_denied(f"cd / && {RUN} -v ./:/host eoa-app")

    def test_compose_run_after_cd_to_the_host_root(self):
        self.assert_denied(f"cd / && {COMPOSE} run --rm -v ./:/host runner")

    def test_docker_run_after_pushd(self):
        self.assert_denied(f"pushd /run && {RUN} -v ./:/x eoa-app")

    def test_compose_run_after_pushd(self):
        self.assert_denied(f"pushd /run && {COMPOSE} run --rm -v ./:/x runner")

    def test_docker_run_through_env_chdir(self):
        self.assert_denied("env -C /run docker run -v ./:/x eoa-app")

    def test_compose_run_through_env_chdir(self):
        self.assert_denied(f"env -C /run {COMPOSE} run --rm -v ./:/x runner")

    # Allowed until round 4 (OwnMountsAllowedTest, MountRulesAllowedTest), denied since.

    def test_docker_run_with_a_relative_bind_under_deploy(self):
        self.assert_denied(f"{RUN} -v ./deploy/data:/data eoa-app")

    def test_relative_path_without_a_dot(self):
        self.assert_denied(f"{RUN} -v results/x:/x eoa-app")

    def test_directory_with_a_trailing_slash(self):
        self.assert_denied(f"{RUN} -v data/:/data:ro eoa-app")

    def test_attached_relative_volume(self):
        self.assert_denied(f"{RUN} -v./data:/data eoa-app")

    def test_relative_volume_with_equals(self):
        self.assert_denied(f"{RUN} --volume=./data:/data eoa-app")

    def test_clustered_relative_volume(self):
        self.assert_denied(f"{RUN} -itv ./data:/data eoa-app")

    def test_shell_quoted_relative_volume(self):
        self.assert_denied(f"{RUN} -v './data:/data' eoa-app")

    def test_a_verbose_flag_before_a_test_node_id(self):
        # The policy reads a container command's `-v` like Docker's: write `--verbose`.
        self.assert_denied(f"{COMPOSE} run --rm runner pytest -v tests/unit/test_x.py::T")


class OwnMountsAllowedTest(ProjectPolicyTestCase):
    """The mounts with no host source, a named or anonymous volume through `-v`, a volume or
    tmpfs through `--mount`, and `--tmpfs`, stay allowed beside the denies above (maintainer
    decisions of 2026-12-21), one test per form. Every bind source, relative ones included,
    is denied since round 5: RelativeVolumeDeniedTest."""

    def test_docker_run_with_a_named_volume(self):
        self.assert_allowed(f"{RUN} -v eoa-cache:/cache eoa-app")

    def test_compose_run_with_a_named_volume(self):
        self.assert_allowed(f"{COMPOSE} run --rm -v eoa-cache:/cache runner pytest")

    def test_named_volume_read_only(self):
        self.assert_allowed(f"{RUN} -v eoa-cache:/cache:ro eoa-app")

    def test_compose_run_with_an_anonymous_volume(self):
        self.assert_allowed(f"{COMPOSE} run --rm -v /cache runner")

    def test_anonymous_volume(self):
        self.assert_allowed(f"{RUN} -v /cache eoa-app:6b2aa2a")

    def test_tmpfs(self):
        self.assert_allowed(f"{RUN} --tmpfs /run eoa-app")

    def test_mount_tmpfs(self):
        self.assert_allowed(f"{RUN} --mount type=tmpfs,target=/run eoa-app")

    def test_mount_named_volume(self):
        self.assert_allowed(f"{RUN} --mount type=volume,source=eoa-cache,target=/cache eoa-app")

    def test_a_verbose_flag_in_the_container_command(self):
        self.assert_allowed(f"{COMPOSE} run --rm runner pytest -v tests/unit/test_x.py")

    def test_a_long_verbose_flag_before_a_test_node_id(self):
        self.assert_allowed(f"{COMPOSE} run --rm runner pytest --verbose tests/unit/test_x.py::T")


class MountTypeDeniedTest(ProjectPolicyTestCase):
    """AC2: `--mount` is denied unless it is a bare `type=volume` with a named volume or a
    `type=tmpfs`, in every spelling, on `docker run`, `docker create` and the exempt
    `docker compose ... run` (maintainer decision of 2026-12-21, after review of PR #35,
    round 3, finding 1), one test per form."""

    def test_reviewer_source_with_a_space(self):
        self.assert_denied(f'{RUN} --mount "type=bind,source=./ /../../../../../../run,'
                           'target=/x" eoa-app')

    def test_reviewer_source_with_an_apostrophe(self):
        self.assert_denied(f"{RUN} --mount \"type=bind,source=./'/../../../../../../run,"
                           "target=/x\" eoa-app")

    def test_source_with_a_csv_escaped_quote(self):
        self.assert_denied(f"{RUN} --mount 'type=bind,source=./\"\"/../../run,target=/x' "
                           "eoa-app")

    def test_relative_bind(self):
        self.assert_denied(f"{RUN} --mount type=bind,source=./x,target=/y eoa-app")

    def test_compose_run_relative_bind(self):
        self.assert_denied(f"{COMPOSE} run --mount type=bind,src=./data,dst=/data runner")

    def test_docker_create_relative_bind(self):
        self.assert_denied("docker create --mount=type=bind,source=./x,target=/y eoa-app")

    def test_without_a_type(self):
        self.assert_denied(f"{RUN} --mount source=x,target=/y eoa-app")

    def test_a_second_type(self):
        self.assert_denied(f"{RUN} --mount type=volume,type=bind,source=x,target=/y eoa-app")

    def test_a_volume_driver(self):
        self.assert_denied(f"{RUN} --mount type=volume,source=x,target=/y,"
                           "volume-driver=local eoa-app")

    def test_a_volume_opt(self):
        self.assert_denied(f"{RUN} --mount type=volume,source=x,target=/y,"
                           "volume-opt=o=bind eoa-app")

    def test_a_bind_propagation(self):
        self.assert_denied(f"{RUN} --mount type=volume,source=x,target=/y,"
                           "bind-propagation=shared eoa-app")

    def test_a_volume_with_a_relative_source(self):
        self.assert_denied(f"{RUN} --mount type=volume,source=./x,target=/y eoa-app")

    def test_a_quoted_attached_value(self):
        self.assert_denied(f'{RUN} "--mount=type=volume,source=eoa x,target=/c" eoa-app')

    def test_without_a_value(self):
        self.assert_denied(f"{RUN} --mount eoa-app")


class QuotedVolumeTest(ProjectPolicyTestCase):
    """AC2: a `-v` or `--volume` value with a quote, whitespace, a backslash, `$` or a
    backtick is denied, with or without a `:` (maintainer decision of 2026-12-21), one test
    per form."""

    def test_value_with_a_space_and_no_colon(self):
        self.assert_denied(f'{RUN} -v "/x y" eoa-app')

    def test_long_value_with_a_space_and_no_colon(self):
        self.assert_denied(f"{RUN} --volume 'x y' eoa-app")

    def test_attached_value_with_a_space_and_no_colon(self):
        self.assert_denied(f"{RUN} '-vx y' eoa-app")

    def test_value_with_an_apostrophe_and_no_colon(self):
        self.assert_denied(f"{RUN} -v \"x'y\" eoa-app")


class VolumeCreateOptionTest(ProjectPolicyTestCase):
    """AC2: `docker volume create` takes no driver option, in every spelling, and no driver
    but `local` (maintainer decision of 2026-12-21, after review of PR #35, round 3,
    finding 2), one test per form."""

    def test_reviewer_attached_short_opts(self):
        self.assert_denied("docker volume create -otype=none -oo=bind -odevice=/run eoa-sock")

    def test_short_opt_with_a_space(self):
        self.assert_denied("docker volume create -o type=none eoa-x")

    def test_attached_short_opt(self):
        self.assert_denied("docker volume create -otype=none eoa-x")

    def test_short_opt_with_equals(self):
        self.assert_denied("docker volume create -o=type=none eoa-x")

    def test_long_opt_with_a_space(self):
        self.assert_denied("docker volume create --opt type=none eoa-x")

    def test_long_opt_with_equals(self):
        self.assert_denied("docker volume create --opt=type=none eoa-x")

    def test_short_option_cluster_ending_in_o(self):
        self.assert_denied("docker volume create -ao type=none eoa-x")

    def test_driver_with_a_space(self):
        self.assert_denied("docker volume create --driver other eoa-x")

    def test_driver_with_equals(self):
        self.assert_denied("docker volume create --driver=other eoa-x")

    def test_short_driver_with_a_space(self):
        self.assert_denied("docker volume create -d other eoa-x")

    def test_attached_short_driver(self):
        self.assert_denied("docker volume create -dother eoa-x")

    def test_short_driver_with_equals(self):
        self.assert_denied("docker volume create -d=other eoa-x")


class MountRulesAllowedTest(ProjectPolicyTestCase):
    """The forms the round 4 mount and volume rules keep stay allowed (maintainer decision of
    2026-12-21), one test per form."""

    def test_compose_up(self):
        self.assert_allowed(f"{COMPOSE} up -d --wait")

    def test_compose_down_with_volumes(self):
        self.assert_allowed(f"{COMPOSE} down -v --remove-orphans")

    def test_compose_stop(self):
        self.assert_allowed(f"{COMPOSE} stop payments")

    def test_named_volume(self):
        self.assert_allowed(f"{RUN} -v eoa-cache:/cache eoa-app")

    def test_anonymous_volume(self):
        self.assert_allowed(f"{RUN} -v /cache eoa-app")

    def test_mount_named_volume(self):
        self.assert_allowed(f"{RUN} --mount type=volume,source=eoa-cache,target=/c eoa-app")

    def test_mount_named_volume_with_equals(self):
        self.assert_allowed(f"{RUN} --mount=type=volume,source=eoa-cache,target=/c eoa-app")

    def test_mount_with_uppercase_keys_and_readonly(self):
        self.assert_allowed(f"{RUN} --mount Type=Volume,Source=eoa-cache,Target=/c,readonly "
                            "eoa-app")

    def test_mount_anonymous_volume(self):
        self.assert_allowed(f"{RUN} --mount type=volume,target=/t eoa-app")

    def test_mount_tmpfs(self):
        self.assert_allowed(f"{RUN} --mount type=tmpfs,target=/t eoa-app")

    def test_compose_run_mount_named_volume(self):
        self.assert_allowed(f"{COMPOSE} run --rm --mount type=volume,source=eoa-cache,"
                            "target=/c runner")

    def test_volume_create(self):
        self.assert_allowed("docker volume create eoa-cache")

    def test_volume_create_with_the_local_driver(self):
        self.assert_allowed("docker volume create --driver local eoa-cache")

    def test_volume_create_with_the_local_driver_and_equals(self):
        self.assert_allowed("docker volume create --driver=local --label a=b eoa-cache")

    def test_volume_create_with_the_short_local_driver(self):
        self.assert_allowed("docker volume create -d local eoa-cache")

    def test_volume_create_with_the_attached_short_local_driver(self):
        self.assert_allowed("docker volume create -dlocal eoa-cache")


class HostOptionTest(ProjectPolicyTestCase):
    """The run options that give a container the host stay denied, in both their
    `--opt=value` and `--opt value` forms (maintainer decision of 2026-12-21), one test per
    form."""

    def test_pid_host_attached(self):
        self.assert_denied(f"{RUN} --pid=host eoa-app")

    def test_pid_host_separate(self):
        self.assert_denied(f"{RUN} --pid host eoa-app")

    def test_ipc_host_attached(self):
        self.assert_denied(f"{RUN} --ipc=host eoa-app")

    def test_ipc_host_separate(self):
        self.assert_denied(f"{RUN} --ipc host eoa-app")

    def test_userns_host_attached(self):
        self.assert_denied(f"{RUN} --userns=host eoa-app")

    def test_userns_host_separate(self):
        self.assert_denied(f"{RUN} --userns host eoa-app")

    def test_network_host_attached(self):
        self.assert_denied(f"{RUN} --network=host eoa-app")

    def test_network_host_separate(self):
        self.assert_denied(f"{RUN} --network host eoa-app")

    def test_net_host_attached(self):
        self.assert_denied(f"{RUN} --net=host eoa-app")

    def test_net_host_separate(self):
        self.assert_denied(f"{RUN} --net host eoa-app")

    def test_cap_add_attached(self):
        self.assert_denied(f"{RUN} --cap-add=SYS_ADMIN eoa-app")

    def test_cap_add_separate(self):
        self.assert_denied(f"{RUN} --cap-add SYS_ADMIN eoa-app")

    def test_device_attached(self):
        self.assert_denied(f"{RUN} --device=/dev/sda eoa-app")

    def test_device_separate(self):
        self.assert_denied(f"{RUN} --device /dev/sda eoa-app")

    def test_security_opt_attached(self):
        self.assert_denied(f"{RUN} --security-opt=apparmor=unconfined eoa-app")

    def test_security_opt_separate(self):
        self.assert_denied(f"{RUN} --security-opt seccomp=unconfined eoa-app")

    def test_docker_create_with_cap_add(self):
        self.assert_denied("docker create --cap-add ALL eoa-app")

    def test_docker_container_run_with_network_host(self):
        self.assert_denied("docker container run --rm --network host eoa-app")

    def test_compose_run_with_pid_host(self):
        self.assert_denied(f"{COMPOSE} run --pid=host runner")

    def test_compose_run_with_cap_add(self):
        self.assert_denied(f"{COMPOSE} run --cap-add SYS_PTRACE runner")

    def test_compose_create_with_a_device(self):
        self.assert_denied(f"{COMPOSE} create --device /dev/sda")


class OtherDaemonTest(ProjectPolicyTestCase):
    """A Docker command pointed at another daemon stays denied (maintainer decision of
    2026-12-21), one test per form. `-H`, `--host`, `-c`, `--context` and `--config` are
    Docker global options: `exempt` is not asked about a command that has one, so the
    template's deny stands, and what the template allows by itself stays allowed (ADR 0003,
    Known limits)."""

    GLOBAL_OPTIONS = ("-H tcp://other:2375", "--host=tcp://other:2375", "-c other",
                      "--context other", "--config /tmp/other")

    def test_a_global_option_on_the_projects_own_commands(self):
        for option in self.GLOBAL_OPTIONS:
            self.assert_denied(f"docker {option} stop eoa-x")
            self.assert_denied(f"docker {option} image rm eoa-app:dev")
            self.assert_denied(
                f"docker {option} compose -p eoa-probe -f deploy/compose.yaml down")

    def test_a_global_option_on_what_the_template_allows(self):
        # The known limit: allowed on another daemon too.
        for option in self.GLOBAL_OPTIONS:
            self.assert_allowed(f"docker {option} ps")
            self.assert_allowed(f"docker {option} run --rm eoa-app")

    def test_docker_host_assignment_on_compose(self):
        self.assert_denied(f"DOCKER_HOST=ssh://other {COMPOSE} down")

    def test_docker_host_assignment_on_a_container_verb(self):
        self.assert_denied("DOCKER_HOST=tcp://other:2375 docker stop eoa-dev-postgres-1")

    def test_docker_context_assignment(self):
        self.assert_denied("DOCKER_CONTEXT=other docker stop eoa-dev-postgres-1")

    def test_docker_config_assignment(self):
        self.assert_denied("DOCKER_CONFIG=/tmp/other docker stop eoa-dev-postgres-1")

    def test_docker_host_through_env(self):
        self.assert_denied("env DOCKER_HOST=tcp://other:2375 docker run --rm eoa-app")

    def test_export_docker_host(self):
        self.assert_denied("export DOCKER_HOST=ssh://other && docker stop eoa-dev-postgres-1")

    def test_docker_context_use(self):
        self.assert_denied("docker context use other")

    def test_docker_context_create(self):
        self.assert_denied("docker context create other --docker host=ssh://other")


class SettingsExemptionsTest(unittest.TestCase):
    """AC3: `.agents/config.json → permission_exemptions` lists the lifted settings rules, and
    `.claude/settings.json` no longer denies or asks for any of them."""

    def test_settings_no_longer_deny_the_exempted_rules(self):
        import json
        root = POLICY_DIR.parents[1]
        exemptions = json.loads((root / ".agents" / "config.json").read_text())["permission_exemptions"]
        self.assertTrue(exemptions, "permission_exemptions is empty")
        permissions = json.loads((root / ".claude" / "settings.json").read_text())["permissions"]
        for rule in exemptions:
            with self.subTest(rule=rule):
                self.assertNotIn(rule, permissions.get("deny", []))
                self.assertNotIn(rule, permissions.get("ask", []))


class ProjectSettingsTest(unittest.TestCase):
    """Ticket #240, AC1: what a template update must leave in `.agents/config.json`."""

    def test_a_template_update_keeps_the_projects_settings(self):
        import json
        config = json.loads((POLICY_DIR.parent / "config.json").read_text())
        # Maintainer, 2026-12-28: CI deletes merged branches, never an agent.
        self.assertEqual(config["remote_cleanup"], "ci")
        self.assertEqual(config["release_publishing"], "ci")
        # The reviewer reads CI logs through it, so no ticket PR an agent merges changes it.
        self.assertIn("scripts/job_log.py", config["protected_paths"])


class TemplateAllowedFormsTest(ProjectPolicyTestCase):
    """The read forms the template allows stay allowed (plan Section 5.4, AC4's `config`)."""

    def test_compose_config(self):
        self.assert_allowed(f"{COMPOSE} config")

    def test_compose_ps_and_logs(self):
        self.assert_allowed(f"{COMPOSE} ps")
        self.assert_allowed(f"{COMPOSE} logs --tail 50 payments")

    def test_docker_build(self):
        self.assert_allowed("docker build -t eoa-app:dev -f docker/Dockerfile .")


if __name__ == "__main__":
    unittest.main()
