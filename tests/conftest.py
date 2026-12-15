"""Shared test setup."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from cultagent import paths


@pytest.fixture(autouse=True, scope="session")
def _temp_log_dir(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """Agents built in tests log to a temp dir, never the real agent's cultagent.log."""
    log_dir = tmp_path_factory.mktemp("logs")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(paths, "default_log_dir", lambda: log_dir)
        yield log_dir
