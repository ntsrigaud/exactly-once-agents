"""The harness's unit tier loads without libpq (ticket 3.2; docs/testing.md).

The native CI runners have no libpq, so `import psycopg` fails there. No module of `eoa.harness`
imports psycopg, the Postgres checkpointer or a module that does when it loads: `stack` imports
them inside the two functions that read Postgres. The matrix file's reader and the `list` and
`show` commands need the standard library alone, so a job can read a matrix before it has the
image or the locked environment.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "src"
PACKAGE = SRC / "eoa" / "harness"

POSTGRES_MODULES = ("eoa.services.postgres", "eoa.runtime.postgres")

# Fails the import of the named packages, as on a host without them, then imports each module.
PROBE = """
import sys
BLOCKED = tuple(sys.argv[1].split(","))
class Absent:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"{name} is not installed here")
        return None
sys.meta_path.insert(0, Absent())
import importlib
for name in sys.argv[2:]:
    importlib.import_module(name)
print("loaded", len(sys.argv) - 2)
"""

# As PROBE, then the harness's command line with the remaining arguments.
COMMAND = """
import sys
BLOCKED = tuple(sys.argv[1].split(","))
class Absent:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"{name} is not installed here")
        return None
sys.meta_path.insert(0, Absent())
from eoa.harness.__main__ import main
sys.exit(main(sys.argv[2:]))
"""

# Every third-party package of the image: none is needed to read a matrix.
THIRD_PARTY = "psycopg,psycopg_pool,langgraph,langchain_core,httpx,fastapi,uvicorn,yaml"


def harness_modules() -> list[str]:
    """Every module of the package, `__main__` included, by its dotted name."""
    names = []
    for path in sorted(PACKAGE.rglob("*.py")):
        parts = path.relative_to(SRC).with_suffix("").parts
        names.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return names


def postgres_imports_at_load(source: str) -> list[int]:
    """The lines of `source` that import psycopg or a Postgres module at load time."""
    found: list[int] = []
    pending: list[ast.AST] = [ast.parse(source)]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            continue
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = (
                [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
            )
            if any(
                name.split(".")[0].startswith("psycopg")
                or name.startswith("langgraph.checkpoint.postgres")
                or name in POSTGRES_MODULES
                for name in names
            ):
                found.append(node.lineno)
        pending.extend(ast.iter_child_nodes(node))
    return sorted(found)


def python(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={"PYTHONPATH": str(SRC), "PATH": ""},
    )


def test_the_scan_sees_load_time_imports_only() -> None:
    source = (
        "import psycopg\nfrom langgraph.checkpoint.postgres import PostgresSaver\n"
        "from eoa.services.postgres import PostgresLedger\nimport json\n"
        "def read():\n    import psycopg\n    from eoa.runtime.postgres import open_saver\n"
    )
    assert postgres_imports_at_load(source) == [1, 2, 3]


def test_the_harness_has_its_modules() -> None:
    assert harness_modules() == [
        "eoa.harness",
        "eoa.harness.__main__",
        "eoa.harness.bench",
        "eoa.harness.matrix",
        "eoa.harness.run",
        "eoa.harness.shard",
        "eoa.harness.stack",
    ]


def test_no_harness_module_imports_postgres_at_load() -> None:
    offenders = {
        path.name: lines
        for path in sorted(PACKAGE.rglob("*.py"))
        if (lines := postgres_imports_at_load(path.read_text(encoding="utf-8")))
    }
    assert offenders == {}


def test_every_harness_module_loads_without_psycopg() -> None:
    modules = harness_modules()
    result = python("-c", PROBE, "psycopg,psycopg_pool", *modules)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"loaded {len(modules)}"


def test_a_matrix_is_read_with_the_standard_library_alone(tmp_path: Path) -> None:
    path = tmp_path / "matrix.yaml"
    path.write_text(
        "matrices:\n  smoke:\n    runs: 3\n    shards: 2\n    cells:\n      - sync/none/T4\n",
        encoding="utf-8",
    )
    shown = python("-c", COMMAND, THIRD_PARTY, "show", "smoke", "--file", str(path))
    assert shown.returncode == 0, shown.stderr
    assert json.loads(shown.stdout)["shards"] == 2
    listed = python(
        "-c", COMMAND, THIRD_PARTY, "list", "smoke", "--file", str(path), "--prefix", "p1"
    )
    assert listed.returncode == 0, listed.stderr
    assert listed.stdout.split() == [f"p1-w1-sync-none-T4-s00{seed}" for seed in range(3)]


def test_the_probe_does_block_what_it_names() -> None:
    result = python("-c", PROBE, "httpx", "eoa.harness.stack")
    assert result.returncode != 0
    assert "httpx is not installed here" in result.stderr
