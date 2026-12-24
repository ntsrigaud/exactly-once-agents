"""Checks of deploy/compose.yaml: the hardened reference stack of ticket 1.1, AC4 (ADR 0009).

The stack itself is brought up healthy and removed again by `make it-up` and `make it-down`;
these checks pin what every service must declare, so a later service cannot join without it.
"""

import re
import unittest
from pathlib import Path
from typing import ClassVar

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "deploy" / "compose.yaml"


class ComposeStack(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
        cls.services = cls.compose["services"]

    def each_service(self):
        self.assertTrue(self.services)
        for name, service in self.services.items():
            with self.subTest(service=name):
                yield name, service

    def test_postgres_and_runner_are_defined(self):
        self.assertIn("postgres", self.services)
        self.assertIn("runner", self.services)

    def test_every_service_runs_the_one_local_image(self):
        for _, service in self.each_service():
            self.assertRegex(service["image"], r"^eoa-app:\$\{EOA_TAG:\?[^}]+\}$")
            self.assertEqual(service.get("pull_policy"), "never")
            self.assertNotIn("build", service)

    def test_every_service_is_hardened(self):
        for _, service in self.each_service():
            self.assertEqual(service.get("user"), "10001:10001")
            self.assertIs(service.get("read_only"), True)
            self.assertEqual(service.get("cap_drop"), ["ALL"])
            self.assertIn("no-new-privileges:true", service.get("security_opt", []))
            self.assertIs(service.get("init"), True)
            self.assertNotIn("privileged", service)
            self.assertNotIn("cap_add", service)
            self.assertNotIn("network_mode", service)

    def test_every_service_has_cpu_memory_and_pid_limits(self):
        for _, service in self.each_service():
            limits = service["deploy"]["resources"]["limits"]
            self.assertGreater(float(limits["cpus"]), 0)
            self.assertRegex(str(limits["memory"]), r"^\d+[mg]$")
            self.assertGreater(int(limits["pids"]), 0)

    def test_every_service_writes_only_to_a_sized_tmpfs(self):
        for _, service in self.each_service():
            self.assertTrue(service.get("tmpfs"))
            for mount in service["tmpfs"]:
                self.assertRegex(mount, r"^/tmp:.*size=\d+[mk]")
            self.assertNotIn("volumes", service)

    def test_every_service_has_a_healthcheck(self):
        for _, service in self.each_service():
            check = service["healthcheck"]
            self.assertEqual(check["test"][0], "CMD")
            self.assertIn("timeout", check)
            self.assertIn("retries", check)

    def test_no_port_is_published(self):
        for _, service in self.each_service():
            self.assertNotIn("ports", service)

    def test_the_network_is_internal(self):
        networks = self.compose["networks"]
        self.assertTrue(networks)
        for name, network in networks.items():
            with self.subTest(network=name):
                self.assertIs(network.get("internal"), True)
        for _, service in self.each_service():
            self.assertTrue(set(service["networks"]) <= set(networks))

    def test_no_named_volume_or_bind_mount(self):
        self.assertNotIn("volumes", self.compose)

    def test_runner_waits_for_a_healthy_postgres(self):
        depends = self.services["runner"]["depends_on"]
        self.assertEqual(depends["postgres"]["condition"], "service_healthy")

    def test_runner_health_is_the_hello_world_run(self):
        self.assertIn("/app/docker/hello.py", self.services["runner"]["healthcheck"]["test"])

    def test_runner_dsn_reaches_the_stack_postgres(self):
        # tests/integration/test_langgraph_facts.py skips without EOA_PG_DSN.
        env = self.services["runner"]["environment"]
        self.assertEqual(
            env["EOA_PG_DSN"],
            f"postgresql://{env['PGUSER']}@postgres:{env['PGPORT']}/{env['PGDATABASE']}",
        )
        self.assertEqual(env["PGHOST"], "postgres")

    # The tool services of ticket 2.1 and their ports (ADR 0005, eoa.services.contract).
    TOOL_SERVICES: ClassVar[dict[str, int]] = {"payments": 8001, "email": 8002}

    def each_tool_service(self):
        for name, port in self.TOOL_SERVICES.items():
            with self.subTest(service=name):
                self.assertIn(name, self.services)
                yield name, port, self.services[name]

    def test_each_tool_service_runs_the_service_role(self):
        for name, _, service in self.each_tool_service():
            self.assertEqual(service["command"], ["service", name])

    def test_each_tool_service_listens_on_its_frozen_port_on_the_stack_network(self):
        for _, port, service in self.each_tool_service():
            env = service["environment"]
            self.assertEqual(env["EOA_SERVICE_HOST"], "0.0.0.0")
            self.assertEqual(env["EOA_SERVICE_PORT"], str(port))
            self.assertNotIn("ports", service)

    def test_each_tool_service_keeps_its_ledger_in_the_stack_postgres(self):
        runner_dsn = self.services["runner"]["environment"]["EOA_PG_DSN"]
        for _, _, service in self.each_tool_service():
            self.assertEqual(service["environment"]["EOA_PG_DSN"], runner_dsn)
            self.assertEqual(service["depends_on"]["postgres"]["condition"], "service_healthy")

    def test_each_tool_service_health_is_its_health_command(self):
        for name, _, service in self.each_tool_service():
            self.assertEqual(
                service["healthcheck"]["test"],
                ["CMD", "python", "-m", f"eoa.services.{name}", "health"],
            )

    # The agent host of ticket 2.3 (eoa.runtime.agent_host) and the runner that sends it runs.
    AGENT_HOST_PORT = 8003

    def test_the_agent_host_runs_the_agent_host_role(self):
        self.assertIn("agent-host", self.services)
        self.assertEqual(self.services["agent-host"]["command"], ["agent-host"])

    def test_the_agent_host_listens_on_its_port_on_the_stack_network(self):
        service = self.services["agent-host"]
        env = service["environment"]
        self.assertEqual(env["EOA_AGENT_HOST_HOST"], "0.0.0.0")
        self.assertEqual(env["EOA_AGENT_HOST_PORT"], str(self.AGENT_HOST_PORT))
        self.assertNotIn("ports", service)

    def test_the_agent_host_reaches_the_stack_postgres_and_both_services(self):
        service = self.services["agent-host"]
        env = service["environment"]
        self.assertEqual(env["EOA_PG_DSN"], self.services["runner"]["environment"]["EOA_PG_DSN"])
        # contract.service_url: under Compose each service is http://<service>:<port>.
        self.assertEqual(env["EOA_LAUNCHER"], "compose")
        for name in ("postgres", "payments", "email"):
            with self.subTest(dependency=name):
                self.assertEqual(service["depends_on"][name]["condition"], "service_healthy")

    def test_the_agent_host_health_is_its_health_command(self):
        # Healthy only when it answers and reaches both tool services.
        self.assertEqual(
            self.services["agent-host"]["healthcheck"]["test"],
            ["CMD", "python", "-m", "eoa.runtime.agent_host", "health"],
        )

    def test_the_agent_host_has_room_for_its_concurrent_workers(self):
        # Up to 4 runs at once (eoa.runtime.agent_host.MAX_RUNS), each worker a Python process.
        limits = self.services["agent-host"]["deploy"]["resources"]["limits"]
        memory = str(limits["memory"])
        mib = int(memory[:-1]) * (1024 if memory.endswith("g") else 1)
        self.assertGreaterEqual(mib, 1024)

    # The stop of the agent host (ticket #137): two bounded waits and what is left for the rest.
    # These tests run on the host, without the package: each constant is read from the one
    # line of its module that assigns it.
    RUNTIME = ROOT / "src" / "eoa" / "runtime"

    def seconds_of(self, module, name):
        text = (self.RUNTIME / f"{module}.py").read_text(encoding="utf-8")
        found = re.findall(rf"^{name} = (\d+(?:\.\d+)?)$", text, re.M)
        self.assertEqual(len(found), 1, f"{name} in {module}.py: {found}")
        return float(found[0])

    def test_the_agent_host_is_given_the_time_its_stop_takes_and_no_other(self):
        # Compose sends SIGTERM, then SIGKILL after stop_grace_period: the same time as the
        # all-in-one launcher gives (launch.STOP_TIMEOUT_S), which the two waits of the stop
        # and the rest left to it add up to. Equalities, so that none of them changes alone.
        service = self.services["agent-host"]
        self.assertIn("stop_grace_period", service)
        grace = re.fullmatch(r"(\d+)s", str(service["stop_grace_period"]))
        self.assertIsNotNone(grace, service["stop_grace_period"])
        seconds = float(grace.group(1))
        self.assertEqual(seconds, self.seconds_of("launch", "STOP_TIMEOUT_S"))
        self.assertEqual(
            seconds,
            self.seconds_of("supervisor", "STOP_WAIT_S")
            + self.seconds_of("agent_host", "LATE_START_WAIT_S")
            + self.seconds_of("agent_host", "STOP_REST_S"),
        )

    def test_the_grace_period_is_stated_on_the_agent_host_not_inherited(self):
        # The anchor every service merges does not set it: the agent host's value is its own,
        # and the other services keep Compose's default.
        self.assertNotIn("stop_grace_period", self.compose["x-hardening"])
        for name, service in self.services.items():
            if name != "agent-host":
                with self.subTest(service=name):
                    self.assertNotIn("stop_grace_period", service)

    def test_runner_waits_for_a_healthy_agent_host_and_reaches_it_as_compose(self):
        runner = self.services["runner"]
        self.assertEqual(runner["depends_on"]["agent-host"]["condition"], "service_healthy")
        # eoa.runtime.client.agent_host_url: http://agent-host:8003 under Compose.
        self.assertEqual(runner["environment"]["EOA_LAUNCHER"], "compose")

    # The harness of ticket 3.2 runs in the runner (`make matrix`, `make cell`): it records the
    # commit of the image in each run's versions.json and refuses to run without it.
    def test_the_runner_is_given_the_commit_the_makefile_sets(self):
        env = self.services["runner"]["environment"]
        # Empty when unset, so the stack still starts for `make it`; the harness then refuses.
        self.assertEqual(env["EOA_GIT_SHA"], "${EOA_GIT_SHA:-}")

    def test_the_runner_is_given_the_image_id_the_makefile_reads(self):
        # The story of ticket 3.2: every result is tied to an image digest. The runner alone
        # gets it: the harness runs there and nowhere else.
        env = self.services["runner"]["environment"]
        self.assertEqual(env["EOA_IMAGE_ID"], "${EOA_IMAGE_ID:-}")
        for name, service in self.services.items():
            if name != "runner":
                with self.subTest(service=name):
                    self.assertNotIn("EOA_IMAGE_ID", service.get("environment", {}))

    def test_the_runner_has_room_for_a_shards_run_directories(self):
        # Its /tmp is its only writable path: a shard's run directories stay there until
        # `make matrix` copies them out. A run directory is six small files.
        mounts = self.services["runner"]["tmpfs"]
        self.assertEqual(len(mounts), 1)
        size = re.search(r"size=(\d+)m", mounts[0])
        self.assertIsNotNone(size, mounts[0])
        self.assertGreaterEqual(int(size.group(1)), 128)

    def test_postgres_keeps_its_data_on_tmpfs_with_fsync_on(self):
        postgres = self.services["postgres"]
        self.assertEqual(postgres["command"][0], "postgres")
        self.assertTrue(postgres["environment"]["PGDATA"].startswith("/tmp/"))
        self.assertNotIn("fsync=off", " ".join(postgres["command"]))


if __name__ == "__main__":
    unittest.main()
