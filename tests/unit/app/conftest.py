"""Fixtures of the unit tests of `eoa.app`: the application on a memory store (`app_fakes`)."""

from __future__ import annotations

import pytest
from app_fakes import Api


@pytest.fixture
def api() -> Api:
    return Api()
