"""Fixtures of the unit tests of `eoa.app`: the application on a memory store (`app_fakes`), and its
pages as they are read from their files (`app_page`)."""

from __future__ import annotations

import pytest
from app_fakes import Api
from app_page import PAGES, Page


@pytest.fixture
def api() -> Api:
    return Api()


@pytest.fixture(scope="module", params=PAGES)
def page(request: pytest.FixtureRequest) -> Page:
    """Each of the two pages."""
    return Page(request.param)


@pytest.fixture(scope="module")
def shop() -> Page:
    return Page("index.html")


@pytest.fixture(scope="module")
def operations() -> Page:
    return Page("operations.html")
