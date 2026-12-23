"""Every module of `eoa` but the two Postgres modules loads without libpq (ticket 4a.2, #86).

The native CI runners have no libpq, so `import psycopg` fails there (docs/testing.md), and so
does `langgraph.checkpoint.postgres`, which imports it. Only `eoa.services.postgres` and
`eoa.runtime.postgres` may import either when they load. The guards of tickets 2.1 to 3.2 each
cover one package; this one walks `src/eoa` itself, so a module of any package, one added later
included, is checked without a list to keep.

Two checks, since each misses what the other sees:

- the scan reads each module's imports from its source and follows the modules of the package
  it imports, so it names the chain to the import, sees an import in a branch this host does
  not take, and checks a `__main__` module without running its command. It misses an import
  made by name (`importlib.import_module`) and one made by a third-party package;
- the load imports each module in a fresh interpreter where the blocked names fail to import,
  as on a native runner, so it sees those two. It misses a branch this host does not take, and
  leaves out the `__main__` modules, because importing one runs its command.
"""

from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"
PACKAGE = "eoa"

# The two modules that may import psycopg when they load (docs/testing.md).
POSTGRES_MODULES = frozenset({"eoa.services.postgres", "eoa.runtime.postgres"})

# What a host without libpq cannot import: psycopg, and the packages that import it at load.
BLOCKED = ("psycopg", "psycopg_pool", "langgraph.checkpoint.postgres")

# A package that is not `eoa`, so no installed `eoa` can stand in for it. `later` is the package
# added after the guard was written; `deep` has no `__init__.py`.
FIXTURE = {
    "fx/__init__.py": "",
    "fx/clean.py": "import json\n",
    "fx/lazy.py": "def read():\n    import psycopg\n",
    "fx/typed.py": "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    import psycopg\n",
    "fx/guarded.py": "import sys\n\nif sys.platform == 'no such host':\n    import psycopg\n",
    "fx/dynamic.py": "import importlib\n\nimportlib.import_module('psycopg')\n",
    "fx/store/__init__.py": "",
    "fx/store/postgres.py": "import psycopg\n",
    "fx/later/__init__.py": "",
    "fx/later/direct.py": "from psycopg import sql\n",
    "fx/later/saver.py": "from langgraph.checkpoint import postgres\n",
    "fx/later/relative.py": "from ..store.postgres import psycopg\n",
    "fx/later/deep/through.py": "from fx.later import direct\n",
    "fx/later/__main__.py": "import sys\n\nfrom fx.later.relative import psycopg\n\nsys.exit(3)\n",
}
FIXTURE_ALLOWED = frozenset({"fx.store.postgres"})


def modules(src: Path, package: str) -> dict[str, Path]:
    """Every module under `src/package`, in whatever package, by its dotted name."""
    found: dict[str, Path] = {}
    for path in sorted((src / package).rglob("*.py")):
        parts = path.relative_to(src).with_suffix("").parts
        found[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path
    return found


def scan_offenders(src: Path, package: str, allowed: frozenset[str]) -> dict[str, str]:
    """Each module outside `allowed` that imports a blocked name at load, with the chain to it."""
    return {}


def load_failures(src: Path, package: str) -> dict[str, str]:
    """Each module, `__main__` modules apart, that fails to load where the blocked names do."""
    return {}


def fixture(tmp_path: Path) -> Path:
    for name, source in FIXTURE.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return tmp_path


def test_the_walk_finds_the_modules_of_every_package(tmp_path: Path) -> None:
    assert sorted(modules(fixture(tmp_path), "fx")) == [
        "fx",
        "fx.clean",
        "fx.dynamic",
        "fx.guarded",
        "fx.later",
        "fx.later.__main__",
        "fx.later.deep.through",
        "fx.later.direct",
        "fx.later.relative",
        "fx.later.saver",
        "fx.lazy",
        "fx.store",
        "fx.store.postgres",
        "fx.typed",
    ]


def test_the_scan_names_a_direct_and_a_transitive_import_in_any_package(tmp_path: Path) -> None:
    assert scan_offenders(fixture(tmp_path), "fx", FIXTURE_ALLOWED) == {
        "fx.guarded": "fx.guarded -> psycopg (line 4)",
        "fx.later.__main__": (
            "fx.later.__main__ -> fx.later.relative -> fx.store.postgres -> psycopg (line 1)"
        ),
        "fx.later.deep.through": "fx.later.deep.through -> fx.later.direct -> psycopg (line 1)",
        "fx.later.direct": "fx.later.direct -> psycopg (line 1)",
        "fx.later.relative": "fx.later.relative -> fx.store.postgres -> psycopg (line 1)",
        "fx.later.saver": "fx.later.saver -> langgraph.checkpoint.postgres (line 1)",
    }


def test_the_load_names_a_direct_and_a_transitive_import_in_any_package(tmp_path: Path) -> None:
    failures = load_failures(fixture(tmp_path), "fx")
    assert sorted(failures) == [
        "fx.dynamic",
        "fx.later.deep.through",
        "fx.later.direct",
        "fx.later.relative",
        "fx.later.saver",
        "fx.store.postgres",
    ]
    assert failures["fx.later.deep.through"] == (
        "ImportError: no pq wrapper available: psycopg is blocked"
    )


def test_no_eoa_module_but_the_two_postgres_modules_imports_psycopg_at_load() -> None:
    offenders = scan_offenders(SRC, PACKAGE, POSTGRES_MODULES)
    assert offenders == {}, f"only {sorted(POSTGRES_MODULES)} may import psycopg at load"
    # The scan does see the two: without them in `allowed` it names them, and nothing else.
    assert set(scan_offenders(SRC, PACKAGE, frozenset())) == POSTGRES_MODULES


def test_every_eoa_module_but_the_two_postgres_modules_loads_without_psycopg() -> None:
    failures = load_failures(SRC, PACKAGE)
    offenders = {name: error for name, error in failures.items() if name not in POSTGRES_MODULES}
    assert offenders == {}, f"only {sorted(POSTGRES_MODULES)} may import psycopg at load"
    # The block is live: the two modules that import psycopg at load are refused.
    assert set(failures) == POSTGRES_MODULES
    assert all("is blocked" in error for error in failures.values())
