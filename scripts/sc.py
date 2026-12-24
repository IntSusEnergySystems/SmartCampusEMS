#!/usr/bin/env python3
"""Operator CLI (run from the workstation) — controls the EMS over SSH.

Edits a small YAML file (``data/override.yaml``) on the Pi that the EMS service
re-reads and applies. No server, no MQTT — just SSH + the file.

The site is read from the target Pi's ``EMS/config/config.yaml``; its devices and
controls from the site's own files on this computer, ``devices.<site>.yaml`` and
``override.sample.<site>.yaml``: folder SC_CONFIG, by default the ``config/`` next to
``scripts/``, or that of the site repository this code is a submodule of.

Usage:
    export SC_PI=<ssh host>      # no default
    sc.py status                 # every value the EMS last read (ems-top, read-only)
    sc.py status --device inverter
    sc.py show                   # current override file on the Pi
    sc.py template               # install the commented template on the Pi (all mode: none)
    sc.py charge 0               # cap the battery charge at 0 W (until cleared)
    sc.py charge 0 --for 5m      # auto-clear after 5 minutes
    sc.py discharge 2000         # battery: discharge/export setpoint (W)
    sc.py limit 40               # manual PV limit (%)
    sc.py charge 5000 --device car_charger --for 5m
    sc.py charge 2000 --device storage --control ess --soc 90
    sc.py wake                   # wake the charger
    sc.py clear                  # restore default template (all mode: none)

Options:
    --device storage   device to control. Without it: the first device with the role
                       `battery` that knows the command, else the only device that does
    --control battery  controllable subsystem, for devices that bundle several.
                       Optional when the mode word is unambiguous.
    --note "…"         free-text note written into the file
    SC_SITE=<site>     force the site (default: read from the Pi's config.yaml)

⚠ Disable any other controller of the target device first, or it overrides your
setpoint. Verify with ``status`` that the measured power actually follows.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

PI = os.environ.get("SC_PI", "")
PI_DIR = os.environ.get("SC_PI_DIR", "/home/pi/smartcampus")
OVERRIDE_REL = "EMS/data/override.yaml"
CONFIG_REL = "EMS/config/config.yaml"
TOP_REL = "EMS/scripts/ems-top"
SITE_TZ = ZoneInfo("Europe/Brussels")

CORE = Path(__file__).resolve().parents[1]

# Site of the target Pi — resolved in main() from its config.yaml.
SITE = ""


def config_dir(site: str) -> Path:
    """The site's configuration folder on this computer."""
    given = os.environ.get("SC_CONFIG")
    folders = [Path(given)] if given else [CORE / "config", CORE.parent / "config"]
    for folder in folders:
        if (folder / f"devices.{site}.yaml").is_file():
            return folder
    raise SystemExit(f"devices.{site}.yaml not found in {' or '.join(map(str, folders))}: "
                     "give the folder in SC_CONFIG")


def sample_path(site: str) -> Path:
    return config_dir(site) / f"override.sample.{site}.yaml"


class Controllable(NamedTuple):
    battery: bool                       # has the role `battery`
    controls: dict[str, set[str]]       # control id -> mode words; "" = single anonymous control


def site_devices(site: str) -> dict[str, Controllable]:
    """What can be controlled, in the order of the registry; from the drivers."""
    sys.path.insert(0, str(CORE / "src"))
    try:
        import yaml
        from smartcampus_ems.config import DeviceConfig, control_items
        from smartcampus_ems.drivers import create_driver
        from smartcampus_ems.roles import parse_roles
    except ImportError as exc:
        raise SystemExit(f"{exc}: pip install -r {CORE / 'requirements.txt'}") from None
    raw = yaml.safe_load((config_dir(site) / f"devices.{site}.yaml").read_text(encoding="utf-8"))
    out = {}
    for d in raw["devices"]:
        offered = {str(item.get("id") or "") for item in control_items(d.get("control"))}
        if not d.get("enabled", True) or not offered:
            continue
        driver = create_driver(DeviceConfig(dkey=d["dkey"], type=d["type"], enabled=True, ip=d.get("ip", ""),
                                            channels=d.get("channels", "all"), options=dict(d.get("options") or {})))
        out[d["dkey"]] = Controllable("battery" in parse_roles(d.get("role"), d["dkey"]), {
            cid: set(spec["modes"]) for cid, spec in driver.controls().items() if cid in offered})
    return out


