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


@pytest.fixture
def fake_javas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """make(name, version) creates a java file that probes as that version (None = not Java).

    Only the made files are found: JAVA_HOME, PATH and install dirs are not scanned.
    """
    from cultagent.servers import java as java_mod
    from cultagent.servers.java import JavaRuntime

    versions: dict[str, str | None] = {}
    calls: list[str] = []

    def probe(path: str) -> JavaRuntime | None:
        calls.append(path)
        return JavaRuntime(path=path, version=versions.get(str(Path(path).resolve())), vendor="Temurin")

    monkeypatch.setattr(java_mod, "_probe", probe)
    monkeypatch.setattr(java_mod, "_java_candidate_paths", lambda: [p for p in versions if versions[p]])
    monkeypatch.setattr(java_mod, "_probe_cache", {})

    def make(name: str, version: str | None) -> str:
        path = tmp_path / "jdks" / name / "bin" / "java.exe"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        versions[str(path.resolve())] = version
        return str(path)

    make.calls = calls  # type: ignore[attr-defined]
    return make
