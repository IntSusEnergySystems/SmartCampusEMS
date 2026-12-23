"""Eniris cloud REST driver — site-level aggregates.

Fallback PV path for B52 (preferred is direct SolarEdge Modbus —
``docs/B52_solaredge_modbus.md``). Still used for battery / Autel AC / grid /
loads when the Pi has internet. Methodology: ``docs/B52_eniris_api.md``.
Read-only (MQTT control is separate — ``EMS/eniris/mqtt_demo_25-03-21/``).
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from smartcampus_ems.buses import Bus
from smartcampus_ems.config import DeviceConfig, ems_root
from smartcampus_ems.drivers.base import Driver, Reading, register
from smartcampus_ems.drivers.eniris_channels import CHANNELS, ROLE_CHANNELS

log = logging.getLogger(__name__)

AUTH_BASE = "https://authentication.eniris.be"
API_BASE = "https://api.eniris.be"
TELEMETRY_QUERY = f"{API_BASE}/v1/telemetry/query"

# Access tokens last 10 min; refresh a little early to avoid edge races.
_ACCESS_SKEW_S = 60.0
# Refresh tokens last 14 days; re-login only when a refresh fails.


class EnirisAuthError(RuntimeError):
    """Raised when login / token refresh fails."""


class EnirisClient:
    """Handles SmartgridX auth (refresh + access tokens) and telemetry queries.

    Credentials are read from a git-ignored YAML file (``credentials_file``)
    containing ``username`` and ``password``. Tokens are cached in memory.
    """

    def __init__(self, credentials_file: str | Path, *, timeout: float = 15.0) -> None:
        self._credentials_file = Path(credentials_file)
        self._timeout = timeout
        self._refresh_token: str | None = None
        self._access_token: str | None = None
        self._access_expires: float = 0.0
        self._session = requests.Session()
        self._user: str | None = None
        self._pw: str | None = None

    def _load_credentials(self) -> tuple[str, str]:
        path = self._credentials_file
        if not path.is_absolute():
            path = ems_root() / path
        if not path.is_file():
            raise EnirisAuthError(
                f"Eniris credentials file not found: {path} "
                "(copy eniris.local.yaml with username/password; see docs/B52_eniris_api.md)"
            )
        import yaml  # local import: PyYAML is a core EMS dep but rarely needed by drivers

        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        user = data.get("username")
        pw = data.get("password")
        if not user or not pw:
            raise EnirisAuthError(f"{path} must define 'username' and 'password'")
        self._user, self._pw = str(user), str(pw)
        return self._user, self._pw

    def _login(self) -> str:
        user, pw = (self._user, self._pw) if self._user else self._load_credentials()
        r = self._session.post(
            f"{AUTH_BASE}/auth/login",
            json={"username": user, "password": pw},
            timeout=self._timeout,
        )
        if r.status_code != 200:
            raise EnirisAuthError(f"/auth/login failed: {r.status_code} {r.text[:200]}")
        self._refresh_token = r.text.strip().strip('"')
        return self._refresh_token

    def _get_access(self) -> str:
        if self._access_token and time.monotonic() < self._access_expires:
            return self._access_token
        if not self._refresh_token:
            self._login()
        assert self._refresh_token is not None
        r = self._session.get(
            f"{AUTH_BASE}/auth/accesstoken",
            headers={"Authorization": f"Bearer {self._refresh_token}"},
            timeout=self._timeout,
        )
        if r.status_code == 401:  # refresh token expired -> re-login once
            log.info("Eniris refresh token rejected; re-logging in")
            self._login()
            r = self._session.get(
                f"{AUTH_BASE}/auth/accesstoken",
                headers={"Authorization": f"Bearer {self._refresh_token}"},
                timeout=self._timeout,
            )
        if r.status_code != 200:
            raise EnirisAuthError(f"/auth/accesstoken failed: {r.status_code} {r.text[:200]}")
        self._access_token = r.text.strip().strip('"')
        self._access_expires = time.monotonic() + 600.0 - _ACCESS_SKEW_S
        return self._access_token

    def query(self, statements: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """POST a batch of telemetry statements; return the parsed response list.

        Refreshes the access token on 401 and retries once. Raises on hard auth
        failures; returns the raw JSON otherwise (callers inspect per-statement
        ``error`` / ``series``).
        """
        access = self._get_access()
        headers = {"Authorization": f"Bearer {access}", "Content-Type": "application/json"}
        r = self._session.post(
            TELEMETRY_QUERY, headers=headers, json=statements, timeout=30.0
        )
        if r.status_code == 401:  # access token expired early -> refresh + retry
            self._access_expires = 0.0
            access = self._get_access()
            headers["Authorization"] = f"Bearer {access}"
            r = self._session.post(
                TELEMETRY_QUERY, headers=headers, json=statements, timeout=30.0
            )
        if r.status_code == 429:
            retry_after = r.headers.get("Retry-After")
            log.warning(
                "Eniris API 429 (rate limited); Retry-After=%s. Skipping this cycle.",
                retry_after,
            )
            return []
        if r.status_code != 200:
            log.warning("Eniris telemetry query failed: %s %s", r.status_code, r.text[:300])
            return []
        return r.json()


# Shared per credentials-file client (several eniris devices may share one login).
_CLIENTS: dict[str, EnirisClient] = {}


def _client_for(credentials_file: str | Path) -> EnirisClient:
    key = str(Path(credentials_file).resolve()) if Path(credentials_file).is_absolute() else str(credentials_file)
    c = _CLIENTS.get(key)
    if c is None:
        c = EnirisClient(credentials_file)
        _CLIENTS[key] = c
    return c


@register("eniris_api")
class EnirisApiDriver(Driver):
    """Reads Eniris site-level telemetry into one virtual device.

    Configured entirely through the device's ``eniris:`` block
    (see its entry in ``EMS/config/devices.<site>.yaml``). One query per ``read()``: the latest
    point of the configured measurement (default ``submeteringMetrics``,
    retention ``rp_one_s``) for the configured site node, mapped to channels via
    ``fields:`` (channel -> Eniris field).
    """

    DEFAULT_FIELDS = {
        "grid": "actualPowerTot_W",
        "pv": "childrenProducedPower_W",
        "battery": "childrenStoragePower_W",
        "charger_ac": "childrenEVPower_W",
        "building_demand": "childrenLoadsPower_W",
    }

    CHANNELS = CHANNELS
    ROLE_CHANNELS = ROLE_CHANNELS

    make_bus = Bus            # HTTP requests of its own, no Modbus

    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        cfg = device.eniris or {}
        self._site_node_id: str = cfg.get("site_node_id", "")
        self._database: str = cfg.get("database", "beauvent")
        self._measurement: str = cfg.get("measurement", "submeteringMetrics")
        self._retention: str = cfg.get("retention_policy", "rp_one_s")
        self._lookback_min: float = float(cfg.get("lookback_min", 5))
        self._fields: dict[str, str] = dict(cfg.get("fields") or self.DEFAULT_FIELDS)
        creds = cfg.get("credentials_file", "config/eniris.local.yaml")
        if not self._site_node_id:
            raise ValueError(
                f"{device.dkey}: eniris.site_node_id is required (see docs/B52_eniris_api.md)"
            )
        self._client = _client_for(creds)

    def read(self) -> list[Reading]:
        if not self._fields:
            return []
        since = (datetime.now(timezone.utc) - timedelta(minutes=self._lookback_min)).isoformat()
        statements = [{
            "select": list(self._fields.values()),
            "from": {
                "database": self._database,
                "measurement": self._measurement,
                "retentionPolicy": self._retention,
            },
            "where": {
                "tags": {"nodeId": self._site_node_id},
                "time": [{"operator": ">=", "value": since}],
            },
            "orderBy": "DESC",
            "limit": 1,
        }]
        try:
            result = self._client.query(statements)
        except EnirisAuthError:
            log.warning("%s: auth failed this cycle", self.device.dkey)
            return []
        except requests.RequestException as exc:
            log.warning("%s: telemetry request error: %s", self.device.dkey, exc)
            return []
        if not result:
            return []
        return self._parse(result[0])

    def _parse(self, statement: dict[str, Any]) -> list[Reading]:
        if statement.get("error"):
            log.warning("%s: query returned error: %s", self.device.dkey, statement["error"])
            return []
        series = statement.get("series") or []
        if not series:
            log.debug("%s: no series for the window", self.device.dkey)
            return []
        cols = series[0].get("columns") or []
        values = series[0].get("values") or []
        if not values or not cols:
            return []
        latest = values[0]  # orderBy DESC -> first row is newest
        col_to_val = {col: latest[i] for i, col in enumerate(cols)}
        out: list[Reading] = []
        for channel, eniris_field in self._fields.items():
            out.append((channel, self._num(col_to_val.get(eniris_field)), "W"))
        return out

    @staticmethod
    def _num(v: Any) -> float | None:
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
