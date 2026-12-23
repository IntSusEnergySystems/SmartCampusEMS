"""The situations in which both overview pages are drawn (tests/test_web_pages.py):
what each server answer contains. Site names are fine here: these are the two
sites of config/."""

from __future__ import annotations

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
