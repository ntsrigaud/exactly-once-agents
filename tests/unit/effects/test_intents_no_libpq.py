"""The guard of `src/eoa` covers the intent log and the decorator (ticket 4.3, AC10).

`tests/unit/test_eoa_no_libpq.py` walks every module under `src/eoa`, so the modules this
ticket adds need no list entry there. This test loads that guard and shows the two new modules
among those it walks, that neither fails its two checks (the scan of the imports and the load
without `psycopg`), and that the intent log's SQL is where the guard allows psycopg: in
`eoa.runtime.postgres`, which the worker and the agent host import only when they reach it.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

GUARD = Path(__file__).resolve().parents[1] / "test_eoa_no_libpq.py"
MODULES = {
    "eoa.effects": Path("eoa") / "effects" / "__init__.py",
    "eoa.effects.intents": Path("eoa") / "effects" / "intents.py",
    "eoa.effects.effectful": Path("eoa") / "effects" / "effectful.py",
}
# The modules of the runtime this ticket wires the decorator and the table through.
WIRED = ("eoa.runtime.worker", "eoa.runtime.agent_host", "eoa.runtime.supervisor")


def load_guard() -> ModuleType:
    """The guard, loaded from its file: pytest may not have imported it yet."""
    spec = importlib.util.spec_from_file_location("eoa_no_libpq_guard_intents", GUARD)
    assert spec is not None and spec.loader is not None, GUARD
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    return guard


def test_ac10_the_guard_walks_the_new_modules_and_none_imports_psycopg_at_load() -> None:
    guard = load_guard()
    walked = guard.modules(guard.SRC, guard.PACKAGE)
    for name, relative in MODULES.items():
        assert walked.get(name) == guard.SRC / relative, sorted(walked)
    # Every module of the package is one the test names: a later one is checked by the guard.
    package = sorted(name for name in walked if name.split(".")[:2] == ["eoa", "effects"])
    assert package == sorted([*MODULES, "eoa.effects.key"])
    offenders = guard.scan_offenders(guard.SRC, guard.PACKAGE, guard.POSTGRES_MODULES)
    failures = guard.load_failures(guard.SRC, guard.PACKAGE)
    for name in (*MODULES, *WIRED):
        assert name not in offenders, offenders[name]
        assert name not in failures, failures[name]


def test_ac10_the_sql_of_the_intent_log_is_in_the_runtimes_postgres_module() -> None:
    guard = load_guard()
    assert "eoa.runtime.postgres" in guard.POSTGRES_MODULES
    source = (guard.SRC / "eoa" / "runtime" / "postgres.py").read_text(encoding="utf-8")
    imports = guard.imports_at_load(source, "eoa.runtime.postgres", False)
    assert "psycopg" in imports and "eoa.effects.intents" in imports
    for needed in ("def ensure_intent_table(", "class PostgresIntents", "def open_intents("):
        assert needed in source, needed
    for name, relative in MODULES.items():
        text = (guard.SRC / relative).read_text(encoding="utf-8")
        loaded = guard.imports_at_load(text, name, relative.name == "__init__.py")
        assert not [target for target in loaded if guard.is_blocked(target)], name
        assert "eoa.runtime.postgres" not in loaded, name
