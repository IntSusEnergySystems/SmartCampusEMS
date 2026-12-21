#!/usr/bin/env python3
"""Autel AC chargers (B52) — read-only Modbus status. Run on the Pi (Luhan) over SSH.

Never writes. The chargers ran in Autel *EMS mode* with Eniris SmartgridOne as
their Modbus master (docs/B52_autel_modbus.md); an Autel in EMS mode that no
master writes to offers the car 0 A — incident of 2026-12-14, same doc.

Identity is the SERIAL a charger reports (input 10100), never its IP (DHCP
moves it) nor its MAC (all ten changed MAC on 2026-12-14). Known MACs and the
Autel vendor prefixes only pick the candidates to ask; each candidate is then
asked its serial. Needs root (raw ARP, ``src/smartcampus_ems/arp.py``).

Run from the EMS folder (system python3 is enough):

    python3 scripts/autel.py status                  # one line per charger
    python3 scripts/autel.py status 10               # one charger (Borne number)
    python3 scripts/autel.py watch --every 10 10     # follow Borne 10 during a session

Firmware quirks handled here (verified 2026-10-06, PFA0002|1.05.29):
- an unmapped address answers with function code ``fc+1`` and exception code
  (``04 02`` for FC3), not ``fc|0x80`` — ``modbus.py`` sees a short payload;
- about one request in ten gets no reply at all — retried, not an outage;
- holding map B accepts one U32 field per request.
"""

from __future__ import annotations

import argparse
import os
import socket
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from smartcampus_ems import arp  # noqa: E402

UID = 1  # only unit id 1 answers (0 and 255 are ignored)
PORT = 502
TIMEOUT_S = 1.5
RETRIES = 4

# Borne number -> (serial = OCPP chargeBoxId, MACs seen, newest first).
# Since 2026-12-14 the units present Autel's own IEEE block 18:d7:93:6x; the
# ea:2a:58:69 addresses before were locally administered. Kept as hints only.
CHARGERS: dict[int, tuple[str, tuple[str, ...]]] = {
    1: ("AE9022H2GS8C00538D", ("18:d7:93:6b:d4:71", "ea:2a:58:69:34:46")),
    2: ("AE9022H2GS8C00625A", ("18:d7:93:6b:cc:45", "ea:2a:58:69:2e:42")),
    3: ("AE9022H2GS9C02286G", ("18:d7:93:6b:c9:b8", "ea:2a:58:69:2a:36")),
    4: ("AE9022H2GS9C02365E", ("18:d7:93:6b:e2:24", "ea:2a:58:69:42:2a")),
    5: ("AE9022H2GS9C021304", ("18:d7:93:6b:ef:45", "ea:2a:58:69:1e:4a")),
    6: ("AE9022H2GS8C00871D", ("18:d7:93:6b:cf:09", "ea:2a:58:69:12:36")),
    7: ("AE9022H2GS8C00751A", ("18:d7:93:6b:c3:7d", "ea:2a:58:69:0b:2e")),
    8: ("AE9022H2GS9C02357F", ("18:d7:93:6b:d4:c1", "ea:2a:58:69:33:36")),
    9: ("AE9022H2GS8C007105", ("18:d7:93:6b:c6:14", "ea:2a:58:69:29:1a")),
    10: ("AE9022H2GS8C00593E", ("ea:2a:58:69:10:2a",)),  # offline since 2026-12-03: new MAC unknown
}
# Any host whose MAC starts with one of these is asked its serial.
AUTEL_MAC_PREFIXES = ("18:d7:93:6", "ea:2a:58:69")


STATE = (
    "Available", "Preparing", "Preparing-EV", "Charging", "SuspendedEV", "SuspendedEVSE",
    "Finishing", "Reserved", "Unavailable", "Unavailable-FW", "Faulted", "Unavailable-Obj",
)

_tid = 0


class NoReply(Exception):
    pass


def _exchange(ip: str, pdu: bytes) -> bytes | None:
    """One Modbus TCP request → the reply PDU (function code first), or None on
    a silent drop. Retries are the caller's."""
    global _tid
    _tid = (_tid + 1) & 0xFFFF
    try:
        with socket.create_connection((ip, PORT), TIMEOUT_S) as sock:
            sock.settimeout(TIMEOUT_S)
            sock.sendall(struct.pack(">HHHB", _tid, 0, len(pdu) + 1, UID) + pdu)
            head = sock.recv(7)
            if len(head) < 7:
                return None
            length = struct.unpack(">H", head[4:6])[0]
            body = b""
            while len(body) < length - 1:
                chunk = sock.recv(length - 1 - len(body))
                if not chunk:
                    break
                body += chunk
    except socket.timeout:
        return None
    return body or None