def default_device(devices: dict[str, Controllable], mode: str) -> str:
    knows = [k for k, d in devices.items() if any(mode in modes for modes in d.controls.values())]
    batteries = [k for k in knows if devices[k].battery]
    if batteries or len(knows) == 1:
        return (batteries or knows)[0]
    raise SystemExit(f"{mode}: which device? --device " + " | ".join(knows) if knows
                     else f"no device of {SITE} knows {mode!r}")


def detect_site() -> str:
    """Site of the target Pi — SC_SITE wins, else its config.yaml `site:`."""
    env = os.environ.get("SC_SITE")
    if env:
        return env
    res = ssh_capture(f"grep -E '^site:' {PI_DIR}/{CONFIG_REL} 2>/dev/null")
    m = re.search(r"^site:\s*(\S+)", res.stdout or "", re.MULTILINE)
    if not m:
        raise SystemExit(f"cannot read the site of {PI} ({PI_DIR}/{CONFIG_REL}); set SC_SITE")
    return m.group(1)


def resolve_control(controls: dict[str, set[str]], device: str, mode: str,
                    wanted: str | None) -> tuple[str, bool]:
    """→ (control id, nested?). Raises SystemExit on ambiguity / unknown."""
    nested = "" not in controls
    if wanted is not None:
        if wanted not in controls:
            raise SystemExit(f"device {device!r} has no control {wanted!r} "
                             f"(known: {', '.join(c or '«default»' for c in controls)})")
        return wanted, nested
    owners = [cid for cid, modes in controls.items() if mode in modes]
    if len(owners) == 1:
        return owners[0], nested
    if not owners:
        raise SystemExit(f"mode {mode!r} not supported on {device!r}")
    raise SystemExit(
        f"mode {mode!r} is ambiguous on {device!r} — pass one of "
        + " / ".join(f"--control {c}" for c in owners)
    )


def _local_now() -> datetime:
    """Naive site-local time (Europe/Brussels) — matches the override file format."""
    return datetime.now(SITE_TZ).replace(tzinfo=None)


def ssh_capture(cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["ssh", "-o", "ConnectTimeout=10", PI, cmd],
        text=True, capture_output=True,
    )


def ssh_stdin(cmd: str, data: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["ssh", "-o", "ConnectTimeout=10", PI, cmd],
        input=data, text=True, capture_output=True,
    )


def parse_duration(text: str) -> int:
    """'5m' -> 300, '30s' -> 30, '2h' -> 7200, '90' -> 90 seconds."""
    m = re.fullmatch(r"\s*(\d+)\s*([smh]?)\s*", text.strip().lower())
    if not m:
        raise SystemExit(f"unrecognised --for duration: {text!r}")
    n = int(m.group(1))
    return n * {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2)]


def load_template() -> str:
    """Full commented override template of the target site (all mode: none)."""
    with open(sample_path(SITE), encoding="utf-8") as fh:
        return fh.read()


def _yaml_note(note: str) -> str:
    """Render a free-text note as a quoted YAML scalar (mirrors override.py —
    notes routinely contain ':' and an unquoted one breaks the whole file)."""
    return '"' + note.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _entry_lines(
    mode: str,
    value: int | None,
    expires_at: str,
    note: str,
    target_soc: int | None = None,
    indent: str = "  ",
) -> list[str]:
    lines = [f"{indent}mode: {mode}"]
    if value is not None:
        lines.append(f"{indent}value: {value}")
    if target_soc is not None:
        lines.append(f"{indent}target_soc: {int(target_soc)}")
    lines.append(f"{indent}expires_at: {expires_at}" if expires_at else f"{indent}expires_at:")
    lines.append(f"{indent}note: {_yaml_note(note)}")
    return lines


