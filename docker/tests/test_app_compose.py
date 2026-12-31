"""Checks of deploy/compose.app.yaml, the application's stack (ticket 5.5, #169, AC5, AC6 and AC8;
ADR 0012, Sections 1 and 7).

No CI job starts this stack (ADR 0011), and the maintainer decides who does (ADR 0012, Section 10):
these checks read the file. What only a start shows is named in the pull request: that the services
become healthy, that a port is published through `edge`, that Compose refuses an empty
`${EOA_PG_PASSWORD:?}`, and that a container's tmpfs ends with it.

Run: make docker-test
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "deploy" / "compose.app.yaml"
EXPERIMENT = ROOT / "deploy" / "compose.yaml"
PORT = "${EOA_APP_PORT:-8000}"
PASSWORD = r"^\$\{EOA_PG_PASSWORD:\?[^}]+\}$"
DSN = "postgresql://postgres@postgres:5432/postgres"
SHARED = ("postgres", "payments", "email", "agent-host")
# The keys of a health check that say when it runs and how often it may fail.
TIMING = ("interval", "start_interval", "start_period", "retries")


def seconds(duration: str) -> int:
    assert re.fullmatch(r"\d+s", duration), duration
    return int(duration[:-1])


def mib(size: str) -> int:
    return int(size[:-1]) * (1024 if size.endswith("g") else 1)


class AppStack(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = COMPOSE.read_text(encoding="utf-8")
        cls.settings = "\n".join(
            line for line in cls.text.splitlines() if not line.lstrip().startswith("#")
        )
        cls.compose = yaml.safe_load(cls.text)
        cls.services = cls.compose["services"]
        cls.experiment = yaml.safe_load(EXPERIMENT.read_text(encoding="utf-8"))["services"]

    def test_the_services_are_the_six_of_the_adr_and_the_project_is_an_eoa_one(self) -> None:
        self.assertEqual(set(self.services), {*SHARED, "llm", "web"})
        self.assertRegex(self.compose["name"], r"^eoa-app-")

    # --- the network: one port, on the loopback address ----------------------------------------

    def test_only_web_publishes_a_port_and_only_on_the_loopback_address(self) -> None:
        published = {name: each["ports"] for name, each in self.services.items() if "ports" in each}
        self.assertEqual(published, {"web": [f"127.0.0.1:{PORT}:8000"]})
        for name, service in self.services.items():
            with self.subTest(service=name):
                self.assertNotIn("network_mode", service)
                self.assertNotIn("expose", service)
                self.assertNotIn("extra_hosts", service)

    def test_the_stack_network_is_internal_and_edge_has_web_alone(self) -> None:
        networks = self.compose["networks"]
        self.assertEqual(set(networks), {"stack", "edge"})
        self.assertIs(networks["stack"]["internal"], True)
        self.assertFalse((networks["edge"] or {}).get("internal", False))
        for name, service in self.services.items():
            with self.subTest(service=name):
                expected = {"stack", "edge"} if name == "web" else {"stack"}
                self.assertEqual(set(service["networks"]), expected)

    def test_the_hosts_web_accepts_come_from_the_port_that_is_published(self) -> None:
        env = self.services["web"]["environment"]
        self.assertEqual(env["EOA_APP_HOSTS"], f"127.0.0.1:{PORT},localhost:{PORT}")
        # The variable has one default, wherever the file names it.
        named = set(re.findall(r"\$\{EOA_APP_PORT[^}]*\}", self.text))
        self.assertEqual(named, {PORT})

    # --- the password ---------------------------------------------------------------------------

    def test_postgres_and_each_of_its_clients_name_the_password_in_the_form_that_refuses_none(
        self,
    ) -> None:
        self.assertRegex(self.services["postgres"]["environment"]["EOA_PG_PASSWORD"], PASSWORD)
        for name in ("payments", "email", "agent-host", "web"):
            with self.subTest(service=name):
                env = self.services[name]["environment"]
                self.assertRegex(env["PGPASSWORD"], PASSWORD)
                self.assertEqual(env["EOA_PG_DSN"], DSN)
        # No other form of it, which an empty value would pass, and no value in the file.
        forms = re.findall(r"\$\{?EOA_PG_PASSWORD[^\s\"']*", self.settings)
        self.assertEqual(len(forms), 5)
        for form in forms:
            self.assertTrue(form.startswith("${EOA_PG_PASSWORD:?"), form)

    def test_the_model_service_which_no_connection_needs_is_given_no_password(self) -> None:
        self.assertNotIn("environment", self.services["llm"])

    # --- what each service is given --------------------------------------------------------------

    def test_no_tracing_variable_is_set_and_none_is_passed_through(self) -> None:
        self.assertNotRegex(self.settings, r"LANGSMITH|LANGCHAIN")
        for name, service in self.services.items():
            with self.subTest(service=name):
                self.assertNotIn("env_file", service)
                env = service.get("environment", {})
                # A mapping: the list form can name a variable alone and pass the host's value.
                self.assertIsInstance(env, dict)
                self.assertNotIn(None, env.values())

    def test_web_runs_the_app_role_and_is_given_each_address(self) -> None:
        web = self.services["web"]
        self.assertEqual(web["command"], ["app"])
        env = web["environment"]
        self.assertEqual(env["EOA_APP_BIND_HOST"], "0.0.0.0")
        self.assertNotIn("EOA_APP_BIND_PORT", env)
        self.assertEqual(env["EOA_LAUNCHER"], "compose")
        self.assertEqual(env["EOA_AGENT_HOST_URL"], "http://agent-host:8003")
        self.assertEqual(env["EOA_LLM_URL"], "http://llm:8080")
        for name in ("postgres", "agent-host", "llm"):
            self.assertEqual(web["depends_on"][name]["condition"], "service_healthy")
        self.assertEqual(web["healthcheck"]["test"], ["CMD", "python", "-m", "eoa.app.health"])

    def test_the_agent_host_keeps_its_own_limit_of_4_runs(self) -> None:
        # ADR 0012, Section 2, What the count assumes: the count of a confirmation is that limit.
        self.assertNotIn("EOA_AGENT_HOST_RUNS", self.settings)

    def test_the_services_of_the_experiment_are_as_there_but_for_the_password(self) -> None:
        for name in SHARED:
            with self.subTest(service=name):
                here, there = dict(self.services[name]), dict(self.experiment[name])
                env = dict(here.pop("environment"))
                password = env.pop("EOA_PG_PASSWORD" if name == "postgres" else "PGPASSWORD")
                self.assertRegex(password, PASSWORD)
                self.assertEqual(env, there.pop("environment"))
                here.pop("image"), there.pop("image")
                # When the check runs differs (below): what it asks, and for how long, does not.
                checks = [dict(each.pop("healthcheck")) for each in (here, there)]
                for check in checks:
                    for timing in TIMING:
                        check.pop(timing, None)
                self.assertEqual(checks[0], checks[1])
                self.assertEqual(here, there)

    # --- the health checks (#190) ----------------------------------------------------------------

    def test_a_health_check_runs_often_only_while_its_service_starts(self) -> None:
        for name, service in self.services.items():
            with self.subTest(service=name):
                check = service["healthcheck"]
                self.assertEqual(check["interval"], "30s")
                self.assertLessEqual(seconds(check["start_interval"]), 5)
                self.assertLess(seconds(check["timeout"]), 30)

    def test_every_service_has_the_start_period_of_a_model_loaded_from_a_hard_disk(self) -> None:
        # The model was loaded 258 s after its container's start on the i7-7500U, and Postgres,
        # from the same disk, took 53.6 s (#190). Docker uses `start_interval` during the start
        # period alone, so a longer one costs a fast start nothing.
        for name, service in self.services.items():
            with self.subTest(service=name):
                self.assertEqual(service["healthcheck"]["start_period"], "600s")

    def test_the_wait_of_app_up_covers_a_slow_model_and_then_the_warm_up(self) -> None:
        live = (ROOT / "src" / "eoa" / "model" / "live.py").read_text(encoding="utf-8")
        (bound,) = re.findall(r"^WARM_UP_TIMEOUT_S = ([\d.]+)$", live, re.M)
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        (wait,) = re.findall(r"\$\(APP_FILE\) up --detach --wait --wait-timeout (\d+)", makefile)
        check = self.services["web"]["healthcheck"]
        # `web` starts once `llm` is healthy: its process starts from the same slow disk (60 s,
        # above the 53.6 s of Postgres), the warm-up takes all of its bound, and a check sees it.
        web = 60 + float(bound) + seconds(check["start_interval"]) + seconds(check["timeout"])
        self.assertGreaterEqual(seconds(check["start_period"]), web)
        model = seconds(self.services["llm"]["healthcheck"]["start_period"])
        self.assertGreaterEqual(int(wait), model + web)

    def test_docker_gives_a_service_up_before_a_wait_of_app_up_ends(self) -> None:
        # A wait of Compose that reaches --wait-timeout may end without an error (read in the
        # source of Compose 2.40.0), and `make up` would print the address of a stack that is not
        # healthy. A service Docker calls unhealthy is an error, so that has to come first: after
        # the start period, a last check begun within it, and `retries` checks that hang.
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        (wait,) = re.findall(r"\$\(APP_FILE\) up --detach --wait --wait-timeout (\d+)", makefile)
        for name, service in self.services.items():
            with self.subTest(service=name):
                check = service["healthcheck"]
                timeout = seconds(check["timeout"])
                checks = timeout + check["retries"] * (seconds(check["interval"]) + timeout)
                self.assertGreater(int(wait), seconds(check["start_period"]) + checks)

    # --- the hardening ---------------------------------------------------------------------------

    def test_every_service_runs_a_local_image_of_this_commit(self) -> None:
        for name, service in self.services.items():
            with self.subTest(service=name):
                image = "eoa-llm" if name == "llm" else "eoa-app"
                self.assertRegex(service["image"], rf"^{image}:\$\{{EOA_TAG:\?[^}}]+\}}$")
                self.assertEqual(service["pull_policy"], "never")
                self.assertNotIn("build", service)

    def test_every_service_is_hardened_and_limited(self) -> None:
        for name, service in self.services.items():
            with self.subTest(service=name):
                self.assertEqual(service["user"], "10001:10001")
                self.assertIs(service["read_only"], True)
                self.assertEqual(service["cap_drop"], ["ALL"])
                self.assertEqual(service["security_opt"], ["no-new-privileges:true"])
                self.assertIs(service["init"], True)
                for absent in ("privileged", "cap_add", "devices", "volumes", "secrets", "pid"):
                    self.assertNotIn(absent, service)
                self.assertEqual(len(service["tmpfs"]), 1)
                self.assertRegex(service["tmpfs"][0], r"^/tmp:size=\d+m,mode=1777$")
                limits = service["deploy"]["resources"]["limits"]
                self.assertGreater(float(limits["cpus"]), 0)
                self.assertRegex(str(limits["memory"]), r"^\d+[mg]$")
                self.assertGreater(int(limits["pids"]), 0)
                check = service["healthcheck"]
                self.assertEqual(check["test"][0], "CMD")
                self.assertIn("timeout", check)
        self.assertNotIn("volumes", self.compose)
        self.assertNotIn("secrets", self.compose)

    def test_web_has_the_memory_of_four_password_hashes_and_its_process(self) -> None:
        limits = self.services["web"]["deploy"]["resources"]["limits"]
        self.assertGreaterEqual(mib(limits["memory"]), 384)

    def test_the_model_service_has_the_threads_and_the_memory_that_were_measured(self) -> None:
        # docs/testing.md, The Model Service: 4 threads, 2.116 GiB after the 40 requests.
        limits = self.services["llm"]["deploy"]["resources"]["limits"]
        self.assertEqual(float(limits["cpus"]), 4.0)
        self.assertGreaterEqual(mib(limits["memory"]), 3 * 1024)
        self.assertEqual(
            self.services["llm"]["healthcheck"]["test"],
            ["CMD", "curl", "-fsS", "http://localhost:8080/health"],
        )


if __name__ == "__main__":
    unittest.main()
