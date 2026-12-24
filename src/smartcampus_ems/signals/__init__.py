"""External variables the strategy can read (prices, forecasts…).

Each signal is a small self-contained service: a background refresh, an
on-disk cache, and a snapshot the control loop reads without ever blocking.
:mod:`smartcampus_ems.signals.dayahead` is the reference implementation
(Belgian day-ahead prices); :mod:`smartcampus_ems.signals.household` replays
a yearly household load profile (a simulated house, for a lab without occupants).
"""

from smartcampus_ems.signals.dayahead import DayAheadService, build_service
from smartcampus_ems.signals.household import (
    HouseholdProfileService,
    build_service as build_household_service,
)

__all__ = [
    "DayAheadService",
    "build_service",
    "HouseholdProfileService",
    "build_household_service",
]
