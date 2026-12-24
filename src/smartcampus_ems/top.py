"""``ems-top``: the state of the EMS live in a terminal, in the manner of htop.

    ems-top                 /run/ems/snapshot.json, or $EMS_SNAPSHOT
    ems-top --file <path>
    ems-top --once          print one view and exit (no terminal needed)
    ems-top --no-fast       do not ask for « Mode rapide »

Reads the snapshot file of the collector (snapshot.py), never a device, and
sends no setpoint. While it is open it asks for « Mode rapide » (a full cycle
every 5 s) through the request file next to the snapshot; key ``b`` stops that.

Standard library only, and no import of the collector: it also runs with the
system's Python. ``render()`` makes the screen as text, ``Screen`` draws it.
"""

from __future__ import annotations

import argparse
import curses
import json
import locale
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_SNAPSHOT = "/run/ems/snapshot.json"
FORMAT = 1
FAST_INTERVAL_S = 5
FAST_WINDOW_S = 30          # each request; renewed while the console is open
FAST_RENEW_S = 10
KEY_WAIT_MS = 250
STALE_MIN_S = 30

Snapshot = dict[str, Any]
Line = list[tuple[str, str]]            # (text, style); styles: see Screen.STYLES

# The first one opens: every value the EMS reads.
VIEWS = ("canaux", "consommateurs", "puissances", "contrôles", "appareils", "alertes")
SORTS = {
    "consommateurs": ("puissance", "énergie", "nom"),
    "puissances": ("puissance", "énergie", "nom"),
    "canaux": ("nom", "âge"),
    "contrôles": ("nom",),
    "appareils": ("nom", "état"),
    "alertes": ("nom",),
}
BARS = "▁▂▃▄▅▆▇█"


@dataclass
class State:
    """What the keys change."""

    view: str = VIEWS[0]
    sorts: dict[str, int] = field(default_factory=dict)
    filter: str = ""
    typing: bool = False
    paused: bool = False
    fast: bool = True
    fast_error: str = ""
    tree: bool = False
    top: int = 0                # first row shown

    @property
    def sort(self) -> str:
        choices = SORTS[self.view]
        return choices[self.sorts.get(self.view, 0) % len(choices)]


# ------------------------------------------------------------------ formats


def number(value: Any, decimals: int = 0) -> str:
    """French style: 1 820 and 14,2."""
    if value is None:
        return "—"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    value = round(value, decimals) or 0         # no "-0"
    return f"{value:,.{decimals}f}".replace(",", " ").replace(".", ",")


def reading_value(value: Any) -> str:
    if isinstance(value, float) and not value.is_integer():
        return number(value, 2 if abs(value) < 100 else 1)
    return number(value)


def ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 120:
        return f"{seconds} s"
    if seconds < 7200:
        return f"{seconds // 60} min"
    if seconds < 172800:
        return f"{seconds // 3600} h"
    return f"{seconds // 86400} j"


def sparkline(values: list[float | None]) -> str:
    """Magnitude of a power over the last minutes, one character per minute."""
    peak = max((abs(v) for v in values if v is not None), default=0)
    return "".join(
        " " if v is None else BARS[round(abs(v) / peak * (len(BARS) - 1)) if peak else 0]
        for v in values)


def clean(text: Any) -> str:
    """Labels come from site files: no control character reaches the terminal."""
    return "".join(c if c.isprintable() else " " for c in str(text))


def pad(text: Any, width: int, right: bool = False) -> str:
    text = clean(text)
    if len(text) > width:
        text = text[: max(0, width - 1)] + "…" if width else ""
    return text.rjust(width) if right else text.ljust(width)


# -------------------------------------------------------------- the snapshot


def load(path: Path) -> tuple[Snapshot | None, str]:
    """The snapshot, or None and why."""
    try:
        snap = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, (f"{path} n'existe pas : EMS arrêté, ou `snapshot_path:` absent de config.yaml")
    except (OSError, ValueError) as exc:
        return None, f"{path} illisible : {exc}"
    if not isinstance(snap, dict) or snap.get("format") != FORMAT:
        return None, f"{path} : format inconnu (ems-top et l'EMS n'ont pas la même version ?)"
    return snap, ""


def is_silent(snap: Snapshot, now: float) -> bool:
    """The collector writes after each cycle: too old means stopped or stuck.
    Once « Mode rapide » is over, the next cycle is a normal interval away."""
    fast = now < (snap["fast_until"] or 0)
    interval = snap["interval_s"] if fast else snap["base_interval_s"]
    return now - snap["ts"] > max(STALE_MIN_S, 3 * interval + snap["cycle_s"])


