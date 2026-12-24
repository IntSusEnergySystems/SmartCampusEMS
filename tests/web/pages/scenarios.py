"""The situations in which both overview pages are drawn (tests/test_web_pages.py):
what each server answer contains. Site names are fine here: these are the two
sites of tests/fixtures/sites/campus/."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

MIDNIGHT = 1766444400            # 2025-12-23 00:00 in Brussels
NOW = MIDNIGHT + 3000            # 25 two-minute buckets into the day
COUNT = 25

TARIFF = {"vat": 0.21, "tau_vol": 91.07, "lambda": 0.05, "c_inj": 5.0}
PRICES = [[MIDNIGHT + i * 900, round(40 + (i * 37) % 91 - 10 * (i % 7), 2)] for i in range(96)]
STRATEGY = {"available": True, "state": "running", "interval_s": 60, "mirror_age": 5}
STOPPED = {**STRATEGY, "available": False}
PRICE = {"eur_mwh": 88.4, "buy_ct": 22.8, "sell_ct": 8.34, "from": NOW - 300, "to": NOW + 600}
LIVE = {"active": True, "until": NOW + 200, "interval_s": 5, "at": NOW - 3}


def series(f) -> list[float | None]:
    return [f(i) for i in range(COUNT)]


def day(site: str, values: dict[str, list]) -> dict[str, Any]:
    return {"ok": True, "site": site, "now": NOW, "t0": MIDNIGHT, "t1": MIDNIGHT + 86400, "step": 120,
            "prices": PRICES, "tariff": TARIFF, "series": values}


DAY = {
    "b49": day("b49", {
        "sma_b49/ac_power": series(lambda i: None if 5 <= i < 8 else (i * 613) % 3000),
        "sma_b49/battery_power": series(lambda i: None if 7 <= i < 10 else (i * 929) % 4000 - 2000),
        "ambibox_b49/ac_power": series(lambda i: None if i < 4 else (i * 1741) % 8000 - 5000),
        "signals_b49/house_demand_w": series(lambda i: None if i == 15 else 200 + (i * 107) % 900)}),
    "b52": day("b52", {
        "sigen_b52_stack/ess_power": series(lambda i: None if 5 <= i < 8 else (i * 10009) % 55000 - 15000)}),
}


def control(cid: str, limit: int, step: int, soc: str, floor: int) -> dict[str, Any]:
    return {"id": cid, "power": {"min": -limit, "max": limit, "step": step, "unit": "W", "charge_mode": "charge",
                                 "discharge_mode": "discharge", "zero": "release"},
            "soc": {"channel": soc, "min": floor, "max": 100, "step": 5}}


DEVICES = {
    "b49": {"ok": True, "site": "b49", "devices": {
        "sma_b49": {"label": "SMA", "controls": [control("battery", 5000, 100, "battery_soc", 10)]},
        "ambibox_b49": {"label": "Ambibox", "controls": [control("", 11000, 100, "vehicle_soc", 10)]}}},
    "b52": {"ok": True, "site": "b52", "devices": {
        "sigen_b52_stack": {"label": "Sigenstack", "controls": [control("ess", 50000, 500, "ess_soc", 5)]}}},
}


def measured(table: dict[str, dict[str, float | None]]) -> dict[str, dict[str, float]]:
    return {dev: {ch: v for ch, v in chs.items() if v is not None} for dev, chs in table.items()}


def v49(ac=1500, bat=800, dc=2400, house=450, ev=1, amb=-1800, **ambibox):
    return measured({
        "sma_b49": {"ac_power": ac, "battery_power": bat, "dc_power": dc, "battery_soc": 61.4},
        "signals_b49": {"house_demand_w": house},
        "ambibox_b49": {"ev_connected": ev, "ac_power": amb, "vehicle_soc": 48, **ambibox}})


def v52(grid=60000, pv=42000, dc=22000, ac=3700, ess=12000, cap=193.5):
    return measured({
        "eniris_b52": {"grid": grid, "pv": pv, "battery": 11000, "charger_dc": dc, "charger_ac": ac,
                       "building_demand": 60000},
        "sigen_b52_stack": {"ess_power": ess, "ess_soc": 52, "ess_capacity_kwh": cap}})


def boxes(count: int, charging: set[int], connected: set[int]) -> list[dict[str, Any]]:
    return [{"n": i + 1, "online": i != 2, "charging": i in charging, "connected": i in connected,
             "state": "Charging" if i in charging else None} for i in range(count)]


OCPP = {"ac": {"power_w": 14800, "connected": 2, "charging": 1, "boxes": boxes(10, {0}, {0, 4})},
        "dc": {"power_w": 22000, "connected": 1, "charging": 1, "boxes": boxes(5, {1}, {1})}}
NO_CAR = {"ac": {**OCPP["ac"], "power_w": None, "connected": 0, "charging": 0},
          "dc": {**OCPP["dc"], "connected": 3}}


def applied(pilot: str, mode: str = "", value: float = 0) -> dict[str, Any]:
    source = "script" if pilot == "auto" else "manual"
    return {"pilot": pilot, "applied": {"mode": mode, "value": value, "source": source, "note": ""} if mode else None}


C49 = {"sma_b49/battery": applied("auto", "discharge", 700), "ambibox_b49": applied("manual", "charge", 3000)}
C52 = {"sigen_b52_stack/ess": applied("auto", "charge", 40000)}

FAST = {
    "b49": [{"t": NOW - 60 + 5 * i, "values": {
        "sma_b49": {"ac_power": 1000 + i * 50, "battery_power": 300 - i * 80},
        "ambibox_b49": {"ac_power": -1800 + i * 400, "ev_connected": 1},
        "signals_b49": {"house_demand_w": 450}}} for i in range(12)],
    "b52": [{"t": NOW - 60 + 10 * i, "values": {"sigen_b52_stack": {"ess_power": 12000 - i * 4000}}}
            for i in range(6)],
}


def scenario(name: str, site: str, values: dict, **state: Any) -> dict[str, Any]:
    answer = {"ok": True, "site": site, "now": NOW, "values": values, "ages": {dev: 20 for dev in values},
              "live": None, "controls": {}, "strategy": STRATEGY, "price": PRICE, **state}
    answers = {"state": answer, "day": DAY[site], "devices": DEVICES[site]}
    if answer["live"]:
        answer["fast"] = FAST[site]
        answers["recent"] = {"ok": True, "samples": [
            {"t": NOW - 600 + 60 * i, "values": FAST[site][0]["values"]} for i in range(9)]}
    return {"name": f"{site} {name}", "site": site, "now": NOW, "answers": answers}


def build() -> list[dict[str, Any]]:
    direct = {"session_state": 5, "ev_max_charge_w": 0, "ev_max_discharge_w": 0, "max_discharge_w": 0}
    down = scenario("server without data", "b49", {})
    down["answers"] = {}
    return [
        scenario("charging", "b49", v49(), controls=C49),
        scenario("V2G and export", "b49", v49(ac=3000, bat=-1200, amb=4200, house=300), controls=C49),
        scenario("unplugged, idle", "b49", v49(ac=20, bat=-10, dc=0, ev=0, amb=0, house=30)),
        scenario("unplugged, charger draws", "b49", v49(ev=0, amb=-90)),
        scenario("car paused", "b49", v49(amb=-20), controls={**C49, "sma_b49/battery": applied("manual")}),
        scenario("direct charge session", "b49", v49(**direct), controls=C49),
        scenario("charger in error", "b49", v49(replug_required=1), controls=C49),
        scenario("no inverter output", "b49", v49(ac=None)),
        scenario("no battery reading", "b49", v49(bat=None, ac=1200)),
        scenario("no simulated house", "b49", v49(house=None)),
        scenario("no charger", "b49", v49(amb=None, ev=None)),
        scenario("nothing measured", "b49", {}, price=None, strategy=STOPPED),
        scenario("old measurements", "b49", v49(), ages={"sma_b49": 900, "signals_b49": 20, "ambibox_b49": 10}),
        scenario("fast mode", "b49", v49(), live=LIVE, controls=C49),
        down,
        scenario("charging", "b52", v52(), controls=C52, ocpp=OCPP),
        scenario("discharging, export", "b52", v52(grid=-30000, pv=95000, ess=-15000, dc=0), ocpp=OCPP,
                 controls={"sigen_b52_stack/ess": applied("manual", "discharge", 15000)}),
        scenario("no OCPP", "b52", v52(), controls=C52, ocpp=None),
        scenario("no OCPP nor AC reading", "b52", v52(ac=None), controls=C52, ocpp=None),
        scenario("OCPP without power, no car", "b52", v52(), controls=C52, ocpp=NO_CAR),
        scenario("battery from the site controller", "b52", v52(ess=None, cap=None), ocpp=OCPP),
        scenario("no grid meter", "b52", v52(grid=None), ocpp=OCPP),
        scenario("all idle", "b52", v52(grid=300, pv=100, ess=-800, dc=0, ac=0), ocpp=OCPP),
        scenario("nothing measured", "b52", {}, price=None, ocpp=None, strategy=STOPPED),
        scenario("old measurements", "b52", v52(), ages={"eniris_b52": 400, "sigen_b52_stack": 5}, ocpp=OCPP),
        scenario("fast mode", "b52", v52(), live=LIVE, controls=C52, ocpp=OCPP),
    ]


# ------------------------------------------------------------ the control page

APPLY, RESTORE = {"click": ".ems-icon--apply"}, {"click": ".ems-icon--del"}


def iso(seconds: int) -> str:
    return datetime.fromtimestamp(NOW + seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def queued(number: int, device: str, mode: str, params: dict[str, Any], at: int | None = None) -> dict[str, Any]:
    return {"id": number, "device": device, "mode": mode, "params": params, "status": "pending" if at else "done",
            "result": None if at else "ok", "execute_at": iso(at) if at else None, "created_at": iso(-60),
            "sent_at": None, "done_at": None}


def control_page(name: str, devices: dict[str, Any], target: str, latest: dict[str, tuple[float, str]],
                 setpoints: dict[str, Any] | None = None, commands: list[dict[str, Any]] = (),
                 steps: list[dict[str, Any]] = ()) -> dict[str, Any]:
    """The page opened on ``target`` (device/control), then ``steps`` done on it."""
    device = target.split("/")[0]
    rows = {channel: {"value": value, "unit": unit, "ts": iso(-20)} for channel, (value, unit) in latest.items()}
    series = {channel: [value * i / 10 for i in range(10)] for channel, (value, _) in latest.items()}
    answers = {
        "devices": devices, "latest": {"ok": True, "available": True, "ts": iso(-20), "data": {device: rows}},
        "setpoint": {"ok": True, "available": True, "ts": iso(-10), "setpoints": setpoints or {}},
        "schedule": {"ok": True, "commands": [c for c in commands if c["execute_at"]]},
        "history": {"ok": True, "commands": list(commands)},
        "series": {"ok": True, "available": True, "bucketSec": 180, "series": series,
                   "labels": [iso(180 * (i - 10)) for i in range(10)],
                   "units": {channel: unit for channel, (_, unit) in latest.items()}}}
    return {"name": name, "site": devices["site"], "now": NOW, "hash": f"#{target}", "answers": answers,
            "steps": list(steps)}


def build_control(b49: dict[str, Any], b52: dict[str, Any]) -> list[dict[str, Any]]:
    """Every sort of control the two sites have."""
    sma = {"battery_power": (1180.4, "W"), "battery_soc": (41, "%"), "ac_power": (2210, "W")}
    held = {"sma_b49": {"battery": {"command": "battery_charge", "mode": "charge", "params": {"power_w": 2500},
                                    "control": "battery", "expires_at": "", "note": "essai", "target_soc": 60}}}
    later = [queued(12, "sma_b49", "discharge", {"control": "battery", "value": 1500, "target_soc": 20}, 3600),
             queued(11, "sma_b49", "none", {"control": "battery"}, 7200),
             queued(10, "sma_b49", "limit", {"control": "pv", "value": 60})]
    auto = {"ambibox_b49": {"": {"command": "charge", "mode": "charge", "params": {"power_w": 6000}, "control": "",
                                 "expires_at": "", "note": "", "source": "script"}},
            "_strategy": {"state": "ok", "pilot": {"ambibox_b49": "auto", "sma_b49/battery": "manual"},
                          "conflicts": ["sma_b49/battery est en pilotage manuel — consigne « charge 900 » ignorée"]}}
    return [
        control_page("battery, held and planned", b49, "sma_b49/battery", sma, held, later, [APPLY, RESTORE]),
        control_page("battery, new value", b49, "sma_b49/battery", sma, steps=[
            {"set": ".ems-val", "value": "−1 240"}, APPLY, {"set": ".ems-val", "value": "0"}, APPLY,
            {"click": "#tl-add"}]),
        control_page("curtailment in %", b49, "sma_b49/pv", sma, steps=[{"set": ".ems-val", "value": "60"}, APPLY]),
        control_page("driven by the strategy", b49, "ambibox_b49", {
            "ac_power": (-5900, "W"), "vehicle_soc": (55, "%")}, auto),
        control_page("refused request", b49, "sma_b49/battery", sma, auto),
        control_page("zero is a setpoint", b52, "sigen_b52_dc_152/ev", {"dc_output_power": (7000, "W")},
                     steps=[{"set": ".ems-val", "value": "0"}, APPLY]),
        control_page("PV inverter", b52, "solaredge_b52_inv_1", {"ac_power": (12000, "W")}),
    ]
