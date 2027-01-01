"""CultStore limits: hand CultForge's signed token limits to servers that run WorldMint.

Admins set the limits on api.cultforge.com. WorldMint keeps its keys and the current grant in
``<world>/serverconfig/worldmint-cultstore.json``; comparing with that file is all the state needed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from cultagent.content.install import read_level_name

logger = logging.getLogger("cultagent.automation.cultstore")

REFRESH_S = 300.0
RETRY_UNSUPPORTED_S = 3600.0
# Both end up in a console command, so nothing but these characters may pass.
GRANT = re.compile(r"WM1\.[A-Za-z0-9_-]{1,3000}\.[A-Za-z0-9_-]{86}")
STORE_KEY = re.compile(r"[A-Za-z0-9+/]{20,120}={0,2}")


def read_link(server_root: Path) -> dict[str, Any] | None:
    """The fields CultForge may see. Never returns the private key."""
    path = server_root / read_level_name(server_root) / "serverconfig" / "worldmint-cultstore.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("publicKey"):
        return None
    return {key: str(data.get(key) or "") for key in ("publicKey", "storeKey", "grant")}


class CultStoreSync:
    def __init__(self, *, app: Any, servers: Any, runtimes: dict[str, Any], clock: Any = time.time) -> None:
        self.app = app
        self.servers = servers
        self.runtimes = runtimes
        self.clock = clock
        self._next = 0.0

    async def tick(self) -> None:
        if self.clock() < self._next:
            return
        self._next = self.clock() + REFRESH_S
        from cultagent.cloud.client import CloudError

        token = self.app.identity_store.load_credentials().token
        if not token:
            return
        for binding in self.app.bindings.primary_bindings():
            cloud_id = str(binding.get("guild_server_id") or "")
            local_id = self.app.bindings.local_id_for_binding(binding) if cloud_id else None
            # WorldMint only opens the store under a server that CultBridge connects to us.
            if not local_id or getattr(self.runtimes.get(local_id), "session", None) is None:
                continue
            try:
                await self._sync(token, cloud_id, local_id)
            except CloudError as exc:
                if exc.status_code in (404, 405, 501):  # API without the CultStore yet
                    self._next = self.clock() + RETRY_UNSUPPORTED_S
                    return
                logger.warning("CultStore limits for %s not updated: %s", local_id, str(exc)[:200])
            except (RuntimeError, KeyError):  # the server stopped meanwhile
                continue

    async def _sync(self, token: str, cloud_id: str, local_id: str) -> None:
        record = await self.servers.get(local_id)
        link = await asyncio.to_thread(read_link, Path(record.path)) if record is not None else None
        if link is None:
            return
        body = await self.app.cloud_client.post_cultstore_grant(
            token,
            {"guild_server_id": cloud_id, "local_server_id": local_id, "public_key": link["publicKey"]},
        )
        data = body.get("data") or {}
        key, grant = str(data.get("store_key") or ""), str(data.get("grant") or "")
        if not STORE_KEY.fullmatch(key) or not GRANT.fullmatch(grant):
            logger.warning("CultStore limits for %s ignored: unexpected answer", local_id)
            return
        if key != link["storeKey"]:
            await self.servers.console_execute(local_id, f"worldmint store key {key}")
        if grant != link["grant"]:
            await self.servers.console_execute(local_id, f"worldmint store grant {grant}")
            logger.info("CultStore limits updated for %s", local_id)