def reading_style(snap: Snapshot, row: dict[str, Any], now: float) -> str:
    if row["value"] is None:
        return "bad"
    own = {d["dkey"]: d["interval_s"] for d in snap["devices"]}.get(row["device"]) or 0
    return "old" if now - row["ts"] > 3 * max(own, snap["base_interval_s"], 10) else ""


# --------------------------------------------------- roles and consumption tree

ROLE_NAMES = {"grid": "réseau", "pv": "pv", "battery": "batterie", "ev": "bornes",
              "heatpump": "pac", "house": "maison"}
CONSUMERS = ("house", "heatpump", "ev", "circuit")


@dataclass
class Node:
    """One power with a role, in the common sign convention (roles.py)."""

    role: str
    label: str
    source: str
    value: float | None
    kwh: float | None
    trend: list[float | None]
    style: str = ""
    children: list["Node"] = field(default_factory=list)
    parent: "Node | None" = None

    @property
    def path(self) -> str:
        return (self.parent.path + " / " if self.parent else "") + self.label

    @property
    def through_meter(self) -> int:
        """Sign of this power as the meter in front of it sees it."""
        return -1 if self.role == "pv" else 1


def nodes(snap: Snapshot, now: float) -> list[Node]:
    """Every power with a role, linked to its parent; behind each meter that has
    children, what they do not explain (« non mesuré »)."""
    readings = {(r["device"], r["channel"]): r for r in snap["readings"]}
    out: list[Node] = []
    first: dict[str, Node] = {}
    parents: list[tuple[Node, str]] = []
    held = [row["device"] for row in snap["roles"]]
    for row in snap["roles"]:
        r = readings.get((row["device"], row["channel"]))
        if r is None:                           # not read yet, or not published
            r = {"device": row["device"], "value": None, "ts": 0}
        sign = row["sign"]
        node = Node(
            row["role"], row["label"] + (f" · {ROLE_NAMES.get(row['role'], row['role'])}"
                                         if held.count(row["device"]) > 1 else ""), f"{row['device']}.{row['channel']}",
            None if r["value"] is None else sign * r["value"],
            None if r.get("today_kwh") is None else sign * r["today_kwh"],
            [None if v is None else sign * v for v in r.get("trend") or []], reading_style(snap, r, now))
        out.append(node)
        if first.setdefault(row["device"], node) is node and row["parent"]:
            parents.append((node, row["parent"]))
    for node, dkey in parents:
        node.parent = first.get(dkey)
        if node.parent:
            node.parent.children.append(node)
    for meter in [n for n in out if n.children]:
        rest = unmeasured(meter)
        meter.children.append(rest)
        out.append(rest)
    return out


def unmeasured(meter: Node) -> Node:
    def left(whole: float | None, parts: list[float | None]) -> float | None:
        if whole is None or None in parts:
            return None
        return whole - sum(p * c.through_meter for p, c in zip(parts, meter.children))

    trends = [c.trend for c in meter.children]
    trend = [left(v, [t[i] if i < len(t) else None for t in trends]) for i, v in enumerate(meter.trend)]
    value = left(meter.value, [c.value for c in meter.children])
    return Node("circuit", "non mesuré", "résidu", value, left(meter.kwh, [c.kwh for c in meter.children]),
                trend, "bad" if value is None else "", parent=meter)


def total(all_nodes: list[Node], role: str) -> float | None:
    """Sum of what is known; None when nothing is."""
    values = [n.value for n in all_nodes if n.role == role and n.value is not None]
    return sum(values) if values else None


def site_use(all_nodes: list[Node]) -> float | None:
    """Everything the site consumes: grid + PV − what goes in the batteries."""
    grid = total(all_nodes, "grid")
    if grid is None:
        return None
    return grid + (total(all_nodes, "pv") or 0) - (total(all_nodes, "battery") or 0)


def kilowatts(value: float | None, signed: bool = False) -> str:
    if value is None:
        return "—"
    mark = "+" if signed and value > 0 else ""
    return mark + (f"{number(value / 1000, 1)} kW" if abs(value) >= 1000 else f"{number(value)} W")


def role_line(all_nodes: list[Node]) -> Line:
    line: Line = []
    for role, name in ROLE_NAMES.items():
        if not any(n.role == role for n in all_nodes):
            continue
        value = total(all_nodes, role)
        text = f"{name} {kilowatts(value, signed=role in ('grid', 'battery'))}"
        if role == "battery" and value:
            text += " (charge)" if value > 0 else " (décharge)"
        line.append((text + "   ", "bad" if value is None else ""))
    return line


