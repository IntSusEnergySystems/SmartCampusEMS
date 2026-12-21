"""MAC -> IPv4 resolver via raw ARP (stdlib only; needs root / CAP_NET_RAW).

DHCP devices on the lab LANs change address across power cuts (the B49 SigenStor
has moved .153 -> .150 -> .152). Identifying them by MAC and resolving the
current IP at runtime keeps the collector off the hardcoded-IP treadmill. This
module is the discovery half: it sends ARP requests for every host on the local
subnet on a raw ``AF_PACKET`` socket and returns the IP whose reply source MAC
matches. ARP is layer-2, so a target answers even if it ignores ICMP or has no
open TCP port — unlike a ping sweep, no host needs to speak IP back to us.

The collector wires this into device config: a ``mac:`` field on a device makes
its IP auto-resolved at startup and re-resolved when reads go silent
(``EMS/src/smartcampus_ems/collector.py``). See ``docs/B49_sigen_modbus.md``.
"""

from __future__ import annotations

import fcntl
import logging
import socket
import struct
import time

log = logging.getLogger(__name__)

_ETH_P_ARP = 0x0806
_ARP_HW_ETHER = 1
_ARP_OP_REQUEST = 1
_ARP_OP_REPLY = 2
_BCAST_MAC = b"\xff" * 6
_ZERO_MAC = b"\x00" * 6

# Linux iface ioctls.
_SIOCGIFHWADDR = 0x8927
_SIOCGIFADDR = 0x8915
_SIOCGIFNETMASK = 0x891B


def _ifnames() -> list[str]:
    """Up, non-loopback interface names (from /proc/net/dev)."""
    out: list[str] = []
    try:
        with open("/proc/net/dev", encoding="utf-8") as fh:
            for line in fh.readlines()[2:]:
                name = line.split(":", 1)[0].strip()
                if name and not name.startswith("lo"):
                    out.append(name)
    except OSError:
        pass
    return out


def _ioctl_mac(iface: str) -> bytes | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            data = fcntl.ioctl(s.fileno(), _SIOCGIFHWADDR, struct.pack("256s", iface.encode()[:15]))
        return bytes(data[18:24])
    except OSError:
        return None


def _iface_ipv4(iface: str, cmd: int) -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            data = fcntl.ioctl(s.fileno(), cmd, struct.pack("256s", iface.encode()[:15]))
        return socket.inet_ntoa(data[20:24])
    except OSError:
        return None


class Iface:
    """A discovered LAN interface: name, own MAC, own IPv4, netmask."""

    __slots__ = ("name", "mac", "ip", "netmask")

    def __init__(self, name: str, mac: bytes, ip: str, netmask: str) -> None:
        self.name = name
        self.mac = mac
        self.ip = ip
        self.netmask = netmask

    @property
    def network(self) -> int:
        return _ip_to_int(self.ip) & _mask_to_int(self.netmask)

    @property
    def host_count(self) -> int:
        return (~_mask_to_int(self.netmask)) & 0xFFFFFFFF

    def contains(self, ip: str) -> bool:
        return (_ip_to_int(ip) & _mask_to_int(self.netmask)) == self.network


def _ip_to_int(ip: str) -> int:
    return struct.unpack("!I", socket.inet_aton(ip))[0]


def _mask_to_int(mask: str) -> int:
    return struct.unpack("!I", socket.inet_aton(mask))[0]


def list_lan_ifaces() -> list[Iface]:
    """All non-loopback interfaces carrying an IPv4 address."""
    out: list[Iface] = []
    for name in _ifnames():
        ip = _iface_ipv4(name, _SIOCGIFADDR)
        if not ip or ip.startswith("127."):
            continue
        mac = _ioctl_mac(name)
        if not mac:
            continue
        netmask = _iface_ipv4(name, _SIOCGIFNETMASK) or "255.255.255.0"
        out.append(Iface(name, mac, ip, netmask))
    return out


def select_iface(hint_ip: str | None = None) -> Iface | None:
    """Pick the LAN interface to sweep.

    If ``hint_ip`` is given (e.g. the device's last known IP), prefer the
    interface whose subnet contains it; otherwise fall back to the first LAN
    interface — good enough for a single-LAN Pi.
    """
    ifaces = list_lan_ifaces()
    if not ifaces:
        return None
    if hint_ip:
        for ifc in ifaces:
            if ifc.contains(hint_ip):
                return ifc
    return ifaces[0]


def _parse_mac(mac: str) -> bytes:
    cleaned = mac.strip().replace("-", ":").lower()
    parts = cleaned.split(":")
    if len(parts) != 6 or any(len(p) != 2 for p in parts):
        raise ValueError(f"bad MAC address: {mac!r}")
    return bytes(int(p, 16) for p in parts)


def _arp_request(src_mac: bytes, src_ip: str, target_ip: str) -> bytes:
    eth = _BCAST_MAC + src_mac + struct.pack("!H", _ETH_P_ARP)
    arp = struct.pack("!HHBBH", _ARP_HW_ETHER, 0x0800, 6, 4, _ARP_OP_REQUEST)
    arp += src_mac + socket.inet_aton(src_ip) + _ZERO_MAC + socket.inet_aton(target_ip)
    return eth + arp


