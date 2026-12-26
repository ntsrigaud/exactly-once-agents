"""How the entrypoint's `postgres` role authenticates (ticket 5.3, #167, AC7; ADR 0012, Section 7).

With `EOA_PG_PASSWORD` set and not empty the role creates the cluster with SCRAM and that
password; without it, or with an empty one, it does exactly what it did before. `initdb` and
`postgres` are stubs that note how they were called, so nothing is started here. The real role,
with the real programs and a client with and without the password, is
`tests/integration/test_app_accounts.py`.
"""

from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
ENTRYPOINT = ROOT / "docker" / "entrypoint.sh"
PASSWORD = "the stack's password $HOME \\n 7Q"

# Notes its arguments, keeps a copy of the password file with its mode, and makes the cluster
# directory the role goes on with.
INITDB = """#!/bin/sh
printf 'initdb %s\\n' "$*" >> "$STUB_DIR/calls"
for argument in "$@"; do
  case "$argument" in
    --pgdata=*) pgdata="${argument#--pgdata=}" ;;
    --pwfile=*) printf '%s' "${argument#--pwfile=}" > "$STUB_DIR/pwfile.path"
                cp -p "${argument#--pwfile=}" "$STUB_DIR/pwfile" ;;
  esac
done
[ -z "${STUB_FAIL:-}" ] || exit 1
mkdir -p "$pgdata"
echo 17 > "$pgdata/PG_VERSION"
echo '# from initdb' > "$pgdata/pg_hba.conf"
"""
POSTGRES = """#!/bin/sh
printf 'postgres %s\\n' "$*" >> "$STUB_DIR/calls"
"""


@dataclass
class Role:
    """The `postgres` role on the stubs, in a directory of its own."""

    root: Path

    @property
    def pgdata(self) -> Path:
        return self.root / "pgdata"

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        inherited = {key: value for key, value in os.environ.items() if key != "EOA_PG_PASSWORD"}
        return subprocess.run(
            ["bash", str(ENTRYPOINT), "postgres", *args],
            capture_output=True,
            text=True,
            check=False,
            env={
                **inherited,
                "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
                "STUB_DIR": str(self.root),
                "TMPDIR": str(self.root / "tmp"),
                "PGDATA": str(self.pgdata),
                "EOA_PG_SOCKET_DIR": "/tmp",
                **env,
            },
        )

    def calls(self) -> list[str]:
        return (self.root / "calls").read_text(encoding="utf-8").splitlines()

    def rules(self) -> str:
        return (self.pgdata / "pg_hba.conf").read_text(encoding="utf-8")

    def initdb(self, auth: str) -> str:
        return (
            f"initdb --pgdata={self.pgdata} --username=postgres --auth-local={auth}"
            f" --auth-host={auth} --encoding=UTF8 --locale=C.UTF-8"
        )

    def served(self) -> str:
        return f"postgres -D {self.pgdata} -c listen_addresses=* -c unix_socket_directories=/tmp"


@pytest.fixture
def role(tmp_path: Path) -> Role:
    (tmp_path / "bin").mkdir()
    (tmp_path / "tmp").mkdir()
    for name, text in (("initdb", INITDB), ("postgres", POSTGRES)):
        program = tmp_path / "bin" / name
        program.write_text(text, encoding="utf-8")
        program.chmod(0o755)
    return Role(tmp_path)


@pytest.mark.parametrize("env", [{}, {"EOA_PG_PASSWORD": ""}])
def test_without_a_password_the_role_does_exactly_what_it_did(
    role: Role, env: dict[str, str]
) -> None:
    result = role.run(**env)
    assert result.returncode == 0, result.stderr
    assert role.calls() == [role.initdb("trust"), role.served()]
    assert role.rules() == "# from initdb\nhost all all samenet trust\n"
    assert not (role.root / "pwfile").exists()


def test_with_a_password_the_cluster_is_created_with_scram_and_trusts_nothing(role: Role) -> None:
    result = role.run(EOA_PG_PASSWORD=PASSWORD)
    assert result.returncode == 0, result.stderr
    pwfile = (role.root / "pwfile.path").read_text(encoding="utf-8")
    created, served = role.calls()
    assert created.replace(f" --pwfile={pwfile}", "") == role.initdb("scram-sha-256")
    assert served == role.served()
    assert role.rules() == "# from initdb\nhost all all samenet scram-sha-256\n"
    assert "trust" not in created + role.rules()


def test_the_password_goes_through_a_private_file_that_is_removed_and_is_never_printed(
    role: Role,
) -> None:
    result = role.run(EOA_PG_PASSWORD=PASSWORD)
    assert result.returncode == 0, result.stderr
    copy = role.root / "pwfile"
    assert copy.read_text(encoding="utf-8") == f"{PASSWORD}\n"
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600
    assert not Path((role.root / "pwfile.path").read_text(encoding="utf-8")).exists()
    assert list((role.root / "tmp").iterdir()) == []
    assert PASSWORD not in "\n".join(role.calls()) + result.stdout + result.stderr


def test_a_failed_initdb_fails_the_role_and_leaves_no_password_file(role: Role) -> None:
    result = role.run(EOA_PG_PASSWORD=PASSWORD, STUB_FAIL="1")
    assert result.returncode != 0
    assert len(role.calls()) == 1, "Postgres is not started"
    assert list((role.root / "tmp").iterdir()) == []


def test_a_cluster_that_exists_is_served_as_it_is(role: Role) -> None:
    assert role.run(EOA_PG_PASSWORD=PASSWORD).returncode == 0
    rules = role.rules()
    assert role.run("-c", "port=5433", EOA_PG_PASSWORD=PASSWORD).returncode == 0
    assert role.calls()[2:] == [f"{role.served()} -c port=5433"]
    assert role.rules() == rules


@pytest.mark.parametrize("name", ["docker/allinone.sh", "deploy/compose.yaml", "Makefile"])
def test_the_experiment_s_stacks_set_no_password(name: str) -> None:
    path = ROOT / name
    if not path.is_file():
        pytest.skip(f"{name} is not in the image: the native jobs read it from the checkout")
    text = path.read_text(encoding="utf-8")
    if name == "Makefile":
        # The application's own targets make one (#169), between the two lines that mark them.
        before, _, rest = text.partition("# --- The application (ADR 0012)")
        section, _, after = rest.partition("# --- End of the application")
        assert "EOA_PG_PASSWORD" in section and after
        text = before + after
    assert "EOA_PG_PASSWORD" not in text


def test_the_header_describes_the_password_mode() -> None:
    header = ENTRYPOINT.read_text(encoding="utf-8").split("set -euo pipefail")[0]
    described = header.split("#   postgres ")[1].split("#   service ")[0]
    assert "EOA_PG_PASSWORD" in described
    assert "scram-sha-256" in described