# --------------------------------------------------------------------- views


@dataclass
class Table:
    """``columns``: (title, width, align right); width 0 = what is left."""

    columns: list[tuple[str, int, bool]]
    rows: list[tuple[str, list[Any]]]       # (style, cells)


def device_labels(snap: Snapshot) -> dict[str, str]:
    return {d["dkey"]: d["label"] for d in snap["devices"]}


def energy_title(snap: Snapshot) -> str:
    since = time.localtime(snap["energy_since"])
    return "AUJ. kWh" if (since.tm_hour, since.tm_min) == (0, 0) else time.strftime("kWh %H:%M→", since)


def consumers(snap: Snapshot, st: State, now: float) -> Table:
    """Who uses the power, largest first; or the tree of the meters."""
    every = nodes(snap, now)
    use = site_use(every)
    key = {
        "puissance": lambda n: (n.value is None, -(n.value or 0)),
        "énergie": lambda n: -(n.kwh or 0),
        "nom": lambda n: n.path,
    }[st.sort]

    def row(node: Node, name: str) -> tuple[str, list[Any]]:
        share = ""
        if node.role in CONSUMERS and use and use > 0 and node.value is not None:
            share = number(100 * node.value / use)
        return node.style, [name, number(node.value), share, number(node.kwh, 1),
                            sparkline(node.trend), node.source]

    rows: list[tuple[str, list[Any]]] = []

    def branch(level: list[Node], depth: int) -> None:
        for node in sorted(level, key=key):
            rows.append(row(node, "  " * depth + node.label))
            branch(node.children, depth + 1)

    if st.tree:
        branch([n for n in every if n.parent is None], 0)
    else:
        rows = [row(n, n.path) for n in sorted((n for n in every if n.role in CONSUMERS), key=key)]
    return Table([("CONSOMMATEUR", 0, False), ("P W", 8, True), ("%", 4, True), (energy_title(snap), 10, True),
                  ("10 min", 10, False), ("SOURCE", 30, False)], rows)


def powers(snap: Snapshot, st: State, now: float) -> Table:
    labels = device_labels(snap)
    rows = [r for r in snap["readings"] if r["kind"] == "power"]
    key = {
        "puissance": lambda r: (r["value"] is None, -abs(r["value"] or 0)),
        "énergie": lambda r: -abs(r.get("today_kwh") or 0),
        "nom": lambda r: (labels.get(r["device"], r["device"]), r["channel"]),
    }[st.sort]
    return Table(
        [("PUISSANCE", 0, False), ("P W", 8, True), (energy_title(snap), 10, True),
         ("10 min", 10, False), ("SOURCE", 34, False)],
        [(reading_style(snap, r, now),
          [(r["label"] or r["channel"]) + " · " + labels.get(r["device"], r["device"]), number(r["value"]),
           number(r.get("today_kwh"), 1), sparkline(r.get("trend") or []),
           f"{r['device']}.{r['channel']}"])
         for r in sorted(rows, key=key)])


def channels(snap: Snapshot, st: State, now: float) -> Table:
    rows = list(snap["readings"])
    if st.sort == "âge":
        rows.sort(key=lambda r: r["ts"] or 0)
    return Table(
        [("APPAREIL", 20, False), ("CANAL", 20, False), ("DESCRIPTION", 0, False),
         ("VALEUR", 12, True), ("UNITÉ", 7, False), ("ÂGE", 7, True)],
        [(reading_style(snap, r, now),
          [r["device"], r["channel"], r["label"] + (f" ({r['sign']})" if r["sign"] else ""),
           reading_value(r["value"]), r["unit"],
           "jamais" if r["ts"] is None else ago(now - r["ts"])]) for r in rows])


def setpoint_text(applied: dict[str, Any] | None) -> str:
    if not applied:
        return "libre"
    values = [reading_value(v) + " °C" if name == "temperature_c" else
              number(v) + (" W" if name.endswith("_w") else " %" if name == "percent" else "")
              for name, v in (applied.get("params") or {}).items()]
    return " ".join([str(applied.get("mode") or applied["command"]), *values])


