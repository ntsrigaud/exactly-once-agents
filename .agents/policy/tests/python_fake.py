"""Write a fake executable that runs on the interpreter running the tests (#736).

Not a test module (no `test_` prefix): discovery imports it only through the tests using it.

A fake starting `#!/usr/bin/env python3` runs the first `python3` on PATH, which on macOS can be
a version manager's shim that takes most of a second to start or fails outright (#727).
`write_python_fake` names `sys.executable` instead. Its first line is `#!<sys.executable>` when
that path fits a shebang line, so `script_harness` still recognises the fake as Python and serves
its calls in process; otherwise it is a `/bin/sh` wrapper that execs `sys.executable` on the
program written beside it (`<name>.fake.py`). `test_python_fakes.py` tests it and fails on a
fake that finds Python on PATH.
"""
import shlex
import sys
from pathlib import Path

# Linux kernels before 5.1 read 127 bytes of the shebang line; macOS reads more.
SHEBANG_MAX = 127


def direct_shebang(executable):
    """Whether `#!<executable>` is a shebang line every kernel the tests run on reads whole."""
    return (executable.startswith("/") and len(executable) + 2 <= SHEBANG_MAX
            and not any(character.isspace() for character in executable))


def write_python_fake(path, source):
    """Write the executable fake `path` running the Python `source` on this interpreter.

    `source` is the program without a shebang line. Returns `path` as a `Path`."""
    path = Path(path)
    executable = sys.executable
    if direct_shebang(executable):
        path.write_text(f"#!{executable}\n{source}")
    else:
        program = path.with_name(f"{path.name}.fake.py")
        program.write_text(source)
        # "$0.fake.py": the program beside the wrapper, wherever a fixture copy puts both.
        path.write_text(f'#!/bin/sh\nexec {shlex.quote(executable)} "$0.fake.py" "$@"\n')
    path.chmod(0o755)
    return path