def resolve_mac(
    mac: str,
    *,
    hint_ip: str | None = None,
    iface: str | None = None,
    timeout: float = 1.0,
) -> str | None:
    """Resolve a single hardware MAC to its current IPv4 on the LAN (convenience
    wrapper around :func:`resolve_macs`). Returns the IP or ``None``.
    """
    return resolve_macs([mac], hint_ip=hint_ip, iface=iface, timeout=timeout).get(mac.lower())


def resolve_macs(
    macs: list[str],
    *,
    hint_ip: str | None = None,
    iface: str | None = None,
    timeout: float = 1.0,
) -> dict[str, str]:
    """Resolve several MACs to their current IPv4 in a single ARP sweep.

    Sends ARP requests for every host on the local subnet once, then collects
    replies and matches each against the requested MAC set. One sweep for many
    MACs is both faster and more reliable than sweeping per device (warm cache,
    single timeout window). Returns ``{mac_lowercased: ip}`` for those that
    answered within ``timeout`` seconds.

    Needs root/CAP_NET_RAW (AF_PACKET). ``hint_ip`` selects the interface when
    several are present; ``iface`` overrides selection explicitly.
    """
    wanted: dict[bytes, str] = {}
    for m in macs:
        parsed = _parse_mac(m)
        wanted[parsed] = parsed.hex(":")
    if not wanted:
        return {}
    return _sweep(wanted, hint_ip=hint_ip, iface=iface, timeout=timeout)


def sweep(
    *,
    hint_ip: str | None = None,
    iface: str | None = None,
    timeout: float = 1.5,
) -> dict[str, str]:
    """Every host that answers ARP on the local subnet: ``{mac_lowercased: ip}``.

    For finding devices whose MAC is not known in advance — the B52 Autel
    chargers switched to new MAC addresses on 2026-12-14
    (``docs/B52_autel_modbus.md``), so ``scripts/autel.py`` matches them by
    vendor prefix and then by the serial number they report over Modbus.
    Waits the full ``timeout`` (there is no "all found" to stop early on).
    """
    return _sweep(None, hint_ip=hint_ip, iface=iface, timeout=timeout)


def _sweep(
    wanted: dict[bytes, str] | None,
    *,
    hint_ip: str | None,
    iface: str | None,
    timeout: float,
) -> dict[str, str]:
    """One ARP sweep of the subnet. ``wanted`` = the MACs to match (stops once
    all answered); ``None`` = collect every reply until ``timeout``."""
    if iface:
        ifc = None
        for cand in list_lan_ifaces():
            if cand.name == iface:
                ifc = cand
                break
        if not ifc:
            log.warning("arp: requested iface %s not found / has no IPv4", iface)
            return {}
    else:
        ifc = select_iface(hint_ip)
    if not ifc:
        log.warning("arp: no LAN interface with an IPv4 address found")
        return {}

    hosts = [
        socket.inet_ntoa(struct.pack("!I", ifc.network + i))
        for i in range(1, ifc.host_count)  # skip network address; broadcast excluded
    ]

    try:
        s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(_ETH_P_ARP))
    except (PermissionError, OSError) as exc:
        log.warning("arp: cannot open AF_PACKET socket (need root/CAP_NET_RAW): %s", exc)
        return {}
    found: dict[str, str] = {}
    try:
        s.bind((ifc.name, 0))
        # Enlarge the receive buffer: a /24 burst can trigger dozens of
        # near-simultaneous replies, and the default SO_RCVBUF may drop some.
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 18)  # 256 KiB
        except OSError:
            pass

        def blast() -> None:
            for ip in hosts:
                try:
                    s.send(_arp_request(ifc.mac, ifc.ip, ip))
                except OSError:
                    pass

        eth_arp = struct.pack("!H", _ETH_P_ARP)
        deadline = time.monotonic() + timeout
        # Initial burst + one retransmit partway through: a device that missed
        # or dropped the first request gets a second chance (ARP is unreliable).
        send_at = [time.monotonic(), time.monotonic() + timeout * 0.45]
        sent = 0
        while (wanted is None or len(found) < len(wanted)) and time.monotonic() < deadline:
            now = time.monotonic()
            while sent < len(send_at) and now >= send_at[sent]:
                blast()
                sent += 1
            s.settimeout(max(0.05, min(deadline - now, 0.15)))
            try:
                frame = s.recv(64)
            except (socket.timeout, OSError):
                continue
            if len(frame) < 42 or frame[12:14] != eth_arp:
                continue
            if struct.unpack("!H", frame[20:22])[0] != _ARP_OP_REPLY:
                continue
            sha = frame[22:28]
            label = sha.hex(":") if wanted is None else wanted.get(sha)
            if label and label not in found:
                found[label] = socket.inet_ntoa(frame[28:32])
    finally:
        s.close()
    return found
