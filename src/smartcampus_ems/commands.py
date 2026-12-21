"""Map inbound MQTT commands to driver control actions."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from smartcampus_ems.drivers.base import Driver
from smartcampus_ems.setpoint_hold import SetpointHolder

log = logging.getLogger(__name__)

HOLD_COMMANDS = frozenset({"battery_charge", "battery_discharge"})


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def handle_command(
    payload: dict[str, Any],
    drivers: dict[str, Driver],
    *,
    setpoint_hold: SetpointHolder | None = None,
) -> dict[str, Any]:
    """Execute a command and return feedback payload."""
    cmd_id = payload.get("id")
    device = payload.get("device")
    command = payload.get("command")
    params = payload.get("params") or {}

    base = {
        "id": cmd_id,
        "ts": utc_now_iso(),
    }

    if not isinstance(cmd_id, int):
        return {**base, "status": "failed", "result": "missing or invalid id"}
    if not device or not command:
        return {**base, "status": "failed", "result": "missing device or command"}

    driver = drivers.get(str(device))
    if driver is None:
        return {**base, "status": "failed", "result": f"unknown device {device!r}"}
    if not driver.supports(str(command)):
        return {
            **base,
            "status": "failed",
            "result": f"device {device!r} does not support {command!r}",
        }

    try:
        result = driver.execute(str(command), dict(params))
        if setpoint_hold is not None:
            device_key = str(device)
            if command == "restore":
                setpoint_hold.deactivate(device_key)
            elif command in HOLD_COMMANDS and params.get("hold", True):
                setpoint_hold.activate(device_key, str(command), dict(params))
        log.info("Command %s on %s: %s", command, device, result)
        return {**base, "status": "done", "result": result}
    except Exception as exc:
        log.exception("Command %s on %s failed", command, device)
        return {**base, "status": "failed", "result": str(exc)}
