"""Bridge endpoint file and per-launch tokens (plan §4.2, §4.9).

The token is written only to a user-only file under the agent data dir (never inside the
server directory, never in environment variables or logs). The server process receives the
*path* of that file via ``CULTBRIDGE_ENDPOINT_FILE``.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import time
from pathlib import Path

from cultagent.automation.bridge.protocol import PROTO_VERSION

TOKEN_PREFIX = "cbt_"
ENV_ENDPOINT_FILE = "CULTBRIDGE_ENDPOINT_FILE"
ENV_SERVER_ID = "CULTBRIDGE_SERVER_ID"


def issue_token() -> str:
    """256-bit random token."""
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def tokens_match(expected: str | None, presented: str | None) -> bool:
    if not expected or not presented:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), presented.encode("utf-8"))


def write_endpoint_file(
    path: Path, *, host: str, port: int, token: str, server_id: str
) -> None:
    """Atomically write the endpoint file with user-only permissions (0600 on POSIX).

    On Windows the file inherits the ACL of the agent data dir, which lives in the user's
    profile; ``chmod`` there only toggles the read-only flag (documented limitation).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "proto": PROTO_VERSION,
        "host": host,
        "port": int(port),
        "token": token,
        "server_id": server_id,
        "issued_at": int(time.time()),
    }
    tmp = path.with_name(path.name + ".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(tmp, flags, 0o600)
    try:
        os.write(fd, json.dumps(payload).encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def remove_endpoint_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
