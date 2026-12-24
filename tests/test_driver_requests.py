#!/usr/bin/env python3
"""The exact bytes every driver sends (T-WIRE, ROADMAP R2): each read, and each
mode of each control with a few values, on a fake TCP connection.

Compared with tests/golden/driver_requests.txt, recorded with the drivers of
release 1.1.0: a wrong register, unit, value or timeout shows here. After an
INTENDED change only, record again and review the diff:

    PYTHONPATH=src python3 tests/test_driver_requests.py --record

Run: PYTHONPATH=src python3 -m unittest tests.test_driver_requests -v
"""

from __future__ import annotations

import difflib
import logging
import socket
import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EMS_ROOT / "src"))
sys.path.insert(0, str(EMS_ROOT / "tests"))

from test_driver_contract import FIXED_ENDPOINT, IP, SAMPLES  # noqa: E402

from smartcampus_ems.config import DeviceConfig  # noqa: E402
from smartcampus_ems.drivers import create_driver  # noqa: E402

GOLDEN = EMS_ROOT / "tests" / "golden" / "driver_requests.txt"
NOT_MODBUS = FIXED_ENDPOINT | {"logo_s7"}
VALUES = (0, 40, 7000)       # percent and watts; 7000 is refused as a percentage


class FakeConnection:
    """Answers like a Modbus device whose registers all hold ``register``."""

    def __init__(self, address, timeout, lines, register) -> None:
        self.head = f"{address[0]}:{address[1]} timeout={timeout}"
        self.lines, self.register = lines, register

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        pass

    def sendall(self, request: bytes) -> None:
        self.request = request
        self.lines.append(f"  {self.head} {request.hex(' ')}")

    def recv(self, _size: int) -> bytes:
        unit, function = self.request[6:8]
        if function in (3, 4):
            count = struct.unpack(">H", self.request[10:12])[0]
            body = bytes([unit, function, 2 * count]) + struct.pack(">H", self.register) * count
        else:
            body = self.request[6:12]
        return self.request[:4] + struct.pack(">H", len(body)) + body


def record() -> str:
    lines: list[str] = []

    def attempt(title: str, action) -> None:
        lines.append(title)
        try:
            action()
        except (KeyError, ValueError, NotImplementedError) as exc:
            lines.append(f"  refused: {type(exc).__name__}")

    with mock.patch("time.sleep"), mock.patch.object(socket, "create_connection") as connect:
        for name in sorted(set(SAMPLES) - NOT_MODBUS):
            for i, extra in enumerate(SAMPLES[name]):
                for register in (0, 1):
                    connect.side_effect = lambda address, timeout, reg=register: FakeConnection(
                        address, timeout, lines, reg)

                    def fresh(name=name, extra=extra):
                        return create_driver(DeviceConfig(
                            dkey="d", type=name, enabled=True, ip=IP, port=1502, unit_id=7,
                            timeout_s=2.5, **extra))

                    head = f"{name}[{i}] registers={register}"
                    attempt(f"{head} read", fresh().read)
                    for control, spec in fresh().controls().items():
                        for mode, (command, param) in spec["modes"].items():
                            for value in VALUES if param else (None,):
                                driver = fresh()
                                params = {"control": control} | ({param: value} if param else {})
                                attempt(f"{head} {control}/{mode} {param}={value}",
                                        lambda: driver.execute(command, params))
                                attempt(f"{head} {control}/{mode} then restore",
                                        lambda: driver.execute("restore", {"control": control}))
                    for command in sorted(fresh().control_commands()):      # those without a mode too
                        attempt(f"{head} command {command}",
                                lambda: fresh().execute(command, {}))
    return "\n".join(lines) + "\n"


class DriverRequests(unittest.TestCase):
    def setUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_the_drivers_send_the_recorded_bytes(self):
        want, got = GOLDEN.read_text(encoding="utf-8"), record()
        if got != want:
            diff = difflib.unified_diff(want.splitlines(), got.splitlines(), "golden", "now", lineterm="", n=2)
            self.fail("\n".join(list(diff)[:40]))

    def test_every_modbus_driver_reads_and_every_control_writes(self):
        """The recording covers something: no driver is silently empty."""
        blocks: dict[str, int] = {}
        for line in GOLDEN.read_text(encoding="utf-8").splitlines():
            if not line.startswith("  "):
                title = line
                blocks.setdefault(title, 0)
            elif "timeout=" in line:
                blocks[title] += 1
        reads = {t.split("[")[0] for t, n in blocks.items() if t.endswith(" read") and n}
        self.assertEqual(reads, set(SAMPLES) - NOT_MODBUS)
        writes = {t.split("[")[0] for t, n in blocks.items() if "/" in t and n}
        self.assertEqual(writes, {"sma_tripower", "sigen_hybrid", "ambibox", "solaredge"})


if __name__ == "__main__":
    if sys.argv[1:] == ["--record"]:
        logging.disable(logging.CRITICAL)
        GOLDEN.write_text(record(), encoding="utf-8")
        print("recorded", GOLDEN)
    else:
        unittest.main()
