#!/usr/bin/env python3
"""Direct Ambibox ambiCHARGE control — run on the Pi over SSH.

Talks Modbus TCP to the wallbox — found by its MAC (DHCP; AMBIBOX_IP=… forces
an address). No venv, no server, no MQTT.
Reuses ``src/smartcampus_ems/modbus.py`` and the same word-order detection as
the EMS driver.

Run from the EMS folder (system python3 is enough):

    python3 scripts/ambibox.py status
    python3 scripts/ambibox.py charge 5000 --hold     # Ctrl-C writes 0
    python3 scripts/ambibox.py discharge 3000 --hold
    python3 scripts/ambibox.py wake
    python3 scripts/ambibox.py restore

⚠ Stop **manual charge** in the sid-os web UI first. ``target_power`` times
out in ~8 s — ``--hold`` rewrites every 2 s. From Paused, a charge-only
setpoint may not restart the session; ``wake`` (or a discharge setpoint) does.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from smartcampus_ems import modbus  # noqa: E402

IP = "10.0.0.151"          # last resort; the wallbox is on DHCP (.154 on 2026-11-26)
MAC = "00:01:87:35:0f:57"  # what the collector resolves it by (devices.b49.yaml)
UID = 1
PORT = 502
IN = 4000
HOLD = 3000
REFRESH_S = 2

EVSE = (
    "Setup",
    "Auth",
    "ParamDisc",
    "CableChk",
    "PreChg",
    "ChargeLoop",
    "PostChg",
    "Paused",
    "Stopped",
    "Error",
)


def _resolve_ip() -> str:
    """The wallbox's current address: AMBIBOX_IP, else the kernel neighbour
    table, else an ARP sweep (root), else the old fixed IP. It moved .151 →
    .154 with DHCP and this script kept knocking at .151 ("No route to host")
    while the collector, which finds it by MAC, never noticed."""
    env = os.environ.get("AMBIBOX_IP", "").strip()
    if env:
        return env
    try:
        with open("/proc/net/arp", encoding="ascii") as fh:
            for line in fh.readlines()[1:]:
                f = line.split()
                if len(f) >= 4 and f[3].lower() == MAC and f[2] != "0x0":
                    return f[0]
    except OSError:
        pass
    try:
        from smartcampus_ems import arp

        found = arp.resolve_mac(MAC, hint_ip=IP)
        if found:
            return found
    except Exception:  # no root / no raw socket: fall through
        pass
    return IP


def _order_and_input() -> tuple[str, tuple[int, ...]]:
    regs = modbus.read_input(IP, UID, IN, 104, port=PORT)
    return modbus.detect_ambibox_word_order(regs), regs


def _write_i32(addr: int, value: int, order: str) -> None:
    words = modbus.pack_i32_word_order(value, order)
    modbus.write_multiple(IP, UID, addr, words, port=PORT)


def _write_u32(addr: int, value: int, order: str) -> None:
    import struct

    hi, lo = struct.unpack(">HH", struct.pack(">I", value & 0xFFFFFFFF))
    words = (lo, hi) if order == "cdab" else (hi, lo)
    modbus.write_multiple(IP, UID, addr, words, port=PORT)


def do_charge(power_w: int, order: str) -> str:
    watts = -abs(power_w)
    _write_i32(HOLD, watts, order)
    return f"target_power = {watts} W (charge)"


def do_discharge(power_w: int, order: str) -> str:
    watts = abs(power_w)
    _write_i32(HOLD, watts, order)
    return f"target_power = {watts} W (discharge)"


def do_wake(order: str) -> str:
    _write_u32(HOLD + 2, 1, order)
    return "wake_up = 1"


def do_restore(order: str) -> str:
    _write_i32(HOLD, 0, order)
    return "target_power = 0 W (released)"


def status() -> None:
    order, regs = _order_and_input()
    hold = modbus.read_holding(IP, UID, HOLD, 4, port=PORT)
    st = modbus.u32_word_order(regs, 82, order)
    ev = modbus.u32_word_order(regs, 84, order)
    print(time.strftime("%F %T"), "@", IP)
    print(f"Word order  {order}")
    print(f"Session     {EVSE[st] if st < len(EVSE) else st}  | EV {'connected' if ev else 'absent'}")
    if st == 5 and ev:
        # docs/V2G_charging.md §2 — the only way to tell the two kinds apart
        direct = all(modbus.i32_word_order(regs, off, order) == 0 for off in (92, 94, 68))
        print("Kind        " + ("DIRECT charge — target_power stored and IGNORED; "
                                "set the car's charging mode to bidirectional, then replug"
                                if direct else "bidirectional (BPT)"))
    print(f"AC power    {modbus.i32_word_order(regs, 18, order)} W   (− charge / + discharge)")
    print(f"Target      {modbus.i32_word_order(hold, 0, order)} W")
    print(f"SoC         {modbus.f32_word_order(regs, 54, order):.1f} %")
    print(
        "I L1/L2/L3  "
        f"{modbus.f32_word_order(regs, 4, order):.1f} / "
        f"{modbus.f32_word_order(regs, 6, order):.1f} / "
        f"{modbus.f32_word_order(regs, 8, order):.1f} A"
    )
    print(
        "U L1/L2/L3  "
        f"{modbus.f32_word_order(regs, 12, order):.0f} / "
        f"{modbus.f32_word_order(regs, 14, order):.0f} / "
        f"{modbus.f32_word_order(regs, 16, order):.0f} V"
    )
    print(
        f"DC          {modbus.f32_word_order(regs, 30, order):.0f} V  "
        f"{modbus.f32_word_order(regs, 32, order):.1f} A"
    )
    print(
        f"Energy      session {modbus.f32_word_order(regs, 98, order):.0f} Wh  | "
        f"import {modbus.f32_word_order(regs, 26, order):.0f} Wh  | "
        f"export {modbus.f32_word_order(regs, 28, order):.0f} Wh"
    )


def run_held(apply, restore, label: str) -> None:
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
    print("[restore]", restore())


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cmd", choices=["status", "charge", "discharge", "wake", "restore"])
    p.add_argument("value", nargs="?", type=int, help="watts (charge/discharge)")
    p.add_argument("--hold", action="store_true", help="re-send every 2s until Ctrl-C, then write 0")
    args = p.parse_args(argv)
    global IP
    IP = _resolve_ip()

    if args.cmd == "status":
        status()
        return 0

    order, _ = _order_and_input()
    if args.cmd == "restore":
        print(do_restore(order))
        return 0
    if args.cmd == "wake":
        print(do_wake(order))
        return 0

    if args.value is None:
        p.error(f"{args.cmd} requires a value in watts")

    def apply_charge():
        return do_charge(args.value, order)

    def apply_discharge():
        return do_discharge(args.value, order)

    apply = apply_charge if args.cmd == "charge" else apply_discharge
    label = apply()
    if args.hold:
        run_held(apply, lambda: do_restore(order), label)
    else:
        print(label)
        print("(one-shot; dies in ~8 s — add --hold to keep it alive)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
