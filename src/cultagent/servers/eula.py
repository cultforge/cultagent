"""EULA helpers for Minecraft Java servers.

CultAgent never accepts Mojang's EULA on its own: a person accepts it through the
explicit ``server.eula.accept`` action (panel, CLI or cloud), which records who and when.
"""

from __future__ import annotations

from pathlib import Path

EULA_FILE = "eula.txt"
# The link Mojang's own eula.txt points at.
EULA_URL = "https://aka.ms/MinecraftEULA"


class EulaRequired(PermissionError):
    """Start refused: the server's eula.txt is not ``eula=true``."""

    def __init__(self, server_id: str) -> None:
        self.server_id = server_id
        super().__init__(
            f"Minecraft EULA not accepted for {server_id}. Read {EULA_URL}, then accept it "
            f"(panel: Accept on the server page; CLI: `cf-agent eula-accept {server_id}`)"
        )


def eula_path(server_dir: Path) -> Path:
    return server_dir / EULA_FILE


def is_eula_accepted(server_dir: Path) -> bool:
    path = eula_path(server_dir)
    if not path.is_file():
        return False
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        cleaned = line.strip().lower().replace(" ", "")
        if cleaned.startswith("#"):
            continue
        if cleaned == "eula=true":
            return True
    return False


def write_eula(server_dir: Path, *, accepted: bool) -> Path:
    path = eula_path(server_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    value = "true" if accepted else "false"
    path.write_text(
        "#By changing the setting below to TRUE you are indicating your agreement "
        f"to our EULA ({EULA_URL}).\n"
        f"eula={value}\n",
        encoding="utf-8",
    )
    return path
