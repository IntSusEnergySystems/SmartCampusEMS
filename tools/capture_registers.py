#!/usr/bin/env python3
"""Record what one ``driver.read()`` exchanges with a real device, as a test
fixture for ``tests/test_driver_replay.py`` (ROADMAP R0 steps 1 and 2).

READ-ONLY: during a capture every Modbus write function and every HTTP method
other than GET raises, so a driver that tried to command the device would fail
instead. It costs the device one extra poll.

Capture on a Pi, from the workstation (nothing is copied to the Pi):

    ssh <pi> 'cd <PI_DIR> && SMARTCAMPUS_EMS_ROOT=$PWD/EMS PYTHONPATH=EMS/src \\
        .venv/bin/python -B - capture sma_b49 eem_b49' \\
        < tools/capture_registers.py > <tmp>/b49.json

Then write one fixture file per device, here:

    PYTHONPATH=src python3 tools/capture_registers.py save <tmp>/b49.json

The repository is PUBLIC, so a capture never contains addresses, MACs, labels,
credentials, cookies or serial numbers: only the settings that change how the
driver reads are kept, and registers the driver does not decode are zeroed
where a device mixes them with identifiers (see _scrub). Both commands replay
the scrubbed capture and refuse it if the readings are no longer the same.
``eniris_api`` (cloud, not in use) cannot be captured: it needs POST.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import math
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

import requests

from smartcampus_ems import modbus
from smartcampus_ems.config import DeviceConfig, load_config
from smartcampus_ems.drivers import create_driver

READ_FUNCTIONS = ("read_holding", "read_input", "read_ro", "read_rw")
WRITE_FUNCTIONS = tuple(n for n in dir(modbus) if n.startswith("write_"))

# Device settings that change what read() does. Everything else stays out.
KEPT_SETTINGS = ("port", "unit_id", "connector", "channels", "timeout_s", "options", "realtime", "map")

# Registers of the Ambibox connector block that read() decodes (each value is
# two registers); the others may identify the car or the charger.
_AMBIBOX_USED = (4, 6, 8, 12, 14, 16, 18, 22, 26, 28, 30, 32, 54, 64, 68, 82, 84, 92, 94, 98, 102)


class ReplayError(AssertionError):
    """The driver asked for something the fixture does not hold."""


# ------------------------------------------------------------------ capture


def _refuse(name: str):
    def refused(*_args, **_kwargs):
        raise RuntimeError(f"{name}: refused, a capture is read-only")

    return refused


@contextlib.contextmanager
def _recording(calls: list[dict[str, Any]]) -> Iterator[None]:
    def recorder(name: str, real):
        def read(ip, unit_id, addr, count, **kwargs):
            call = {"fn": name, "unit": unit_id, "addr": addr, "count": count}
            calls.append(call)
            try:
                regs = real(ip, unit_id, addr, count, **kwargs)
            except modbus.ModbusExceptionResponse as exc:
                call["exception"] = exc.code
                raise
            except modbus.ModbusError:
                call["exception"] = "transport"
                raise
            call["regs"] = list(regs)
            return regs

        return read

    real_request = requests.Session.request

    def request(session, method, url, **kwargs):
        if method.upper() != "GET":
            _refuse(f"HTTP {method}")()
        response = real_request(session, method, url, **kwargs)
        call = {"fn": "http_get", "path": requests.utils.urlparse(url).path,
                "status": response.status_code}
        if response.status_code == 200:
            call["json"] = response.json()
        calls.append(call)
        return response

    patches = {n: recorder(n, getattr(modbus, n)) for n in READ_FUNCTIONS}
    patches.update({n: _refuse(n) for n in WRITE_FUNCTIONS})
    with mock.patch.multiple(modbus, **patches), \
            mock.patch.object(requests.Session, "request", request):
        yield


def _scrub(device_type: str, fields: dict[str, str], calls: list[dict[str, Any]]) -> None:
    for call in calls:
        regs = call.get("regs")
        if device_type == "solaredge" and regs:
            # SunSpec common block: maker, model, version, serial number.
            for i in range(4, min(69, len(regs))):
                regs[i] = 0
        elif device_type == "ambibox" and regs and call["fn"] == "read_input":
            used = {i for off in _AMBIBOX_USED for i in (off, off + 1)}
            call["regs"] = [r if i in used else 0 for i, r in enumerate(regs)]
        elif "json" in call:
            values = call["json"].get("values") or {}
            call["json"] = {"values": {k: values[k] for k in fields.values() if k in values}}


def _address(device: DeviceConfig, table: Path = Path("/proc/net/arp")) -> str:
    """Current IP of a device known by MAC, from the kernel's neighbour table
    (the collector polls it, so it is there). No packet is sent. An address the
    device has left stays listed for a while without the "complete" flag."""
    if device.mac:
        with contextlib.suppress(OSError):
            for line in table.read_text().splitlines()[1:]:
                parts = line.split()
                if len(parts) > 3 and int(parts[2], 16) & 0x2 and parts[3].lower() == device.mac.lower():
                    return parts[0]
    return device.ip


def capture(device: DeviceConfig) -> dict[str, Any]:
    device.ip = _address(device)
    calls: list[dict[str, Any]] = []
    driver = create_driver(device)
    with _recording(calls):
        readings = driver.read()
    if not readings or all(value is None for _, value, _ in readings):
        raise RuntimeError(f"{device.dkey}: no value read, not a useful fixture")
    settings = {k: getattr(device, k) for k in KEPT_SETTINGS}
    fields = dict(getattr(driver, "_fields", {}))
    if fields:
        settings["fields"] = fields
    _scrub(device.type, fields, calls)
    fixture = {
        "driver": device.type,
        "dkey": device.dkey,
        "date": dt.date.today().isoformat(),
        "device": settings,
        "calls": calls,
        "readings": [list(r) for r in readings],
    }
    fixture = json.loads(json.dumps(fixture))      # what the file will hold
    check(fixture)
    return fixture


# ------------------------------------------------------------------- replay


class _Response:
    def __init__(self, call: dict[str, Any]) -> None:
        self.status_code = call["status"]
        self.headers: dict[str, str] = {}
        self.is_redirect = False
        self._json = call.get("json")

    def json(self) -> Any:
        return self._json


def replay(fixture: dict[str, Any]) -> list[tuple[str, Any, str]]:
    """Readings of a fresh driver served from the fixture, without network.

    Requests must match the recording: one that is not in it, or one that is
    never made, raises ReplayError.
    """
    left = [dict(c) for c in fixture["calls"]]

    def take(**wanted) -> dict[str, Any]:
        for i, call in enumerate(left):
            if all(call.get(k) == v for k, v in wanted.items()):
                return left.pop(i)
        raise ReplayError(f"{fixture['dkey']}: request not in the fixture: {wanted}")

    def server(name: str):
        def read(_ip, unit_id, addr, count, **_kwargs):
            call = take(fn=name, unit=unit_id, addr=addr, count=count)
            error = call.get("exception")
            if error == "transport":
                raise modbus.ModbusError("recorded transport error")
            if error is not None:
                raise modbus.ModbusExceptionResponse(f"recorded exception {error}", error)
            return tuple(call["regs"])

        return read

    def request(_session, method, url, **_kwargs):
        if method.upper() != "GET":
            raise ReplayError(f"{fixture['dkey']}: HTTP {method} during read()")
        return _Response(take(fn="http_get", path=requests.utils.urlparse(url).path))

    settings = dict(fixture["device"])
    fields = settings.pop("fields", None)
    patches = {n: server(n) for n in READ_FUNCTIONS}
    patches.update({n: _refuse(n) for n in WRITE_FUNCTIONS})
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.multiple(modbus, **patches), \
            mock.patch.object(requests.Session, "request", request):
        if fields is not None:
            credentials, session = Path(tmp) / "credentials.yaml", Path(tmp) / "session.txt"
            credentials.write_text("username: nobody\npassword: x\n", encoding="utf-8")
            session.write_text("replayed", encoding="utf-8")
            settings["eniris"] = {"fields": fields, "credentials_file": str(credentials),
                                  "session_cache": str(session)}
        device = DeviceConfig(dkey=fixture["dkey"], type=fixture["driver"], enabled=True,
                              ip="192.0.2.10", **settings)
        readings = create_driver(device).read()
    if left:
        raise ReplayError(f"{fixture['dkey']}: recorded but never requested: "
                          f"{[{k: c[k] for k in c if k not in ('regs', 'json')} for c in left]}")
    return readings


def check(fixture: dict[str, Any]) -> None:
    """Raise ReplayError unless the replay gives the recorded readings."""
    got, want = replay(fixture), fixture["readings"]
    if [(c, u) for c, _, u in got] != [(c, u) for c, _, u in want]:
        raise ReplayError(f"{fixture['dkey']}: channels or units differ: {got} != {want}")
    for (channel, value, _), (_, expected, _) in zip(got, want):
        same = value is expected if None in (value, expected) else \
            math.isclose(value, expected, rel_tol=0, abs_tol=1e-9)
        if not same:
            raise ReplayError(f"{fixture['dkey']}.{channel}: {value} != recorded {expected}")


# ---------------------------------------------------------------------- cli


def _dump(fixture: dict[str, Any]) -> str:
    """JSON with one request and one reading per line, for readable diffs."""
    lines = []
    for key, value in fixture.items():
        if key in ("calls", "readings"):
            rows = ",\n".join("    " + json.dumps(row, ensure_ascii=False) for row in value)
            lines.append(f'  "{key}": [\n{rows}\n  ]')
        else:
            lines.append(f'  "{key}": {json.dumps(value, ensure_ascii=False)}')
    return "{\n" + ",\n".join(lines) + "\n}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record driver.read() exchanges as test fixtures.")
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("capture", help="on the Pi: print the captures as JSON")
    p.add_argument("dkeys", nargs="+")
    p = sub.add_parser("save", help="here: write tests/fixtures/registers/<type>/<dkey>-<date>.json")
    p.add_argument("captures", type=Path)
    args = parser.parse_args(argv)

    if args.action == "save":
        out = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "registers"
        for fixture in json.loads(args.captures.read_text(encoding="utf-8")):
            check(fixture)
            path = out / fixture["driver"] / f"{fixture['dkey']}-{fixture['date']}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_dump(fixture), encoding="utf-8")
            print(path)
        return 0

    devices = {d.dkey: d for d in load_config().devices}
    failed = False
    captures = []
    for dkey in args.dkeys:
        try:
            captures.append(capture(devices[dkey]))
        except Exception as exc:  # noqa: BLE001 — report it, keep the other devices
            print(f"{dkey}: {type(exc).__name__}: {exc}", file=sys.stderr)
            failed = True
    json.dump(captures, sys.stdout, ensure_ascii=False)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
