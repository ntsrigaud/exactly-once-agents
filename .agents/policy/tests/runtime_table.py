"""The runtimes a project lists and the files each owns, for the hook-file tests (#745).

Not a test module (no `test_` prefix): discovery imports it only through the tests using it.

`.agents/config.json → runtimes` lists the runtimes the project uses; absent, it uses every
runtime. The runtime-to-files table is `RUNTIME_TABLE` in `scripts/install.sh`, one row per
file: the runtime, its kind (`template`, installed with the template files whatever the list
says; `project`, written once only for a listed runtime), and the path. A test of a runtime's
files skips, naming the reason, only when a valid `runtimes` leaves that runtime out: a listed
runtime whose file is missing still fails, and an invalid value skips nothing.
"""
import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTALLER = REPO_ROOT / "scripts" / "install.sh"
CONFIG = REPO_ROOT / ".agents" / "config.json"
TABLE = re.compile(r"^RUNTIME_TABLE=\"\$\(cat << 'TABLE'\n(.*?)^TABLE$", re.M | re.S)


def rows(text=None):
    """Each (runtime, kind, path) row of the installer's table, in order."""
    if text is None:
        text = INSTALLER.read_text(encoding="utf-8")
    match = TABLE.search(text)
    if match is None:
        raise ValueError(f"no RUNTIME_TABLE in {INSTALLER}")
    return [tuple(line.split()) for line in match.group(1).splitlines() if line.strip()]


def names():
    """Each runtime of the table once, in table order."""
    return list(dict.fromkeys(runtime for runtime, _, _ in rows()))


def files(runtime, kind):
    """The paths of one runtime's files of one kind, in table order."""
    return [path for name, row_kind, path in rows() if name == runtime and row_kind == kind]


def problem(config):
    """Why the config's `runtimes` is invalid, naming the valid runtimes; None when valid or
    absent. The installer refuses the same values."""
    if "runtimes" not in config:
        return None
    value, valid = config["runtimes"], names()
    if (not isinstance(value, list) or not value
            or not all(isinstance(name, str) and name in valid for name in value)):
        return (f"runtimes in .agents/config.json must be a non-empty list of runtime names "
                f"({', '.join(valid)}), not {json.dumps(value)}")
    return None


def project_config():
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def listed(config=None):
    """The runtimes the config lists: every runtime when the key is absent or invalid."""
    if config is None:
        config = project_config()
    if "runtimes" not in config or problem(config) is not None:
        return names()
    return list(config["runtimes"])


def skip_unless_listed(runtime, config=None):
    """Skips a test or test class, with the reason, for a runtime the config leaves out."""
    return unittest.skipUnless(runtime in listed(config),
                               f"{runtime} is not listed in .agents/config.json → runtimes")
