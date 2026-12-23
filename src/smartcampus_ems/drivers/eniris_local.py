"""Eniris SmartgridOne *local* driver — read site telemetry from the controller
on the LAN, bypassing the Eniris cloud REST API.

Used on B52 for battery / Autel AC / grid / building demand (the SolarEdge PV
sum is preferred from direct Modbus — see ``docs/B52_solaredge_modbus.md``).
The B52 Pi has **no internet**, so the cloud REST driver
(:mod:`eniris_api`) cannot run there. The controller exposes
``/dataAnalysis/live`` with the same site-level aggregate (and battery SoC,
which the cloud ``rp_one_s`` retention leaves ``null``).

This driver authenticates to the local dashboard with the SmartgridX portal
credentials (same file as the cloud driver) and polls ``/dataAnalysis/live`` each
cycle. The controller proxies the login against the cloud once (it takes ~12 s
the first time); the resulting session cookie is cached to disk so daemon
restarts reuse it without re-logging in, and a redirect to ``/login`` triggers a
transparent re-authentication.

Channel mapping (``eniris: fields:``) maps ``eniris_b52`` channels to the keys of
the ``values`` object returned by ``/dataAnalysis/live``. Sign conventions match
migration ``012_eniris_b52.sql`` and the cloud driver:
  grid +import/−export · battery +charge/−discharge · pv/loads/ev ≥ 0.

Full methodology and verified responses: ``docs/B52_eniris_api.md`` §10.

This is a **read-only** driver: it produces telemetry, it does not command the
controller (MQTT control is separate — see ``EMS/eniris/mqtt_demo_25-03-21/``).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import requests

from smartcampus_ems.buses import Bus
from smartcampus_ems.config import DeviceConfig, ems_root
from smartcampus_ems.drivers.base import Driver, Reading, register
from smartcampus_ems.drivers.eniris_channels import CHANNELS, ROLE_CHANNELS

log = logging.getLogger(__name__)

# The controller proxies the portal login against the Eniris cloud once; allow a
# generous timeout for that first POST (observed ~12–18 s).
_LOGIN_TIMEOUT = 30.0
_QUERY_TIMEOUT = 15.0


@register("eniris_local")
class EnirisLocalDriver(Driver):
    """Reads the SmartgridOne local ``/dataAnalysis/live`` aggregate into the
    ``eniris_b52`` virtual device. LAN-only — no internet required on the Pi."""

    # eniris_b52 channel -> key in the response `values` object.
    DEFAULT_FIELDS = {
        "grid": "grid",
        "pv": "pv",
        "battery": "battery",
        "charger_ac": "ev",
        "building_demand": "loads",
    }

    CHANNELS = CHANNELS
    ROLE_CHANNELS = ROLE_CHANNELS

    make_bus = Bus            # HTTP requests of its own, no Modbus

    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        cfg = device.eniris or {}
        ip = cfg.get("controller_ip") or device.ip
        if not ip or ip == "0.0.0.0":
            raise ValueError(
                f"{device.dkey}: eniris.controller_ip is required for the local driver "
                "(set it to the SmartgridOne LAN address, e.g. 10.0.0.2)"
            )
        self._ip = str(ip)
        self._base = f"http://{self._ip}"
        self._fields: dict[str, str] = dict(cfg.get("fields") or self.DEFAULT_FIELDS)

        creds = cfg.get("credentials_file", "config/eniris.local.yaml")
        self._user, self._pw = self._load_credentials(creds)

        cache = cfg.get("session_cache", "data/eniris_local_session.txt")
        cache_path = Path(cache)
        if not cache_path.is_absolute():
            cache_path = ems_root() / cache_path
        self._cache_path = cache_path

        self._sess = requests.Session()
        self._authed = False
        self._load_cached_session()

    # ------------------------------------------------------------------ creds
    def _load_credentials(self, credentials_file: str | Path) -> tuple[str, str]:
        path = Path(credentials_file)
        if not path.is_absolute():
            path = ems_root() / path
        if not path.is_file():
            raise ValueError(
                f"{self.device.dkey}: Eniris credentials file not found: {path} "
                "(copy config/eniris.local.yaml with username/password; "
                "see docs/B52_eniris_api.md)"
            )
        import yaml  # core EMS dep, rarely needed

        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        user = data.get("username")
        pw = data.get("password")
        if not user or not pw:
            raise ValueError(f"{path} must define 'username' and 'password'")
        return str(user), str(pw)

    # ------------------------------------------------------------- session io
    def _cookie_value(self) -> str | None:
        """Current ``session`` cookie value, if any (any domain)."""
        for c in self._sess.cookies:
            if c.name == "session" and c.value:
                return c.value
        return None

    def _load_cached_session(self) -> None:
        if not self._cache_path.is_file():
            return
        try:
            val = self._cache_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            log.debug("%s: could not read session cache: %s", self.device.dkey, exc)
            return
        if val:
            # Domain = the controller IP so requests sends it on every request.
            self._sess.cookies.set("session", val, domain=self._ip, path="/")
            self._authed = True  # tentative; verified on first read()

    def _save_cached_session(self) -> None:
        val = self._cookie_value()
        if not val:
            return
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            self._cache_path.write_text(val, encoding="utf-8")
        except OSError as exc:
            log.debug("%s: could not persist session: %s", self.device.dkey, exc)

    # --------------------------------------------------------------- login
    def _login(self) -> bool:
        """Authenticate against the local dashboard. Returns True on success.

        The controller validates the portal account against the Eniris cloud
        (reachable from itself even though the Pi is offline), hence the long
        timeout. A successful login responds 302 → /site-selector (NOT /login).
        """
        try:
            self._sess.get(f"{self._base}/login/", timeout=_QUERY_TIMEOUT,
                           allow_redirects=True)
        except requests.RequestException as exc:
            log.warning("%s: GET /login/ failed: %s", self.device.dkey, exc)
            return False
        data = {"uname": self._user, "psw": self._pw, "timezone": "Europe/Brussels"}
        try:
            r = self._sess.post(
                f"{self._base}/login/?next=/dataAnalysis/live",
                data=data, timeout=_LOGIN_TIMEOUT, allow_redirects=False,
            )
        except requests.RequestException as exc:
            log.warning("%s: login POST failed: %s", self.device.dkey, exc)
            return False
        loc = r.headers.get("Location", "") or ""
        if r.is_redirect and "/login" not in loc:
            self._authed = True
            self._save_cached_session()
            log.info("%s: local dashboard login OK (-> %s)", self.device.dkey, loc)
            return True
        log.warning("%s: local login rejected (status=%s loc=%s)",
                    self.device.dkey, r.status_code, loc or "(none)")
        return False

    def _ensure_authed(self) -> bool:
        if self._authed:
            return True
        return self._login()

    # ----------------------------------------------------------------- read
    def read(self) -> list[Reading]:
        payload = self._fetch_live()
        if payload is None:
            return []
        return self._parse(payload)

    def _fetch_live(self) -> dict[str, Any] | None:
        url = f"{self._base}/dataAnalysis/live"
        if not self._ensure_authed():
            return None
        r = self._request(url)
        if r is None:
            return None
        if r.status_code == 200:
            self._authed = True
            return self._json(r)
        # 302 → /login means the session expired: re-login once and retry.
        loc = r.headers.get("Location", "") or ""
        if r.is_redirect and "/login" in loc:
            log.info("%s: session expired, re-authenticating", self.device.dkey)
            self._authed = False
            if self._login():
                r = self._request(url)
                if r is not None and r.status_code == 200:
                    return self._json(r)
        log.warning("%s: /dataAnalysis/live -> %s", self.device.dkey, r.status_code)
        return None

    def _request(self, url: str) -> requests.Response | None:
        try:
            return self._sess.get(url, timeout=_QUERY_TIMEOUT, allow_redirects=False)
        except requests.RequestException as exc:
            log.warning("%s: request error: %s", self.device.dkey, exc)
            return None

    @staticmethod
    def _json(r: requests.Response) -> dict[str, Any] | None:
        try:
            return r.json()
        except ValueError as exc:
            log.warning("eniris_b52: non-JSON /dataAnalysis/live response: %s", exc)
            return None

    def _parse(self, payload: dict[str, Any]) -> list[Reading]:
        values = payload.get("values") or {}
        out: list[Reading] = []
        for channel, key in self._fields.items():
            entry = values.get(key)
            value = entry.get("value") if isinstance(entry, dict) else entry
            out.append((channel, self._num(value), "W"))
        return out

    @staticmethod
    def _num(v: Any) -> float | None:
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