def controls(snap: Snapshot, st: State, now: float) -> Table:
    labels = device_labels(snap)
    rows = []
    for c in snap["controls"]:
        applied = c["applied"]
        source = ""
        if applied:
            source = "stratégie" if (applied.get("source") or "manual") != "manual" else "manuel"
        rows.append(("on" if applied else "", [
            " / ".join(filter(None, [labels.get(c["device"], c["device"]), c["label"] or c["control"]])),
            setpoint_text(applied), source, "auto" if c["pilot"] == "auto" else "manuel",
            str((applied or {}).get("expires_at") or "").replace("T", " ")[:16]]))
    return Table([("CONTRÔLE", 0, False), ("CONSIGNE", 22, False), ("SOURCE", 10, False),
                  ("PILOTAGE", 9, False), ("JUSQU'À", 17, False)], rows)


def devices(snap: Snapshot, st: State, now: float) -> Table:
    bus_of = {d: b for b in snap["buses"] for d in b["devices"]}
    rows = list(snap["devices"])
    if st.sort == "état":
        rows.sort(key=lambda d: d["ok"])
    out = []
    for d in rows:
        bus = bus_of.get(d["dkey"])
        read_s = bus and bus["read_s"]
        out.append(("" if d["ok"] else "bad", [
            d["label"], d["dkey"], d["type"], bus["name"] if bus else "pilote non démarré",
            "" if read_s is None else number(read_s, 1) + " s", "ok" if d["ok"] else "muet"]))
    return Table([("APPAREIL", 0, False), ("CLÉ", 18, False), ("TYPE", 14, False),
                  ("BUS", 24, False), ("LECTURE", 8, True), ("ÉTAT", 5, False)], out)


def alerts(snap: Snapshot, st: State, now: float) -> Table:
    return Table([("GRAVITÉ", 9, False), ("MESSAGE", 0, False)],
                 [("" if a["severity"] == "info" else "bad", [a["severity"], a["message"]])
                  for a in snap["alerts"]])


TABLES = {"consommateurs": consumers, "puissances": powers, "canaux": channels, "contrôles": controls,
          "appareils": devices, "alertes": alerts}


# -------------------------------------------------------------------- screen


def fast_text(snap: Snapshot, st: State) -> tuple[str, str]:
    if snap["fast_until"]:
        until = time.strftime("%H:%M:%S", time.localtime(snap["fast_until"]))
        return f"rapide {snap['interval_s']:.0f} s → {until}", "on"
    if st.fast and not snap["realtime"]:
        return f"cycle {snap['interval_s']:.0f} s (rapide impossible : realtime: false)", "dim"
    if st.fast and st.fast_error:
        return f"cycle {snap['interval_s']:.0f} s (rapide refusé : {st.fast_error})", "dim"
    return f"cycle {snap['interval_s']:.0f} s", ""


def header(snap: Snapshot, st: State, now: float) -> list[Line]:
    n_alerts = len(snap["alerts"])
    link = snap["transport"]
    if is_silent(snap, now):
        health = (f"ems MUET depuis {ago(now - snap['ts'])}", "bad")
    else:
        health = ("ems ok", "on")
    first: Line = [(clean(snap["site"]), "title"), ("  PAUSE" if st.paused else "", "title"),
                   ("  ", ""), health, ("  ", ""), fast_text(snap, st),
                   (f"  lecture {number(snap['cycle_s'], 1)} s  ", ""),
                   (f"alertes {n_alerts}", "bad" if n_alerts else "")]
    if not link["connected"]:
        first.append(("  serveur non connecté", "bad"))
    if link["spooled"]:
        first.append((f"  {link['spooled']} envoi(s) en attente", "bad"))
    if snap["strategy"]:
        state = snap["strategy"]["state"]
        broken = state in ("error", "suspended", "missing")
        first += [("  stratégie ", ""), (clean(state), "bad" if broken else "")]
    if beats := snap.get("heartbeat"):          # absent from the file of an older EMS
        lost = [clean(b["device"]) for b in beats if not b["ok"]]
        first.append((f"  battement ✗ {', '.join(lost)}", "bad") if lost else ("  battement ✓", "on"))
    first.append((time.strftime("  %H:%M:%S", time.localtime(snap["ts"])), "dim"))
    second: Line = []
    for bus in snap["buses"]:
        silent, total = len(bus["silent"]), len(bus["devices"])
        took = "" if bus["read_s"] is None else f" {number(bus['read_s'], 1)} s"
        second.append((f"{clean(bus['name'])} ×{total}{took} ", ""))
        second.append((f"✗{silent}  ", "bad") if silent else ("✓  ", "on"))
    roles = role_line(nodes(snap, now))
    return [first, second, roles] if roles else [first, second]


