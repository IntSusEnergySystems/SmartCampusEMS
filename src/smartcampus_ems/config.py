"""Load YAML configuration and device registry."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from smartcampus_ems.alerts import AlertRule, parse_alert_rules
from smartcampus_ems.roles import check_roles, parse_roles
from smartcampus_ems.thermostats import ThermostatConfig, parse_thermostats


def ems_root() -> Path:
    """Return EMS installation root (directory containing config/)."""
    env = os.environ.get("SMARTCAMPUS_EMS_ROOT")
    if env:
        return Path(env).resolve()
    # EMS/src/smartcampus_ems/config.py -> EMS/
    return Path(__file__).resolve().parents[2]


@dataclass
class MqttConfig:
    host: str
    port: int = 8883
    username: str = ""
    password: str = ""
    tls: bool = True
    ca: str | None = None


@dataclass
class SshFallbackConfig:
    enabled: bool = False
    host: str = ""
    user: str = ""
    remote_path: str = "/var/lib/smartcampus/ems-ingest/spool.jsonl"


@dataclass
class SpoolConfig:
    path: str = "data/spool.sqlite"


@dataclass
class StrategyConfig:
    """Site strategy script (``docs/ems_strategy.md``).

    ``enabled: false`` (the default) is the master off-switch: no script is
    loaded, no pilot file is read, and the EMS behaves exactly as it did
    before the feature existed.
    """

    enabled: bool = False
    # Script file on the EMS host. Default: data/strategy.<site>.py — kept in
    # data/ so it survives an rsync deploy (which --deletes everything else).
    path: Path = field(default_factory=Path)
    # Pilot map (which controls the script may drive). Missing = all manual.
    pilot_path: Path = field(default_factory=Path)
    # Per-cycle time budget for step(); past it the cycle is abandoned.
    timeout_s: float = 5.0
    # Consecutive failures before the strategy is suspended (auto controls
    # released, alert raised).
    max_errors: int = 3
    # Cycle length while the strategy runs; None = the global poll_interval_s.
    poll_interval_s: float | None = None
    # Bounds for ems.set_interval() — the script may not go outside them.
    min_interval_s: float = 2.0
    max_interval_s: float = 900.0
    # Log ring buffer served to the web script console.
    log_lines: int = 120


@dataclass
class DeviceConfig:
    dkey: str
    type: str
    enabled: bool
    ip: str
    port: int = 502
    unit_id: int = 1
    site: str = ""
    channels: str | list[str] = "all"
    # Optional hardware MAC. When set, the collector resolves it to the device's
    # current IPv4 at startup (and again if reads go silent) via raw ARP — so a
    # DHCP lease change no longer blanks telemetry. See smartcampus_ems.arp.
    mac: str | None = None
    # Driver-specific config block (e.g. the Eniris REST driver reads
    # site_node_id / database / fields / credentials_file from here).
    eniris: dict[str, Any] = field(default_factory=dict)
    # Ambibox connector index (1…10). Ignored by other drivers.
    connector: int = 1
    # Override the global setpoint_refresh_s for this device (Ambibox needs ~2 s).
    setpoint_refresh_s: float | None = None
    # Optional Modbus/HTTP timeout (SolarEdge uses 3 s so a missing follower
    # does not stall the whole poll). None = driver default.
    timeout_s: float | None = None
    # Short name used in alert messages ({names}); falls back to dkey.
    label: str = ""
    # Web control interface items (slider / SoC stop target / action buttons),
    # read by /control/ via control/api.php. Only interpreted there — the
    # collector only uses `soc.channel` to watch the stop condition.
    control: dict[str, Any] = field(default_factory=dict)
    # Register map of a `type: modbus_map` device (drivers/modbus_map.py).
    map: str | None = None
    # Per-device driver options, free-form. Used when one hardware family
    # needs different register behaviour per site, e.g. Sigen
    # `ess_setpoint: limit` (a Sigenstack drives the ESS through the
    # 40032/40034 limit registers, Eniris-style, instead of the 40001
    # fixed target) and SolarEdge `limit_register` (power-limit holding
    # register when a site exposes PV curtailment).
    options: dict[str, Any] = field(default_factory=dict)
    # Polled every few seconds during a burst — the short fast window that
    # follows a command on the device or an OCPP session start/stop
    # (docs/realtime.md). Only acted upon when `realtime` is on.
    burst: bool = False
    # Name of the RS485 line behind a Modbus gateway. Devices with the same
    # name are read one after the other. None = one bus per address.
    bus: str | None = None
    # Read this device at most every interval_s, for slow or fragile devices.
    # None = every poll cycle. A burst reads it anyway.
    interval_s: float | None = None
    # What the device is for the site, and the meter it sits behind (roles.py).
    roles: tuple[str, ...] = ()
    parent: str | None = None
    # Copy of the site's `realtime` switch, so a driver can tell (Sigen block
    # reads). False keeps every driver exactly as before.
    realtime: bool = False


@dataclass
class AggregateSource:
    device: str
    channel: str
    # Coefficient applied to this term (+1 default, −1 to subtract — e.g. the
    # building-demand residual subtracts battery charge and charger power).
    sign: int = 1
    # True → if this source produced no value this cycle, the whole aggregate
    # is published as null (absent ≠ 0 for essential inputs like the TGBT
    # meters). False (default) → missing sources are skipped, so redundant
    # sums (e.g. PV over 3 inverters, one tripped) stay the sum of whatever
    # is still answering.
    required: bool = False


@dataclass
class AggregateConfig:
    """Cross-device derived channel published into a virtual aggregate device.

    e.g. charger_dc = Σ dc_output_power of the five DC chargers — the Eniris
    controller does not see the locally-modbus'd DC chargers, so the collector
    sums them itself each cycle (`aggregates:` of the registry).
    """

    target_device: str
    target_channel: str
    sources: list[AggregateSource]
    compute: str = "sum"
    unit: str = ""
    role: str | None = None
    label: str = ""


# Where the readings go and the commands come from: a broker, or this computer.
TRANSPORTS = ("mqtt", "local")


@dataclass
class AppConfig:
    site: str
    poll_interval_s: int
    setpoint_refresh_s: int
    devices: list[DeviceConfig]
    mqtt: MqttConfig
    ssh_fallback: SshFallbackConfig = field(default_factory=SshFallbackConfig)
    spool: SpoolConfig = field(default_factory=SpoolConfig)
    override_path: Path = field(default_factory=Path)
    alerts_path: Path = field(default_factory=Path)
    config_path: Path = field(default_factory=Path)
    aggregates: list[AggregateConfig] = field(default_factory=list)
    alerts: list[AlertRule] = field(default_factory=list)
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    # Raw `signals:` block (external variables — day-ahead prices, …). Parsed
    # by smartcampus_ems.signals; kept raw here so adding a signal needs no
    # config.py change.
    signals: dict[str, Any] = field(default_factory=dict)
    # How often telemetry is PUBLISHED, decoupled from how often devices are
    # POLLED: a strategy may drive the loop at 2 s without multiplying the
    # database write rate by 30. None → publish every poll (previous
    # behaviour, and what the default 60 s config does).
    telemetry_interval_s: float | None = None
    # The safety switch of the faster paths (docs/realtime.md): bursts, Sigen
    # block reads, non-blocking command feedback. False (the default) = the
    # EMS exactly as it was before the switch existed.
    realtime: bool = False
    # Local file with the current state, for the `ems-top` console (snapshot.py,
    # docs/ems_top.md). None (the default) = not written.
    snapshot_path: Path | None = None
    # One of TRANSPORTS. "local": SQLite files in data/ (local_store.py), no `mqtt:`.
    transport: str = "mqtt"
    # Room thermostats, calculated only (thermostats.py). None = the site has none.
    thermostats: ThermostatConfig | None = None
    # Pages the site brings itself, in its pages/ folder (status_page.py), in the order of
    # the menu: "rooms.html" or "docs/" (a folder), title.
    pages: tuple[tuple[str, str], ...] = ()
    # Public names of the local pages, behind an HTTPS proxy, from which a person who is
    # logged in may give orders (local_auth.py). Reading needs nothing here.
    web_names: tuple[str, ...] = ()
    root: Path = field(default_factory=Path)


def control_items(control: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Normalise a device's ``control:`` block into a list of control items.

    v2 registry (multi-subsystem devices): ``control.items`` is an explicit
    list (``id`` / ``power`` / ``measure`` / ``soc`` / ``actions`` each).
    v1 registry (single control): the keys sit directly under ``control`` —
    wrapped here as one anonymous item (id ``""``).
    """
    if not isinstance(control, dict):
        return []
    items = control.get("items")
    if isinstance(items, list) and items:
        return [i for i in items if isinstance(i, dict)]
    if any(k in control for k in ("kind", "power", "soc", "measure")):
        return [control]
    return []


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _site_pages(raw: Any) -> tuple[tuple[str, str], ...]:
    """``pages: [{ file: rooms.html, title: Rooms }, { folder: docs, title: Documentation }]``"""
    pages, seen = [], set()
    for entry in raw or []:
        file, folder = (str(entry.get(key) or "") if isinstance(entry, dict) else "" for key in ("file", "folder"))
        short = file.removesuffix(".html") if file else folder
        if bool(file) == bool(folder) or file == short or not re.fullmatch(r"[a-z0-9_-]+", short) \
                or short in ("api", "commande", "jours", "strategie") or short in seen:
            raise ValueError(f"pages: {entry!r} needs `file:`, the name of an .html file of pages/,"
                             " or `folder:`, the name of a folder of pages/, each name once")
        seen.add(short)
        pages.append((file or f"{folder}/", str(entry.get("title") or short)))
    return tuple(pages)