def _patch_device(
    template: str,
    device: str,
    mode: str,
    value: int | None,
    expires_at: str,
    note: str,
    target_soc: int | None = None,
    control: str = "",
    nested: bool = False,
) -> str:
    """Replace one device block (or one control entry inside it) in the
    template; keep all comments elsewhere."""
    note = note.replace('"', "'")
    dev_pat = rf"(?ms)^{re.escape(device)}:\n.*?(?=^[a-z][a-z0-9_]*:|^# ---|\Z)"
    m = re.search(dev_pat, template)
    if not m:
        raise SystemExit(f"device {device!r} not found in {sample_path(SITE)}")
    block = m.group(0)
    if nested:
        sub = f"  {control}:\n" + "\n".join(
            _entry_lines(mode, value, expires_at, note, target_soc, "    ")
        )
        sub_pat = (
            rf"(?ms)^  {re.escape(control)}:\n.*?"
            rf"(?=^  [a-z][a-z0-9_]*:|^[a-z][a-z0-9_]*:|^# ---|\Z)"
        )
        if not re.search(sub_pat, block):
            raise SystemExit(f"control {control!r} not found in the {device!r} block of {sample_path(SITE)}")
        new_block = re.sub(sub_pat, sub + "\n", block, count=1)
    else:
        new_block = device + ":\n" + "\n".join(
            _entry_lines(mode, value, expires_at, note, target_soc)
        ) + "\n"
    return template[: m.start()] + new_block + template[m.end():]


def write_override(content: str) -> None:
    remote = f"{PI_DIR}/{OVERRIDE_REL}"
    cmd = f"mkdir -p {PI_DIR}/EMS/data && cat > {remote}"
    res = ssh_stdin(cmd, content)
    if res.returncode != 0:
        sys.stderr.write(res.stderr or res.stdout)
        raise SystemExit(f"failed to write override on {PI}")
    print(f"override written on {PI}:{remote}")


def cmd_set(args, mode: str, unit: str, *, value_required: bool = True) -> None:
    value = getattr(args, "value", None)
    if value_required and value is None:
        raise SystemExit(f"{mode} requires a value")
    target_soc = getattr(args, "soc", None)
    if target_soc is not None and not 0 <= target_soc <= 100:
        raise SystemExit("--soc must be 0..100 %")
    expires = ""
    if args.for_:
        expires = (_local_now() + timedelta(seconds=parse_duration(args.for_))).strftime("%Y-%m-%dT%H:%M:%S")
    if value is None:
        note = args.note or mode
    else:
        note = args.note or f"{mode} {value}{unit}"
    devices = site_devices(SITE)
    device = args.device or default_device(devices, mode)
    if device not in devices:
        raise SystemExit(f"{device!r} is not a controllable device of {SITE} (known: {', '.join(devices)})")
    control, nested = resolve_control(devices[device].controls, device, mode, getattr(args, "control", None))
    content = _patch_device(
        load_template(), device, mode, value, expires, note, target_soc,
        control=control, nested=nested,
    )
    where = f"/{control}" if control else ""
    write_override(content)
    print(f"applied within ~30 s (EMS re-reads the file each cycle). "
          f"'sc.py show' to view, 'sc.py clear' to release. Entry: {device}{where}")


def cmd_clear(args) -> None:
    write_override(load_template())
    print("override restored to default template (all mode: none).")


def cmd_status(args) -> None:
    res = ssh_capture(f"cd {PI_DIR} && COLUMNS=160 PYTHONIOENCODING=utf-8 python3 {TOP_REL} --once")
    lines = res.stdout.splitlines(keepends=True)
    if args.device:
        lines = [line for line in lines if line.split()[:1] in (["APPAREIL"], [args.device])]
    sys.stdout.write("".join(lines))
    sys.stderr.write(res.stderr)
    if res.returncode != 0:
        raise SystemExit(res.returncode)
    if args.device and len(lines) < 2:
        raise SystemExit(f"nothing read from {args.device!r}")


