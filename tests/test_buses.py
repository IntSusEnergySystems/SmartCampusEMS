#!/usr/bin/env python3
"""Buses (ROADMAP R2): which devices share one, reads in parallel over the
buses and one by one on a bus, `interval_s`, MAC follow-up per bus.

Run: PYTHONPATH=src python3 -m unittest tests.test_buses -v
"""

from __future__ import annotations

import logging
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EMS_ROOT / "src"))
sys.path.insert(0, str(EMS_ROOT / "tests"))

import test_collector_characterisation as char  # noqa: E402  (also stubs paho/requests)

from smartcampus_ems import arp, modbus  # noqa: E402
from smartcampus_ems import collector as collector_mod  # noqa: E402
from smartcampus_ems.buses import ModbusRtuGatewayBus, ModbusTcpBus, join_bus  # noqa: E402
from smartcampus_ems.config import AggregateConfig, AggregateSource, DeviceConfig, load_config  # noqa: E402
from smartcampus_ems.drivers import create_driver  # noqa: E402
from smartcampus_ems.drivers.base import Driver  # noqa: E402
from smartcampus_ems.readings import collect_readings  # noqa: E402

GW_MAC, OTHER_MAC = "02:00:00:00:00:01", "02:00:00:00:00:02"


def device(dkey: str, ip: str = "192.0.2.1", **kw) -> DeviceConfig:
    return DeviceConfig(dkey=dkey, type=kw.pop("type", "eem_ma371"), enabled=True, ip=ip, **kw)


def on_buses(*devices: DeviceConfig):
    """``(drivers, buses)`` as the collector builds them."""
    drivers, buses = [], []
    for dev in devices:
        driver = create_driver(dev)
        join_bus(buses, driver)
        drivers.append((dev, driver))
    return drivers, buses


def names(buses) -> list[list[str]]:
    return [[d.dkey for d in bus.devices] for bus in buses]


