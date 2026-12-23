"""Synthetic household demand — a measured yearly load profile replayed live.

The B49 lab house has no real occupants: its own load is ~140 W of standby.
To demonstrate self-consumption on real hardware (PV, SMA battery, Ambibox
car charger) the site strategy needs a *household* to serve. This service
replays one: a measured French household year at one-minute resolution,
scaled to a typical Belgian consumption (EMS/config/profiles/, ~2 750 kWh/yr),
and publishes the value of the current minute as an ordinary telemetry
channel of the virtual ``signals_<site>`` device:

    ems.read("signals_b49", "house_demand_w")      # in the strategy
    signals_b49 / house_demand_w                   # in ems_readings, the pages

Like every signal (see dayahead.py): no I/O on the control thread after the
start (the file is read once, into a compact ``array``), a missing or broken
file degrades to "no value" instead of crashing the EMS, and **off means off**
(``enabled: false`` publishes nothing).

Calendar mapping. The profile is one year, minute by minute, local time. A
date of any year is mapped to the profile day with the same *weekday*, within
three days of the same day-of-year — weekday habits (later mornings on
Sundays) matter more to a household curve than the exact date. The time of
day is the local wall clock, so the morning peak stays at breakfast across a
DST change.

Config (``signals.household`` in config.yaml)::

    household:
      enabled: true
      file: config/profiles/household_fr2007_2750kwh.csv.gz
      publish_device: signals_b49
      # channel: house_demand_w   # default
      # scale: 1.0                # multiply every value (another consumption)
      # weekday0: 0               # weekday of the profile's first day (Mon=0)
"""

from __future__ import annotations

import gzip
import logging
from array import array
from datetime import datetime
from pathlib import Path
from typing import Any

from smartcampus_ems.channels import Channel

log = logging.getLogger(__name__)

MINUTES_PER_DAY = 1440
DEFAULT_CHANNEL = "house_demand_w"


def profile_index(when: datetime, days: int, weekday0: int = 0) -> int:
    """Minute index into a ``days``-day profile for local time ``when``.

    The profile day has the same weekday as ``when`` and lies within ±3 days
    of the same day-of-year (wrapped by a week at both ends of the year).
    """
    if days < 7:
        day = (when.timetuple().tm_yday - 1) % max(days, 1)
    else:
        doy = when.timetuple().tm_yday - 1                 # 0 … 365
        shift = (when.weekday() - (doy + weekday0)) % 7    # forward to same weekday
        if shift > 3:
            shift -= 7                                     # … or back, whichever is closer
        day = doy + shift
        while day < 0:
            day += 7
        while day >= days:
            day -= 7
    return day * MINUTES_PER_DAY + when.hour * 60 + when.minute


def load_profile(path: Path) -> array:
    """One integer (W) per line, ``#`` comments allowed; ``.gz`` transparent."""
    opener = gzip.open if path.suffix == ".gz" else open
    values = array("i")
    with opener(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            values.append(int(round(float(line.split(",")[-1]))))
    return values


class HouseholdProfileService:
    """The current minute of a yearly household load profile, in W."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        path: Path | None = None,
        publish_device: str = "",
        channel: str = DEFAULT_CHANNEL,
        scale: float = 1.0,
        weekday0: int = 0,
    ) -> None:
        self.enabled = bool(enabled)
        self.path = Path(path) if path else None
        self.publish_device = str(publish_device or "")
        self.channel = str(channel or DEFAULT_CHANNEL)
        self.scale = float(scale)
        self.weekday0 = int(weekday0) % 7
        self._values: array | None = None
        self._tried = False
        self.error = ""

    # ------------------------------------------------------------- lifecycle

    def start(self) -> None:
        """Read the file once. Never raises: a bad file means no value."""
        if not self.enabled or self._tried:
            return
        self._tried = True              # one attempt: a broken file warns once
        if self.path is None:
            self.error = "signals.household.file manquant"
        else:
            try:
                values = load_profile(self.path)
                if len(values) < 7 * MINUTES_PER_DAY or len(values) % MINUTES_PER_DAY:
                    raise ValueError(
                        f"{len(values)} valeurs — attendu un multiple de 1440 (≥ 7 jours)"
                    )
                self._values = values
                log.info(
                    "Household profile %s: %d days, %.0f kWh/year (x%.3f)",
                    self.path.name, len(values) // MINUTES_PER_DAY,
                    sum(values) / 60000.0 * self.scale * 365 / (len(values) / MINUTES_PER_DAY),
                    self.scale,
                )
                return
            except (OSError, ValueError) as exc:
                self.error = f"profil ménage illisible ({self.path}): {exc}"
        log.warning("Household profile disabled: %s", self.error)

    def stop(self) -> None:
        pass

    # ---------------------------------------------------------------- access

    @property
    def available(self) -> bool:
        return self._values is not None

    def value_at(self, when: datetime) -> float | None:
        """Demand (W) of the household at local naive time ``when``."""
        if self._values is None:
            return None
        days = len(self._values) // MINUTES_PER_DAY
        return float(self._values[profile_index(when, days, self.weekday0)]) * self.scale

    def channels(self) -> dict[str, Channel]:
        return {self.channel: Channel("W", "Consommation simulée (ménage)", "power")}

    def telemetry(self, now: datetime | None = None) -> list[tuple[str, float | None, str]]:
        """The channel published on the virtual signals device (may be empty)."""
        if not self.enabled or not self.publish_device:
            return []
        if not self._tried:
            self.start()            # first call (tests build the service lazily)
        value = self.value_at(now or datetime.now())
        return [(self.channel, None if value is None else round(value, 1), "W")]


def build_service(raw: dict[str, Any] | None, root: Path) -> HouseholdProfileService:
    """``signals.household`` config block → service (disabled when absent)."""
    cfg = dict(raw or {})
    text = str(cfg.get("file", "") or "").strip()
    path = None
    if text:
        p = Path(text)
        path = p if p.is_absolute() else root / p
    return HouseholdProfileService(
        enabled=bool(cfg.get("enabled", False)),
        path=path,
        publish_device=str(cfg.get("publish_device", "") or ""),
        channel=str(cfg.get("channel", DEFAULT_CHANNEL) or DEFAULT_CHANNEL),
        scale=float(cfg.get("scale", 1.0) or 1.0),
        weekday0=int(cfg.get("weekday0", 0) or 0),
    )
