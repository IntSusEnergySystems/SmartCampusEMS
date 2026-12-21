"""Site strategy layer — an operator-editable Python script drives the EMS.

Four small modules, deliberately independent from the collector so each can be
read (and unit tested) on its own:

``model.py``    the shared vocabulary: :class:`ControlInfo` (one controllable
                subsystem), :class:`Request` (one setpoint the script asks for)
                and the pilot / source constants.
``pilot.py``    the *pilot map* — which controls the operator handed over to the
                script (``data/pilot.yaml``). Missing file = everything manual.
``api.py``      the ``ems`` object a script talks to: measurements, controls,
                day-ahead prices, logging, cycle length. Records intentions,
                performs no I/O.
``arbiter.py``  merges the manual override layer with the script layer.
                **Manual always wins**; a request on a manual control is
                dropped and reported as a conflict.
``runtime.py``  loads / compiles / runs the script with a time budget and an
                error ladder (hold → suspend), keeping the log ring buffer the
                web editor displays.

Full documentation: ``docs/ems_strategy.md``.
"""

from smartcampus_ems.strategy.api import PricesView, StrategyContext
from smartcampus_ems.strategy.arbiter import merge
from smartcampus_ems.strategy.model import (
    PILOT_AUTO,
    PILOT_MANUAL,
    SOURCE_MANUAL,
    SOURCE_SCRIPT,
    ControlInfo,
    Request,
    StrategyError,
)
from smartcampus_ems.strategy.pilot import PilotManager
from smartcampus_ems.strategy.runtime import StrategyRuntime

__all__ = [
    "ControlInfo",
    "PilotManager",
    "PricesView",
    "Request",
    "StrategyContext",
    "StrategyError",
    "StrategyRuntime",
    "merge",
    "PILOT_AUTO",
    "PILOT_MANUAL",
    "SOURCE_MANUAL",
    "SOURCE_SCRIPT",
]