def table_lines(table: Table, st: State, width: int, height: int) -> tuple[list[Line], str]:
    """Title line and the rows that fit, and which ones when some do not;
    ``st.top`` is brought back in range."""
    fixed = sum(w for _, w, _ in table.columns) + 2 * (len(table.columns) - 1)
    widths = [w or max(12, width - fixed) for _, w, _ in table.columns]

    def line(cells: list[Any]) -> str:
        return "  ".join(pad(c, w, right) for c, w, (_, _, right) in zip(cells, widths, table.columns))

    wanted = st.filter.casefold()
    rows = [(style, line(cells)) for style, cells in table.rows
            if wanted in " ".join(map(str, cells)).casefold()]
    room = max(0, height - 1)
    st.top = max(0, min(st.top, len(rows) - room))
    out: list[Line] = [[(line([title for title, _, _ in table.columns]), "head")]]
    out += [[(text, style)] for style, text in rows[st.top: st.top + room]]
    if not rows:
        out.append([("(aucune ligne)" if not wanted else f"(rien ne contient « {st.filter} »)", "dim")])
    part = f" lignes {st.top + 1}–{st.top + room} sur {len(rows)} " if 0 < room < len(rows) else ""
    return out[: max(1, height)], part


def footer(st: State) -> list[Line]:
    if st.typing:
        return [[("filtre : ", "title"), (st.filter + "▏", ""), ("   Entrée garder   Échap effacer", "dim")]]
    tree = "  t arbre" if st.view == "consommateurs" else ""
    keys = f"q quitter  v vue : {st.view}  s tri : {st.sort}{tree}  / filtre  b rapide  p pause  ↑↓ défiler"
    line: Line = [(keys, "dim")]
    if st.filter:
        line.append((f"   filtre « {st.filter} »", "title"))
    return [line]


def render(snap: Snapshot | None, error: str, st: State, width: int, height: int, now: float) -> list[Line]:
    """The whole screen: ``height`` lines at most, no wider than ``width``."""
    if snap is None:
        lines: list[Line] = [[("ems-top", "title")], [(error, "bad")], [("q quitter", "dim")]]
    else:
        rule: Line = [("─" * width, "dim")]
        head, foot = header(snap, st, now) + [rule], footer(st)
        room = height - len(head) - len(foot) - 1
        table = TABLES[st.view](snap, st, now)
        body, part = table_lines(table, st, width, room) if room > 0 else ([], "")
        body += [[] for _ in range(room - len(body))]
        bottom: Line = [("──", "dim"), (part, "title"), ("─" * width, "dim")] if part else rule
        lines = [*head, *body, bottom, *foot]
    return [cut(line, width) for line in lines[:height]]


def cut(line: Line, width: int) -> Line:
    out: Line = []
    for text, style in line:
        if width <= 0:
            break
        out.append((text[:width], style))
        width -= len(text)
    return out


# ---------------------------------------------------------------------- keys


def handle_key(key: Any, st: State, page: int = 10) -> bool:
    """Apply one key (a character, or a curses key code); False to quit."""
    if st.typing:
        if key in ("\n", "\r", curses.KEY_ENTER):
            st.typing = False
        elif key == "\x1b":
            st.typing, st.filter = False, ""
        elif key in ("\b", "\x7f", curses.KEY_BACKSPACE):
            st.filter = st.filter[:-1]
        elif isinstance(key, str) and key.isprintable():
            st.filter += key
        st.top = 0
        return True
    if key in ("q", "Q", "\x03"):
        return False
    moves = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, "k": -1, "j": 1,
             curses.KEY_PPAGE: -page, curses.KEY_NPAGE: page, curses.KEY_HOME: -10**6, curses.KEY_END: 10**6}
    if key in moves:
        st.top += moves[key]
    elif key in ("v", "\t"):
        st.view, st.top = VIEWS[(VIEWS.index(st.view) + 1) % len(VIEWS)], 0
    elif isinstance(key, str) and key.isdigit() and 1 <= int(key) <= len(VIEWS):
        st.view, st.top = VIEWS[int(key) - 1], 0
    elif key == "s":
        st.sorts[st.view], st.top = st.sorts.get(st.view, 0) + 1, 0
    elif key == "t":
        st.tree, st.top = not st.tree, 0
    elif key == "/":
        st.typing, st.filter = True, ""
    elif key == "\x1b":
        st.filter = ""
    elif key == "p":
        st.paused = not st.paused
    elif key == "b":
        st.fast = not st.fast
    return True


