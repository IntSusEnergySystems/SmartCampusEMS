"""Day-ahead electricity price — the first *external variable* of the EMS.

Why it exists
-------------
A supervisory strategy needs inputs the site cannot measure: market prices,
weather forecasts, occupancy… They all share the same shape — fetched over the
network, refreshed slowly (hourly at most), never allowed to block or break the
control loop. This module is the reference implementation of that pattern, and
the only external variable wired for now (day-ahead prices, for testing).

Design rules (apply to any future signal)
----------------------------------------
* **Never on the control thread.** A background thread refreshes; the loop only
  ever reads an in-memory snapshot.
* **Always degrade.** No network, no token, an HTTP 500 → the last cached value
  is served; if there is none, ``available`` is False and the strategy is
  expected to cope. The EMS never stops because a signal is missing.
* **Cache on disk.** ``data/signals/dayahead.json`` survives a restart (and a
  Pi rebooting at 3 a.m. with the WAN down still knows today's prices).
* **Local naive time.** Slot start times follow the project convention for
  human-facing values (see root README §6b): site-local, naive.

Sources
-------
``energy_charts`` (default) — https://api.energy-charts.info/price?bzn=BE
    Free, no API key, no registration; day-ahead auction prices in EUR/MWh for
    the Belgian bidding zone. Requires outbound HTTPS from the EMS host.
``file`` — read a JSON file someone else keeps up to date (rsync, a cron on the
    server, a USB stick). Use this when the EMS host has no internet access.
    Accepted shapes: the energy-charts payload, or
    ``{"slots": [["2026-08-26T00:00:00", 42.1], …]}``.

Configuration (``config/config.yaml``)::

    signals:
      dayahead:
        enabled: true
        source: energy_charts     # energy_charts | file
        zone: BE
        refresh_s: 3600
        timeout_s: 10
        cache: data/signals/dayahead.json
        file:                     # only for source: file
        publish_device: signals       # optional telemetry device (blank = off)
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from smartcampus_ems.channels import Channel

log = logging.getLogger(__name__)

ENERGY_CHARTS_URL = "https://api.energy-charts.info/price"
DEFAULT_ZONE = "BE"
# Horizon fetched each refresh: yesterday (for context) → the end of tomorrow,
# which is everything the day-ahead auction can possibly know.
FETCH_PAST_H = 24
FETCH_AHEAD_H = 48


def _local_naive(unix_seconds: float) -> datetime:
    """UTC epoch → site-local naive datetime (project time convention)."""
    return datetime.fromtimestamp(float(unix_seconds))


def parse_energy_charts(payload: dict[str, Any]) -> tuple[list[tuple[datetime, float]], str]:
    """energy-charts ``/price`` payload → ``(slots, unit)``."""
    stamps = payload.get("unix_seconds")
    prices = payload.get("price")
    if not isinstance(stamps, list) or not isinstance(prices, list):
        raise ValueError("unexpected payload (missing unix_seconds/price)")
    slots: list[tuple[datetime, float]] = []
    for stamp, price in zip(stamps, prices):
        if price is None:
            continue
        try:
            slots.append((_local_naive(stamp), float(price)))
        except (TypeError, ValueError, OSError):
            continue
    slots.sort(key=lambda item: item[0])
    return slots, str(payload.get("unit") or "EUR/MWh")


def parse_slot_file(payload: Any) -> tuple[list[tuple[datetime, float]], str]:
    """``{"slots": [[iso, price], …]}`` (or an energy-charts payload)."""
    if isinstance(payload, dict) and "unix_seconds" in payload:
        return parse_energy_charts(payload)
    raw = payload.get("slots") if isinstance(payload, dict) else payload
    if not isinstance(raw, list):
        raise ValueError("unexpected payload (expected a 'slots' list)")
    slots: list[tuple[datetime, float]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        try:
            when = datetime.fromisoformat(str(item[0]).replace("Z", "+00:00"))
            if when.tzinfo is not None:
                when = when.astimezone().replace(tzinfo=None)
            slots.append((when, float(item[1])))
        except (TypeError, ValueError):
            continue
    slots.sort(key=lambda item: item[0])
    unit = payload.get("unit") if isinstance(payload, dict) else None
    return slots, str(unit or "EUR/MWh")


def resolution_minutes(slots: list[tuple[datetime, float]]) -> int:
    """Slot length inferred from the series (60 min hourly, 15 quarter-hourly)."""
    if len(slots) < 2:
        return 60
    deltas = [
        int((slots[i + 1][0] - slots[i][0]).total_seconds() // 60)
        for i in range(min(len(slots) - 1, 12))
    ]
    positive = [d for d in deltas if d > 0]
    if not positive:
        return 60
    return min(positive)


class DayAheadService:
    """Background refresher + in-memory snapshot of the day-ahead price series."""

    CHANNELS = {
        "dayahead_eur_mwh": Channel("EUR/MWh", "Prix day-ahead", "price"),
        "dayahead_next_eur_mwh": Channel("EUR/MWh", "Prix créneau suivant", "price"),
        "dayahead_day_min_eur_mwh": Channel("EUR/MWh", "Minimum du jour", "price"),
        "dayahead_day_max_eur_mwh": Channel("EUR/MWh", "Maximum du jour", "price"),
        "dayahead_age_s": Channel("s", "Ancienneté du relevé", "other"),
    }

    def __init__(
        self,
        *,
        enabled: bool = False,
        source: str = "energy_charts",
        zone: str = DEFAULT_ZONE,
        refresh_s: float = 3600.0,
        timeout_s: float = 10.0,
        cache_path: Path | None = None,
        file_path: Path | None = None,
        publish_device: str = "",
    ) -> None:
        self.enabled = bool(enabled)
        self.source = str(source or "energy_charts")
        self.zone = str(zone or DEFAULT_ZONE)
        self.refresh_s = max(60.0, float(refresh_s))
        self.timeout_s = float(timeout_s)
        self.cache_path = Path(cache_path) if cache_path else None
        self.file_path = Path(file_path) if file_path else None
        self.publish_device = str(publish_device or "")
        self._lock = threading.Lock()
        self._slots: list[tuple[datetime, float]] = []
        self._updated_at: datetime | None = None
        self._error = ""
        self._unit = "EUR/MWh"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------- lifecycle

    def start(self) -> None:
        if not self.enabled:
            return
        self._load_cache()
        self._thread = threading.Thread(target=self._loop, name="ems-dayahead", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception:  # never kill the thread
                log.exception("Day-ahead refresh crashed")
            # Re-check a little after the top of the hour (new auction results)
            self._stop.wait(self.refresh_s)

    # ---------------------------------------------------------------- access

    def snapshot(self) -> tuple[list[tuple[datetime, float]], datetime | None, str, int]:
        with self._lock:
            slots = list(self._slots)
            return slots, self._updated_at, self._error, resolution_minutes(slots)

    def channels(self) -> dict[str, Channel]:
        return self.CHANNELS

    def telemetry(self) -> list[tuple[str, float | None, str]]:
        """Channels published on the virtual signals device (may be empty).

        Publishing the price as telemetry means it lands in ``ems_readings``
        like any measurement — so it can be plotted next to power on the
        monitoring pages, with no extra API.
        """
        if not self.enabled or not self.publish_device:
            return []
        slots, updated_at, _error, res = self.snapshot()
        now = datetime.now()
        span = timedelta(minutes=res)
        # The slot containing `now`, then the one containing `now + one slot`.
        # Both use the same half-open test: a wider upper bound on the second
        # one would also match the CURRENT slot and republish its price.
        current = next((p for t, p in slots if t <= now < t + span), None)
        nxt = next((p for t, p in slots if t <= now + span < t + span), None)
        day = [p for t, p in slots if t.date() == now.date()]
        return [
            ("dayahead_eur_mwh", current, "EUR/MWh"),
            ("dayahead_next_eur_mwh", nxt, "EUR/MWh"),
            ("dayahead_day_min_eur_mwh", min(day) if day else None, "EUR/MWh"),
            ("dayahead_day_max_eur_mwh", max(day) if day else None, "EUR/MWh"),
            (
                "dayahead_age_s",
                (now - updated_at).total_seconds() if updated_at else None,
                "s",
            ),
        ]

    # --------------------------------------------------------------- refresh

    def refresh(self) -> bool:
        """Fetch once. Returns True on success; never raises."""
        if not self.enabled:
            return False
        try:
            if self.source == "file":
                slots, unit = self._read_file()
            else:
                slots, unit = self._fetch_http()
        except Exception as exc:
            with self._lock:
                self._error = f"{type(exc).__name__}: {exc}"
            log.warning("Day-ahead fetch failed (%s) — keeping cached series", self._error)
            return False
        if not slots:
            with self._lock:
                self._error = "réponse vide"
            return False
        with self._lock:
            self._slots = slots
            self._unit = unit
            self._updated_at = datetime.now()
            self._error = ""
        self._write_cache()
        log.info(
            "Day-ahead prices refreshed: %d slots (%s → %s)",
            len(slots), slots[0][0].isoformat(timespec="minutes"),
            slots[-1][0].isoformat(timespec="minutes"),
        )
        return True

    def _fetch_http(self) -> tuple[list[tuple[datetime, float]], str]:
        import requests  # imported lazily: the EMS runs fine without the signal

        now = datetime.now(timezone.utc)
        params = {
            "bzn": self.zone,
            "start": (now - timedelta(hours=FETCH_PAST_H)).strftime("%Y-%m-%dT%H:%MZ"),
            "end": (now + timedelta(hours=FETCH_AHEAD_H)).strftime("%Y-%m-%dT%H:%MZ"),
        }
        resp = requests.get(ENERGY_CHARTS_URL, params=params, timeout=self.timeout_s)
        resp.raise_for_status()
        return parse_energy_charts(resp.json())

    def _read_file(self) -> tuple[list[tuple[datetime, float]], str]:
        if not self.file_path:
            raise ValueError("signals.dayahead.file is not configured")
        return parse_slot_file(json.loads(Path(self.file_path).read_text(encoding="utf-8")))

    # ----------------------------------------------------------------- cache

    def _load_cache(self) -> None:
        if not self.cache_path or not self.cache_path.is_file():
            return
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
            slots, unit = parse_slot_file(payload)
        except (OSError, ValueError) as exc:
            log.warning("Day-ahead cache unreadable (%s)", exc)
            return
        if not slots:
            return
        with self._lock:
            self._slots = slots
            self._unit = unit
            updated = payload.get("updated_at") if isinstance(payload, dict) else None
            try:
                self._updated_at = datetime.fromisoformat(str(updated)) if updated else None
            except ValueError:
                self._updated_at = None
        log.info("Day-ahead cache loaded: %d slots from %s", len(slots), self.cache_path)

    def _write_cache(self) -> None:
        if not self.cache_path:
            return
        with self._lock:
            payload = {
                "unit": self._unit,
                "source": self.source,
                "zone": self.zone,
                "updated_at": self._updated_at.isoformat(timespec="seconds") if self._updated_at else "",
                "slots": [[t.isoformat(timespec="minutes"), p] for t, p in self._slots],
            }
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(self.cache_path)
        except OSError as exc:
            log.warning("Day-ahead cache not written (%s)", exc)


def build_service(raw: dict[str, Any] | None, root: Path) -> DayAheadService:
    """``signals.dayahead`` config block → service (disabled when absent)."""
    cfg = dict(raw or {})

    def _path(value: Any, default: str = "") -> Path | None:
        text = str(value or default).strip()
        if not text:
            return None
        p = Path(text)
        return p if p.is_absolute() else root / p

    return DayAheadService(
        enabled=bool(cfg.get("enabled", False)),
        source=str(cfg.get("source", "energy_charts")),
        zone=str(cfg.get("zone", DEFAULT_ZONE)),
        refresh_s=float(cfg.get("refresh_s", 3600)),
        timeout_s=float(cfg.get("timeout_s", 10)),
        cache_path=_path(cfg.get("cache"), "data/signals/dayahead.json"),
        file_path=_path(cfg.get("file")),
        publish_device=str(cfg.get("publish_device", "") or ""),
    )
