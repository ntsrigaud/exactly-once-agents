"""Tests for this project's policy extension, .agents/policy/project_policy.py (ADR 0003).

Agents run this project's own Docker commands, `eoa-` names only (plan Section 5.4, issue #4):
each allowed form is allowed and each other case stays denied, one test per form or case.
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

    def test_compose_with_long_options_and_two_deploy_files(self):
        self.assert_allowed("docker compose --project-name=eoa-it-s1 --file deploy/compose.yaml "
                            "-f deploy/compose.dev.yaml up -d")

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