class FastMode:
    """Asks the collector for « Mode rapide », again and again while wanted.
    Nothing to undo at the end: the last request expires within 30 s."""

    def __init__(self, snapshot: Path) -> None:
        self._path = snapshot.with_suffix(".fast")
        self._next = 0.0

    def keep(self, st: State) -> None:
        if not st.fast:
            self._next = 0.0
            return
        if time.monotonic() < self._next:
            return
        self._next = time.monotonic() + FAST_RENEW_S
        try:
            # The collector creates the file; without it nobody would listen.
            with self._path.open("r+", encoding="utf-8") as fh:
                fh.write(json.dumps({"interval_s": FAST_INTERVAL_S, "seconds": FAST_WINDOW_S}))
                fh.truncate()
            st.fast_error = ""
        except PermissionError:
            st.fast_error = "droits"
        except FileNotFoundError:
            st.fast_error = "l'EMS n'écoute pas"
        except OSError as exc:
            st.fast_error = exc.strerror or "erreur"


class Screen:
    """Draws the lines of render() with curses."""

    STYLES = {"": 0, "title": curses.A_BOLD, "head": curses.A_REVERSE, "dim": curses.A_DIM,
              "old": curses.A_DIM, "on": 0, "bad": curses.A_BOLD}
    COLORS = {"on": curses.COLOR_GREEN, "bad": curses.COLOR_RED, "head": curses.COLOR_CYAN}

    def __init__(self, window: Any) -> None:
        self._window = window
        self._attributes = dict(self.STYLES)
        window.keypad(True)
        window.timeout(KEY_WAIT_MS)
        try:
            curses.curs_set(0)
            curses.start_color()
            curses.use_default_colors()
            for number_, (style, color) in enumerate(self.COLORS.items(), start=1):
                curses.init_pair(number_, color, -1)
                self._attributes[style] |= curses.color_pair(number_)
        except curses.error:
            pass                                # a terminal without colours

    def draw(self, lines: list[Line]) -> None:
        self._window.erase()
        for y, line in enumerate(lines):
            x = 0
            for text, style in line:
                try:
                    self._window.addstr(y, x, text, self._attributes[style])
                except curses.error:
                    pass                        # the last cell of the screen, or a resize
                x += len(text)
        self._window.refresh()

    def key(self) -> Any:
        try:
            return self._window.get_wch()
        except curses.error:
            return None                         # nothing typed

    def size(self) -> tuple[int, int]:
        height, width = self._window.getmaxyx()
        return width, height


def run(window: Any, path: Path, st: State) -> None:
    screen, fast = Screen(window), FastMode(path)
    snap, error, seen_at = None, "", 0.0
    while True:
        fast.keep(st)
        if not st.paused or not seen_at:
            (snap, error), seen_at = load(path), time.time()
        width, height = screen.size()
        screen.draw(render(snap, error, st, width, height, seen_at))
        key = screen.key()
        if key is not None and not handle_key(key, st, page=max(1, height - 6)):
            return


def use_utf8() -> None:
    """The bars and accents need it, and ssh may bring LANG=C."""
    locale.setlocale(locale.LC_ALL, "")
    if locale.nl_langinfo(locale.CODESET).upper() != "UTF-8":
        try:
            locale.setlocale(locale.LC_ALL, "C.UTF-8")
        except locale.Error:
            pass
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ems-top", description="Live console of the EMS (read-only).")
    parser.add_argument("--file", type=Path, default=Path(os.environ.get("EMS_SNAPSHOT") or DEFAULT_SNAPSHOT))
    parser.add_argument("--once", action="store_true", help="print one view and exit")
    parser.add_argument("--view", choices=VIEWS, default=VIEWS[0])
    parser.add_argument("--no-fast", action="store_true", help="do not ask for « Mode rapide »")
    args = parser.parse_args(argv)
    try:
        use_utf8()
    except locale.Error:
        pass
    st = State(view=args.view, fast=not args.no_fast)
    if args.once:
        st.fast = False
        snap, error = load(args.file)
        lines = render(snap, error, st, 120, 10_000, time.time())
        text = "\n".join("".join(t for t, _ in line).rstrip() for line in lines)
        print("\n".join(line for line in text.splitlines()[:-1] if line) if snap else error)
        return 0 if snap and not is_silent(snap, time.time()) else 1
    os.environ.setdefault("ESCDELAY", "25")     # Esc answers at once
    try:
        curses.wrapper(run, args.file, st)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