def cmd_show(args) -> None:
    res = ssh_capture(f"cat {PI_DIR}/{OVERRIDE_REL} 2>/dev/null || echo '(no override file — base logic active)'")
    sys.stdout.write(res.stdout)


def cmd_template(args) -> None:
    write_override(load_template())
    print("template installed — edit on the Pi with: "
          f"nano {PI_DIR}/{OVERRIDE_REL}  (EMS re-reads every ~30 s)")


def main(argv: list[str] | None = None) -> int:
    global SITE
    args_in = sys.argv[1:] if argv is None else argv
    if PI:
        SITE = detect_site()
    elif not {"-h", "--help"} & set(args_in):
        raise SystemExit(
            "SC_PI is not set: give the SSH host of the Pi to control, "
            "for example: SC_PI=<ssh host> sc.py status"
        )

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    dev_parent = argparse.ArgumentParser(add_help=False)
    dev_parent.add_argument("--device", default=None, metavar="DKEY",
                            help="device of the site registry (default: its battery, or the only one that knows the command)")
    sub = p.add_subparsers(dest="cmd", required=True)

    status_p = sub.add_parser("status", help="live device state (read-only)")
    status_p.add_argument("--device", default=None, metavar="DKEY", help="only this device (default: all)")
    status_p.set_defaults(func=cmd_status)
    sub.add_parser("show", help="show the override file").set_defaults(func=cmd_show)
    sub.add_parser("template", help="install the commented template (all mode: none) on the Pi").set_defaults(func=cmd_template)
    sub.add_parser("clear", help="restore default template (all mode: none)").set_defaults(func=cmd_clear)

    def add_set(name, mode, unit, help_):
        s = sub.add_parser(name, parents=[dev_parent], help=help_)
        s.add_argument("value", type=int, help="value in " + unit.replace("%", "%%"))
        s.add_argument("--for", dest="for_", metavar="DUR", help="auto-clear after DUR (e.g. 5m, 30s, 2h)")
        s.add_argument("--soc", type=int, metavar="PCT", help="auto-clear when the device SoC reaches PCT %% (charge: >=, discharge: <=)")
        s.add_argument("--control", "-c", default=None, metavar="CTL",
                       help="controllable subsystem (battery, pv, ess, ev…) — optional when the mode is unambiguous")
        s.add_argument("--note", default=None)
        s.set_defaults(func=lambda a: cmd_set(a, mode, unit))

    add_set("charge", "charge", "W", "charge setpoint, in W")
    add_set("discharge", "discharge", "W", "discharge/export setpoint, in W")
    add_set("limit", "limit", "%", "manual PV limit, in percent")

    wake_p = sub.add_parser("wake", parents=[dev_parent], help="wake the charger (no value)")
    wake_p.add_argument("--for", dest="for_", metavar="DUR", help="auto-clear after DUR (e.g. 5m, 30s, 2h)")
    wake_p.add_argument("--note", default=None)
    wake_p.set_defaults(func=lambda a: cmd_set(a, "wake", "", value_required=False))

    for name, help_ in (
        ("charger_on", "start the DC charger (no value)"),
        ("charger_off", "stop the DC charger (no value)"),
        ("remote_ems", "storage: enable remote EMS control (no value)"),
    ):
        act_p = sub.add_parser(name, parents=[dev_parent], help=help_)
        act_p.add_argument("--control", "-c", default=None, metavar="CTL",
                       help="controllable subsystem — optional when the mode is unambiguous")
        act_p.add_argument("--for", dest="for_", metavar="DUR", help="auto-clear after DUR (e.g. 5m, 30s, 2h)")
        act_p.add_argument("--note", default=None)
        act_p.set_defaults(func=lambda a, name=name: cmd_set(a, name, "", value_required=False))

    args = p.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