def _web_names(raw: Any) -> tuple[str, ...]:
    """``web: { names: [energy.example.org] }``"""
    names = tuple(str(n).lower() for n in (raw or {}).get("names") or [])
    for name in names:
        if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", name) or name.replace(".", "").isdigit():
            raise ValueError(f"web: names: {name!r} is not a public name such as energy.example.org")
    return names


def load_config(config_path: Path | None = None) -> AppConfig:
    root = ems_root()
    cfg_path = config_path or root / "config" / "config.yaml"
    if not cfg_path.is_file():
        raise FileNotFoundError(
            f"Missing {cfg_path}. Copy config/config.sample.yaml to config/config.yaml."
        )

    raw = _load_yaml(cfg_path)
    site = str(raw.get("site") or "")
    if not site:
        raise ValueError(f"{cfg_path}: `site:` is missing (the name its data are published under)")
    transport = str(raw.get("transport") or "mqtt")
    if transport not in TRANSPORTS:
        raise ValueError(f"{cfg_path}: `transport: {transport}` is not one of {', '.join(TRANSPORTS)}")
    realtime = bool(raw.get("realtime", False))
    devices_file = raw.get("devices_file", f"devices.{site}.yaml")
    devices_path = root / "config" / devices_file
    if not devices_path.is_file():
        raise FileNotFoundError(f"Device registry not found: {devices_path}")

    dev_raw = _load_yaml(devices_path)
    devices = [
        DeviceConfig(
            dkey=d["dkey"],
            type=d["type"],
            enabled=bool(d.get("enabled", True)),
            ip=d.get("ip", "0.0.0.0"),
            port=int(d.get("port", 502)),
            unit_id=int(d.get("unit_id", 1)),
            site=d.get("site", site),
            channels=d.get("channels", "all"),
            mac=d.get("mac"),
            eniris=dict(d.get("eniris") or {}),
            connector=int(d.get("connector", 1)),
            setpoint_refresh_s=(
                float(d["setpoint_refresh_s"]) if d.get("setpoint_refresh_s") is not None else None
            ),
            timeout_s=(
                float(d["timeout_s"]) if d.get("timeout_s") is not None else None
            ),
            label=str(d.get("label") or ""),
            control=dict(d.get("control") or {}),
            map=str(d["map"]) if d.get("map") else None,
            options=dict(d.get("options") or {}),
            burst=bool(d.get("burst", False)),
            bus=str(d["bus"]) if d.get("bus") else None,
            interval_s=float(d["interval_s"]) if d.get("interval_s") is not None else None,
            roles=parse_roles(d.get("role"), str(d["dkey"])),
            parent=str(d["parent"]) if d.get("parent") else None,
            realtime=realtime,
        )
        for d in dev_raw.get("devices", [])
    ]

    aggregates = [
        AggregateConfig(
            target_device=str(a["target_device"]),
            target_channel=str(a["target_channel"]),
            sources=[
                AggregateSource(
                    device=str(s["device"]),
                    channel=str(s["channel"]),
                    sign=int(s.get("sign", 1)),
                    required=bool(s.get("required", False)),
                )
                for s in (a.get("sources") or [])
            ],
            compute=str(a.get("compute", "sum")),
            unit=str(a.get("unit", "")),
            role=next(iter(parse_roles(a.get("role"), f"aggregate {a['target_channel']}")), None),
            label=str(a.get("label") or ""),
        )
        for a in (dev_raw.get("aggregates") or [])
    ]
    check_roles(devices, aggregates)

    mqtt_raw = raw.get("mqtt", {})
    ssh_raw = raw.get("ssh_fallback", {})
    spool_raw = raw.get("spool", {})

    spool_path = spool_raw.get("path", "data/spool.sqlite")
    if not Path(spool_path).is_absolute():
        spool_path = str(root / spool_path)

    override_path = raw.get("override_path", "data/override.yaml")
    if not Path(override_path).is_absolute():
        override_path = str(root / override_path)

    alerts_path = raw.get("alerts_path", "data/alerts.yaml")
    if not Path(alerts_path).is_absolute():
        alerts_path = str(root / alerts_path)

    def _rooted(value: Any, default: str) -> Path:
        path = Path(str(value or default))
        return path if path.is_absolute() else root / path

    strat_raw = dict(raw.get("strategy") or {})
    strategy = StrategyConfig(
        enabled=bool(strat_raw.get("enabled", False)),
        path=_rooted(strat_raw.get("path"), f"data/strategy.{site}.py"),
        pilot_path=_rooted(strat_raw.get("pilot_path"), "data/pilot.yaml"),
        timeout_s=float(strat_raw.get("timeout_s", 5)),
        max_errors=int(strat_raw.get("max_errors", 3)),
        poll_interval_s=(
            float(strat_raw["poll_interval_s"])
            if strat_raw.get("poll_interval_s") is not None
            else None
        ),
        min_interval_s=float(strat_raw.get("min_interval_s", 2)),
        max_interval_s=float(strat_raw.get("max_interval_s", 900)),
        log_lines=int(strat_raw.get("log_lines", 120)),
    )

    return AppConfig(
        site=site,
        poll_interval_s=int(raw.get("poll_interval_s", 60)),
        setpoint_refresh_s=int(raw.get("setpoint_refresh_s", 30)),
        devices=devices,
        mqtt=MqttConfig(
            host=str(mqtt_raw.get("host", "localhost")),
            port=int(mqtt_raw.get("port", 8883)),
            username=str(mqtt_raw.get("username", "")),
            password=str(mqtt_raw.get("password", "")),
            tls=bool(mqtt_raw.get("tls", True)),
            ca=mqtt_raw.get("ca"),
        ),
        ssh_fallback=SshFallbackConfig(
            enabled=bool(ssh_raw.get("enabled", False)),
            host=str(ssh_raw.get("host", "")),
            user=str(ssh_raw.get("user", "")),
            remote_path=str(
                ssh_raw.get("remote_path", "/var/lib/smartcampus/ems-ingest/spool.jsonl")
            ),
        ),
        spool=SpoolConfig(path=spool_path),
        override_path=Path(override_path),
        alerts_path=Path(alerts_path),
        config_path=cfg_path,
        aggregates=aggregates,
        alerts=parse_alert_rules(dev_raw.get("alerts")),
        strategy=strategy,
        signals=dict(raw.get("signals") or {}),
        telemetry_interval_s=(
            float(raw["telemetry_interval_s"])
            if raw.get("telemetry_interval_s") is not None
            else None
        ),
        realtime=realtime,
        snapshot_path=_rooted(raw["snapshot_path"], "") if raw.get("snapshot_path") else None,
        transport=transport,
        thermostats=parse_thermostats(dev_raw.get("thermostats"), {d.dkey for d in devices}),
        pages=_site_pages(raw.get("pages")),
        web_names=_web_names(raw.get("web")),
        root=root,
    )
