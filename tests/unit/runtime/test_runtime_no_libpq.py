"""The runtime's unit tier loads without libpq (ticket 2.3; native tier, ticket 2.4).

The native CI runners have no libpq, so `import psycopg` fails there. Every runtime module but
`eoa.runtime.postgres` must load without it: the worker and the agent host import that module
only when they reach Postgres.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "src"

MODULES = (
    "eoa.runtime",
    "eoa.runtime.crashpoints",
    "eoa.runtime.worker",
    "eoa.runtime.supervisor",
    "eoa.runtime.agent_host",
    "eoa.runtime.client",
    "eoa.runtime.launch",
)

# Fails the import of psycopg, as on a host without libpq, then imports every module.
PROBE = """
import sys
class NoLibpq:
    def find_spec(self, name, path=None, target=None):
        if name == "psycopg" or name.startswith("psycopg."):
            raise ImportError("no pq wrapper available")
        return None
sys.meta_path.insert(0, NoLibpq())
import importlib
for name in sys.argv[1:]:
    importlib.import_module(name)
print("loaded", len(sys.argv) - 1)
"""


def psycopg_imports_at_load(source: str) -> list[int]:
    """The lines of `source` that import psycopg or the Postgres checkpointer at load time."""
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
                name.split(".")[0] == "psycopg"
                or name.startswith("langgraph.checkpoint.postgres")
                or name == "eoa.runtime.postgres"
                for name in names
            ):
                found.append(node.lineno)
        pending.extend(ast.iter_child_nodes(node))
    return sorted(found)


def test_the_scan_sees_load_time_imports_only() -> None:
    source = (
        "import psycopg\nfrom langgraph.checkpoint.postgres import PostgresSaver\n"
        "from eoa.runtime.postgres import open_saver\n"
        "def main():\n    import psycopg\n"
    )
    assert psycopg_imports_at_load(source) == [1, 2, 3]


def test_only_the_postgres_module_imports_psycopg_at_load() -> None:
    package = SRC / "eoa" / "runtime"
    offenders = {
        path.name: lines
        for path in sorted(package.glob("*.py"))
        if path.name != "postgres.py"
        if (lines := psycopg_imports_at_load(path.read_text(encoding="utf-8")))
    }
    assert offenders == {}


def test_every_runtime_module_loads_without_psycopg() -> None:
    result = subprocess.run(
        [sys.executable, "-c", PROBE, *MODULES],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={"PYTHONPATH": str(SRC), "PATH": ""},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"loaded {len(MODULES)}"
