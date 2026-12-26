"""Print the eoa-app image's versions.json (ticket 1.1, AC3; ADR 0009).

The image build runs this once and keeps the output in /etc/eoa/versions.json, and prints it in
the build log. It records what the pins do not fix: `libpq5`, which PGDG serves at its newest
major and which is not pinned, and `postgresql-common`, next to the pinned server, client,
Python packages, base image and uv. Each run copies it into its own versions.json (plan
Section 4.2). A missing value fails the build instead of being written as empty.
"""

import importlib.metadata
import json
import os
import platform
import subprocess
import sys
from collections.abc import Mapping

PYTHON_PACKAGES = (
    "langgraph",
    "langgraph-checkpoint",
    "langgraph-checkpoint-postgres",
    "meteorjson",
    "psycopg",
    "psycopg-pool",
)


class VersionsError(Exception):
    """A version the record needs could not be read."""


def debian_packages(pg_major: str) -> tuple[str, ...]:
    return (
        f"postgresql-{pg_major}",
        f"postgresql-client-{pg_major}",
        "postgresql-common",
        "libpq5",
    )


def parse_dpkg(output: str) -> dict[str, str]:
    """`dpkg-query -W -f '${Package} ${Version}\\n'` output as {package: version}."""
    found = {}
    for line in output.splitlines():
        if line.strip():
            name, version = line.split(maxsplit=1)
            found[name] = version.strip()
    return found


def collect(
    dpkg_output: str,
    env: Mapping[str, str],
    python_version: str,
    uv_version: str,
    debian_version: str,
    distributions: Mapping[str, str],
) -> dict[str, object]:
    for key in ("EOA_BASE_IMAGE", "EOA_PG_MAJOR"):
        if not env.get(key):
            raise VersionsError(f"{key} is not set in the image environment")
    installed = parse_dpkg(dpkg_output)
    packages = {}
    for name in debian_packages(env["EOA_PG_MAJOR"]):
        if not installed.get(name):
            raise VersionsError(f"Debian package {name} is not installed")
        packages[name] = installed[name]
    python_packages = {}
    for name in PYTHON_PACKAGES:
        if not distributions.get(name):
            raise VersionsError(f"Python package {name} is not installed")
        python_packages[name] = distributions[name]
    return {
        "base_image": env["EOA_BASE_IMAGE"],
        "debian": debian_version,
        "python": python_version,
        "uv": uv_version.split()[1],
        "debian_packages": packages,
        "python_packages": python_packages,
    }


def installed_distributions() -> dict[str, str]:
    found = {}
    for name in PYTHON_PACKAGES:
        try:
            found[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
    return found


def main() -> int:
    pg_major = os.environ.get("EOA_PG_MAJOR", "")
    dpkg = subprocess.run(
        ["dpkg-query", "-W", "-f", "${Package} ${Version}\n", *debian_packages(pg_major)],
        capture_output=True,
        text=True,
        check=True,
    )
    uv = subprocess.run(["uv", "--version"], capture_output=True, text=True, check=True)
    with open("/etc/debian_version", encoding="utf-8") as handle:
        debian_version = handle.read().strip()
    try:
        record = collect(
            dpkg_output=dpkg.stdout,
            env=os.environ,
            python_version=platform.python_version(),
            uv_version=uv.stdout,
            debian_version=debian_version,
            distributions=installed_distributions(),
        )
    except VersionsError as error:
        print(f"versions.py: {error}", file=sys.stderr)
        return 1
    print(json.dumps(record, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
