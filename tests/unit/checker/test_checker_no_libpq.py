"""The checker loads without libpq, and reads W1's expected effects from W1 (ticket 3.1, AC8).

The native CI runners have no libpq, so `import psycopg` fails there (docs/testing.md). The
checker is pure logic (plan Section 4.1, rule 3): no module of `eoa.checker` imports psycopg,
neither itself, at any level, nor through a module it imports, so its tests run on all three
runner classes.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

from eoa.checker.verdict import WORKLOADS
from eoa.workloads import w1

SRC = Path(__file__).resolve().parents[3] / "src"
PACKAGE = SRC / "eoa" / "checker"

# Fails the import of psycopg, as on a host without libpq, imports every module, then reports
# any psycopg module that was loaded all the same.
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
loaded = sorted(name for name in sys.modules if name.split(".")[0].startswith("psycopg"))
print("loaded", len(sys.argv) - 1, "psycopg", loaded)
"""


def checker_modules() -> list[str]:
    """Every module of the package, `__main__` included, by its dotted name."""
    names = []
    for path in sorted(PACKAGE.rglob("*.py")):
        parts = path.relative_to(SRC).with_suffix("").parts
        names.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return names


def psycopg_imports(source: str) -> list[int]:
    """The lines of `source` that import psycopg, at any level, inside a function included."""
    found: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        if any(name.split(".")[0].startswith("psycopg") for name in names):
            found.append(node.lineno)
    return sorted(found)


def test_the_import_scan_sees_imports_at_every_level() -> None:
    source = (
        "import psycopg\nfrom psycopg import sql\nimport json\n"
        "def judge():\n    import psycopg_pool\n    from psycopg.rows import dict_row\n"
    )
    assert psycopg_imports(source) == [1, 2, 5, 6]


def test_the_checker_has_its_modules() -> None:
    assert checker_modules() == [
        "eoa.checker",
        "eoa.checker.__main__",
        "eoa.checker.aggregate",
        "eoa.checker.compare",
        "eoa.checker.files",
        "eoa.checker.frozen",
        "eoa.checker.stats",
        "eoa.checker.verdict",
    ]


def test_no_checker_module_imports_psycopg() -> None:
    offenders = {
        str(path.relative_to(PACKAGE)): lines
        for path in sorted(PACKAGE.rglob("*.py"))
        if (lines := psycopg_imports(path.read_text(encoding="utf-8")))
    }
    assert offenders == {}


def test_every_checker_module_loads_without_psycopg_and_loads_none() -> None:
    modules = checker_modules()
    result = subprocess.run(
        [sys.executable, "-c", PROBE, *modules],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={"PYTHONPATH": str(SRC), "PATH": ""},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"loaded {len(modules)} psycopg []"


def test_w1s_expected_effects_are_w1s_own_not_a_copy() -> None:
    assert WORKLOADS["w1"].expected is w1.EXPECTED_EFFECTS
    assert set(WORKLOADS["w1"].state_ids) == set(w1.EXPECTED_EFFECTS)
