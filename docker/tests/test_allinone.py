"""Checks of docker/allinone.sh: the all-in-one launcher of ticket 1.1 (ADR 0009).

The launcher itself runs in the built image (`make image-check`, the GB10 job of
`.github/workflows/eoa-ci.yml`); these checks pin what its roles are given.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLINONE = ROOT / "docker" / "allinone.sh"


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

    def test_the_role_runs_beside_both_tool_services(self):
        self.assertRegex(self.text, self.LAUNCH)
        self.assertNotRegex(self.text, re.compile(r'^(exec )?"\$\{here\}/entrypoint\.sh"', re.M))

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

    def test_the_header_says_how_the_caller_gets_the_image_id(self):
        # The story of ticket 3.2: every result is tied to an image digest, which only the
        # caller can know. The Docker form is what `make matrix` runs; the buildah form binds
        # ticket 3.3 (#75) and is stated as unverified.
        header = self.text.split("set -euo pipefail")[0]
        self.assertIn("docker image inspect --format '{{.Id}}' <image>", header)
        self.assertIn("`sha256:` and 64 hexadecimal digits", header)
        self.assertRegex(header, r"buildah inspect .*--type image --format '\{\{\.FromImageID\}\}'")
        self.assertIn("to be verified by ticket 3.3 on the GB10 runner", header)
        self.assertIn("refuses to run without either", header)
        self.assertIn("image_id", header)

    def test_the_header_names_the_harness_statuses(self):
        header = self.text.split("set -euo pipefail")[0]
        self.assertRegex(header, r"1 when a run is off its cell's expectation or ended run_failed")
        self.assertIn("70 on an error of its own", header)

    def test_the_header_says_which_run_directories_the_caller_collects(self):
        # The rule binds the caller of `allinone matrix` (ticket 3.3, #75), which copies the
        # runs out itself: a run directory without its verdict is no result, and a prefix is
        # used once, as under `make matrix`.
        header = re.sub(r"\s*\n#\s*", " ", self.text.split("set -euo pipefail")[0])
        self.assertIn("collects only the run directories that hold a verdict.json", header)
        self.assertIn(
            "`python -m eoa.checker aggregate` refuses a directory that holds one", header
        )
        self.assertIn("A prefix is used once", header)
        self.assertIn("never over a run directory or an aggregate that is there already", header)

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