class WhichBus(unittest.TestCase):
    def test_one_bus_per_address(self):
        _, buses = on_buses(device("a"), device("b", unit_id=2), device("c", port=1502),
                            device("d", ip="192.0.2.2"))
        self.assertEqual(names(buses), [["a", "b"], ["c"], ["d"]])
        self.assertTrue(all(type(b) is ModbusTcpBus for b in buses))

    def test_the_mac_decides_before_the_ip(self):
        """`ip:` is only a startup hint for a device with a MAC."""
        _, buses = on_buses(device("a", mac=GW_MAC), device("b", ip="192.0.2.9", mac=GW_MAC.upper()),
                            device("c", mac=OTHER_MAC))
        self.assertEqual(names(buses), [["a", "b"], ["c"]])

    def test_a_named_bus(self):
        _, buses = on_buses(device("a", bus="rs485-1"), device("b", bus="rs485-1", unit_id=2),
                            device("c", bus="rs485-2"), device("d"))
        self.assertEqual(names(buses), [["a", "b"], ["c"], ["d"]])
        self.assertIsInstance(buses[0], ModbusRtuGatewayBus)
        self.assertEqual(str(buses[0]), "rs485-1 (192.0.2.1:502)")

    def test_a_named_bus_has_one_address(self):
        with self.assertRaisesRegex(ValueError, "'rs485-1' has two addresses"):
            on_buses(device("a", bus="rs485-1"), device("b", ip="192.0.2.2", bus="rs485-1"))

    def test_the_timeout_is_passed_on_only_when_given(self):
        bus = create_driver(device("a")).bus
        with mock.patch.object(modbus, "read_ro", return_value=(1,)) as read:
            bus.read_ro(3, 100, 1)
            bus.read_ro(3, 100, 1, timeout=2.0)
        self.assertEqual(read.call_args_list, [
            mock.call("192.0.2.1", 3, 100, 1, port=502),
            mock.call("192.0.2.1", 3, 100, 1, port=502, timeout=2.0)])

    def test_the_site_file_may_name_a_bus_and_an_interval(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict("os.environ", SMARTCAMPUS_EMS_ROOT=tmp):
            (Path(tmp) / "config").mkdir()
            (Path(tmp) / "config/config.yaml").write_text("site: t\n")
            (Path(tmp) / "config/devices.t.yaml").write_text(
                "devices:\n"
                "  - {dkey: a, type: eem_ma371, bus: rs485-1, interval_s: 300}\n"
                "  - {dkey: b, type: eem_ma371}\n")
            a, b = load_config().devices
        self.assertEqual((a.bus, a.interval_s, b.bus, b.interval_s), ("rs485-1", 300.0, None, None))


class OneRequestAtATime(unittest.TestCase):
    """Real threads, sleeping fakes; the margins are wide for a busy computer."""

    SLEEP = 0.2

    def read(self, *devices, dead=()):
        """Read once; returns the seconds and [(ip, unit, start, end)]."""
        drivers, buses = on_buses(*devices)
        spans, lock = [], threading.Lock()

        def slow(ip, unit, addr, count, **_kw):
            start = time.monotonic()
            time.sleep(self.SLEEP * (4 if unit in dead else 1))
            with lock:
                spans.append((ip, unit, start, time.monotonic()))
            if unit in dead:
                raise modbus.ModbusError("timed out")
            return (0,) * count

        self.bus_seconds = {}
        with mock.patch.object(modbus, "read_holding", slow), ThreadPoolExecutor(len(buses)) as pool:
            started = time.monotonic()
            self.readings, self.health = collect_readings(drivers, pool, self.bus_seconds)
            return time.monotonic() - started, spans

    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.requests_per_read = len(self.read(device("probe"))[1])

    def test_devices_of_one_rtu_bus_never_overlap(self):
        _, spans = self.read(*(device(f"d{i}", unit_id=i, bus="rs485-1") for i in range(1, 4)))
        self.assertEqual(len({s[1] for s in spans}), 3)
        spans.sort(key=lambda s: s[2])
        for before, after in zip(spans, spans[1:]):
            self.assertLessEqual(before[3], after[2])

    def test_the_bus_itself_refuses_two_requests_at_once(self):
        """The lock, without the scheduler's help: a write during a read."""
        bus = create_driver(device("a", bus="rs485-1")).bus
        inside, most = [], []

        def slow(*_a, **_kw):
            inside.append(1)
            most.append(len(inside))
            time.sleep(0.02)
            inside.pop()

        with mock.patch.multiple(modbus, read_holding=slow, write_single=slow), \
                ThreadPoolExecutor(6) as pool:
            for i in range(6):
                pool.submit(bus.read_holding, 1, 0, 1) if i % 2 else pool.submit(bus.write_single, 1, 0, 1)
        self.assertEqual(most, [1] * 6)

    def test_buses_are_read_in_parallel(self):
        devices = [device(f"d{i}", ip=f"192.0.2.{i}") for i in range(1, 7)]
        one = self.SLEEP * self.requests_per_read
        seconds, spans = self.read(*devices)
        self.assertEqual(len(spans), 6 * self.requests_per_read)
        self.assertLess(seconds, 3 * one)                       # 6 × one after the other
        self.assertEqual([r["device"] for r in self.readings],
                         sorted(r["device"] for r in self.readings), "in the order of the site file")
        self.assertEqual(len(self.bus_seconds), 6)

    def test_a_device_that_times_out_delays_only_its_own_bus(self):
        _, spans = self.read(device("dead", unit_id=9), device("behind", unit_id=2),
                             device("elsewhere", ip="192.0.2.2", unit_id=3), dead={9})
        first = min(s[2] for s in spans)
        end = {unit: max(s[3] for s in spans if s[1] == unit) - first for unit in (9, 2, 3)}
        self.assertGreater(end[2], end[9])
        self.assertLess(end[3], end[9])
        self.assertEqual(self.health, {"dead": False, "behind": True, "elsewhere": True})

    def test_an_exception_in_a_driver_stays_with_its_device(self):
        drivers, _ = on_buses(device("bad"), device("good", ip="192.0.2.2"))
        drivers[0][1].read = mock.Mock(side_effect=RuntimeError("bug"))
        drivers[1][1].read = lambda: [("power", 1.0, "W")]
        with ThreadPoolExecutor(2) as pool:
            readings, health = collect_readings(drivers, pool)
        self.assertEqual(health, {"bad": False, "good": True})
        self.assertEqual([r["device"] for r in readings], ["good"])


class CountingDriver(Driver):
    """Never touches the network; the value is the number of reads."""

    reads: dict[str, list[float]] = {}
    dead: set[str] = set()

    def read(self):
        times = self.reads.setdefault(self.device.dkey, [])
        times.append(time.monotonic() - 1000.0)
        return [("power", None if self.device.dkey in self.dead else float(len(times)), "W")]


class InTheCollector(unittest.TestCase):
    """The real Collector with a fake clock: _poll_once() at chosen times."""

    def collector(self, devices, arp_table=None, **config):
        CountingDriver.reads, CountingDriver.dead = {}, set()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.site = char.Site()
        self.arp = arp_table or {}
        for ctx in (char.fake_time(self.site.clock),
                    mock.patch.object(arp, "resolve_macs", lambda macs, **_k: dict(self.arp)),
                    mock.patch.object(collector_mod, "create_driver", CountingDriver),
                    mock.patch.object(collector_mod, "MqttTransport", lambda *a, **k: char.FakeMqtt(self.site))):
            ctx.__enter__()
            self.addCleanup(ctx.__exit__, None, None, None)
        cfg = char.make_config(char.Scenario(until=0), Path(tmp.name))
        cfg.devices = devices
        for key, value in config.items():
            setattr(cfg, key, value)
        col = collector_mod.Collector(cfg)
        self.addCleanup(col._spool.close)
        if col._bus_pool:
            self.addCleanup(col._bus_pool.shutdown)
        return col

    def cycle(self, col, t: float) -> dict[str, float | None]:
        """Run a full cycle at time t; returns what it published."""
        self.site.clock.t = t
        self.site.events.clear()
        col._last_publish = -1e9
        col._poll_once()
        sent = [e[2] for e in self.site.events if e[1] == "telemetry"]
        self.assertEqual(len(sent), 1)
        return dict(line.split(" ")[::2] for line in sent[0]["readings"])

    def test_one_worker_per_bus(self):
        col = self.collector([device("a"), device("b"), device("c", ip="192.0.2.2")])
        self.assertEqual(col._bus_pool._max_workers, 2)
        self.assertIs(col._driver_map["a"].bus, col._driver_map["b"].bus)
        self.assertIsNone(self.collector([device("a"), device("b")])._bus_pool)

    def test_interval_s(self):
        total = AggregateConfig("site", "total", [
            AggregateSource("fast", "power"), AggregateSource("slow", "power", required=True)], unit="W")
        col = self.collector([device("fast"), device("slow", interval_s=300)], aggregates=[total])
        published = [self.cycle(col, t) for t in range(0, 660, 60)]
        self.assertEqual(CountingDriver.reads["fast"], [float(t) for t in range(0, 660, 60)])
        self.assertEqual(CountingDriver.reads["slow"], [0.0, 300.0, 600.0])
        # Not published again between two reads, but still counted in the total.
        self.assertEqual([i for i, p in enumerate(published) if "slow.power" in p], [0, 5, 10])
        self.assertEqual([p["site.total"] for p in published[:6]], ["2.0", "3.0", "4.0", "5.0", "6.0", "8.0"])

    def test_interval_s_accepts_a_cycle_that_starts_a_little_early(self):
        col = self.collector([device("slow", interval_s=300), device("fast")])
        for t in (0, 299.8):
            self.cycle(col, t)
        self.assertEqual(len(CountingDriver.reads["slow"]), 2)

    def test_a_skipped_device_keeps_its_health_and_its_silent_streak(self):
        col = self.collector([device("slow", interval_s=120, mac=GW_MAC), device("fast")])
        CountingDriver.dead = {"slow"}
        with self.assertLogs("smartcampus_ems", "WARNING"):          # ARP: no answer
            self.cycle(col, 0)
            self.assertEqual(col._empty_streak["slow"], 1)
            self.cycle(col, 60)
            self.assertEqual(col._empty_streak["slow"], 1, "not read: neither silent nor back")
            self.assertEqual(col._read_cycle()[2], {"slow": False, "fast": True})
            col._last_mac_resolve = -1e9
            self.cycle(col, 120)                                     # 2nd silent read: re-resolve
        self.assertEqual(col._last_mac_resolve, 1120.0)

    def test_an_interval_shorter_than_the_cycle_is_reported(self):
        with self.assertLogs("smartcampus_ems", "WARNING") as logs:
            self.collector([device("a", interval_s=10)])
        self.assertIn("a: interval_s 10 is shorter than the 60 s poll cycle", logs.output[0])

    def test_an_endpoint_change_reaches_every_driver_of_the_bus_once(self):
        devices = [device(f"u{i}", unit_id=i, mac=GW_MAC) for i in range(1, 4)]
        devices.append(device("other", ip="192.0.2.7", mac=OTHER_MAC))
        col = self.collector(devices, {GW_MAC: "192.0.2.1", OTHER_MAC: "192.0.2.7"})
        self.arp = {GW_MAC: "192.0.2.50", OTHER_MAC: "192.0.2.7"}
        with self.assertLogs("smartcampus_ems", "INFO") as logs:
            col._resolve_mac_devices(reason="test")
        self.assertEqual(logs.output, ["INFO:smartcampus_ems.collector:ARP u1, u2, u3: "
                                       f"{GW_MAC} -> 192.0.2.50 (test)"])
        self.assertEqual([d.ip for d in devices], ["192.0.2.50"] * 3 + ["192.0.2.7"])
        self.assertEqual({col._driver_map[f"u{i}"].bus.host for i in (1, 2, 3)}, {"192.0.2.50"})

    def test_the_hourly_summary_of_the_read_times(self):
        col = self.collector([device("a"), device("b", ip="192.0.2.2")])
        self.cycle(col, 0)
        with self.assertLogs("smartcampus_ems.scheduler", "INFO") as logs:
            self.cycle(col, 3600)
        self.assertRegex(logs.output[0], r"Device reads: 2 cycles, 0\.0 s on average.*192\.0\.2\.1:502 0\.0 s, 192")


if __name__ == "__main__":
    unittest.main()
