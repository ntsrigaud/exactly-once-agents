"""The guard of `src/eoa` covers the `effects` package and its key module (ticket 4.1, AC6).

`tests/unit/test_eoa_no_libpq.py` walks every module under `src/eoa`, so the new package needs
no list entry there. This test loads that guard and shows `eoa.effects` and `eoa.effects.key`
among the modules it walks, that neither fails its two checks (the scan of the imports and the
load without `psycopg`), and that the key module imports the standard library and nothing else.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

GUARD = Path(__file__).resolve().parents[1] / "test_eoa_no_libpq.py"
MODULES = {
    "eoa.effects": Path("eoa") / "effects" / "__init__.py",
    "eoa.effects.key": Path("eoa") / "effects" / "key.py",
}


def load_guard() -> ModuleType:
    """The guard, loaded from its file: pytest may not have imported it yet."""
    spec = importlib.util.spec_from_file_location("eoa_no_libpq_guard", GUARD)
    assert spec is not None and spec.loader is not None, GUARD
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    return guard


def test_ac6_the_guard_walks_the_effects_modules_and_finds_no_psycopg_import() -> None:
    guard = load_guard()
    walked = guard.modules(guard.SRC, guard.PACKAGE)
    for name, relative in MODULES.items():
        assert walked.get(name) == guard.SRC / relative, sorted(walked)
    offenders = guard.scan_offenders(guard.SRC, guard.PACKAGE, guard.POSTGRES_MODULES)
    failures = guard.load_failures(guard.SRC, guard.PACKAGE)
    for name in MODULES:
        assert name not in offenders, offenders[name]
        assert name not in failures, failures[name]
    print(f"no-libpq guard: walked {len(walked)} modules, among them {sorted(MODULES)}")


def test_ac6_the_key_module_imports_the_standard_library_only() -> None:
    guard = load_guard()
    path = guard.SRC / MODULES["eoa.effects.key"]
    imports = guard.imports_at_load(path.read_text(encoding="utf-8"), "eoa.effects.key", False)
    assert imports, path
    outside = sorted(name for name in imports if name.split(".")[0] not in sys.stdlib_module_names)
    assert outside == [], outside
