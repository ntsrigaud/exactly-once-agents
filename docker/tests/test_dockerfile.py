"""Static checks of docker/Dockerfile: the pins of ticket 1.1, AC1 (ADR 0009).

Run on any host with `make docker-test`; the image build itself is checked by
`make image` here and by the buildah job of `.github/workflows/eoa-ci.yml`.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "docker" / "Dockerfile"

PYTHON_DIGEST = "sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
UV_DIGEST = "sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f"
PG_VERSION = "17.12-1.pgdg13+1"
PGDG_KEY_SHA256 = "0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76"
PGDG_KEY_FINGERPRINT = "B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8"


def instructions(text):
    """The Dockerfile's instructions, one string each, continuation lines joined."""
    joined = re.sub(r"\\\n", " ", text)
    lines = [line.strip() for line in joined.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


class DockerfilePins(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = DOCKERFILE.read_text(encoding="utf-8")
        cls.instructions = instructions(cls.text)
        cls.args = dict(
            re.match(r"ARG (\w+)=(\S+)", line).groups()
            for line in cls.instructions
            if re.match(r"ARG \w+=", line)
        )

    def test_python_base_is_pinned_by_index_digest(self):
        self.assertEqual(
            self.args["PYTHON_IMAGE"],
            f"docker.io/library/python:3.12-slim@{PYTHON_DIGEST}",
        )
        froms = [line for line in self.instructions if line.startswith("FROM ")]
        self.assertTrue(froms, "no FROM instruction")
        for line in froms:
            image = line.split()[1]
            self.assertIn(image, ("${PYTHON_IMAGE}", "${UV_IMAGE}", "base"), line)

    def test_uv_is_copied_from_its_image_by_digest(self):
        self.assertEqual(self.args["UV_IMAGE"], f"ghcr.io/astral-sh/uv@{UV_DIGEST}")
        self.assertIn("FROM ${UV_IMAGE} AS uv", self.instructions)
        copies = [line for line in self.instructions if line.startswith("COPY --from=uv ")]
        self.assertTrue(copies, "uv is not copied from the uv stage")
        for line in copies:
            self.assertIn("/uv", line)

    def test_postgres_packages_are_pinned_from_pgdg_trixie(self):
        self.assertEqual(self.args["PG_MAJOR"], "17")
        self.assertEqual(self.args["PG_VERSION"], PG_VERSION)
        self.assertIn("trixie-pgdg", self.text)
        self.assertIn("https://apt.postgresql.org/pub/repos/apt", self.text)
        self.assertIn('"postgresql-${PG_MAJOR}=${PG_VERSION}"', self.text)
        self.assertIn('"postgresql-client-${PG_MAJOR}=${PG_VERSION}"', self.text)

    def test_pgdg_key_is_verified(self):
        adds = [line for line in self.instructions if line.startswith("ADD ")]
        self.assertEqual(len(adds), 1, adds)
        self.assertIn(f"--checksum=sha256:{PGDG_KEY_SHA256}", adds[0])
        self.assertIn("https://www.postgresql.org/media/keys/ACCC4CF8.asc", adds[0])
        self.assertIn(PGDG_KEY_FINGERPRINT, self.text)

    def test_default_cluster_is_disabled(self):
        self.assertIn("create_main_cluster = false", self.text)

    def test_python_dependencies_come_from_the_lock(self):
        syncs = [line for line in self.instructions if "uv sync" in line]
        self.assertTrue(syncs, "no uv sync")
        for line in syncs:
            self.assertIn("--frozen", line)

    def test_no_syntax_directive_pulls_an_unpinned_frontend(self):
        self.assertNotRegex(self.text, r"(?im)^#\s*syntax\s*=")

    def test_image_runs_as_uid_10001(self):
        users = [line for line in self.instructions if line.startswith("USER ")]
        self.assertEqual(users[-1:], ["USER 10001:10001"])


if __name__ == "__main__":
    unittest.main()
