#!/usr/bin/env python3
"""Operator CLI (run from the workstation) — controls the EMS over SSH.

Edits a small YAML file (``data/override.yaml``) on the Pi that the EMS service
re-reads and applies. No venv, no server, no MQTT — just SSH + the file.

Site-aware: the site (and thus the override template and the device catalogue)
is read from the target Pi's ``EMS/config/config.yaml`` (``SC_SITE`` overrides;
``SC_PI`` selects the Pi and has no default).

Usage:
    sc.py status                 # live SMA + Ambibox state (read-only, B49)
    sc.py status --device ambibox_b49
    sc.py show                   # current override file on the Pi
    sc.py template               # install the commented template on the Pi (all mode: none)
    sc.py charge 0               # SMA: cap battery charge at 0 W (until cleared)
    sc.py charge 0 --for 5m      # auto-clear after 5 minutes
    sc.py charge 1000
    sc.py discharge 2000         # SMA: discharge/export setpoint (W)
    sc.py limit 40               # SMA: manual PV limit (%)
    sc.py charge 5000 --device ambibox_b49 --for 5m
    sc.py charge 2000 --device sigen_b49 --control ess --soc 90
    sc.py charge 5000 --device sigen_b49 --control ev
    SC_PI=<PI_B52> sc.py charge 10000 --soc 90   # B52 Sigenstack ESS
    SC_PI=<PI_B52> sc.py charge 11000 --device sigen_b52_dc_152 --control ev
    sc.py wake                   # Ambibox: wake the charger
    sc.py clear                  # restore default template (all mode: none)

Options:
    --device sma_b49   device to control (default: the site's main device —
                       sma_b49 on B49, sigen_b52_stack on B52)
    --control battery  controllable subsystem, for devices that bundle several
                       (SMA: battery|pv — hardware-exclusive; Sigen: ess|ev —
                       independent). Optional when the mode word is unambiguous.
    --note "…"         free-text note written into the file
    SC_PI=<ssh host>   SSH host or alias of the target Pi (required)
    SC_PI_DIR=~/smartcampus   EMS install root on the Pi
    SC_SITE=b52        force the site (default: read from the Pi's config.yaml)

⚠ Disable Eniris control of the target device first, or it overrides your
setpoint. Verify with ``status`` that the measured power actually follows.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

PI = os.environ.get("SC_PI", "")
PI_DIR = os.environ.get("SC_PI_DIR", "/home/pi/smartcampus")
OVERRIDE_REL = "EMS/data/override.yaml"
CONFIG_REL = "EMS/config/config.yaml"
SMA_REL = "EMS/scripts/sma.py"
AMBI_REL = "EMS/scripts/ambibox.py"
SITE_TZ = ZoneInfo("Europe/Brussels")

# Site of the target Pi — resolved in main() from its config.yaml.
SITE = "b49"

# Default device of `set` commands per site.
SITE_DEFAULT_DEVICE = {"b49": "sma_b49", "b52": "sigen_b52_stack"}


def sample_path(site: str) -> str:
    return os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "config",
        f"override.sample.{site}.yaml",
    )


# Controls per device — mirrors the drivers' controls() maps (see
# EMS/src/smartcampus_ems/drivers/*.py). "" = single anonymous control (flat
# override block). Order matters: a mode word owned by several controls
# (charge/discharge on the Sigen) resolves to the FIRST listed unless
# --control is given.
DEVICE_CONTROLS: dict[str, dict[str, tuple[str, ...]]] = {
    "sma_b49": {
        "battery": ("charge", "discharge"),          # W — exclusive with pv
        "pv": ("limit",),                            # % — exclusive with battery
    },
    "sigen_b49": {
        "ess": ("charge", "discharge", "remote_ems"),  # W / value-less
        "ev": ("charge", "discharge", "charger_on", "charger_off"),
    },
    "ambibox_b49": {
        "": ("charge", "discharge", "wake"),
    },
    # ---- B52 ----
    "sigen_b52_stack": {
        "ess": ("charge", "discharge", "remote_ems"),  # W via 40032/40034 limits
    },
    **{
        f"sigen_b52_dc_{n}": {
            "ev": ("charge", "discharge", "charger_on", "charger_off"),
        }
        for n in (152, 153, 154, 155, 156)
    },
    **{
        f"solaredge_b52_inv_{n}": {
            "pv": ("limit",),                        # % of nominal (62810)
        }
        for n in (1, 2, 3)
    },
}


def detect_site() -> str:
    """Site of the target Pi — SC_SITE wins, else its config.yaml `site:`."""
    env = os.environ.get("SC_SITE")
    if env:
        return env
    res = ssh_capture(f"grep -E '^site:' {PI_DIR}/{CONFIG_REL} 2>/dev/null")
    m = re.search(r"^site:\s*(\S+)", res.stdout or "", re.MULTILINE)
    return m.group(1) if m else "b49"


def resolve_control(device: str, mode: str, wanted: str | None) -> tuple[str, bool]:
    """→ (control id, nested?). Raises SystemExit on ambiguity / unknown."""
    controls = DEVICE_CONTROLS.get(device)
    if controls is None:
        # Device not listed (e.g. eem_b49): single anonymous control.
        return "", False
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
    control, nested = resolve_control(args.device, mode, getattr(args, "control", None))
    content = _patch_device(
        load_template(), args.device, mode, value, expires, note, target_soc,
        control=control, nested=nested,
    )
    where = f"/{control}" if control else ""
    write_override(content)
    print(f"applied within ~30 s (EMS re-reads the file each cycle). "
          f"'sc.py show' to view, 'sc.py clear' to release. Entry: {args.device}{where}")


def cmd_clear(args) -> None:
    write_override(load_template())
    print("override restored to default template (all mode: none).")


_STATUS_CMDS = {
    "sma_b49": f"cd {PI_DIR} && python3 {SMA_REL} status",
    "ambibox_b49": f"cd {PI_DIR} && python3 {AMBI_REL} status",
}


def cmd_status(args) -> None:
    keys = [args.device] if args.device else list(_STATUS_CMDS)
    rc = 0
    for i, dkey in enumerate(keys):
        cmd = _STATUS_CMDS.get(dkey)
        if cmd is None:
            raise SystemExit(
                f"no status command for device {dkey!r} "
                "(live status scripts exist for sma_b49 / ambibox_b49; "
                "for other devices check /monitoring/ or 'sc.py show')"
            )
        if len(keys) > 1:
            print(f"=== {dkey} ===")
        res = ssh_capture(cmd)
        sys.stdout.write(res.stdout)
        sys.stderr.write(res.stderr)
        if res.returncode != 0:
            rc = res.returncode
        if i + 1 < len(keys):
            print()
    if rc:
        raise SystemExit(rc)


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
    dev_parent.add_argument(
        "--device", default=SITE_DEFAULT_DEVICE.get(SITE, "sma_b49"),
        help=f"device dkey (default {SITE_DEFAULT_DEVICE.get(SITE, 'sma_b49')} on site {SITE})",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    status_p = sub.add_parser("status", help="live device state (read-only)")
    status_p.add_argument(
        "--device",
        default=None,
        help="device dkey (default: sma_b49 and ambibox_b49 on site b49)",
    )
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
                       help="controllable subsystem (SMA: battery|pv, Sigen: ess|ev) — optional when the mode is unambiguous")
        s.add_argument("--note", default=None)
        s.set_defaults(func=lambda a: cmd_set(a, mode, unit))

    add_set("charge", "charge", "W", "charge setpoint, in W (SMA battery, Sigen ess/ev, or Ambibox target)")
    add_set("discharge", "discharge", "W", "discharge/export setpoint, in W")
    add_set("limit", "limit", "%", "manual PV limit, in percent (SMA / SolarEdge)")

    wake_p = sub.add_parser("wake", help="Ambibox: write wake_up=1 (no value)")
    wake_p.add_argument("--device", default="ambibox_b49" if SITE == "b49" else SITE_DEFAULT_DEVICE.get(SITE, "ambibox_b49"),
                        help="device dkey (default ambibox_b49 on site b49)")
    wake_p.add_argument("--for", dest="for_", metavar="DUR", help="auto-clear after DUR (e.g. 5m, 30s, 2h)")
    wake_p.add_argument("--note", default=None)
    wake_p.set_defaults(func=lambda a: cmd_set(a, "wake", "", value_required=False))

    sigen_default = "sigen_b49" if SITE == "b49" else "sigen_b52_dc_152"
    for name, help_ in (
        ("charger_on", "Sigen: start the DC charger (no value)"),
        ("charger_off", "Sigen: stop the DC charger (no value)"),
        ("remote_ems", "Sigen ESS: enable remote EMS control (no value)"),
    ):
        act_p = sub.add_parser(name, help=help_)
        act_p.add_argument("--device", default=sigen_default, help=f"device dkey (default {sigen_default})")
        act_p.add_argument("--control", "-c", default=None, metavar="CTL",
                       help="controllable subsystem (ess|ev) — optional when the mode is unambiguous")
        act_p.add_argument("--for", dest="for_", metavar="DUR", help="auto-clear after DUR (e.g. 5m, 30s, 2h)")
        act_p.add_argument("--note", default=None)
        act_p.set_defaults(func=lambda a, name=name: cmd_set(a, name, "", value_required=False))

    args = p.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
