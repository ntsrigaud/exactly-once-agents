"""Import this in a test module that runs `make`: it takes out of the tests' environment every
setting of the Makefile's table, which `make` refuses when a shell exports it (#246). Without it,
a caller who exports SHARD could not run these tests.
"""

import os
import re
from pathlib import Path

MAKEFILE = Path(__file__).resolve().parents[2] / "Makefile"
for setting in re.findall(r"(?m)^USES_(\w+) :=", MAKEFILE.read_text(encoding="utf-8")):
    os.environ.pop(setting, None)
