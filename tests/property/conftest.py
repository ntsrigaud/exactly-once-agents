"""Hypothesis settings of the property suite (ticket 4.1).

The suite runs in the `unit` role: natively in CI and inside the image, where `/app` is
read-only (`docker/entrypoint.sh`). So the examples are derived from each test, the same in
every run and on every runner, and no example database is written beside the tests; a test has
no deadline, since a runner under load would fail one that the code passes.
"""

from __future__ import annotations

from hypothesis import settings

settings.register_profile("eoa", database=None, derandomize=True, deadline=None)
settings.load_profile("eoa")
