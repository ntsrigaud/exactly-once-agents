"""The services' unit tier loads without libpq (ticket 2.1, AC6).

The native CI runners have no libpq, so `import psycopg` fails there ("no pq wrapper
available"). Every module the unit tests import, and the service command's own start-up up to
`serve`, must therefore load without psycopg: only `eoa.services.postgres` imports it, when a
service serves or an in-process helper writes the ledger.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "src"

MODULES = (
    "eoa.services",
    "eoa.services.contract",
    "eoa.services.ledger",
    "eoa.services.app",
    "eoa.services.client",
    "eoa.services.server",
    "eoa.services.launch",
    "eoa.services.payments",
    "eoa.services.email",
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


def module_level_psycopg_imports(source: str) -> list[int]:
    """The lines of `source` that import psycopg when the module loads, not inside a function."""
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
            if any(name == "psycopg" or name.startswith("psycopg.") for name in names):
                found.append(node.lineno)
        pending.extend(ast.iter_child_nodes(node))
    return sorted(found)


def test_the_import_scan_sees_module_level_imports_only() -> None:
    source = (
        "import psycopg\nfrom psycopg import sql\nif True:\n    import psycopg.rows\n"
        "def serve():\n    import psycopg\nclass A:\n    from psycopg import pq\n"
    )
    assert module_level_psycopg_imports(source) == [1, 2, 4, 8]


def test_only_the_postgres_module_imports_psycopg_at_load() -> None:
    package = SRC / "eoa" / "services"
    offenders = {
        str(path.relative_to(package)): lines
        for path in sorted(package.rglob("*.py"))
        if path.name != "postgres.py"
        if (lines := module_level_psycopg_imports(path.read_text(encoding="utf-8")))
    }
    assert offenders == {}
    assert module_level_psycopg_imports((package / "postgres.py").read_text(encoding="utf-8"))


def test_every_service_module_loads_without_psycopg() -> None:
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
