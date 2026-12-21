"""SSH fallback transport — append JSON lines to remote ingest file.

Best-effort fallback when MQTT is unavailable. Requires passwordless SSH
(or agent) from the Pi to the server.
"""

from __future__ import annotations

import json
import logging
import subprocess
from collections.abc import Callable
from typing import Any

from smartcampus_ems.config import SshFallbackConfig
from smartcampus_ems.transport.base import Transport

log = logging.getLogger(__name__)


class SshTransport(Transport):
    """Push telemetry as newline-delimited JSON via SSH."""

    def __init__(self, site: str, cfg: SshFallbackConfig) -> None:
        self._site = site
        self._cfg = cfg
        self._connected = cfg.enabled

    def connect(self) -> None:
        if not self._cfg.enabled:
            log.info("SSH fallback disabled")
            return
        self._connected = self._probe()
        if self._connected:
            log.info("SSH fallback ready: %s@%s", self._cfg.user, self._cfg.host)
        else:
            log.warning("SSH fallback probe failed")

    def _probe(self) -> bool:
        if not self._cfg.host or not self._cfg.user:
            return False
        try:
            subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                 f"{self._cfg.user}@{self._cfg.host}", "true"],
                check=True,
                capture_output=True,
                timeout=10,
            )
            return True
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            log.debug("SSH probe: %s", exc)
            return False

    def _append(self, payload: dict[str, Any]) -> bool:
        if not self._connected or not self._cfg.enabled:
            return False
        line = json.dumps(payload, separators=(",", ":"))
        remote = f"{self._cfg.user}@{self._cfg.host}"
        cmd = f"mkdir -p $(dirname {self._cfg.remote_path!r}) && echo {json.dumps(line)} >> {self._cfg.remote_path!r}"
        try:
            subprocess.run(
                ["ssh", "-o", "BatchMode=yes", remote, cmd],
                check=True,
                capture_output=True,
                timeout=15,
            )
            return True
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            log.warning("SSH append failed: %s", exc)
            self._connected = False
            return False

    def publish_telemetry(self, payload: dict[str, Any]) -> bool:
        return self._append(payload)

    def subscribe_commands(self, callback: Callable[[dict[str, Any]], None]) -> None:
        log.info("SSH fallback does not support inbound commands")

    def publish_feedback(self, payload: dict[str, Any]) -> bool:
        return self._append({"_type": "feedback", **payload})

    def disconnect(self) -> None:
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected
