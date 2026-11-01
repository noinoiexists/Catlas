"""A8: one temp COG_HOME per session, created by the same code as `cog init`.

The whole suite must pass with COG_LLM_BASE_URL unset. No network, ever.
"""

from __future__ import annotations

import os

import pytest

from cog.store import init_home


@pytest.fixture(scope="session", autouse=True)
def cog_home(tmp_path_factory):
    home = tmp_path_factory.mktemp("coghome")
    previous = os.environ.get("COG_HOME")
    os.environ["COG_HOME"] = str(home)
    init_home(home)
    yield home
    if previous is None:
        os.environ.pop("COG_HOME", None)
    else:
        os.environ["COG_HOME"] = previous


@pytest.fixture()
def fresh_home(tmp_path):
    """An initialized, isolated data home for tests that write records."""
    home = tmp_path / "home"
    init_home(home)
    return home
