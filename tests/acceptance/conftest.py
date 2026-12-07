"""Shared fixtures for the acceptance harness tests (project-hub#155)."""
from __future__ import annotations

import os

import pytest

_HOME_VARS = ("HOME", "USERPROFILE")


@pytest.fixture(autouse=True)
def _restore_process_state():
    """Undo what the harness does to the process: the CLI points HOME/USERPROFILE at a
    throwaway directory and the config/FTS-capability caches at that HOME. Restore both
    after every test so later tests (and other suites in the same pytest run) see the
    original environment."""
    saved = {name: os.environ.get(name) for name in _HOME_VARS}
    yield
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

    import tools.config as config
    import tools.search_index as search_index

    config._config_cache = None
    search_index._capable = None
