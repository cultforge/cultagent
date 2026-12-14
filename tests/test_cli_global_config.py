"""`cf-agent -c config.yaml <command>` must use that config, not the default one."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from cultagent.cli.main import app


def test_global_config_option_reaches_subcommands(tmp_path: Path, monkeypatch) -> None:
    # setenv records the original state, so the value the CLI sets is undone after the test.
    monkeypatch.setenv("CULTAGENT_CONFIG", "")
    data = tmp_path / "data"
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        f"agent:\n  data_dir: {data.as_posix()}\nlocal:\n  bind_port: 18791\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(app, ["-c", str(cfg), "--capture-json", "status"])
    assert result.exit_code == 0, result.output
    assert "18791" in result.output
    assert "8720" not in result.output
