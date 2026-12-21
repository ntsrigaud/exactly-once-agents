"""Unit checks of docker/versions.py, which writes the image's versions.json (ticket 1.1, AC3).

The built image is checked too: `make image-check` reads /etc/eoa/versions.json in it.
"""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("versions", ROOT / "docker" / "versions.py")
versions = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(versions)

DPKG = (
    "postgresql-17 17.12-1.pgdg13+1\n"
    "postgresql-client-17 17.12-1.pgdg13+1\n"
    "postgresql-common 297.pgdg13+1\n"
    "libpq5 19.0-2.pgdg13+1\n"
)
DISTRIBUTIONS = {
    "langgraph": "1.3.4",
    "langgraph-checkpoint": "4.4.1",
    "langgraph-checkpoint-postgres": "3.3.0",
    "meteorjson": "3.13.0",
    "psycopg": "3.3.10",
    "psycopg-pool": "3.3.0",
}
ENV = {"EOA_BASE_IMAGE": "docker.io/library/python:3.12-slim@sha256:5b5f", "EOA_PG_MAJOR": "17"}


class Versions(unittest.TestCase):
    def collect(self, dpkg=DPKG, env=ENV, distributions=DISTRIBUTIONS):
        return versions.collect(
            dpkg_output=dpkg,
            env=env,
            python_version="3.12.16",
            uv_version="uv 0.14.0",
            debian_version="13.2",
            distributions=distributions,
        )

    def test_records_the_resolved_libpq5(self):
        record = self.collect()
        self.assertEqual(record["debian_packages"]["libpq5"], "19.0-2.pgdg13+1")

    def test_records_the_pinned_server_and_client(self):
        packages = self.collect()["debian_packages"]
        self.assertEqual(packages["postgresql-17"], "17.12-1.pgdg13+1")
        self.assertEqual(packages["postgresql-client-17"], "17.12-1.pgdg13+1")
        self.assertEqual(packages["postgresql-common"], "297.pgdg13+1")

    def test_records_base_python_uv_and_python_packages(self):
        record = self.collect()
        self.assertEqual(record["base_image"], ENV["EOA_BASE_IMAGE"])
        self.assertEqual(record["python"], "3.12.16")
        self.assertEqual(record["uv"], "0.14.0")
        self.assertEqual(record["debian"], "13.2")
        self.assertEqual(record["python_packages"], DISTRIBUTIONS)

    def test_a_missing_debian_package_fails(self):
        dpkg = "\n".join(line for line in DPKG.splitlines() if not line.startswith("libpq5"))
        with self.assertRaisesRegex(versions.VersionsError, "libpq5"):
            self.collect(dpkg=dpkg)

    def test_a_missing_python_package_fails(self):
        distributions = dict(DISTRIBUTIONS)
        del distributions["meteorjson"]
        with self.assertRaisesRegex(versions.VersionsError, "meteorjson"):
            self.collect(distributions=distributions)

    def test_a_missing_environment_value_fails(self):
        with self.assertRaisesRegex(versions.VersionsError, "EOA_PG_MAJOR"):
            self.collect(env={"EOA_BASE_IMAGE": "x"})


if __name__ == "__main__":
    unittest.main()
