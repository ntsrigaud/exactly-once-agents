"""Keep a test module's evaluations apart from the project's own rules (#1314).

Not a test module (no `test_` prefix): the test modules that evaluate import it.

`policy.evaluate` without `project` loads `.agents/policy/project_policy.py`, the default path
of `policy.load_project_policy`. The template has no such file; an installed project may, and
its rules then change what a template test expects. `isolate_project_policy()` points that
default at a path that does not exist until the test module ends, so every evaluation of the
module judges the template's rules only: the ones the tests make and the ones an adapter run
in this process makes (the module is imported here first, so the adapter shares it).

A module applies it in its `setUpModule`, which runs however the module's tests are chosen (a
part, the module, one test):

    from policy_isolation import setUpModule  # noqa: E402,F401

or, in a module with a `setUpModule` of its own, `policy_isolation.isolate_project_policy()`
inside it. The default returns when the module ends, so a project's own test modules in the
same run still load the project's rules. Only the default changes: `evaluate(...,
project=<module>)` and `load_project_policy(<path>)` run the real loader on what they are
given. `test_project_isolation.py` names each test file that evaluates without it.

An adapter started as a real process loads its own `policy` and the project file beside it,
out of the default's reach (#1350). A test runs it from `policy_copy()` instead: a copy of the
policy directory without the project file, with the config beside it as in a checkout. A test
that needs a checkout of its own around the copy makes one with `copy_policy(root)`.
"""
import atexit
import inspect
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR.parent) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR.parent))

import policy  # noqa: E402

# No project file is here: a directory the template never creates.
ABSENT = TESTS_DIR / "no-project" / "project_policy.py"

_saved = []


def isolate_project_policy():
    """Make the default project policy resolve to nothing until the running module ends."""
    loader = policy.load_project_policy
    if list(inspect.signature(loader).parameters) != ["path"] or ABSENT.exists():
        raise AssertionError("policy_isolation no longer fits policy.load_project_policy: "
                             f"its one default must be replaceable by {ABSENT}")
    _saved.append(loader.__defaults__)
    loader.__defaults__ = (ABSENT,)
    unittest.addModuleCleanup(restore_project_policy)
    isolate_git_directory()


def restore_project_policy():
    """Give `load_project_policy` the default it had before the last isolation, if any."""
    if _saved:
        policy.load_project_policy.__defaults__ = _saved.pop()


_saved_directories = []


def isolate_git_directory():
    """Point the adapters' integrity check before each command at a clean checkout made here,
    until the running module ends (template ADR 0070, decision 3; #1718).

    hook_io.integrity_denial reads the git directory of the checkout its adapter lies in,
    ADAPTER_DIRECTORY. An adapter run in this process from this checkout would judge that git
    directory's state, not the command: a CI checkout holds `includeIf.*` keys (actions/checkout
    writes its credentials so), which deny every command. hook_io is imported here first, so
    the adapter shares the module and its directory; an adapter started as a real process from
    `policy_copy()` lies outside any checkout and checks none. A copy of the policy directory
    without hook_io.py (a test's partial copy) has no check to point."""
    if not (TESTS_DIR.parent / "hook_io.py").is_file():
        return
    import hook_io
    root = Path(tempfile.mkdtemp(prefix="clean-checkout-")).resolve()
    (root / ".git" / "hooks").mkdir(parents=True)
    _saved_directories.append(hook_io.ADAPTER_DIRECTORY)
    hook_io.ADAPTER_DIRECTORY = root
    unittest.addModuleCleanup(shutil.rmtree, root)
    unittest.addModuleCleanup(restore_git_directory)


def restore_git_directory():
    """Give hook_io the adapter directory it had before the last isolation, if any."""
    import hook_io
    if _saved_directories:
        hook_io.ADAPTER_DIRECTORY = _saved_directories.pop()


def setUpModule():
    isolate_project_policy()


def copy_policy(root):
    """Copy the policy directory's files, but the project file, to `<root>/.agents/policy`, and
    the config beside it to `<root>/.agents/config.json`; return the copied directory. The
    copy holds no symbolic link: a script resolves its own path, which would lead back."""
    source = Path(policy.__file__).resolve().parent
    target = Path(root) / ".agents" / "policy"
    target.mkdir(parents=True)
    for path in source.iterdir():
        if path.is_file() and path.name != policy.PROJECT_POLICY_FILE.name:
            shutil.copy2(path, target / path.name)
    config = source.parent / "config.json"
    if config.is_file():
        shutil.copy2(config, target.parent / "config.json")
    return target


_copies = []


def policy_copy():
    """The policy directory that adapters run as real processes start from: made by
    `copy_policy` once per test process, and removed when the process ends."""
    if not _copies:
        root = Path(tempfile.mkdtemp(prefix="policy-copy-")).resolve()
        atexit.register(shutil.rmtree, root)
        _copies.append(copy_policy(root))
    return _copies[0]
