#!/usr/bin/env python3
"""Direct SMA inverter control — run on the Pi over SSH.

Talks Modbus straight to the inverter. No venv, no server, no MQTT, no MySQL.
Reuses the stdlib Modbus I/O in ``src/smartcampus_ems/modbus.py``; the canonical
register sequences live in
``src/smartcampus_ems/drivers/sma_tripower.py`` (kept in sync manually).

Run from the EMS folder (system python3 is enough):

    python3 scripts/sma.py status
    python3 scripts/sma.py charge 0            # one-shot: cap charge at 0 W
    python3 scripts/sma.py charge 0 --hold     # hold until Ctrl-C, then auto-restore
    python3 scripts/sma.py charge 1000 --hold
    python3 scripts/sma.py discharge 2000 --hold
    python3 scripts/sma.py limit 40            # manual % power limit (sticky)
    python3 scripts/sma.py restore             # back to normal operation

⚠ Disable Eniris control of this inverter first — otherwise it wins the
setpoint race within seconds and your setpoint is ignored (verified B49).
Verify with ``status`` that the measured power actually follows the setpoint.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from smartcampus_ems import modbus  # noqa: E402

IP = "10.0.0.41"
UID = 3
PORT = 502
REFRESH_S = 30

HEALTH = {35: "Fault", 303: "Off", 307: "Ok", 455: "Warning"}
RELAY = {51: "Closed", 311: "Open"}
WMOD = {303: "Off", 1077: "Manual W", 1078: "Manual %", 1079: "External"}


def w(addr: int, value: int) -> None:
    modbus.write_u32(IP, UID, addr, value, port=PORT)


def external_active(power_w: int) -> None:
    """External active-power setpoint (export target, watts)."""
    w(40210, 1079)   # WMod = External
    w(40915, 5000)   # WMax = 5 kW nameplate
    w(40151, 802)    # WCtlComAct = Active (WO)
    w(44427, 802)
    w(40149, power_w)  # WSpt (WO)
    w(44425, power_w)


def charge_limit(power_w: int) -> None:
    """CmpBMS.BatChaMaxW — max battery charge power (WO)."""
    if not 0 <= power_w <= 7500:
        raise SystemExit("charge power must be 0..7500 W")
    w(40795, power_w)
    w(44433, power_w)


def do_charge(power_w: int) -> str:
    charge_limit(power_w)
    external_active(0)
    return f"battery charge cap = {power_w} W (BatChaMaxW + external AC=0 W)"


def do_discharge(power_w: int) -> str:
    if power_w <= 0:
        raise SystemExit("discharge power must be > 0 W")
    external_active(power_w)
    return f"external discharge/export setpoint = {power_w} W"


def do_limit(percent: int) -> str:
    if not 0 <= percent <= 100:
        raise SystemExit("limit percent must be 0..100")
    w(40210, 1078)   # WMod = Manual %
    w(40214, percent)
    w(40915, 5000)
    return f"manual power limit = {percent} %"


def do_restore() -> str:
    w(40210, 1078)   # Manual %
    w(40214, 100)
    w(40915, 5000)
    charge_limit(7500)
    return "restored manual 100% / WMax=5000 W / BatChaMaxW=7500 W"


def _val(addr: int) -> int:
    v = modbus.val32(modbus.read_holding(IP, UID, addr, 2, port=PORT))
    return -1 if v == -1 else v


def _s32(addr: int) -> int:
    return modbus.s32_fix0(modbus.read_holding(IP, UID, addr, 2, port=PORT))


def _tag(addr: int) -> int:
    return modbus.tag(modbus.read_holding(IP, UID, addr, 2, port=PORT))


def status() -> None:
    h = _tag(32385)
    relay = _tag(30217)
    wmod = _tag(40210)
    print(time.strftime("%F %T"))
    print(f"Health {HEALTH.get(h, h)}  | relay {RELAY.get(relay, relay)}  | WMod {WMOD.get(wmod, wmod)}")
    print(f"WMax   {_val(40915)} W")
    print(f"AC     {_s32(30775)} W  (30775)")
    print(f"DC A/B {_s32(30773)} / {_s32(30961)} W")
    print(f"SOC    {_val(30845)} %  | daily yield {_val(30535)} Wh")
    print(f"Batt   charge {_val(31393)} W  | discharge {_val(31395)} W")
    print(f"Grid V {_val(30783) * 0.01:.0f} / {_val(30785) * 0.01:.0f} / {_val(30787) * 0.01:.0f}"
          f"  | {_val(30803) * 0.01:.2f} Hz  | {_val(30953) * 0.1:.1f} °C")


def run_held(apply, label: str) -> None:
    """Re-apply a setpoint every REFRESH_S until Ctrl-C/disconnect, then restore."""
    stop = False

    def on_signal(signum, _frame):
        nonlocal stop
        stop = True

    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, on_signal)

    print(f"[hold] {label} — refreshing every {REFRESH_S}s (Ctrl-C to restore & exit)")
    while not stop:
        print(f"[apply] {label}  ({time.strftime('%T')})")
        apply()
        for _ in range(REFRESH_S):
            if stop:
                break
            time.sleep(1)
    print("[restore]", do_restore())


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cmd", choices=["status", "charge", "discharge", "limit", "restore"])
    p.add_argument("value", nargs="?", type=int, help="watts (charge/discharge) or percent (limit)")
    p.add_argument("--hold", action="store_true", help="re-send every 30s until Ctrl-C, then auto-restore")
    args = p.parse_args(argv)

    if args.cmd == "status":
        status()
        return 0
    if args.cmd == "restore":
        print(do_restore())
        return 0

    if args.value is None:
        p.error(f"{args.cmd} requires a value")
    if args.cmd == "charge":
        label, apply = do_charge(args.value), lambda: do_charge(args.value)
    elif args.cmd == "discharge":
        label, apply = do_discharge(args.value), lambda: do_discharge(args.value)
    else:
        label, apply = do_limit(args.value), lambda: do_limit(args.value)

    if args.hold:
        run_held(apply, label)
    else:
        print(apply())
        print("(one-shot; add --hold to keep it active and auto-restore on exit)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