def _read(ip: str, func: int, addr: int, count: int) -> tuple[int, ...] | str:
    """Registers, or ``"exc N"`` for an exception reply. Retries silent drops."""
    for _ in range(RETRIES):
        body = _exchange(ip, struct.pack(">BHH", func, addr, count))
        if body is None:
            continue
        if body[0] != func:
            return f"exc {body[-1]}"
        data = body[2:2 + body[1]]
        return struct.unpack(">" + "H" * (len(data) // 2), data)
    raise NoReply(f"{ip} FC{func} @{addr}: no reply x{RETRIES}")


def _u32(r: tuple[int, ...], i: int) -> int:
    return (r[i] << 16) | r[i + 1]


def _watts(regs: tuple[int, ...] | str) -> str:
    if isinstance(regs, str):
        return regs
    v = _u32(regs, 0)
    return "none" if v == 0xFFFFFFFF else f"{v}"


def serial_at(ip: str) -> str | None:
    """The serial the unit at ``ip`` reports (input 10100, 32 ASCII bytes), or
    None if it is not an Autel / does not answer."""
    try:
        regs = _read(ip, 4, 10100, 16)
    except (OSError, NoReply):
        return None
    if isinstance(regs, str):
        return None
    raw = b"".join(struct.pack(">H", r) for r in regs)
    return raw.rstrip(b"\0").decode("ascii", errors="replace").strip() or None


def is_autel_mac(mac: str) -> bool:
    mac = mac.lower()
    return any(mac.startswith(p) for p in AUTEL_MAC_PREFIXES)


def candidates(neighbours: dict[str, str]) -> list[str]:
    """IPs worth asking for a serial: known charger MACs first, then any other
    host with an Autel vendor prefix (a unit that changed MAC again)."""
    known = {m.lower() for _, macs in CHARGERS.values() for m in macs}
    first = [ip for mac, ip in neighbours.items() if mac.lower() in known]
    rest = [ip for mac, ip in neighbours.items() if mac.lower() not in known and is_autel_mac(mac)]
    return first + [ip for ip in rest if ip not in first]


def discover(numbers: list[int]) -> tuple[dict[int, str | None], dict[str, str]]:
    """Borne -> IP, every one confirmed by the serial it reports; plus any
    Autel-looking unit whose serial is not in CHARGERS (``{ip: serial}``)."""
    wanted = {CHARGERS[n][0]: n for n in numbers}
    by_serial: dict[str, str] = {}
    for ip in candidates(arp.sweep(hint_ip="10.0.0.1", timeout=2.0)):
        sn = serial_at(ip)
        if sn:
            by_serial.setdefault(sn, ip)
        if all(s in by_serial for s in wanted):
            break
    all_serials = {s for s, _ in CHARGERS.values()}
    strangers = {ip: sn for sn, ip in by_serial.items() if sn not in all_serials}
    return {n: by_serial.get(CHARGERS[n][0]) for n in numbers}, strangers


def snapshot(ip: str) -> str:
    g = _read(ip, 3, 0, 5)                 # limit mode, link, comm timeout, slave id, confirm
    st = _read(ip, 4, 10000, 27)           # connector-0 state + per-phase U / I / P
    lim0 = _read(ip, 3, 20000, 2)          # connector 0 power limit (W; 0 = none)
    # Connector 1: P limit, I limit, offline P, offline I. One U32 per request —
    # a block read across several fields is refused with exception 2.
    plim1, ilim1, poff1, ioff1 = (_read(ip, 3, a, 2) for a in (21000, 21002, 21004, 21006))
    s = f"{ip:11s} "
    if isinstance(st, tuple):
        state = STATE[st[0]] if st[0] < len(STATE) else str(st[0])
        i123 = "/".join(f"{_u32(st, k) / 100:.1f}" for k in (15, 17, 19))
        p123 = _u32(st, 21) + _u32(st, 23) + _u32(st, 25)
        s += f"{state:13s} P={p123:5d} W  I={i123} A  "
    else:
        s += f"state {st}  "
    ilim = f"{_u32(ilim1, 0) / 100:.2f}" if isinstance(ilim1, tuple) else ilim1
    ioff = f"{_u32(ioff1, 0) / 100:.2f}" if isinstance(ioff1, tuple) else ioff1
    s += (f"Plim c0={_watts(lim0)} c1={_watts(plim1)} W  Ilim c1={ilim} A  "
          f"offline P={_watts(poff1)} W I={ioff} A  ")
    if isinstance(g, tuple):
        s += f"[{'power' if g[0] == 0 else 'current'} mode, timeout {g[2]} s]"
    return s


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=("status", "watch"))
    ap.add_argument("borne", nargs="*", type=int, help="Borne numbers (default: all ten)")
    ap.add_argument("--every", type=float, default=10.0, help="watch period, s")
    args = ap.parse_intermixed_args()
    numbers = args.borne or sorted(CHARGERS)
    ips, strangers = discover(numbers)
    for ip, sn in strangers.items():
        print(f"note: {ip} is an Autel with unknown serial {sn} — add it to CHARGERS")
    while True:
        for n in numbers:
            prefix = f"{time.strftime('%H:%M:%S')} Borne {n:2d} …{CHARGERS[n][0][-4:]} "
            if not ips[n]:
                print(prefix + "not found on the LAN (no unit reports this serial)")
                continue
            try:
                print(prefix + snapshot(ips[n]), flush=True)
            except (OSError, NoReply) as exc:
                print(prefix + f"{ips[n]:11s} {exc}", flush=True)
        if args.cmd == "status":
            break
        time.sleep(args.every)


if __name__ == "__main__":
    main()
